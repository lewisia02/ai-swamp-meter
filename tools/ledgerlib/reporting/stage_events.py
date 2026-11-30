"""段の出入りのイベント（ledger/events/EVT-*.yaml）：台帳を書き換えたコマンドの前後で、機能・結合テスト計画の段が変わったときに書く。

段は、台帳の状態から domain/next_move.py が計算する値（`ledger.py next` と同じ）。イベントはその派生の記録で、正本ではない：
`next`・`board`・各検査は、常に台帳の状態から計算し、イベントを読み戻さない（tests/test_stage_events.py が固定する）。
コマンドの前と後に全部の対象の段を取って比べる（全件で約1.4秒）ので、コマンドごとに対象を割り出す処理は要らない。
限界：コマンドの中で段が2つ以上進んでも、残るのは前後の差だけ／台帳のファイルを直接直した変更は残らない／コマンドの実行中に
別の作業コピーが進めた段も、このコマンドの前後の差に入る。書き込みに失敗しても、コマンドの結果は変えない（呼ぶ側 cli.py が守る）。
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from ledgerlib.domain.catalog import _load_catalog
from ledgerlib.domain.feature import _is_integration
from ledgerlib.domain.off_loop import OffLoopMove
from ledgerlib.reporting.next_view import _rows
from ledgerlib.store import _numbered_files, entity_path, now_iso, reading_once, save_yaml, validate_against_schema
from ledgerlib.vocab import CYCLE_EVENT_TYPES, LOOP_EVENT_TYPES, OFF_LOOP_EVENT_TYPES, STAGE_EVENT_TYPES

_EXITED, _ENTERED = STAGE_EVENT_TYPES

# 対象の Task の最新の実行記録を、きっかけの実行記録として残すコマンド
_EXECUTION_COMMANDS = ("run", "validate")


def capture_stages() -> dict[str, tuple[str, str]] | None:
    """対象（機能・結合テスト計画）の ID → (段, stage_set)。機能一覧が無ければ None（段を数える対象が無い）。"""
    catalog = _load_catalog()
    if catalog is None:
        return None
    with reading_once():
        rows = _rows(catalog, None)
    return {r["id"]: (r["stage"], "integration" if _is_integration(r["id"]) else "feature") for r in rows}


def _latest_execution_id(args) -> str | None:
    task_id = getattr(args, "task_id", None)
    if getattr(args, "command", "") not in _EXECUTION_COMMANDS or not task_id:
        return None
    found = _numbered_files("execution", f"EXEC-{task_id}")
    return found[-1][1].stem if found else None


def _new_group() -> str:
    """日時（マイクロ秒まで）と乱数4桁。同じ変化の2件で共有する。"""
    while True:
        group = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}-{secrets.token_hex(2)}"
        if not entity_path("event", f"EVT-{group}-1").exists() and not entity_path("event", f"EVT-{group}-2").exists():
            return group


def record_cycle_stopped(feature_id: str, task_id: str, cycle_id: str, started_at: str, actions: list[str], stop_reason: str | None,
                         exit_code: int, wait_id: str | None, retry: bool = False) -> dict:
    """一手を1つでも進めた cycle の終わりに、1件だけ書く（段の出入りと同じ置き場所・同じ ID の形。番号は 1）。
    retry：--retry で回し直した（run まで進んだ）とき True。そのときだけ印を書く。"""
    event_id = f"EVT-{_new_group()}-1"
    event = {"id": event_id, "event_type": CYCLE_EVENT_TYPES[0], "at": now_iso(), "feature_id": feature_id,
             "command": "cycle", "task_id": task_id, "cycle_id": cycle_id, "started_at": started_at, "actions": actions,
             "stop_reason": stop_reason, "exit_code": exit_code, "wait_id": wait_id}
    if retry:
        event["retry"] = True
    return _save(event)


def record_loop_stopped(feature_id: str, cycle_id: str, started_at: str, tasks: list[str], set_aside: list[str], cost_usd: float,
                        budget: dict, stop_reason: str | None, exit_code: int, wait_id: str | None) -> dict:
    """loop の終わりに、1件だけ書く（cycle_stopped と同じ置き場所・同じ ID の形。番号は 1）。"""
    return _save({"id": f"EVT-{_new_group()}-1", "event_type": LOOP_EVENT_TYPES[0], "at": now_iso(), "feature_id": feature_id,
                  "command": "loop", "cycle_id": cycle_id, "started_at": started_at, "tasks": tasks, "set_aside": set_aside,
                  "cost_usd": cost_usd, "budget": budget, "stop_reason": stop_reason, "exit_code": exit_code, "wait_id": wait_id})


def record_off_loop_move(move: OffLoopMove, exit_code: int) -> dict:
    """ループの外の一手（domain/off_loop.py の OffLoopMove）を、コマンドの後に1件書く（同じ置き場所・同じ ID の形。番号は 1）。"""
    event = {"id": f"EVT-{_new_group()}-1", "event_type": OFF_LOOP_EVENT_TYPES[0], "at": now_iso(), "feature_id": move.feature_id,
             "command": move.command, "stage": move.stage, "allowed": list(move.allowed), "exit_code": exit_code}
    if move.task_id:
        event["task_id"] = move.task_id
    return _save(event)


def _save(event: dict) -> dict:
    """Schema で確かめてから書く（合わなければ書かずに ValueError）。"""
    errors = validate_against_schema(event, "event", event["id"])
    if errors:
        raise ValueError("；".join(errors))
    save_yaml(entity_path("event", event["id"]), event)
    return event


def _write(group: str, number: int, event_type: str, feature_id: str, stage: str, stage_set: str, command: str, execution_id: str | None) -> dict:
    event = {"id": f"EVT-{group}-{number}", "event_type": event_type, "at": now_iso(), "feature_id": feature_id, "stage": stage,
             "stage_set": stage_set, "command": command, "execution_id": execution_id}
    return _save(event)


def record_changes(before: dict[str, tuple[str, str]], after: dict[str, tuple[str, str]], args) -> list[dict]:
    """前後で段が変わった対象ごとに、出た段（前があるとき）と入った段のイベントを書く。書いたイベントを返す。"""
    written = []
    command, execution_id = args.command, _latest_execution_id(args)
    for feature_id, (stage, stage_set) in sorted(after.items()):
        old = before.get(feature_id)
        if old == (stage, stage_set):
            continue
        group = _new_group()
        pair: list[dict] = []
        try:
            if old is not None:
                pair.append(_write(group, 1, _EXITED, feature_id, old[0], old[1], command, execution_id))
            pair.append(_write(group, 2, _ENTERED, feature_id, stage, stage_set, command, execution_id))
        except Exception:
            for event in pair:                      # 出た段だけが残ると、段の出入りの対にならない。書いた分は消して、失敗を呼び出し側へ返す
                entity_path("event", event["id"]).unlink(missing_ok=True)
            raise
        written.extend(pair)
    return written
