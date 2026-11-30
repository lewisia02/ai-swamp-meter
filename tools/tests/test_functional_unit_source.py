# functional_unit.schema.json の source_requirements／source_decisions の回帰テスト。
#
# 共通部分（MOD-*）だけを実装するFunctional Unitは、特定のRequirementに属さない。
# 業務のRequirementに無理に紐づけると、independent-test-analysisのStage 2で
# 「元のRequirementに対応が無い」と誤って指摘され続ける。
# source_requirements（業務由来）とsource_decisions（共通部分の実装契約＝DEC-*由来）の
# どちらか一方を必須とし、両方欠落は拒否、どちらか片方だけでも許可することを確認する。
import json
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "schemas" / "functional_unit.schema.json").read_text(encoding="utf-8")
)

BASE = {"id": "FU-100-01", "feature_id": "FUNC-100", "name": "テスト", "objective": "テスト用"}


def errors(instance: dict) -> list[str]:
    return [e.message for e in Draft202012Validator(SCHEMA).iter_errors(instance)]


def test_both_missing_is_rejected():
    assert errors(dict(BASE)) != []


def test_source_requirements_only_is_accepted():
    assert errors({**BASE, "source_requirements": ["REQ-014"]}) == []


def test_source_decisions_only_is_accepted():
    assert errors({**BASE, "source_decisions": ["DEC-122"]}) == []


def test_both_present_is_accepted():
    assert errors({**BASE, "source_requirements": ["REQ-014"], "source_decisions": ["DEC-122"]}) == []


def test_empty_source_decisions_array_is_rejected():
    # minItems: 1 のため、空配列を渡しても「両方欠落」と同じ扱いになる
    assert errors({**BASE, "source_decisions": []}) != []


def test_malformed_decision_id_is_rejected():
    assert errors({**BASE, "source_decisions": ["TBD-999"]}) != []
