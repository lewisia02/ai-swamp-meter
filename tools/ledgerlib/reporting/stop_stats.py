"""`ledger.py stop-stats`：止まるたびの記録を、機能（Feature）ごとに数える（読むだけ。6d の 3.5・D8）。

数えるもの：
- loop・cycle が止まった理由（ledger/events の loop_stopped・cycle_stopped）
- 手で打った回し直し（cycle_stopped の retry: true。Task ごと。6d の順7 で足した。それより前の cycle は数えない）
- 待ちの種類と、答えたコマンド（ledger/waits。答えの参照の <サブコマンド>）。開いたままの待ちの数
- 同じテストが同じ分類で続いた回数（Test Case の failure_history と failure を、記録の順に並べて、同じ分類が続いた長さ）
- ヘッドレスの Worker が Hook に拒否された回数（runs/hook_log*.jsonl の task_id。task_id を記録する前の拒否は数えない）
- ループの外の一手（ledger/events の off_loop_move。サブコマンドごと。`next` の許される一手の表の過不足を測る）

止めるかどうか・値は決めない（6d の順7 で、実測から決める）。過去の Feature には、イベント・待ちの記録が無い（6c の前）。
"""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path

from ledgerlib.paths import REPO_ROOT
from ledgerlib.store import _all_entities, reading_once


def _hook_log_dir() -> Path:
    """Hook の記録の置き場所（.claude/hooks/hook_log.py の log_dir と同じ。ledger.py は作業コピーの直下で動く）。"""
    return Path(os.environ.get("ENFORCE_SCOPE_LOG_DIR") or REPO_ROOT) / "runs"


def hook_denials(directory: Path) -> Counter:
    """Task ID → Hook に拒否された回数（名前を変えた古い記録・伏せ字の記録も読む）。読めない行は数えない。"""
    counts: Counter = Counter()
    for path in sorted(directory.glob("hook_log*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("decision") == "deny" and record.get("task_id"):
                counts[record["task_id"]] += 1
    return counts


def repeated_classes(test_case: dict) -> tuple[str, int] | None:
    """同じ分類が続いた最も長い並び（分類, 回数）。2回以上続いていなければ None。"""
    records = [*(test_case.get("failure_history") or []), *([test_case["failure"]] if test_case.get("failure") else [])]
    records.sort(key=lambda f: str(f.get("recorded_at") or ""))
    best: tuple[str, int] | None = None
    run_class, run = None, 0
    for f in records:
        if f.get("class") == run_class:
            run += 1
        else:
            run_class, run = f.get("class"), 1
        if run >= 2 and (best is None or run > best[1]):
            best = (str(run_class), run)
        if not f.get("replaced_at"):          # 合格で解消した失敗の後は、次の失敗から数え直す
            run_class, run = None, 0
    return best


def feature_stats(feature_id: str, tasks: list[dict], test_cases: list[dict], fu_feature: dict,
                  events: list[dict], waits: list[dict], denials: Counter) -> dict:
    task_ids = {t["id"] for t in tasks if t.get("feature_id") == feature_id}
    mine = [e for e in events if e.get("feature_id") == feature_id]
    targets = task_ids | {feature_id} | {tc["id"] for tc in test_cases if fu_feature.get(tc.get("functional_unit_id")) == feature_id}
    my_waits = [w for w in waits if (w.get("target") or {}).get("id") in targets]
    answered = Counter((w["kind"], str(w["answer_ref"]).split(":", 1)[0]) for w in my_waits if w.get("answer_ref"))
    repeats = {}
    for tc in test_cases:
        if fu_feature.get(tc.get("functional_unit_id")) == feature_id and (found := repeated_classes(tc)):
            repeats[tc["id"]] = found
    return {
        "loop_stopped": Counter(str(e.get("stop_reason")) for e in mine if e.get("event_type") == "loop_stopped"),
        "cycle_stopped": Counter(str(e.get("stop_reason")) for e in mine if e.get("event_type") == "cycle_stopped"),
        "retried": Counter(str(e.get("task_id")) for e in mine if e.get("event_type") == "cycle_stopped" and e.get("retry") is True),
        "waits_answered": answered,
        "waits_open": Counter(w["kind"] for w in my_waits if not w.get("answer_ref")),
        "repeated_classes": repeats,
        "hook_denials": {tid: n for tid, n in sorted(denials.items()) if tid in task_ids},
        "off_loop": Counter(str(e.get("command")) for e in mine if e.get("event_type") == "off_loop_move"),
    }


def _line(label: str, counts) -> str:
    items = counts.items() if isinstance(counts, (dict, Counter)) else counts
    text = "、".join(f"{k} {v}" for k, v in sorted(items, key=lambda kv: (-kv[1], kv[0]) if isinstance(kv[1], int) else kv[0]))
    return f"  {label}：{text or 'なし'}"


def cmd_stop_stats(args: argparse.Namespace) -> int:
    with reading_once():
        tasks = _all_entities("task")
        features = sorted({t["feature_id"] for t in tasks if t.get("feature_id")})
        if args.feature_id:
            features = [f for f in features if f == args.feature_id] or [args.feature_id]
        fu_feature = {fu["id"]: fu.get("feature_id") for fu in _all_entities("functional_unit")}
        test_cases = _all_entities("test_case")
        events, waits = _all_entities("event"), _all_entities("wait")
    denials = hook_denials(_hook_log_dir())
    for fid in features:
        s = feature_stats(fid, tasks, test_cases, fu_feature, events, waits, denials)
        print(f"{fid}")
        print(_line("loop の止まり", s["loop_stopped"]))
        print(_line("cycle の止まり", s["cycle_stopped"]))
        print(_line("手で打った回し直し（cycle --retry。Task ごと）", s["retried"]))
        print(_line("待ちと答えたコマンド", {f"{kind}→{cmd}": n for (kind, cmd), n in s["waits_answered"].items()}))
        print(_line("開いたままの待ち", s["waits_open"]))
        print(_line("同じテストが同じ分類で続いた", {tid: f"{c}×{n}" for tid, (c, n) in s["repeated_classes"].items()}))
        print(_line("Hook の拒否（Task ごと）", s["hook_denials"]))
        print(_line("ループの外の一手", s["off_loop"]))
    print("（イベント・待ちは 6c 以降、Hook の拒否は Task の ID を記録し始めた後だけを数える）")
    return 0
