"""Evidence の判定と登録（Checklist の項目ごとの Evidence、Test Case の実行結果の記録、感度確認の無効化）。"""
from __future__ import annotations

import re

from ledgerlib.domain.feature import _blind_worker, _is_gate_item, _is_retrofit, _item_test_case_ids, _reopen_impl_present
from ledgerlib.gitops import _current_head
from ledgerlib.store import _all_entities, _next_number, entity_path, load_entity, now_iso, save_yaml
from ledgerlib.vocab import TEST_MODE_RETROFIT, TEST_MODE_TEST_FIRST, _TEST_RESULT_CHECKS


def _required_items_without_valid_evidence(feature_id: str) -> list[tuple[str, str, list[str]]]:
    """完了したTaskの必須Checklist項目のうち、validなEvidenceが1件も無いものを返す。
    返す値は (Task ID, Checklist ID, その項目のstaleなEvidence ID)。staleが空ならEvidenceがそもそも無い。
    Checklistを作業の正とし、「[ ]が1つも残っていない」ことを機械的に確かめるための検査。"""
    evidence_by_item: dict[str, list[dict]] = {}
    for e in _all_entities("evidence"):
        evidence_by_item.setdefault(e.get("related_checklist_id"), []).append(e)
    missing = []
    for task in sorted(_all_entities("task"), key=lambda t: t["id"]):
        if task.get("feature_id") != feature_id or task.get("status") != "completed":
            continue
        for item in task.get("checklist", []):
            if not item.get("required", True):
                continue
            evidence = evidence_by_item.get(item["id"], [])
            if any(e.get("validity") == "valid" for e in evidence):
                continue
            missing.append((task["id"], item["id"], [e["evidence_id"] for e in evidence if e.get("validity") == "stale"]))
    return missing


def _mark_stale(evidence: dict, reason: str) -> None:
    """Evidenceをstaleにして保存する（旧Evidenceは消さず、監査記録として残す。ledger_rules.yaml evidence_lifecycle）。
    `carry-over` は、理由が `ledger.py stale` の変更検知の形（`..HEAD` を含む）のものだけを引き継ぐ。"""
    evidence["validity"] = "stale"
    evidence["stale_reason"] = reason
    save_yaml(entity_path("evidence", evidence["evidence_id"]), evidence)


def _describe_missing_evidence(missing: list[tuple[str, str, list[str]]]) -> str:
    return ", ".join(
        f"{item_id}（staleのみ: {', '.join(stale_ids)}）" if stale_ids else f"{item_id}（Evidenceなし）"
        for _, item_id, stale_ids in missing
    )


def _find_test_case_matches(test_case_id: str, node_statuses: dict[str, str]) -> list[str]:
    """Test Case ID（例：UT-XXX）をテスト名に含むノードを探す。関数名にハイフンを使えない
    ランナー（pytest等）では`UT_XXX`、テスト名を文字列で書くランナー（Vitest等）では`UT-XXX`でもよい。
    前後が数字でないことを確認する（UT-001がUT-0010に誤一致しないように）。"""
    prefix, num = test_case_id.split("-", 1)
    pattern = re.compile(rf"(?<![0-9A-Za-z]){prefix}[-_]{num}(?![0-9])")
    return [node for node in node_statuses if pattern.search(node)]


def _check_checklist(
    task: dict, report: dict, node_statuses: dict[str, str] | None = None,
    accept_error_ids: set[str] | None = None,
) -> tuple[bool, list[str], dict[str, str]]:
    """3つ目の戻り値（confirmed_test_cases）は、確認できたTest Case ID -> 確認の種類
    （"red"＝テスト先行で実装前の失敗を確認、"passed"＝実装後の成功を確認、
    "retrofit"＝既存の実装に後付けしたテストの成功を確認、"reopen_passed"＝開き直して直したテストの、既に入っている実装に対する成功を確認）の対応表。
    cmd_validateがTest Case（Coverage Matrix）を更新するのに使う。"""
    checklist = {c["id"]: c for c in task.get("checklist", [])}
    results = {r["checklist_id"]: r for r in report.get("checklist_results", [])}
    completion_checks = task.get("completion_checks") or []
    is_test_task = task["id"].startswith("TST-")
    retrofit = is_test_task and _is_retrofit(task)
    # Test Task（テスト先行）はTDDの赤：対象のTest Caseが実行されて「失敗する」ことを求める。
    # Test Task（後付け）と、テストを実行するDev Taskは「通る」ことを求める。
    # 開き直したTest Task（reopen-test-task）で、対の実装が既に入っているときは、後付けと同じく「通る」ことを求める（失敗確認は
    # 開き直す前に済んでいる）。実装がまだ無いときは、今までどおり赤を求める。
    reopened_with_impl = is_test_task and not retrofit and _reopen_impl_present(task)
    require_red = is_test_task and not retrofit and not reopened_with_impl
    require_passed = retrofit or reopened_with_impl or (not is_test_task and any(c in _TEST_RESULT_CHECKS for c in completion_checks))
    blind = (not is_test_task) and _blind_worker(task)
    node_statuses = node_statuses or {}
    accept_error_ids = accept_error_ids or set()
    confirmed_test_cases: dict[str, str] = {}

    detail = []
    ok = True
    for cid, item in checklist.items():
        if not item.get("required", True):
            continue
        if _is_gate_item(item):
            detail.append(f"{cid}: ゲート項目（Workerの報告では判定しない。record-gateで登録する）")
            continue
        r = results.get(cid)
        if r is None:
            detail.append(f"{cid}: 完了報告に無い（必須項目）")
            ok = False
            continue

        test_case_ids = _item_test_case_ids(item)

        reported = r.get("status")
        if test_case_ids and reported == "implemented":
            # テストを見ない・実行しないWorker（版3）は、テストで確かめる項目を「設計どおりに実装した」と報告する。
            # 合否は、満たしたという自己申告ではなく、テストの結果で決める（下の照合）。根拠が無い申告は認めない
            if not blind:
                detail.append(f"{cid}: implementedは、テストを見ない・実行しないWorker（手順の版3）の状態です。この版では、"
                              "テストを実行して確かめた項目は satisfied で報告します（不合格）")
                ok = False
                continue
            if not r.get("evidence"):
                detail.append(f"{cid}: implementedだが、設計どおりに実装した根拠（code_symbol・git_diff）が無い（不合格）")
                ok = False
                continue
            reported = "satisfied"
        if test_case_ids and reported != "satisfied":
            # Workerが自己申告の時点でnot_satisfied／not_applicableとしている場合は、
            # テスト結果照合を試みずそのまま不合格・必須項目として扱う（自己申告の
            # 「失敗」を機械照合で勝手に覆さない）。
            detail.append(f"{cid}: {r.get('status')}（不合格）")
            ok = False
            continue

        if test_case_ids:
            # Test Case IDマーカーとテスト結果で照合する（Workerの自己申告のみに依らない）。
            missing = []
            not_passed = []
            not_red = []
            for tc_id in test_case_ids:
                matches = _find_test_case_matches(tc_id, node_statuses)
                if not matches:
                    missing.append(tc_id)
                    continue
                statuses = {node_statuses.get(m) for m in matches if m in node_statuses}
                if require_passed and (not statuses or statuses != {"PASSED"}):
                    not_passed.append(f"{tc_id}（{','.join(sorted(s for s in statuses if s))}）")
                if require_red:
                    # 既定はFAILEDのみを「実装前に失敗する」の確認として認める。ERRORは収集エラー・
                    # 環境不備（DB未起動等）でも出るため、人が理由を添えて明示的に認めたときだけ通す
                    # （--accept-error）。
                    red_accepted = {"FAILED"} | ({"ERROR"} if tc_id in accept_error_ids else set())
                    if not statuses or not statuses <= red_accepted:
                        note = "" if tc_id in accept_error_ids else "（ERRORは既定では認めない。--accept-errorで理由付きの人の承認が必要）"
                        not_red.append(f"{tc_id}（{','.join(sorted(s for s in statuses if s)) or '実行結果なし'}）{note}")
            if missing or not_passed or not_red:
                reasons = []
                if missing:
                    reasons.append(f"テスト未検出: {', '.join(missing)}")
                    # テスト名を持たないERROR（classname::nameの形でない）は、ファイル単位の収集エラー。
                    # ランナーによっては1ファイルの収集エラーで全体が実行されず、他のテストも未検出になる。
                    collect_errors = [n for n, st in node_statuses.items() if st == "ERROR" and "::" not in n]
                    if collect_errors:
                        reasons.append(f"収集エラーのファイル（これが原因で他のテストも実行されていない可能性）: {', '.join(collect_errors)}")
                if not_passed:
                    reasons.append(f"未passed: {', '.join(not_passed)}")
                if not_red:
                    reasons.append(
                        "実装前なのに失敗しない（何も確かめていないテストか、既に実装がある。"
                        f"収集はできて実行時に失敗する書き方にする）: {', '.join(not_red)}"
                    )
                detail.append(f"{cid}: 不合格（{'; '.join(reasons)}）")
                ok = False
                continue
            if retrofit:
                how, kind = "既存の実装に対して通ることを（後付け。失敗確認なし）", "retrofit"
            elif reopened_with_impl:
                how, kind = "既存の実装に対して通ることを（開き直し。失敗確認は開き直す前に済み）", "reopen_passed"
            elif require_red:
                how, kind = "実装前に失敗することを", "red"
            elif require_passed:
                how, kind = "passedで", "passed"
            else:
                how, kind = "", "collected"
            detail.append(f"{cid}: satisfied（Test Case {', '.join(test_case_ids)}を{how}確認）")
            for tc_id in test_case_ids:
                confirmed_test_cases[tc_id] = kind
            continue

        # verified_byがTest Case IDを持たない場合（review等）：既存どおりEvidence有無で判定する
        satisfied = r.get("status") == "satisfied"
        has_evidence = bool(r.get("evidence"))
        if satisfied and not has_evidence:
            detail.append(f"{cid}: satisfiedだがEvidenceが無い（証拠不十分として不合格にする）")
            ok = False
            continue
        detail.append(f"{cid}: {r.get('status')}" + ("" if satisfied else "（不合格）"))
        ok = ok and satisfied
    return ok, detail, confirmed_test_cases


def _update_test_case_execution_results(confirmed_test_cases: dict[str, str]) -> None:
    """確認したTest Caseを更新する。"red"（テスト先行で実装前の失敗を確認）は
    preparation_status=implemented・red_confirmed_revision・verification_mode=test_firstを記録し、
    execution_resultは"not_run"のまま据え置く。"passed"（Dev Taskで成功を確認）はexecution_resultに反映する。
    "retrofit"（既存の実装に後付けしたテストの成功を確認）はverification_mode=retrofitとexecution_resultを記録する。
    "reopen_passed"（開き直したTest Taskの成功を確認）は、execution_resultだけを記録し、失敗確認の記録は変えない。
    "collected"は何も更新しない。"""
    head = _current_head() or "HEAD"
    for tc_id, status in confirmed_test_cases.items():
        tc = load_entity("test_case", tc_id)
        if tc is None or status == "collected":
            continue
        if status == "red":
            tc["preparation_status"] = "implemented"
            tc["red_confirmed_revision"] = head
            tc["verification_mode"] = TEST_MODE_TEST_FIRST
        elif status == "passed":
            tc["execution_result"] = "passed"
        elif status == "reopen_passed":
            # 開き直して直したテストコードが、既に入っている実装に対して通った。失敗確認（red_confirmed_revision・verification_mode）は
            # 開き直す前の記録のまま残す。直したテストコードについて、以前の感度確認は何も言わない
            tc["execution_result"] = "passed"
            _invalidate_sensitivity(tc, "開き直してテストコードを直したTaskの合格を記録した")
        elif status == "retrofit":
            tc["preparation_status"] = "implemented"
            tc["execution_result"] = "passed"
            tc["verification_mode"] = TEST_MODE_RETROFIT
            # テストコードを（書き）直したTaskの合格なので、以前の感度確認は今のテストコードについて何も言わない
            _invalidate_sensitivity(tc, "テストコードを書き直したTaskの合格を記録した")
        if status in ("passed", "retrofit", "reopen_passed"):
            _mark_passed(tc, head)
        save_yaml(entity_path("test_case", tc_id), tc)


def _mark_passed(tc: dict, revision: str) -> None:
    """合格を記録した時点のコミットを残し、以前の失敗の記録を履歴へ移す（再実行が必要の判定に使う）。"""
    tc["executed_revision"] = revision
    if tc.get("failure"):
        tc.setdefault("failure_history", []).append(tc.pop("failure"))


def _invalidate_sensitivity(tc: dict, reason: str) -> None:
    """感度確認の記録を履歴へ移す。テストコードが変わる（テスト不良と分類した・書き直した）と、
    以前の「壊すと落ちた」は今のテストコードの保証にならないため、締めの前にやり直させる。"""
    if tc.get("sensitivity"):
        tc.setdefault("sensitivity_history", []).append({**tc.pop("sensitivity"), "invalidated_at": now_iso(),
                                                         "invalidated_reason": reason})


def _register_evidence(task: dict, report: dict, base_revision: str | None) -> None:
    # subject_revisionは「このEvidenceが確認された時点のコード」を指す。
    # Taskの開始前コミット（base_revision）ではなく、Workerの変更が既にコミットされた
    # 現在のHEADを使う（そうしないとTask自身の変更が「以降の変更」として毎回stale化する）。
    next_num = _next_evidence_num()
    subject_revision = _current_head() or base_revision or "HEAD"
    gate_ids = {item["id"] for item in task.get("checklist", []) if _is_gate_item(item)}
    # 確かめ方：Test Caseで確かめる項目は、validateがテストの結果で確かめた（automated_test）。それ以外（verified_by: review）は、
    # Workerが完了報告に添えた根拠をvalidateが有無で確かめただけ（code_inspection。人の確認＝record-gateのmanual_reviewと分ける）
    tested_ids = {item["id"] for item in task.get("checklist", []) if _item_test_case_ids(item)}
    for r in report.get("checklist_results", []):
        # implemented（手順の版3：テストを見ない・実行しないWorkerが、UTで確かめる項目に使う）も、validateがテストの結果で
        # 確かめて合格にした項目（この関数は全項目の合格後にだけ呼ばれる）なので、Evidenceを登録する
        if r.get("status") not in ("satisfied", "implemented") or r["checklist_id"] in gate_ids:
            continue
        evd_id = f"EVD-{next_num:03d}"
        next_num += 1
        evidence = {
            "evidence_id": evd_id,
            "claim": r["checklist_id"],
            "subject_revision": subject_revision,
            "method": "automated_test" if r["checklist_id"] in tested_ids else "code_inspection",
            "source": "ledger.py validate",
            "result": "passed",
            "artifact_refs": [e.get("path", "") for e in r.get("evidence", []) if "path" in e],
            "validity": "valid",
            "related_checklist_id": r["checklist_id"],
        }
        save_yaml(entity_path("evidence", evd_id), evidence)
        print(f"      Evidence {evd_id} を登録しました（{r['checklist_id']}）")


def _next_evidence_num() -> int:
    return _next_number("evidence", "EVD")


def _evidence_for_checklist(checklist_id: str, evidences: list[dict]) -> list[dict]:
    return [e for e in evidences if e.get("related_checklist_id") == checklist_id]
