"""retro（実装後の振り返り）：Feature ごとの振り返りの雛形を作る。"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.domain.evidence import _describe_missing_evidence, _required_items_without_valid_evidence
from ledgerlib.domain.gates import _retrospective_path
from ledgerlib.domain.patterns import feature_pattern_counts, second_occurrences
from ledgerlib.paths import REPO_ROOT, RETRO_DIR
from ledgerlib.reporting.cost import _render_cost, _rework_counts
from ledgerlib.store import _all_entities, load_entity, now_iso
from ledgerlib.text import _cell
from ledgerlib.vocab import RETRO_TODO

# ---------- retro（実装後の振り返り） ----------
#
# Featureごとに `docs/05_Development/03_Notes/実装後の振り返り_<FUNC>.md` を置く。
# 自動で埋められる事実（完了の確認・スキップの理由・計画と実績の差分・コスト）は雛形に書き込み、
# 人（メインセッション）は【要記入】の箇所だけを自分の言葉で埋める。
# 【要記入】が残っている間は human-gate --approve を通さない。


def _render_pattern_counts(feature_id: str) -> list[str]:
    """修正の型の件数だけを出す。型の名前は書かない（この文書は、型を見せない役も読める。名前は patterns と提出物）。"""
    occurrences, types, kinds = feature_pattern_counts(feature_id)
    entries = second_occurrences(feature_id)
    return ["### 修正の型（自動）", "",
            f"- この Feature の発生：{occurrences}件・{types}型（" + "、".join(f"{kind} {count}" for kind, count in kinds.items()) + "）",
            f"- 同じ型の2回目：{len(entries)}型（止めを解いていないもの {sum(1 for e in entries if e.blocking)}型）",
            f"- 型の名前と詳細は、`ledger.py patterns` と提出物（`ledger.py report {feature_id}`）で読む", ""]


def _render_retrospective(feature_id: str) -> str:
    feature = load_entity("feature", feature_id)
    if feature is None:
        raise ValueError(f"Feature {feature_id} がLedgerに存在しません")
    tasks = sorted((t for t in _all_entities("task") if t.get("feature_id") == feature_id), key=lambda t: t["id"])
    fu_ids = set(feature.get("functional_units") or [])
    test_cases = sorted((tc for tc in _all_entities("test_case") if tc.get("functional_unit_id") in fu_ids),
                        key=lambda tc: tc["id"])
    executions = [e for e in _all_entities("execution") if e.get("task_id") in {t["id"] for t in tasks}]
    findings = [rf for rf in _all_entities("review_finding") if rf.get("feature_id") == feature_id]
    missing = _required_items_without_valid_evidence(feature_id)
    required_total = sum(1 for t in tasks if t.get("status") == "completed"
                         for i in t.get("checklist", []) if i.get("required", True))

    lines = [f"# 実装後の振り返り　{feature_id}　{feature.get('title', '')}", "",
             f"雛形の生成：{now_iso()}。表・数値は `ledger.py retro` が Ledger から自動で書いた（書き写すだけで、直さない）。"
             "要記入の印（隅付き括弧で囲んだ「要記入」）が付いた箇所だけを自分の言葉で埋め、印は消す。"
             "印が残っている間は `ledger.py human-gate --approve` が通らない。", ""]

    lines += ["## 1. 完了の確認（自動）", "",
              f"- 完了したTaskの必須Checklist項目：{required_total}件、うちvalidなEvidenceが無いもの：{len(missing)}件",
              f"- [ ]が残っているか：{'無し' if not missing else '**あり**（' + _describe_missing_evidence(missing) + '）'}",
              ""]
    skipped = []
    for tc in test_cases:
        if tc.get("applicability") == "not_applicable":
            skipped.append(("Test Case", tc["id"], tc.get("applicability_reason_type") or "(旧記録：種類なし)",
                            tc.get("applicability_reason")))
    for t in tasks:
        if t.get("status") == "cancelled":
            skipped.append(("Task（中止）", t["id"], "-", (t.get("cancelled") or {}).get("reason")))
    lines += ["### スキップした項目と理由", ""]
    if skipped:
        lines += ["| 種別 | ID | 理由の種類 | 理由 |", "|---|---|---|---|"]
        lines += [f"| {k} | {i} | {ty} | {_cell(r)} |" for k, i, ty, r in skipped]
    else:
        lines.append("なし。")
    lines.append("")

    applicability = {a: sum(1 for tc in test_cases if tc.get("applicability") == a)
                     for a in ("applicable", "not_applicable", "deferred")}
    by_severity: dict[str, int] = {}
    for rf in findings:
        by_severity[rf.get("severity", "?")] = by_severity.get(rf.get("severity", "?"), 0) + 1
    replans = feature.get("replan_history") or []
    rc = _rework_counts(feature, tasks, executions)
    lines += ["## 2. 計画と実績の差分", "",
              "| 項目 | 内容（自動） |", "|---|---|",
              f"| 最終の計画版 | {feature.get('plan_version')} |",
              f"| 計画の承認（plan-gate）回数 | {len(feature.get('plan_gates') or [])}回 |",
              f"| 再計画（replan） | {rc['replans']}回（{'、'.join(str(r.get('reason_ref')) for r in replans) or 'なし'}） |",
              f"| Task | {len(tasks)}件（完了{sum(1 for t in tasks if t.get('status') == 'completed')}、"
              f"中止{sum(1 for t in tasks if t.get('status') == 'cancelled')}） |",
              f"| Test Case | applicable {applicability['applicable']}、not_applicable {applicability['not_applicable']}、"
              f"deferred {applicability['deferred']} |",
              f"| Task実行 | {rc['runs']}回（うち失敗・打切り{rc['runs_not_ok']}回） |",
              f"| レビュー指摘 | {len(findings)}件（{'、'.join(f'{k} {v}' for k, v in sorted(by_severity.items())) or 'なし'}） |",
              "", f"{RETRO_TODO}計画どおりだった点、ずれた点とその原因（再計画の理由ごとに。事実と原因を分けて書く）。", ""]

    lines += _render_pattern_counts(feature_id)

    lines += ["## 3. 学んだこと", "",
              "技術的な学びと、プロセス上の改善点を書く。**各項目に、教訓の種類を1つ付ける**："
              "`スクリプト化可能`（`tools/`・Hook等で機械的に防げる）／`タスク化可能`（Skill・Checklist・計画の項目にできる）／"
              "`散文のみ`（判断の心得で、機械化できない）。「〜という手順ミスが起きた」だけで終わらせず、どれに当たるか一言添える。", "",
              "| 学び | 種類 | 具体策（あれば） |", "|---|---|---|",
              f"| {RETRO_TODO} | スクリプト化可能／タスク化可能／散文のみ | |", ""]

    lines += ["## 4. 次回への改善提案", "",
              f"{RETRO_TODO}手順・Skill・`tools/`・計画のしかたへの提案（誰が・どこを・どう直すか）。"
              "すでに案件の振り返りの残課題にあるものは、その番号を書く。", ""]

    lines += ["## 5. コスト実績", ""]
    try:
        lines += [("#" + ln) if ln.startswith("## ") else ln for ln in _render_cost(feature_id).split("\n")[2:]]
    except ValueError as e:
        lines += [f"計測できませんでした：{e}", ""]
    lines += [f"所見（高コストだった工程とその理由。表の数値は書き写さず、意味を自分の言葉で書く）：{RETRO_TODO}", ""]
    return "\n".join(lines)


def cmd_retro(args: argparse.Namespace) -> int:
    path = _retrospective_path(args.feature_id)
    if path.exists() and not args.force:
        print(f"エラー: {path.relative_to(REPO_ROOT).as_posix()} は既にあります。"
              "上書きするなら --force を付けてください（記入済みの内容は消えます）", file=sys.stderr)
        return 1
    try:
        content = _render_retrospective(args.feature_id)
    except ValueError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    RETRO_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"雛形を作りました: {path}")
    print(f"  {RETRO_TODO}が{content.count(RETRO_TODO)}か所あります。すべて埋めてから human-gate に進んでください。")
    return 0
