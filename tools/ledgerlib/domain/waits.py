"""待ち（ledger/waits/WAIT-*.yaml）：人の答えを待って止まっている所の記録の意味。

開くのは人（メインのセッション）の `wait-open`。答えは、答えのコマンド（plan-gate --approve など）が成功したときに、対象に開いた待ちへ
`answer_ref` を結び付ける（状態は変えない。二重の入力にしない）。『解けたか』は台帳の今の状態から導く：開いた待ちが、`next` の
止める理由と食い違うとき（状態では既に解けている）は、表示と検査で数える。記録に持つのは、開いた理由・時刻・答えの参照・人が付けた項目だけ。
無い古い台帳（`ledger/waits/` が無い）は、「待ちが無い」として読む。
"""
from __future__ import annotations

import argparse
import re
import sys

from ledgerlib.domain.feature import _feature_of_test_case
from ledgerlib.store import _all_entities, _next_number, entity_path, load_entity, now_iso, save_yaml, validate_against_schema
from ledgerlib.vocab import IT_STAGES, STAGES, STOP_REASONS, WAIT_KIND_TARGETS, WAIT_KINDS, WAIT_SUPPORTS, WAIT_TARGET_KINDS

_TARGET_KIND_BY_PREFIX = (("FUNC-", "feature"), ("INT-", "feature"), ("DEV-", "task"), ("TST-", "task"), ("UT-", "test_case"),
                          ("IT-", "test_case"), ("ST-", "test_case"), ("ENV-", "environment"), ("RVF-", "review_finding"),
                          ("TBD-", "decision"), ("DEC-", "decision"))


def target_kind_of(target_id: str) -> str | None:
    """IDの書き出しから、対象の種類（ENTITY_DIRS のキー。TBD・DEC は decision）。分からなければ None。"""
    return next((kind for prefix, kind in _TARGET_KIND_BY_PREFIX if target_id.startswith(prefix)), None)


TEXT_LIMIT = 200       # note・chosen_move の長さの上限（Schema の maxLength と同じ）
# 自由な文のメモに入れてはいけない、秘密らしい文字列（見つけたら保存しない）。網羅ではなく、よくある形だけを止める柵
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:sk|pk|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S{6,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@"),      # 認証情報つきの URL
)


def text_problem(label: str, value: str | None) -> str | None:
    """自由な文の項目の問題（長すぎる・秘密らしい文字列を含む）。無ければ None。"""
    if not value:
        return None
    if len(value) > TEXT_LIMIT:
        return f"{label} は {TEXT_LIMIT} 文字以内にしてください（{len(value)} 文字）。長い説明は文書に書き、ここには参照だけを書く"
    if any(p.search(value) for p in _SECRET_PATTERNS):
        return f"{label} に、秘密らしい文字列（鍵・パスワード・トークン・認証情報つきの URL）が含まれています。書かずに、参照だけを書いてください"
    return None


def answer_ref_problem(kind: str, ref: str) -> str | None:
    """`wait-resolve` の答えの参照の問題。空・空白だけ、秘密らしい文字列、答えのコマンドを持つ種類で `<サブコマンド>:<対象ID>` の形でないか、
    サブコマンドがその種類の答えのコマンドでないとき。無ければ None。"""
    if not ref.strip():
        return "--answer-ref が空です。答えた記録の参照（<サブコマンド>:<対象ID>）を書いてください"
    problem = text_problem("--answer-ref", ref)
    if problem:
        return problem
    answers = WAIT_KINDS[kind].get("answers") or ()
    if answers:
        command, _, target = ref.partition(":")
        if not target.strip() or command not in answers:
            return f"{kind} の待ちの答えの参照は、<{' / '.join(answers)}>:<対象ID> の形です（{ref!r}）"
    return None


def all_waits() -> list[dict]:
    """全ての待ち（番号順）。`ledger/waits/` が無い古い台帳は空。"""
    return sorted(_all_entities("wait"), key=lambda w: w.get("id", ""))


def is_answered(wait: dict) -> bool:
    return bool(wait.get("answer_ref"))


def unanswered_waits(target_id: str | None = None) -> list[dict]:
    return [w for w in all_waits() if not is_answered(w) and (target_id is None or w["target"]["id"] == target_id)]


def feature_of_wait(wait: dict) -> str | None:
    """待ちの持ち主の Feature（または結合テスト計画）の ID。分からなければ None（design_gap の決定・孤立した対象など）。"""
    kind, tid = wait["target"]["kind"], wait["target"]["id"]
    if kind == "feature":
        return tid
    if kind in ("task", "review_finding"):
        return (load_entity("task" if kind == "task" else "review_finding", tid) or {}).get("feature_id")
    if kind == "test_case":
        return _feature_of_test_case(load_entity("test_case", tid) or {})       # 結合テストの IT・ST も、FU を通して結合テスト計画に結び付く
    return None


def judge(wait: dict, stop_now: str | None) -> str:
    """待ちの今の扱い。answered＝答えが結び付いている／open＝開いていて、状態でもまだ止まっている（止める理由を持たない待ちは、
    状態から確かめられないので open）／mismatch＝開いているが、状態では既に解けている（`next` の止める理由と食い違う）。"""
    if is_answered(wait):
        return "answered"
    reason = wait.get("stop_reason")
    if reason and stop_now != reason:
        return "mismatch"
    return "open"


def _target_exists(kind: str, tid: str) -> bool:
    return kind == "decision" or load_entity(kind, tid) is not None


def open_wait(kind: str, target_kind: str, target_id: str, *, stop_reason: str | None = None, stage: str | None = None,
              answers: list[dict] | None = None, support: str = "none", chosen_move: str | None = None, role: str | None = None,
              note: str | None = None) -> tuple[dict | None, str | None]:
    """待ちを開く。(待ち, None)、または (None, 理由)。同じ種類・同じ対象に開いた待ちが既にあれば開かない。"""
    if kind not in WAIT_KINDS:
        return None, f"待ちの種類 {kind} は語彙にありません（{', '.join(WAIT_KINDS)}）"
    if target_kind not in WAIT_TARGET_KINDS:
        return None, f"対象の種類 {target_kind} は語彙にありません（{', '.join(WAIT_TARGET_KINDS)}）"
    if target_kind not in WAIT_KIND_TARGETS[kind]:
        return None, (f"{kind} の待ちの対象は {' / '.join(WAIT_KIND_TARGETS[kind])} です（{target_id} は {target_kind}）。"
                      f"答えのコマンドは、その対象の待ちを探して答えを結び付けます")
    if support not in WAIT_SUPPORTS:
        return None, f"支えの種類 {support} は語彙にありません（{', '.join(WAIT_SUPPORTS)}）"
    if stop_reason is not None and stop_reason not in STOP_REASONS:
        return None, f"止める理由 {stop_reason} は語彙にありません（{', '.join(STOP_REASONS)}）"
    if stage is not None and stage not in (*STAGES, *IT_STAGES):
        return None, f"段 {stage} は語彙にありません"
    if not _target_exists(target_kind, target_id):
        return None, f"対象 {target_kind} {target_id} は台帳にありません"
    for label, value in (("--note", note), ("--chosen-move", chosen_move)):
        problem = text_problem(label, value)
        if problem:
            return None, problem
    existing = [w for w in unanswered_waits(target_id) if w["kind"] == kind]
    if existing:
        return None, f"{target_id} には、同じ種類（{kind}）の開いた待ち {existing[0]['id']} が既にあります"
    wait = {"id": f"WAIT-{_next_number('wait', 'WAIT'):03d}", "kind": kind, "stop_reason": stop_reason, "stage": stage,
            "target": {"kind": target_kind, "id": target_id}, "opened_at": now_iso(), "answers": answers or [],
            "answer_ref": None, "answered_at": None, "support": support, "chosen_move": chosen_move, "role": role, "note": note}
    errors = validate_against_schema(wait, "wait", wait["id"])
    if errors:
        return None, "；".join(errors)
    save_yaml(entity_path("wait", wait["id"]), wait)
    return wait, None


def answer_rule(args: argparse.Namespace) -> tuple[str, str, str] | None:
    """成功した答えのコマンドが、どの種類・どの対象の待ちに答えたことになるか：(種類, 対象のID, 答えの参照)。答えのコマンドでなければ None。
    却下（plan-gate --reject）は、止まりが続くので答えに数えない。"""
    command = getattr(args, "command", "")
    if command == "plan-gate" and args.approve:
        return "plan_approval", args.feature_id, f"plan-gate:{args.feature_id}"
    if command == "human-gate" and args.approve:
        return "final_approval", args.feature_id, f"human-gate:{args.feature_id}"
    if command == "legacy" and (getattr(args, "accept", False) or getattr(args, "retrofit", False)):
        return "legacy_decision", args.feature_id, f"legacy:{args.feature_id}"
    if command in WAIT_KINDS["review_override"]["answers"] and getattr(args, "override", False):
        target = getattr(args, "feature_id", None) or getattr(args, "task_id", None) or getattr(args, "test_case_id", None)
        return ("review_override", target, f"{command}:{target}") if target else None
    if command == "cycle" and getattr(args, "override", False) and not getattr(args, "dry_run", False):
        return "loop_limit", args.task_id, f"cycle:{args.task_id}"
    if command == "loop" and getattr(args, "max_cost", None) is not None and not getattr(args, "dry_run", False):
        return "loop_budget", args.feature_id, f"loop:{args.feature_id}"
    if command == "cancel":
        return "task_cancel", args.task_id, f"cancel:{args.task_id}"
    if command == "record-gate" and getattr(args, "accept_major", ""):
        task_id = args.checklist_id.rsplit("-C", 1)[0]
        return "accept_major", task_id, f"record-gate:{args.checklist_id}"
    if command == "record-failure" and getattr(args, "final", False):
        return "failure_final", args.test_case_id, f"record-failure:{args.test_case_id}"
    if command == "env-ready":
        return "env_ready", args.env_id, f"env-ready:{args.env_id}"
    if command == "record-check":
        return "manual_check", args.test_case_id, f"record-check:{args.test_case_id}"
    return None


def bind_answer(kind: str, target_id: str, ref: str) -> list[str]:
    """対象に開いた同じ種類の待ちへ、答えの参照を結び付ける。結び付けた待ちの ID（無ければ空）。"""
    bound = []
    for wait in unanswered_waits(target_id):
        if wait["kind"] == kind:
            wait["answer_ref"], wait["answered_at"] = ref, now_iso()
            save_yaml(entity_path("wait", wait["id"]), wait)
            print(f"待ち {wait['id']}（{kind}）に答えを結び付けました: {ref}", file=sys.stderr)
            bound.append(wait["id"])
    return bound


def bind_answer_after(args: argparse.Namespace, rc: int) -> None:
    """答えのコマンドが成功したとき、対象に開いた同じ種類の待ちへ答えの参照を結び付ける（無ければ何もしない）。
    失敗しても本来のコマンドの結果は変えない（警告を出すだけ）。"""
    if rc != 0:
        return
    try:
        rule = answer_rule(args)
        if rule is None:
            return
        bind_answer(*rule)
    except Exception as exc:  # noqa: BLE001 本来の処理の成否には影響させない
        print(f"警告: 待ちに答えを結び付けられませんでした（{exc}）。`ledger.py wait-resolve` で結び付けてください", file=sys.stderr)
