"""ループの外の一手（層2。台帳を読むだけで、書き込まない）。

Feature が loop の受け持ちの段（テストを書く・実装）にある間に、メイン・人が打った書き込みのコマンドが、`next` の許される一手の
外かを判定する。照らす相手は、`next` の画面の一覧（状態ごとに最初の Task 1件）でなく、Task ごとの許される一手の集合
（domain/next_move.py の _task_next_move・_task_moves を Task 1件ずつに当てたものと、Feature の一手）。一覧のままだと、2件目以降の
ゲート待ちの Task に打つ record-gate が偽の「外」になる（6d の 9.2）。

照らす粒度は、サブコマンドの名前と、引数の ID が指す Task（Task を指さなければ Feature）まで。`next` の一手は雛形の文字列
（<報告>・… を含む）なので、引数の残りは照らさない。引数から Feature を割り出せないコマンド（取り込みのファイルだけを取るもの）は
判定しない。判定は記録と警告だけで、拒まない（実験1で `next` の表の過不足を測り終えたら、拒む形へ進める）。
"""
from __future__ import annotations

import argparse
import re
from dataclasses import dataclass

from ledgerlib.domain.feature import _feature_of_test_case
from ledgerlib.domain.next_move import _UNFINISHED, _task_moves, _task_next_move, feature_next_move
from ledgerlib.domain.waits import feature_of_wait
from ledgerlib.store import _all_entities, load_entity

# loop の受け持ちの段（段5〜6）。この段の Feature に打たれた書き込みのコマンドだけを照らす
OWNED_STAGES = ("テストを書く", "実装")
# ループそのもの（照らさない）
LOOP_COMMANDS = ("cycle", "loop")


@dataclass(frozen=True)
class OffLoopMove:
    feature_id: str
    task_id: str | None        # 引数が指す Task（Feature 単位のコマンドは None）
    command: str
    stage: str
    allowed: tuple[str, ...]   # 許される一手（「サブコマンド ID」の形。ID は Task か Feature）


def task_of_item(item_id: str) -> str:
    """チェックリストの項目の ID（<Task>-C<番号>）から Task の ID。項目の ID でなければ、そのまま返す。"""
    return re.sub(r"-C\d+$", "", item_id)


def subject_of(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """引数が指す (Feature, Task)。Task を指さなければ Task は None、割り出せなければ (None, None)。"""
    task_id = getattr(args, "task_id", None)
    if not task_id and getattr(args, "checklist_id", None):
        task_id = task_of_item(args.checklist_id)
    target = getattr(args, "target_id", None)                    # wait-open の対象（Task か Feature）
    if not task_id and target and load_entity("task", target):
        task_id = target
    if task_id:
        task = load_entity("task", task_id)
        return ((task.get("feature_id"), task_id) if task else (None, None))
    if getattr(args, "feature_id", None) or target:
        return args.feature_id if getattr(args, "feature_id", None) else target, None
    for attr, kind in (("finding_id", "review_finding"), ("mutant_id", "mutant")):
        if getattr(args, attr, None):
            return (load_entity(kind, getattr(args, attr)) or {}).get("feature_id"), None
    if getattr(args, "wait_id", None):
        wait = load_entity("wait", args.wait_id)
        return (feature_of_wait(wait) if wait else None), None
    if getattr(args, "test_case_id", None):
        return _feature_of_test_case(load_entity("test_case", args.test_case_id) or {}), None
    return None, None


def _key(command: str, task_ids: set[str], feature_id: str, raw: str | None) -> str:
    """「サブコマンド ID」。ID は Task（Task の ID か、そのチェックリストの項目）か、それ以外なら Feature。"""
    task_id = task_of_item(raw or "")
    return f"{command} {task_id if task_id in task_ids else feature_id}"


def _move_key(cmd_text: str, task_ids: set[str], feature_id: str) -> str | None:
    """`next` の一手のコマンドの雛形（python tools/ledger.py <サブコマンド> <ID> …）から「サブコマンド ID」。コマンドが無ければ None。"""
    parts = cmd_text.split()
    if len(parts) < 3:
        return None
    return _key(parts[2], task_ids, feature_id, parts[3] if len(parts) > 3 else None)    # 置き場所（<計画>・…）は Task でないので Feature


def allowed_moves(feature_id: str) -> tuple[str, ...]:
    """段5〜6 の Feature で許される一手（「サブコマンド ID」）。Task ごとに _task_next_move・_task_moves を当て、Feature の一手を足す。"""
    feature = load_entity("feature", feature_id) or {}
    tasks = sorted((t for t in _all_entities("task") if t.get("feature_id") == feature_id), key=lambda t: t["id"])   # next と同じ集め方
    task_ids = {t["id"] for t in tasks}
    executing = feature.get("status") == "executing"
    commands: list[str] = []
    for t in tasks:
        if t.get("status") in _UNFINISHED:
            commands.append(_task_next_move(feature_id, feature, [t], set()).cmd)
        commands += [m.command for m in _task_moves([t], executing)]
    commands += [m.command for m in feature_next_move(feature_id, feature, tasks, {"closed": lambda _: False}, set()).moves]
    keys = (_move_key(c, task_ids, feature_id) for c in commands)
    return tuple(sorted({k for k in keys if k}))


def off_loop_move(args: argparse.Namespace, stages: dict | None) -> OffLoopMove | None:
    """書き込みのコマンドが、loop の受け持ちの段の Feature への、許される一手の外なら、その記録の中身。外でなければ・判定しないなら None。
    stages は、コマンドの前の段（cli.py の _stages_before。書き込みでないコマンドと、段を取れないときは None）。"""
    if stages is None or args.command in LOOP_COMMANDS:
        return None
    feature_id, task_id = subject_of(args)
    if not feature_id:
        return None
    stage = (stages.get(feature_id) or ("", ""))[0]
    if stage not in OWNED_STAGES:
        return None
    allowed = allowed_moves(feature_id)
    task_ids = {task_id} if task_id else set()
    if _key(args.command, task_ids, feature_id, task_id) in allowed:
        return None
    return OffLoopMove(feature_id, task_id, args.command, stage, allowed)
