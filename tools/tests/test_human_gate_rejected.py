# 人の承認（human-gate）の前提：別の目の確認（verify-rejects）で「採らない」が認められた重要の指摘は、閉じたものとして扱う。
# 実験（FUNC-016）：計画の承認（plan-gate）は、openの指摘だけを未解決の重要として数えるのに、人の承認は、
# resolved・accepted以外をすべて数えたため、確認済みの「採らない」（rejected・confirmed）が承認を止めた。
from pathlib import Path

import pytest

REAL_ROOT = Path(__file__).resolve().parents[2]


def load():
    from conftest import load_ledger

    return load_ledger(REAL_ROOT / "tools" / "ledger.py", "ledger_hg_rejected")


def finding(**kw):
    base = {"id": "RVF-1", "feature_id": "FUNC-1", "type": "passing_mutant", "severity": "major", "status": "open"}
    base.update(kw)
    return base


@pytest.mark.parametrize("kw, blocks", [
    ({}, True),                                                              # 未解決の重要
    ({"severity": "critical"}, True),
    ({"severity": "minor"}, False),                                          # 軽微は止めない
    ({"status": "resolved"}, False),
    ({"status": "accepted"}, False),
    ({"type": "unverified"}, False),                                         # 確認できなかった範囲は、別の受け入れ（--accept-unverified）
    ({"status": "rejected", "reject_check": "confirmed"}, False),            # 採らないが、別の目の確認で認められた
    ({"status": "rejected", "reject_check": "pending"}, True),               # 確認がまだ
    ({"status": "rejected", "reject_check": "overturned"}, True),            # 確認で覆った
    ({"status": "rejected"}, True),                                          # 確認の記録が無い重要の「採らない」は、止める
])
def test_which_findings_block_the_human_gate(kw, blocks):
    assert load()._blocks_human_gate(finding(**kw)) is blocks
