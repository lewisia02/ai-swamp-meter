# 手順の版の扱いの検査。
#
# - 結合テスト計画（INT-*）の修正のDev Taskも、計画が版3で着手されていれば、Workerからテストを隠す
# - 版の記録が無いFeatureの既定の版は、進め方の判定（_feature_process_version）と、旧い版で閉じたFeatureの扱い
#   （legacy・handover・board）で同じ値（以前は前者が2、後者が1で食い違っていた）
from pathlib import Path

from conftest import load_ledger, patch_ledger

ROOT = Path(__file__).resolve().parents[2]
ledger = load_ledger(ROOT / "tools" / "ledger.py", "ledger_under_test_process_version")


def rules(monkeypatch, current=3):
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"process": {"current_version": current},
                                                             "blind_worker": {"required_from_process_version": 3}})


def test_an_integration_fix_task_is_blind_when_the_plan_started_at_version_3(monkeypatch):
    rules(monkeypatch)
    features = {"INT-100": {"feature_id": "INT-100", "kind": "integration", "process_version": 3}}
    patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: features.get(i))
    assert ledger._blind_worker({"id": "DEV-INT-100-01", "feature_id": "INT-100"}) is True
    assert ledger._blind_worker({"id": "TST-INT-100-01", "feature_id": "INT-100"}) is False  # テストを書く側は対象外


def test_an_integration_plan_without_a_record_is_not_blind(monkeypatch):
    rules(monkeypatch)
    patch_ledger(monkeypatch, ledger, "load_entity", lambda kind, i: {"feature_id": "INT-100", "kind": "integration"})
    assert ledger._blind_worker({"id": "DEV-INT-100-01", "feature_id": "INT-100"}) is False


def test_the_default_version_is_the_same_for_progress_and_for_legacy(monkeypatch):
    rules(monkeypatch)
    unrecorded = {"feature_id": "FUNC-900", "status": "closed", "title": "t"}
    patch_ledger(monkeypatch, ledger, "_catalog_features", lambda: [unrecorded])
    assert ledger._feature_process_version(unrecorded) == ledger._UNRECORDED_PROCESS_VERSION
    assert ledger._legacy_features() == [(unrecorded, "未決")]
    patch_ledger(monkeypatch, ledger, "load_rules", lambda: {"process": {"current_version": ledger._UNRECORDED_PROCESS_VERSION}})
    assert ledger._legacy_features() == []  # 記録の無いものは版2で閉じたとみなす（版1ではない）
