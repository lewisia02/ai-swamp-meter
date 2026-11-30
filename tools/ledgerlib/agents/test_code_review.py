"""テストコードの敵対レビュー（run-test-code-review：test-code-adversary のヘッドレス実行、import-test-code-review）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from ledgerlib.agents.common import _invalid_report_path, _run_readonly_analysis
from ledgerlib.domain.decisions_link import _decision_ref_ids, _describe_decision, _fu_decision_refs, _referenced_decisions, _test_case_decision_refs
from ledgerlib.domain.feature import _is_unit_test_first_task, _item_test_case_ids, _task_test_files
from ledgerlib.domain.review import (
    TEST_CODE_REVIEW_POINT, _bump_round, _check_review_round, _finding_from_report, _quote_found, _record_imported_report,
    _report_already_imported, _test_code_review_round_point,
)
from ledgerlib.gitops import _task_branch_head, _task_branch_problem
from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import _all_entities, _next_number, entity_path, load_entity, load_report_yaml, load_yaml, now_iso, save_yaml, validate_against_schema


TEST_CODE_RULES_PATH = ".claude/rules/tests.md"


def _test_code_rules_lines() -> list[str]:
    """依頼文に入れる、テストコードの規則（土台）の本文。規則に反する書き方（差し替え対象の取り込み方・ライブラリの内部への依存・既存のテストと違う
    書き方）は、設計との食い違いでなくても、実装の後まで見つからず、Taskを誤って失敗にする。定義への言及だけでは読まれないため、本文を渡す。
    読めないときは、黙って省かず、確かめられなかった範囲として報告させる。"""
    head = (f"## テストコードの規則（{TEST_CODE_RULES_PATH}。この規則に反する書き方も、攻撃の対象。反する箇所は、規則の文を`spec_refs`の`quote`に、"
            f"`ref`を「{TEST_CODE_RULES_PATH} の見出し」にして、`off_contract`で挙げる）")
    try:
        text = (REPO_ROOT / TEST_CODE_RULES_PATH).read_text(encoding="utf-8")
    except OSError as e:
        return [head, f"（{TEST_CODE_RULES_PATH} を読めませんでした：{e}。この観点は確かめられなかったものとして、`kind: unverified`の指摘にしてください）", ""]
    if text.startswith("---"):                    # 先頭の設定（どのファイルに読み込むか）は、レビュアーに要らない
        parts = text.split("---", 2)
        text = parts[2] if len(parts) == 3 else text
    return [head, text.strip(), ""]


def _test_code_review_prompt(task: dict) -> str:
    """依頼文は台帳から固定で作る（メインセッションが書かない。既知の指摘・敵対検証の報告・見立てを入れないため）。"""
    fus = [fu for fu in (load_entity("functional_unit", i) for i in task.get("functional_units") or []) if fu]
    case_ids = sorted({v for item in task.get("checklist") or [] for v in _item_test_case_ids(item)})
    cases = [tc for tc in (load_entity("test_case", i) for i in case_ids) if tc]
    paired = [t for t in _all_entities("task") if str(t.get("id", "")).startswith("DEV-") and task["id"] in (t.get("depends_on") or [])]
    ref_ids = _decision_ref_ids({r for fu in fus for r in _fu_decision_refs(fu)} | {r for tc in cases for r in _test_case_decision_refs(tc)})
    decisions, decisions_note = _referenced_decisions(ref_ids)
    lines = [
        "あなたはtest-code-adversaryです。定義（.claude/agents/test-code-adversary.md）の手順に従い、次のTest Taskのテストコードを、"
        "承認したTest Caseと設計に照らして攻撃してください。",
        "", f"## 対象Test Task: {task['id']}", yaml.dump(task, allow_unicode=True, sort_keys=False),
        "## テストファイル（これを読む。製品コードは読めません）", *([f"- {f}" for f in _task_test_files(task)] or ["（見つかりません）"]), "",
        "## 承認したTest Case（正解の基準。テストコードがこれより弱い・違う点を探す）",
    ]
    lines += [yaml.dump(tc, allow_unicode=True, sort_keys=False) for tc in cases] or ["（無し）"]
    lines.append("## 対応するFunctional Unit")
    lines += [yaml.dump(fu, allow_unicode=True, sort_keys=False) for fu in fus] or ["（無し）"]
    lines.append("## 接点の契約（対になるDev Taskの`interface_contract`。テストコードは、ここにある要素だけを使う）")
    contracts = [{"task": t["id"], "allowed_scope": t.get("allowed_scope"), "interface_contract": t["interface_contract"]}
                 for t in sorted(paired, key=lambda t: t["id"]) if t.get("interface_contract")]
    lines += [yaml.dump(c, allow_unicode=True, sort_keys=False) for c in contracts] or ["（契約は書かれていません）"]
    if decisions or decisions_note:
        lines += ["## 参照されている決定（未決事項・意思決定管理表。設計書と同じく正として扱う）", ""]
        lines += [f"- {_describe_decision(d)}" for d in sorted(decisions, key=lambda d: d["id"])]
        lines += [decisions_note] if decisions_note else []
        lines.append("")
    lines += _test_code_rules_lines()
    lines += ["## 出力",
              f"応答の最後に、定義の形のYAMLのコードブロックを1つだけ含めてください（task_idは {task['id']}）。指摘の種類・重大度は、定義の語彙をそのまま使ってください。"
              "指摘が無ければ findings: [] にしてください。"]
    return "\n".join(lines)


def cmd_run_test_code_review(args: argparse.Namespace) -> int:
    """test-code-adversaryをheadless実行する（テストコードの敵対レビュー、段5a）。失敗確認の済んだ（verification）テスト先行のTest Taskだけ。
    製品コード・過去の指摘・他のレビューの報告は、Hookが読み取りを拒否する。"""
    task = load_entity("task", args.task_id)
    if task is None:
        print(f"エラー: Task {args.task_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if not _is_unit_test_first_task(task):
        print(f"エラー: {args.task_id} は、テストコードの敵対レビューの対象ではありません"
              "（対象は、単体のTest Task（TST-*）のうち、テスト先行のもの。後付け・結合テストは対象外）", file=sys.stderr)
        return 1
    if task.get("status") != "verification":
        print(f"エラー: Task {args.task_id} はstatus={task.get('status')}です。テストコードの敵対レビューは、validateで失敗確認が合格した後"
              "（status=verification）に行います", file=sys.stderr)
        return 1
    problem = _task_branch_problem(args.task_id)
    if problem:
        print(f"エラー: Task {args.task_id} のテストコードの敵対レビューを始められません（何も記録していません）。{problem}", file=sys.stderr)
        return 1
    feature = load_entity("feature", task["feature_id"]) or {}
    if not _check_review_round(feature, task["feature_id"], _test_code_review_round_point(args.task_id), args):
        return 1
    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"test-code-review-{args.task_id}.yaml"
    for old in (report_path, _invalid_report_path(report_path)):
        if old.exists():
            old.unlink()
    rc = _run_readonly_analysis(
        "test-code-adversary", args.task_id, _test_code_review_prompt(task), report_path,
        reports_dir / f"test-code-review-{args.task_id}-exec.yaml", "findings",
        "次は、指摘を1件ずつ、対象のテストコードと設計を読み直して事実を確かめ、重大度を確定してから、import-test-code-reviewで取り込み、"
        "triage-adversaryで仕分けてください。", schema_name="test_code_review_report")
    if rc == 0 and (load_yaml(report_path) or {}).get("task_id") != args.task_id:
        report_path.replace(_invalid_report_path(report_path))
        print(f"エラー: 報告のtask_idが、対象（{args.task_id}）と違います。報告は使いません", file=sys.stderr)
        return 1
    return rc


def cmd_import_test_code_review(args: argparse.Namespace) -> int:
    """テストコードの敵対レビューの報告を検査し、指摘を台帳に登録する。周回はTest Task単位で数える。"""
    report_path = Path(args.report)
    if not report_path.exists():
        print(f"エラー: 報告が見つかりません: {report_path}", file=sys.stderr)
        return 1
    report, ok = load_report_yaml(report_path, "テストコードの敵対レビューの報告")
    if not ok:
        return 1
    errors = validate_against_schema(report, "test_code_review_report", "test_code_review_report")
    if errors:
        print("テストコードの敵対レビューの報告のSchema検証エラー：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    task = load_entity("task", report["task_id"])
    if task is None or not _is_unit_test_first_task(task):
        print(f"エラー: {report['task_id']} は、テストコードの敵対レビューの対象のTest Taskではありません", file=sys.stderr)
        return 1
    feature_id = task["feature_id"]
    feature = load_entity("feature", feature_id) or {}
    if _report_already_imported(feature, report):
        return 0
    if task.get("status") != "verification":
        print(f"エラー: Task {report['task_id']} はstatus={task.get('status')}です。失敗確認が合格した後（status=verification）に取り込みます", file=sys.stderr)
        return 1
    next_num = _next_number("review_finding", "RVF")
    registered = []
    for f in report.get("findings", []):
        rvf_id = f"RVF-{next_num:03d}"
        next_num += 1
        item = _finding_from_report(f)
        missing = [r["ref"] for r in f.get("spec_refs") or [] if not _quote_found(r["ref"], r["quote"])]
        if missing:
            item["quote_not_found"] = True
            item["quote_not_found_refs"] = missing
        item.update({"id": rvf_id, "feature_id": feature_id, "task_id": task["id"], "status": "open",
                     "review_point": TEST_CODE_REVIEW_POINT})
        save_yaml(entity_path("review_finding", rvf_id), item)
        registered.append(rvf_id)
        mark = "　**引用が引用元に見つからない**：" + "、".join(missing) if missing else ""
        print(f"  Review Finding {rvf_id} を登録しました（{f['kind']}, {f['severity']}）{mark}")
    _bump_round(feature, _test_code_review_round_point(task["id"]))
    notes = [str(n) for n in report.get("notes") or []]
    if notes:
        # notesは指摘ではない（Test Case自体の弱さなど、段3aの扱いに戻すもの）が、捨てるとメインセッションに届かない。見せて、Featureに残す
        feature.setdefault("test_code_review_notes", {}).setdefault(task["id"], []).append({"at": now_iso(), "notes": notes})
        print("  レビュアーのnotes（指摘ではないが、判断が要る。Test Case自体の弱さなら、段3aの扱いに戻す）：")
        for n in notes:
            print(f"    - {n}")
    _record_imported_report(feature, report, "import-test-code-review", registered)
    # どの版のテストコードをレビューしたか（指摘0件でも残す。cycle が同じ版を二度レビューしないため）
    task["test_code_review"] = {"reviewed_revision": _task_branch_head(task["id"]), "reviewed_at": now_iso(), "findings": len(registered)}
    save_yaml(entity_path("task", task["id"]), task)
    save_yaml(entity_path("feature", feature_id), feature)
    print(f"Task {task['id']}：テストコードの敵対レビューの指摘 {len(registered)}件を登録しました。"
          "1件ずつ事実を確かめてから triage-adversary で仕分けてください（致命的・重要が解消されるまでゲートは通りません）")
    return 0
