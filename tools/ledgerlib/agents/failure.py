"""テストの失敗の記録と分類（record-failure、run-failure-review のヘッドレス実行、import-failure-review）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from ledgerlib.agents.common import FACT_CHECKER_AGENT, _invalid_report_path, _run_readonly_analysis
from ledgerlib.checks.adapters import _run_check_full
from ledgerlib.domain.decisions_link import _decision_ref_ids, _describe_decision, _fu_decision_refs, _referenced_decisions, _test_case_decision_refs
from ledgerlib.domain.evidence import _invalidate_sensitivity
from ledgerlib.domain.feature import _dev_tasks_verifying, _exclude_latest_execution, _feature_of_test_case, _is_unit_test_case_id, _task_test_files
from ledgerlib.domain.integration import _integration_test_case
from ledgerlib.domain.patterns import pattern_args, pattern_choice_problems, record_pattern_choice
from ledgerlib.domain.waits import target_kind_of
from ledgerlib.domain.review import _bump_round, _check_review_round, _failure_review_round_point, _quote_found
from ledgerlib.gitops import _task_branch_exists, _task_branch_problem
from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _resolve_component
from ledgerlib.store import _all_entities, entity_path, load_entity, load_report_yaml, load_yaml, now_iso, save_yaml, validate_against_schema
from ledgerlib.vocab import _FAILURE_CLASSES, _FAILURE_REVIEW_CLASSES, _INTEGRATION_FAILURE_CLASSES


def _failure_feature(fix: str | None, tc: dict) -> str:
    """失敗が起きたときに作業していた Feature：戻し先の Task か Feature。戻し先がそれ以外（環境構築手順など）なら、Test Case の Feature。"""
    kind = target_kind_of(fix or "")
    if kind == "feature":
        return str(fix)
    task = load_entity("task", str(fix)) if kind == "task" else None
    return (task or {}).get("feature_id") or _feature_of_test_case(tc) or ""


def cmd_record_failure(args: argparse.Namespace) -> int:
    """失敗を分類し、戻し先とともに記録する。結合テスト（IT-*・ST-*）は、製品不具合・テスト不良・環境問題の3つ。
    単体のTest Case（UT-*）は6つ（実装のずれ・テストのずれ・契約の不足・設計の不足／矛盾・環境問題・テスト側の静的検査）で、
    試行（max_attempts）に数えるのは実装のずれだけ。テストのずれ・契約の不足・設計の不足は、確認（run-failure-review）が済むまで戻し先へ進めない。"""
    unit = _is_unit_test_case_id(args.test_case_id)
    if unit:
        tc = load_entity("test_case", args.test_case_id)
        if tc is None:
            print(f"エラー: Test Case {args.test_case_id} がLedgerに存在しません", file=sys.stderr)
            return 1
        classes = _FAILURE_CLASSES
    else:
        tc, _ = _integration_test_case(args.test_case_id)
        if tc is None:
            print(f"エラー: {args.test_case_id} は結合テスト計画の結合テスト・業務シナリオにありません", file=sys.stderr)
            return 1
        classes = _INTEGRATION_FAILURE_CLASSES
    if args.failure_class not in classes:
        print(f"エラー: --class は {', '.join(f'{k}（{v}）' for k, v in classes.items())} のいずれかです"
              f"（指定：{args.failure_class}）", file=sys.stderr)
        return 1
    if (args.design or args.observed) and not (unit and args.failure_class == "product_defect"):
        print("エラー: --design・--observedは、単体のTest Caseのproduct_defect（実装のずれ）のときだけ指定できます", file=sys.stderr)
        return 1
    previous = tc.get("failure") or {}
    if args.final:
        if (previous.get("review") or {}).get("status") != "disagreed":
            print("エラー: --finalは、失敗の仕分けの確認が食い違った（review.status=disagreed）ときに、ユーザーが仕分けを決めるためのものです", file=sys.stderr)
            return 1
    feature_id = _failure_feature(args.fix, tc)
    # --final は同じ失敗の仕分けの決定で、型は最初の記録で付いている
    problems = pattern_choice_problems(args, not args.final, tc["id"], feature_id, "fix", args.note)
    if problems:
        for problem in problems:
            print(f"エラー: {problem}", file=sys.stderr)
        return 1
    tc["execution_result"] = "failed"
    failure = {"class": args.failure_class, "note": args.note, "recorded_by": args.by, "recorded_at": now_iso()}
    no_pattern = pattern_args(args)[1] or (previous.get("no_pattern") if args.final else "")
    if no_pattern:
        failure["no_pattern"] = no_pattern
    if args.fix:
        failure["fix"] = args.fix
    if args.design:
        failure["design"] = args.design
    if args.observed:
        failure["observed"] = args.observed
    if unit and args.final:
        failure["review"] = {"status": "decided_by_user", "class": args.failure_class, "decided_by": args.by,
                             "decided_at": now_iso(), "reason": args.note}
    elif unit and args.failure_class in _FAILURE_REVIEW_CLASSES:
        failure["review"] = {"status": "pending"}
    if previous and not args.final:
        # 合格をはさまない次の失敗。前の記録を消さずに、置き換えた印を付けて履歴へ移す（同じテストが同じ分類で続いた回数を、
        # stop-stats が数える）。--final は同じ失敗の仕分けの決定なので、新しい失敗として数えない
        tc.setdefault("failure_history", []).append({**previous, "replaced_at": now_iso()})
    tc["failure"] = failure
    if args.failure_class == "test_defect":
        _invalidate_sensitivity(tc, "テスト不良と分類した")
    save_yaml(entity_path("test_case", tc["id"]), tc)
    print(f"{tc['id']} の失敗を記録しました（{classes[args.failure_class]}。戻し先：{args.fix or '-'}）")
    record_pattern_choice(args, tc["id"], feature_id, "fix", args.note)
    if unit and args.failure_class == "product_defect":
        print("  実装のずれなので、このTaskの試行（max_attempts）に数えます。再実行のとき、--design・--observedに書いた内容が、"
              "Workerの依頼文に渡ります（テストの中身は渡りません）")
    elif unit:
        for dev in _dev_tasks_verifying(tc["id"]):
            _exclude_latest_execution(dev["id"], f"失敗の仕分けが{args.failure_class}（{classes[args.failure_class]}）。Workerには直せない")
    if unit and (failure.get("review") or {}).get("status") == "pending":
        print(f"  次は、`ledger.py run-failure-review {tc['id']}` で、結論を伏せた確認（{FACT_CHECKER_AGENT}）を行い、"
              "`import-failure-review` で取り込んでください（一致すれば戻し先へ進みます。食い違えばユーザーが決めます）")
    return 0


def _failure_review_prompt(tc: dict, dev: dict | None, test_task: dict | None, rerun_output: str) -> str:
    """依頼文は台帳から固定で作る。メインセッションの仕分けの結論・理由・戻し先は入れない（仕分けの確認が、結論に引きずられないため）。"""
    fu = load_entity("functional_unit", tc.get("functional_unit_id") or "")
    shown = {k: v for k, v in tc.items() if k not in ("failure", "failure_history", "execution_result", "sensitivity", "sensitivity_history")}
    ref_ids = _decision_ref_ids(set(_test_case_decision_refs(tc)) | (set(_fu_decision_refs(fu)) if fu else set()))
    decisions, decisions_note = _referenced_decisions(ref_ids)
    test_files = _task_test_files(test_task) if test_task else []
    product_files = _task_test_files(dev) if dev else []        # allowed_scopeに当たる実在のファイル（Dev Taskの担当範囲）
    tail = rerun_output.strip()[-4000:] or "（出力なし）"
    lines = [
        "単体のTest Caseの失敗を、設計に照らして仕分けてください。"
        "仕分けは、設計の記述を正解の基準にします。テストにも実装にも、正しさの根拠はありません（テストを実装に合わせて通す仕分けをしないため）。",
        "", "## 失敗したTest Case（承認済み）", yaml.dump(shown, allow_unicode=True, sort_keys=False),
        "## 対応するFunctional Unit", yaml.dump(fu, allow_unicode=True, sort_keys=False) if fu else "（無し）",
        "## 接点の契約（計画が、テストと実装の出会う点として決めた置き場所・名前・形。設計の記述と、契約・テスト・実装の三者を照らす）",
        yaml.dump(dev["interface_contract"], allow_unicode=True, sort_keys=False) if dev and dev.get("interface_contract") else "（契約は書かれていません）",
        "## 読むファイル（Read・Grep・Globで読む。**テストは実行しない**。再実行の出力は、下のとおり、ledger.pyが実行したもの）",
        "- テストコード：" + ("、".join(test_files) or "（見つかりません）"),
        "- 実装：" + ("、".join(product_files) or "（見つかりません）"),
        "- 設計：docs/04_Design/ 以下（処理詳細設計・DB詳細設計など）、決定は下のとおり", "",
        "## 再実行の出力（ledger.pyが、project_scope.yamlの設定でunit_testを実行したものの末尾）", "```", tail, "```", "",
    ]
    if decisions or decisions_note:
        lines += ["## 参照されている決定（未決事項・意思決定管理表。設計書と同じく正として扱う）", ""]
        lines += [f"- {_describe_decision(d)}" for d in sorted(decisions, key=lambda d: d["id"])]
        lines += [decisions_note] if decisions_note else []
        lines.append("")
    vocabulary = "\n".join(f"- `{k}`：{v}" for k, v in {
        "product_defect": "実装が、設計の記述と違う",
        "test_defect": "テストが、設計の記述と違う（期待値・前提・手順が設計と違う）",
        "contract_gap": "接点の契約が、設計と違う・足りないために、テストと実装が食い違った（例：テストは契約の名前を使い、実装は設計の名前を使った）",
        "design_gap": "設計が決めていない、またはどちらとも読める",
        "environment": "実装ともテストとも無関係（環境・依存の問題）",
        "test_static": "対のテストファイルのlint・型の誤り",
    }.items())
    lines += ["## 出力",
              f"応答の最後に、次の形のYAMLのコードブロックを1つだけ含めてください（test_case_idは {tc['id']}）。`class`は、次の固定の語彙から1つ選びます。",
              vocabulary, "",
              "```yaml", f"test_case_id: {tc['id']}", "class: <上の語彙から1つ>", "summary: |", "  <どこが、設計の何と違うか>",
              "observed: |", "  <再実行の出力から観察された振る舞い>", "spec_refs:", "  - ref: \"<設計の記述の所在（DEC-*、文書のパスと見出し）>\"",
              "    quote: |", "      <その記述の引用>", "```",
              "**文章の値（summary・observed・quote）は、見本のとおり、ブロック（`|`）で書いてください。** 文にコロン（`: `）・引用符・"
              "`#`が含まれると、ブロックにしない書き方ではYAMLとして読み込めません。`ref`は、二重引用符で囲んでください。",
              "`spec_refs`は1件以上必要です（設計の記述を引用できないときは、design_gapにします）。"]
    return "\n".join(lines)


def cmd_run_failure_review(args: argparse.Namespace) -> int:
    """失敗の仕分けの確認（段6a）：fact-checkerを、固定の依頼文でheadless実行する。対象のテストは、ledger.pyが先に再実行して出力を渡す
    （fact-checkerはテストを実行できない。policy.yaml）。メインセッションの仕分けの結論と理由は、依頼文に入れない。"""
    tc = load_entity("test_case", args.test_case_id) if _is_unit_test_case_id(args.test_case_id) else None
    if tc is None:
        print(f"エラー: {args.test_case_id} は、台帳にある単体のTest Case（UT-*）ではありません", file=sys.stderr)
        return 1
    failure = tc.get("failure")
    if not failure:
        print(f"エラー: {tc['id']} の失敗が記録されていません（先に `ledger.py record-failure` で仕分けを記録してください）", file=sys.stderr)
        return 1
    if failure.get("class") not in _FAILURE_REVIEW_CLASSES:
        print(f"エラー: {tc['id']} の仕分け（{failure.get('class')}）は、確認の対象ではありません"
              f"（対象は、{'・'.join(_FAILURE_REVIEW_CLASSES)}。実装のずれと環境問題は、テストを実装に合わせる危険が無い）", file=sys.stderr)
        return 1
    feature_id = _feature_of_test_case(tc) or ""
    feature = load_entity("feature", feature_id) or {}
    dev = next(iter(_dev_tasks_verifying(tc["id"])), None)
    test_task = next((t for t in _all_entities("task") if str(t.get("id", "")).startswith("TST-")
                      and any(tc["id"] in (i.get("verified_by") or []) for i in t.get("checklist") or [])), None)
    # 再実行するテストと実装があるのは、Dev Taskの枝（実装がまだ無ければ、Test Taskの枝）。別のブランチでは、誤った失敗の出力を渡す
    target = dev if dev and _task_branch_exists(dev["id"]) else test_task
    problem = _task_branch_problem(target["id"]) if target else None
    if problem:
        print(f"エラー: {tc['id']} の失敗の仕分けの確認を始められません（何も記録していません）。{problem}", file=sys.stderr)
        return 1
    point = _failure_review_round_point(tc["id"])
    if not _check_review_round(feature, feature_id, point, args):
        return 1
    rerun_output = ""
    if dev:
        _name, component, err = _resolve_component(dev)
        cwd = REPO_ROOT / (component or {}).get("cwd", ".")
        if err or not cwd.is_dir():
            print(f"エラー: テストを再実行できません（{err or cwd}）", file=sys.stderr)
            return 1
        _passed, desc, _statuses, rerun_output = _run_check_full(cwd, component, "unit_test")
        print(f"再実行：{desc.splitlines()[0]}")
    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"failure-review-{tc['id']}.yaml"
    for old in (report_path, _invalid_report_path(report_path)):
        if old.exists():
            old.unlink()
    rc = _run_readonly_analysis(
        FACT_CHECKER_AGENT, tc["id"], _failure_review_prompt(tc, dev, test_task, rerun_output), report_path,
        reports_dir / f"failure-review-{tc['id']}-exec.yaml", "test_case_id",
        "次は、`ledger.py import-failure-review` で取り込んでください（一致すれば戻し先へ進みます。食い違えばユーザーが決めます）。",
        schema_name="failure_review_report")
    if rc == 0 and (load_yaml(report_path) or {}).get("test_case_id") != tc["id"]:
        report_path.replace(_invalid_report_path(report_path))
        print(f"エラー: 報告のtest_case_idが、対象（{tc['id']}）と違います。報告は使いません", file=sys.stderr)
        return 1
    if rc == 0:
        feature = load_entity("feature", feature_id) or feature
        _bump_round(feature, point)
        if feature_id:
            save_yaml(entity_path("feature", feature_id), feature)
    return rc


def cmd_import_failure_review(args: argparse.Namespace) -> int:
    """失敗の仕分けの確認の報告を検査し、メインセッションの仕分けと照らす。一致すれば確認済み（agreed）、食い違えば、ユーザーが決める（disagreed）。"""
    report_path = Path(args.report)
    if not report_path.exists():
        print(f"エラー: 報告が見つかりません: {report_path}", file=sys.stderr)
        return 1
    report, ok = load_report_yaml(report_path, "失敗の仕分けの確認の報告")
    if not ok:
        return 1
    errors = validate_against_schema(report, "failure_review_report", "failure_review_report")
    if errors:
        print("失敗の仕分けの確認の報告のSchema検証エラー：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    tc = load_entity("test_case", report["test_case_id"])
    failure = (tc or {}).get("failure") or {}
    if not failure or failure.get("class") not in _FAILURE_REVIEW_CLASSES:
        print(f"エラー: {report['test_case_id']} は、確認の対象の失敗（{'・'.join(_FAILURE_REVIEW_CLASSES)}）が記録されていません", file=sys.stderr)
        return 1
    missing = [r["ref"] for r in report["spec_refs"] if not _quote_found(r["ref"], r["quote"])]
    review = {"class": report["class"], "summary": report["summary"], "reviewed_by": FACT_CHECKER_AGENT, "reviewed_at": now_iso(),
              "report": str(report_path).replace("\\", "/")}
    if missing:
        review["quote_not_found_refs"] = missing
        print(f"  注意：引用が引用元に見つかりません：{'、'.join(missing)}（根拠として使う前に、設計を読み直してください）")
    if report["class"] == failure["class"] and not missing:
        review["status"] = "agreed"
        message = f"{tc['id']}：確認の仕分けが、記録した仕分け（{failure['class']}）と一致しました。戻し先（{failure.get('fix') or '-'}）へ進めます"
    elif report["class"] == failure["class"]:
        review["status"] = "disagreed"
        message = (f"{tc['id']}：仕分けは一致しましたが、確認の引用が引用元に見つかりません。ユーザーが根拠を確かめて、"
                   "`record-failure --final` で決めてください")
    else:
        review["status"] = "disagreed"
        message = (f"{tc['id']}：確認の仕分け（{report['class']}）が、記録した仕分け（{failure['class']}）と食い違います。"
                   "両方の根拠を示して、ユーザーが決めてください（決めたら `record-failure --class <仕分け> --by <STK-*> --note <理由> --final`）\n"
                   f"  確認の根拠：{report['summary'].strip()}\n  記録した理由：{failure.get('note', '-')}")
    failure["review"] = review
    tc["failure"] = failure
    save_yaml(entity_path("test_case", tc["id"]), tc)
    print(message)
    return 0
