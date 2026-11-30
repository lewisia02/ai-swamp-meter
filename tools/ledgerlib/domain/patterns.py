"""修正・指摘の型の意味：一覧（FIX_PATTERNS_FILE）の読み方、発生の ID の確かめ方、発生の記録（ledger/patterns/<型のID>.yaml）。

型の名前と説明は一覧が正本で、台帳は発生だけを持つ。一覧に無い型は、案件の台帳にだけ作る local-<名前> として許す。
1件の発生が複数の型に当たることがある。同じ型・同じ発生の ID・同じ Feature は二重に記録しない（別の Feature でまた起きたら、新しい発生）。
"""
from __future__ import annotations

import argparse
import datetime
import re
from dataclasses import dataclass

import yaml

from ledgerlib.domain.decisions_link import _reason_ref_exists
from ledgerlib.domain.waits import TEXT_LIMIT, target_kind_of, text_problem
from ledgerlib.paths import FIX_PATTERNS_FILE, REPO_ROOT
from ledgerlib.store import _all_entities, entity_path, load_entity, load_schema, load_yaml, now_iso, save_yaml, validate_against_schema
from ledgerlib.text import _truncate
from ledgerlib.vocab import OCCURRENCE_FINDING, OCCURRENCE_KINDS, PERMANENT_FIX_KINDS, REACTION_REACTED, SWEEP_LEFT

LOCAL_PREFIX = "local-"
SWEEP_JUDGEMENT_RULE = "文字列の検索は候補を挙げるだけで、判定は振る舞いや文書の中身で行う"
_NOTE_FALLBACK = "（全文は入口の記録にある）"   # 入口の文が空・秘密らしい文字列を含むとき、台帳に写さない
# 発生の持ち主の Feature が決まっている種類（Test Case は、後の Feature の変更で壊れることがあるので、持ち主と比べない）
_OWNED_KINDS = ("review_finding", "task")


class PatternCatalogError(RuntimeError):
    """型の一覧を読めない・形が合わない。「型が無い」として進めない。"""


def load_pattern_catalog() -> dict[str, dict]:
    """型の一覧（ID → 型）。読めない・Schema に合わない・ID が重なるときは PatternCatalogError。"""
    if not FIX_PATTERNS_FILE.is_file():
        raise PatternCatalogError(f"型の一覧がありません：{FIX_PATTERNS_FILE}")
    try:
        data = load_yaml(FIX_PATTERNS_FILE)
    except yaml.YAMLError as e:
        raise PatternCatalogError(f"型の一覧を YAML として読めません（{FIX_PATTERNS_FILE}）：{e}") from e
    errors = validate_against_schema(data, "fix_patterns", "型の一覧")
    if errors:
        raise PatternCatalogError("型の一覧の形が合いません：" + "；".join(errors))
    ids = [p["id"] for p in data["patterns"]]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise PatternCatalogError(f"型の一覧の ID が重なっています：{', '.join(duplicates)}")
    return {p["id"]: p for p in data["patterns"]}


def is_local(pattern_id: str) -> bool:
    return pattern_id.startswith(LOCAL_PREFIX)


def _matches_schema(value: str, *keys: str) -> bool:
    """値が、台帳の Schema の該当の項目の形に合うか（ID の形の正本は Schema）。"""
    node = load_schema("pattern")["properties"]
    for key in keys:
        node = node[key]
    return re.fullmatch(node["pattern"], value) is not None


def _matches_occurrence_field(value: str, field: str) -> bool:
    return _matches_schema(value, "occurrences", "items", "properties", field)


def occurrence_problem(occurrence_id: str, feature_id: str) -> str | None:
    """発生の ID の問題（形が違う・実在しない・指す Feature が違う）。無ければ None。"""
    if not _matches_occurrence_field(occurrence_id, "occurrence"):
        return (f"発生の ID の形が違います：{occurrence_id}（DEC・TBD・RVF・UT・IT・ST・DEV・TST の ID。"
                "`(1)` のような項目の番号は ID に付けず、--note に書く）")
    kind = target_kind_of(occurrence_id)
    assert kind is not None   # 上の形の検査を通った ID は、どれかの種類に当たる
    if kind == "decision":
        return None if _reason_ref_exists(occurrence_id) else f"未決事項・意思決定管理表に実在しません：{occurrence_id}"
    entity = load_entity(kind, occurrence_id)
    if entity is None:
        return f"台帳に実在しません：{occurrence_id}"
    if kind in _OWNED_KINDS and entity.get("feature_id") != feature_id:
        return f"{occurrence_id} は {entity.get('feature_id')} のものです（--feature は {feature_id}）"
    return None


def _text_field_problems(name: str, value: str) -> list[str]:
    """自由な文の項目の問題（空・長すぎる・秘密らしい文字列）。"""
    problem = "" if value.strip() else f"{name} が空です"
    return [p for p in (problem, text_problem(name, value)) if p]


def _same_target(entry: dict, occurrence_id: str, feature_id: str) -> bool:
    return entry.get("occurrence") == occurrence_id and entry.get("feature_id") == feature_id


def _new_local_problem(new_locals: list[str]) -> str:
    return f"新しい案件だけの型は、先に `ledger.py record-pattern` で作ってください：{', '.join(new_locals)}"


def _append_entry(pattern_id: str, field: str, entry: dict) -> None:
    """型の台帳の欄（洗い出し・恒久策・反応・上書き）に、検査を通った1件を足す。発生がまだ無い型は、台帳を新しく作る。"""
    record = load_entity("pattern", pattern_id) or {"id": pattern_id, "occurrences": []}
    record.setdefault(field, []).append(entry)
    save_yaml(entity_path("pattern", pattern_id), record)


def _target_problems(pattern_ids: list[str], catalog: dict[str, dict], occurrence_id: str, feature_id: str) -> tuple[list[str], list[str]]:
    """記録の宛先（型・発生の ID・Feature）の検査。戻り値は（問題の一覧、まだ台帳に無い案件だけの型）。"""
    problems = []
    if len(set(pattern_ids)) != len(pattern_ids):
        problems.append("同じ型を2回指定しています")
    if not _matches_occurrence_field(feature_id, "feature_id"):
        problems.append(f"Feature の ID の形が違います：{feature_id}")
    elif load_entity("feature", feature_id) is None:
        problems.append(f"Feature が台帳に実在しません：{feature_id}")
    else:
        problem = occurrence_problem(occurrence_id, feature_id)
        if problem:
            problems.append(problem)
    new_locals: list[str] = []
    for pattern_id in pattern_ids:
        existing = load_entity("pattern", pattern_id) if _matches_schema(pattern_id, "id") else None
        if existing is not None:
            problems += validate_against_schema(existing, "pattern", f"型の記録 {pattern_id}")
        if is_local(pattern_id):
            if not _matches_schema(pattern_id, "id"):
                problems.append(f"案件だけの型の ID の形が違います：{pattern_id}（local-<英小文字の名前>）")
            elif existing is None:
                new_locals.append(pattern_id)
        elif pattern_id not in catalog:
            problems.append(f"型の一覧に無い型です：{pattern_id}（`ledger.py patterns` で一覧を読む。"
                            f"一覧に無い型は {LOCAL_PREFIX}<名前> と --local-title・--local-description で作る）")
    return problems, new_locals


def record_problems(pattern_ids: list[str], catalog: dict[str, dict], occurrence_id: str, feature_id: str, kind: str, note: str,
                    local_title: str | None, local_description: str | None) -> list[str]:
    """発生を記録する前の検査。問題の一覧を返す（1件でもあれば、どの型にも書かない）。"""
    problems, new_locals = _target_problems(pattern_ids, catalog, occurrence_id, feature_id)
    if kind not in OCCURRENCE_KINDS:
        problems.append(f"発生の種類が違います：{kind}（{', '.join(OCCURRENCE_KINDS)}）")
    problems += _text_field_problems("--note", note)
    if len(new_locals) > 1:
        problems.append(f"新しい案件だけの型は、1回に1つにしてください：{', '.join(new_locals)}")
    elif new_locals and not ((local_title or "").strip() and (local_description or "").strip()):
        problems.append(f"新しい案件だけの型 {new_locals[0]} には、--local-title と --local-description が要ります")
    elif not new_locals and (local_title or local_description):
        problems.append("--local-title・--local-description は、新しい案件だけの型を作るときだけ指定します")
    return problems


def record_occurrence(pattern_ids: list[str], occurrence_id: str, feature_id: str, kind: str, note: str,
                      local_title: str | None, local_description: str | None) -> tuple[list[str], list[str]]:
    """検査を通った発生を、各型の台帳に足す。同じ型・同じ発生・同じ Feature は二重に書かない（別の Feature でまた起きたら、新しい発生）。
    戻り値は（書いた型、既に記録があって書かなかった型）。"""
    written, skipped = [], []
    for pattern_id in pattern_ids:
        record = load_entity("pattern", pattern_id)
        if record is None:
            record = {"id": pattern_id}
            if is_local(pattern_id):
                record["local"] = {"title": local_title, "description": local_description}
            record["occurrences"] = []
        if any(_same_target(o, occurrence_id, feature_id) for o in record["occurrences"]):
            skipped.append(pattern_id)
            continue
        record["occurrences"].append({"occurrence": occurrence_id, "feature_id": feature_id, "kind": kind, "note": note,
                                      "recorded_at": now_iso()})
        save_yaml(entity_path("pattern", pattern_id), record)
        written.append(pattern_id)
    return written, skipped


def print_occurrence_result(written: list[str], skipped: list[str], occurrence_id: str, feature_id: str, kind: str) -> None:
    for pattern_id in written:
        print(f"記録しました：{pattern_id} ← {occurrence_id}（{feature_id}・{kind}）")
    for pattern_id in skipped:
        print(f"既に記録があるので書きません：{pattern_id} ← {occurrence_id}（{feature_id}）")


# ---------- 同種の洗い出し（record-sweep・import-plan --reason-ref の止め・提出物の「同種の残り」） ----------

def _sweep_entry(occurrence_id: str, feature_id: str, method: str, candidates: list) -> dict:
    return {"occurrence": occurrence_id, "feature_id": feature_id, "method": method, "candidates": candidates, "recorded_at": now_iso()}


def sweep_problems(pattern_ids: list[str], catalog: dict[str, dict], occurrence_id: str, feature_id: str, method: str, candidates: list) -> list[str]:
    """洗い出しを記録する前の検査。問題の一覧を返す（1件でもあれば、どの型にも書かない）。候補の形は Schema が正本。"""
    problems, new_locals = _target_problems(pattern_ids, catalog, occurrence_id, feature_id)
    if new_locals:
        problems.append(_new_local_problem(new_locals))
    problems += _text_field_problems("--method", method)
    for index, candidate in enumerate(candidates, 1):
        for field in ("location", "reason") if isinstance(candidate, dict) else ():
            value = candidate.get(field)
            if isinstance(value, str):
                problems += _text_field_problems(f"候補 {index} の {field}", value)
    record = {"id": "sweep-check", "occurrences": [], "sweeps": [_sweep_entry(occurrence_id, feature_id, method, candidates)]}
    return problems + validate_against_schema(record, "pattern", "洗い出しの記録")


def record_sweep(pattern_ids: list[str], occurrence_id: str, feature_id: str, method: str, candidates: list) -> None:
    """検査を通った洗い出しを、各型の台帳に足す。やり直したときは足し、前の記録も残す（読むときは新しい方を使う）。"""
    entry = _sweep_entry(occurrence_id, feature_id, method, candidates)
    for pattern_id in pattern_ids:
        _append_entry(pattern_id, "sweeps", entry)


def missing_sweep_problems(args: argparse.Namespace, occurrence_id: str, feature_id: str) -> list[str]:
    """計画を戻す前の止め。指定された型と、同じ発生・同じ Feature で台帳にある型のうち、洗い出しの記録が無いものがあれば問題を返す。"""
    records = {r["id"]: r for r in _all_entities("pattern")}
    targets = list(pattern_args(args)[0])
    targets += sorted(pattern_id for pattern_id, record in records.items() if pattern_id not in targets and any(
        _same_target(o, occurrence_id, feature_id) for o in record.get("occurrences") or []))
    missing = [pattern_id for pattern_id in targets if not any(
        _same_target(s, occurrence_id, feature_id) for s in (records.get(pattern_id) or {}).get("sweeps") or [])]
    if not missing:
        return []
    return [f"同種の洗い出しの記録がありません：{', '.join(missing)}。計画を戻す前に、同じ形の箇所を確かめ（{SWEEP_JUDGEMENT_RULE}）、"
            f"`ledger.py record-sweep {' '.join(missing)} --occurrence {occurrence_id} --feature {feature_id} --method <確かめ方> "
            "--candidates <候補の YAML>`（同じ形の箇所が無ければ --none-found）で記録してください"]


def left_candidates(feature_id: str) -> tuple[bool, list[tuple[str, str, str, str]]]:
    """この Feature の（洗い出しの記録があるか、直さなかった候補の一覧〔型・発生・場所・理由〕）。同じ型・同じ発生は新しい記録だけを読む。"""
    swept, left = False, []
    for record in sorted(_all_entities("pattern"), key=lambda r: r["id"]):
        latest = {s["occurrence"]: s for s in record.get("sweeps") or [] if s.get("feature_id") == feature_id}
        swept = swept or bool(latest)
        left += [(record["id"], occurrence, c["location"], c["reason"]) for occurrence, sweep in sorted(latest.items())
                 for c in sweep["candidates"] if c["outcome"] == SWEEP_LEFT]
    return swept, left


# ---------- 同じ型の2回目の止め（human-gate の前提・record-permanent-fix・record-reaction・提出物） ----------

# 2回目に数える発生の種類。レビューの指摘は、捕まえた結果なので数えない（集計の patterns には出る）
_COUNTED_KINDS = tuple(kind for kind in OCCURRENCE_KINDS if kind != OCCURRENCE_FINDING)


@dataclass(frozen=True)
class SecondOccurrence:
    """この Feature で、別の Feature の先の発生のある型（止めを解く記録の状態を含む）。"""
    pattern_id: str
    triggers: tuple[str, ...]               # この Feature の発生のうち、別の Feature の先の発生があるもの
    earlier_features: tuple[str, ...]
    fixes: tuple[dict, ...] = ()            # 最後の発生より後に記録し、置き場所が今も実在する恒久策
    missing_reactions: tuple[str, ...] = ()  # 恒久策より後の `reacted` が無い発生
    override: dict | None = None
    unreadable: str | None = None           # 台帳の日時・項目を読めない（「止めが無い」として進めない）

    @property
    def blocking(self) -> bool:
        return self.override is None and (self.unreadable is not None or not self.fixes or bool(self.missing_reactions))


def _when(value: object) -> datetime.datetime:
    """台帳の日時を比べられる形に。読めないときは ValueError（時差の無い日時と比べたときは TypeError）。"""
    return datetime.datetime.fromisoformat(str(value))


def location_problem(location: str) -> str | None:
    """恒久策の置き場所の問題（リポジトリの中の実在するファイルで、文書でないこと）。無ければ None。"""
    root = REPO_ROOT.resolve()
    path = (root / location.strip()).resolve()
    if not path.is_relative_to(root):
        return f"置き場所がリポジトリの外です：{location}"
    if not path.is_file():
        return f"置き場所が実在するファイルではありません：{location}"
    if path.suffix.lower() == ".md":      # 手順書・文書の追記は機械の恒久策にならない
        return f"手順書・文書は機械の恒久策になりません（検査・共通化・計画役への事実の受け渡しのコードを指す）：{location}"
    return None


def _second_occurrence(record: dict, feature_id: str) -> SecondOccurrence | None:
    occurrences = [o for o in record.get("occurrences") or [] if o["kind"] in _COUNTED_KINDS]
    others = [o for o in occurrences if o["feature_id"] != feature_id]
    if not others:
        return None
    first_other = min(_when(o["recorded_at"]) for o in others)
    triggers = [o for o in occurrences if o["feature_id"] == feature_id and _when(o["recorded_at"]) >= first_other]
    if not triggers:
        return None
    latest = max(_when(o["recorded_at"]) for o in triggers)
    fixes = tuple(f for f in record.get("permanent_fixes") or [] if _when(f["recorded_at"]) >= latest and location_problem(f["location"]) is None)
    trigger_ids = tuple(o["occurrence"] for o in triggers)
    verdicts: dict[str, str] = {}
    if fixes:
        first_fix = min(_when(f["recorded_at"]) for f in fixes)
        verdicts = {r["occurrence"]: r["result"] for r in record.get("reactions") or [] if _when(r["recorded_at"]) >= first_fix}
    override = next((o for o in record.get("overrides") or [] if o["feature_id"] == feature_id), None)
    return SecondOccurrence(record["id"], trigger_ids, tuple(sorted({o["feature_id"] for o in others})), fixes,
                            tuple(t for t in trigger_ids if verdicts.get(t) != REACTION_REACTED), override)


def second_occurrences(feature_id: str) -> list[SecondOccurrence]:
    """この Feature で2回目になった型（止めが解けたものを含む）。"""
    found = []
    for record in sorted(_all_entities("pattern"), key=lambda r: r["id"]):
        try:
            entry = _second_occurrence(record, feature_id)
        except (KeyError, TypeError, ValueError) as e:
            entry = SecondOccurrence(record["id"], (), (), unreadable=f"{type(e).__name__}: {e}")
        if entry is not None:
            found.append(entry)
    return found


def feature_pattern_counts(feature_id: str) -> tuple[int, int, dict[str, int]]:
    """この Feature の（発生の数、型の数、発生の種類ごとの数）。型の名前は返さない（振り返りの文書を読める役に、型を見せないため）。"""
    occurrences = [(r["id"], o) for r in _all_entities("pattern") for o in r.get("occurrences") or [] if o.get("feature_id") == feature_id]
    kinds = {kind: sum(1 for _, o in occurrences if o.get("kind") == kind) for kind in OCCURRENCE_KINDS}
    return len(occurrences), len({pattern_id for pattern_id, _ in occurrences}), kinds


def _second_occurrence_problem(entry: SecondOccurrence) -> str:
    if entry.unreadable:
        return f"型の台帳を読めません：{entry.pattern_id}（{entry.unreadable}）。ledger/patterns/{entry.pattern_id}.yaml を直してください"
    steps = [] if entry.fixes else [f"`ledger.py record-permanent-fix {entry.pattern_id} --kind <{'|'.join(PERMANENT_FIX_KINDS)}> --location <パス> --summary <要約>`"]
    steps += [f"`ledger.py record-reaction {entry.pattern_id} --occurrence {occurrence} --command <確かめたコマンド> --result {REACTION_REACTED}`" for occurrence in entry.missing_reactions]
    return (f"同じ型の2回目で、止めを解く記録がそろっていません：{entry.pattern_id}（この Feature の発生：{', '.join(entry.triggers)}。"
            f"先に起きた Feature：{', '.join(entry.earlier_features)}）。機械の恒久策を作り、発生に反応することを確かめて、次を記録する："
            f"{' → '.join(steps)}。AI が恒久策を作れないときだけ、人が human-gate の --override-pattern {entry.pattern_id} --override-reason <理由> で越える")


def second_occurrence_blocks(feature_id: str) -> dict[str, str]:
    """締めを止めている型 → 問題の文。"""
    return {entry.pattern_id: _second_occurrence_problem(entry) for entry in second_occurrences(feature_id) if entry.blocking}


def _recorded_pattern(pattern_id: str) -> dict | None:
    return load_entity("pattern", pattern_id) if _matches_schema(pattern_id, "id") else None


def _no_record_problem(pattern_id: str) -> str:
    return f"発生の記録が無い型です：{pattern_id}（`ledger.py patterns` で読む）"


def permanent_fix_problems(pattern_id: str, location: str, summary: str) -> list[str]:
    """恒久策を記録する前の検査。問題の一覧を返す（1件でもあれば書かない）。種類の語彙はコマンドの選択肢が確かめる。"""
    problems = [] if _recorded_pattern(pattern_id) else [_no_record_problem(pattern_id)]
    problems += _text_field_problems("--summary", summary)
    problem = location_problem(location)
    return problems + [problem] if problem else problems


def record_permanent_fix(pattern_id: str, kind: str, location: str, summary: str) -> None:
    _append_entry(pattern_id, "permanent_fixes", {"kind": kind, "location": location.strip().replace("\\", "/"), "summary": summary, "recorded_at": now_iso()})


def reaction_problems(pattern_id: str, occurrence_id: str, command: str) -> list[str]:
    """反応を記録する前の検査。発生はこの型のもの、恒久策が先に記録されていること。結果の語彙はコマンドの選択肢が確かめる。"""
    record = _recorded_pattern(pattern_id)
    problems = [] if record else [_no_record_problem(pattern_id)]
    if record is not None:
        if not any(o.get("occurrence") == occurrence_id for o in record.get("occurrences") or []):
            problems.append(f"この型の発生ではありません：{occurrence_id}（{pattern_id}）")
        if not record.get("permanent_fixes"):
            problems.append(f"先に恒久策を記録してください：`ledger.py record-permanent-fix {pattern_id} …`")
    return problems + _text_field_problems("--command", command)


def record_reaction(pattern_id: str, occurrence_id: str, command: str, result: str) -> None:
    _append_entry(pattern_id, "reactions", {"occurrence": occurrence_id, "command": command, "result": result, "recorded_at": now_iso()})


def record_overrides(pattern_ids: set[str], feature_id: str, by: str, reason: str) -> None:
    """締めの止めを人が越えた記録を足す。human-gate の前提を満たしたときだけ呼ぶ。"""
    for pattern_id in sorted(pattern_ids):
        _append_entry(pattern_id, "overrides", {"feature_id": feature_id, "by": by, "reason": reason, "recorded_at": now_iso()})


# ---------- 修正・指摘の入口（record-failure・triage-adversary・resolve-finding・import-plan --reason-ref）の --pattern・--no-pattern ----------

def _add_pattern_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--pattern", action="append", metavar="型",
                       help="修正・指摘の型（`ledger.py patterns` の一覧。複数のときは繰り返す）。指定すると、発生を台帳に記録する")
    group.add_argument("--no-pattern", default=None, metavar="理由", help="どの型にも当たらない理由（入口の記録に残し、`ledger.py patterns` が数える）")


def pattern_args(args: argparse.Namespace) -> tuple[list[str], str]:
    """入口の引数の（型の一覧、型を付けない理由）。"""
    return list(getattr(args, "pattern", None) or []), (getattr(args, "no_pattern", None) or "").strip()


def _entry_note(text: str) -> str:
    """入口の文から、台帳の要約を作る（上限で切る。全文は入口の記録に残る）。"""
    note = _truncate(" ".join((text or "").split()), TEXT_LIMIT - 1)
    return note if note and text_problem("要約", note) is None else _NOTE_FALLBACK


def _catalog_listing(catalog: dict[str, dict]) -> str:
    return "型の一覧：\n" + "\n".join(f"  {pattern_id}：{entry['title']}" for pattern_id, entry in catalog.items())


def pattern_choice_problems(args: argparse.Namespace, required: bool, occurrence_id: str, feature_id: str, kind: str, text: str) -> list[str]:
    """入口の --pattern・--no-pattern の問題の一覧。入口が状態を変える前に呼ぶ。required なら、どちらかが要る。"""
    patterns, waiver = pattern_args(args)
    if waiver:
        if patterns:
            return ["--pattern と --no-pattern は同時に指定できません"]
        problem = text_problem("--no-pattern", waiver)
        return [problem] if problem else []
    if not patterns and not required:
        return []
    try:
        catalog = load_pattern_catalog()
    except PatternCatalogError as e:
        return [str(e)]
    if not patterns:
        return [f"--pattern <型>（複数のときは繰り返す）か --no-pattern <理由> が必要です。{_catalog_listing(catalog)}"]
    new_locals = [p for p in patterns if is_local(p) and _matches_schema(p, "id") and load_entity("pattern", p) is None]
    if new_locals:
        return [_new_local_problem(new_locals)]
    problems = record_problems(patterns, catalog, occurrence_id, feature_id, kind, _entry_note(text), None, None)
    if any(not is_local(p) and p not in catalog for p in patterns):
        problems.append(_catalog_listing(catalog))
    return problems


def record_pattern_choice(args: argparse.Namespace, occurrence_id: str, feature_id: str, kind: str, text: str) -> None:
    """入口の処理が成功した後に、指定された型へ発生を記録する（検査は pattern_choice_problems が済ませている）。"""
    patterns, _ = pattern_args(args)
    if patterns:
        written, skipped = record_occurrence(patterns, occurrence_id, feature_id, kind, _entry_note(text), None, None)
        print_occurrence_result(written, skipped, occurrence_id, feature_id, kind)


def finding_has_pattern_choice(finding: dict) -> bool:
    """指摘に、もう型の判断があるか（仕分けで型を付けた、または型を付けない理由を書いた）。"""
    return bool(finding.get("no_pattern")) or any(o.get("occurrence") == finding.get("id")
                                                  for record in _all_entities("pattern") for o in record.get("occurrences") or [])


def no_pattern_counts() -> dict[str, int]:
    """型を付けなかった記録の数（入口ごと）。理由は、それぞれの入口の記録にある。"""
    failures = 0
    for tc in _all_entities("test_case"):
        failures += sum(1 for f in [tc.get("failure") or {}, *(tc.get("failure_history") or [])] if f.get("no_pattern"))
    return {"失敗の記録": failures,
            "指摘": sum(1 for rf in _all_entities("review_finding") if rf.get("no_pattern")),
            "計画の戻し": sum(1 for feature in _all_entities("feature") for h in feature.get("replan_history") or [] if h.get("no_pattern"))}
