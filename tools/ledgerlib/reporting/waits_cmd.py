"""待ちのコマンド：wait-open（待ちを開く）・wait-resolve（答えの参照を手で結び付ける）。意味は domain/waits.py、表示は waits_view.py。

開くのは人（メインのセッション）。`next` は読むだけで、自動では開かない。"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.domain.catalog import _load_catalog
from ledgerlib.domain.waits import answer_ref_problem, open_wait, target_kind_of
from ledgerlib.reporting.next_view import _rows
from ledgerlib.store import entity_path, load_entity, now_iso, reading_once, save_yaml, validate_against_schema
from ledgerlib.vocab import STOP_TO_WAIT_KIND, WAIT_KINDS


def _from_next(feature_id: str) -> tuple[dict | None, str | None]:
    """`next` の今の判定から、開く待ちの種類・止める理由・段・選べる答え。止まりが待ちの種類に対応しなければ (None, 理由)。"""
    catalog = _load_catalog()
    if catalog is None:
        return None, "機能一覧がありません。先に `ledger.py import-catalog` で取り込んでください"
    with reading_once():
        rows = _rows(catalog, feature_id)
    if not rows:
        return None, f"{feature_id} は機能一覧の機能でも、結合テスト計画でもありません"
    row = rows[0]
    kind = STOP_TO_WAIT_KIND.get(row["stop"])
    if kind is None:
        return None, (f"{feature_id} の今の止まり（{row['stop'] or '止まっていない'}）は、答えのコマンドで解ける待ちの種類に対応しません。"
                      f"--from-next を付けずに、--kind で種類を指定してください（{', '.join(WAIT_KINDS)}）")
    return {"kind": kind, "stop_reason": row["stop"], "stage": row["stage"],
            "answers": [{"command": m["command"], "summary": m["summary"]} for m in row["moves"]]}, None


def cmd_wait_open(args: argparse.Namespace) -> int:
    """人の答えを待って止まっている所を、待ちとして記録する。"""
    target_id = args.target_id
    target_kind = target_kind_of(target_id)
    if target_kind is None:
        print(f"エラー: {target_id} の対象の種類を読み取れません（FUNC-・INT-・DEV-・TST-・IT-・ST-・ENV-・RVF-・TBD-・DEC- の書き出し）", file=sys.stderr)
        return 1
    fields: dict = {}
    if args.from_next:
        if target_kind != "feature":
            print("エラー: --from-next は、機能（FUNC-*）か結合テスト計画（INT-*）を指定したときだけ使えます", file=sys.stderr)
            return 1
        fields, problem = _from_next(target_id)
        if problem:
            print(f"エラー: {problem}", file=sys.stderr)
            return 1
        if args.kind and args.kind != fields["kind"]:
            print(f"エラー: --kind {args.kind} は、`next` の止まりから導いた種類 {fields['kind']} と違います", file=sys.stderr)
            return 1
    kind = args.kind or fields.get("kind")
    if not kind:
        print("エラー: --kind か --from-next のどちらかが必要です", file=sys.stderr)
        return 1
    wait, problem = open_wait(kind, target_kind, target_id, stop_reason=args.stop_reason or fields.get("stop_reason"),
                              stage=fields.get("stage"), answers=fields.get("answers"), support=args.support,
                              chosen_move=args.chosen_move, role=args.role, note=args.note)
    if problem:
        print(f"エラー: {problem}", file=sys.stderr)
        return 1
    print(f"{wait['id']} を開きました（{kind}、対象 {target_id}）")
    return 0


def cmd_wait_resolve(args: argparse.Namespace) -> int:
    """答えのコマンドが結び付けなかった待ちに、答えの参照を手で結び付ける（状態は変えない）。"""
    wait = load_entity("wait", args.wait_id)
    if wait is None:
        print(f"エラー: {args.wait_id} は台帳にありません", file=sys.stderr)
        return 1
    if wait.get("answer_ref"):
        print(f"エラー: {args.wait_id} には答えが既に結び付いています（{wait['answer_ref']}）", file=sys.stderr)
        return 1
    problem = answer_ref_problem(wait["kind"], args.answer_ref)
    if problem:
        print(f"エラー: {problem}", file=sys.stderr)
        return 1
    wait["answer_ref"], wait["answered_at"] = args.answer_ref, now_iso()
    if args.role:
        wait["role"] = args.role
    errors = validate_against_schema(wait, "wait", wait["id"])      # --role の形（STK-*）など、保存する前に Schema で確かめる
    if errors:
        print("エラー: " + "；".join(errors), file=sys.stderr)
        return 1
    save_yaml(entity_path("wait", wait["id"]), wait)
    print(f"{wait['id']} に答えを結び付けました（{args.answer_ref}）")
    return 0
