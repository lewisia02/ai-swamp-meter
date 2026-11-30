"""コピー単位のPythonと設定ファイルが、構文として読めること。

シェルのスクリプトでファイルを書き換えて壊す失敗（`\\n`が本物の改行になる、改行コードが変わる等）は、
誤りが実行時にしか読まれない箇所に入ると、構文エラーではなく誤動作として残る。構文エラーは検出できる。
0バイト化・改行コードの変更・文書の破損は、このテストでは検出できない（書き換えはEditツールで行い、
スクリプトで書いたら直後に差分を確かめる）。
"""
import ast
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".venv", "node_modules"}


def python_files() -> list[Path]:
    files = []
    for base in (ROOT / "tools", ROOT / ".claude" / "hooks"):
        files += [p for p in base.rglob("*.py") if not SKIP_DIRS & set(p.parts)]
    return sorted(files)


def test_python_files_are_found():
    # 検査の対象が空になっていないこと（パスの取り違えで、何も検査しないまま通るのを防ぐ）
    names = {p.name for p in python_files()}
    assert "ledger.py" in names and "enforce_scope.py" in names


@pytest.mark.parametrize("path", python_files(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_python_file_has_valid_syntax(path):
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def test_ast_check_detects_a_syntax_error():
    # 検出が効くことの確認（肯定側）
    with pytest.raises(SyntaxError):
        ast.parse("def f(:\n    pass\n")


@pytest.mark.parametrize("rel", [
    ".claude/settings.json",
    "tools/schemas/test_case.schema.json",
])
def test_json_config_loads(rel):
    assert isinstance(json.loads((ROOT / rel).read_text(encoding="utf-8")), dict)


@pytest.mark.parametrize("rel", [
    ".claude/hooks/policy.yaml",
    "tools/ledger_rules.yaml",
])
def test_yaml_config_loads(rel):
    assert isinstance(yaml.safe_load((ROOT / rel).read_text(encoding="utf-8")), dict)


def test_all_schemas_load():
    schemas = sorted((ROOT / "tools" / "schemas").glob("*.json"))
    assert schemas
    for path in schemas:
        json.loads(path.read_text(encoding="utf-8"))
