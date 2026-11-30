# ヘッドレスの起動（claude -p --agent）に、エージェント定義の `skills:` の Skill の本文を渡す。
#
# `--agent` で起動すると、Claude Code は `skills:` の本文を読み込まない（fact-checker・test-decomposition-auditor で実測）。
# ledger.py の起動の入口（_run_claude_headless）で、本文をファイルにして --append-system-prompt-file で渡す。
# - 実物の定義：`skills:` を持つエージェントすべてで、指定した Skill の本文が渡る
# - 起動：本文の入ったファイルが渡り、終わった後に消える。`skills:` が無ければ何も足さない
# - 指定した Skill が読めなければ、起動しない（手順を受け取らないまま動かさない）
import subprocess
from pathlib import Path

import pytest
from conftest import load_ledger, patch_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_headless_skills")


def _agents_with_skills() -> dict[str, list[str]]:
    found = {}
    for path in sorted((ROOT / ".claude" / "agents").glob("*.md")):
        skills = ledger._agent_skills(path)
        if skills:
            found[path.stem] = skills
    return found


def _skill_body(name: str) -> str:
    _, body = ledger._split_frontmatter((ROOT / ".claude" / "skills" / name / "SKILL.md").read_text(encoding="utf-8"))
    return body.strip()


def test_the_real_agents_with_skills_are_found():
    # 反応の確認：0件なら、下の全件の検査は何も確かめない
    agents = _agents_with_skills()
    assert {"fact-checker", "test-decomposition-auditor", "dev-worker", "tester"} <= set(agents)


@pytest.mark.parametrize("agent,skills", sorted(_agents_with_skills().items()))
def test_every_skill_body_of_the_real_definitions_is_passed(agent, skills):
    text = ledger._agent_skill_prompt(agent)
    for name in skills:
        assert f"## Skill `{name}`" in text
        assert _skill_body(name) in text            # 本文が丸ごと入る（frontmatter は入らない）
    assert "\nname:" not in text and "when_to_use:" not in text


def test_an_agent_without_skills_gets_nothing():
    assert ledger._agent_skill_prompt("plan-adversary") == ""
    assert ledger._agent_skill_prompt("no-such-agent") == ""


def _make_root(tmp_path: Path, agent_front: str, skills: dict[str, str]) -> Path:
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    (tmp_path / ".claude" / "agents" / "a.md").write_text(f"---\nname: a\n{agent_front}---\n\n本文\n", encoding="utf-8")
    for name, body in skills.items():
        d = tmp_path / ".claude" / "skills" / name
        d.mkdir(parents=True)
        d.joinpath("SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n\n{body}\n", encoding="utf-8")
    return tmp_path


def test_skills_may_be_a_yaml_list(tmp_path, monkeypatch):
    root = _make_root(tmp_path, "skills:\n  - s1\n  - s2\n", {"s1": "手順その1", "s2": "手順その2"})
    patch_ledger(monkeypatch, ledger, "REPO_ROOT", root)
    text = ledger._agent_skill_prompt("a")
    assert "手順その1" in text and "手順その2" in text and text.index("手順その1") < text.index("手順その2")


def _launch(monkeypatch, root: Path) -> tuple[list[list[str]], dict[str, str]]:
    """_run_claude_headless を、claude を起動せずに通す。渡したコマンドと、起動の時点のファイルの中身を返す。"""
    calls: list[list[str]] = []
    seen: dict[str, str] = {}

    def fake_run_tree(cmd, **kw):
        calls.append(cmd)
        if "--append-system-prompt-file" in cmd:
            p = cmd[cmd.index("--append-system-prompt-file") + 1]
            seen[p] = Path(p).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, '{"is_error": false, "result": "ok"}', "")

    patch_ledger(monkeypatch, ledger, "REPO_ROOT", root)
    patch_ledger(monkeypatch, ledger, "_run_tree", fake_run_tree)
    return calls, seen


def test_the_launch_passes_the_skill_body_in_a_file_and_removes_it(tmp_path, monkeypatch):
    root = _make_root(tmp_path, "skills: s1\n", {"s1": "確かめる手順の本文"})
    calls, seen = _launch(monkeypatch, root)
    result = ledger._run_claude_headless("a", "依頼")
    assert result is not None and not result.is_error
    (path, content), = seen.items()
    assert "確かめる手順の本文" in content
    assert calls[0][calls[0].index("--agent") + 1] == "a"
    assert not Path(path).exists()                  # 終わった後に消える


def test_the_launch_adds_nothing_without_skills(tmp_path, monkeypatch):
    root = _make_root(tmp_path, "", {})
    calls, _ = _launch(monkeypatch, root)
    assert ledger._run_claude_headless("a", "依頼") is not None
    assert "--append-system-prompt-file" not in calls[0]


def test_the_launch_stops_when_a_declared_skill_is_missing(tmp_path, monkeypatch, capsys):
    root = _make_root(tmp_path, "skills: s1, missing\n", {"s1": "x"})
    calls, _ = _launch(monkeypatch, root)
    assert ledger._run_claude_headless("a", "依頼") is None
    assert calls == []                              # 起動しない
    assert "missing" in capsys.readouterr().err
