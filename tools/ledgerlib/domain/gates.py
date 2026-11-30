"""承認の前提の判定（決定・敵対検証・テストコードのレビュー・品質の指摘・振り返り・旧い版の扱い）。"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from ledgerlib.domain.decisions_link import (
    _awaiting_decisions, _decision_gaps, _describe_decision, _describe_gap, _is_exempted, _split_ids,
)
from ledgerlib.domain.feature import (
    _catalog_features, _current_process_version, _feature_process_version, _is_gate_item, _is_integration, _is_legacy_retrofit,
    _is_unit_test_first_task, _item_test_case_ids,
)
from ledgerlib.domain.mutant import _queued_for_mutation
from ledgerlib.domain.review import (
    ADVERSARY_REVIEW_POINT, QUALITY_REVIEW_POINT, TEST_CODE_REVIEW_POINT, _test_code_review_round_point,
)
from ledgerlib.paths import REPO_ROOT, RETRO_DIR
from ledgerlib.store import _all_entities, load_rules
from ledgerlib.vocab import RETRO_TODO, _BLOCKING_SEVERITIES, _ID_END, _ID_START, _UNFINISHED_DEV_STATES

# 文中のTest Case ID。境界が無いと、Task ID（TST-XXX-NN）の中から ST-XXX を拾う
_TEST_CASE_ID_IN_TEXT_RE = re.compile(rf"{_ID_START}(?:UT|IT|ST)-[0-9]{{3,}}{_ID_END}")


def _retrospective_path(feature_id: str) -> Path:
    return RETRO_DIR / f"実装後の振り返り_{feature_id}.md"


def _retrospective_problem(feature_id: str) -> str | None:
    path = _retrospective_path(feature_id)
    if not path.exists():
        return (f"実装後の振り返りがありません: {path.relative_to(REPO_ROOT).as_posix()}"
                f"（`ledger.py retro {feature_id}` で雛形を作り、{RETRO_TODO}をすべて埋める）")
    remaining = path.read_text(encoding="utf-8").count(RETRO_TODO)
    if remaining:
        return (f"実装後の振り返りに未記入（{RETRO_TODO}）が{remaining}か所残っています: "
                f"{path.relative_to(REPO_ROOT).as_posix()}")
    return None


def _decision_gate_problems(feature: dict, args: argparse.Namespace) -> tuple[list[str], list[str], list[str]]:
    """承認（plan-gate・human-gate）の前に、決定について満たすべきことを確かめる。
    (1) Featureに関係する確認待ちの決定は、ユーザーが --confirm-decision で確認する。
    (2) 計画に対応が無い決定（[gap]）は、計画を直すか、ユーザーが --exempt-decision と理由で免除する。
    返す値は(問題, 確認する決定のID, 免除する決定のID)。問題があれば何も書き換えない。"""
    problems: list[str] = []
    confirm_ids = _split_ids(getattr(args, "confirm_decision", None))
    exempt_ids = _split_ids(getattr(args, "exempt_decision", None))

    awaiting = {d["id"]: d for d in _awaiting_decisions(feature)}
    unknown = [i for i in confirm_ids if i not in awaiting]
    if unknown:
        problems.append(f"--confirm-decisionに指定されたIDが、このFeatureの確認待ちの決定ではありません: {', '.join(unknown)}")
    remaining = [d for i, d in sorted(awaiting.items()) if i not in confirm_ids]
    if remaining:
        problems.append(
            "ユーザーが確認していない決定（担当判断・事後報告）があります。本文を読んで確認したものは "
            f"--confirm-decision {','.join(d['id'] for d in remaining)} を付けてください"
            "（直す必要があるなら、管理表の決定を直してから）:\n"
            + "\n".join(f"      {_describe_decision(d)}" for d in remaining)
        )

    gaps = _decision_gaps(feature["feature_id"])
    not_gap = [i for i in exempt_ids if not any(_is_exempted(key, {i}) for key, _, _ in gaps)]
    if not_gap:
        problems.append(f"--exempt-decisionに指定されたIDが、このFeatureの対応の無い決定（項目）ではありません: {', '.join(not_gap)}")
    if exempt_ids and not (getattr(args, "exempt_reason", None) or "").strip():
        problems.append("--exempt-decisionには、免除する理由（--exempt-reason）が必要です")
    unresolved = [(key, d, missing) for key, d, missing in gaps if not _is_exempted(key, set(exempt_ids))]
    if unresolved:
        problems.append(
            "計画に対応が無い決定があります（[gap]）。FUのsource_decisionsとTest Caseのdecision_refsに足して"
            "計画を取り込み直すか、対応が要らない場合に限り --exempt-decision <ID> --exempt-reason <理由> で免除してください"
            "（項目に分かれた決定は DEC-XXX(n) の形で項目ごとに参照・免除する）:\n"
            + "\n".join(_describe_gap(key, d, missing, indent="      ") for key, d, missing in unresolved)
        )
    return problems, confirm_ids, exempt_ids


def _awaiting_test_case_ids(task: dict) -> set[str]:
    """このTask以外の、まだ完了していないDev Taskが担当するTest Case ID。テスト先行では、
    これらのテストは対応する実装が済むまで失敗するのが正しい状態（期待された失敗）。"""
    awaiting: set[str] = set()
    tasks = {t.get("id"): t for t in _all_entities("task")}
    for other in tasks.values():
        if other.get("id") == task.get("id") or str(other.get("id", "")).startswith("TST-"):
            continue
        if other.get("status") not in _UNFINISHED_DEV_STATES:
            continue
        for item in other.get("checklist") or []:
            awaiting.update(_item_test_case_ids(item))
        # 対のTest Taskが「既存のテストを更新する」場合、そのTest Case（他Featureが担当）はverified_byに
        # 現れず、Test Taskの目的・Checklist説明にだけ書かれる。これも対のDev Taskの実装まで失敗するのが正しい。
        for dep in other.get("depends_on") or []:
            paired = tasks.get(dep)
            if paired is None or not str(dep).startswith("TST-"):
                continue
            texts = [paired.get("objective") or ""] + [i.get("description") or "" for i in paired.get("checklist") or []]
            for text in texts:
                awaiting.update(m.group(0) for m in _TEST_CASE_ID_IN_TEXT_RE.finditer(text))
    return awaiting


def _awaiting_test_files(task: dict) -> tuple[list[str], list[str]]:
    """（待たれているテストファイル、自分のテストファイル）。どちらもワークスペース直下からのパス・glob（Test Taskのallowed_scope）。
    待たれているもの：このTask以外の、まだ完了していないDev Taskと対になるTest Task（depends_on）が担当するファイル。これらのテストは、
    対のDev Taskの実装が済むまで失敗するのが正しい（期待された失敗）。名前にTest Case IDが無い既存のテストを、先行のTest Taskが
    更新した場合も、ファイルで帰属させる。自分のもの：検証しているDev Task自身と対のTest Taskのファイル。他のDev Taskの対の範囲
    （globなど）に入っていても、自分の担当の失敗は隠さない。"""
    tasks = {t.get("id"): t for t in _all_entities("task")}
    own_pairs = {d for d in task.get("depends_on") or [] if str(d).startswith("TST-")}
    awaited: list[str] = []
    for other in tasks.values():
        if other.get("id") == task.get("id") or str(other.get("id", "")).startswith("TST-"):
            continue
        if other.get("status") not in _UNFINISHED_DEV_STATES:
            continue
        for dep in other.get("depends_on") or []:
            paired = tasks.get(dep)
            if paired is not None and str(dep).startswith("TST-"):
                awaited += [str(p).replace("\\", "/") for p in paired.get("allowed_scope") or []]
    own = [str(p).replace("\\", "/") for dep in own_pairs for p in (tasks.get(dep) or {}).get("allowed_scope") or []]
    return awaited, own


def _is_test_code_review_gate(task: dict, item: dict) -> bool:
    """チェックリスト項目が、テストコードの敵対レビューのゲートか（項目の文面が、ledger_rules.yamlのgate_phraseで始まる）。"""
    phrase = (load_rules().get("test_code_review") or {}).get("gate_phrase") or ""
    return (bool(phrase) and str(task.get("id", "")).startswith("TST-") and _is_gate_item(item)
            and str(item.get("description", "")).startswith(phrase))


def _test_code_review_gate_version() -> int | None:
    """テスト先行のTest Taskにゲート項目を求める手順の版（required_from_process_version）。今の版がまだ届いていなければNone。"""
    rules = load_rules()
    required_from = (rules.get("test_code_review") or {}).get("required_from_process_version")
    if not required_from or int((rules.get("process") or {}).get("current_version", 0)) < int(required_from):
        return None
    return int(required_from)


def _test_code_review_gate_errors(tasks: list[dict]) -> list[str]:
    """手順の版がrequired_from_process_version以上のとき、テスト先行のTest Taskにゲート項目が無い計画を拒否する（版が下のうちは何もしない）。"""
    required_from = _test_code_review_gate_version()
    if required_from is None:
        return []
    config = load_rules()["test_code_review"]
    return [f"task {t.get('id')}: テストコードの敵対レビューのゲート項目がありません。手順の版{required_from}からは、テスト先行のTest Taskの"
            f"チェックリストに、文面が「{config['gate_phrase']}」で始まる項目（verified_by: [gate]）が必要です"
            for t in tasks if _is_unit_test_first_task(t) and not any(_is_test_code_review_gate(t, i) for i in t.get("checklist") or [])]


def _test_code_review_gate_problems(task: dict, feature: dict, accept_ids: set[str]) -> tuple[list[str], dict[str, dict]]:
    """テストコードの敵対レビューのゲートを、passedにする前に確かめる。返す辞書は、受け入れ対象になりうる未解決の致命的・重要の指摘。"""
    problems = []
    if int((feature.get("review_rounds") or {}).get(_test_code_review_round_point(task["id"]), 0)) < 1:
        problems.append("テストコードの敵対レビューが取り込まれていません（run-test-code-review で実行し、import-test-code-review で取り込んでください）")
    mine = [rf for rf in _all_entities("review_finding") if rf.get("review_point") == TEST_CODE_REVIEW_POINT and rf.get("task_id") == task["id"]]
    open_blocking = {rf["id"]: rf for rf in mine if rf.get("status") == "open" and rf.get("type") != "unverified"
                     and rf.get("severity") in _BLOCKING_SEVERITIES}
    unresolved = sorted(i for i in open_blocking if i not in accept_ids)
    if unresolved:
        problems.append(f"未解決の致命的・重要の指摘：{', '.join(unresolved)}。testerがテストを直して resolve-finding で解消するか、"
                        "今回直せないものは未決事項（TBD-*）に登録してから --accept-major <ID> --accept-major-ref <TBD-ID> --by <STK-*> で受け入れてください")
    pending = sorted(rf["id"] for rf in mine if rf.get("status") == "rejected" and rf.get("reject_check") == "pending")
    if pending:
        problems.append(f"確認されていない、致命的・重要の「採らない」：{', '.join(pending)}（verify-rejects で確かめる）")
    return problems, open_blocking


def _adversary_gate_problems(feature_id: str, feature: dict, accept_major_ids: set[str]) -> list[str]:
    """計画の承認の前提のうち、計画の敵対検証に関するもの（Featureだけ。結合テスト計画は対象外）。"""
    if _is_integration(feature_id):
        return []
    problems = []
    checked = (feature.get("adversary") or {}).get("checked_version")
    if checked != feature.get("plan_version"):
        problems.append(f"今の計画（版{feature.get('plan_version')}）に対する敵対検証がありません（検証済みの版：{checked or '無し'}）。"
                        "run-adversary（計画を直した後は run-adversary --since）を実行し、import-adversary で取り込んでください")
    mine = [rf for rf in _all_entities("review_finding")
            if rf.get("feature_id") == feature_id and rf.get("review_point") == ADVERSARY_REVIEW_POINT]
    untriaged = sorted(rf["id"] for rf in mine if rf.get("status") == "open" and not rf.get("triage"))
    if untriaged:
        problems.append(f"仕分けの無い敵対検証の指摘：{', '.join(untriaged)}（事実を確かめてから triage-adversary で仕分ける）")
    # 待ち行列に入れた指摘（queue_mutation）は、実装の後に変異の実行で閉じるので、計画の承認を止めない
    blocking = sorted(rf["id"] for rf in mine if rf.get("status") == "open" and rf.get("type") != "unverified"
                      and rf.get("severity") in _BLOCKING_SEVERITIES and rf["id"] not in accept_major_ids
                      and not _queued_for_mutation(rf))
    if blocking:
        problems.append(f"未解決の致命的・重要の敵対検証の指摘：{', '.join(blocking)}。直して resolve-finding で解消するか、"
                        "今回直せないものは未決事項（TBD-*）に登録してから --accept-major <ID> --accept-major-ref <TBD-ID> で受け入れる")
    pending = sorted(rf["id"] for rf in mine if rf.get("status") == "rejected" and rf.get("reject_check") == "pending")
    if pending:
        problems.append(f"確認されていない、致命的・重要の「採らない」：{', '.join(pending)}（verify-rejects で確かめる）")
    return problems


def _open_blocking_quality_findings(feature_id: str) -> list[str]:
    return [rf["id"] for rf in _all_entities("review_finding")
            if rf.get("feature_id") == feature_id and rf.get("review_point") == QUALITY_REVIEW_POINT
            and rf.get("type") != "unverified" and rf.get("severity") in _BLOCKING_SEVERITIES
            and rf.get("status") not in ("resolved", "accepted")]


def _unverified_findings(review_findings: list[dict]) -> list[dict]:
    """レビュアーが確認できなかった項目（type=unverifiedのFinding）。"""
    return [rf for rf in review_findings if rf.get("type") == "unverified"]


def _unverified_summary_line(review_findings: list[dict]) -> str:
    """承認サマリーの1行。未確認が何件あり、何件が人に受け入れられたかを示す（approvedの陰に隠れないようにする）。"""
    items = _unverified_findings(review_findings)
    if not items:
        return "- レビュアーが確認できなかった項目（unverified）：無し"
    open_ids = [rf["id"] for rf in items if rf.get("status") == "open"]
    accepted = [rf["id"] for rf in items if rf.get("status") == "accepted"]
    resolved = [rf["id"] for rf in items if rf.get("status") == "resolved"]
    parts = [f"{len(items)}件"]
    if open_ids:
        parts.append(f"未受入 {len(open_ids)}件（{', '.join(open_ids)}）")
    if accepted:
        parts.append(f"受け入れ済み {len(accepted)}件")
    if resolved:
        parts.append(f"解消済み {len(resolved)}件")
    return "- レビュアーが確認できなかった項目（unverified）：" + "、".join(parts)


def _legacy_features() -> list[tuple[dict, str]]:
    """現在より古い手順の版で閉じたFeatureと、その扱いの状態（未決／受入済み／後付け検証中）を返す。
    process_versionの記録が無いclosedのFeatureは、記録を始める前の版（_UNRECORDED_PROCESS_VERSION）で閉じたものとみなす。"""
    current = _current_process_version()
    out = []
    for f in sorted(_catalog_features(), key=lambda f: f["feature_id"]):
        legacy = f.get("legacy") or {}
        if f.get("status") == "closed" and _feature_process_version(f) < current:
            out.append((f, "受入済み" if legacy.get("decision") == "accepted" else "未決"))
        elif _is_legacy_retrofit(f) and f.get("status") != "closed":
            out.append((f, "後付け検証中"))
    return out


def _blocks_human_gate(rf: dict) -> bool:
    """人の承認の前提：この指摘が、未解決の致命的・重要として、承認を止めるか。確認できなかった範囲（unverified）は、別に
    --accept-unverifiedで扱う。解消済み・受け入れ済みは止めない。**別の目の確認（verify-rejects）で「採らない」が認められた指摘
    （rejected・confirmed）も、止めない**（計画の承認が、openの指摘だけを数えるのと同じ）。確認がまだ・覆ったものは、止める。"""
    if rf.get("type") == "unverified" or rf.get("severity") not in _BLOCKING_SEVERITIES:
        return False
    if _queued_for_mutation(rf):     # 待ち行列の指摘は、変異の状態で止める（_mutation_gate_problems）
        return False
    if rf.get("status") in ("resolved", "accepted"):
        return False
    return not (rf.get("status") == "rejected" and rf.get("reject_check") == "confirmed")
