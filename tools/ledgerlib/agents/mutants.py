"""変異の待ち行列：書き手（mutant-writer）を動かして、待ち行列の指摘ごとに変異（mutant）を作る（run-mutants）。

書き手は読み取り専用で、編集案を応答の ```yaml の中の JSON で返す。ledger.py が取り出して Schema で検査し、会話記録を監査し、
どちらも通ったものだけを台帳に取り込む。編集を当ててテストを流すのは apply-mutants（隔離した作業ツリーの中だけ）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ledgerlib.agents.common import _invalid_report_path, _run_readonly_analysis
from ledgerlib.checks.audit import _audit_failure_label, _audit_readonly_transcript
from ledgerlib.domain.mutant import (
    _MUTANT_RETRY_STATUSES, _feature_mutants, _mutation_rules, _next_mutant_id, _queued_for_mutation, _too_wide, _writer_needed,
)
from ledgerlib.domain.review import ADVERSARY_REVIEW_POINT
from ledgerlib.paths import MUTANT_PACK_DIR, REPO_ROOT
from ledgerlib.store import _all_entities, entity_path, load_entity, load_yaml, save_yaml, validate_against_schema
from ledgerlib.vocab import TEST_CASE_ID_RE

WRITER_AGENT = "mutant-writer"


def _queued_findings(feature_id: str) -> list[dict]:
    return sorted((rf for rf in _all_entities("review_finding")
                   if rf.get("feature_id") == feature_id and rf.get("review_point") == ADVERSARY_REVIEW_POINT
                   and _queued_for_mutation(rf)), key=lambda rf: rf["id"])


def _writer_pack(rf: dict, mutant_id: str, previous: dict | None) -> str:
    """書き手への入力。指摘の内容・反例・設計の根拠・関係するTest Caseだけを入れ、仕分け（理由）・過去の変異の結果は入れない。
    やり直し（前の変異が壊れていた・当てられなかった・反例より広かった）のときだけ、前の編集案と、その理由を入れる（テストが捕まえたかではない）。"""
    refs = "\n".join(f"  - {r.get('ref')}：「{r.get('quote')}」" for r in rf.get("spec_refs") or []) or "  （なし）"
    case_ids = [i for i in dict.fromkeys([*(rf.get("targets") or []), *(rf.get("passing_cases") or [])]) if TEST_CASE_ID_RE.match(i)]
    cases = []
    for cid in case_ids:
        tc = load_entity("test_case", cid) or {}
        cases.append(f"  - {cid}：条件「{tc.get('condition', '（台帳に無い）')}」／期待結果「{tc.get('expected_result', '（台帳に無い）')}」")
    lines = [
        f"# 変異の書き手への入力：{rf['id']}",
        "",
        f"- mutant_id（報告にそのまま写す）：{mutant_id}",
        f"- Feature：{rf.get('feature_id')}",
        "",
        "## 指摘",
        "",
        f"- 内容：{rf.get('description', '')}",
        f"- 反例：{rf.get('counterexample', '')}",
        f"- 今のテストが通る理由（敵対検証の見立て）：{rf.get('why_passes') or '（なし）'}",
        "- 設計の根拠：",
        refs,
        f"- 計画の要素：{', '.join(t for t in rf.get('targets') or [] if not TEST_CASE_ID_RE.match(t)) or '（なし）'}",
        "- 関係するTest Case：",
        "\n".join(cases) or "  （なし）",
    ]
    if previous:
        if previous.get("status") in _MUTANT_RETRY_STATUSES:
            note = (previous.get("result") or {}).get("note") or "（理由の記録なし）"
            why = f"{'壊れていた' if previous.get('status') == 'broken' else '当てられなかった'}ため、使えませんでした。理由：{note}"
        else:   # 反例より広かった（テストの結果は渡さない。書き手自身の scope_check だけ）
            why = f"反例より広く壊していたため、指摘の確かめに使えませんでした。前の scope_check：{previous.get('scope_check')}"
        lines += ["", "## 前の編集案（やり直し）", "",
                  f"前の編集案は、{why}",
                  "同じ誤りを繰り返さない編集案を、改めて書いてください。前の編集案：", "",
                  "```json", json.dumps(previous.get("edits"), ensure_ascii=False), "```"]
    return "\n".join(lines) + "\n"


def _import_writer_report(feature: dict, rf: dict, attempt: int, report: dict, exec_path: Path) -> dict:
    status = "not_applicable" if not report.get("edits") else "queued"
    mutant = {"id": _next_mutant_id(), "feature_id": feature["feature_id"], "finding_id": rf["id"],
              "plan_version": feature.get("plan_version"), "attempt": attempt,
              "summary": report["summary"], "scope_check": report["scope_check"], "edits": report["edits"],
              "not_applicable_reason": report.get("not_applicable_reason"), "equivalent_reason": report.get("equivalent_reason"),
              "writer_execution": exec_path.relative_to(REPO_ROOT).as_posix(), "status": status}
    return {k: v for k, v in mutant.items() if v is not None}


def _run_writer(feature: dict, rf: dict, attempt: int, previous: dict | None) -> bool:
    """1件の指摘について書き手を1回動かし、検査と監査を通った報告を変異として取り込む。取り込んだらTrue。"""
    feature_id = feature["feature_id"]
    mutant_id = f"{rf['id']}-M{attempt}"
    pack_path = MUTANT_PACK_DIR / feature_id / f"{rf['id']}.md"
    pack_path.parent.mkdir(parents=True, exist_ok=True)
    pack_path.write_text(_writer_pack(rf, mutant_id, previous), encoding="utf-8")
    reports_dir = REPO_ROOT / "runs" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_path = reports_dir / f"mutant-{rf['id']}-a{attempt}.yaml"
    exec_path = reports_dir / f"mutant-{rf['id']}-a{attempt}-exec.yaml"
    for old in (report_path, _invalid_report_path(report_path)):
        if old.exists():
            old.unlink()
    rel_pack = pack_path.relative_to(REPO_ROOT).as_posix()
    prompt = (f"入力のパック `{rel_pack}` を読み、エージェントの定義の指示どおりに、反例の誤った実装を、製品コードへの最小の編集案として返してください。"
              f"mutant_id は {mutant_id} です。")
    rc = _run_readonly_analysis(WRITER_AGENT, feature_id, prompt, report_path, exec_path, "mutant_id", "",
                                schema_name="mutant_report", extra_record={"finding_id": rf["id"], "attempt": attempt},
                                max_budget_usd=float(_mutation_rules()["writer_max_budget_usd"]))
    if rc != 0:
        return False
    report = load_yaml(report_path) or {}
    if report.get("mutant_id") != mutant_id:
        report_path.replace(_invalid_report_path(report_path))
        print(f"エラー: {rf['id']}：報告の mutant_id（{report.get('mutant_id')}）が、依頼した {mutant_id} と違います。取り込みません",
              file=sys.stderr)
        return False
    status, findings = _audit_readonly_transcript((load_yaml(exec_path) or {}).get("session_id"), WRITER_AGENT)
    if status != "ok":
        print(f"エラー: {rf['id']}：書き手の会話記録の監査で、{_audit_failure_label(status)}ため、取り込みません", file=sys.stderr)
        for f in findings:
            print(f"  - {f}", file=sys.stderr)
        return False
    mutant = _import_writer_report(feature, rf, attempt, report, exec_path)
    errors = validate_against_schema(mutant, "mutant", "mutant")
    if errors:
        print(f"エラー: {rf['id']}：変異が Schema（mutant.schema.json）に合いません。取り込みません", file=sys.stderr)
        for e in errors:
            print(f"  {e}", file=sys.stderr)
        return False
    save_yaml(entity_path("mutant", mutant["id"]), mutant)
    print(f"{rf['id']}：{mutant['id']}（{mutant['status']}、試行{attempt}）を取り込みました。scope_check：{mutant['scope_check']}")
    return True


def cmd_run_mutants(args: argparse.Namespace) -> int:
    """待ち行列（queue_mutation）の指摘ごとに、書き手を動かして変異を作る。全Taskの完了後に行う。"""
    feature_id = args.feature_id
    feature = load_entity("feature", feature_id)
    if feature is None:
        print(f"エラー: Feature {feature_id} が見つかりません", file=sys.stderr)
        return 1
    unfinished = sorted(t["id"] for t in _all_entities("task")
                        if t.get("feature_id") == feature_id and t.get("status") not in ("completed", "cancelled"))
    if unfinished:
        print(f"エラー: 未完了のTaskがあります（{', '.join(unfinished)}）。変異は、実装とテストがそろった後に作ります", file=sys.stderr)
        return 1
    queued = _queued_findings(feature_id)
    if not queued:
        print(f"Feature {feature_id}：待ち行列（queue_mutation）の指摘はありません")
        return 0
    mutants = _feature_mutants(feature_id)
    failed, exhausted = [], []
    for rf in queued:
        needed, attempt, previous = _writer_needed(rf, mutants)
        if not needed:
            if previous and (previous.get("status") in _MUTANT_RETRY_STATUSES or _too_wide(previous, rf)):
                exhausted.append(rf["id"])
            continue
        if not _run_writer(feature, rf, attempt, previous):
            failed.append(rf["id"])
    if exhausted:
        print(f"書き手の実行の上限（{_mutation_rules()['max_writer_attempts']}回）に達した指摘：{', '.join(exhausted)}。"
              "使える変異（当てられ、反例より広くないもの）が作れていません。指摘を読み直し、仕分けをやり直すか、人が判断してください")
    if failed:
        print(f"取り込めなかった指摘：{', '.join(failed)}（同じコマンドで、取り込めなかったものだけをやり直せます）", file=sys.stderr)
        return 1
    print("次は apply-mutants で、変異を隔離した作業ツリーに当ててテストを流します")
    return 0
