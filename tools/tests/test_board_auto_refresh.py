"""Feature・Taskの状態を変えるコマンドの後に、ボードと進み具合の画面（docs/overview.html）が作り直されることの回帰テスト。

画面は生成物で、作り直さないと承認（closed）後も古い状態（例：実装中）が
残る。ただし `board` は「前回の生成から新たに着手できるようになった」の比較の基準
（runs/reports/it-ready-snapshot.yaml）を更新するため、自動の作り直しでは基準を更新しない。
"""
import subprocess
import sys

import pytest
from test_integration_readiness import PLAN, approve, import_plan, ledger, repo  # noqa: F401

GRAPH = "docs/overview.html"
SNAPSHOT = "runs/reports/it-ready-snapshot.yaml"


def prepare(root):
    """結合テスト計画を取り込み（未承認）、人が `board` を実行した状態にして、画面を消す（自動の作り直しの有無を見分けるため）。"""
    assert import_plan(root, PLAN).returncode == 0
    assert ledger(root, "board").returncode == 0
    assert (root / SNAPSHOT).exists()
    (root / GRAPH).unlink()
    return (root / SNAPSHOT).read_bytes()


def test_state_changing_command_regenerates_graph_without_touching_the_snapshot(repo):
    snapshot = prepare(repo)
    assert ledger(repo, "unit-spec", "INT-001").returncode == 0
    r = ledger(repo, "plan-gate", "INT-001", "--approve", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    assert "ボードと進み具合の画面を更新しました" in r.stderr
    assert (repo / GRAPH).exists()
    assert (repo / SNAPSHOT).read_bytes() == snapshot      # 比較の基準は、人が実行した board だけが更新する


def test_read_only_command_does_not_regenerate_graph(repo):
    prepare(repo)
    r = ledger(repo, "stale")
    assert r.returncode == 0, r.stderr
    assert not (repo / GRAPH).exists()


def test_failed_command_does_not_regenerate_graph(repo):
    prepare(repo)
    r = ledger(repo, "plan-gate", "INT-999", "--approve", "--by", "STK-001")      # 存在しないFeature
    assert r.returncode != 0
    assert not (repo / GRAPH).exists()


def test_task_command_regenerates_graph(repo):
    """Taskの状態を変えるコマンド（run・validate・cancel など）の後にも作り直す。"""
    prepare(repo)
    approve(repo)
    (repo / GRAPH).unlink()
    r = ledger(repo, "cancel", "TST-INT-001-01", "--by", "STK-001", "--reason", "方針の変更で、この確かめ方をやめた")
    assert r.returncode == 0, r.stderr
    assert "ボードと進み具合の画面を更新しました" in r.stderr
    assert (repo / GRAPH).exists()


# run・validate は、Taskを failed にしたうえで1を返す。台帳を書いたなら、終了コードによらず作り直す。
# 終了コードを渡さずに、コマンドの後の処理だけを呼ぶ（書く先だけを変える）
_AFTER_WRITING = """
import argparse, sys
sys.path.insert(0, "tools")
from ledgerlib import cli, store
from ledgerlib.paths import CATALOG_FILE, REPO_ROOT
target = {target}
if target is not None:
    store.save_yaml(target, store.load_yaml(CATALOG_FILE))
cli._refresh_board_after(argparse.Namespace(command={command!r}))
"""


@pytest.mark.parametrize("command,target,regenerated", [
    ("run", "CATALOG_FILE", True),                              # 台帳を書いた
    ("validate", "CATALOG_FILE", True),                         # validate も対象（run と同じく、failed にして1を返す）
    ("run", "REPO_ROOT / 'runs' / 'reports' / 'x.yaml'", False),  # 台帳の外（報告の置き場所）だけを書いた
    # 何も書かなかったときは、上の test_failed_command_does_not_regenerate_graph が本物のコマンドで確かめる
])
def test_regenerates_only_when_the_ledger_was_written(repo, command, target, regenerated):
    prepare(repo)
    r = subprocess.run([sys.executable, "-c", _AFTER_WRITING.format(target=target, command=command)], cwd=repo,
                       capture_output=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stderr
    assert (repo / GRAPH).exists() == regenerated


def test_manual_board_still_updates_the_snapshot(repo):
    """手動の board は従来どおり、比較の基準を更新する（自動の作り直しの追加で変わっていない）。"""
    prepare(repo)
    (repo / SNAPSHOT).write_text("generated_at: old\nready: [IT-OLD]\n", encoding="utf-8")
    assert ledger(repo, "board").returncode == 0
    assert "IT-OLD" not in (repo / SNAPSHOT).read_text(encoding="utf-8")
