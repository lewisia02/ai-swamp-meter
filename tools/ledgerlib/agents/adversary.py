"""計画の敵対検証（run-adversary：plan-adversary のヘッドレス実行、import-adversary・triage-adversary）と、退けた指摘の確かめ直し（verify-rejects）。"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

from ledgerlib.agents.common import FACT_CHECKER_AGENT, _chunk_note, _invalid_report_path, _cross_chunk, _plan_chunks, _plan_diff, _run_in_chunks, _run_readonly_analysis
from ledgerlib.checks.adapters import _symbols_text_for_prompt
from ledgerlib.domain.fact_check import DOES_NOT_HOLD, current_fact_check, latest_fact_check, requires_fact_check
from ledgerlib.domain.mutant import QUEUE_MUTATION, _mutation_component_problem
from ledgerlib.domain.patterns import pattern_args, pattern_choice_problems, record_pattern_choice
from ledgerlib.domain.plan_import import _reason_ref_exists
from ledgerlib.domain.review import (
    ADVERSARY_REVIEW_POINT, TEST_CODE_REVIEW_POINT, TRIAGE_REVIEW_POINTS, _bump_round, _check_review_round, _entity_fingerprint,
    _finding_from_report, _plan_entities, _quote_found, _record_imported_report, _report_already_imported,
)
from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import _all_entities, _entity_ledger_path, _next_number, entity_path, load_entity, load_report_yaml, load_yaml, now_iso, save_yaml, validate_against_schema
from ledgerlib.text import _digest
from ledgerlib.vocab import _BLOCKING_SEVERITIES


def _adversary_cross_prompt(feature: dict, tasks: list[dict], diff: dict[str, list[str]] | None = None) -> str:
    """FU間の整合を見る依頼文。FUごとの分割実行では、ほかのFUの計画が見えないため、同じ共通処理を呼ぶ処理のうち片方にだけ
    対処がある、のようなFUをまたぐ食い違いが見えにくい。全FUの計画（FU・Taskのチェックリスト）だけを渡して、そこを見る。"""
    feature_id = feature.get("feature_id", "")
    lines = [
        "あなたはplan-adversaryです。定義（.claude/agents/plan-adversary.md）の手順に従ってください。",
        "",
        f"## 対象Feature: {feature_id}（{feature.get('title', '')}）",
        f"- plan_version: {feature.get('plan_version')}",
        "",
        "## 範囲（横断：FU間の整合）",
        "このFeatureは大きいため、Functional Unitの単位に分けて攻撃しており、各FUの実行では、ほかのFUの計画が見えません。",
        "この実行は、**FUをまたぐ食い違いだけ**を見る横断の1回です。次の全Functional UnitとTaskの計画（目的・条件・チェックリスト）を読み、",
        "FU間の整合を、設計（要件・Acceptance Criteria・決定・詳細設計）に照らして攻撃してください。1つのFUの中だけの問題は、別の実行で見るため、ここでは挙げません。",
        "",
        "見るもの：",
        "- 同じ共通処理を呼ぶ複数のFU・Taskのうち、片方にだけ対処（エラー処理・後始末・失敗の記録・認可・検査の順序）がある。**対処があるTaskのチェックリストが危険を認識しているのに、同じ経路を持つほかのTaskには同じ対処・確認が無い**",
        "- 同じ概念（日付の基準、状態の判定、権限、エラーの種類）を、FUごと・Taskごとに違う基準で扱っている",
        "- 同じ判定・計算を、複数のFU・Taskがそれぞれ作る計画になっている",
        "- あるFUの出力・副作用を、別のFUが前提にしているのに、前提どおりの計画になっていない",
        "",
        "指摘の種類は、設計との食い違いなら`plan_deviation`（`spec_refs`と`plan_refs`が必須）、設計が決めていないなら`spec_gap`（`counterexample`が必須）、"
        "接点の契約の不足なら`contract_gap`を使ってください。Test Caseは渡していないため、`passing_mutant`と`infeasible_test`は使いません。"
        "`targets`には、食い違うFU・TaskのIDを両方挙げてください。",
        "",
    ]
    if diff is not None:
        lines += ["## 攻撃の対象（前回の検証の後に、変わった・増えた・消えた要素）",
                  "これは差分の再実行です。次の要素に関わるFU間の整合を、特に確かめてください。",
                  *[f"- 変更：{_entity_ledger_path(e)}" for e in diff["changed"]],
                  *[f"- 増加：{_entity_ledger_path(e)}" for e in diff["added"]],
                  *[f"- 消失：{e}" for e in diff["removed"]], ""]
    lines += [
        "## 読む計画（台帳の置き場所）",
        "Functional Unit:",
        *[f"- ledger/functional_units/{fu}.yaml" for fu in feature.get("functional_units") or []],
        "Task:",
        *[f"- ledger/tasks/{t['id']}.yaml" for t in tasks if not t["id"].startswith("TST-")],
        "",
        "## 設計の置き場所",
        "要件定義・設計・決定（未決事項・意思決定管理表）・開発ルールの置き場所は docs/README.md に定義されています。",
        "Grep・Globでは必ずpathを指定してください（pathを省くとHookが拒否します）。",
        "",
        "## 出力",
        "報告を、この応答の最後にYAMLのコードブロック（```yaml ... ```）として含めてください。",
        f"feature_id には {feature_id}、plan_version には {feature.get('plan_version')} を書いてください。",
        "あなたにはWriteツールが無いため、呼び出し元がこの応答からYAMLを取り出し、Schemaで検査して保存します。",
    ]
    return "\n".join(lines)


def _adversary_prompt(feature: dict, tasks: list[dict], test_cases: list[dict], diff: dict[str, list[str]] | None = None,
                      chunk: dict | None = None, symbols_text: str = "") -> str:
    feature_id = feature.get("feature_id", "")
    plan_paths = {
        **{fu: f"ledger/functional_units/{fu}.yaml" for fu in feature.get("functional_units") or []},
        **{t["id"]: f"ledger/tasks/{t['id']}.yaml" for t in tasks},
        **{tc["id"]: f"ledger/test_cases/{tc['id']}.yaml" for tc in test_cases},
    }
    if diff is None:
        plan_lines = [
            "## 攻撃する計画（台帳の置き場所）",
            "実装計画（Functional Unit）:",
            *[f"- ledger/functional_units/{fu}.yaml" for fu in feature.get("functional_units") or []],
            "実装計画（Task）:",
            *[f"- ledger/tasks/{t['id']}.yaml" for t in tasks],
            "テスト設計（Test Case）:",
            *[f"- ledger/test_cases/{tc['id']}.yaml" for tc in test_cases],
        ]
    else:
        targeted = set(diff["changed"]) | set(diff["added"])
        plan_lines = [
            "## 攻撃の対象（前回の検証の後に、変わった・増えた・消えた要素）",
            "これは差分の再実行です。次の要素を、設計に照らして攻撃してください。",
            *[f"- 変更：{plan_paths[e]}" for e in diff["changed"]],
            *[f"- 増加：{plan_paths[e]}" for e in diff["added"]],
            *[f"- 消失：{e}（消えた要素に頼っていた参照・対応が残っていないかを見てください）" for e in diff["removed"]],
            "",
            "## 参考に読んでよい計画（前回から変わっていない要素。攻撃の対象ではない）",
            *[f"- {path}" for eid, path in plan_paths.items() if eid not in targeted],
        ]
    lines = [
        "あなたはplan-adversaryです。定義（.claude/agents/plan-adversary.md）の手順に従い、次の計画を、",
        "それぞれ設計（要件・Acceptance Criteria・決定・詳細設計）に照らして攻撃してください。",
        "",
        f"## 対象Feature: {feature_id}（{feature.get('title', '')}）",
        f"- plan_version: {feature.get('plan_version')}",
        f"- 担当する設計要素: {', '.join(feature.get('design_elements') or []) or '（無し）'}",
        "",
        *(_chunk_note(chunk) if chunk else []),
        *plan_lines,
        "",
        *(["## 既存の公開関数の一覧（製品コードは読めません。計画が、既存の処理を作り直していないか・同じ判定・計算を複数のTaskがそれぞれ作る計画になっていないかの観点に使う）",
           symbols_text, ""] if symbols_text else []),
        "## 設計の置き場所",
        "要件定義・設計・決定（未決事項・意思決定管理表）・開発ルールの置き場所は docs/README.md に定義されています。",
        "Grep・Globでは必ずpathを指定してください（pathを省くとHookが拒否します）。",
        "",
        "## 出力",
        "報告を、この応答の最後にYAMLのコードブロック（```yaml ... ```）として含めてください。",
        f"feature_id には {feature_id}、plan_version には {feature.get('plan_version')} を書いてください。",
        "あなたにはWriteツールが無いため、呼び出し元がこの応答からYAMLを取り出し、Schemaで検査して保存します。",
    ]
    return "\n".join(lines)


def cmd_run_adversary(args: argparse.Namespace) -> int:
    """plan-adversaryをheadless実行する（計画の敵対検証、段3a）。製品コード・テストコード・過去の指摘は、Hookが読み取りを拒否する。"""
    feature_id = args.feature_id
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    fu_ids = list(feature.get("functional_units") or [])
    if not fu_ids:
        print(f"エラー: Feature {feature_id} に計画（Functional Unit）がありません。先に import-plan で計画を取り込んでください", file=sys.stderr)
        return 1
    if feature.get("status") != "planning":
        print(f"注意: Feature {feature_id} は status={feature.get('status')} です。敵対検証は計画の承認（plan-gate）の前に行います", file=sys.stderr)
    tasks = sorted((t for t in _all_entities("task") if t.get("feature_id") == feature_id), key=lambda t: t.get("id", ""))
    test_cases = sorted((tc for tc in _all_entities("test_case") if tc.get("functional_unit_id") in set(fu_ids)),
                        key=lambda tc: tc.get("id", ""))

    diff = None
    if getattr(args, "since", False):
        diff = _plan_diff(feature_id, feature)
        if diff is None:
            print("エラー: 前回の検証の記録（計画の指紋）がありません。差分の再実行は、一度 run-adversary（全体）を実行して"
                  "import-adversary で取り込んだ後に使えます。全体で実行してください", file=sys.stderr)
            return 1
        if not any(diff.values()):
            print("エラー: 前回の検証の後に、計画の要素（FU・Task・Test Case）の中身は変わっていません。"
                  "攻撃する対象が無いため実行しません（計画の版だけが上がった場合は、全体で実行してください）", file=sys.stderr)
            return 1
    if not _check_review_round(feature, feature_id, ADVERSARY_REVIEW_POINT, args):
        return 1

    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"adversary-{feature_id}.yaml"
    for old in (report_path, _invalid_report_path(report_path)):
        if old.exists():
            old.unlink()
    chunks = _plan_chunks(feature, tasks, test_cases)
    split_total = chunks[0]["total"]
    chunk_diffs: dict[int, dict[str, list[str]]] = {}
    if diff is not None:
        # 差分の要素を、属するまとまりへ振り分ける。どのまとまりにも属さない要素・消えた要素は、最初のまとまりへ。
        # 攻撃の対象が無いまとまりは動かさない
        owner = {}
        for c in chunks:
            for eid in [*c["fus"], *(t["id"] for t in c["tasks"]), *(tc["id"] for tc in c["test_cases"])]:
                owner[eid] = c["index"]
        for kind, ids in diff.items():
            for eid in ids:
                chunk_diffs.setdefault(owner.get(eid, 1), {"changed": [], "added": [], "removed": []})[kind].append(eid)
        chunks = [c for c in chunks if c["index"] in chunk_diffs]
    if split_total > 1:
        # FUで分けたFeatureには、FUをまたぐ食い違いを見る横断の1回を、最後に足す（全FUの計画だけを渡す。差分の再実行でも、変更があれば動かす）
        chunks = chunks + [_cross_chunk(feature, tasks, split_total)]
    # 実行の種類と差分は、取り込み（import-adversary）が記録する。差分は diff の入れ物に包む（取り込みが項目名を知らずに写せる）。
    # plan_version は、取り込みが「今回の報告のものか」を確かめるため（次の実行で上書きされる前の記録を、後の報告に写さない）
    save_yaml(report_path.with_name(report_path.stem + ".meta.yaml"),
              {"mode": "since" if diff is not None else "full", "chunks": len(chunks),
               "plan_version": feature.get("plan_version"), **({"diff": diff} if diff is not None else {})})

    plan_fingerprints = {eid: _entity_fingerprint(e) for eid, e in _plan_entities(feature_id, feature).items()}

    def chunk_key(c: dict) -> str:
        """このまとまりの報告が、何に対するものか：計画の版・分け方・まとまりの各要素の指紋・差分の内容。"""
        ids = [*c["fus"], *(t["id"] for t in c["tasks"]), *(tc["id"] for tc in c["test_cases"])]
        body = {"point": ADVERSARY_REVIEW_POINT, "mode": "since" if diff is not None else "full", "plan_version": feature.get("plan_version"),
                "layout": [c["index"], c["total"], c["fus"]], "fingerprints": {i: plan_fingerprints.get(i) for i in sorted(ids)},
                "cross": bool(c.get("cross")),
                "diff": (diff if c.get("cross") else chunk_diffs.get(c["index"])) if diff is not None else None}
        return _digest(body)

    symbols_text = _symbols_text_for_prompt()   # 変換器（symbol_index）が設定されているときだけ。無ければ空

    def make_prompt(c: dict) -> str:
        if c.get("cross"):
            return _adversary_cross_prompt(feature, c["tasks"], diff)
        return _adversary_prompt({**feature, "functional_units": c["fus"]}, c["tasks"], c["test_cases"],
                                 chunk_diffs.get(c["index"]) if diff is not None else None, c, symbols_text)

    rc = _run_in_chunks(
        "plan-adversary", feature_id, chunks, make_prompt,
        report_path, reports_dir, "findings",
        "次は、指摘を1件ずつ、対象の記述を読み直して事実を確かめ、重大度を確定してから仕分けてください（段3b）。",
        "adversary_report", chunk_key)
    if rc == 0:
        reported = (load_yaml(report_path) or {}).get("plan_version")
        if reported != feature.get("plan_version"):
            print(f"注意: 報告のplan_version（{reported}）が、計画の版（{feature.get('plan_version')}）と違います", file=sys.stderr)
    return rc


def cmd_import_adversary(args: argparse.Namespace) -> int:
    """計画の敵対検証の報告を検査し、指摘を台帳に登録する（Featureの状態は変えない）。引用の照合・計画の指紋・周回を記録する。"""
    report_path = Path(args.report)
    if not report_path.exists():
        print(f"エラー: 報告が見つかりません: {report_path}", file=sys.stderr)
        return 1
    report, ok = load_report_yaml(report_path, "敵対検証の報告")
    if not ok:
        return 1
    errors = validate_against_schema(report, "adversary_report", "adversary_report")
    if errors:
        print("敵対検証の報告のSchema検証エラー：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    feature_id = report["feature_id"]
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if _report_already_imported(feature, report):
        return 0
    if feature.get("status") != "planning":
        print(f"エラー: Feature {feature_id} はstatus={feature.get('status')}です。計画中（planning）に限り取り込めます", file=sys.stderr)
        return 1
    if report["plan_version"] != feature.get("plan_version"):
        print(f"エラー: 報告の計画の版（{report['plan_version']}）が、今の計画の版（{feature.get('plan_version')}）と違います。"
              "敵対検証の後に計画が変わっているため、今の計画に対して run-adversary をやり直してください", file=sys.stderr)
        return 1
    # 実行の記録は、指摘を登録する前に読む（読めないときに、指摘だけが登録された状態を残さないため。「差分なし」とは読まない）
    meta_path = report_path.with_name(report_path.stem + ".meta.yaml")
    try:
        meta = (load_yaml(meta_path) or {}) if meta_path.exists() else {}
    except yaml.YAMLError as exc:
        print(f"エラー: 実行の記録（{meta_path}）を読めません。run-adversary をやり直してください：{exc}", file=sys.stderr)
        return 1
    next_num = _next_number("review_finding", "RVF")
    registered = []
    for f in report.get("findings", []):
        rvf_id = f"RVF-{next_num:03d}"
        next_num += 1
        finding = _finding_from_report(f)
        missing = [r["ref"] for r in (f.get("spec_refs") or []) + (f.get("plan_refs") or []) if not _quote_found(r["ref"], r["quote"])]
        if missing:
            finding["quote_not_found"] = True
            finding["quote_not_found_refs"] = missing
        finding.update({"id": rvf_id, "feature_id": feature_id, "status": "open",
                        "review_point": ADVERSARY_REVIEW_POINT, "plan_version": report["plan_version"]})
        save_yaml(entity_path("review_finding", rvf_id), finding)
        registered.append(rvf_id)
        mark = "　**引用が引用元に見つからない**：" + "、".join(missing) if missing else ""
        print(f"  Review Finding {rvf_id} を登録しました（{f['kind']}, {f['severity']}）{mark}")
    adversary = feature.get("adversary") or {}
    adversary["checked_version"] = report["plan_version"]
    adversary["fingerprints"] = {eid: _entity_fingerprint(e) for eid, e in _plan_entities(feature_id, feature).items()}
    run = {"at": now_iso(), "plan_version": report["plan_version"], "mode": meta.get("mode", "full"), "findings": registered}
    if meta.get("diff"):
        if meta.get("plan_version") == report["plan_version"]:
            run["diff"] = meta["diff"]   # この周で攻撃の対象にした要素（差分の再検証のとき）。周ごとに残る
        else:
            print(f"注意: 実行の記録（{meta_path.name}）の計画の版（{meta.get('plan_version')}）が、報告の版（{report['plan_version']}）と"
                  "違うため、この周の差分は記録しません", file=sys.stderr)
    adversary.setdefault("runs", []).append(run)
    feature["adversary"] = adversary
    _bump_round(feature, ADVERSARY_REVIEW_POINT)
    _record_imported_report(feature, report, "import-adversary", registered)
    save_yaml(entity_path("feature", feature_id), feature)
    print(f"Feature {feature_id}：敵対検証の指摘 {len(registered)}件を登録しました（計画の版 {report['plan_version']}）。"
          "1件ずつ事実を確かめてから triage-adversary で仕分けてください")
    return 0


def cmd_triage_adversary(args: argparse.Namespace) -> int:
    """計画の敵対検証の指摘の仕分けを記録する（メインセッションの推奨として）。"""
    finding = load_entity("review_finding", args.finding_id)
    point = (finding or {}).get("review_point")
    if finding is None or point not in TRIAGE_REVIEW_POINTS:
        print(f"エラー: {args.finding_id} は計画の敵対検証・テストコードの敵対レビューの指摘ではありません", file=sys.stderr)
        return 1
    if args.action == "fix_test_code" and point != TEST_CODE_REVIEW_POINT:
        print("エラー: fix_test_code（テストコードを直す）は、テストコードの敵対レビューの指摘にだけ使えます"
              "（計画の敵対検証の指摘は、テスト設計を直すなら fix_test_design）", file=sys.stderr)
        return 1
    if args.action == "fix_test_design" and point == TEST_CODE_REVIEW_POINT:
        print("エラー: テストコードの敵対レビューの指摘は、テストコードを直すなら fix_test_code、"
              "Test Case（テスト設計）や契約を直すなら fix_plan を使ってください", file=sys.stderr)
        return 1
    if finding.get("status") not in ("open", "rejected"):
        print(f"エラー: {args.finding_id} はstatus={finding.get('status')}です。未解決の指摘に限り仕分けられます", file=sys.stderr)
        return 1
    if args.action == QUEUE_MUTATION:
        if point != ADVERSARY_REVIEW_POINT or finding.get("type") != "passing_mutant":
            print("エラー: queue_mutation（実装の後に変異の実行で閉じる）は、計画の敵対検証の passing_mutant（テストを通る誤った実装）"
                  "の指摘にだけ使えます", file=sys.stderr)
            return 1
        problem = _mutation_component_problem(finding)
        if problem:
            print(f"エラー: {problem}", file=sys.stderr)
            return 1
    reason = (args.reason or "").strip()
    ref = (args.ref or "").strip().upper()
    if not reason:
        print("エラー: --reason が必要です", file=sys.stderr)
        return 1
    if args.action == "design_gap" and not (ref and _reason_ref_exists(ref)):
        print("エラー: design_gap には、未決事項・意思決定管理表に登録したTBD-*・DEC-*を --ref で指定してください", file=sys.stderr)
        return 1
    if args.action == "reject" and not re.search(r"手順[1-5]", reason):
        print("エラー: reject の理由には、どの手順（手順1〜5）で食い違ったかと、その証拠（文書・台帳の該当箇所の引用）を書いてください", file=sys.stderr)
        return 1
    # 致命的・重要の指摘は、今の指摘・現物に対する事実確認（run-fact-check）の記録が無ければ、仕分けを受け付けない。
    # 事実確認が失敗し続けるときだけ、人の判断で --without-fact-check <理由> で通す（記録して、brief に出す）
    waived = (getattr(args, "without_fact_check", None) or "").strip()
    waived_by = (getattr(args, "by", None) or "").strip()
    if waived and not waived_by:
        print("エラー: --without-fact-check は人の判断です。判断した人を --by で指定してください", file=sys.stderr)
        return 1
    fact = current_fact_check(finding) if requires_fact_check(finding) else None
    if requires_fact_check(finding) and fact is None and not waived:
        older = latest_fact_check(args.finding_id)
        why = (f"事実確認（{older['id']}）の後に、指摘か、指摘が引く記述（設計・計画・テストコード）が変わっています" if older
               else "事実確認の記録がありません")
        # 仕分け済みの指摘（仕分け直し）は、run-fact-check の既定の対象（仕分けの前の指摘）に入らないので、1件を指定させる
        command = f"ledger.py run-fact-check {finding.get('feature_id')}" + (f" --finding {args.finding_id}" if finding.get("triage") else "")
        print(f"エラー: {args.finding_id}（{finding.get('severity')}）は、{why}。先に `{command}` で"
              "確かめ、記録の根拠を読み直してから仕分けてください（事実確認が失敗し続けるときは、人の判断で --without-fact-check <理由>）",
              file=sys.stderr)
        return 1
    # 型の指定：採らない（reject）は発生に数えない。それ以外の致命的・重要は必須、軽微は任意
    if args.action == "reject" and any(pattern_args(args)):
        print("エラー: reject の指摘は発生に数えないので、--pattern・--no-pattern は指定しません", file=sys.stderr)
        return 1
    occurrence_kind = "design_gap" if args.action == "design_gap" else "finding"
    required = args.action != "reject" and finding.get("severity") in _BLOCKING_SEVERITIES
    problems = pattern_choice_problems(args, required, args.finding_id, finding.get("feature_id") or "", occurrence_kind, reason)
    if problems:
        for problem in problems:
            print(f"エラー: {problem}", file=sys.stderr)
        return 1
    finding["triage"] = {"action": args.action, "reason": reason, "at": now_iso()}
    if pattern_args(args)[1]:
        finding["no_pattern"] = pattern_args(args)[1]
    else:
        finding.pop("no_pattern", None)
    if ref:
        finding["triage"]["ref"] = ref
    if fact is not None:
        finding["triage"]["fact_check"] = fact["id"]
    elif waived:
        finding["triage"]["fact_check_waived"] = waived
        finding["triage"]["fact_check_waived_by"] = waived_by
    if args.action == "reject":
        finding["status"] = "rejected"
        if finding.get("severity") in _BLOCKING_SEVERITIES:
            finding["reject_check"] = "pending"
            disputed = any(h.get("verdict") != "finding_is_wrong" for h in finding.get("reject_check_history") or [])
            if fact is not None and fact.get("counterexample_holds") == DOES_NOT_HOLD and not disputed:
                # 仕分けの前の事実確認（別の目）が、反例が成り立たないと確かめている：verify-rejects と同じ水準の確認として認める。
                # 事実確認が「成り立つ」「判定できない」のに reject にしたときと、前の確認（verify-rejects）が「指摘は正しい」「判断できない」と
                # したことのある指摘（別の目どうしが食い違う）は、仕分けの後の確認（verify-rejects。食い違えば人）が残る
                finding["reject_check"] = "confirmed"
                finding.setdefault("reject_check_history", []).append(
                    {"verdict": "finding_is_wrong", "evidence": f"事実確認 {fact['id']}（反例は成り立たない）：{fact.get('evidence')}",
                     "source": fact["id"], "at": now_iso()})
    else:
        finding["status"] = "open"
        finding.pop("reject_check", None)
    save_yaml(entity_path("review_finding", args.finding_id), finding)
    record_pattern_choice(args, args.finding_id, finding.get("feature_id") or "", occurrence_kind, reason)
    note = ""
    if finding.get("reject_check") == "pending":
        note = "（致命的・重要のため、計画の承認の前に verify-rejects で確認する）"
    elif args.action == "reject" and finding.get("reject_check") == "confirmed":
        note = f"（事実確認 {fact['id'] if fact else ''} が「反例は成り立たない」と確かめているため、確認済みにしました）"
    print(f"{args.finding_id}：{args.action} として記録しました{note}")
    return 0


def _pending_reject_checks(feature_id: str) -> list[dict]:
    """確認が要る「採らない」。計画の敵対検証と、テストコードの敵対レビューの指摘を、まとめて確かめる。"""
    return [rf for rf in _all_entities("review_finding")
            if rf.get("feature_id") == feature_id and rf.get("review_point") in TRIAGE_REVIEW_POINTS
            and rf.get("status") == "rejected" and rf.get("reject_check") == "pending"]


def _apply_reject_check(report: dict) -> None:
    """確認の結果を指摘に反映する。指摘が事実と違うと確かめられたものだけ「採らない」を認め、ほかは仕分けをやり直す。"""
    for r in report.get("results", []):
        rf = load_entity("review_finding", r["finding_id"])
        if rf is None or rf.get("reject_check") != "pending":
            continue
        rf.setdefault("reject_check_history", []).append({"verdict": r["verdict"], "evidence": r["evidence"], "at": now_iso()})
        if r["verdict"] == "finding_is_wrong":
            rf["reject_check"] = "confirmed"
        else:
            rf["reject_check"] = "overturned"
            rf["status"] = "open"
            rf.pop("triage", None)
        save_yaml(entity_path("review_finding", r["finding_id"]), rf)
        print(f"  {r['finding_id']}：{r['verdict']}（{'採らないを認めた' if r['verdict'] == 'finding_is_wrong' else '採らないを取り消し、仕分けをやり直す'}）")


def cmd_verify_rejects(args: argparse.Namespace) -> int:
    """採らないにした致命的・重要の指摘を、別のエージェント（fact-checker。テストを実行しない）に1回でまとめて確かめさせ、結果を反映する。"""
    feature_id = args.feature_id
    pending = _pending_reject_checks(feature_id)
    if not pending:
        print(f"Feature {feature_id}：確認が要る「採らない」はありません")
        return 0
    lines = [
        "計画の敵対検証・テストコードの敵対レビューの指摘のうち、メインセッションが「採らない」（指摘が事実と違う）とした次の指摘について、",
        "理由に書かれた手順と証拠どおりに、指摘が事実と違うかを確かめてください。指摘・理由の文面を鵜呑みにせず、",
        "引用された文書・台帳（ledger/functional_units・tasks・test_cases、docs/）と、指摘がテストコードの箇所（test_refs）を挙げているときはそのテストコードを読んで判定してください。成果物は変更しないでください。",
        "",
    ]
    for rf in pending:
        lines += [f"## {rf['id']}（{rf.get('type')}, {rf.get('severity')}）",
                  "指摘：", yaml.safe_dump({k: rf.get(k) for k in ("description", "targets", "counterexample", "spec_refs",
                                                                  "plan_refs", "passing_cases", "why_passes", "test_refs") if rf.get(k)},
                                          allow_unicode=True, sort_keys=False),
                  f"採らないの理由：{(rf.get('triage') or {}).get('reason', '')}", ""]
    lines += ["## 出力",
              "この応答の最後に、次の形のYAMLのコードブロックを1つだけ含めてください。verdictは finding_is_wrong（理由どおり指摘は事実と違う）・"
              "finding_is_correct（指摘は正しい）・cannot_tell（判断できない）のどれかをそのまま使ってください。",
              "```yaml", f"feature_id: {feature_id}", "results:", "  - finding_id: RVF-XXX", "    verdict: finding_is_wrong",
              "    evidence: \"<判定の根拠。文書・台帳の該当箇所の引用>\"", "```"]
    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"reject-check-{feature_id}.yaml"
    if report_path.exists():
        report_path.unlink()
    rc = _run_readonly_analysis(FACT_CHECKER_AGENT, feature_id, "\n".join(lines), report_path,
                                reports_dir / f"reject-check-{feature_id}-exec.yaml", "results",
                                "結果を指摘に反映しました。計画の承認の前に plan-gate --check で確かめてください。",
                                schema_name="reject_check_report")
    if rc != 0:
        return rc
    _apply_reject_check(load_yaml(report_path) or {})
    return 0
