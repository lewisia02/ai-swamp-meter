# 接点の契約（interface_contract）の必須化の検査。
#
# 手順の版3から着手したFeatureのDev Taskは、契約が無いと import-plan が拒否する。版2のFeatureと、
# 結合テスト計画（INT-*。テストは既存の実装に後付けで書く）は対象外。
from pathlib import Path

import pytest
from conftest import load_ledger, patch_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_under_test_contract_required")

WITH = {"id": "DEV-100-01", "interface_contract": [{"kind": "function", "path": "src/a.py", "name": "f",
                                                     "signature": "()", "basis": "x"}]}
WITHOUT = {"id": "DEV-100-02"}
TEST_TASK = {"id": "TST-100-01"}


@pytest.fixture()
def version(monkeypatch):
    features = {}
    patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: features.get(i))
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"interface_contract": {"required_from_process_version": 3}})
    return features


def test_a_dev_task_without_a_contract_is_refused_from_version_3(version):
    version["FUNC-100"] = {"feature_id": "FUNC-100", "process_version": 3}
    errors = ledger._missing_contract_errors("FUNC-100", [WITH, WITHOUT])
    assert len(errors) == 1 and "DEV-100-02" in errors[0] and "interface_contract" in errors[0]


def test_version_2_features_are_not_affected(version):
    version["FUNC-100"] = {"feature_id": "FUNC-100", "process_version": 2}
    assert ledger._missing_contract_errors("FUNC-100", [WITHOUT]) == []


def test_integration_plans_are_not_affected(version):
    version["INT-100"] = {"feature_id": "INT-100", "process_version": 3}
    assert ledger._missing_contract_errors("INT-100", [{"id": "DEV-INT-100-01"}]) == []


def test_test_tasks_are_not_asked_for_a_contract(version):
    version["FUNC-100"] = {"feature_id": "FUNC-100", "process_version": 3}
    assert ledger._missing_contract_errors("FUNC-100", [TEST_TASK]) == []


def test_the_real_rules_require_contracts_from_version_3():
    assert int(ledger.load_rules()["interface_contract"]["required_from_process_version"]) == 3
