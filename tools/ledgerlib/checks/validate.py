"""完了報告の検証（validate：差分の範囲・完了チェック・Checklist・接点の契約の照合）と、Taskの取り消し（cancel）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ledgerlib.checks.adapters import _base_public_names, _rerun_completion_checks, _run_adapter
from ledgerlib.checks.audit import _audit_blind_transcript, _record_test_side_check
from ledgerlib.checks.blind import _test_side_static_check
from ledgerlib.domain.evidence import _check_checklist, _register_evidence, _update_test_case_execution_results
from ledgerlib.domain.feature import _blind_worker, _complete_task, _latest_execution, _pending_gates, _set_task_status, _task_test_files
from ledgerlib.domain.plan_import import _skip_reason_errors
from ledgerlib.gitops import _commit_exists, _git_path_list, _git_text, _is_ancestor, _merge_base, _task_branch_problem
from ledgerlib.scope import _component_test_files, _load_project_scope, _matches_any, _resolve_component
from ledgerlib.store import _all_entities, entity_path, load_entity, load_report_yaml, now_iso, save_yaml, validate_against_schema


_VALIDATABLE_STATES = ("verification", "failed")

_NOT_VALIDATABLE_HINTS = {
    "running": "run が実行中か、途中で止まっています。終わるのを待つか、止まっているなら recover で戻してから run してください",
    "ready": "まだ run していません。先に run してください",
    "blocked": "依存するTaskが完了していません",
    "completed": "既に完了しています。検証し直すと Evidence が重ねて登録されます",
    "cancelled": "中止したTaskです",
}


def cmd_validate(args: argparse.Namespace) -> int:
    task_id = args.task_id
    report_path = Path(args.report_file)
    accept_error_ids = {s.strip() for s in (args.accept_error or "").split(",") if s.strip()}
    if accept_error_ids and not args.by:
        print("エラー: --accept-errorを指定する場合は--byが必須です（誰がERRORを認めたかを記録するため）", file=sys.stderr)
        return 1

    task = load_entity("task", task_id)
    if task is None:
        print(f"エラー: Task {task_id} がLedgerに存在しません（先にimport-planを実行）", file=sys.stderr)
        return 1
    # 受け付けるのは、run の後（verification）と、validate・ゲートが不合格にした後の再検証（failed）だけ。
    # 他の状態のまま進むと、Evidence・Test Case の結果を保存した後で状態の遷移が拒否され、台帳が中途半端に残る
    status = task.get("status")
    if status not in _VALIDATABLE_STATES:
        print(f"エラー: Task {task_id} は status={status} のため検証しません（何も記録していません）。"
              f"{_NOT_VALIDATABLE_HINTS.get(status, '')}", file=sys.stderr)
        return 1

    # Taskの枝以外で流すと、実装・テストが無く、誤って failed になる。基準が壊れていると、範囲外の変更が混ざって誤って failed になる。
    # どちらも、Taskの状態・記録を変えずに止める
    for problem in (_task_branch_problem(task_id), _validate_base_problem(task_id, args.base_revision)):
        if problem:
            print(f"エラー: Task {task_id} を検証できません（何も記録していません）。{problem}", file=sys.stderr)
            return 1

    if not report_path.exists():
        print(f"エラー: 完了報告が見つかりません: {report_path}", file=sys.stderr)
        return 1

    report, ok = load_report_yaml(report_path, "完了報告")
    if not ok:
        return 1
    errors = validate_against_schema(report, "report", f"report {task_id}")
    if errors:
        print("完了報告のSchema検証エラー：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        _set_task_status(task, "failed")
        return 1

    if report.get("task_id") != task_id:
        print(f"エラー: 報告のtask_id（{report.get('task_id')}）が指定と一致しません", file=sys.stderr)
        return 1

    print(f"=== Task {task_id} の検証を開始します ===")

    # --- 0. 会話記録の監査（テストを見ないWorker＝版3のFeatureのDev Task。判定の最初に行う） ---
    if _blind_worker(task):
        execution = _latest_execution(task_id) or {}
        audit_status, audit_findings = _audit_blind_transcript(execution)
        record = {"status": audit_status, "findings": list(audit_findings), "audited_at": now_iso()}
        if audit_status == "unavailable":
            if not getattr(args, "accept_unaudited", False):
                print("[0] 会話記録の監査: 確認できません（検証を止めます。Taskの状態は変えません）")
                for line in audit_findings:
                    print(f"      {line}")
                print("      会話記録が無いと、Workerがテストに触れていないことを確かめられません。確かめずに進めると決める場合は、"
                      "--accept-unaudited と --by <STK-*> を付けてください（記録されます）")
                return 1
            if not args.by:
                print("エラー: --accept-unauditedには、認めた人（--by）が必要です", file=sys.stderr)
                return 1
            record = {"status": "accepted_unaudited", "findings": list(audit_findings), "audited_at": now_iso(), "by": args.by}
            print(f"[0] 会話記録の監査: 確認できないまま進めます（{args.by}が認めた。実行記録に残します）")
        if execution.get("execution_id"):
            execution["blind_audit"] = record
            save_yaml(entity_path("execution", execution["execution_id"]), execution)
        if audit_status == "violation":
            print("[0] 会話記録の監査: NG（Workerが、テストに触れた形跡があります）")
            for line in audit_findings:
                print(f"      {line}")
            _set_task_status(task, "failed")
            print(f"\n=== Task {task_id}: failed（テストを見ない実行の規則に反しています。実行記録に残しました） ===")
            return 1
        if audit_status == "ok":
            print("[0] 会話記録の監査: OK（テストの実行・禁止パスの読み取りの形跡なし）")

    # --- 1. git diffの範囲検査（allowed_scope／protected_paths） ---
    base_revision, base_how = _resolve_validate_base(task_id, args.base_revision)
    print(f"差分検査の基準: {base_revision or 'HEAD全体'}（{base_how}）")
    scope_ok, scope_detail = _check_git_scope(task, base_revision)
    steps = 5 if task_id.startswith("TST-") else 3     # Test Taskだけ、4段めに契約の照合、5段めに書き方の脆さの検査がある
    print(f"[1/{steps}] 変更範囲の検査: {'OK' if scope_ok else 'NG'}")
    for line in scope_detail:
        print(f"      {line}")

    # --- 2. completion_checksの再実行（Workerの自己申告を信用しない） ---
    checks_ok, checks_detail, node_statuses = _rerun_completion_checks(task, args.cwd)
    print(f"[2/{steps}] completion_checksの再実行: {'OK' if checks_ok else 'NG'}")
    for line in checks_detail:
        print(f"      {line}")

    # --- 3. Checklist充足の確認 ---
    checklist_ok, checklist_detail, confirmed_test_cases = _check_checklist(
        task, report, node_statuses, accept_error_ids=accept_error_ids,
    )
    if accept_error_ids:
        print(f"      （--accept-error: {', '.join(sorted(accept_error_ids))}を{args.by}が承認）")
    print(f"[3/{steps}] Checklist充足の確認: {'OK' if checklist_ok else 'NG'}")
    for line in checklist_detail:
        print(f"      {line}")

    # --- 4. 契約の照合（Test Taskだけ。テストが、対のDev Taskの接点の契約に無い要素を使っていないか） ---
    contract_ok = True
    fragile_ok = True
    if steps == 5:
        contract_status, contract_detail = _contract_check(task, base_revision)
        contract_ok = contract_status != "ng"
        _record_contract_check(task, contract_status, contract_detail)
        label = {"ok": "OK", "ng": "NG", "skipped": "飛ばした"}[contract_status]
        print(f"[4/5] 契約の照合: {label}")
        for line in contract_detail:
            print(f"      {line}")

        # --- 5. 書き方の脆さの検査（Test Taskだけ。名前で取り込んだ例外・型が、再読み込みの後に一致しなくならないか） ---
        fragile_status, fragile_detail = _fragile_import_check(task)
        fragile_ok = fragile_status != "ng"
        fragile_label = {"ok": "OK", "ng": "NG", "skipped": "飛ばした"}[fragile_status]
        print(f"[5/5] 書き方の脆さの検査: {fragile_label}")
        for line in fragile_detail:
            print(f"      {line}")

    all_ok = scope_ok and checks_ok and checklist_ok and contract_ok and fragile_ok

    # 対のテストファイルの静的検査（テストを見ないWorker＝版3のFeatureのDev Taskだけ）。実装の検査とは別の判定で、不合格でも
    # Workerの責任ではない（テストの不備）ので、Taskをfailedにせず、verificationのまま「テスト側の直し待ち」で止める
    side_ng = False
    if all_ok and _blind_worker(task):
        side_status, side_detail = _test_side_static_check(task, args.cwd)
        _record_test_side_check(task, side_status, side_detail)
        print(f"テスト側の静的検査：{ {'ok': 'OK', 'ng': 'NG', 'skipped': '飛ばした'}[side_status] }")
        for line in side_detail:
            print(f"      {line}")
        side_ng = side_status == "ng"

    if all_ok:
        _register_evidence(task, report, base_revision)
        _update_test_case_execution_results(confirmed_test_cases)
        pending = _pending_gates(task)
        if pending or side_ng:
            _set_task_status(task, "verification")
            if side_ng:
                print(f"\n=== Task {task_id}: Workerの検証は合格。テスト側の直し待ち（status=verification） ===")
                print("      対のテストファイルのlint・型が不合格です。Workerには直せないため、testerがテストを直してから、validateをやり直してください")
            else:
                print(f"\n=== Task {task_id}: Workerの検証は合格。ゲート待ち（status=verification） ===")
            for cid in pending:
                print(f"      {cid}: 未登録。確認後に `ledger.py record-gate {cid} ...` で結果を登録する")
            return 0
        _complete_task(task)
        print(f"\n=== Task {task_id}: completed ===")
        return 0
    else:
        _set_task_status(task, "failed")
        print(f"\n=== Task {task_id}: failed（詳細は上記） ===")
        return 1


def cmd_cancel(args: argparse.Namespace) -> int:
    """方針変更・スコープ外化等でTaskを中止する（blocked／ready／failedに限る。着手中・完了済みは対象外）。
    判断は、人が明言した場合に限って記録する（AIの判断で実行しない）。"""
    task_id = args.task_id
    task = load_entity("task", task_id)
    if task is None:
        print(f"エラー: Task {task_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if task.get("status") not in ("blocked", "ready", "failed"):
        print(f"エラー: Task {task_id} はstatus={task.get('status')}です。"
              "blocked・ready・failedのいずれかに限り中止できます"
              "（実行中・検証中のTaskを中止する運用は未対応）", file=sys.stderr)
        return 1
    reason_errors = _skip_reason_errors(f"Task {task_id} の中止", args.reason)
    if reason_errors:
        for e in reason_errors:
            print(f"エラー: {e}", file=sys.stderr)
        return 1
    task["cancelled"] = {
        "decided_by": args.by,
        "decided_at": now_iso(),
        "reason": args.reason,
    }
    _set_task_status(task, "cancelled")
    print(f"Task {task_id}: 中止しました（status=cancelled、理由：{args.reason}）")
    return 0


def _validate_base_problem(task_id: str, given: str | None) -> str | None:
    """差分検査の基準が壊れているときの、止める理由（問題なしはNone）。基準を指定したとき（--base-revision）は、その指定に従う。
    実行を始めた時点のcommit（base_revision）が、今のHEADの祖先でないのは、履歴を書き換えた（例：Workerが、masterの先頭のマージの
    commitを amend した）しるし。枝と主ブランチの分岐点が2つ以上あるのも同じで、`git merge-base` は黙って1つを選び、
    範囲外の変更が混ざって誤って failed になる。このリポジトリに無いcommit（別の端末の記録など）は、確かめようが無いので対象外。"""
    if given:
        return None
    latest = _latest_execution(task_id)
    if latest is None:
        return None
    base = latest.get("base_revision")
    hint = "枝を作り直すか、主ブランチに載せ直してください。基準を決めて進めるなら、validate に --base-revision を指定してください"
    if latest.get("base_branch") == f"feature/{task_id}":
        return (f"実行記録の base_branch が、Task 自身の枝 feature/{task_id} になっています（run を枝の上で始めた）。"
                "枝との分岐点が枝の先頭になり、差分の基準が取れないため、検証しません。"
                "実行を始めた時点の commit を基準にするなら、validate に --base-revision を指定してください")
    if base and _commit_exists(str(base)) and not _is_ancestor(str(base), "HEAD"):
        return (f"枝が、実行を始めた時点の commit {str(base)[:7]} を含んでいません（履歴を書き換えた可能性。"
                f"例：マージの commit を amend した）。差分の基準が定まらないため、検証しません。{hint}")
    base_branch = latest.get("base_branch")
    if base_branch:
        rc, out = _git_text("merge-base", "--all", "HEAD", str(base_branch))
        forks = [line for line in out.splitlines() if line.strip()] if rc == 0 else []
        if len(forks) > 1:
            return (f"枝と {base_branch} の分岐点が{len(forks)}つあり、差分の基準が定まりません"
                    f"（{', '.join(f[:7] for f in forks)}）。検証しません。{hint}")
    return None


def _resolve_validate_base(task_id: str, given: str | None) -> tuple[str | None, str]:
    """validateの差分検査の基準commitを決める。指定が無ければ、最新の実行記録の、実行を始めたブランチ
    （主ブランチ）とHEADの分岐点を使う。Taskのブランチを主ブランチに載せ直した後も、主ブランチに先に
    入れた範囲外の修正が範囲に入らない。分岐点が求められなければ、実行記録のbase_revisionを使う。"""
    if given:
        return given, "--base-revision の指定"
    latest = _latest_execution(task_id)
    if latest is None:
        return None, "実行記録が無いため"
    execution_id = latest.get("execution_id")
    base_branch = latest.get("base_branch")
    if base_branch:
        fork = _merge_base(base_branch)
        if fork:
            return fork, f"{base_branch} との分岐点（最新の実行記録 {execution_id}）"
    if latest.get("base_revision"):
        return str(latest["base_revision"]), f"最新の実行記録 {execution_id} の base_revision"
    return None, "実行記録に基準が無いため"


_UNCOMMITTED_PATHSPEC = ("--", ".", ":(exclude)ledger")   # 台帳は run・validate が作業ツリーに書く（コミットは run の後の流れが行う）


def _uncommitted_paths() -> tuple[list[str] | None, str]:
    """作業ツリーの、コミットしていない変更（追跡中のファイルの変更と、無視されていない追跡外のファイル。台帳 ledger/ を除く）。
    git が失敗したら（None, エラーの文）。差分の検査（base..HEAD）はコミットだけを見るため、Worker が残した変更をここで見る。"""
    changed, error = _git_path_list("diff", "--name-only", "HEAD", *_UNCOMMITTED_PATHSPEC)
    if changed is None:
        return None, error
    untracked, error = _git_path_list("ls-files", "--others", "--exclude-standard", *_UNCOMMITTED_PATHSPEC)
    if untracked is None:
        return None, error
    return sorted(set(changed) | set(untracked)), ""


def _check_git_scope(task: dict, base_revision: str | None) -> tuple[bool, list[str]]:
    allowed = task.get("allowed_scope") or []
    protected = task.get("protected_paths") or []

    diff_range = f"{base_revision}..HEAD" if base_revision else "HEAD"
    paths, error = _git_path_list("diff", "--name-only", diff_range)
    if paths is None:
        return False, [f"git diffの実行に失敗しました: {error}"]

    uncommitted, error = _uncommitted_paths()
    if uncommitted is None:
        return False, [f"コミットしていない変更を確かめられません（git の実行に失敗しました: {error}）"]
    uncommitted_lines = [f"コミットしていない変更: {p}" for p in uncommitted]
    if uncommitted_lines:
        uncommitted_lines.append("（コミットしていない変更は検証されません。変更したファイルを名指しでコミットしてください。"
                                 "範囲の外のものは元に戻してください）")

    own_task_path = f"ledger/tasks/{task['id']}.yaml"
    changed = [p for p in paths if p != own_task_path]
    if not changed:
        return False, ["変更ファイルがありません（実装が行われていない可能性）"] + uncommitted_lines

    detail = [f"変更ファイル: {len(changed)}件"]
    violations = list(uncommitted_lines)
    for path in changed:
        if _matches_any(path, protected):
            violations.append(f"protected_pathsへの変更: {path}")
            continue
        if path.startswith("ledger/"):     # run が作業ツリーに書いた台帳を、Worker が git add -A 等で一緒にコミットした
            violations.append(f"allowed_scope外への変更: {path}（Worker が台帳をコミットしました。git add は変更したファイルを名指しにします）")
            continue
        if allowed and not _matches_any(path, allowed):
            violations.append(f"allowed_scope外への変更: {path}")

    if violations:
        detail += violations
        return False, detail
    detail.append("すべての変更がallowed_scope内、protected_pathsへの変更なし")
    return True, detail


def _names_outside_contract(contract: list[dict], impl_scope: list[str], refs: list[dict]) -> set[tuple[str, str]]:
    """対のDev Taskのallowed_scopeにあるファイルから、名前を指定して取り込まれていて、functionの契約に無い(パス, 名前)の集合。"""
    functions = {(c["path"], c["name"]) for c in contract if c.get("kind") == "function"}
    return {(imp["path"], imp["name"]) for ref in refs for imp in ref.get("imports") or []
            if imp.get("name") is not None and _matches_any(imp["path"], impl_scope) and (imp["path"], imp["name"]) not in functions}


def _contract_reference_findings(contract: list[dict], impl_scope: list[str], feature_markers: set[str], refs: list[dict],
                                 existing: set[tuple[str, str]] | None = None) -> tuple[list[str], list[str]]:
    """テストの参照（test_referencesの共通の形のfiles）を、接点の契約と突き合わせる。返す値は(契約に無いもの、既存の名前として認めたもの)。
    対象は、対のDev Taskのallowed_scope（impl_scope）にあるファイルへの参照と、画面の目印だけ。
    実装対象でない既存のコード（共通部品・フィクスチャ）への参照は、契約の対象外とする。
    名前を指定した取り込みは、同じファイルのfunctionの契約にある名前だけを認める。ただし、基準のcommitの時点で、そのファイルに
    既にあった公開の名前（existing。(パス, 名前)の集合）は、契約の外でも認め、記録だけ残す（既存の部品を使うたびに、計画の取り直しにしないため）。
    existingがNoneなら、基準を読めていない（認めない）。ファイル全体の取り込みは、そのファイルがmodule・functionの契約にあれば認める。
    目印は、Featureの全Dev Taskの契約の和にあれば認める。"""
    functions = {(c["path"], c["name"]) for c in contract if c.get("kind") == "function"}
    paths = {c["path"] for c in contract if c.get("kind") in ("module", "function")}
    found: list[str] = []
    allowed_existing: list[str] = []
    for ref in refs:
        for imp in ref.get("imports") or []:
            path, name = imp["path"], imp.get("name")
            if not _matches_any(path, impl_scope):
                continue
            if name is None:
                if path not in paths:
                    found.append(f"{ref['file']}: {path} を取り込んでいますが、接点の契約（module・function）にありません")
            elif (path, name) in functions:
                continue
            elif (path, name) in (existing or set()):
                allowed_existing.append(f"{ref['file']}: {path} の {name}（契約の外。基準のcommitに既にある公開の名前）")
            else:
                found.append(f"{ref['file']}: {path} の {name} を使っていますが、接点の契約（function）にありません")
        for marker in ref.get("markers") or []:
            if marker not in feature_markers:
                found.append(f"{ref['file']}: 画面の目印 {marker} を使っていますが、接点の契約（ui_marker）にありません")
    return found, allowed_existing


def _contract_reference_violations(contract: list[dict], impl_scope: list[str], feature_markers: set[str],
                                   refs: list[dict], existing: set[tuple[str, str]] | None = None) -> list[str]:
    """契約に無い参照だけを返す（_contract_reference_findingsの前半）。"""
    return _contract_reference_findings(contract, impl_scope, feature_markers, refs, existing)[0]


def _contract_check(test_task: dict, base_revision: str | None = None) -> tuple[str, list[str]]:
    """契約の照合（Test Taskのvalidateの4段め）。返す状態は、ok／ng／skipped。
    skippedは、確認できなかった範囲（契約が無い・案件の設定のtest_referencesが無い）で、飛ばしたことを理由つきで返す。
    道具の実行の失敗・形の誤りは、飛ばさずngにする（失敗と「問題なし」を区別するため）。
    base_revision（差分検査の基準のcommit）があれば、契約に無い名前のうち、その時点で既にあった公開の名前は認めて記録する。
    基準が無い・基準の公開の名前を読めないときは、認めない（読めなかった理由を、不合格の理由に添える）。"""
    test_id = test_task.get("id")
    paired = [t for t in _all_entities("task")
              if str(t.get("id", "")).startswith("DEV-") and test_id in (t.get("depends_on") or [])
              and t.get("interface_contract")]
    if not paired:
        return "skipped", ["確認できなかった範囲：対のDev Taskにinterface_contractが無いため、契約の照合は行っていない"]
    component_name, component, problem = _resolve_component(test_task)
    command = ((component or {}).get("commands") or {}).get("test_references")
    if not command:
        return "skipped", ["確認できなかった範囲：project_scope.yamlのtest_runner.components.<component>.commands.test_references"
                           "が無いため、契約の照合は行っていない（段5aのレビュアーが代わりに見る）"
                           + (f"。{problem}" if problem else "")]

    test_files = _task_test_files(test_task)
    if not test_files:
        return "skipped", ["確認できなかった範囲：Test Taskのallowed_scopeにテストファイルが見つからないため、契約の照合は行っていない"]

    result, error = _run_adapter(component_name or "?", component, "test_references", test_files)
    if error:
        return "ng", [error]

    contract = [element for t in paired for element in t["interface_contract"]]
    impl_scope = [p for t in paired for p in (t.get("allowed_scope") or [])]
    markers = {element["marker"] for t in _all_entities("task")
               if t.get("feature_id") == test_task.get("feature_id")
               for element in t.get("interface_contract") or [] if element.get("kind") == "ui_marker"}
    existing: set[tuple[str, str]] | None = None
    unread: list[str] = []
    outside = _names_outside_contract(contract, impl_scope, result["files"])
    if outside and base_revision:
        existing, why = _base_public_names(component_name or "?", component, sorted({p for p, _ in outside}), base_revision)
        if why:
            unread = [f"基準 {base_revision} の公開の名前を読めなかったため、契約の外の名前は認めていません：{why}"]
    found, allowed_existing = _contract_reference_findings(contract, impl_scope, markers, result["files"], existing)
    if found:
        return "ng", found + unread
    return "ok", [f"テスト{len(test_files)}件の参照を、契約（{', '.join(t['id'] for t in paired)}）と突き合わせた"] + allowed_existing


def _fragile_import_findings(refs: list[dict], reloaded: set[str]) -> list[str]:
    """名前で取り込んだ例外・型を、例外の一致・型の検査に使っていて、その取り込み元が、どこかのテストで再読み込みされているもの
    （tests.md「書き方の脆さ」）。再読み込みの後、名前で取り込んだものは別のものを指し、raises・except・isinstance が一致しなくなる。
    refsは、test_referencesの共通の形のfiles（uses付き）。reloadedは、再読み込みされるモジュールのファイルの集合。"""
    found = []
    for ref in refs:
        for imp in ref.get("imports") or []:
            if imp.get("name") is not None and imp.get("uses") and imp["path"] in reloaded:
                found.append(f"{ref['file']}: {imp['path']} の {imp['name']} を名前で取り込み、{'・'.join(imp['uses'])}に使っていますが、"
                             f"{imp['path']} はテストのどこかで再読み込みされます。再読み込みの後、名前で取り込んだものは別のものを指し、一致しなくなります"
                             "（モジュールを取り込み、使う時点で `module.Name` と引いてください）")
    return found


def _fragile_import_check(test_task: dict) -> tuple[str, list[str]]:
    """書き方の脆さの検査（Test Taskのvalidateの5段め）。返す状態は、ok／ng／skipped。
    変換器（test_references）に、Task のテストファイルと、コンポーネントの全テストファイルを渡す（再読み込みは、別のファイルが行うことが原因だった）。
    変換器が reloads を出さないとき（言語が未対応・古い変換器）は、再読み込みが無いのか分からないので、飛ばしたことを返す。
    変換器の実行の失敗・形の誤りは、飛ばさずngにする。結果は、このTaskのテストファイルの取り込みだけを対象にする（他のファイルは別のTaskの担当）。"""
    component_name, component, problem = _resolve_component(test_task)
    command = ((component or {}).get("commands") or {}).get("test_references")
    if not command:
        return "skipped", ["確認できなかった範囲：project_scope.yamlのtest_runner.components.<component>.commands.test_references"
                           "が無いため、書き方の脆さ（名前で取り込んだ例外・型）の検査は行っていない（段5aのレビュアーが代わりに見る）"
                           + (f"。{problem}" if problem else "")]
    own = _task_test_files(test_task)
    if not own:
        return "skipped", ["確認できなかった範囲：Test Taskのallowed_scopeにテストファイルが見つからないため、書き方の脆さの検査は行っていない"]
    everything = sorted(set(own) | set(_component_test_files(_load_project_scope() or {}, component)))
    result, error = _run_adapter(component_name or "?", component, "test_references", everything)
    if error:
        return "ng", [error]
    files = result["files"]
    if not any("reloads" in f for f in files):
        return "skipped", ["確認できなかった範囲：変換器が reloads（再読み込みしているモジュール）を出さないため、書き方の脆さの検査は行っていない"
                           "（段5aのレビュアーが代わりに見る）"]
    reloaded = {path for f in files for path in f.get("reloads") or []}
    found = _fragile_import_findings([f for f in files if f["file"] in set(own)], reloaded)
    if found:
        return "ng", found
    return "ok", [f"テスト{len(own)}件の取り込みを、コンポーネントのテスト{len(files)}件の再読み込みと突き合わせた"]


def _record_contract_check(task: dict, status: str, detail: list[str]) -> None:
    """契約の照合の結果をTaskに残す（飛ばしたことも残る）。"""
    task["contract_check"] = {"status": status, "detail": list(detail), "checked_at": now_iso()}
    save_yaml(entity_path("task", task["id"]), task)
