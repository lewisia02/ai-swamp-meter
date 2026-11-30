"""計画の承認（plan-gate）の前提の検査。承認（plan-gate --approve・--check）と、1ページの「判断してほしいこと」（brief）が同じ結果を示すよう、
検査をここに1つだけ持つ。ファイルは書き換えない。"""
from __future__ import annotations

import argparse

from ledgerlib.domain.connection_map import _map_gaps
from ledgerlib.domain.decisions_link import _awaiting_decisions
from ledgerlib.domain.feature import _feature_scope, _is_integration
from ledgerlib.domain.gates import _adversary_gate_problems, _decision_gate_problems
from ledgerlib.domain.mutant import _queued_for_mutation
from ledgerlib.domain.plan_import import _reason_ref_exists, _unimported_feature_its
from ledgerlib.store import _all_entities
from ledgerlib.text import _cell
from ledgerlib.vocab import _BLOCKING_SEVERITIES


def _accept_major_args(args: argparse.Namespace) -> tuple[set[str], str]:
    """--accept-major の指定（ID の集合）と --accept-major-ref（TBD-*）。"""
    ids = {x.strip() for x in (getattr(args, "accept_major", "") or "").split(",") if x.strip()}
    return ids, (getattr(args, "accept_major_ref", "") or "").strip().upper()


def _plan_spec_problem(feature_id: str, feature: dict) -> str | None:
    """単体テスト仕様書（結合テスト計画では結合テスト仕様書）が、最新の計画から生成されていないとき、その知らせ。"""
    spec = feature.get("unit_spec") or {}
    if spec.get("plan_version") == feature.get("plan_version"):
        return None
    return (f"単体テスト仕様書が最新の計画（計画版 {feature.get('plan_version')}）から生成されていません"
            f"（生成済み: {spec.get('plan_version', '未生成')}）。`ledger.py unit-spec {feature_id}` を実行し、"
            "生成した仕様書をユーザーに示してから記録してください")


def _plan_gate_problems(feature_id: str, feature: dict, args: argparse.Namespace,
                        spec_problem: str | None) -> tuple[list[str], list[str], list[str], dict[str, dict]]:
    """計画の承認の前提を満たさない点。返す値は(問題, 確認する決定のID, 免除する決定のID, 未解決の致命的・重要の指摘)。
    args は plan-gate の引数（--confirm-decision・--exempt-decision・--accept-major など。無い項目は空として扱う）。"""
    accept_major_ids, accept_major_ref = _accept_major_args(args)
    problems = [spec_problem] if spec_problem else []
    _, _, tasks, tcs = _feature_scope(feature_id)
    if not any(t["id"].startswith("TST-") for t in tasks) and any(tc.get("applicability") == "applicable" for tc in tcs):
        problems.append("applicableなTest CaseがあるのにTest Taskがありません（test-plannerの計画が未取り込み）")
    decision_problems, confirm_ids, exempt_ids = _decision_gate_problems(feature, args)
    problems += decision_problems
    if _is_integration(feature_id):
        problems += [f"テストが無いつなぎ目 {link['id']}（{link['description']}）：確かめるITを足すか、連携の地図で除外の理由を書く"
                     for link in _map_gaps()]
        problems += [f"Featureから引き継いだ観点 {tc['id']}（{_cell(tc.get('condition'))[:40]}）が取り込まれていない："
                     "新しいIDで取り込みorigin_test_case_idに記録するか、元のIDを持つnot_applicable・deferredで理由を書く"
                     for tc in _unimported_feature_its()]
    problems += _adversary_gate_problems(feature_id, feature, accept_major_ids)
    # 待ち行列の指摘は、受け入れ（--accept-major）ではなく変異の結果で閉じるので、受け入れの対象にしない
    blocking_all = {rf["id"]: rf for rf in _all_entities("review_finding")
                    if rf.get("feature_id") == feature_id and rf.get("status") == "open"
                    and rf.get("type") != "unverified" and rf.get("severity") in _BLOCKING_SEVERITIES
                    and not _queued_for_mutation(rf)}
    unknown_major = sorted(accept_major_ids - set(blocking_all))
    if unknown_major:
        problems.append(f"--accept-majorに指定されたIDが、このFeatureの未解決の致命的・重要の指摘ではありません: {', '.join(unknown_major)}")
    if accept_major_ids and not (accept_major_ref.startswith("TBD-") and _reason_ref_exists(accept_major_ref)):
        problems.append("--accept-majorには、未決事項・意思決定管理表に登録したTBD-*を --accept-major-ref で指定してください"
                        f"（指定：{accept_major_ref or '無し'}）")
    return problems, confirm_ids, exempt_ids, blocking_all


def _awaiting_confirmation_ids(feature: dict) -> list[str]:
    """ユーザーの確認を待っている決定のID（承認のコマンドの --confirm-decision に入れるもの）。"""
    return sorted(d["id"] for d in _awaiting_decisions(feature))
