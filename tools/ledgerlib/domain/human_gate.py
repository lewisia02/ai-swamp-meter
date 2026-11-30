"""人の最終承認（human-gate --approve）の前提の判定。`human-gate` と進み具合の画面が同じ判定を使う。"""
from __future__ import annotations

import argparse

from ledgerlib.domain.catalog import _uncovered_elements
from ledgerlib.domain.evidence import _describe_missing_evidence, _required_items_without_valid_evidence
from ledgerlib.domain.feature import _is_integration
from ledgerlib.domain.gates import _blocks_human_gate, _decision_gate_problems, _retrospective_problem
from ledgerlib.domain.integration import _integration_closing_problems, _unconfirmed_failures
from ledgerlib.domain.mutant import _mutation_gate_problems
from ledgerlib.domain.patterns import second_occurrence_blocks
from ledgerlib.domain.plan_gate_check import _accept_major_args
from ledgerlib.domain.plan_import import _reason_ref_exists
from ledgerlib.domain.waits import text_problem
from ledgerlib.store import _all_entities


def _split_arg(args: argparse.Namespace, name: str) -> set[str]:
    return {x.strip() for x in (getattr(args, name, "") or "").split(",") if x.strip()}


def _human_gate_problems(feature_id: str, feature: dict, args: argparse.Namespace) -> tuple[list[str], dict]:
    """承認の前提を満たしていない点と、承認のときに書き換えに使う値（受け入れる指摘・変異、確認・免除する決定）。
    `args` は human-gate の引数（受け入れ・決定の確認の指定）。指定の無い Namespace を渡すと、何も受け入れない場合の前提になる。"""
    accept_ids = _split_arg(args, "accept_unverified")
    accept_major_ids, accept_major_ref = _accept_major_args(args)
    survivor_ids = _split_arg(args, "accept_survivor")
    survivor_ref = (getattr(args, "accept_survivor_ref", "") or "").strip().upper()
    override_ids = _split_arg(args, "override_pattern")
    override_reason = (getattr(args, "override_reason", "") or "").strip()

    tasks =[t for t in _all_entities("task") if t.get("feature_id") == feature_id]
    not_completed = [t["id"] for t in tasks if t.get("status") not in ("completed", "cancelled")]
    # 確認できなかった範囲（unverified）は重大度ではなく --accept-unverified で扱う
    blocking_all = {
        rf["id"]: rf for rf in _all_entities("review_finding")
        if rf.get("feature_id") == feature_id and _blocks_human_gate(rf)
    }
    blocking = sorted(rid for rid in blocking_all if rid not in accept_major_ids)
    # stale化したEvidenceがあっても、同じChecklist項目に対してvalidなEvidenceが
    # 別途登録されていれば（再確認・再登録済み。coding-authoring「stale化への対応」）、
    # 承認を妨げない。validなEvidenceが一件も無い必須Checklist項目（staleのみ・Evidenceなし）を
    # 「再検証が必要」とする（旧Evidenceを監査記録として残す設計＝Evidence Schemaの方針と矛盾しない）。
    missing_evidence = _required_items_without_valid_evidence(feature_id)
    problems = []
    uncovered = _uncovered_elements(feature_id, feature)
    if uncovered:
        problems.append(f"機能一覧で担当とされた設計要素のうち、計画に含まれていないもの: {', '.join(uncovered)}")
    if not_completed:
        problems.append(f"未完了のTask: {', '.join(not_completed)}")
    if blocking:
        problems.append(f"未解決のcritical/high/major Finding: {', '.join(blocking)}。直して解消するか、"
                        "今回直せない重要の指摘は、未決事項（TBD-*）に登録してから --accept-major <ID> --accept-major-ref <TBD-ID> で受け入れる")
    unknown_major = sorted(accept_major_ids - set(blocking_all))
    if unknown_major:
        problems.append(f"--accept-majorに指定されたIDが、このFeatureの未解決の致命的・重要のFindingではありません: {', '.join(unknown_major)}")
    if accept_major_ids and not (accept_major_ref.startswith("TBD-") and _reason_ref_exists(accept_major_ref)):
        problems.append("--accept-majorには、未決事項・意思決定管理表に登録したTBD-*を --accept-major-ref で指定してください"
                        f"（指定：{accept_major_ref or '無し'}）")
    mutation_problems, survivors = _mutation_gate_problems(feature_id, survivor_ids)
    problems += [f"変異の待ち行列：{p}" for p in mutation_problems]
    unknown_survivors = sorted(survivor_ids - set(survivors))
    if unknown_survivors:
        problems.append(f"--accept-survivorに指定されたIDが、このFeatureの生き残った変異（最後の試行で、結果が古くないもの）ではありません: "
                        f"{', '.join(unknown_survivors)}")
    if survivor_ids and not (survivor_ref.startswith("TBD-") and _reason_ref_exists(survivor_ref)):
        problems.append("--accept-survivorには、未決事項・意思決定管理表に登録したTBD-*を --accept-survivor-ref で指定してください"
                        f"（指定：{survivor_ref or '無し'}）")
    pattern_blocks = second_occurrence_blocks(feature_id)
    problems += [problem for pattern_id, problem in pattern_blocks.items() if pattern_id not in override_ids]
    unknown_overrides = sorted(override_ids - set(pattern_blocks))
    if unknown_overrides:
        problems.append(f"--override-patternに指定された型は、このFeatureの締めを止めていません: {', '.join(unknown_overrides)}")
    if override_ids and not override_reason:
        problems.append("--override-patternには、AI が恒久策を作れない理由を --override-reason で指定してください")
    if override_reason and not override_ids:
        problems.append("--override-reasonは--override-patternと一緒にのみ指定できます")
    reason_problem = text_problem("--override-reason", override_reason) if override_reason else None
    if reason_problem:
        problems.append(reason_problem)
    unconfirmed_failures = _unconfirmed_failures(feature_id)
    if unconfirmed_failures:
        problems.append(f"確認（run-failure-review）が済んでいない失敗の仕分け: {', '.join(unconfirmed_failures)}。"
                        "run-failure-review → import-failure-review で確認し、食い違えば record-failure --final でユーザーが決める")
    if missing_evidence:
        problems.append(
            f"validなEvidenceが無い必須Checklist項目（{len(missing_evidence)}件。①実装・再検証して完了させる、"
            "またはサブタスクに分けて完了させる、②技術的理由で不要になった場合のみ、理由を明記して計画を直す）: "
            + _describe_missing_evidence(missing_evidence)
        )
    retro_problem = _retrospective_problem(feature_id)
    if retro_problem:
        problems.append(retro_problem)
    unverified_all = {
        rf["id"]: rf for rf in _all_entities("review_finding")
        if rf.get("feature_id") == feature_id and rf.get("type") == "unverified"
    }
    unknown = sorted(accept_ids - set(unverified_all))
    if unknown:
        problems.append(
            f"--accept-unverifiedに指定されたIDが、このFeatureのunverifiedのFindingではありません: {', '.join(unknown)}"
        )
    pending = sorted(
        rid for rid, rf in unverified_all.items()
        if rf.get("status") == "open" and rid not in accept_ids
    )
    if pending:
        problems.append(
            "レビュアーが確認できなかった項目（unverified）が受け入れられていません: "
            + ", ".join(pending)
            + "。内容を確認し、受け入れる場合は --accept-unverified " + ",".join(pending)
            + " を付けてください（解消したものはresolvedにしてから）"
        )
    decision_problems, confirm_ids, exempt_ids = _decision_gate_problems(feature, args)
    problems += decision_problems
    if _is_integration(feature_id):
        problems += _integration_closing_problems(feature_id)
    accepted = {"unverified": accept_ids, "unverified_all": unverified_all, "major": accept_major_ids,
                "major_ref": accept_major_ref, "blocking_all": blocking_all, "survivors": survivor_ids,
                "survivor_ref": survivor_ref, "survivor_entities": survivors, "confirm": confirm_ids, "exempt": exempt_ids,
                "overrides": override_ids, "override_reason": override_reason}
    return problems, accepted
