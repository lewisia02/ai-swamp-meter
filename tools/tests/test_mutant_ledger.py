# 変異の待ち行列（MT-02 手順1）：台帳の種類 mutant と、書き手の報告の Schema・語彙・採番・状態の遷移・上限の設定。
#
# - 変異の状態の語彙は1か所（vocab）で定義し、Schema の enum と一致する（固定の語彙を2か所に別々に持たない）。
# - 書き手の報告は、編集案（edits）か、作れない理由（not_applicable_reason）のどちらか一方を持つ。
# - 採番は MUT-<3桁以上>。控えのファイル（.bak.yaml）や、別のIDの形は数えない。
# - 状態の遷移：結果（killed・survived 等）は、コードが変わった後のやり直しで別の結果に変わってよい。
#   壊れた変異（broken・apply_failed）と、作れない（not_applicable）は、その変異では終わり（やり直しは新しい変異）。
import json
from pathlib import Path

import pytest
import yaml
from conftest import load_ledger
from jsonschema import Draft202012Validator

REAL_ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = REAL_ROOT / "tools" / "schemas"
mod = load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_under_test_mutant")


def schema(name: str) -> dict:
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))


def errors(instance: dict, name: str) -> list[str]:
    return [e.message for e in Draft202012Validator(schema(name)).iter_errors(instance)]


def mutant(**over) -> dict:
    base = {"id": "MUT-001", "feature_id": "FUNC-100", "finding_id": "RVF-010", "plan_version": 3, "attempt": 1,
            "summary": "成功時の記録から2つの項目を落とす", "scope_check": "一致",
            "edits": [{"file": "src/app/service.py", "old_string": "a = 1\n", "new_string": "a = 2\n"}],
            "status": "queued"}
    base.update(over)
    return base


def report(**over) -> dict:
    base = {"mutant_id": "RVF-010-M1", "summary": "成功時の記録から2つの項目を落とす", "scope_check": "一致",
            "edits": [{"file": "src/app/service.py", "old_string": "a = 1\n", "new_string": "a = 2\n"}],
            "not_applicable_reason": None, "equivalent_reason": None}
    base.update(over)
    return base


# ---------- 登録と語彙 ----------

def test_the_kinds_and_schemas_are_registered():
    assert mod.ENTITY_DIRS["mutant"].name == "mutants"
    assert mod.SCHEMA_FILES["mutant"] == "mutant.schema.json"
    assert mod.SCHEMA_FILES["mutant_report"] == "mutant_report.schema.json"


def test_the_status_vocabulary_is_the_same_in_the_schema_and_the_code():
    enum = schema("mutant.schema.json")["properties"]["status"]["enum"]
    assert list(mod.MUTANT_STATUSES) == enum
    assert set(mod.MUTANT_RESULT_STATUSES) < set(mod.MUTANT_STATUSES)
    # 実行の結果として記録する状態と、取り込みの時点で決まる状態は重ならない
    assert {"queued", "not_applicable"}.isdisjoint(mod.MUTANT_RESULT_STATUSES)


# ---------- Schema：台帳の mutant ----------

def test_a_complete_mutant_is_valid():
    assert errors(mutant(), "mutant.schema.json") == []


@pytest.mark.parametrize("missing", ["id", "feature_id", "finding_id", "attempt", "status", "edits"])
def test_a_mutant_without_a_required_field_is_invalid(missing):
    m = mutant()
    del m[missing]
    assert errors(m, "mutant.schema.json")


@pytest.mark.parametrize("bad", [
    {"status": "passed"},                                   # 語彙に無い状態
    {"id": "MUT-1"},                                        # 桁が足りない
    {"id": "RVF-001"},                                      # 別の種類のID
    {"finding_id": "UT-100"},                               # 指摘のIDでない
    {"attempt": 0},
    {"edits": [{"file": "a.py", "old_string": "x"}]},       # new_string が無い
    {"edits": [{"file": "a.py", "old_string": "", "new_string": "y"}]},   # 空の old_string は当てる場所が決まらない
    {"unknown_field": 1},
])
def test_a_mutant_with_a_wrong_value_is_invalid(bad):
    assert errors(mutant(**bad), "mutant.schema.json")


def test_a_not_applicable_mutant_has_a_reason_and_no_edits():
    assert errors(mutant(status="not_applicable", edits=[], not_applicable_reason="実装の外の振る舞い"),
                  "mutant.schema.json") == []
    assert errors(mutant(status="not_applicable", edits=[]), "mutant.schema.json")          # 理由が無い
    assert errors(mutant(status="queued", edits=[]), "mutant.schema.json")                  # 編集が無いのに queued


def test_a_result_and_a_resolution_are_recorded_in_the_fixed_shape():
    m = mutant(status="survived", result={"base_revision": "abc1234", "tests": ["tests/test_a.py"], "failed": [],
                                         "seconds": 3.2, "ran_at": "2026-10-17T12:00:00+09:00"},
               resolution={"kind": "accepted_survivor", "by": "STK-004", "ref": "TBD-120", "at": "2026-10-17T12:30:00+09:00"})
    assert errors(m, "mutant.schema.json") == []
    m["resolution"]["kind"] = "ignored"
    assert errors(m, "mutant.schema.json")


# ---------- Schema：書き手の報告 ----------

def test_a_writer_report_with_edits_is_valid():
    assert errors(report(), "mutant_report.schema.json") == []


def test_a_writer_report_that_cannot_make_the_mutant_gives_a_reason_instead_of_edits():
    assert errors(report(edits=[], not_applicable_reason="反例は設計だけの問題"), "mutant_report.schema.json") == []
    assert errors(report(edits=[]), "mutant_report.schema.json")                          # どちらも無い
    assert errors(report(not_applicable_reason="理由"), "mutant_report.schema.json")      # 両方ある


@pytest.mark.parametrize("bad", [{"scope_check": ""}, {"summary": ""}, {"edits": [{"file": "a.py"}]}, {"extra": 1}])
def test_a_writer_report_with_a_wrong_value_is_invalid(bad):
    assert errors(report(**bad), "mutant_report.schema.json")


def test_a_writer_report_written_as_json_inside_yaml_keeps_the_indentation():
    # 書き手は ```yaml の中に JSON を書く。YAML として読んでも、行頭の空白と改行がそのまま残る
    text = '{"mutant_id": "RVF-010-M1", "summary": "s", "scope_check": "一致", "edits": [{"file": "a.py", ' \
           '"old_string": "    if x:\\n        y()\\n", "new_string": "    if not x:\\n        y()\\n"}], ' \
           '"not_applicable_reason": null, "equivalent_reason": null}'
    loaded = yaml.safe_load(text)
    assert loaded["edits"][0]["old_string"] == "    if x:\n        y()\n"
    assert errors(loaded, "mutant_report.schema.json") == []


# ---------- 採番 ----------

def test_ids_are_numbered_after_the_largest_existing_one(tmp_path, monkeypatch):
    monkeypatch.setitem(mod.ENTITY_DIRS, "mutant", tmp_path)
    assert mod._next_mutant_id() == "MUT-001"
    for name in ("MUT-001.yaml", "MUT-003.yaml", "MUT-009.bak.yaml", "MUT-004-x.yaml"):
        (tmp_path / name).write_text("id: x\n", encoding="utf-8")
    assert mod._next_mutant_id() == "MUT-004"


# ---------- 状態の遷移 ----------

@pytest.mark.parametrize("old,new", [
    ("queued", "killed"), ("queued", "survived"), ("queued", "broken"), ("queued", "apply_failed"),
    ("queued", "equivalent_suspected"), ("queued", "baseline_failed"),
    ("killed", "survived"),                 # コードが変わった後のやり直しで結果が変わる
    ("survived", "killed"),                 # テストを足した後のやり直し
    ("baseline_failed", "killed"),          # 環境を直した後のやり直し
    ("equivalent_suspected", "killed"),
])
def test_allowed_status_changes(old, new):
    assert mod._can_change_mutant_status(old, new)


@pytest.mark.parametrize("old,new", [
    ("broken", "killed"), ("apply_failed", "survived"),        # 壊れた変異のやり直しは、新しい変異で行う
    ("not_applicable", "killed"),                              # 作れないと返したものは実行しない
    ("queued", "queued"), ("killed", "queued"),                # 実行の結果から、実行前には戻らない
    ("queued", "not_applicable"),                              # 作れないは取り込みの時点でだけ決まる
    ("queued", "passed"), ("unknown", "killed"),
])
def test_refused_status_changes(old, new):
    assert not mod._can_change_mutant_status(old, new)


# ---------- 上限の設定 ----------

def test_the_mutation_limits_are_in_the_rules():
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    m = rules["mutation"]
    assert m["max_writer_attempts"] == 2
    assert isinstance(m["writer_max_budget_usd"], (int, float)) and m["writer_max_budget_usd"] > 0
    assert isinstance(m["test_timeout_seconds"], int) and m["test_timeout_seconds"] > 0


def test_the_limits_fall_back_to_the_decided_values_when_the_rules_have_none(monkeypatch):
    # ルールに mutation が無い案件（古いコピー）でも、既定値が決めた値と同じ（値が2か所にあるため、片方だけ変わるのを防ぐ）
    from conftest import patch_ledger
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))["mutation"]
    patch_ledger(monkeypatch, mod, "load_rules", lambda: {})
    assert mod._mutation_rules() == rules
