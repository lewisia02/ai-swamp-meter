"""決定の波及：決定1件から、直すべき文書の候補を洗い出す（propagate-pack。読み取りだけ）。

決定の本文に出るIDと、REQから同じ行を辿ったACのID、指定された追加のID・言い回しで、検索の範囲（project_scope.yaml の
propagation.searchable_paths）を引き、文書ごとに種別（書いてよい・台帳から生成される・過去の事実の記録・台帳）と、
出現行・文書の状態（Front Matter と変更履歴）を並べる。書き手への入力として `runs/propagation/<DEC-ID>/` に書く。
"""
from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ledgerlib.domain.decisions_link import (
    _RELATED_ID_RE, _decision_body, _decisions_module, _load_decisions, _open_feature_gaps,
)
from ledgerlib.paths import LEDGER_DIR, PROPAGATION_DIR, REPO_ROOT
from ledgerlib.scope import _load_project_scope, _matches_any, _walk_files
from ledgerlib.text import _cell, _truncate
from ledgerlib.vocab import (
    _ID_END, _ID_START, PROPAGATION_GENERATED, PROPAGATION_LEDGER, PROPAGATION_RECORD, PROPAGATION_WRITABLE,
)

PROPAGATION_KEYS = ("searchable_paths", "generated_paths", "read_only_paths")
MAX_LINES = 8            # 文書ごとに示す出現行の上限（超えた分は件数だけ）
LINE_WIDTH = 110         # 出現行の表示の幅
MAX_AC_RANGE = 50        # 「AC-XXX〜YYY」のような範囲を展開する上限
MAX_LEDGER_FILES = 10    # 台帳の種類ごとに挙げる、出現のあるファイルの上限（超えた分は件数だけ。全件は台帳を直接検索する）
_LEDGER_REL = LEDGER_DIR.relative_to(REPO_ROOT).as_posix()
_AC_REF_RE = re.compile(rf"{_ID_START}AC-(\d{{3}})(?:[〜~～](?:AC-)?(\d{{3}}))?")
_VERSION_RE = re.compile(r"\d+(?:\.\d+)*")


class PropagationError(RuntimeError):
    """決定の波及の入力（設定・決定・文書）を読めない。「無い」として通さず、止める。"""


# ---------- 設定（project_scope.yaml の propagation） ----------

def propagation_config() -> dict[str, list[str]]:
    """検索の範囲・書かない文書の置き場所。案件で決まる値なので project_scope.yaml が持つ（無ければ止まる）。"""
    scope = _load_project_scope()
    if scope is None:
        raise PropagationError("project_scope.yaml がありません")
    conf = scope.get("propagation")
    if not isinstance(conf, dict):
        raise PropagationError("project_scope.yaml に propagation 項がありません（tools/project_scope.template.yaml を参照）")
    out: dict[str, list[str]] = {}
    for key in PROPAGATION_KEYS:
        value = conf.get(key)
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            raise PropagationError(f"project_scope.yaml の propagation.{key} が、パターンの文字列のリストではありません")
        out[key] = [v.strip() for v in value]
        outside = [v for v in out[key] if Path(v).is_absolute() or v.startswith("/") or ".." in Path(v).parts]
        if outside:
            raise PropagationError(f"project_scope.yaml の propagation.{key} に、リポジトリの外を指すパターンがあります（{', '.join(outside)}）")
    if not out["searchable_paths"]:
        raise PropagationError("project_scope.yaml の propagation.searchable_paths が空です（検索する範囲が無い）")
    return out


def kind_of(rel: str, conf: dict[str, list[str]]) -> str:
    """文書の種別。台帳 → 生成される文書 → 過去の記録 → 書いてよい、の順に当てる（迷うときは書かない側）。"""
    if rel == _LEDGER_REL or rel.startswith(_LEDGER_REL + "/"):
        return PROPAGATION_LEDGER
    if _matches_any(rel, conf["generated_paths"]):
        return PROPAGATION_GENERATED
    if _matches_any(rel, conf["read_only_paths"]):
        return PROPAGATION_RECORD
    return PROPAGATION_WRITABLE


def _pattern_root(pattern: str) -> Path:
    """パターンの、ワイルドカードより前の部分（歩き始める場所）。"""
    static: list[str] = []
    for part in pattern.split("/"):
        if any(c in part for c in "*?["):
            break
        static.append(part)
    return REPO_ROOT.joinpath(*static) if static else REPO_ROOT


def searchable_files(patterns: list[str]) -> tuple[list[str], list[str]]:
    """検索の範囲に当たるファイル（リポジトリからの相対パス。ソート済み）と、1件も当たらなかったパターン。"""
    found: set[str] = set()
    empty: list[str] = []
    for pattern in patterns:
        root = _pattern_root(pattern)
        files = [root] if root.is_file() else _walk_files(root) if root.is_dir() else []
        hits = {p.relative_to(REPO_ROOT).as_posix() for p in files}
        hits = {h for h in hits if _matches_any(h, [pattern])}
        if not hits:
            empty.append(pattern)
        found |= hits
    return sorted(found), empty


# ---------- 検索の語 ----------

def id_pattern(identifier: str) -> re.Pattern[str]:
    """IDの前後が英数字・続きの数字でないものに一致する（短いIDが、同じ書き出しの長いIDに一致しない）。"""
    return re.compile(f"{_ID_START}{re.escape(identifier)}{_ID_END}")


def seed_ids(decision: dict) -> list[str]:
    """決定の本文・理由・関連項目に出るID（決定自身を除く。出た順）。"""
    text = " ".join(str(decision.get(k) or "") for k in ("body", "reason", "related"))
    return [i for i in dict.fromkeys(_RELATED_ID_RE.findall(text)) if i != decision["id"]]


def derive_ac_ids(req_ids: Iterable[str], texts: Iterable[str]) -> tuple[list[str], list[str]]:
    """REQ のIDが出る行にある AC のID（範囲「AC-XXX〜YYY」は間を展開）と、展開を打ち切ったときの注記。"""
    patterns = [id_pattern(r) for r in req_ids]
    found: list[str] = []
    notes: list[str] = []
    if not patterns:
        return found, notes
    for text in texts:
        for line in text.splitlines():
            if not any(p.search(line) for p in patterns):
                continue
            for m in _AC_REF_RE.finditer(line):
                low = int(m.group(1))
                high = max(int(m.group(2) or low), low)
                if high - low + 1 > MAX_AC_RANGE:
                    notes.append(f"AC-{low:03d}〜{high:03d} は範囲が広いため、先頭の{MAX_AC_RANGE}件までを検索した")
                    high = low + MAX_AC_RANGE - 1
                found += [f"AC-{n:03d}" for n in range(low, high + 1)]
    return list(dict.fromkeys(found)), notes


@dataclass
class Hits:
    """1つのファイルでの出現。counts は語ごとの出現数、lines は（行番号, 行, 当たった語の数）。"""
    counts: dict[str, int] = field(default_factory=dict)
    lines: list[tuple[int, str, int]] = field(default_factory=list)


def find_hits(text: str, patterns: dict[str, re.Pattern[str]]) -> Hits:
    hits = Hits()
    for label, pattern in patterns.items():
        count = len(pattern.findall(text))
        if count:
            hits.counts[label] = count
    if not hits.counts:
        return hits
    for number, line in enumerate(text.splitlines(), 1):
        found = sum(1 for p in patterns.values() if p.search(line))
        if found:
            hits.lines.append((number, line, found))
    return hits


def top_lines(hits: Hits) -> list[tuple[int, str, int]]:
    """多くの語が当たった行を優先して MAX_LINES 行まで（行番号の順に並べ直す）。"""
    chosen = sorted(hits.lines, key=lambda h: (-h[2], h[0]))[:MAX_LINES]
    return sorted(chosen, key=lambda h: h[0])


# ---------- 文書の状態（Front Matter と変更履歴） ----------

def version_key(version: str) -> tuple[int, ...] | None:
    """版（`1.10`）の比べ方。小数ではなく、区切りごとの整数（1.10 は 1.9 より新しい）。読めなければ None。"""
    version = (version or "").strip()
    return tuple(int(p) for p in version.split(".")) if _VERSION_RE.fullmatch(version) else None


def _front_matter(text: str) -> str | None:
    body = text.replace("\r\n", "\n")
    if not body.startswith("---\n"):
        return None
    end = body.find("\n---", 4)
    return body[4:end] if end >= 0 else None


def _front_value(front: str, key: str) -> str:
    # YAML として読むと `1.10` が小数 1.1、日付が date になるため、文字のまま取り出す
    m = re.search(rf"^{key}:[ \t]*(\S[^\n]*?)[ \t]*(?:#.*)?$", front, re.M)
    return m.group(1).strip("'\"") if m else ""


def history_rows(text: str) -> list[dict[str, str]]:
    """「変更履歴」の見出しの下の表の行。列名（Version・日付・承認者）で引く。表が無ければ空。"""
    split_row = _decisions_module().split_row
    lines = text.replace("\r\n", "\n").split("\n")
    start = next((i for i, line in enumerate(lines) if re.match(r"^#+\s*変更履歴\s*$", line)), None)
    if start is None:
        return []
    i = start + 1
    while i < len(lines) and not lines[i].startswith("|"):
        i += 1
    if i + 1 >= len(lines):
        return []
    header = split_row(lines[i])
    rows: list[dict[str, str]] = []
    for line in lines[i + 2:]:
        if not line.startswith("|"):
            break
        cells = split_row(line)
        rows.append({name: cells[n] if n < len(cells) else "" for n, name in enumerate(header)})
    return rows


@dataclass
class DocState:
    status: str
    version: str
    last_updated: str
    latest: dict[str, str] | None     # 変更履歴で版が最も新しい行（Version・日付・承認者）
    problems: list[str]


def document_state(text: str) -> DocState | None:
    """Front Matter を持つ文書の状態と、版・日付・承認者の食い違い。Front Matter が無い文書は None。"""
    front = _front_matter(text)
    if front is None:
        return None
    version = _front_value(front, "version")
    updated = _front_value(front, "last_updated")
    rows = [r for r in history_rows(text) if version_key(r.get("Version", "")) is not None]
    latest = max(rows, key=lambda r: version_key(r["Version"]), default=None)
    problems: list[str] = []
    if version_key(version) is None:
        problems.append(f"Front Matter の version が読めない（{version or '空'}）")
    if latest is None:
        problems.append("変更履歴に、版を読める行が無い")
    else:
        if version_key(version) != version_key(latest["Version"]):
            problems.append(f"版が食い違う（Front Matter {version}／変更履歴の最新 {latest['Version']}）")
        if updated != latest.get("日付", ""):
            problems.append(f"日付が食い違う（last_updated {updated}／変更履歴の最新 {latest.get('日付', '')}）")
        if "承認者" in latest and not latest["承認者"].strip("-– "):
            problems.append("変更履歴の最新の行の承認者の欄が空")
    return DocState(_front_value(front, "status"), version, updated, latest, problems)


def duplicate_versions(text: str) -> dict[tuple[int, ...], int]:
    """変更履歴で、同じ版の行が複数あるもの（版 → 行数）。0.x は作成中で版を動かさないため、数えない。"""
    keys = [version_key(r.get("Version", "")) for r in history_rows(text)]
    return {k: keys.count(k) for k in set(keys) if k is not None and k[0] >= 1 and keys.count(k) > 1}


def version_step_problems(rel: str, old: DocState, new: DocState) -> list[str]:
    """承認後の修正の版の上げ方：上がっていること、整数部を変えないこと（文書フレームワーク「版の上げ方」）。"""
    before_key, after_key = version_key(old.version), version_key(new.version)
    if after_key is None or before_key is None or after_key <= before_key:
        return [f"{rel}：版が上がっていません（{old.version}→{new.version}）。Front Matter の version を上げてください"]
    if len(before_key) > 1 and after_key[:-1] != before_key[:-1]:
        return [f"{rel}：版の整数部を変えています（{old.version}→{new.version}）。承認後の修正は小数部だけを上げます（文書フレームワーク）"]
    return []


def body_without_meta(text: str) -> str:
    """Front Matter と、変更履歴の表の行を除いた本文（版を上げずに本文を変えたかの比べ用。改行コードと行末の空白は無視）。"""
    lines = text.replace("\r\n", "\n").split("\n")
    if _front_matter(text) is not None:
        end = next((i for i in range(1, len(lines)) if lines[i].startswith("---")), 0)
        lines = lines[end + 1:]
    start = next((i for i, line in enumerate(lines) if re.match(r"^#+\s*変更履歴\s*$", line)), None)
    if start is not None:
        i = start + 1
        while i < len(lines) and not lines[i].startswith("|"):
            i += 1
        j = i
        while j < len(lines) and lines[j].startswith("|"):
            j += 1
        lines = lines[:i] + lines[j:]
    return "\n".join(line.rstrip() for line in lines).strip()


# ---------- 閉じていない未決事項 ----------

def open_tbds() -> list[dict[str, str]]:
    """閉じていない TBD（状態が Closed で始まらないもの）の全件。期限・ID の順。表が読めなければ止まる。"""
    mod = _decisions_module()
    path = REPO_ROOT / mod.LEDGER
    try:
        lines = mod.load(path)
        table = mod.find_table(lines, "TBD")
        i_id, i_body, i_due, i_state = (mod.col(table, n) for n in ("ID", "内容", "期限", "状態"))
        rows = [{"id": c[i_id], "body": c[i_body], "due": c[i_due], "state": c[i_state]} for _, c in table.rows()]
    except (OSError, SystemExit) as exc:
        raise PropagationError(f"未決事項の表を読めません（{path.relative_to(REPO_ROOT).as_posix()}）：{exc}") from None
    return sorted((r for r in rows if not r["state"].lstrip("* ").startswith("Closed")),
                  key=lambda r: (r["due"], r["id"]))


# ---------- パックの組み立て ----------

def read_bytes(rel: str) -> bytes | None:
    """リポジトリの中のファイルの中身。開けなければ None（「無い」と「読めない」を区別する側が、None を報告する）。"""
    try:
        return (REPO_ROOT / rel).read_bytes()
    except OSError:
        return None


def _read(rel: str) -> str | None:
    raw = read_bytes(rel)
    try:
        return None if raw is None else raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def render_decision(decision: dict) -> str:
    reason = " ".join(str(decision.get("reason") or "").split()).replace("\\|", "|")
    return "\n".join([
        "# 承認された決定（意思決定管理表の行）", "",
        f"## {decision['id']}", "",
        f"- 決定日：{decision.get('date') or '-'}　決定者：{decision.get('decider') or '-'}",
        f"- 承認区分：{decision.get('kind')}　最終判断者の承認：{decision.get('approval') or '-'}",
        f"- 関連項目：{decision.get('related') or '-'}",
        f"- 決定内容：{_decision_body(decision)}",
        f"- 理由：{reason}", "",
    ])


def _state_line(state: DocState) -> str:
    latest = state.latest
    last = f"{latest['Version']}・{latest.get('日付', '')}・承認者「{latest.get('承認者', '（列なし）')}」" if latest else "なし"
    line = f"- 文書の状態：status {state.status or '空'}・版 {state.version}・last_updated {state.last_updated}／変更履歴の最新：{last}"
    return line + "".join(f"\n- 【要確認】{p}" for p in state.problems)


def _render_document(rel: str, hits: Hits, state: DocState | None) -> list[str]:
    out = [f"### {rel}", "出現数：" + "、".join(f"{k}×{n}" for k, n in hits.counts.items())]
    out.append(_state_line(state) if state else "- 文書の状態：Front Matter なし（版の検査の対象外）")
    out += [f"- {number}行: {_truncate(line.strip(), LINE_WIDTH)}" for number, line, _ in top_lines(hits)]
    if len(hits.lines) > MAX_LINES:
        out.append(f"- （他 {len(hits.lines) - MAX_LINES} 行）")
    return out + [""]


def _render_ledger(per_dir: dict[str, list[str]], gaps: list[tuple[dict, list]], decision_id: str) -> list[str]:
    out = ["## 台帳側（ここでは書かない。計画の取り直し・`ledger.py gaps` で扱う）", ""]
    if per_dir:
        for directory, names in sorted(per_dir.items()):
            shown = ", ".join(names[:MAX_LEDGER_FILES]) + (f"（他 {len(names) - MAX_LEDGER_FILES} 件）" if len(names) > MAX_LEDGER_FILES else "")
            out.append(f"- {directory}（{len(names)}件）：{shown}")
    else:
        out.append("- 検索の語が出る台帳のファイルはありません")
    out.append("")
    if gaps:
        out += [f"- {f['feature_id']}（{f.get('status')}）：計画に対応が無い決定 {len(g)}件" for f, g in gaps]
        out += [f"- 足す先は `python tools/ledger.py gaps --decision {decision_id}` が示す（Functional Unit の source_decisions、Test Case の decision_refs）", ""]
    else:
        out += [f"- `ledger.py gaps --decision {decision_id}`：計画に対応が無い Feature はありません", ""]
    return out


def _render_tbds(rows: list[dict[str, str]]) -> list[str]:
    out = [f"## 閉じていない未決事項（TBD）の全件（{len(rows)}件。期限の順。検索の語で拾わず、期限の列を目で確かめる）", "",
           "| ID | 期限 | 状態 | 内容 |", "|---|---|---|---|"]
    out += [f"| {r['id']} | {_cell(r['due'])} | {_cell(_truncate(r['state'], 30))} | {_cell(_truncate(r['body'], 60))} |" for r in rows]
    return out + [""]


def build_candidates(decision: dict, conf: dict[str, list[str]], also: list[str], words: list[str]) -> tuple[str, dict[str, int]]:
    """候補の一覧（Markdown）と、種別ごとの出現のあった文書の数。"""
    files, empty_patterns = searchable_files(conf["searchable_paths"])
    texts: dict[str, str] = {}
    unreadable: list[str] = []
    for rel in files:
        text = _read(rel)
        if text is None:
            unreadable.append(rel)
        else:
            texts[rel] = text
    seeds = seed_ids(decision)
    reqs = [i for i in seeds if i.startswith("REQ-")]
    derived, notes = derive_ac_ids(reqs, (t for rel, t in texts.items() if kind_of(rel, conf) != PROPAGATION_LEDGER))
    keywords = list(dict.fromkeys([*seeds, *derived, *also]))
    patterns = {**{k: id_pattern(k) for k in keywords}, **{w: re.compile(re.escape(w)) for w in words}}
    documents: dict[str, list[str]] = {}
    not_written: list[str] = []
    per_dir: dict[str, list[str]] = {}
    counts = {PROPAGATION_WRITABLE: 0, PROPAGATION_GENERATED: 0, PROPAGATION_RECORD: 0, PROPAGATION_LEDGER: 0}
    for rel, text in texts.items():
        hits = find_hits(text, patterns)
        if not hits.counts:
            continue
        kind = kind_of(rel, conf)
        counts[kind] += 1
        if kind == PROPAGATION_WRITABLE:
            documents[rel] = _render_document(rel, hits, document_state(text))
        elif kind == PROPAGATION_LEDGER:
            per_dir.setdefault(Path(rel).parent.as_posix(), []).append(Path(rel).stem)
        else:
            not_written.append(f"- {rel}（{kind}）：" + "、".join(f"{k}×{n}" for k, n in hits.counts.items()))
    lines = [
        "# 波及先の候補（機械が検索で作った一覧）", "",
        f"決定：{decision['id']}",
        f"検索したID：{' / '.join(keywords) or 'なし'}",
        f"（うち決定の本文に無く、REQ から同じ行の AC を辿って足したもの：{' / '.join(derived) or 'なし'}）",
        f"（追加で指定したID：{' / '.join(also) or 'なし'}）",
        f"検索した語：{' / '.join(words) or 'なし'}",
        *notes, "",
        f"文書ごとに、出現数と、出現行を最大{MAX_LINES}行まで示す。出現があっても直す必要が無い文書もある（直さないものは not_changed に理由を書く）。",
        "ここに無い箇所にも波及がある場合は、自分で確かめてよい（ただし書いてよい文書だけが対象）。", "",
        f"## 書いてよい文書（{len(documents)}件）", "",
    ]
    for block in documents.values():
        lines += block
    if not documents:
        lines += ["- 該当なし", ""]
    lines += [f"## 書かない文書（{len(not_written)}件。{PROPAGATION_GENERATED}・{PROPAGATION_RECORD}。直す必要がある場合は、台帳側か人への問いに回す）", ""]
    lines += not_written or ["- 該当なし"]
    lines.append("")
    lines += _render_ledger(per_dir, _open_feature_gaps(decision["id"]), decision["id"])
    lines += _render_tbds(open_tbds())
    if empty_patterns or unreadable:
        lines += ["## 確かめられなかったところ", ""]
        lines += [f"- 検索の範囲 `{p}` に当たるファイルが1件もない（設定の誤りの可能性）" for p in empty_patterns]
        lines += [f"- 読めなかったファイル（UTF-8 でない・開けない）：{rel}" for rel in unreadable]
        lines.append("")
    return "\n".join(lines), counts


def write_pack(decision_id: str, also: list[str], words: list[str]) -> tuple[dict, Path, dict[str, int]]:
    """決定1件のパック（decisions.md・candidates.md）を runs/propagation/<DEC-ID>/ に書く。決定・設定を読めなければ PropagationError。"""
    also = [i.strip().upper() for i in also]
    bad = [i for i in also if not _RELATED_ID_RE.fullmatch(i)]
    if bad:
        raise PropagationError(f"--also は ID（例：SCR-XXX）で指定してください：{', '.join(bad)}")
    conf = propagation_config()
    decision = next((d for d in _load_decisions() if d["id"] == decision_id), None)
    if decision is None:
        raise PropagationError(f"{decision_id} は意思決定管理表にありません")
    if _decisions_module().is_struck(decision["body"]):
        raise PropagationError(f"{decision_id} は取り消し線で撤回されています（波及させるのは、置き換えた新しい決定です）")
    candidates, counts = build_candidates(decision, conf, also, [w.strip() for w in words if w.strip()])
    out_dir = PROPAGATION_DIR / decision_id
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "decisions.md").write_text(render_decision(decision), encoding="utf-8")
    (out_dir / "candidates.md").write_text(candidates, encoding="utf-8")
    return decision, out_dir, counts


def cmd_propagate_pack(args: argparse.Namespace) -> int:
    decision_id = (args.decision_id or "").strip().upper()
    try:
        decision, out_dir, counts = write_pack(decision_id, args.also or [], args.word or [])
    except PropagationError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    print(f"{decision_id}：候補の一覧を {out_dir.relative_to(REPO_ROOT).as_posix()}/ に書きました（読み取りだけ。文書・台帳は変えていません）")
    print("  出現のあった文書：" + "、".join(f"{k} {n}件" for k, n in counts.items()))
    if not (decision.get("approval") or "").startswith(("承認済", "不要")):
        print(f"注意：{decision_id} の最終判断者の承認は「{decision.get('approval') or '空'}」です。承認されていない決定は、反映の前に承認を得てください")
    return 0
