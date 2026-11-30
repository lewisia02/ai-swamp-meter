# Featureのレビューのパック（run-review）で、コードの差分を製品コード・テスト・そのほかに分ける回帰テスト。
#
# 背景：1つのパッチに全部を入れると、テストが差分の約8割を占め、レビュアーが製品コードまで読み切れなかった
# （結合テスト計画で約2.1MB）。分け方は project_scope.yaml の product_code_paths・test_code_paths。
# - どの種類にも当たらないファイルを落とさない（分けた3つを足すと、元の差分に戻る）。
# - 目次の「始まる行」が、書いたパッチの行と一致する（改行を変えずに書く。CRLF のファイルを含む）。
# - 結合テスト計画のときだけ、結合テスト結果（integration.md）を足す。
# - git から差分（コード・文書）・変更の履歴を取れなければ、空として渡さず止める。
import subprocess
from pathlib import Path

import pytest

from conftest import load_ledger, patch_ledger

REAL_ROOT = Path(__file__).resolve().parents[2]
ledger_mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_review_pack")

PRODUCT = ["src/backend/app/**", "src/frontend/lib/**"]
TESTS = ["src/backend/tests/**", "src/frontend/e2e/**"]

DIFF = (
    "diff --git a/src/backend/app/a.py b/src/backend/app/a.py\n"
    "index 1..2 100644\n--- a/src/backend/app/a.py\n+++ b/src/backend/app/a.py\n"
    "@@ -1 +1,2 @@\n-old\n+new\n+more\n"
    "diff --git a/src/backend/tests/test_a.py b/src/backend/tests/test_a.py\n"
    "new file mode 100644\n--- /dev/null\n+++ b/src/backend/tests/test_a.py\n"
    "@@ -0,0 +1,2 @@\n+def test_a():\r\n+    assert True\r\n"
    "diff --git a/src/backend/pyproject.toml b/src/backend/pyproject.toml\n"
    "--- a/src/backend/pyproject.toml\n+++ b/src/backend/pyproject.toml\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
    "diff --git a/src/frontend/lib/b.ts b/src/frontend/lib/b.ts\n"
    "deleted file mode 100644\n--- a/src/frontend/lib/b.ts\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone\n"
)


def test_diff_is_split_by_product_and_test_paths_without_losing_files():
    parts = ledger_mod._split_review_diff(DIFF, PRODUCT, TESTS)

    assert [p for p, _ in parts["product"]] == ["src/backend/app/a.py", "src/frontend/lib/b.ts"]
    assert [p for p, _ in parts["tests"]] == ["src/backend/tests/test_a.py"]
    assert [p for p, _ in parts["other"]] == ["src/backend/pyproject.toml"]
    chunks = [chunk for kind in parts.values() for _, chunk in kind]
    assert sorted(chunks) == sorted(c for _, c in ledger_mod._split_review_diff(DIFF, [], [])["other"])
    assert sum(len(c) for c in chunks) == len(DIFF)   # 分けた3つを足すと、元の差分に戻る


def test_a_path_matching_both_is_treated_as_a_test():
    parts = ledger_mod._split_review_diff(DIFF, ["src/backend/**"], TESTS)
    assert [p for p, _ in parts["tests"]] == ["src/backend/tests/test_a.py"]
    assert "src/backend/pyproject.toml" in [p for p, _ in parts["product"]]


def test_index_counts_added_and_removed_lines_per_file():
    index = ledger_mod._render_review_diff_index(ledger_mod._split_review_diff(DIFF, PRODUCT, TESTS))
    assert "| src/backend/app/a.py | 1 | 8 | 2 | 1 |" in index
    assert "| src/frontend/lib/b.ts | 9 | 6 | 0 | 1 |" in index
    assert "（2ファイル・14行）" in index


def _fake_git(diff_rc: int = 0):
    def fake(*args):
        if args[0] == "diff" and "src/backend" in args:
            return diff_rc, DIFF if diff_rc == 0 else "fatal: bad revision"
        if args[0] == "rev-parse":
            return 0, "abc1234\n"
        return 0, ""
    return fake


@pytest.fixture()
def pack_env(tmp_path, monkeypatch):
    patch_ledger(monkeypatch, ledger_mod, "REVIEW_PACK_DIR", tmp_path / "review-pack")
    patch_ledger(monkeypatch, ledger_mod, "_review_component_dirs", lambda: ["src/backend", "src/frontend"])
    patch_ledger(monkeypatch, ledger_mod, "_load_project_scope",
                 lambda: {"product_code_paths": PRODUCT, "test_code_paths": TESTS})
    for name in ("_render_review_tasks", "_render_review_test_cases", "_render_review_integrity", "_render_quality_findings"):
        patch_ledger(monkeypatch, ledger_mod, name, lambda _fid: "x")
    patch_ledger(monkeypatch, ledger_mod, "_render_review_gate_results", lambda *_a: "x")
    patch_ledger(monkeypatch, ledger_mod, "_test_docs", lambda _fid: {"spec": "単体テスト仕様書"})
    patch_ledger(monkeypatch, ledger_mod, "_integration_result_sections",
                 lambda _fid: ["### 2-3. 残課題", "", "- テストが無いつなぎ目：LNK-001"])
    patch_ledger(monkeypatch, ledger_mod, "_git_text", _fake_git())
    return tmp_path / "review-pack"


def _build(feature_id: str = "FUNC-100"):
    return ledger_mod._build_review_pack(feature_id, {"title": "t"}, "abc1234", "手指定", True)


def test_pack_index_start_lines_point_at_each_file_header(pack_env: Path, monkeypatch):
    patch_ledger(monkeypatch, ledger_mod, "_is_integration", lambda _fid: False)
    pack = _build()

    assert pack is not None
    assert not (pack / "diff-code.patch").exists() and not (pack / "integration.md").exists()
    index = (pack / "diff-index.md").read_text(encoding="utf-8")
    checked = 0
    for file_name in ("diff-product.patch", "diff-tests.patch", "diff-other.patch"):
        lines = (pack / file_name).read_bytes().decode("utf-8").split("\n")
        section = index.split(file_name, 1)[1].split("## ", 1)[0]
        for row in section.splitlines():
            if row.startswith("| src/"):
                path, start = row.split(" | ")[0][2:], int(row.split(" | ")[1])
                assert lines[start - 1] == f"diff --git a/{path} b/{path}"
                checked += 1
    assert checked == 4
    assert b"\r\n" in (pack / "diff-tests.patch").read_bytes()   # CRLF のファイルの改行を変えない
    manifest = (pack / "00_manifest.md").read_text(encoding="utf-8")
    assert "製品コード 2ファイル・テスト 1ファイル・そのほか（設定・スクリプトなど） 1ファイル" in manifest
    assert "diff-product.patch）は全部読む" in manifest and "unverified にしない" in manifest
    assert "diff-other.patch）も読む" in manifest
    assert "integration.md" not in manifest


def test_integration_plan_pack_has_the_integration_results(pack_env: Path, monkeypatch):
    patch_ledger(monkeypatch, ledger_mod, "_is_integration", lambda _fid: True)
    pack = _build("INT-001")

    text = (pack / "integration.md").read_text(encoding="utf-8")
    assert "- テストが無いつなぎ目：LNK-001" in text and "connection_map.yaml" in text
    manifest = (pack / "00_manifest.md").read_text(encoding="utf-8")
    assert "| integration.md |" in manifest and "モックにしていないか" in manifest


def test_generated_files_are_excluded_at_any_depth(tmp_path: Path):
    # 印の無い ":(exclude)package-lock.json" は直下のものしか外さず、src/frontend/package-lock.json がパックに入っていた
    def git(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=tmp_path,
                              capture_output=True, encoding="utf-8", check=True).stdout
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    for rel in ("app/src/a.py", "app/package-lock.json", "app/uv.lock", "app/x.tsbuildinfo", "package-lock.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "change")

    names = git("diff", "--name-only", "HEAD~1..HEAD", "--", ".", *ledger_mod._REVIEW_DIFF_EXCLUDES).split()

    assert names == ["app/src/a.py"]


@pytest.mark.parametrize("failing, message", [("diff", "文書の差分"), ("log", "変更の履歴")])
def test_pack_is_not_built_when_git_cannot_give_the_docs_diff_or_the_log(pack_env: Path, monkeypatch, capsys, failing, message):
    # 空の文書の差分・履歴を渡すと、レビュー役は「文書の変更は無い」と読む（QC-24）
    patch_ledger(monkeypatch, ledger_mod, "_is_integration", lambda _fid: False)
    patch_ledger(monkeypatch, ledger_mod, "_REVIEW_DOC_DIRS", ["docs"])
    patch_ledger(monkeypatch, ledger_mod, "REPO_ROOT", pack_env.parent)
    (pack_env.parent / "docs").mkdir()
    code_only = _fake_git()

    def fake(*args):
        if args[0] == failing and (failing == "log" or "docs" in args):
            return 128, ""
        return code_only(*args)

    patch_ledger(monkeypatch, ledger_mod, "_git_text", fake)
    assert _build() is None
    assert message in capsys.readouterr().err


def test_pack_is_not_built_when_git_cannot_give_the_diff(pack_env: Path, monkeypatch, capsys):
    patch_ledger(monkeypatch, ledger_mod, "_is_integration", lambda _fid: False)
    patch_ledger(monkeypatch, ledger_mod, "_git_text", _fake_git(diff_rc=128))

    assert _build() is None
    assert "差分を git から取れませんでした" in capsys.readouterr().err
    assert not (pack_env / "FUNC-100" / "diff-product.patch").exists()
