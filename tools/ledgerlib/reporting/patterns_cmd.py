"""型のコマンド：record-pattern（発生を記録する）・record-sweep（同種の洗い出しを記録する）・patterns（型の一覧と、型ごとの発生を読む）。意味は domain/patterns.py。"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

import yaml

from ledgerlib.domain.patterns import (
    PatternCatalogError, is_local, load_pattern_catalog, no_pattern_counts, permanent_fix_problems, print_occurrence_result, reaction_problems, record_occurrence,
    record_permanent_fix, record_problems, record_reaction, record_sweep, sweep_problems,
)
from ledgerlib.store import _all_entities, load_yaml, validate_against_schema
from ledgerlib.vocab import OCCURRENCE_FINDING, OCCURRENCE_KINDS


def _refuse(problems: list[str]) -> int:
    for problem in problems:
        print(f"エラー: {problem}", file=sys.stderr)
    return 1


def _catalog_or_none() -> dict[str, dict] | None:
    """型の一覧。読めないときは誤りを出して None（呼び出し側は 1 を返す）。"""
    try:
        return load_pattern_catalog()
    except PatternCatalogError as e:
        _refuse([str(e)])
        return None


def cmd_record_pattern(args: argparse.Namespace) -> int:
    """発生を1件、指定した型の台帳に足す。検査は全部の型について先に行い、問題があればどの型にも書かない。"""
    catalog = _catalog_or_none()
    if catalog is None:
        return 1
    problems = record_problems(args.pattern_id, catalog, args.occurrence, args.feature, args.kind, args.note,
                               args.local_title, args.local_description)
    if problems:
        return _refuse(problems)
    written, skipped = record_occurrence(args.pattern_id, args.occurrence, args.feature, args.kind, args.note,
                                         args.local_title, args.local_description)
    print_occurrence_result(written, skipped, args.occurrence, args.feature, args.kind)
    return 0


def _read_candidates(path: str) -> tuple[list, str | None]:
    """--candidates のファイルの（候補の一覧、問題）。読めないものを「候補が無い」として進めない。"""
    try:
        data = load_yaml(Path(path))
    except (OSError, yaml.YAMLError) as e:
        return [], f"--candidates のファイルを読めません（{path}）：{e}"
    if not isinstance(data, list) or not data:
        return [], f"--candidates のファイルは、候補（location・outcome・reason）の空でない一覧にしてください：{path}（同じ形の箇所が無ければ --none-found）"
    return data, None


def cmd_record_sweep(args: argparse.Namespace) -> int:
    """同種の洗い出しを1件、指定した型の台帳に足す。検査は全部の型について先に行い、問題があればどの型にも書かない。"""
    catalog = _catalog_or_none()
    if catalog is None:
        return 1
    candidates, problem = _read_candidates(args.candidates) if args.candidates is not None else ([], None)   # 空の文字列を --none-found と読まない
    problems = [problem] if problem else sweep_problems(args.pattern_id, catalog, args.occurrence, args.feature, args.method, candidates)
    if problems:
        return _refuse(problems)
    record_sweep(args.pattern_id, args.occurrence, args.feature, args.method, candidates)
    print(f"洗い出しを記録しました：{', '.join(args.pattern_id)} ← {args.occurrence}（{args.feature}。候補 {len(candidates)} 件）")
    return 0


def cmd_record_permanent_fix(args: argparse.Namespace) -> int:
    """機械の恒久策を型の台帳に足す。問題があれば書かない。"""
    problems = permanent_fix_problems(args.pattern_id, args.location, args.summary)
    if problems:
        return _refuse(problems)
    record_permanent_fix(args.pattern_id, args.kind, args.location, args.summary)
    print(f"恒久策を記録しました：{args.pattern_id}（{args.kind}。{args.location}）")
    return 0


def cmd_record_reaction(args: argparse.Namespace) -> int:
    """恒久策が発生に反応したかを型の台帳に足す。問題があれば書かない。"""
    problems = reaction_problems(args.pattern_id, args.occurrence, args.command)
    if problems:
        return _refuse(problems)
    record_reaction(args.pattern_id, args.occurrence, args.command, args.result)
    print(f"反応を記録しました：{args.pattern_id} ← {args.occurrence}（{args.result}）")
    return 0


def _finding_breakdown(occurrences: list[dict], findings: dict[str, dict], field: str) -> str:
    """指摘の発生の内訳（重大度・レビューの地点）。指摘の台帳に無い発生は「-」に数える。"""
    counts = Counter(findings.get(str(o.get("occurrence")), {}).get(field) or "-" for o in occurrences if o.get("kind") == OCCURRENCE_FINDING)
    return "・".join(f"{value} {count}" for value, count in sorted(counts.items())) or "-"


def _pattern_row(pattern_id: str, title: str, occurrences: list[dict], findings: dict[str, dict]) -> str:
    counts = " | ".join(str(sum(1 for o in occurrences if o.get("kind") == kind)) for kind in OCCURRENCE_KINDS)
    features = ", ".join(sorted({o.get("feature_id", "?") for o in occurrences})) or "-"
    return f"| {pattern_id} | {title} | {counts} | {_finding_breakdown(occurrences, findings, 'severity')} | {_finding_breakdown(occurrences, findings, 'review_point')} | {features} |"


def cmd_patterns(args: argparse.Namespace) -> int:
    """型の一覧と、型ごとの発生の数・Feature を出す。読むだけ。台帳と一覧の食い違いは示して 1 を返す。"""
    catalog = _catalog_or_none()
    if catalog is None:
        return 1
    records = {r.get("id"): r for r in _all_entities("pattern")}
    problems = []
    for pattern_id, record in sorted(records.items(), key=lambda kv: str(kv[0])):
        problems += validate_against_schema(record, "pattern", f"型の記録 {pattern_id}")
        if not is_local(str(pattern_id)) and pattern_id not in catalog:
            problems.append(f"型の記録 {pattern_id}: 型の一覧にありません")
    findings = {str(f.get("id")): f for f in _all_entities("review_finding")}
    print(f"| 型 | 名前 | {' | '.join(OCCURRENCE_KINDS)} | 指摘の重大度 | 指摘の地点 | Feature |")
    print("|---|---|" + "---|" * len(OCCURRENCE_KINDS) + "---|---|---|")
    for pattern_id, entry in catalog.items():
        print(_pattern_row(pattern_id, entry["title"], (records.get(pattern_id) or {}).get("occurrences") or [], findings))
    for pattern_id, record in sorted(records.items(), key=lambda kv: str(kv[0])):
        if is_local(str(pattern_id)):
            print(_pattern_row(str(pattern_id), f"（案件だけ）{(record.get('local') or {}).get('title', '?')}", record.get("occurrences") or [], findings))
    total = sum(len(r.get("occurrences") or []) for r in records.values())
    print(f"\n型 {len(catalog)} 件（案件だけの型 {sum(1 for i in records if is_local(str(i)))} 件）、発生の記録 延べ {total} 件")
    waived = no_pattern_counts()
    print(f"型を付けなかった記録（--no-pattern）：{sum(waived.values())} 件（" + "・".join(f"{k} {v}" for k, v in waived.items()) + "）")
    return _refuse(problems) if problems else 0
