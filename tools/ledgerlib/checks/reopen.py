"""完了済みのTest Taskの開き直し（reopen-test-task）。

テストコードだけの不備（型・ライブラリの使い方・取り込み方など）を、計画を取り直さず（Featureをplanningに戻さず、敵対検証・再承認なしで）、
testerの再実行で直すための道。開き直せるのは、失敗の仕分けで人・確認役が既に「テスト側の不備」と決めたものだけで、
Test Case（期待結果）を変える直しは、この道を使えない（計画の取り直しの道）。状態はTaskだけをcompleted→failedにし、
Featureの状態・計画の版は変えない。人の明言は要らない（仕分けの時点で、人・確認役が判断済みのため）。"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.checks.audit import _test_side_waiting
from ledgerlib.domain.evidence import _mark_stale
from ledgerlib.domain.feature import _is_gate_item, _paired_dev_tasks, _set_task_status
from ledgerlib.store import _all_entities, load_entity, now_iso


# 開き直しの理由にできる失敗の仕分け：テスト側の静的検査、または、確認が一致した・ユーザーが決めたテスト不良
_DECIDED_REVIEW_STATUSES = ("agreed", "decided_by_user")


def _failure_qualifies(test_case: dict) -> bool:
    failure = test_case.get("failure") or {}
    if failure.get("class") == "test_static":
        return True
    return failure.get("class") == "test_defect" and (failure.get("review") or {}).get("status") in _DECIDED_REVIEW_STATUSES


def _reopen_errors(task: dict, refs: list[str]) -> list[str]:
    task_id = task["id"]
    if not task_id.startswith("TST-") or task_id.startswith("TST-INT-"):
        return [f"{task_id} は単体のTest Task（TST-*）ではありません（結合テストのTaskは対象外）"]
    if task.get("status") != "completed":
        return [f"Task {task_id} は status={task.get('status')} です。開き直せるのは、完了済み（completed）のTest Taskだけです"
                "（failedなら、そのまま run・validate で再実行できます）"]
    feature = load_entity("feature", task.get("feature_id") or "")
    if feature is None or feature.get("status") != "executing":
        return [f"Feature {task.get('feature_id')} が実行中（executing）ではありません（status={(feature or {}).get('status')}）。"
                "開き直しは、実行中のFeatureの中だけで使えます"]
    verified = {ref for item in task.get("checklist") or [] for ref in item.get("verified_by") or []}
    errors = [f"{ref} は、Task {task_id} のchecklistの verified_by にありません（別のTaskのテストは、このTaskでは直せません）"
              for ref in refs if ref not in verified]
    if errors:
        return errors
    paired = _paired_dev_tasks(task_id)
    side_waiting = any(_test_side_waiting(dev) for dev in paired)
    for ref in refs:
        test_case = load_entity("test_case", ref)
        if test_case is None:
            errors.append(f"Test Case {ref} がLedgerに存在しません")
        elif not (_failure_qualifies(test_case) or side_waiting):
            failure = test_case.get("failure") or {}
            errors.append(f"{ref} の失敗は、開き直せる仕分けではありません（class={failure.get('class') or '記録なし'}、"
                          f"確認={(failure.get('review') or {}).get('status') or '記録なし'}）。開き直せるのは、test_static、"
                          "確認が一致した（agreed）かユーザーが決めた（decided_by_user）test_defect、"
                          "または対のDev Taskがテスト側の直し待ち（test_side_check=ng）のときだけです。"
                          "期待結果・契約・設計の側を直す場合は、計画の取り直しの道（import-plan）を使ってください")
    for dev in paired:
        in_flight = dev.get("status") == "running" or (dev.get("status") == "verification" and not _test_side_waiting(dev))
        if in_flight:
            errors.append(f"対のDev Task {dev['id']} が status={dev.get('status')} です。実行中・検証中の作業の前提が変わるため、"
                          "終わってから開き直してください")
    return errors


def _stale_gate_evidence(task: dict, refs: list[str]) -> list[str]:
    """開き直したTaskのゲート項目のvalidなEvidenceをstaleにする。開き直す前のレビューの合格を、直した後のテストに使わないため。
    理由に `..HEAD` を含めない（`carry-over` は `stale` の変更検知の形だけを引き継ぐので、ゲートをやり直すまで残る）。"""
    gate_ids = {item["id"] for item in task.get("checklist") or [] if _is_gate_item(item)}
    changed = []
    for e in _all_entities("evidence"):
        if e.get("related_checklist_id") in gate_ids and e.get("validity") == "valid":
            _mark_stale(e, f"Taskの開き直し（{', '.join(refs)}）で、テストコードを直すため。ゲートをやり直す")
            changed.append(e["evidence_id"])
    return changed


def cmd_reopen_test_task(args: argparse.Namespace) -> int:
    task = load_entity("task", args.task_id)
    if task is None:
        print(f"エラー: Task {args.task_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    refs = [r.strip() for r in args.reason_ref.split(",") if r.strip()]
    if not refs:
        print("エラー: --reason-ref には、直す理由になった単体のTest Case（UT-*）を1つ以上指定してください", file=sys.stderr)
        return 1
    errors = _reopen_errors(task, refs)
    if errors:
        for e in errors:
            print(f"エラー: {e}", file=sys.stderr)
        print("何も記録していません。", file=sys.stderr)
        return 1
    task["reopen_history"] = [*(task.get("reopen_history") or []), {"reason_refs": refs, "reopened_at": now_iso()}]
    _set_task_status(task, "failed")       # 遷移を検証してから、履歴ごと保存する
    staled = _stale_gate_evidence(task, refs)
    print(f"Task {task['id']}: 開き直しました（status=failed。理由：{', '.join(refs)}。Featureの状態・計画の版は変えていません）")
    if staled:
        print(f"  ゲート項目のEvidenceをstaleにしました：{', '.join(staled)}（validateの後に、ゲートをやり直してください）")
    print(f"  次は、Task の枝 feature/{task['id']} が主ブランチの先頭を含んでいなければ載せ直してから（台帳の記録は先に主ブランチでコミット）、"
          f"主ブランチで `ledger.py run {task['id']}` を実行し（run が Task の枝へ移ります）、"
          f"終わったら、その枝の上で `ledger.py validate {task['id']}` で検証してください（`ledger.py cycle {task['id']} --retry` でも回せます）")
    return 0
