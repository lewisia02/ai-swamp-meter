# 修正・指摘の型の一覧（.claude/reference/fix_patterns.yaml）と台帳（ledger/patterns/）、ledger.py record-pattern・patterns の回帰テスト。
#
# - 一覧は Schema に合い、語彙は Schema と揃う。一覧を読めないときは「型が無い」として進めない。
# - record-pattern は、一覧に無い型・実在しない発生・持ち主の違う発生を拒み、問題があればどの型にも書かない。
# - 同じ型に同じ発生は二重に記録しない。1件の発生を複数の型に記録できる。案件だけの型は local- で作る。
# - 型の台帳・一覧は、過去の指摘を読ませない役には読めない（Hook の規則）。
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import copy_tools, load_ledger

REAL_ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = Path(".claude/reference/fix_patterns.yaml")
REGISTER_PATH = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")
REGISTER = """# 未決事項・意思決定管理表

## 意思決定

| ID | 決定内容 | 理由 | 決定日 | 決定者 | 承認区分 | 最終判断者の承認 | 関連項目 |
|---|---|---|---|---|---|---|---|
| DEC-001 | 何かを決めた | 理由 | 2026-10-01 | STK-001 | ユーザー選択（STK-001） | 不要（ユーザーが選択） | API-001 |

## 未決事項

| ID | 内容 | 担当 | 期限 | 状態 | 関連項目 |
|---|---|---|---|---|---|
| TBD-001 | 認証の接続先 | STK-001 | 結合テスト | Open | API-001 |
"""
PATTERN = "date-basis"
OTHER_PATTERN = "weak-assertion"


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    copy_tools(tmp_path / "tools")
    (tmp_path / CATALOG_PATH).parent.mkdir(parents=True)
    shutil.copy(REAL_ROOT / CATALOG_PATH, tmp_path / CATALOG_PATH)
    (tmp_path / REGISTER_PATH).parent.mkdir(parents=True)
    (tmp_path / REGISTER_PATH).write_text(REGISTER, encoding="utf-8")
    ledger = tmp_path / "ledger"
    for feature in ("FUNC-100", "FUNC-200", "INT-001"):
        write_yaml(ledger / "features" / f"{feature}.yaml", {"feature_id": feature})
    write_yaml(ledger / "review_findings" / "RVF-001.yaml", {"id": "RVF-001", "feature_id": "FUNC-100"})
    write_yaml(ledger / "tasks" / "DEV-100-01.yaml", {"id": "DEV-100-01", "feature_id": "FUNC-100"})
    write_yaml(ledger / "tasks" / "TST-INT-001-01.yaml", {"id": "TST-INT-001-01", "feature_id": "INT-001"})
    write_yaml(ledger / "test_cases" / "UT-100.yaml", {"id": "UT-100", "functional_unit_id": "FU-100-01"})
    return tmp_path


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), *args], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})


def record(root: Path, *patterns: str, occurrence="RVF-001", feature="FUNC-100", kind="finding", note="要約", extra=()):
    return run(root, "record-pattern", *patterns, "--occurrence", occurrence, "--feature", feature, "--kind", kind, "--note", note, *extra)


def pattern_file(root: Path, pattern: str) -> Path:
    return root / "ledger" / "patterns" / f"{pattern}.yaml"


def no_ledger_written(root: Path) -> bool:
    return not (root / "ledger" / "patterns").exists() or not list((root / "ledger" / "patterns").glob("*.yaml"))


# ---------- 一覧と語彙 ----------

def test_the_catalog_matches_its_schema_and_ids_are_unique():
    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_patterns_catalog")
    catalog = mod.load_pattern_catalog()
    assert PATTERN in catalog and len(catalog) >= 19


def test_vocabularies_match_the_schemas():
    mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_patterns_vocab")
    schemas = REAL_ROOT / "tools" / "schemas"
    pattern = json.loads((schemas / "pattern.schema.json").read_text(encoding="utf-8"))
    catalog = json.loads((schemas / "fix_patterns.schema.json").read_text(encoding="utf-8"))
    assert tuple(pattern["properties"]["occurrences"]["items"]["properties"]["kind"]["enum"]) == mod.OCCURRENCE_KINDS
    catalog_kinds = catalog["properties"]["patterns"]["items"]["properties"]["permanent_fix_kinds"]["items"]["enum"]
    assert catalog_kinds == pattern["$defs"]["permanent_fix_kind"]["enum"]
    assert tuple(pattern["$defs"]["permanent_fix_kind"]["enum"]) == mod.PERMANENT_FIX_KINDS
    assert tuple(pattern["properties"]["reactions"]["items"]["properties"]["result"]["enum"]) == mod.REACTION_RESULTS
    assert tuple(pattern["properties"]["sweeps"]["items"]["properties"]["candidates"]["items"]["properties"]["outcome"]["enum"]) == mod.SWEEP_OUTCOMES


@pytest.mark.parametrize("breaking", ["missing", "not_yaml", "bad_shape", "duplicate_id", "local_in_catalog"])
def test_an_unreadable_catalog_is_an_error_not_an_empty_list(repo, breaking):
    path = repo / CATALOG_PATH
    entry = {"id": "x", "title": "t", "description": "d", "how_to_identify": "h", "permanent_fix_kinds": ["check"]}
    if breaking == "missing":
        path.unlink()
    elif breaking == "not_yaml":
        path.write_text("patterns: [\n", encoding="utf-8")
    elif breaking == "bad_shape":
        write_yaml(path, {"patterns": [{"id": "x"}]})
    elif breaking == "duplicate_id":
        write_yaml(path, {"patterns": [entry, entry]})
    else:
        write_yaml(path, {"patterns": [{**entry, "id": "local-x"}]})
    for result in (run(repo, "patterns"), record(repo, PATTERN)):
        assert result.returncode == 1, result.stdout
        assert "型の一覧" in result.stderr
    assert no_ledger_written(repo)


# ---------- record-pattern：拒否 ----------

@pytest.mark.parametrize("kwargs, message", [
    ({"occurrence": "RVF-999"}, "実在しません"),
    ({"occurrence": "DEC-999"}, "実在しません"),
    ({"occurrence": "TBD-999"}, "実在しません"),
    ({"occurrence": "UT-999"}, "実在しません"),
    ({"occurrence": "DEV-999-01"}, "実在しません"),
    ({"occurrence": "DEC-001(4)"}, "形が違います"),
    ({"occurrence": "ENV-001"}, "形が違います"),
    ({"occurrence": "UT-../../features/FUNC-100"}, "形が違います"),
    ({"feature": "FUNC-999"}, "Feature が台帳に実在しません"),
    ({"feature": "API-001"}, "Feature の ID の形が違います"),
    ({"feature": "FUNC-200"}, "RVF-001 は FUNC-100 のものです"),
    ({"occurrence": "DEV-100-01", "feature": "FUNC-200"}, "DEV-100-01 は FUNC-100 のものです"),
    ({"note": "   "}, "--note が空です"),
    ({"note": "あ" * 201}, "200 文字以内"),
    ({"note": "password=abcdefgh"}, "秘密らしい"),
])
def test_bad_occurrences_are_refused_and_nothing_is_written(repo, kwargs, message):
    result = record(repo, PATTERN, **kwargs)
    assert result.returncode == 1, result.stdout
    assert message in result.stderr
    assert no_ledger_written(repo)


def test_a_pattern_outside_the_catalog_is_refused(repo):
    result = record(repo, "no-such-pattern")
    assert result.returncode == 1 and "型の一覧に無い型です" in result.stderr
    assert no_ledger_written(repo)


def test_one_bad_pattern_stops_all_of_them(repo):
    result = record(repo, PATTERN, "no-such-pattern")
    assert result.returncode == 1
    assert no_ledger_written(repo)


def test_an_unknown_kind_is_refused(repo):
    assert record(repo, PATTERN, kind="other").returncode == 2     # 語彙は引数の定義で止まる
    assert no_ledger_written(repo)


def test_the_same_pattern_twice_is_refused(repo):
    result = record(repo, PATTERN, PATTERN)
    assert result.returncode == 1 and "同じ型を2回" in result.stderr


# ---------- record-pattern：記録 ----------

@pytest.mark.parametrize("occurrence, feature, kind", [
    ("RVF-001", "FUNC-100", "finding"),
    ("DEC-001", "FUNC-100", "design_gap"),
    ("TBD-001", "FUNC-200", "fix"),
    ("DEV-100-01", "FUNC-100", "fix"),
    ("TST-INT-001-01", "INT-001", "fix"),
    ("UT-100", "FUNC-200", "fix"),                   # Test Case は、後の Feature の変更で壊れることがあるので、持ち主と比べない
])
def test_a_real_occurrence_is_recorded(repo, occurrence, feature, kind):
    result = record(repo, PATTERN, occurrence=occurrence, feature=feature, kind=kind, note="DEC の (1) の部分")
    assert result.returncode == 0, result.stderr
    assert occurrence in result.stdout
    data = read_yaml(pattern_file(repo, PATTERN))
    assert data["id"] == PATTERN and "local" not in data
    assert len(data["occurrences"]) == 1
    entry = data["occurrences"][0]
    assert (entry["occurrence"], entry["feature_id"], entry["kind"], entry["note"]) == (occurrence, feature, kind, "DEC の (1) の部分")
    assert entry["recorded_at"]


def test_one_occurrence_can_have_several_patterns(repo):
    assert record(repo, PATTERN, OTHER_PATTERN).returncode == 0
    assert [o["occurrence"] for o in read_yaml(pattern_file(repo, PATTERN))["occurrences"]] == ["RVF-001"]
    assert [o["occurrence"] for o in read_yaml(pattern_file(repo, OTHER_PATTERN))["occurrences"]] == ["RVF-001"]


def test_the_same_occurrence_is_not_recorded_twice(repo):
    assert record(repo, PATTERN).returncode == 0
    before = pattern_file(repo, PATTERN).read_bytes()
    result = record(repo, PATTERN, kind="fix", note="別の要約")
    assert result.returncode == 0
    assert "既に記録があるので書きません" in result.stdout
    assert pattern_file(repo, PATTERN).read_bytes() == before


def test_the_same_occurrence_in_another_feature_is_recorded(repo):
    assert record(repo, PATTERN, occurrence="UT-100", feature="FUNC-100", kind="fix").returncode == 0
    assert record(repo, PATTERN, occurrence="UT-100", feature="FUNC-200", kind="fix").returncode == 0
    assert [o["feature_id"] for o in read_yaml(pattern_file(repo, PATTERN))["occurrences"]] == ["FUNC-100", "FUNC-200"]


def test_a_second_pattern_is_added_when_the_first_already_has_it(repo):
    assert record(repo, PATTERN).returncode == 0
    result = record(repo, PATTERN, OTHER_PATTERN)
    assert result.returncode == 0
    assert "既に記録があるので書きません：date-basis" in result.stdout and "記録しました：weak-assertion" in result.stdout
    assert len(read_yaml(pattern_file(repo, PATTERN))["occurrences"]) == 1


def test_different_occurrences_accumulate(repo):
    assert record(repo, PATTERN).returncode == 0
    assert record(repo, PATTERN, occurrence="DEV-100-01", kind="fix").returncode == 0
    assert [o["occurrence"] for o in read_yaml(pattern_file(repo, PATTERN))["occurrences"]] == ["RVF-001", "DEV-100-01"]


def test_a_damaged_ledger_file_is_not_written_over(repo):
    write_yaml(pattern_file(repo, PATTERN), {"id": PATTERN, "occurrences": [], "unknown_field": 1})
    before = pattern_file(repo, PATTERN).read_bytes()
    result = record(repo, PATTERN)
    assert result.returncode == 1 and f"型の記録 {PATTERN}" in result.stderr
    assert pattern_file(repo, PATTERN).read_bytes() == before


# ---------- 案件だけの型 ----------

LOCAL_ARGS = ("--local-title", "案件の型", "--local-description", "案件だけで起きる形")


def test_a_local_pattern_needs_a_title_and_description_only_when_new(repo):
    result = record(repo, "local-only-here")
    assert result.returncode == 1 and "--local-title と --local-description" in result.stderr
    assert no_ledger_written(repo)
    assert record(repo, "local-only-here", extra=LOCAL_ARGS).returncode == 0
    data = read_yaml(pattern_file(repo, "local-only-here"))
    assert data["local"] == {"title": "案件の型", "description": "案件だけで起きる形"}
    assert record(repo, "local-only-here", occurrence="DEV-100-01", kind="fix").returncode == 0     # 2回目は要らない
    result = record(repo, "local-only-here", occurrence="UT-100", kind="fix", extra=LOCAL_ARGS)      # 既にある型の説明は書き換えない
    assert result.returncode == 1 and "新しい案件だけの型を作るときだけ" in result.stderr


@pytest.mark.parametrize("patterns, extra, message", [
    (("local-Bad_Name",), LOCAL_ARGS, "形が違います"),
    (("local-a", "local-b"), LOCAL_ARGS, "1回に1つ"),
    ((PATTERN,), LOCAL_ARGS, "新しい案件だけの型を作るときだけ"),
])
def test_local_pattern_misuse_is_refused(repo, patterns, extra, message):
    result = record(repo, *patterns, extra=extra)
    assert result.returncode == 1 and message in result.stderr
    assert no_ledger_written(repo)


# ---------- patterns ----------

def test_patterns_lists_every_catalog_entry_and_counts_by_kind(repo):
    record(repo, PATTERN)
    record(repo, PATTERN, occurrence="TBD-001", feature="FUNC-200", kind="fix")
    record(repo, "local-only-here", extra=LOCAL_ARGS)
    result = run(repo, "patterns")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert any(line.startswith("| date-basis |") and line.endswith("| 1 | 1 | 0 | - 1 | - 1 | FUNC-100, FUNC-200 |") for line in lines), result.stdout
    assert any(line.startswith("| weak-assertion |") and line.endswith("| 0 | 0 | 0 | - | - | - |") for line in lines), result.stdout
    assert any(line.startswith("| local-only-here | （案件だけ）案件の型 | 0 | 1 | 0 | - 1 | - 1 | FUNC-100 |") for line in lines), result.stdout
    assert "発生の記録 延べ 3 件" in result.stdout


@pytest.mark.parametrize("procedure, words", [
    (".claude/skills/coding-authoring/cycle.md", ["--pattern <型>", "--no-pattern <理由>", "record-permanent-fix", "record-reaction", "--override-pattern", "`ledger.py patterns`"]),
    (".claude/skills/coding-authoring/task-run.md", ["record-sweep", "--none-found", "--pattern <型>", "文書の中身"]),
    (".claude/skills/integration-test-authoring/SKILL.md", ["record-sweep", "--pattern <型>", "--no-pattern <理由>", "文書の中身"]),
    (".claude/README.md", ["record-sweep", "record-permanent-fix", "record-reaction"]),
])
def test_the_procedures_name_the_commands(procedure, words):
    text = (REAL_ROOT / procedure).read_text(encoding="utf-8")
    assert [word for word in words if word not in text] == []


def test_the_procedure_lists_every_sweep_outcome():
    schema = json.loads((REAL_ROOT / "tools/schemas/pattern.schema.json").read_text(encoding="utf-8"))
    outcomes = schema["properties"]["sweeps"]["items"]["properties"]["candidates"]["items"]["properties"]["outcome"]["enum"]
    text = (REAL_ROOT / ".claude/skills/coding-authoring/task-run.md").read_text(encoding="utf-8")
    assert [outcome for outcome in outcomes if f"`{outcome}`" not in text] == []


def test_patterns_with_no_ledger_directory_shows_zero(repo):
    assert not (repo / "ledger" / "patterns").exists()
    result = run(repo, "patterns")
    assert result.returncode == 0 and "発生の記録 延べ 0 件" in result.stdout


@pytest.mark.parametrize("record_data, message", [
    ({"id": "removed-pattern", "occurrences": []}, "型の一覧にありません"),
    ({"id": "date-basis", "occurrences": [{"occurrence": "RVF-001"}]}, "型の記録 date-basis"),
    ({"id": "date-basis", "local": {"title": "t", "description": "d"}, "occurrences": []}, "型の記録 date-basis"),
    ({"id": "local-x", "occurrences": []}, "型の記録 local-x"),
])
def test_patterns_reports_a_ledger_that_disagrees(repo, record_data, message):
    write_yaml(pattern_file(repo, record_data["id"]), record_data)
    result = run(repo, "patterns")
    assert result.returncode == 1
    assert message in result.stderr


def test_patterns_is_classified_as_non_writing_and_record_pattern_is_not():
    policy = yaml.safe_load((REAL_ROOT / ".claude" / "hooks" / "policy.yaml").read_text(encoding="utf-8"))
    non_writing = policy["ledger_command_classes"]["non_writing"]
    assert "patterns" in non_writing and "record-pattern" not in non_writing


# ---------- Hook の読み取り禁止 ----------

@pytest.mark.parametrize("path", ["ledger/patterns/**", ".claude/reference/fix_patterns.yaml"])
def test_agents_that_cannot_read_past_findings_cannot_read_patterns_either(path):
    policy = yaml.safe_load((REAL_ROOT / ".claude" / "hooks" / "policy.yaml").read_text(encoding="utf-8"))
    blind = {name for name, a in policy["agents"].items() if "ledger/review_findings/**" in (a.get("forbidden_read_paths") or [])}
    assert len(blind) >= 6                                            # 必ず当たる（規則が無くなっていない）
    missing = sorted(name for name in blind if path not in policy["agents"][name]["forbidden_read_paths"])
    assert not missing, f"指摘は読めないが、{path} は読める役：{missing}"
