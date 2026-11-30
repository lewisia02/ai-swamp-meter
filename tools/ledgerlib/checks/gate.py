"""承認の操作（record-gate・plan-gate・human-gate・legacy）。前提の判定は domain/gates などにある。"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.checks.audit import _test_side_waiting
from ledgerlib.domain.decisions_link import _record_decision_gate
from ledgerlib.domain.evidence import _next_evidence_num
from ledgerlib.domain.feature import _complete_task, _current_process_version, _exclude_latest_execution, _feature_process_version, _feature_scope, _is_gate_item, _is_integration, _pending_gates, _print_rework_hint, _set_feature_status, _set_task_status, _test_docs, _version_to_record_at_close
from ledgerlib.domain.gates import _is_test_code_review_gate, _test_code_review_gate_problems
from ledgerlib.domain.human_gate import _human_gate_problems, _split_arg
from ledgerlib.domain.integration import _ready_test_case_ids
from ledgerlib.domain.mutant import _accept_survivor
from ledgerlib.domain.patterns import record_overrides
from ledgerlib.domain.plan_diff import _record_approved_plan
from ledgerlib.domain.plan_gate_check import _accept_major_args, _plan_gate_problems, _plan_spec_problem
from ledgerlib.domain.plan_import import _reason_ref_exists
from ledgerlib.gitops import _current_head
from ledgerlib.integration.it_board import _print_newly_ready
from ledgerlib.reporting.report import _render_feature_report, _write_unit_spec
from ledgerlib.store import entity_path, load_entity, now_iso, save_yaml, validate_against_schema


def cmd_record_gate(args: argparse.Namespace) -> int:
    """メインセッション・人が行ったゲート確認（code-review・security-review等）の結果を、
    `verified_by: [gate]`のChecklist項目のEvidenceとして登録する。ゲートが揃えばTaskを完了にする。"""
    checklist_id = args.checklist_id
    task_id = checklist_id.rsplit("-C", 1)[0]
    task = load_entity("task", task_id)
    if task is None:
        print(f"エラー: Task {task_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    item = next((c for c in task.get("checklist", []) if c["id"] == checklist_id), None)
    if item is None:
        print(f"エラー: Checklist項目 {checklist_id} がTask {task_id} にありません", file=sys.stderr)
        return 1
    if not _is_gate_item(item):
        print(f"エラー: {checklist_id} はゲート項目ではありません（verified_by={item.get('verified_by')}）。"
              "Workerの完了報告とvalidateで判定する項目です", file=sys.stderr)
        return 1
    if task.get("status") not in ("verification", "completed"):
        print(f"エラー: Task {task_id} はstatus={task.get('status')}です。validateでWorkerの検証が"
              "合格してから（status=verification）ゲートを登録してください", file=sys.stderr)
        return 1

    # テストコードの敵対レビューのゲート：取り込み済みで、未解決の致命的・重要が無いときに限りpassedにできる
    accept_ids, accept_ref = _accept_major_args(args)
    is_tcr_gate = _is_test_code_review_gate(task, item)
    accepted_findings: dict[str, dict] = {}
    if accept_ids and not (is_tcr_gate and args.result == "passed"):
        print("エラー: --accept-majorは、テストコードの敵対レビューのゲートを passed にするときにだけ指定できます", file=sys.stderr)
        return 1
    if is_tcr_gate and args.result == "passed" and task.get("status") != "completed":
        problems, open_blocking = _test_code_review_gate_problems(task, load_entity("feature", task["feature_id"]) or {}, accept_ids)
        unknown = sorted(accept_ids - set(open_blocking))
        if unknown:
            problems.append(f"--accept-majorに指定されたIDが、このTest Taskの未解決の致命的・重要の指摘ではありません: {', '.join(unknown)}")
        if accept_ids and not (accept_ref.startswith("TBD-") and _reason_ref_exists(accept_ref)):
            problems.append("--accept-majorには、未決事項・意思決定管理表に登録したTBD-*を --accept-major-ref で指定してください"
                            f"（指定：{accept_ref or '無し'}）")
        if accept_ids and not getattr(args, "by", None):
            problems.append("--accept-majorには、受け入れた人（--by。ユーザーだけが行う）が必要です")
        if problems:
            print(f"エラー: {checklist_id}（テストコードの敵対レビューのゲート）はpassedにできません。", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            return 1
        accepted_findings = {i: open_blocking[i] for i in sorted(accept_ids)}

    evd_id = f"EVD-{_next_evidence_num():03d}"
    evidence = {
        "evidence_id": evd_id,
        "claim": checklist_id,
        "subject_revision": _current_head() or "HEAD",
        "method": args.method,
        "source": args.source,
        "result": args.result,
        "artifact_refs": args.artifact or [],
        "validity": "valid",
        "related_checklist_id": checklist_id,
    }
    errors = validate_against_schema(evidence, "evidence", f"evidence {evd_id}")
    if errors:
        print("Evidenceのschema検証エラー：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    save_yaml(entity_path("evidence", evd_id), evidence)
    print(f"Evidence {evd_id} を登録しました（{checklist_id}: {args.result}）")
    for rid, rf in accepted_findings.items():
        rf.update({"status": "accepted", "accepted_by": args.by, "accepted_at": now_iso(), "accepted_ref": accept_ref})
        save_yaml(entity_path("review_finding", rid), rf)
        print(f"  重要の指摘 {rid} を受け入れました（{args.by}、{accept_ref}）")

    if task.get("status") == "completed":
        return 0
    if args.result != "passed":
        if is_tcr_gate:
            _exclude_latest_execution(task["id"])
        _set_task_status(task, "failed")
        print(f"=== Task {task_id}: failed（ゲート {checklist_id} が{args.result}） ===")
        return 1
    pending = _pending_gates(task)
    if pending:
        print(f"残りのゲート: {', '.join(pending)}（status=verificationのまま）")
        return 0
    if _test_side_waiting(task):
        print(f"=== Task {task_id}: ゲートは揃いましたが、テスト側の直し待ちです（status=verificationのまま）。"
              "testerが対のテストファイルのlint・型を直し、`ledger.py validate`をやり直すと完了します ===")
        return 0
    _complete_task(task)
    print(f"=== Task {task_id}: completed ===")
    return 0


def cmd_plan_gate(args: argparse.Namespace) -> int:
    """単体テスト仕様書・実装チェックリストに対する人の判断を記録する。承認でexecuting（Taskを実行できる）へ。
    承認は、人が明言した場合に限って実行する（AIの判断で実行しない）。"""
    feature_id = args.feature_id
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if feature.get("status") != "planning":
        print(f"エラー: Feature {feature_id} はstatus={feature.get('status')}です。計画中（planning）に限り記録できます", file=sys.stderr)
        return 1
    check_only = bool(getattr(args, "check", False))
    if not check_only and not args.by:
        print("エラー: --approve・--reject には --by（判断した人）が必要です", file=sys.stderr)
        return 1
    accept_major_ids, accept_major_ref = _accept_major_args(args)
    spec_problem = _plan_spec_problem(feature_id, feature)
    if spec_problem and not check_only:
        print(f"エラー: {spec_problem}", file=sys.stderr)
        return 1
    if not args.approve and (args.confirm_decision or args.exempt_decision or accept_major_ids) and not check_only:
        print("エラー: --confirm-decision・--exempt-decision・--accept-majorは--approveと一緒にのみ指定できます", file=sys.stderr)
        return 1
    confirm_ids: list[str] = []
    exempt_ids: list[str] = []
    blocking_all: dict[str, dict] = {}
    if args.approve or check_only:
        problems, confirm_ids, exempt_ids, blocking_all = _plan_gate_problems(feature_id, feature, args, spec_problem)
        if check_only:
            if problems:
                print(f"Feature {feature_id}：計画の承認の前提を満たしていません（記録はしていない）。")
                for p in problems:
                    print(f"  - {p}")
                return 1
            print(f"Feature {feature_id}：計画の承認の前提を満たしています（記録はしていない）。ユーザーに承認を求められます")
            return 0
        if problems:
            print("エラー: 承認の前提を満たしていません。", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            return 1

    gate = {"decision": "approved" if args.approve else "rejected", "decided_by": args.by,
            "decided_at": now_iso(), "plan_version": feature.get("plan_version")}
    if args.note:
        gate["note"] = args.note
    if args.approve:
        _record_decision_gate(feature, gate, args, confirm_ids, exempt_ids, "plan-gate")
        _record_approved_plan(feature_id, feature, gate)
    feature.setdefault("plan_gates", []).append(gate)

    if args.approve:
        for rid in sorted(accept_major_ids):
            rf = blocking_all[rid]
            rf.update({"status": "accepted", "accepted_by": args.by, "accepted_at": now_iso(), "accepted_ref": accept_major_ref})
            save_yaml(entity_path("review_finding", rid), rf)
            print(f"  重要の指摘 {rid} を受け入れました（{args.by}、{accept_major_ref}）")
        # 新しい計画の周期が始まるので、レビューの地点ごとの周回の数を0に戻す
        feature.pop("review_rounds", None)
        _set_feature_status(feature, "executing")
        # 結合テストへ送る観点（deferred）は、仕様書4章を人が承認したことで承認されたものとする
        _, _, _, tcs = _feature_scope(feature_id)
        for tc in tcs:
            if tc.get("applicability") == "deferred" and not tc.get("deferred_approver"):
                tc["deferred_approver"] = args.by
                save_yaml(entity_path("test_case", tc["id"]), tc)
    save_yaml(entity_path("feature", feature_id), feature)
    if args.approve:
        path = _write_unit_spec(feature_id, "approved")
        print(f"{_test_docs(feature_id)['spec']}を承認済みに更新しました: {path}")
    print(f"Feature {feature_id}: 計画 {gate['decision']}（status={feature['status']}）")
    return 0


def cmd_legacy(args: argparse.Namespace) -> int:
    """現在より古い手順の版で閉じたFeatureの扱いを、判断者つきで記録する。
    --accept：旧手順のまま受け入れる（状態はclosedのまま）。
    --retrofit：新しい手順で後付けの検証をする（planningへ戻し、後付けのTest Task等を計画する）。
    判断は、人が明言した場合に限って記録する（AIの判断で実行しない）。"""
    feature_id = args.feature_id
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    current = _current_process_version()
    closed_under = _feature_process_version(feature)
    if feature.get("status") != "closed" or closed_under >= current:
        print(f"エラー: Feature {feature_id} は、現在より古い手順の版で閉じたFeatureではありません"
              f"（status={feature.get('status')}、手順の版={closed_under}、現在の版={current}）", file=sys.stderr)
        return 1
    decision = "accepted" if args.accept else "retrofit"
    feature["legacy"] = {
        "decision": decision,
        "decided_by": args.by,
        "decided_at": now_iso(),
        "closed_under_process_version": closed_under,
        "reason": args.reason,
    }
    if args.retrofit:
        _set_feature_status(feature, "planning", replan=True)
    save_yaml(entity_path("feature", feature_id), feature)
    if args.accept:
        print(f"Feature {feature_id}: 旧手順（版{closed_under}）のまま受け入れました（status=closed）")
    else:
        print(f"Feature {feature_id}: 後付けで検証します（status=planning）。run-test-analysis（独立分析）→ test-plannerで後付けのTest Task"
              "（test_mode: retrofit）を計画 → unit-spec → plan-gate と、通常どおり進めてください")
    return 0


def cmd_human_gate(args: argparse.Namespace) -> int:
    """人が提出物（`report`の出力）を読んで下した判断を記録する。承認ならclosed、差し戻しならrework。
    承認は、人が明言した場合に限って実行する（AIの判断で実行しない）。"""
    feature_id = args.feature_id
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if feature.get("status") != "human_review":
        print(f"エラー: Feature {feature_id} はstatus={feature.get('status')}です。"
              "Reviewerの判定がapprovedで登録された後（human_review）に限り記録できます", file=sys.stderr)
        _print_rework_hint(feature, feature_id, error=True)
        return 1

    accept_major_ids, _ = _accept_major_args(args)
    if (_split_arg(args, "accept_unverified") or accept_major_ids or _split_arg(args, "accept_survivor") or _split_arg(args, "override_pattern")
            or args.override_reason or args.confirm_decision or args.exempt_decision) and not args.approve:
        print("エラー: --accept-unverified・--accept-major・--accept-survivor・--override-pattern・--override-reason・--confirm-decision・--exempt-decisionは--approveと一緒にのみ指定できます", file=sys.stderr)
        return 1

    confirm_ids: list[str] = []
    exempt_ids: list[str] = []
    if args.approve:
        problems, acc = _human_gate_problems(feature_id, feature, args)
        confirm_ids, exempt_ids = acc["confirm"], acc["exempt"]
        if problems:
            print("エラー: 承認の前提を満たしていません。", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            return 1
        # 承認の前提を満たしたので、受け入れを記録する（前提を満たさないときは何も書き換えない）
        for rid in sorted(acc["unverified"]):
            rf = acc["unverified_all"][rid]
            if rf.get("status") != "open":
                continue
            rf["status"] = "accepted"
            rf["accepted_by"] = args.by
            rf["accepted_at"] = now_iso()
            save_yaml(entity_path("review_finding", rid), rf)
            print(f"  確認できなかった項目 {rid} を受け入れました（{args.by}）")
        for rid in sorted(acc["major"]):
            rf = acc["blocking_all"][rid]
            rf["status"] = "accepted"
            rf["accepted_by"] = args.by
            rf["accepted_at"] = now_iso()
            rf["accepted_ref"] = acc["major_ref"]
            save_yaml(entity_path("review_finding", rid), rf)
            print(f"  重要の指摘 {rid} を受け入れました（{args.by}、{acc['major_ref']}）")
        for mid in sorted(acc["survivors"]):
            _accept_survivor(acc["survivor_entities"][mid], args.by, acc["survivor_ref"])
            print(f"  生き残った変異 {mid} を受け入れました（{args.by}、{acc['survivor_ref']}）")
        record_overrides(acc["overrides"], feature_id, args.by, acc["override_reason"])
        for pattern_id in sorted(acc["overrides"]):
            print(f"  同じ型の2回目の止め {pattern_id} を越えました（{args.by}）")

    decision = "approved" if args.approve else "rejected"
    ready_before = _ready_test_case_ids() if args.approve and not _is_integration(feature_id) else None
    _set_feature_status(feature, "closed" if args.approve else "rework")
    if args.approve:
        feature["process_version"] = _version_to_record_at_close(feature, feature_id)
    feature["human_gate"] = {
        "decision": decision,
        "decided_by": args.by,
        "decided_at": now_iso(),
        "subject_revision": _current_head() or "HEAD",
    }
    if args.note:
        feature["human_gate"]["note"] = args.note
    if args.approve:
        _record_decision_gate(feature, feature["human_gate"], args, confirm_ids, exempt_ids, "human-gate")
    save_yaml(entity_path("feature", feature_id), feature)
    if args.approve:
        # 承認時点の提出物を、テスト結果（単体はDOC-F5-002、結合テスト計画はDOC-F6-002）のスナップショットとしてdocs/へ残す
        docs = _test_docs(feature_id)
        docs["dir"].mkdir(parents=True, exist_ok=True)
        result_path = docs["dir"] / docs["result_file"]
        result_path.write_text(_render_feature_report(feature_id), encoding="utf-8")
        print(f"{docs['result']}を保存しました: {result_path}")
    print(f"Feature {feature_id}: {decision}（status={feature['status']}）")
    _print_rework_hint(feature, feature_id)
    if ready_before is not None:
        _print_newly_ready(ready_before, f"{feature_id}の完了")
    return 0
