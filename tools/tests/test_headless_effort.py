# ヘッドレスの起動（claude -p --agent）に、エージェント定義の `effort:` を `--effort` で渡す。
#
# 定義の `effort:` が `--agent` の起動で効くかは公式の資料に無いため、ledger.py が引数で渡す。
# claude は語彙の外の値を警告だけで無視し、終了コード0で既定の深さのまま動く（claude 2.1.322 で実測）ので、起動の前に止める。
# - 実物の定義：18体すべてに effort があり、語彙の中。判定の役（opus）は high、実行の役（sonnet）は medium
# - 起動：effort があれば `--effort <値>` が渡る。無ければ何も足さない。語彙の外なら起動しない
import subprocess
from pathlib import Path

import pytest
from conftest import load_ledger, patch_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_headless_effort")


def _definitions() -> dict[str, dict]:
    found = {}
    for path in sorted((ROOT / ".claude" / "agents").glob("*.md")):
        meta, _ = ledger._split_frontmatter(path.read_text(encoding="utf-8"))
        found[path.stem] = meta
    return found


def test_the_real_definitions_are_found():
    # 反応の確認：0件なら、下の全件の検査は何も確かめない
    assert len(_definitions()) >= 18


@pytest.mark.parametrize("agent,meta", sorted(_definitions().items()))
def test_every_real_definition_has_an_effort_matching_its_model(agent, meta):
    assert meta.get("effort") in ledger.EFFORT_LEVELS
    expected = {"opus": "high", "sonnet": "medium"}[meta["model"]]
    assert meta["effort"] == expected
    assert ledger._agent_effort_args(agent) == ["--effort", expected]


def _make_root(tmp_path: Path, agent_front: str) -> Path:
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    (tmp_path / ".claude" / "agents" / "a.md").write_text(f"---\nname: a\n{agent_front}---\n\n本文\n", encoding="utf-8")
    return tmp_path


def _launch(monkeypatch, root: Path) -> list[list[str]]:
    """_run_claude_headless を、claude を起動せずに通す。渡したコマンドを返す。"""
    calls: list[list[str]] = []

    def fake_run_tree(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, '{"is_error": false, "result": "ok"}', "")

    patch_ledger(monkeypatch, ledger, "REPO_ROOT", root)
    patch_ledger(monkeypatch, ledger, "_run_tree", fake_run_tree)
    return calls


@pytest.mark.parametrize("level", ["low", "medium", "high", "xhigh", "max"])
def test_the_launch_passes_the_effort_of_the_definition(tmp_path, monkeypatch, level):
    calls = _launch(monkeypatch, _make_root(tmp_path, f"effort: {level}\n"))
    assert ledger._run_claude_headless("a", "依頼") is not None
    cmd = calls[0]
    assert cmd[cmd.index("--effort") + 1] == level
    assert cmd.index("--agent") < cmd.index("--effort")


def test_the_launch_adds_nothing_without_effort(tmp_path, monkeypatch):
    calls = _launch(monkeypatch, _make_root(tmp_path, ""))
    assert ledger._run_claude_headless("a", "依頼") is not None
    assert "--effort" not in calls[0]


def test_the_launch_adds_nothing_without_a_definition(tmp_path, monkeypatch):
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    calls = _launch(monkeypatch, tmp_path)
    assert ledger._run_claude_headless("no-such-agent", "依頼") is not None
    assert "--effort" not in calls[0]


@pytest.mark.parametrize("value", ["bogus", "High", "ultra", "1"])
def test_the_launch_stops_when_the_effort_is_out_of_the_vocabulary(tmp_path, monkeypatch, capsys, value):
    calls = _launch(monkeypatch, _make_root(tmp_path, f"effort: {value}\n"))
    assert ledger._run_claude_headless("a", "依頼") is None
    assert calls == []                              # 起動しない
    assert value in capsys.readouterr().err
