# エージェント定義（.claude/agents/*.md）の `model` は、モデルの呼び名で明示する（`inherit`・省略にしない）。
#
# `inherit`・省略では、起動したセッションのモデルで動き、同じ役が実行ごとに別のモデルになる（費用と結果を比べられない）。
# どの役にどのモデルを使うかの基準は .claude/README.md、値の正本は各定義の `model`。
from pathlib import Path

import pytest
from conftest import load_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_agent_models")

# 公式のサブエージェントの `model` の呼び名のうち、`inherit` を除いたもの
ALLOWED_MODELS = {"opus", "sonnet", "haiku", "fable"}


def _models_not_pinned(agents_dir: Path) -> dict[str, object]:
    """呼び名で明示していない定義の、名前と `model` の値（省略は None）。"""
    found = {}
    for path in sorted(agents_dir.glob("*.md")):
        meta, _ = ledger._split_frontmatter(path.read_text(encoding="utf-8"))
        if meta.get("model") not in ALLOWED_MODELS:
            found[path.stem] = meta.get("model")
    return found


def test_every_agent_pins_a_model_alias():
    agents_dir = ROOT / ".claude" / "agents"
    assert list(agents_dir.glob("*.md")), "エージェント定義が見つかりません"
    assert _models_not_pinned(agents_dir) == {}


@pytest.mark.parametrize("line", ["model: inherit\n", "", "model: claude-opus-5-5\n"])
def test_inherit_omitted_or_full_id_is_reported(tmp_path, line):
    (tmp_path / "x.md").write_text(f"---\nname: x\n{line}---\n\n本文\n", encoding="utf-8")
    assert list(_models_not_pinned(tmp_path)) == ["x"]
