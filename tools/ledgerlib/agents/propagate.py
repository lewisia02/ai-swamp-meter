"""決定の波及：書き手（decision-propagator）を動かして、承認された決定1件を文書に反映する修正案を作る（propagate-run）。

書き手は読み取り専用で、修正案を応答の ```yaml の中の JSON で返す。ledger.py が取り出して Schema で検査し、会話記録を監査し、
propagate-apply と同じ検査（文書に当てられるか）に通ったものだけを answer.yaml にする。検査に落ちたときは、落ちた理由を渡して
書き直させる（propagation.max_writer_attempts まで）。文書に当てるのは propagate-apply（ここでは書かない）。
"""
from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path

import yaml

from ledgerlib.agents.common import _invalid_report_path, _run_readonly_analysis
from ledgerlib.checks.audit import _audit_failure_label, _audit_readonly_transcript
from ledgerlib.domain.propagate import PropagationError, write_pack
from ledgerlib.domain.propagate_apply import ANSWER_NAME, check_answer
from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import load_rules, load_yaml, validate_against_schema

PROPAGATOR_AGENT = "decision-propagator"
STEPS_NAME = "steps.md"
PREVIOUS_NAME = "previous_answer.yaml"


def propagation_rules() -> dict:
    """ledger_rules.yaml の propagation（書き手の実行の上限・費用の上限）。無ければ止まる（値を二重に持たない）。"""
    rules = (load_rules() or {}).get("propagation")
    if not isinstance(rules, dict) or not rules.get("max_writer_attempts") or not rules.get("writer_max_budget_usd"):
        raise PropagationError("tools/ledger_rules.yaml に propagation（max_writer_attempts・writer_max_budget_usd）がありません")
    return rules


def _prompt(decision_id: str, today: str, pack_rel: str, has_steps: bool, problems: list[str]) -> str:
    lines = [
        f"入力のパック `{pack_rel}/` の decisions.md と candidates.md" + ("・steps.md" if has_steps else "") + " を読み、"
        "エージェントの定義の指示どおりに、承認された決定を文書に反映する修正案を返してください。",
        f"decision_id は {decision_id} です。反映の日付は {today} です（last_updated と変更履歴の日付に使います）。",
    ]
    if problems:
        lines += ["", f"前の修正案（`{pack_rel}/{PREVIOUS_NAME}`）は、文書に当てる検査に通りませんでした。次を直した修正案を、改めて返してください：",
                  *[f"- {p}" for p in problems]]
    return "\n".join(lines)


def _problems_of_invalid_report(invalid_path: Path) -> list[str]:
    """Schema に合わなかった報告から、書き手に返す理由を作る。読めなければ空。"""
    try:
        data = load_yaml(invalid_path)
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return []
    return validate_against_schema(data, "propagation_report", "修正案")


def _cost(paths: list[Path]) -> float:
    total = 0.0
    for path in paths:
        if path.is_file():
            total += float((load_yaml(path) or {}).get("total_cost_usd") or 0)
    return total


def cmd_propagate_run(args: argparse.Namespace) -> int:
    decision_id = (args.decision_id or "").strip().upper()
    try:
        rules = propagation_rules()
        _decision, out_dir, counts = write_pack(decision_id, args.also or [], args.word or [])
        steps_path = Path(args.steps) if args.steps else None
        steps_file = out_dir / STEPS_NAME
        steps_file.unlink(missing_ok=True)
        if steps_path is not None:
            if not steps_path.is_file():
                raise PropagationError(f"--steps のファイルがありません：{steps_path}")
            steps_file.write_text(steps_path.read_text(encoding="utf-8"), encoding="utf-8")
    except (PropagationError, OSError, UnicodeDecodeError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    pack_rel = out_dir.relative_to(REPO_ROOT).as_posix()
    (out_dir / ANSWER_NAME).unlink(missing_ok=True)         # 前の実行の修正案を、propagate-apply が使わないようにする
    (out_dir / PREVIOUS_NAME).unlink(missing_ok=True)
    today = datetime.date.today().isoformat()
    attempts = int(rules["max_writer_attempts"])
    problems: list[str] = []
    exec_paths: list[Path] = []
    print(f"{decision_id}：パックを {pack_rel}/ に書きました（出現のあった文書：" + "、".join(f"{k} {n}件" for k, n in counts.items()) + "）")
    for attempt in range(1, attempts + 1):
        report_path = out_dir / f"answer-a{attempt}.yaml"
        exec_path = out_dir / f"answer-a{attempt}-exec.yaml"
        exec_paths.append(exec_path)
        invalid_path = _invalid_report_path(report_path)
        for old in (report_path, invalid_path, report_path.with_name(report_path.stem + ".rejected.yaml")):
            old.unlink(missing_ok=True)
        prompt = _prompt(decision_id, today, pack_rel, steps_file.is_file(), problems)
        rc = _run_readonly_analysis(PROPAGATOR_AGENT, decision_id, prompt, report_path, exec_path, "decision_id", "",
                                    schema_name="propagation_report", extra_record={"decision_id": decision_id, "attempt": attempt},
                                    max_budget_usd=float(rules["writer_max_budget_usd"]))
        if rc != 0:
            problems = _problems_of_invalid_report(invalid_path)
            if problems and attempt < attempts:
                print(f"修正案が Schema に合いませんでした。書き直させます（{attempt}/{attempts}回目）")
                invalid_path.replace(out_dir / PREVIOUS_NAME)
                continue
            print(f"エラー: 書き手の修正案を取り込めませんでした（{attempt}/{attempts}回目）", file=sys.stderr)
            return 1
        status, findings = _audit_readonly_transcript((load_yaml(exec_path) or {}).get("session_id"), PROPAGATOR_AGENT)
        if status != "ok":
            report_path.replace(report_path.with_name(report_path.stem + ".rejected.yaml"))
            print(f"エラー: 書き手の会話記録の監査で、{_audit_failure_label(status)}ため、修正案を使いません", file=sys.stderr)
            for finding in findings:
                print(f"  - {finding}", file=sys.stderr)
            return 1
        try:
            answer, plan = check_answer(decision_id, report_path)
        except PropagationError as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 1
        if plan.problems:
            problems = plan.problems
            if attempt < attempts:
                print(f"修正案が文書に当てる検査に通りませんでした（{len(problems)}件）。書き直させます（{attempt}/{attempts}回目）")
                report_path.replace(out_dir / PREVIOUS_NAME)
                continue
            print(f"エラー: 修正案が文書に当てる検査に通りません（{attempts}回の上限）。人が判断してください：", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            print(f"最後の修正案は {report_path.relative_to(REPO_ROOT).as_posix()} に残してあります（使いません）", file=sys.stderr)
            return 1
        (out_dir / ANSWER_NAME).write_bytes(report_path.read_bytes())
        guesses = sum(1 for e in answer["edits"] if not e["derivable"])
        print(f"修正案を {(out_dir / ANSWER_NAME).relative_to(REPO_ROOT).as_posix()} に保存しました（書き手の実行 {attempt}回、費用の合計 約{_cost(exec_paths):.2f}ドル）："
              f"編集 {len(answer['edits'])}件（うち決定から導けないと書き手が言うもの {guesses}件）、直さない文書 {len(answer['not_changed'])}件、人への問い {len(answer['open_questions'])}件")
        print(f"次は `python tools/ledger.py propagate-apply {decision_id}` で文書に当てます（先に --check で確かめられます）")
        return 0
    return 1
