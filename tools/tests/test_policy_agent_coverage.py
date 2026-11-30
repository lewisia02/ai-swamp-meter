# .claude/agents/配下の全エージェントがpolicy.yamlに定義されているかの回帰テスト。
#
# 未定義のagent_typeはdefault_for_undefined_agent（read_only、書込み禁止）に落ちる。
# skeleton-builder（policy.yaml未定義で書込みが拒否されていた）・stakeholder-reviewer
# （同じ形で読取制限が効いていなかった）の2件とも、「動かして初めて気づいた」型だった。
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
AGENTS_DIR = ROOT / ".claude" / "agents"
POLICY_FILE = ROOT / ".claude" / "hooks" / "policy.yaml"


def _agent_names_from_md_files() -> set[str]:
    names = set()
    for path in AGENTS_DIR.glob("*.md"):
        text = path.read_text(encoding="utf-8")
        frontmatter = text.split("---")[1]
        data = yaml.safe_load(frontmatter)
        names.add(data["name"])
    return names


def test_every_agent_md_is_defined_in_policy_yaml():
    policy = yaml.safe_load(POLICY_FILE.read_text(encoding="utf-8"))
    defined = set(policy.get("agents", {}).keys())
    actual = _agent_names_from_md_files()
    missing = actual - defined
    assert not missing, f"policy.yamlに未定義のAgent: {missing}（default_for_undefined_agentへ落ちる）"


def test_policy_yaml_has_no_stale_agent_entries():
    # policy.yamlにあるが.claude/agents/に実在しないエージェント（削除・改名漏れ）も検出する。
    policy = yaml.safe_load(POLICY_FILE.read_text(encoding="utf-8"))
    defined = set(policy.get("agents", {}).keys())
    actual = _agent_names_from_md_files()
    stale = defined - actual
    assert not stale, f"policy.yamlに定義されているが実在しないAgent: {stale}"
