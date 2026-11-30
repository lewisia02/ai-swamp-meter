"""Featureの報告（show・report・unit-spec・checklist・handover。人が承認の場で読む Markdown を作る）。"""
from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path

import yaml

from ledgerlib.domain.catalog import _load_catalog, _pending_extends
from ledgerlib.domain.connection_map import _load_map, _map_gaps
from ledgerlib.domain.decisions_link import _awaiting_decisions, _decision_gaps, _render_decision_rows
from ledgerlib.domain.evidence import _evidence_for_checklist
from ledgerlib.domain.feature import (
    _catalog_features, _feature_process_version, _feature_scope, _is_gate_item, _is_integration, _is_manual, _is_reopened, _is_retrofit,
    _item_test_case_ids, _tasks_verifying, _test_docs,
)
from ledgerlib.domain.gates import _blocks_human_gate, _legacy_features, _unverified_findings, _unverified_summary_line
from ledgerlib.domain.integration import IT_RESULT_LABELS, _integration_closing_problems, _integration_context, _test_case_state
from ledgerlib.domain.mutant import QUEUE_MUTATION, _feature_mutants
from ledgerlib.domain.patterns import left_candidates, second_occurrences
from ledgerlib.domain.plan_diff import _approved_plan_gates
from ledgerlib.domain.plan_import import _unit_test_ids
from ledgerlib.domain.review import ADVERSARY_REVIEW_POINT, _render_override_lines
from ledgerlib.gitops import _current_head
from ledgerlib.paths import REPO_ROOT
from ledgerlib.reporting.cost import _render_cost
from ledgerlib.reporting.plan_diff_view import _plan_diff_lines
from ledgerlib.store import _all_entities, entity_path, load_entity, now_iso, save_yaml
from ledgerlib.text import _cell, _short
from ledgerlib.vocab import TEST_MODE_RETROFIT, _FAILURE_CLASSES


def cmd_show(args: argparse.Namespace) -> int:
    kind = args.kind
    entity = load_entity(kind, args.id)
    if entity is None:
        print(f"{kind} {args.id} はLedgerに存在しません", file=sys.stderr)
        return 1
    print(yaml.dump(entity, allow_unicode=True, sort_keys=False))
    return 0


def _test_task_marks(task: dict) -> str:
    """単体テスト仕様書の「テスト作成」欄で、Test Task IDに添える印（後付け・開き直した回数）。"""
    return ("（後付け）" if _is_retrofit(task) else "") + (f"（開き直し{len(task['reopen_history'])}回）" if _is_reopened(task) else "")


def _render_reopen_rows(tasks: list[dict]) -> list[str]:
    """完了後に、テストコードだけの不備の直しのために開き直したTest Task（reopen-test-task）の一覧（無ければ空）。
    開き直しは計画の取り直しではない（計画の版は上がらず、敵対検証・再承認を経ない）ため、人が後から追える形で出す。"""
    reopened = [t for t in tasks if t["id"].startswith("TST-") and _is_reopened(t)]
    if not reopened:
        return []
    lines = ["### 2-2. テストの直し（完了済みのTest Taskの開き直し。計画の取り直しではない）", "",
             "| Test Task | 日時 | 理由のTest Case | 今の状態 |", "|---|---|---|---|"]
    for t in sorted(reopened, key=lambda t: t["id"]):
        for h in t["reopen_history"]:
            lines.append(f"| {t['id']} | {h.get('reopened_at')} | {', '.join(h.get('reason_refs') or [])} | {t.get('status')} |")
    return lines + [""]


def _render_adversary_section(feature_id: str, feature: dict) -> list[str]:
    adversary = feature.get("adversary") or {}
    mine = sorted((rf for rf in _all_entities("review_finding")
                   if rf.get("feature_id") == feature_id and rf.get("review_point") == ADVERSARY_REVIEW_POINT),
                  key=lambda rf: rf.get("id", ""))
    lines = ["## 6. 敵対検証の結果と扱い", ""]
    if not adversary and not mine:
        return lines + ["敵対検証は行われていない。", ""]
    runs = adversary.get("runs") or []
    lines += [f"検証した計画の版：{adversary.get('checked_version', '-')}　／　実行：{len(runs)}回（"
              + "、".join(f"版{r.get('plan_version')}・{'差分' if r.get('mode') == 'since' else '全体'}" for r in runs) + "）", ""]
    if not mine:
        return lines + ["指摘は無い。", ""]
    lines += ["| ID | 種類 | 重大度 | 内容 | 仕分け | 理由 | 状態 |", "|---|---|---|---|---|---|---|"]
    for rf in mine:
        triage = rf.get("triage") or {}
        state = rf.get("status", "")
        if rf.get("reject_check"):
            state += f"（確認：{rf['reject_check']}）"
        if rf.get("accepted_ref"):
            state += f"（受け入れ：{rf['accepted_ref']}）"
        if rf.get("quote_not_found"):
            state += "（引用が引用元に見つからない）"
        lines.append(f"| {rf['id']} | {rf.get('type')} | {rf.get('severity')} | {_cell(rf.get('description'))} "
                     f"| {triage.get('action', '（未）')} | {_cell(triage.get('reason'))} | {state} |")
    # 致命的・重要の「採らない」の確認の履歴。確認で取り消され、仕分けをやり直した後も、指摘に残る履歴を出す
    verdict_labels = {"finding_is_wrong": "指摘は事実と違う（採らないを認めた）", "finding_is_correct": "指摘は正しい（採らないを取り消し）",
                      "cannot_tell": "判断できない（採らないを取り消し）"}
    checked = [(rf, h) for rf in mine for h in rf.get("reject_check_history") or []]
    if checked:
        lines += ["", "「採らない」の確認の履歴（別のエージェントが、理由の証拠どおりに指摘が事実と違うかを確かめた結果）：", ""]
        lines += [f"- {rf['id']}：{verdict_labels.get(h.get('verdict'), h.get('verdict'))}。根拠：{_cell(h.get('evidence'))}（{h.get('at')}）"
                  for rf, h in checked]
    return lines + [""] + _render_mutation_rows(feature_id)


def _render_sweep_rows(feature_id: str) -> list[str]:
    """同種の洗い出しで、直さなかった箇所と理由（AI の判断の報告）。この Feature に洗い出しの記録が無ければ何も出さない。"""
    swept, left = left_candidates(feature_id)
    if not swept:
        return []
    lines = ["### 同種の残り（洗い出しで見つけ、今回は直さないと判断した箇所）", ""]
    if not left:
        return lines + ["（無し）", ""]
    lines += ["| 型 | きっかけ | 場所 | 直さない理由 |", "|---|---|---|---|"]
    lines += [f"| {pattern_id} | {occurrence} | {_cell(location)} | {_cell(reason)} |" for pattern_id, occurrence, location, reason in left]
    return lines + [""]


def _render_second_occurrence_rows(feature_id: str) -> list[str]:
    """同じ型の2回目と、止めを解いた記録（事実）。この Feature に2回目が無ければ何も出さない。"""
    entries = second_occurrences(feature_id)
    if not entries:
        return []
    lines = ["### 同じ型の2回目", "", "| 型 | この Feature の発生 | 先に起きた Feature | 恒久策 | 反応の無い発生 | 人の上書き |", "|---|---|---|---|---|---|"]
    for entry in entries:
        fixes = "；".join(f"{f['kind']}：{f['location']}（{f['summary']}）" for f in entry.fixes) or "無し"
        override = f"{entry.override['by']}：{entry.override['reason']}" if entry.override else "無し"
        lines.append(f"| {entry.pattern_id} | {_cell(', '.join(entry.triggers) or entry.unreadable)} | {', '.join(entry.earlier_features)} | {_cell(fixes)} | "
                     f"{', '.join(entry.missing_reactions) or '無し'} | {_cell(override)} |")
    return lines + [""]


def _render_mutation_rows(feature_id: str) -> list[str]:
    """変異の待ち行列：待ち行列の指摘ごとの変異（試行ごと）と結果。書き手の scope_check と要約・人の裁定を、人が読めるように出す
    （scope_check は自己申告なので、要約と編集が反例どおりかは人が読んで確かめる）。待ち行列の指摘が無ければ何も出さない。"""
    queued = sorted((rf for rf in _all_entities("review_finding")
                     if rf.get("feature_id") == feature_id and (rf.get("triage") or {}).get("action") == QUEUE_MUTATION),
                    key=lambda rf: rf["id"])
    if not queued:
        return []
    mutants = _feature_mutants(feature_id)
    lines = ["### 変異の待ち行列（実装の後に、指摘の反例を誤った実装として当てて、テストが捕まえるかを確かめた結果）", "",
             "| 指摘 | 指摘の状態 | 変異 | 試行 | 結果 | scope_check | 要約 | 落ちたテスト | 人の裁定 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for rf in queued:
        mine = sorted((m for m in mutants if m.get("finding_id") == rf["id"]), key=lambda m: int(m.get("attempt") or 0))
        if not mine:
            lines.append(f"| {rf['id']} | {rf.get('status')} | （まだ無い） | - | - | - | - | - | - |")
        for m in mine:
            result = m.get("result") or {}
            failed = "、".join(f["test"] for f in (result.get("failed") or [])[:3]) or "-"
            ruling = m.get("resolution") or {}
            ruled = f"{ruling.get('kind')}（{ruling.get('by')}、{ruling.get('ref') or _cell(ruling.get('reason'))}）" if ruling else "-"
            summary = m.get("not_applicable_reason") or m.get("summary")
            lines.append(f"| {rf['id']} | {rf.get('status')} | {m['id']} | {m.get('attempt')} | {m.get('status')} "
                         f"| {_cell(m.get('scope_check'))} | {_cell(summary)} | {_cell(failed)} | {ruled} |")
    return lines + [""]


def _render_unverified_block(review_findings: list[dict]) -> list[str]:
    """提出物の冒頭に、確認できなかった項目を出す。未受入が無ければ何も出さない。"""
    open_items = [rf for rf in _unverified_findings(review_findings) if rf.get("status") == "open"]
    if not open_items:
        return []
    lines = [
        "## 承認の前に：レビュアーが確認できなかった項目",
        "",
        "次の項目は、問題が見つかったのではなく、レビュアーが**確認できなかった**範囲である。"
        "Reviewer総合判定がapprovedでも、ここは確かめられていない。内容を読み、受け入れるかを判断する"
        "（受け入れる場合は `human-gate --approve --accept-unverified <ID>`）。",
        "",
        "| Finding | 深刻度 | 内容 | 対象 |",
        "|---|---|---|---|",
    ]
    for rf in open_items:
        target = rf.get("related_task_id") or rf.get("related_functional_unit_id") or "-"
        lines.append(f"| {rf['id']} | {rf['severity']} | {' '.join(rf['description'].split())} | {target} |")
    lines.append("")
    return lines


def _render_decision_block(feature: dict) -> list[str]:
    """提出物の冒頭に、確認待ちの決定と、計画に対応が無い決定を出す。どちらも無ければ何も出さない。"""
    if not _awaiting_decisions(feature) and not _decision_gaps(feature["feature_id"]):
        return []
    return [
        "## 承認の前に：確認待ちの決定・計画に対応が無い決定",
        "",
        "確認待ちの決定は、本文を読んで確認する（`human-gate --approve --confirm-decision <ID>`）。"
        "[gap]は、計画（FU・Test Case）に伝わっていない決定で、計画を直すか、対応が要らない場合に限り免除する"
        "（`--exempt-decision <ID> --exempt-reason <理由>`）。",
        "",
        *_render_decision_rows(feature["feature_id"]),
        "",
    ]


INTEGRATION_OPEN_ITEMS = "2-3. 残課題"   # 結合テスト結果の、締めの前提を満たしていない点の節（レビューのパックが名前で指す）


def _integration_result_sections(feature_id: str) -> list[str]:
    """結合テスト結果（DOC-F6-002）の中身：実施結果・検出不具合・残課題・合否判定。"""
    ctx = _integration_context()
    tcs = [tc for tc in ctx["test_cases"] if ctx["fu_feature"].get(tc.get("functional_unit_id")) == feature_id]
    labels = {k: names[0] for k, names in IT_RESULT_LABELS.items()}
    states = {tc["id"]: _test_case_state(tc, ctx) for tc in tcs}
    counts = {k: sum(s == k for s in states.values()) for k in labels}
    lines = ["### 2-1. 実施結果", "",
             f"全{len(tcs)}件：" + "・".join(f"{labels[k]} {counts[k]}" for k in labels), "",
             "| ID | 種類 | 確かめ方 | 結果 | 合格した時点 | 感度確認 | 手で確かめた記録 |", "|---|---|---|---|---|---|---|"]
    for tc in tcs:
        sens = tc.get("sensitivity") or {}
        sens_text = sens.get("how") or (f"免除：{sens['exempt_reason']}" if sens.get("exempt_reason") else
                                        ("-" if _is_manual(tc) else "（記録なし）"))
        manual = tc.get("manual_check") or {}
        lines.append(f"| {tc['id']} | {tc.get('integration_kind') or '業務シナリオ'} | {tc.get('verification_method', 'automated')} "
                     f"| {labels[states[tc['id']]]} | {str(tc.get('executed_revision') or '-')[:8]} | {_cell(sens_text)} "
                     f"| {_cell((manual.get('checked_by', '') + ' ' + manual.get('note', '')).strip() or '-')} |")
    lines += ["", "### 2-2. 検出不具合", "",
              "| ID | 分類 | 内容 | 戻し先 | 状態 |", "|---|---|---|---|---|"]
    defects = []
    for tc in tcs:
        for f in tc.get("failure_history") or []:
            # replaced_at は、合格の前に次の失敗で置き換えた記録（record-failure）。合格で解消したのではない
            defects.append((tc["id"], f, "次の失敗に置き換え" if f.get("replaced_at") else "解消（合格を確認）"))
        if tc.get("failure"):
            defects.append((tc["id"], tc["failure"], "未解消"))
    lines += [f"| {tid} | {_FAILURE_CLASSES.get(f.get('class'), f.get('class', '-'))} | {_cell(f.get('note'))} "
              f"| {_cell(f.get('fix') or '-')} | {state} |" for tid, f, state in defects] or ["| - | - | （無し） | - | - |"]
    problems = _integration_closing_problems(feature_id)
    lines += ["", f"### {INTEGRATION_OPEN_ITEMS}", ""]
    lines += [f"- {p}" for p in problems] or ["（無し）"]
    lines += ["", "### 2-4. 合否判定", "",
              "合格（すべてが今のコードで合格し、自動テストに感度確認があり、テストが無いつなぎ目・取り込み漏れが無い）" if not problems
              else f"不合格（残課題 {len(problems)}件。2-3を参照）", ""]
    return lines


def _render_feature_report(feature_id: str) -> str:
    """Task Ledgerから単体テスト仕様書・結果・トレーサビリティ表・
    Human Gate承認サマリーを生成する。Ledgerを正本とし、
    この生成物は承認時点のスナップショットとして保持する（手修正はLedgerへ反映されない）。"""
    feature = load_entity("feature", feature_id)
    if feature is None:
        raise ValueError(f"Feature {feature_id} がLedgerに存在しません")

    functional_units = [
        fu for fu in _all_entities("functional_unit")
        if fu.get("feature_id") == feature_id
    ]
    fu_ids = {fu["id"] for fu in functional_units}
    tasks = [t for t in _all_entities("task") if t.get("feature_id") == feature_id]
    test_cases = [tc for tc in _all_entities("test_case") if tc.get("functional_unit_id") in fu_ids]
    evidences = _all_entities("evidence")
    review_findings = [
        rf for rf in _all_entities("review_finding") if rf.get("feature_id") == feature_id
    ]

    commit = _current_head() or "(不明)"
    generated_at = now_iso()

    human_gate = feature.get("human_gate") or {}
    lines = [
        "---",
        f"document_id: {_test_docs(feature_id)['result_id']}",
        f"title: {_test_docs(feature_id)['result']}（{feature_id} {feature.get('title', '')}）",
        f"phase: {'integration_test' if _is_integration(feature_id) else 'coding'}",
        f"status: {'approved' if human_gate.get('decision') == 'approved' else 'review'}",
        f"feature_id: {feature_id}",
        f"generated_at: {generated_at}",
        f"plan_version: {feature.get('plan_version')}",
        f"subject_revision: {commit}",
        "source: ledger.py report（Task Ledgerが正本。この生成物は承認時点のスナップショット。手修正はLedgerへ反映されないため、修正はLedger側で行って再生成する）",
        "---",
        "",
        f"# {feature_id}　{feature.get('title', '')}　完了報告一式",
        "",
        f"Feature状態：{feature.get('status')}　/　計画版：{feature.get('plan_version')}",
        "",
        *_render_unverified_block(review_findings),
        *_render_decision_block(feature),
        "## 1. 実装チェックリスト（結果）",
        "",
    ]
    # 計画時に人が承認したものと同じ表を、結果を埋めた状態で載せる（見出し行は除く）
    lines += _render_checklist(feature_id).splitlines()[2:]
    lines.append("")

    lines += [f"## 2. {_test_docs(feature_id)['result']}（{_test_docs(feature_id)['result_id']}相当）", ""]
    if _is_integration(feature_id):
        lines += _integration_result_sections(feature_id)
    else:
        lines.append("| Test Case | 適用判断 | 失敗確認（実装前） | 実行結果 | 根拠Evidence |")
        lines.append("|---|---|---|---|---|")
    for tc in ([] if _is_integration(feature_id) else test_cases):
        if tc.get("applicability") != "applicable":
            continue
        # このTest Case IDをverified_byに持つChecklist項目に紐づくEvidenceを集める
        related_evd: list[str] = []
        for t in tasks:
            for item in t.get("checklist", []):
                if tc["id"] in (item.get("verified_by") or []):
                    related_evd += [e["evidence_id"] for e in _evidence_for_checklist(item["id"], evidences)]
        related_evd = sorted(set(related_evd))
        red = ("後付け（失敗確認なし）" if tc.get("verification_mode") == TEST_MODE_RETROFIT
               else tc.get("red_confirmed_revision") or "(記録なし)")
        lines.append(f"| {tc['id']} | {tc.get('applicability')} | {red} | {tc.get('execution_result', 'not_run')} | {', '.join(related_evd) or '(無し)'} |")
    lines.append("")
    lines += _render_reopen_rows(tasks)

    lines += ["## 3. トレーサビリティ表（REQ → AC → FU → Task/Test Case → Evidence）", ""]
    lines.append("| Requirement | Functional Unit | Task | Checklist | verified_by | Evidence |")
    lines.append("|---|---|---|---|---|---|")
    for fu in functional_units:
        reqs = ", ".join(fu.get("source_requirements") or [])
        related_tasks = [t for t in tasks if fu["id"] in (t.get("functional_units") or [])]
        if not related_tasks:
            lines.append(f"| {reqs} | {fu['id']} | (無し) | - | - | - |")
            continue
        for t in related_tasks:
            for item in t.get("checklist", []):
                evd = _evidence_for_checklist(item["id"], evidences)
                evd_ids = ", ".join(e["evidence_id"] for e in evd) or "(無し)"
                lines.append(
                    f"| {reqs} | {fu['id']} | {t['id']} | {item['id']} "
                    f"| {', '.join(item.get('verified_by') or []) or '-'} | {evd_ids} |"
                )
    lines.append("")

    lines += ["## 4. レビュー結果", ""]
    if not review_findings:
        lines.append("（Reviewerの報告は未登録）")
    else:
        lines.append("| Finding | 種類 | 深刻度 | 内容 | 対象 |")
        lines.append("|---|---|---|---|---|")
        for rf in review_findings:
            target = rf.get("related_task_id") or rf.get("related_functional_unit_id") or "-"
            # Markdownテーブルの1セルは改行を含められない。YAMLのブロックスカラー（>）由来の
            # 改行をスペースへ畳んでから埋め込む（表が崩れるバグの修正）。
            description = " ".join(rf["description"].split())
            lines.append(f"| {rf['id']} | {rf['type']} | {rf['severity']} | {description} | {target} |")
        last_review = feature.get("last_review") or {}
        lines.append("")
        lines.append(f"総合判定：**{last_review.get('overall_judgment', '(未登録)')}**")
        review_notes = last_review.get("notes") or []
        if review_notes:
            lines += ["", "レビュアーの注記（判断に迷った点など。承認の条件にはならない）：", ""]
            for note in review_notes:
                lines.append(f"- {' '.join(str(note).split())}")
    lines.append("")
    lines += _render_mutation_rows(feature_id)
    lines += _render_sweep_rows(feature_id)
    lines += _render_second_occurrence_rows(feature_id)

    if _is_integration(feature_id):
        sent = [tc for tc in test_cases if tc.get("test_level") == "system" and tc.get("applicability") == "deferred"]
        lines += ["## 5. 総合テストへ送る業務シナリオ", ""]
        lines += [f"- {tc['id']}　{_cell(tc.get('condition'))}（送り先：{_cell(tc.get('deferred_until'))}）" for tc in sent] or ["（無し）"]
    else:
        lines += ["## 5. 結合テストへの引継ぎ", ""]
        lines += _render_handover_rows(test_cases)
    lines.append("")

    lines += ["## 6. Human Gate承認サマリー", ""]
    required_unmet = []
    for t in tasks:
        if t.get("status") != "completed":
            required_unmet.append(f"{t['id']}（status={t.get('status')}）")
    # human-gate と同じ判定（受け入れ済み・確認済みの却下・変異の待ち行列の指摘は止めない。待ち行列は上の変異の欄に出る）
    blocking_findings = [rf for rf in review_findings if _blocks_human_gate(rf)]
    lines.append(f"- 全Task完了：{'OK' if not required_unmet else '未完了あり: ' + ', '.join(required_unmet)}")
    lines.append(f"- 承認を止める未解決のcritical/high/major Finding：{'無し' if not blocking_findings else ', '.join(rf['id'] for rf in blocking_findings)}")
    lines.append(f"- Reviewer総合判定：{(feature.get('last_review') or {}).get('overall_judgment', '(未登録)')}")
    lines.append(_unverified_summary_line(review_findings))
    lines.append("")
    lines += _render_override_lines(feature)
    if human_gate.get("decision") == "approved":
        lines.append(f"承認者：{human_gate.get('decided_by')}　承認日：{human_gate.get('decided_at')}")
    else:
        lines.append("承認者：＿＿＿＿＿＿＿＿＿＿　承認日：＿＿＿＿＿＿＿＿＿＿")
    lines.append("")

    lines += ["## 7. コスト実績", ""]
    try:
        lines += [("#" + ln) if ln.startswith("## ") else ln for ln in _render_cost(feature_id).split("\n")[2:]]
    except ValueError as e:
        lines += [f"計測できませんでした：{e}", ""]

    return "\n".join(lines)


_EXCLUSION_LABELS = {"shared_derivation": "共通の導出関数で担保済み", "version_check": "版照合で担保済み",
                     "unit_tested": "単体テストで確認済み", "cannot_co_occur": "同時に起こりえない", "not_in_scope": "今回の範囲外"}


def _render_integration_spec(feature_id: str, status: str) -> str:
    """結合テスト仕様書（DOC-F6-001）：方針・対象（連携の地図）・環境・ケース・業務シナリオ・テストが無いつなぎ目。"""
    feature, fus, _, tcs = _feature_scope(feature_id)
    approvals = _approved_plan_gates(feature)
    version = f"1.{len(approvals) - 1}" if status == "approved" else f"0.{feature.get('plan_version')}"
    its = [tc for tc in tcs if tc.get("test_level") == "integration"]
    scen = [tc for tc in tcs if tc.get("test_level") == "system" and tc.get("applicability") != "deferred"]
    scen_sent = [tc for tc in tcs if tc.get("test_level") == "system" and tc.get("applicability") == "deferred"]
    cmap = _load_map()
    envs = sorted(_all_entities("environment"), key=lambda e: e["id"])

    def prereq(tc: dict) -> str:
        parts = [", ".join(tc.get("requires_elements") or []) or "-", ", ".join(tc.get("requires_env") or []) or "-"]
        if tc.get("requires_decisions"):
            parts.append(", ".join(tc["requires_decisions"]))
        return " ／ ".join(parts)

    lines = [
        "---", "document_id: DOC-F6-001", f"title: 結合テスト仕様書（{feature_id} {feature.get('title', '')}）",
        "phase: integration_test", f"status: {status}", f"version: \"{version}\"", f"feature_id: {feature_id}",
        f"plan_version: {feature.get('plan_version')}", f"last_updated: {datetime.date.today().isoformat()}",
        f"subject_revision: {_current_head() or '(不明)'}",
        "source: ledger.py unit-spec（Task Ledgerが正本。手修正はLedgerへ反映されないため、計画を直してimport-planし、再生成する）",
        "---", "", f"# 結合テスト仕様書　{feature_id}　{feature.get('title', '')}", "",
        "## 1. 方針", "",
        "- 結合テストは3種類に分ける：契約（contract。単体でモックした相手と実物の一致）、機能間のつなぎ目（seam。連携の地図の組）、"
        "実物との結合（real。1つの機能を実DB・別プロセス・実時間などと組み合わせた挙動）。複数機能を通した業務の流れは「業務シナリオ」の節で確かめる。",
        "- 各テストは、前提（必要な設計要素・環境・決定）が揃ったものから実行する（`ledger.py it-board`）。テストコードは前提が揃ってから書く。",
        "- 必要な設計要素は、機能一覧でその要素を作る・後から足すとされたFeatureが**すべて**閉じたときに揃ったとみなす（安全側の判定）。"
        "土台だけで確かめられるテストも、後から足す作業が終わるまで待つ。",
        "- 総合テストを実施する案件では、業務シナリオを総合テストへ送り（deferred）、結合テストの締めの対象にしない。実施しない案件では、結合テストの中で確かめ、締めの対象にする。",
        "- 自動テストは、書いた直後につなぎ目を故意に壊して落ちることを確かめる（感度確認。`ledger.py record-sensitivity`）。",
        "- 失敗は、製品不具合・テスト不良・環境問題に分類し、戻し先とともに記録する（`ledger.py record-failure`）。",
        "- 締め：すべてが今のコードで合格し、感度確認があり、テストが無いつなぎ目が無いことを、Human Gateの前提とする。", "",
        "## 2. 対象（連携の地図）", "",
    ]
    if cmap:
        refs: dict[str, list[str]] = {}
        for tc in its:
            for r in tc.get("connection_refs") or []:
                refs.setdefault(r, []).append(tc["id"])
        lines += [f"連携の地図：版{cmap.get('map_version', '-')}（承認：{cmap.get('approved_by', '-')}）", "",
                  "| 組 | 種類 | 両端 | 説明 | 確かめるIT／除外 |", "|---|---|---|---|---|"]
        for link in cmap.get("links", []):
            ex = link.get("exclusion")
            how = (f"除外（{_EXCLUSION_LABELS.get(ex['reason_type'], ex['reason_type'])}：{ex['reason']}）" if ex
                   else ", ".join(refs.get(link["id"], [])) or "**テストが無い**")
            lines.append(f"| {link['id']} | {link['kind']} | {_cell(', '.join(link['from']))} → {_cell(', '.join(link['to']))} "
                         f"| {_cell(link['description'])} | {_cell(how)} |")
    else:
        lines.append("連携の地図はまだありません（`ledger.py import-map`）。地図が無い間は、機能間のつなぎ目の網羅を判定しない。")
    lines += ["", "## 3. 環境", ""]
    if envs:
        lines += ["| 環境の能力 | 内容 | 用意の手順 | 状態 |", "|---|---|---|---|"]
        lines += [f"| {e['id']} | {_cell(e.get('title'))} | {_cell(e.get('setup_ref'))} | "
                  f"{'用意済み' if e.get('status') == 'ready' else '未用意'} |" for e in envs]
    else:
        lines.append("（環境の能力の定義は無い）")
    lines += ["", "## 4. ケース", ""]
    for fu in sorted(fus, key=lambda f: f["id"]):
        rows = [tc for tc in its if tc.get("functional_unit_id") == fu["id"]]
        if not rows:
            continue
        lines += [f"### {fu['id']}　{fu.get('name', '')}", "", _cell(fu.get("objective")), "",
                  "| ID | 種類 | 観点 | 確かめ方 | 前提（要素 ／ 環境 ／ 決定） | 確認内容 | 期待結果 | 地図の組 |",
                  "|---|---|---|---|---|---|---|---|"]
        lines += [f"| {tc['id']} | {tc.get('integration_kind', '-')} | {_cell(tc.get('viewpoint'))} "
                  f"| {tc.get('verification_method', 'automated')} | {_cell(prereq(tc))} | {_cell(tc.get('condition'))} "
                  f"| {_cell(tc.get('expected_result'))} | {_cell(', '.join(tc.get('connection_refs') or []))} |" for tc in rows]
        lines.append("")
    lines += ["## 5. 業務シナリオ", ""]
    if scen:
        lines += ["| ID | 確かめ方 | 前提（要素 ／ 環境 ／ 決定） | 流れ | 期待結果 |", "|---|---|---|---|---|"]
        lines += [f"| {tc['id']} | {tc.get('verification_method', 'user_check')} | {_cell(prereq(tc))} "
                  f"| {_cell(tc.get('condition'))} | {_cell(tc.get('expected_result'))} |" for tc in scen]
    else:
        lines.append("（結合テストの中で確かめる業務シナリオは無い）")
    if scen_sent:
        lines += ["", "### 総合テストへ送る業務シナリオ", "", "| ID | 流れ | 期待結果 | 送り先 | 理由 |", "|---|---|---|---|---|"]
        lines += [f"| {tc['id']} | {_cell(tc.get('condition'))} | {_cell(tc.get('expected_result'))} "
                  f"| {_cell(tc.get('deferred_until'))} | {_cell(tc.get('applicability_reason'))} |" for tc in scen_sent]
    gaps = _map_gaps()
    lines += ["", "## 6. テストが無いつなぎ目", ""]
    lines += [f"- {link['id']}（{link['kind']}）{', '.join(link['from'])} → {', '.join(link['to'])}：{link['description']}"
              for link in gaps] or ["（無し）"]
    lines += [""] + _plan_diff_lines(feature_id, feature, status, "## 7. 前回承認した版からの差分")
    return "\n".join(lines) + "\n"


def _render_unit_spec(feature_id: str, status: str) -> str:
    feature, fus, tasks, tcs = _feature_scope(feature_id)
    task_by_id = {t["id"]: t for t in tasks}
    has_retrofit = any(_is_retrofit(t) for t in tasks)
    approvals = _approved_plan_gates(feature)
    version = f"1.{len(approvals) - 1}" if status == "approved" else f"0.{feature.get('plan_version')}"
    lines = [
        "---",
        f"document_id: {_test_docs(feature_id)['spec_id']}",
        f"title: {_test_docs(feature_id)['spec']}（{feature_id} {feature.get('title', '')}）",
        "phase: coding",
        f"status: {status}",
        f"version: \"{version}\"",
        f"feature_id: {feature_id}",
        f"plan_version: {feature.get('plan_version')}",
        f"last_updated: {datetime.date.today().isoformat()}",
        f"subject_revision: {_current_head() or '(不明)'}",
        "related_items:",
        *[f"  - {fu['id']}" for fu in fus],
        "source: ledger.py unit-spec（Task Ledgerが正本。手修正はLedgerへ反映されないため、修正はtest-plannerの計画を直してimport-planし、再生成する）",
        "---",
        "",
        f"# {_test_docs(feature_id)['spec']}　{feature_id}　{feature.get('title', '')}",
        "",
        "## 1. 方針",
        "",
        "- 各テストケースは、対応する実装（Dev Task）より先にテストコード化する（Test Task）。",
        "- 実装前に、テストが実行されて失敗することを確認する（`ledger.py validate`がTest Taskで機械的に確認）。",
        "- 実装後に、同じテストが通ることを確認する（`ledger.py validate`がDev Taskで機械的に確認）。テストコードは実装側から変更できない（保護対象）。",
        *(["- **「テスト作成」欄に（後付け）とあるテストケースは、既存の実装に対して後から書くテストである。** "
           "実装前の失敗確認はできず、既存の実装に対して通ることだけを確認する。実装の誤りをテストが「正しい」と"
           "固定しないよう、確認内容・期待結果は実装ではなく要件・設計から書く。"] if has_retrofit else []),
        "",
        "## 2. 対象",
        "",
        f"- Feature：{feature_id}　{feature.get('title', '')}",
        f"- Requirement：{', '.join(feature.get('source_requirements') or [])}",
        "",
        "### 2.1 関係する決定（意思決定管理表の関連項目から機械的に抽出）",
        "",
        "確認待ちの決定は、承認（plan-gate）の際に本文を読んで確認する。[gap]は、計画（FU・Test Case）に対応が無い決定。",
        "",
        *_render_decision_rows(feature_id),
        "",
        "## 3. テストケース（Functional Unitごと）",
        "",
    ]
    for fu in fus:
        lines += [
            f"### {fu['id']}　{fu.get('name', '')}",
            "",
            f"- 目的：{_cell(fu.get('objective'))}",
            f"- Requirement：{', '.join(fu.get('source_requirements') or []) or '—（共通部分。実装契約：' + ', '.join(fu.get('source_decisions') or []) + '）'}"
            f"　／　Acceptance Criteria：{', '.join(fu.get('acceptance_criteria') or [])}",
            "",
            "| ID | 観点 | 確認内容（前提・入力・操作） | 期待結果 | リスク | テスト作成 | 実装 |",
            "|---|---|---|---|---|---|---|",
        ]
        for tc in [t for t in tcs if t.get("functional_unit_id") == fu["id"] and t.get("applicability") == "applicable"]:
            lines.append(
                f"| {tc['id']} | {tc.get('viewpoint')} | {_cell(tc.get('condition') or tc.get('generation_reason'))} "
                f"| {_cell(tc.get('expected_result'))} | {tc.get('risk_level', '-')} "
                f"| {', '.join(t + _test_task_marks(task_by_id[t]) for t in _tasks_verifying(tc['id'], tasks, 'TST-')) or '(無し)'} "
                f"| {', '.join(_tasks_verifying(tc['id'], tasks, 'DEV-')) or '既存'} |"
            )
        others = [t for t in tcs if t.get("functional_unit_id") == fu["id"] and t.get("applicability") == "not_applicable"]
        if others:
            lines += ["", "適用しない観点：", ""]
            lines += [f"- {tc['viewpoint']}（{tc['id']}）：{_cell(tc.get('applicability_reason'))}" for tc in others]
        lines.append("")
    lines += ["## 4. 結合テストへ引き継ぐ観点（この工程では確かめない）", ""]
    lines += _render_handover_rows(tcs)
    lines += ["", "## 5. 変更履歴", "", "| 計画版 | 判断 | 判断者 | 日時 | 備考 |", "|---|---|---|---|---|"]
    for g in feature.get("plan_gates") or []:
        lines.append(f"| {g['plan_version']} | {g['decision']} | {g['decided_by']} | {g['decided_at']} | {_cell(g.get('note'))} |")
    lines.append("")
    lines += _plan_diff_lines(feature_id, feature, status, "### 5.1 前回承認した版からの差分")
    if not _is_integration(feature_id):
        lines += _render_adversary_section(feature_id, feature)
        lines += _render_interface_contract_section([t for t in tasks if str(t["id"]).startswith("DEV-")])
    lines += _render_override_lines(feature)
    return "\n".join(lines)


def _contract_element_text(element: dict) -> str:
    kind = element.get("kind")
    if kind == "module":
        return element["path"]
    if kind == "function":
        sig = element["signature"].strip()
        return f"{sig if sig.startswith(element['name']) else element['name'] + sig}（{element['path']}）"   # 名前まで書いた署名も、名前なしの署名も、同じ見た目にする
    if kind == "api_call":
        return f"{element['method']} {element['path']}　項目：{', '.join(element.get('fields') or []) or '（無し）'}"
    if kind == "ui_marker":
        return f"{element['marker']}（{element['path']}）→ {element['target']}"
    return str(element.get("text", ""))


def _render_interface_contract_section(tasks: list[dict]) -> list[str]:
    """単体テスト仕様書の節「接点の契約」。承認の場で、計画が決めたもの（出どころ plan_decision）を人が見る。
    契約を持つDev Taskが無ければ、節ごと出さない。"""
    rows = [(t["id"], e) for t in sorted(tasks, key=lambda t: t["id"]) for e in t.get("interface_contract") or []]
    if not rows:
        return []
    lines = ["", "## 7. 接点の契約", "",
             "テストと実装が出会う点。Dev Taskごとに、計画の時点で決める。テストコードは、ここにある要素だけを使う"
             "（module・function・ui_markerは、Test Taskのvalidateが機械で照合する）。"
             "出どころが **plan_decision** のものは、設計に無く、計画が決めたもの（承認の場で確認する）。", "",
             "| Dev Task | 種類 | 内容 | 出どころ |", "|---|---|---|---|"]
    for task_id, element in rows:
        basis = _cell(element["basis"]).replace("plan_decision", "**plan_decision**")   # 補足が付いても、人が確認する項目として目立たせる
        lines.append(f"| {task_id} | {element['kind']} | {_cell(_contract_element_text(element))} | {basis} |")
    lines.append("")
    return lines


def _render_handover_rows(tcs: list[dict]) -> list[str]:
    deferred = [tc for tc in tcs if tc.get("applicability") == "deferred"]
    if not deferred:
        return ["（無し）"]
    rows = ["| ID | Functional Unit | 観点 | テストレベル | 確認内容 | 期待結果 | 送る理由 | 対応条件 | 承認者 |",
            "|---|---|---|---|---|---|---|---|---|"]
    for tc in deferred:
        rows.append(
            f"| {tc['id']} | {tc.get('functional_unit_id')} | {tc.get('viewpoint')} | {tc.get('test_level')} "
            f"| {_cell(tc.get('condition'))} | {_cell(tc.get('expected_result'))} | {_cell(tc.get('applicability_reason'))} "
            f"| {_cell(tc.get('deferred_until'))} | {_cell(tc.get('deferred_approver') or '(plan-gateで記録)')} |"
        )
    return rows


def _write_unit_spec(feature_id: str, status: str) -> Path:
    docs = _test_docs(feature_id)
    docs["dir"].mkdir(parents=True, exist_ok=True)
    path = docs["dir"] / docs["spec_file"]
    render = _render_integration_spec if _is_integration(feature_id) else _render_unit_spec
    path.write_text(render(feature_id, status), encoding="utf-8")
    return path


def cmd_unit_spec(args: argparse.Namespace) -> int:
    """単体テスト仕様書（Featureごと）を docs/06_Testing/01_Unit/ に生成する。plan-gateの前に実行する。"""
    feature = load_entity("feature", args.feature_id)
    if feature is None:
        print(f"エラー: Feature {args.feature_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if feature.get("status") != "planning":
        print(f"エラー: Feature {args.feature_id} はstatus={feature.get('status')}です。"
              "計画中（planning）のFeatureに限り生成します", file=sys.stderr)
        return 1
    path = _write_unit_spec(args.feature_id, "review")
    feature["unit_spec"] = {
        "path": str(path.relative_to(REPO_ROOT)).replace("\\", "/"),
        "plan_version": feature.get("plan_version"),
        "generated_at": now_iso(),
        "subject_revision": _current_head() or "HEAD",
    }
    save_yaml(entity_path("feature", args.feature_id), feature)
    print(f"生成しました: {path}（status: review、計画版 {feature.get('plan_version')}）")
    print(f"実装チェックリストは `ledger.py checklist {args.feature_id}` で生成し、両方をユーザーに示してください。")
    return 0


# TDDの4段の記号（人向けのチェックリストで使う）
_MARK_DONE, _MARK_TODO, _MARK_NA = "✓", "□", "－"


def _render_checklist(feature_id: str) -> str:
    """実装チェックリスト：Dev Taskごとに、確認項目（単体テスト項目とレビュー・ゲート項目）とTDDの4段の状態を並べる。"""
    feature, _, tasks, tcs = _feature_scope(feature_id)
    tc_by_id = {tc["id"]: tc for tc in tcs}
    evidences = _all_entities("evidence")
    task_by_id = {t["id"]: t for t in tasks}
    lines = [
        f"# 実装チェックリスト　{feature_id}　{feature.get('title', '')}",
        "",
        f"Feature状態：{feature.get('status')}　／　計画版：{feature.get('plan_version')}　／　生成：{now_iso()}（{_current_head() or '-'}）",
        "",
        f"単体テストの内容（確認内容・期待結果）は `{(feature.get('unit_spec') or {}).get('path', '単体テスト仕様書（未生成）')}` を参照。",
        "",
        f"凡例：{_MARK_DONE}＝済み（Ledgerで機械的に確認済み）　{_MARK_TODO}＝未　{_MARK_NA}＝該当なし",
        "",
        "| 実装する内容（Dev Task） | 確認項目 | 確認方法 | テスト作成 | 失敗確認 | 実装 | 成功確認 |",
        "|---|---|---|---|---|---|---|",
    ]
    def red_mark(tc: dict) -> str:
        if tc.get("verification_mode") == TEST_MODE_RETROFIT:
            return "後付け"
        return _MARK_DONE if tc.get("red_confirmed_revision") else _MARK_TODO

    covered_by_dev: set[str] = set()
    for dev in [t for t in tasks if t["id"].startswith("DEV-")]:
        dev_label = f"{_cell(dev.get('title'))}（{dev['id']}）"
        implemented = dev.get("status") in ("verification", "completed")
        first = True
        for item in dev.get("checklist", []):
            label = dev_label if first else "〃"
            first = False
            uts = _item_test_case_ids(item)
            if uts:
                for ut in uts:
                    covered_by_dev.add(ut)
                    tc = tc_by_id.get(ut, {})
                    tst_ids = _tasks_verifying(ut, tasks, "TST-")
                    written = any(task_by_id[t].get("status") == "completed" for t in tst_ids)
                    green = tc.get("execution_result") == "passed"
                    lines.append(
                        f"| {label} | {ut}：{_short(tc.get('condition') or item.get('description'))} | 単体テスト（{', '.join(tst_ids) or 'Test Task無し'}） "
                        f"| {_MARK_DONE if written else _MARK_TODO} | {red_mark(tc)} "
                        f"| {_MARK_DONE if implemented else _MARK_TODO} | {_MARK_DONE if green else _MARK_TODO} |"
                    )
                    label = "〃"
                continue
            method = "ゲート（メインセッション・人）" if _is_gate_item(item) else "レビュー（Evidence）"
            done = any(e.get("related_checklist_id") == item["id"] and e.get("validity") == "valid" and e.get("result") == "passed"
                       for e in evidences)
            lines.append(
                f"| {label} | {_short(item.get('description'))}（{item['id']}） | {method} "
                f"| {_MARK_NA} | {_MARK_NA} | {_MARK_DONE if implemented else _MARK_TODO} | {_MARK_DONE if done else _MARK_TODO} |"
            )
    # 既存の実装に後付けで検証するテスト（対になるDev Taskが無いもの）
    for tst in [t for t in tasks if t["id"].startswith("TST-") and _is_retrofit(t)]:
        label = f"既存の実装（後付けで検証。{tst['id']}）"
        for ut in sorted(_unit_test_ids(tst) - covered_by_dev):
            tc = tc_by_id.get(ut, {})
            written = tst.get("status") == "completed"
            green = tc.get("execution_result") == "passed"
            lines.append(
                f"| {label} | {ut}：{_short(tc.get('condition'))} | 単体テスト（{tst['id']}） "
                f"| {_MARK_DONE if written else _MARK_TODO} | 後付け | 既存 | {_MARK_DONE if green else _MARK_TODO} |"
            )
            label = "〃"
    lines += ["", "「後付け」＝既存の実装に対して後からテストを書いたため、実装前の失敗確認ができない項目。"]
    lines += ["", "## 結合テストへ引き継ぐ観点（この工程では確かめない）", ""]
    lines += _render_handover_rows(tcs)
    lines.append("")
    return "\n".join(lines)


def cmd_checklist(args: argparse.Namespace) -> int:
    try:
        content = _render_checklist(args.feature_id)
    except ValueError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    out_dir = REPO_ROOT / "runs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"checklist-{args.feature_id}.md"
    out_path.write_text(content, encoding="utf-8")
    print(f"生成しました: {out_path}")
    return 0


def cmd_handover(args: argparse.Namespace) -> int:
    """全Featureの「結合テストへ引き継ぐ観点」と、closedでないFeatureを1つの一覧にする（コーディング工程の終わりに使う）。"""
    features = sorted(_catalog_features(), key=lambda f: f["feature_id"])
    lines = ["# 結合テストへの引継ぎ一覧", "", f"生成：{now_iso()}（{_current_head() or '-'}）。Task Ledgerから生成。結合テスト仕様書の入力とする。", ""]
    # closedでも、機能一覧で後から足すとされた要素が残っていれば未完了に数える（その要素を使う結合テストは未実装で落ちるため）
    catalog = _load_catalog() or {}
    open_lines = []
    for f in features:
        if f.get("status") != "closed":
            open_lines.append(f"- {f['feature_id']}　{f.get('title', '')}（status={f.get('status')}）")
        elif pending := _pending_extends(f["feature_id"], f, catalog):
            open_lines.append(f"- {f['feature_id']}　{f.get('title', '')}（status=closed。後から足す作業が残っている：{', '.join(pending)}）")
    lines += ["## 1. 完了していないFeature", ""]
    lines += open_lines or ["（無し）"]
    legacy = _legacy_features()
    lines += ["", "## 1-2. 旧い手順の版で完了したFeature", ""]
    lines += [f"- {f['feature_id']}　{f.get('title', '')}（手順の版={_feature_process_version(f)}、扱い：{state}）" for f, state in legacy] or ["（無し）"]
    lines += ["", "## 2. Featureごとの引き継ぐ観点", ""]
    for f in features:
        _, _, _, tcs = _feature_scope(f["feature_id"])
        lines += [f"### {f['feature_id']}　{f.get('title', '')}", ""] + _render_handover_rows(tcs) + [""]
    out_dir = REPO_ROOT / "runs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "integration-handover.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"生成しました: {out_path}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    try:
        content = _render_feature_report(args.feature_id)
    except ValueError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1

    out_dir = REPO_ROOT / "runs" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"feature-report-{args.feature_id}.md"
    out_path.write_text(content, encoding="utf-8")
    print(f"生成しました: {out_path}")
    return 0
