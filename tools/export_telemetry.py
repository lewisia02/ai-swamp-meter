"""Claude Code のヘッドレス実行の記録（Task Ledger）を、Azure Application Insights のカスタムイベントとして送る。

台帳（`ledger/`）は読むだけで、書き換えない。送った記録は `runs/telemetry/sent.jsonl` に残し、同じものを二度送らない
（git の worktree の中から使っても、本体の `runs/telemetry/` の1か所を使う）。

**実行（`claude_execution_*`）は、既定の対象に含めない。** 実行は、ヘッドレスの起動の終了時に、実行した端末の人が送る。
ここで拾うと、pull した他人の実行を自分の名前で送ってしまう。補充・過去分のときだけ `--include-executions` を付ける
（実行のイベントの `user_name` は、実行の記録の executor。無ければ「(不明)」）。人の判断・台帳のイベントは、これまでどおり送れる。

使い方:
  python tools/export_telemetry.py export --dry-run          # 送らずに、送る予定のイベントを runs/telemetry/dry-run.jsonl に書く
  python tools/export_telemetry.py export                    # Application Insights へ送る（未送信のものだけ。人の判断・台帳のイベント）
  python tools/export_telemetry.py export --include-executions  # 実行のイベントも対象にする（補充・過去分）
  python tools/export_telemetry.py export --only gates       # 人の判断だけ（events：台帳の ledger/events/ だけ。executions：実行だけ〔--include-executions が要る〕）
  python tools/export_telemetry.py export --since 日付        # その日付（YYYY-MM-DD）以降のものだけ
  python tools/export_telemetry.py export --include-executions --include-local-runs  # runs/reports/*-exec.yaml（台帳を通さないヘッドレス実行）も
  python tools/export_telemetry.py status                    # 送信済み・未送信の件数（--include-executions で実行も数える）
  python tools/export_telemetry.py check-work-items          # telemetry_map.yaml の Work Item が Azure DevOps に実在するか
  python tools/export_telemetry.py check                     # 送るための準備（送信の部品・接続文字列）が揃っているか（値は出さない）

送るかどうかは、project_scope.yaml の telemetry.send（プロジェクト定義書 1.12 から ledger.py init-scope が書く）。
false なら、接続文字列が端末にあっても送らない（export は止まる。起動の終了時の送信もしない）。無ければ、接続文字列があれば送る。
加えて、送るのは、作業ツリー直下の .env.telemetry に TELEMETRY_SEND_FROM_HERE=true と書いた作業ツリーからだけ
（git の管理外なので worktree・clone・bundle には写らず、実験用の複製から本物の送信先へ送らない。環境変数・ホーム直下には書けない）。

設定（案件ごと。リポジトリに秘密情報を置かない）:
  APPLICATIONINSIGHTS_CONNECTION_STRING   送信先
  AZURE_DEVOPS_ORG / AZURE_DEVOPS_PROJECT / AZURE_DEVOPS_PAT   Work Item の確認に使う（読み取りだけ）
  上の項目の置き場所（先にあるほうが優先）:
    1. 環境変数（推奨。CI・秘密の管理サービスからも渡せる）
    2. ホーム直下の .env.telemetry（個人の設定。ワークスペースの外）
    3. ワークスペース直下の .env.telemetry（案件の設定。git の管理外。雛形は .env.telemetry.example）
    4. ワークスペース直下の .env
  TELEMETRY_USER_NAME                     実行者名（無ければ git config user.name）
  telemetry_map.yaml（ワークスペース直下）  Task・Feature と Work Item の対応（tasks: {task_id: id}, features: {feature_id: id}）

秘密情報（接続文字列・PAT・組織名・プロジェクト名）は、出力・イベントに出さない。

依存パッケージ：送信・Work Item の確認は `pip install -r tools/requirements-telemetry.txt`。`--dry-run`・`status` は PyYAML だけで動く。
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

import yaml

from ledgerlib.gitops import executor_name  # 実行者の名前の取り方は、台帳の実行の記録（executor）と同じ1か所

REPO_ROOT = Path(__file__).resolve().parent.parent

EVENT_COMPLETED = "claude_execution_completed"
EVENT_FAILED = "claude_execution_failed"
EVENT_CANCELLED = "claude_execution_cancelled"
EVENT_GATE = "human_gate_decision"
STATUS_TO_EVENT = {"succeeded": EVENT_COMPLETED, "failed": EVENT_FAILED, "cancelled": EVENT_CANCELLED}
SUMMARY_MAX = 80
BATCH_SIZE = 100
# 1件に付ける項目数の上限。SDK は1件128項目まで（超えると、先に入れた項目〔イベント名・project〕から黙って捨て、
# customEvents に入らず traces に入る。6e Step 0 の実測）。SDK は、イベント名の項目と logger_name を足すので、余裕を持たせる。
SDK_ATTRIBUTE_LIMIT = 128
#: 実行者の記録（executor）が無い実行の `user_name`。送信した人の名前で埋めない（誰の実行かが分からないため）
UNKNOWN_EXECUTOR = "(不明)"
MAX_ATTRIBUTES = 60
LOGGER_NAME = "claude-execution-telemetry"


# ---------- 読み込み ----------

def _load_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def _load_dir(path: Path) -> list[dict]:
    if not path.is_dir():
        return []
    out = []
    for p in sorted(path.glob("*.yaml")):
        data = _load_yaml(p)
        if isinstance(data, dict):
            out.append(data)
    return out


def _project_name(root: Path) -> str:
    """案件名。`project_state.yml` の `案件名` を、データとして読む（仕組みは中身を知らない）。"""
    path = root / "project_state.yml"
    if not path.exists():
        return ""
    data = _load_yaml(path) or {}
    return str(data.get("案件名") or "")


def _git(root: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _repository_name(root: Path) -> str:
    url = _git(root, "remote", "get-url", "origin")
    name = url.rstrip("/").rsplit("/", 1)[-1] if url else root.name
    return name[:-4] if name.endswith(".git") else name


def _work_item_map(root: Path) -> tuple[dict[str, str], dict[str, str]]:
    path = root / "telemetry_map.yaml"
    if not path.exists():
        return {}, {}
    data = _load_yaml(path) or {}
    tasks = {str(k): str(v) for k, v in (data.get("tasks") or {}).items()}
    features = {str(k): str(v) for k, v in (data.get("features") or {}).items()}
    return tasks, features


# ---------- 変換 ----------

def summarize(text: Any) -> str:
    """一覧で読む短い要約：改行を除き、SUMMARY_MAX 文字に切る。"""
    s = " ".join(str(text or "").split())
    return s if len(s) <= SUMMARY_MAX else s[: SUMMARY_MAX - 1] + "…"


def _parse_time(value: Any) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _duration_sec(started: Any, finished: Any) -> float | None:
    a, b = _parse_time(started), _parse_time(finished)
    return round((b - a).total_seconds(), 1) if a and b else None


def _main_model(model_usage: Any) -> str:
    """費用の大きいモデルの正規化名（`canonicalModel`）。無ければキー名。記録が無ければ空。"""
    if not isinstance(model_usage, dict) or not model_usage:
        return ""
    key, usage = max(model_usage.items(), key=lambda kv: float((kv[1] or {}).get("costUSD") or 0))
    return str((usage or {}).get("canonicalModel") or key)


def _cost_basis(model_usage: Any) -> str:
    if not isinstance(model_usage, dict):
        return ""
    bases = {str((u or {}).get("costBasis")) for u in model_usage.values() if (u or {}).get("costBasis")}
    return ",".join(sorted(bases))


def _tokens(usage: Any) -> dict[str, int]:
    u = usage if isinstance(usage, dict) else {}
    inp = int(u.get("input_tokens") or 0)
    out = int(u.get("output_tokens") or 0)
    cr = int(u.get("cache_read_input_tokens") or 0)
    cc = int(u.get("cache_creation_input_tokens") or 0)
    return {"input_tokens": inp, "output_tokens": out, "cache_read_tokens": cr,
            "cache_creation_tokens": cc, "total_tokens": inp + out + cr + cc}


def retry_reason(previous: dict | None) -> str:
    """同じTaskの前の実行から、再実行の理由を導く（台帳に直接の項目が無いための推定の規則）。

    前の実行が無い（1回目）：空 ／ 打ち切り（cancelled）：api_error_cancelled ／
    失敗（failed）：理由にtimeoutを含めば timeout、それ以外は execution_error ／
    成功（succeeded）の後の再実行：検証（validate）で落ちたため test_failed。
    """
    if not previous:
        return ""
    status = previous.get("status")
    if status == "cancelled":
        return "api_error_cancelled"
    if status == "failed":
        return "timeout" if "timeout" in str(previous.get("terminal_reason") or "").lower() else "execution_error"
    if status == "succeeded":
        return "test_failed"
    return "manual_retry"


def _test_result(execution: dict, is_last: bool, task_status: str) -> str:
    """その実行の後の検証の結果。最後の実行はTaskの状態、それより前は「やり直した」ので不合格。"""
    if execution.get("status") != "succeeded":
        return ""
    if not is_last:
        return "failed"
    return {"completed": "passed", "failed": "failed"}.get(task_status, "")


def _clean(attributes: dict[str, Any]) -> dict[str, Any]:
    """送れる型（文字列・数・真偽）だけにする。値が無いものは空文字にする。"""
    out: dict[str, Any] = {}
    for k, v in attributes.items():
        if v is None:
            out[k] = ""
        elif isinstance(v, (bool, int, float, str)):
            out[k] = v
        else:
            out[k] = str(v)
    return out


def _report_summary(root: Path, task_id: str) -> str:
    """完了報告（`runs/reports/<task_id>.yaml`）の状態と、確認項目の件数の1行。無ければ空。"""
    path = root / "runs" / "reports" / f"{task_id}.yaml"
    if not path.exists():
        return ""
    try:
        data = _load_yaml(path) or {}
    except yaml.YAMLError:
        return ""
    items = data.get("checklist_results") or []
    ok = sum(1 for i in items if isinstance(i, dict) and i.get("status") == "satisfied")
    return summarize(f"報告：{data.get('status', '')}（確認項目 {ok}/{len(items)} 件 satisfied）")


def execution_events(root: Path) -> list[dict]:
    ledger = root / "ledger"
    tasks = {t.get("id"): t for t in _load_dir(ledger / "tasks")}
    executions = _load_dir(ledger / "executions")
    task_map, feature_map = _work_item_map(root)
    by_task: dict[str, list[dict]] = {}
    for e in executions:
        by_task.setdefault(str(e.get("task_id")), []).append(e)
    for lst in by_task.values():
        lst.sort(key=lambda e: (int(e.get("attempt") or 0), str(e.get("started_at") or "")))

    events = []
    for task_id, lst in by_task.items():
        task = tasks.get(task_id) or {}
        feature_id = str(task.get("feature_id") or "")
        for i, e in enumerate(lst):
            is_last = i == len(lst) - 1
            ev = _execution_event(e, task, task_id, feature_id, lst[i - 1] if i > 0 else None, task_map, feature_map,
                                  result_summary=_report_summary(root, task_id) if is_last else "",
                                  test_result=_test_result(e, is_last, str(task.get("status") or "")))
            if ev:
                events.append(ev)
    return events


def _execution_event(e: dict, task: dict, task_id: str, feature_id: str, previous: dict | None,
                     task_map: dict[str, str], feature_map: dict[str, str], *, result_summary: str, test_result: str) -> dict | None:
    """Task の1回の実行の記録 → イベント1件（まとめて送る `execution_events` と、実行の終了時の送信が、同じ形を作る）。
    result_summary・test_result は、実行の後の検証で決まる値。呼ぶ側が渡す（実行の終了時は決まっていないので空）。"""
    status = str(e.get("status") or "")
    name = STATUS_TO_EVENT.get(status)
    if not name:
        return None
    attrs = {
        "execution_id": e.get("execution_id"),
        "user_name": e.get("executor") or UNKNOWN_EXECUTOR,
        "session_id": str(e.get("transcript_ref") or "").replace("(session_id=", "").rstrip(")"),
        "task_id": task_id,
        "feature_id": feature_id,
        "work_item_id": task_map.get(task_id) or feature_map.get(feature_id) or "",
        "attempt_number": int(e.get("attempt") or 0),
        "retry_reason": retry_reason(previous),
        "status": status,
        "task_summary": summarize(task.get("title")),
        "result_summary": result_summary,
        "test_result": test_result,
        **_run_metrics(e),
        "branch": e.get("base_branch"),
        "execution_mode": e.get("execution_mode"),
        **_tokens(e.get("usage")),
    }
    return {"key": f"execution:{e.get('execution_id')}", "name": name, "time": _event_time(e), "attributes": attrs}


def _run_metrics(e: dict) -> dict:
    """実行の記録の、時刻・時間・モデル・費用・ターン数・終了理由（Task の実行と、台帳を通さない実行で同じ項目）。"""
    return {
        "started_at": e.get("started_at"),
        "finished_at": e.get("finished_at"),
        "duration_sec": _duration_sec(e.get("started_at"), e.get("finished_at")),
        "model": _main_model(e.get("model_usage")),
        "cost_usd": e.get("total_cost_usd"),
        "cost_basis": _cost_basis(e.get("model_usage")),
        "num_turns": e.get("num_turns"),
        "terminal_reason": e.get("terminal_reason"),
    }


def _event_time(e: dict) -> str:
    return str(e.get("finished_at") or e.get("started_at") or "")


def local_run_events(root: Path) -> list[dict]:
    """台帳を通さないヘッドレス実行（レビュー・敵対検証など）の記録 `runs/reports/*-exec.yaml`。"""
    events: list[dict] = []
    reports = root / "runs" / "reports"
    if not reports.is_dir():
        return events
    _, feature_map = _work_item_map(root)
    for path in sorted(reports.glob("*-exec.yaml")):
        try:
            e = _load_yaml(path) or {}
        except yaml.YAMLError:
            continue
        if not isinstance(e, dict):
            continue
        events.append(_local_run_event(path.stem, e, feature_map))
    return events


def _local_run_event(stem: str, e: dict, feature_map: dict[str, str]) -> dict:
    """台帳を通さないヘッドレス実行の記録（`*-exec.yaml` の中身）→ イベント1件（まとめて送る側と、実行の終了時の送信が、同じ形を作る）。"""
    feature_id = str(e.get("feature_id") or "")
    failed = bool(e.get("is_error"))
    attrs = {
        "execution_id": stem,
        "user_name": e.get("executor") or UNKNOWN_EXECUTOR,
        "session_id": e.get("session_id"),
        "task_id": "",
        "feature_id": feature_id,
        "work_item_id": feature_map.get(feature_id, ""),
        "attempt_number": 0,
        "retry_reason": "",
        "status": "failed" if failed else "succeeded",
        "task_summary": summarize(f"{e.get('agent_type', '')}（{feature_id}）"),
        "result_summary": "",
        "test_result": "",
        **_run_metrics(e),
        "branch": "",
        "execution_mode": "headless",
        "agent_type": e.get("agent_type"),
        **_tokens(e.get("usage")),
    }
    return {"key": f"local-run:{stem}:{e.get('started_at', '')}",
            "name": EVENT_FAILED if failed else EVENT_COMPLETED, "time": _event_time(e), "attributes": attrs}


def gate_events(root: Path) -> list[dict]:
    """人の判断：計画の承認（plan_gates）と、Featureの締め（human_gate）。"""
    _, feature_map = _work_item_map(root)
    events = []
    for f in _load_dir(root / "ledger" / "features"):
        feature_id = str(f.get("feature_id") or "")
        records = [("plan", g) for g in (f.get("plan_gates") or []) if isinstance(g, dict)]
        if isinstance(f.get("human_gate"), dict):
            records.append(("feature_close", f["human_gate"]))
        for gate_type, g in records:
            attrs = {
                "feature_id": feature_id,
                "work_item_id": feature_map.get(feature_id, ""),
                "gate_type": gate_type,
                "decision": g.get("decision"),
                "decided_by": g.get("decided_by"),
                "decided_at": g.get("decided_at"),
                "plan_version": g.get("plan_version"),
                "subject_revision": g.get("subject_revision"),
                "exempted_decision_count": len(g.get("exempted_decisions") or []),
            }
            events.append({"key": f"gate:{feature_id}:{gate_type}:{g.get('decided_at', '')}", "name": EVENT_GATE,
                           "time": str(g.get("decided_at") or ""), "attributes": attrs})
    return events


# 台帳の ledger/events/（段の出入り・cycle・loop・ループの外の一手）を送る項目の分類表（許可の一覧）。
# 項目の出どころ（正本）は tools/schemas/event.schema.json の properties。載っていない項目は送らない（新しい項目は、ここに分類するまで送られない）。
# 種類：send＝そのまま（値が数・真偽・文字列のときだけ。それ以外は空）、join＝リストを「,」でつなぐ、count＝リストの件数、
# flatten＝オブジェクトを <名前>_until・<名前>_max_cost・<名前>_by に分ける（budget 専用）、omit＝送らない（理由を書く）。
# 値の中身（Task の ID の並び・許される一手の文面）は、件数だけにして送らない。
EVENT_FIELD_CLASSES: dict[str, tuple[str, str]] = {
    "id": ("send", "ledger_event_id"),
    "event_type": ("omit", "イベントの名前（ledger_<種類>）で表す"),
    "at": ("omit", "イベントの時刻（time）で表す"),
    "feature_id": ("send", "feature_id"),
    "stage": ("send", "stage"),
    "stage_set": ("send", "stage_set"),
    "command": ("send", "command"),
    "execution_id": ("send", "execution_id"),
    "task_id": ("send", "task_id"),
    "allowed": ("count", "allowed_count"),
    "cycle_id": ("send", "cycle_id"),
    "started_at": ("send", "started_at"),
    "actions": ("join", "actions"),
    "tasks": ("count", "tasks_count"),
    "set_aside": ("count", "set_aside_count"),
    "cost_usd": ("send", "cost_usd"),
    "budget": ("flatten", "budget"),
    "stop_reason": ("send", "stop_reason"),
    "exit_code": ("send", "exit_code"),
    "wait_id": ("send", "wait_id"),
    "retry": ("send", "retry"),
}
LEDGER_EVENT_NAME_PREFIX = "ledger_"
_EVENT_TYPE_RE = re.compile(r"^[a-z_]{1,40}$")


def _scalar(value: Any) -> Any:
    """送れる単純な値（数・真偽・文字列）だけを返す。それ以外（リスト・オブジェクト）は空。文字列は SUMMARY_MAX 文字に切る。"""
    if value is None:
        return ""
    if isinstance(value, (bool, int, float)):
        return value
    return summarize(value) if isinstance(value, str) else ""


def _ledger_event_attributes(event: dict) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    for field, (kind, name) in EVENT_FIELD_CLASSES.items():
        if kind == "omit" or field not in event:
            continue
        value = event[field]
        if kind == "send":
            attrs[name] = _scalar(value)
        elif kind == "join":
            attrs[name] = summarize(",".join(str(v) for v in value if isinstance(v, str))) if isinstance(value, list) else ""
        elif kind == "count":
            attrs[name] = len(value) if isinstance(value, list) else ""
        elif kind == "flatten":
            parts = value if isinstance(value, dict) else {}
            for sub in ("until", "max_cost", "by"):
                attrs[f"{name}_{sub}"] = _scalar(parts.get(sub))
    return attrs


def ledger_event_events(root: Path) -> list[dict]:
    """台帳の ledger/events/ を、Application Insights のイベントに変える（読むだけ）。送る項目は EVENT_FIELD_CLASSES で決める。"""
    directory = root / "ledger" / "events"
    if not directory.is_dir():
        return []
    events: list[dict] = []
    for path in sorted(directory.glob("*.yaml")):
        data = _load_yaml(path)  # 読めないファイルは例外にする（無いものとして読み飛ばさない）
        if not isinstance(data, dict):
            continue
        event_id = str(data.get("id") or path.stem)
        kind = str(data.get("event_type") or "")
        name = LEDGER_EVENT_NAME_PREFIX + (kind if _EVENT_TYPE_RE.match(kind) else "unknown")
        attrs = _ledger_event_attributes(data)
        attrs["ledger_event_id"] = event_id  # 重複防止の鍵と同じ ID（id の項目が無くても、ファイル名で補う）
        events.append({"key": f"ledger-event:{event_id}", "name": name, "time": str(data.get("at") or ""), "attributes": attrs})
    return events


def build_events(root: Path, only: str = "all", include_local_runs: bool = False, since: str | None = None,
                 include_executions: bool = True) -> list[dict]:
    """送るイベントを作る。include_executions を False にすると、実行（`claude_execution_*`・`--include-local-runs` の分）を含めない
    （コマンドの `export`・`status` は既定でこちら。実行は起動の終了時に、実行した端末の人が送るため。D7）。"""
    events: list[dict] = []
    if include_executions and only in ("all", "executions"):
        events += execution_events(root)
        if include_local_runs:
            events += local_run_events(root)
    if only in ("all", "gates"):
        events += gate_events(root)
    if only in ("all", "events"):
        events += ledger_event_events(root)
    out = _finalize_events(root, [ev for ev in events if not since or ev["time"][:10] >= since])
    out.sort(key=lambda ev: ev["time"])
    return out


def _finalize_events(root: Path, events: list[dict]) -> list[dict]:
    """案件名・リポジトリ名・送信者名・event_key・event_time を足し、送れる型にそろえる（まとめて送る側と、実行の終了時の送信で共通）。"""
    common = {"project": _project_name(root), "user_name": executor_name(root), "repository": _repository_name(root)}
    for ev in events:
        # event_time＝元の時刻。Azure は48時間より古いログの時刻を拒否するため、ログの時刻は送信した時刻になる。時間軸はこの項目を使う
        ev["attributes"] = _clean({**common, "event_key": ev["key"], **ev["attributes"], "event_time": ev["time"]})
    return events


def run_end_event(root: Path, kind: str, record: dict, stem: str = "") -> dict | None:
    """ヘッドレスの起動が終わった時点の1回分 → イベント1件（送れない状態・読めない記録は None）。

    kind：`"task"`（台帳の実行の記録。`record` はその辞書）／`"local"`（台帳を通さない記録 `*-exec.yaml`。`stem` はそのファイル名の拡張子なし）。
    実行の後の検証で決まる `test_result`・`result_summary` は、まだ決まっていないので空にする。"""
    task_map, feature_map = _work_item_map(root)
    ev: dict | None
    if kind == "local":
        ev = _local_run_event(stem, record, feature_map)
    else:
        task_id = str(record.get("task_id") or "")
        loaded = _load_yaml(root / "ledger" / "tasks" / f"{task_id}.yaml") if task_id else None
        task = loaded if isinstance(loaded, dict) else {}
        ev = _execution_event(record, task, task_id, str(task.get("feature_id") or ""),
                              _previous_execution(root, record), task_map, feature_map, result_summary="", test_result="")
    if ev is None:
        return None
    return _finalize_events(root, [ev])[0]


def _previous_execution(root: Path, record: dict) -> dict | None:
    """同じ Task の、この実行の1つ前の実行の記録（再実行の理由を導くため）。無ければ None。
    ファイル名は `EXEC-<Task ID>-<2桁の番号>.yaml` に絞る（`EXEC-DEV-001-` のような接頭辞が、別の Task の記録に当たらないように）。"""
    task_id = str(record.get("task_id") or "")
    here = (int(record.get("attempt") or 0), str(record.get("started_at") or ""))
    earlier = []
    for p in sorted((root / "ledger" / "executions").glob(f"EXEC-{task_id}-[0-9][0-9].yaml")):
        data = _load_yaml(p)
        if not isinstance(data, dict) or data.get("task_id") != task_id or data.get("execution_id") == record.get("execution_id"):
            continue
        key = (int(data.get("attempt") or 0), str(data.get("started_at") or ""))
        if key < here:
            earlier.append((key, data))
    return max(earlier, key=lambda item: item[0])[1] if earlier else None


def send_pending(root: Path, events: list[dict], sender: Any) -> int:
    """未送信のイベントだけを、作ってある送信器で送り、送れたら送信済みに記録する。送れた件数を返す。
    送信器は閉じない（1つのプロセスで何度も呼ぶ）。失敗は例外のまま呼び出し元へ出す（呼び出し側が、実行の結果に響かせずに扱う）。"""
    sent = load_sent(root)
    pending = [ev for ev in events if ev["key"] not in sent]
    if not pending:
        return 0
    if not sender.send(pending):
        raise TimeoutError("送り切れませんでした（時間切れ）")
    append_sent(root, pending)
    return len(pending)


def events_over_attribute_limit(events: list[dict]) -> list[str]:
    """項目数が MAX_ATTRIBUTES を超えるイベントの鍵（超えたまま送ると、SDK が先に入れた項目から黙って捨てる）。"""
    return [ev["key"] for ev in events if len(ev["attributes"]) > MAX_ATTRIBUTES]


# ---------- 送信済みの記録 ----------

def _main_work_tree(root: Path) -> Path:
    """本体の作業コピー（`.git` の置いてある側）。worktree の中から呼んでも、本体の直下を返す。

    送信済みの記録（`runs/telemetry/sent.jsonl`）を、worktree をまたいで1か所に置くため。worktree ごとに持つと、
    worktree の中で送る実行が、本体の送信済みを見ずに、同じ記録をもう一度送る。
    git の作業ツリーでないとき・git が使えないとき・root が作業ツリーの直下でないとき（親のフォルダが別のリポジトリのとき。
    例：利用者のホームが git の作業ツリーで、一時のフォルダがその下にある）は、root をそのまま使う（送信済みの記録は、その root の下）。"""
    top = _git(root, "rev-parse", "--show-toplevel")
    if not top or Path(top).resolve() != root.resolve():
        return root
    common = _git(root, "rev-parse", "--git-common-dir")
    if not common:
        return root
    path = Path(common)
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    return path.parent if path.name == ".git" else root      # bare などの形は扱わない（root のまま）


def _telemetry_dir(root: Path) -> Path:
    return _main_work_tree(root) / "runs" / "telemetry"


def load_sent(root: Path) -> set[str]:
    path = _telemetry_dir(root) / "sent.jsonl"
    if not path.exists():
        return set()
    keys = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            keys.add(json.loads(line)["key"])
        except (ValueError, KeyError):
            continue
    return keys


def append_sent(root: Path, events: Iterable[dict]) -> None:
    d = _telemetry_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    with (d / "sent.jsonl").open("a", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps({"key": ev["key"], "name": ev["name"], "sent_at": now}, ensure_ascii=False) + "\n")


def write_dry_run(root: Path, events: list[dict]) -> Path:
    d = _telemetry_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    path = d / "dry-run.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return path


# ---------- 送信（Azure Monitor の SDK） ----------

def _outside_env_file() -> Path:
    """ワークスペースの外の設定ファイル（利用者のホーム直下の `.env.telemetry`）。"""
    return Path.home() / ".env.telemetry"


PROJECT_SCOPE_NAME = "project_scope.yaml"
TELEMETRY_PARTS = ("dotenv", "azure.monitor.opentelemetry")   # requirements-telemetry.txt で入れる、送信に要る部品
WORKSPACE_ENV_NAME = ".env.telemetry"
SEND_FROM_HERE_KEY = "TELEMETRY_SEND_FROM_HERE"
SEND_FROM_HERE_FIX = (f"この作業ツリーから送るなら、作業ツリー直下の {WORKSPACE_ENV_NAME} に `{SEND_FROM_HERE_KEY}=true` を書く"
                      "（git の管理外なので、worktree・clone・bundle には写らない。実験用の複製からは送らないため）")


def sends_from_here(root: Path) -> bool:
    """この作業ツリーから送ると明示しているか：作業ツリー直下の `.env.telemetry` に `TELEMETRY_SEND_FROM_HERE=true`。
    環境変数・ホーム直下の設定は見ない（そこに書くと、どの複製からも送ることになる）。読めないときは ValueError
    （「書いていない」と読まない）。"""
    path = root / WORKSPACE_ENV_NAME
    if not path.exists():
        return False
    from dotenv import dotenv_values
    try:
        value = dotenv_values(path, encoding="utf-8-sig").get(SEND_FROM_HERE_KEY)
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"作業ツリー直下の {WORKSPACE_ENV_NAME} を読めません（{type(exc).__name__}）") from exc
    return str(value or "").strip().lower() == "true"


def send_setting(root: Path) -> bool | None:
    """`project_scope.yaml` の `telemetry.send`（定義書 1.12 の「開発の記録の送信」から ledger.py init-scope が書く）。
    True＝送る、False＝送らない（接続文字列が端末にあっても送らない。ホーム直下の .env.telemetry は案件ごとでないため）、
    None＝決めていない（今までどおり、接続文字列があれば送る）。読めない・値の形が違うときは ValueError（「無い」と読まない）。"""
    path = root / PROJECT_SCOPE_NAME
    if not path.exists():
        return None
    try:
        data = _load_yaml(path) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"{PROJECT_SCOPE_NAME} を読めません（{type(exc).__name__}）") from exc
    telemetry = data.get("telemetry") if isinstance(data, dict) else None
    if telemetry is None:
        return None
    send = telemetry.get("send") if isinstance(telemetry, dict) else "（形が違う）"
    if send is None or isinstance(send, bool):
        return send
    raise ValueError(f"{PROJECT_SCOPE_NAME} の telemetry.send は true か false にしてください")


def _missing_parts() -> list[str]:
    missing = []
    for name in TELEMETRY_PARTS:
        try:
            found = importlib.util.find_spec(name) is not None
        except ModuleNotFoundError:          # 親のパッケージ（azure 等）が無い
            found = False
        if not found:
            missing.append(name)
    return missing


def load_settings(root: Path) -> None:
    """設定ファイル（接続文字列など）を環境変数へ読む（読み先と優先順は `_load_env`）。他の道具から呼ぶ入口。"""
    _load_env(root)


def _load_env(root: Path) -> None:
    """設定ファイルを環境変数へ読む。実際の環境変数が最優先、次にワークスペースの外のファイル、
    次にワークスペース直下の `.env.telemetry`、最後に `.env`。"""
    from dotenv import load_dotenv
    for env in (_outside_env_file(), root / ".env.telemetry", root / ".env"):
        if env.exists():
            load_dotenv(env, override=False, encoding="utf-8-sig")  # BOM付きでも先頭の項目名が壊れない


class AzureMonitorSender:
    """`azure-monitor-opentelemetry` で、カスタムイベント（ログの `microsoft.custom_event.name`）として送る。

    SDKは非同期にまとめて送り、送信の失敗を呼び出し側に知らせない。最後に送り切る（force_flush）。
    届いた件数は、Application Insights 側で数えて確かめる。
    """

    def __init__(self, connection_string: str, flush_timeout_millis: int = 30000) -> None:
        import logging

        from azure.monitor.opentelemetry import configure_azure_monitor

        self._flush_timeout_millis = flush_timeout_millis
        # 既定では、イベントのほかに、この端末の性能値（メモリ・CPU）と、SDK自身の送信件数も同じ宛先へ送る。
        # 送るのはイベントだけにする（性能値は disable_metrics では止まらない）。
        os.environ.setdefault("APPLICATIONINSIGHTS_SDKSTATS_DISABLED", "true")
        configure_azure_monitor(
            connection_string=connection_string,
            logger_name=LOGGER_NAME,
            disable_tracing=True,
            disable_metrics=True,
            enable_live_metrics=False,
            enable_performance_counters=False,
            disable_offline_storage=True,
        )
        self._logger = logging.getLogger(LOGGER_NAME)
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False

    def send(self, events: list[dict]) -> bool:
        for ev in events:
            self._logger.info(ev["name"], extra={"microsoft.custom_event.name": ev["name"], **ev["attributes"]})
        return self.flush()

    def flush(self) -> bool:
        from opentelemetry._logs import get_logger_provider

        provider = get_logger_provider()
        flush = getattr(provider, "force_flush", None)
        return bool(flush(timeout_millis=self._flush_timeout_millis)) if flush else True

    def close(self) -> None:
        from opentelemetry._logs import get_logger_provider

        shutdown = getattr(get_logger_provider(), "shutdown", None)
        if shutdown:
            shutdown()


def export(root: Path, events: list[dict], sender_factory: Callable[[], Any]) -> tuple[int, int]:
    """未送信のイベントを BATCH_SIZE 件ずつ送り、送り切れた分を記録する。(送った件数, 送れなかった件数)。

    送信に失敗しても例外にしない（台帳・呼び出し元の結果に影響させない）。
    """
    sent = load_sent(root)
    pending = [ev for ev in events if ev["key"] not in sent]
    if not pending:
        return 0, 0
    try:
        sender = sender_factory()
    except Exception as exc:  # noqa: BLE001  送信の準備の失敗（接続文字列の不備・SDK未導入）
        print(f"警告：送信の準備に失敗しました（{type(exc).__name__}）。何も送っていません", file=sys.stderr)
        return 0, len(pending)
    done = 0
    try:
        for i in range(0, len(pending), BATCH_SIZE):
            batch = pending[i: i + BATCH_SIZE]
            try:
                ok = sender.send(batch)
            except Exception as exc:  # noqa: BLE001  送信の失敗は、残りを次回に回す（SDK・通信の例外の種類を決められない）
                print(f"警告：送信に失敗しました（{type(exc).__name__}）。残りは次回に送ります", file=sys.stderr)
                break
            if not ok:
                print("警告：送り切れませんでした（時間切れ）。残りは次回に送ります", file=sys.stderr)
                break
            append_sent(root, batch)
            done += len(batch)
    finally:
        close = getattr(sender, "close", None)
        if close:
            close()
    return done, len(pending) - done


# ---------- Work Item の確認（Azure DevOps） ----------

def check_work_items(root: Path, get: Callable[..., Any] | None = None) -> dict[str, str]:
    """`telemetry_map.yaml` の Work Item ID が実在するか。{id: "exists"|"missing"|"error:<status>"}。

    タイトル・状態などの中身は返さない。PAT・組織名・プロジェクト名は出力しない。
    """
    tasks, features = _work_item_map(root)
    ids = sorted(set(tasks.values()) | set(features.values()), key=lambda s: (len(s), s))
    if not ids:
        return {}
    _load_env(root)
    org = os.environ["AZURE_DEVOPS_ORG"]
    project = os.environ["AZURE_DEVOPS_PROJECT"]
    pat = os.environ["AZURE_DEVOPS_PAT"]
    base = os.environ.get("AZURE_DEVOPS_BASE_URL", "https://dev.azure.com").rstrip("/")
    if get is None:
        import requests
        from requests.auth import HTTPBasicAuth

        auth = HTTPBasicAuth("", pat)

        def get(url: str) -> Any:
            return requests.get(url, auth=auth, timeout=30)
    result = {}
    for wid in ids:
        url = f"{base}/{org}/{project}/_apis/wit/workitems/{wid}?api-version=7.1"
        try:
            r = get(url)
        except Exception as exc:  # noqa: BLE001  1件の確認の失敗は、その件の結果として記録して続ける
            result[wid] = f"error:{type(exc).__name__}"
            continue
        code = getattr(r, "status_code", 0)
        result[wid] = "exists" if code == 200 else ("missing" if code == 404 else f"error:{code}")
    return result


# ---------- CLI ----------

def _executions_option_problem(args: argparse.Namespace) -> str | None:
    """実行を対象にする指定が、`--include-executions` 無しで来ていないか。実行は既定の対象でない（他人の実行を自分の名前で送らないため）。"""
    if getattr(args, "only", "all") == "executions" and not args.include_executions:
        return "--only executions には --include-executions が要ります（実行は、起動の終了時に実行した人が送ります。補充・過去分だけ、明示して送ってください）"
    if args.include_local_runs and not args.include_executions:
        return "--include-local-runs には --include-executions が要ります（独立分析・レビューなどの実行の記録も、実行の一種です）"
    return None


def _report_option_problem(args: argparse.Namespace) -> bool:
    """実行の指定に問題があれば、理由を標準エラーに出して True（呼び出し側は終了コード 2 で終わる）。"""
    problem = _executions_option_problem(args)
    if problem:
        print(f"エラー：{problem}", file=sys.stderr)
    return problem is not None


def _cmd_export(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if _report_option_problem(args):
        return 2
    events = build_events(root, args.only, args.include_local_runs, args.since, include_executions=args.include_executions)
    over = events_over_attribute_limit(events)
    if over:
        print(f"警告：項目数が上限（{MAX_ATTRIBUTES}）を超えるイベントが {len(over)} 件あります（例：{over[0]}）。"
              "このまま送ると、SDK が先に入れた項目から黙って捨てます。送る項目を減らしてください", file=sys.stderr)
    if args.dry_run:
        path = write_dry_run(root, events)
        sent = load_sent(root)
        counts: dict[str, int] = {}
        for ev in events:
            counts[ev["name"]] = counts.get(ev["name"], 0) + 1
        print(f"送る予定のイベント：{len(events)}件（未送信 {sum(1 for e in events if e['key'] not in sent)}件）。送っていません")
        for name, n in sorted(counts.items()):
            print(f"  {name}: {n}")
        print(f"内容：{path}")
        return 0
    if args.verify_work_items:
        try:
            status = check_work_items(root)
        except KeyError as exc:
            print(f"警告：{exc.args[0]} が設定されていないため、Work Item を確かめられません", file=sys.stderr)
            tasks, features = _work_item_map(root)
            status = {wid: "unchecked" for wid in set(tasks.values()) | set(features.values())}
        bad = {k for k, v in status.items() if v != "exists"}
        if bad:
            print(f"警告：実在を確かめられない Work Item が {len(bad)} 件あります。その work_item_id は空で送ります", file=sys.stderr)
            for ev in events:
                if ev["attributes"].get("work_item_id") in bad:
                    ev["attributes"]["work_item_id"] = ""
    try:
        setting = send_setting(root)
    except ValueError as exc:
        print(f"エラー：{exc}。何も送っていません", file=sys.stderr)
        return 1
    if setting is False:
        print(f"エラー：{PROJECT_SCOPE_NAME} の telemetry.send が false です（プロジェクト定義書 1.12 で、送らないと決めた案件）。"
              "何も送っていません", file=sys.stderr)
        return 1
    _load_env(root)
    conn = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
    if not conn:
        print("警告：APPLICATIONINSIGHTS_CONNECTION_STRING が設定されていません。何も送っていません", file=sys.stderr)
        return 0
    try:
        from_here = sends_from_here(root)
    except ValueError as exc:
        print(f"エラー：{exc}。何も送っていません", file=sys.stderr)
        return 1
    if not from_here:
        print(f"エラー：この作業ツリーから送るとは書かれていません。何も送っていません。{SEND_FROM_HERE_FIX}", file=sys.stderr)
        return 1
    done, left = export(root, events, lambda: AzureMonitorSender(conn))
    print(f"送信：{done}件（送れなかった分：{left}件。次回に送ります）。届いた件数は Application Insights で確かめる")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if _report_option_problem(args):
        return 2
    events = build_events(root, "all", args.include_local_runs, include_executions=args.include_executions)
    sent = load_sent(root)
    done = sum(1 for e in events if e["key"] in sent)
    print(f"イベント：{len(events)}件（送信済み {done}件・未送信 {len(events) - done}件）")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    """送るための準備（送信の部品と、接続文字列）が揃っているか。値は読むだけで出さない。ledger.py check-env が、
    project_scope.yaml の telemetry.send が true の案件で呼ぶ（探し方を写さないため、送るときと同じ関数で探す）。"""
    root = Path(args.root).resolve()
    problems = []
    missing = _missing_parts()
    if missing:
        problems.append(f"送信の部品が入っていません（{'・'.join(missing)}）：pip install -r tools/requirements-telemetry.txt")
    if "dotenv" not in missing:
        _load_env(root)
    if not os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "").strip():
        where = "環境変数にありません（部品が無いため、設定ファイルは読んでいません）" if "dotenv" in missing else \
            "環境変数・ホーム直下の .env.telemetry・ワークスペース直下の .env.telemetry・.env のどれにもありません"
        problems.append(f"接続文字列 APPLICATIONINSIGHTS_CONNECTION_STRING が、{where}："
                        "ホーム直下の .env.telemetry に書く（リポジトリには書かない）")
    if "dotenv" not in missing:
        try:
            if not sends_from_here(root):
                problems.append(f"この作業ツリーから送るとは書かれていません：{SEND_FROM_HERE_FIX}")
        except ValueError as exc:
            problems.append(str(exc))
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print("開発の記録の送信：送信の部品と接続文字列があります")
    return 0


def _cmd_check_work_items(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    try:
        status = check_work_items(root)
    except KeyError as exc:
        print(f"エラー：環境変数 {exc.args[0]} が設定されていません", file=sys.stderr)
        return 1
    if not status:
        print("telemetry_map.yaml に Work Item の対応がありません")
        return 0
    for wid, s in status.items():
        print(f"  {wid}: {s}")
    missing = [w for w, s in status.items() if s != "exists"]
    print(f"確認：{len(status)}件（実在しない・確かめられない：{len(missing)}件）")
    return 1 if missing else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Claude Code の実行記録を Application Insights へ送る")
    p.add_argument("--root", default=str(REPO_ROOT), help="ワークスペース直下（既定：このリポジトリ）")
    sub = p.add_subparsers(dest="command", required=True)
    e = sub.add_parser("export", help="イベントを送る（--dry-run で送らずに確かめる）")
    e.add_argument("--dry-run", action="store_true")
    e.add_argument("--only", choices=["all", "executions", "gates", "events"], default="all")
    e.add_argument("--since", help="この日付（YYYY-MM-DD）以降のものだけ")
    e.add_argument("--include-executions", action="store_true",
                   help="実行（claude_execution_*）も対象にする。既定では含めない（補充・過去分のときだけ）")
    e.add_argument("--include-local-runs", action="store_true", help="独立分析・レビューなどの記録も（--include-executions と一緒に）")
    e.add_argument("--verify-work-items", action="store_true", help="送る前に Work Item の実在を確かめ、無いものは空で送る")
    e.set_defaults(func=_cmd_export)
    s = sub.add_parser("status", help="送信済み・未送信の件数")
    s.add_argument("--include-executions", action="store_true", help="実行も数える（既定では含めない）")
    s.add_argument("--include-local-runs", action="store_true", help="独立分析・レビューなどの記録も（--include-executions と一緒に）")
    s.set_defaults(func=_cmd_status)
    c = sub.add_parser("check-work-items", help="telemetry_map.yaml の Work Item が実在するか")
    c.set_defaults(func=_cmd_check_work_items)
    k = sub.add_parser("check", help="送るための準備（送信の部品と接続文字列）が揃っているか（値は出さない）")
    k.set_defaults(func=_cmd_check)
    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
