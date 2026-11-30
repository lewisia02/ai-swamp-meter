# runs/ の直下に置いてよい名前（tools/ledger_rules.yaml の runs_layout.top_level）と、コードが runs/ の下に作る名前の突き合わせ。
#
# 一覧は、セッション開始の Hook が「決まりの外のもの」を知らせる基準になる。コードが新しい名前を作るのに一覧へ足し忘れると、
# 仕組みが作ったものを決まりの外として知らせる。逆に、使われなくなった名前を一覧に残すと、決まりが実態からずれる。
import importlib.util
import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_environment_for_layout", ROOT / ".claude" / "hooks" / "check_environment.py")
check_environment = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_environment)
RULES = yaml.safe_load((ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
TOP_LEVEL: list[str] = RULES["runs_layout"]["top_level"]

# `"runs" / "reports"`・`"runs" / f"x"` と、文字列の中の `runs/reports/…`（設定・docstring・Hook の判定）の、直下の名前
_CODE_NAME = re.compile(r'"runs"\s*/\s*f?"([^"/{]+)|(?<![\w.-])runs/([A-Za-z0-9_.\-*]+)')
# 人・AI のための置き場所で、コードは作らない
_NOT_MADE_BY_CODE = {"scratch/"}


def code_names(text: str) -> set[str]:
    return {m.group(1) or m.group(2) for m in _CODE_NAME.finditer(text)} - {"*", "**"}


def _code_files() -> list[pathlib.Path]:
    files = []
    for base in (ROOT / "tools", ROOT / ".claude" / "hooks"):
        for p in base.rglob("*"):
            if p.suffix in {".py", ".yaml", ".json"} and "tests" not in p.parts and "__pycache__" not in p.parts:
                files.append(p)
    return files


def _names_in_code() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for p in _code_files():
        for name in code_names(p.read_text(encoding="utf-8")):
            found.setdefault(name, set()).add(p.relative_to(ROOT).as_posix())
    return found


def matches(name: str, entry: str) -> bool:
    """Hook（check_environment.py）と同じ判定で、名前が一覧の1件に当たるか。"""
    return check_environment.runs_name_allowed(name, [entry])


def test_the_collector_reacts_to_both_forms():
    # 反応の確認：集め方が何も拾わなければ、下の突き合わせは何も確かめない
    assert code_names('REPO_ROOT / "runs" / "newthing" / x') == {"newthing"}
    assert code_names('log_dir: runs/other/x') == {"other"}
    assert code_names('"runs/**"') == set()
    assert len(_names_in_code()) >= 10


def test_every_name_the_code_makes_is_in_the_layout():
    missing = {name: sorted(files) for name, files in _names_in_code().items()
               if not any(matches(name, e) for e in TOP_LEVEL)}
    assert not missing, f"runs/ の下に作るのに、runs_layout.top_level に無い名前：{missing}"


@pytest.mark.parametrize("entry", [e for e in TOP_LEVEL if e not in _NOT_MADE_BY_CODE])
def test_every_layout_entry_is_still_made_by_the_code(entry):
    assert any(matches(name, entry) for name in _names_in_code()), f"コードが作らなくなった名前（一覧から消す）：{entry}"


@pytest.mark.parametrize("setting", [("cycle", "log_dir"), ("loop_limits", "stop_file")])
def test_configured_paths_under_runs_are_in_the_layout(setting):
    value = RULES[setting[0]][setting[1]]
    parts = pathlib.PurePosixPath(value).parts
    assert parts[0] == "runs", value
    assert any(matches(parts[1], e) for e in TOP_LEVEL), f"{'.'.join(setting)} の {value} が runs_layout.top_level に無い"
