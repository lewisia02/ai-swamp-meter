"""Workerからテストを外す・戻す（git の設定の目印で、外している最中かを記録する）と、戻し忘れの確認。"""
from __future__ import annotations

import os
import re

from ledgerlib.gitops import GitReadError, _git_config_get, _git_out, _git_paths_checked, _pid_alive, _tracked_files
from ledgerlib.paths import REPO_ROOT
from ledgerlib.scope import _load_project_scope
from ledgerlib.store import load_rules


class BlindWorkerError(Exception):
    """テストを外せない・戻せない。外したか・戻したかを git で確かめられないときも、これにする（「外せた」「戻せた」と読まない）。"""


_BLIND_MARKER_KEY = "ledger.blindworker"        # 外している間だけ、gitの設定に「<Task ID>:<外したプロセスのpid>」を書く


def _blind_marker() -> str:
    try:
        return _git_config_get(_BLIND_MARKER_KEY)
    except GitReadError as exc:
        raise BlindWorkerError(f"テストが外れているかを確かめられません：{exc}") from exc


def _paths(what: str, read) -> list[str]:
    """git でパスの一覧を読む。失敗したら、何を確かめられなかったかを添えて BlindWorkerError にする。"""
    try:
        return read()
    except GitReadError as exc:
        raise BlindWorkerError(f"{what}を確かめられません：{exc}") from exc


def _hidden_patterns() -> list[str]:
    """外すものの一覧（ワークスペース直下からの相対。末尾が/はディレクトリ）。ledger_rules.yamlのhidden_pathsと、
    project_scope.yamlのtest_code_paths（`dir/**`はディレクトリ）。"""
    patterns = list((load_rules().get("blind_worker") or {}).get("hidden_paths") or [])
    for p in (_load_project_scope() or {}).get("test_code_paths") or []:
        patterns.append(re.sub(r"/\*\*$", "/", str(p).replace("\\", "/")))
    return list(dict.fromkeys(patterns))


def _hide_tests(task_id: str) -> None:
    """Workerの実行の前に、テストの置き場所を、主の作業ツリーから外す。外せないときは、何も外さず、理由つきで例外にする。"""
    if _blind_marker():
        raise BlindWorkerError(f"既にテストが外れています（{_blind_marker()}）。ledger.py のどれかのコマンドを実行すると、戻ります")
    patterns = _hidden_patterns()
    if not patterns:
        raise BlindWorkerError("外すものが決まっていません（ledger_rules.yamlのblind_worker.hidden_pathsと、project_scope.yamlのtest_code_paths）")
    # 外したディレクトリの中の追跡外のファイルは残る（.pycにテストの内容が残る）。生成物の__pycache__だけを消し、他にあれば外さずに止める
    what = "外すディレクトリの中の、追跡されていないファイル"
    left = set(_paths(what, lambda: _git_paths_checked("ls-files", "-o", "--exclude-standard", "--", *patterns)))
    left |= set(_paths(what, lambda: _git_paths_checked("ls-files", "-o", "-i", "--exclude-standard", "--", *patterns)))
    for rel in sorted(f for f in left if "__pycache__/" in f):
        path = REPO_ROOT / rel
        if path.is_file():
            path.unlink()
    for cache in {REPO_ROOT / f.split("__pycache__/")[0] / "__pycache__" for f in left if "__pycache__/" in f}:
        if cache.is_dir() and not any(cache.iterdir()):
            cache.rmdir()
    others = sorted(f for f in left if "__pycache__/" not in f)
    if others:
        raise BlindWorkerError("外すディレクトリの中に、追跡されていないファイルがあります（外しても残り、Workerから見えてしまいます）。"
                               "削除するか、コミットしてから、もう一度実行してください: " + "、".join(others[:10]))
    if _git_out("config", "--local", _BLIND_MARKER_KEY, f"{task_id}:{os.getpid()}").returncode != 0:
        raise BlindWorkerError("gitの設定を書けませんでした")
    applied = _git_out("sparse-checkout", "set", "--no-cone", "--stdin", input_text="\n".join(["/*", *[f"!/{p}" for p in patterns]]) + "\n")
    try:
        still = [f for f in _tracked_files(patterns) if (REPO_ROOT / f).exists()]
    except GitReadError as exc:
        _unhide_tests(quiet=True)
        raise BlindWorkerError(f"テストが外れたかを確かめられません：{exc}") from exc
    if applied.returncode != 0 or still:
        _unhide_tests(quiet=True)
        raise BlindWorkerError("テストを外せませんでした：" + (applied.stderr.strip() or f"外れていないファイルがあります（{still[:3]}）"))


def _unhide_tests(quiet: bool = False) -> None:
    """外したテストを戻す（成功・失敗・中断のどれでも）。戻せなかったときは、例外にして、人に知らせる。"""
    disabled = _git_out("sparse-checkout", "disable")
    tracked = _paths("外したテストが戻ったか", lambda: _tracked_files(_hidden_patterns()))
    missing = [f for f in tracked if not (REPO_ROOT / f).exists()]
    if disabled.returncode != 0 or missing:
        raise BlindWorkerError("外したテストを戻せませんでした。手で `git sparse-checkout disable` を実行して、戻してください: "
                               + (disabled.stderr.strip() or f"戻っていないファイル（{missing[:3]}）"))
    # 消せたかは、消した後に読み直して確かめる（`--unset` の終了コード5は、キーが無いときと、値が複数あって消せないときの両方）
    unset = _git_out("config", "--local", "--unset-all", _BLIND_MARKER_KEY)
    if _blind_marker():
        raise BlindWorkerError(f"テストは戻しましたが、外している目印（git の設定 {_BLIND_MARKER_KEY}）を消せませんでした。"
                               f"手で `git config --local --unset-all {_BLIND_MARKER_KEY}` を実行してください：{unset.stderr.strip()[:300]}")


def _blind_guard() -> str | None:
    """どのledger.pyのコマンドも、最初に、テストが外れたままになっていないかを確かめる。外したプロセスが動いていなければ、戻す。
    動いているときは、戻さずに知らせる（その実行の最中に戻すと、Workerにテストが見えてしまう）。"""
    marker = _blind_marker()
    if not marker:
        return None
    task_id, _, pid = marker.partition(":")
    if pid.isdigit() and _pid_alive(int(pid)):
        return f"注意: {task_id}の実行中（pid {pid}）に、テストが外れています。その実行が終わるまで、テストを使うコマンド（validate等）は、結果が合いません"
    _unhide_tests()
    return f"テストが外れたままでした（{task_id}の実行が途中で止まったとみられます）。戻しました"
