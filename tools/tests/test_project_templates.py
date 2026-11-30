# 案件へ入れる雛形（CLAUDE.md・.gitignore）が、仕組みの前提を満たすことの検査。
# Hook の拒否の文面と環境の確認は「CLAUDE.md の規則」を前提にするが、案件の CLAUDE.md は案件ごとに作るので、雛形が欠けると案内先が無くなる。
import fnmatch
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
CLAUDE_TEMPLATE = ROOT / "tools" / "templates" / "CLAUDE.project.md"
GITIGNORE_TEMPLATE = ROOT / "tools" / "templates" / "gitignore.template"


def _ignores(path: str) -> bool:
    """単純なパターン（否定を含む）での判定。後の行が優先する。"""
    ignored = False
    for line in GITIGNORE_TEMPLATE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        pattern = line[1:] if negate else line
        parts = path.split("/")
        hit = (fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(parts[-1], pattern)
               or (pattern.endswith("/") and pattern.rstrip("/") in parts[:-1])
               or (pattern.endswith("/") and path.startswith(pattern)))
        if hit:
            ignored = not negate
    return ignored


@pytest.mark.parametrize("rule", [
    "Editツール",                              # policy.yaml の書き換えの拒否の文面が案内する規則
    "YAMLライブラリ",                           # policy.yaml の台帳の手直しの注記が案内する規則
    "`tail` などで切らず全部読み",                # policy.yaml の出力を切る呼び出しの拒否が案内する規則
    "最初の返答の冒頭で",                        # check_environment.py の報告をユーザーへ届ける規則
    "## 作業用の出力の置き場所",                  # check_environment.py の runs/ の注記と、policy.yaml の書き出しの案内が前提にする規則
    "## 仕組みの改善案は、案件で直さない",          # 各工程の振り返りの手順（Step 6）が見出し名で指す規則
    "## 判断を求める停止では、推奨を出さない",      # 04・05・cycle.md・integration-test-authoring が見出し名で指す規則
])
def test_the_project_claude_template_has_the_rules_the_hooks_point_to(rule):
    assert rule in CLAUDE_TEMPLATE.read_text(encoding="utf-8")


def test_the_feedback_template_is_installed_and_names_the_place_the_claude_template_points_to():
    # 雛形の CLAUDE.md が「直下の 仕組みへの改善案.md」へ書くよう案内するので、install.py がその名前で作ること
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import install
    assert install.TEMPLATES.get("tools/templates/framework-feedback.md") == "仕組みへの改善案.md"
    assert "`仕組みへの改善案.md`" in CLAUDE_TEMPLATE.read_text(encoding="utf-8")
    assert "FB-<連番>" in (ROOT / "tools" / "templates" / "framework-feedback.md").read_text(encoding="utf-8")


def test_the_policy_still_points_to_claude_md_for_the_rewrite_rule():
    # 上の検査の前提。文面が案内しなくなったら、雛形の規則を見直す
    assert "CLAUDE.mdの規則では" in (ROOT / ".claude" / "hooks" / "policy.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize("path, expected", [
    ("runs/hook_log.jsonl", True),                # 作業ツリーの確認で run を止める
    (".claude/settings.local.json", True),
    (".framework-backup/x/tools/ledger.py", True),   # 入れ直しの控えが作業ツリーの確認で run を止めないように
    (".env", True),
    (".env.telemetry", True),
    ("docs/overview.html", True),                 # board が作り直す生成物。cycle は git add に渡さない前提
    ("tools/approval_20260101.html", True),       # export-html の既定の出力先。残ると作業ツリーの確認で run を止める
    ("tools/approval_ui.html", False),            # 承認画面の雛形。無視すると、案件で管理に入らない
    (".env.telemetry.example", False),            # 値の無い雛形は管理に入れる
    (".claude/settings.json", False),
    ("docs/README.md", False),
])
def test_the_gitignore_template_separates_runtime_files_from_tracked_files(path, expected):
    assert _ignores(path) is expected, path
