"""Hook の記録（runs/hook_log*.jsonl）から、メインセッションの確認（ask）・拒否（deny）の件数を、日ごと・規則ごとに数える（読み取りだけ）。

Hook の規則を変える前後で、確認・拒否が減ったか・正しい作業が止められていないかを、同じ数え方で比べるために使う。

使い方（リポジトリの直下で。runs/ は git の管理外で、本体にだけある）：
    python tools/measure_hook_decisions.py --until <変更の直前の時刻>   # 変更の前（基準）
    python tools/measure_hook_decisions.py --since <変更の直後の時刻>   # 変更の後
    （時刻は ISO。年-月-日Thh:mm の形）
    python tools/measure_hook_decisions.py --since … --show <規則>,<規則>   # その規則の呼び出しを時刻つきで一覧する

- 数えるのは、メインセッション（agent_type が無い）の判断だけ。サブエージェントは、確認が拒否に変わるため、別の数え方になる。
- 同じ記録が、回転の前後の2本に残ることがある。時刻・ツール・判定・規則・対象が同じものは1回に数える。
- 「1日あたり」は、記録のある日（その日に1件でも判断があった日）で割る。作業の無い日を含めない。
- 記録の時刻は、タイムゾーンなしの現地時刻。
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

_NO_RULE = "（規則なし）"


@dataclass
class Counts:
    days: collections.Counter[str] = field(default_factory=collections.Counter)    # 日 → 判断の数
    asks: collections.Counter[str] = field(default_factory=collections.Counter)    # 日 → ask
    denies: collections.Counter[str] = field(default_factory=collections.Counter)  # 日 → deny
    ask_rules: collections.Counter[str] = field(default_factory=collections.Counter)
    deny_rules: collections.Counter[str] = field(default_factory=collections.Counter)
    shown: list[tuple[str, str, str, str]] = field(default_factory=list)  # (時刻, 判定, 規則, 対象)
    unreadable: int = 0


def _text(record: dict[str, object], key: str) -> str:
    value = record.get(key)
    return value if isinstance(value, str) else ""


def count_decisions(
    files: list[str],
    since: str = "",
    until: str = "",
    show_rules: frozenset[str] = frozenset(),
    width: int = 220,
) -> Counts:
    counts = Counts()
    seen: set[tuple[str, str, str, str, str]] = set()
    for path in files:
        with Path(path).open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    counts.unreadable += 1
                    continue
                if not isinstance(record, dict):
                    counts.unreadable += 1
                    continue
                time = _text(record, "time")
                if not time or _text(record, "agent_type"):
                    continue
                if (since and time < since) or (until and time > until):
                    continue
                target = _text(record, "judged_path") or _text(record, "file_path")
                decision = _text(record, "decision")
                rule = _text(record, "rule")
                key = (time, _text(record, "tool_name"), decision, rule, target)
                if key in seen:
                    continue
                seen.add(key)
                day = time[:10]
                counts.days[day] += 1
                if rule in show_rules and decision in ("ask", "deny"):
                    counts.shown.append((time, decision, rule, " ".join(target.split())[:width]))
                if decision == "ask":
                    counts.asks[day] += 1
                    counts.ask_rules[rule or _NO_RULE] += 1
                elif decision == "deny":
                    counts.denies[day] += 1
                    counts.deny_rules[rule or _NO_RULE] += 1
    return counts


def render(counts: Counts, files: int, since: str, until: str, top: int, show: str) -> str:
    n_days = len(counts.days)
    out = [
        f"記録のファイル: {files}本  期間: {since or '最初'} 〜 {until or '最後'}  読めなかった行: {counts.unreadable}",
        f"記録のある日: {n_days}日  メインセッションの判断: {sum(counts.days.values())}件",
    ]
    if not n_days:
        return "\n".join(out + ["この期間にメインセッションの判断が無い"])
    total_ask, total_deny = sum(counts.asks.values()), sum(counts.denies.values())
    out.append(f"確認（ask）: {total_ask}件  → 1日あたり {total_ask / n_days:.1f}件")
    out.append(f"拒否（deny）: {total_deny}件  → 1日あたり {total_deny / n_days:.1f}件")
    out.append("\n日ごと（判断 / ask / deny）")
    for day in sorted(counts.days):
        out.append(f"  {day}  {counts.days[day]:6} / {counts.asks[day]:4} / {counts.denies[day]:4}")
    out.append(f"\n確認（ask）の規則ごと（上位{top}）")
    out.extend(f"  {n:5}  {name}" for name, n in counts.ask_rules.most_common(top))
    out.append(f"\n拒否（deny）の規則ごと（上位{top}）")
    out.extend(f"  {n:5}  {name}" for name, n in counts.deny_rules.most_common(top))
    if show:
        out.append(f"\n--show {show}（{len(counts.shown)}件。時刻・判定・規則・コマンド）")
        out.extend(f"  {t} {d:4} {rule:7} {cmd}" for t, d, rule, cmd in sorted(counts.shown))
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # 端末の既定（Windows は cp932）に依らず UTF-8 で出す（引数エラーの文も）
    parser = argparse.ArgumentParser(description="Hook の確認・拒否の件数を数える（読み取りだけ）")
    parser.add_argument("--logs", default="runs/hook_log*.jsonl", help="記録のファイル（glob）。既定は、リポジトリの直下から")
    parser.add_argument("--since", default="", help="この時刻以降（ISO。年-月-日Thh:mm の形）")
    parser.add_argument("--until", default="", help="この時刻まで（ISO。この時刻を含む）")
    parser.add_argument("--top", type=int, default=12, help="規則ごとの表に出す上位の数")
    parser.add_argument("--show", default="", help="この規則（カンマ区切り）の ask・deny の呼び出しを、時刻つきで一覧する")
    parser.add_argument("--width", type=int, default=220, help="--show で出すコマンドの長さ")
    args = parser.parse_args(argv)

    files = sorted(glob.glob(args.logs))
    if not files:
        print(f"記録が1本も見つからない：{args.logs}（本体のリポジトリの直下で実行する。runs/ は git の管理外）", file=sys.stderr)
        return 1
    show_rules = frozenset(s.strip() for s in args.show.split(",") if s.strip())
    counts = count_decisions(files, args.since, args.until, show_rules, args.width)
    print(render(counts, len(files), args.since, args.until, args.top, args.show))
    return 0 if counts.days else 1


if __name__ == "__main__":
    sys.exit(main())
