"""テストを外したWorkerの、対のテストファイルの静的検査（lint・型。実装が揃って初めて確かめられる）。"""
from __future__ import annotations

from pathlib import Path

from ledgerlib.checks.adapters import CheckUnavailable, _filter_scope_suffixes, _run_check
from ledgerlib.domain.feature import _task_scope_paths
from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _resolve_component


def _test_side_static_check(task: dict, cwd_override: str | None) -> tuple[str, list[str]]:
    """対のテストファイルのlint・型検査（実装が揃って初めて確かめられる）。返す状態は、ok／ng／skipped（確かめる対象が無い）。
    不合格は、Workerの責任ではない（テストの不備）ので、呼び出し側は、Taskをfailedにしない。"""
    checks = [c for c in ("lint", "type_check") if c in (task.get("completion_checks") or [])]
    comp_name, component, err = _resolve_component(task)
    if err:
        return "skipped", [f"確認できなかった範囲：{err}"]
    cwd = Path(cwd_override) if cwd_override else REPO_ROOT / component.get("cwd", ".")
    scoped = set(component.get("task_scoped_checks") or [])
    results, ok = [], True
    for check in checks:
        if check not in scoped:
            continue
        files = _filter_scope_suffixes(_task_scope_paths(task, cwd, check, part="paired"), cwd, component.get("task_scoped_suffixes"))
        if not files:
            continue
        passed, desc, _ = _run_check(cwd, component, check, files)
        if passed is None:      # 実行できない検査は、テスト側の不合格にしない（validate の完了チェックと同じく、状態を変えずに止める）
            raise CheckUnavailable(desc)
        results.append(f"{check}（対のテストファイル{len(files)}件）：{desc}")
        ok = ok and bool(passed)
    if not results:
        return "skipped", ["確認できなかった範囲：対のテストファイルのlint・型検査の対象が無い（completion_checksにlint・type_checkが無い、対のテストファイルが無い、または`task_scoped_checks`の設定が無い）"]
    return ("ok" if ok else "ng"), results
