"""未決事項・意思決定管理表を扱うツール。

管理表（Markdown）を正本としたまま、次を機械的に行う。

- 未承認の意思決定の抽出
- 承認依頼書の生成
- 承認結果（承認済み・保留・却下）の一括反映
- 未決事項（TBD）の状態の一括更新

使い方:
  python tools/decisions.py list [--pending] [--kind dec|tbd]
  python tools/decisions.py pending [--phase 基本設計]   # 人の確認が済んでいないものだけ（残っていれば終了コード1）
  python tools/decisions.py classify DEC-XXX,DEC-XXX --as 個別承認
  python tools/decisions.py request [--out <path>]
  python tools/decisions.py approve DEC-XXX,DEC-XXX-DEC-XXX --by STK-XX [--date YYYY-MM-DD]
  python tools/decisions.py hold DEC-XXX --by STK-XX --note "工数の確認後に判断"
  python tools/decisions.py reject DEC-XXX --by STK-XX --note "スコープ変更として別途審議"
  python tools/decisions.py ui [--port 8765]        # ブラウザの承認画面から直接反映する
  python tools/decisions.py export-html [--out ...]  # 承認画面をファイルとして書き出す

管理表のパス既定値:
  docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md
"""

from __future__ import annotations

import argparse
import datetime as _dt
import re
import sys
from pathlib import Path
from typing import Any

LEDGER = Path("docs/01_Management/01_ScheduleProgress/未決事項・意思決定管理表.md")
KIND_COL = "承認区分"
APPROVAL_COL = "最終判断者の承認"
KINDS = ("個別承認", "一括承認", "担当判断")


# ---------- 承認の状態（ledger.pyからも使う） ----------

#: 承認列がこれで始まるものは、判断が済んでいる（確認待ちではない）。
RESOLVED_PREFIXES = ("承認済", "確認済", "却下", "保留")
#: 担当判断で、承認の値がこれで始まるものは、ユーザー自身が決めたもの（確認を待たない）。
NOT_REQUIRED_PREFIX = "不要"
#: 人が決める区分（1件ずつ・まとめての違いはあるが、どちらも人の諾否が要る）。
HUMAN_KINDS = ("個別承認", "一括承認")
#: 承認の値がこれで始まるものは、人の諾否・確認が済んでいる（保留は、まだ決まっていない）。
SETTLED_PREFIXES = ("承認済", "確認済", "却下")
HELD_PREFIX = "保留"


def is_awaiting_confirmation(kind: str, approval: str) -> bool:
    """担当判断で、事後にユーザーの確認を要するもの（承認列が「要（…事後…）」のまま）か。

    「担当判断（…）」のように括弧つきで書かれた承認区分も含める。この区分の決定は、設計書を直して
    先へ進んだ後に確認する約束になっているが、個別承認・一括承認と違って未承認の一覧に出ず、
    確認したかどうかが追跡されなかった。確認されるまで「確認待ち」として一覧に出し、ledger.pyの
    承認（plan-gate・human-gate）の前に確認を求める。"""
    return (kind or "").startswith("担当判断") and "事後" in (approval or "") \
        and not (approval or "").startswith(RESOLVED_PREFIXES)


def is_struck(body: str) -> bool:
    """取り消し線（~~…~~）で始まる決定は、改訂・撤回済み。"""
    return (body or "").lstrip().startswith("~~")


# ---------- Markdown テーブルの読み書き ----------

class Table:
    """Markdownの表を、ヘッダーと行（セルのリスト）として保持する。"""

    def __init__(self, lines: list[str], start: int, header: list[str]):
        self.lines = lines
        self.start = start          # ヘッダー行の位置
        self.header = header

    def rows(self):
        """(行番号, セルのリスト) を返す。"""
        for i in range(self.start + 2, len(self.lines)):
            line = self.lines[i]
            if not line.startswith("|"):
                break
            yield i, split_row(line)


#: バックスラッシュが前に付いていない「|」（セルの区切り）。
_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")


def split_row(line: str) -> list[str]:
    """表の1行をセルに分ける。セル内のエスケープされたパイプ（バックスラッシュ＋パイプ）では分けない
    （分けると列がずれ、承認列の判定や書き戻しで別の列を読み書きしてしまう）。"""
    return [c.strip() for c in _UNESCAPED_PIPE.split(line.strip().strip("|"))]


def join_row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def load(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").split("\n")


def save(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def find_table(lines: list[str], id_prefix: str) -> Table:
    """指定のIDで始まる行を持つ表を探す。"""
    for i, line in enumerate(lines):
        if line.startswith("| ID |") and i + 2 < len(lines):
            if lines[i + 2].startswith(f"| {id_prefix}-"):
                return Table(lines, i, split_row(line))
    raise SystemExit(f"{id_prefix} の表が見つかりません: {LEDGER}")


def col(table: Table, name: str) -> int:
    if name not in table.header:
        raise SystemExit(f"列「{name}」が表にありません: {table.header}")
    return table.header.index(name)


# ---------- ID の指定（DEC-XXX,DEC-XXX-DEC-XXX のような書き方）----------

IDS_HELP = "決定のID。カンマ区切り・空白区切り・範囲で複数を指定できる（例：DEC-XXX,DEC-YYY / DEC-XXX DEC-YYY。番号の範囲は DEC-XXX-YYY）"


def expand_ids(spec: str | list[str]) -> list[str]:
    """IDの指定を展開する。リスト（コマンドの空白区切り）は、各要素をカンマ区切りの指定として読む。"""
    if not isinstance(spec, str):
        spec = ",".join(spec)
    out: list[str] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(DEC|TBD)-(\d+)\s*-\s*(?:(?:DEC|TBD)-)?(\d+)", part)
        if m:
            prefix, a, b = m.group(1), int(m.group(2)), int(m.group(3))
            out += [f"{prefix}-{n:03d}" for n in range(a, b + 1)]
        else:
            out.append(part.upper())
    return out


# ---------- 各コマンド ----------

def cmd_list(args) -> None:
    lines = load(args.ledger)
    prefix = "TBD" if args.kind == "tbd" else "DEC"
    table = find_table(lines, prefix)
    i_id = col(table, "ID")
    i_kind = table.header.index(KIND_COL) if KIND_COL in table.header else None
    i_appr = table.header.index(APPROVAL_COL) if APPROVAL_COL in table.header else None
    i_state = table.header.index("状態") if "状態" in table.header else None
    count = 0
    for _, cells in table.rows():
        did = cells[i_id]
        if prefix == "DEC":
            kind = cells[i_kind] if i_kind is not None else "-"
            appr = cells[i_appr] if i_appr is not None else "-"
            awaiting = is_awaiting_confirmation(kind, appr)
            pending = kind == "個別承認" or kind == "一括承認"
            if args.pending and not awaiting and (not pending or appr.startswith("承認済")):
                continue
            label = f"{kind}・事後確認待ち" if awaiting else kind
            print(f"{did}\t{label}\t{appr}\t{cells[1][:60]}")
        else:
            state = cells[i_state] if i_state is not None else "-"
            if args.pending and not state.startswith("Open"):
                continue
            print(f"{did}\t{state[:24]}\t{cells[1][:60]}")
        count += 1
    print(f"--- {count} 件", file=sys.stderr)


def cmd_classify(args) -> None:
    if args.as_kind not in KINDS:
        raise SystemExit(f"承認区分は {KINDS} のいずれかです")
    lines = load(args.ledger)
    table = find_table(lines, "DEC")
    ensure_kind_column(lines, table)
    table = find_table(lines, "DEC")  # 列を足したので読み直す
    i_id, i_kind = col(table, "ID"), col(table, KIND_COL)
    targets = set(expand_ids(args.ids))
    hit = 0
    for i, cells in table.rows():
        if cells[i_id] in targets:
            cells[i_kind] = args.as_kind
            lines[i] = join_row(cells)
            hit += 1
    save(args.ledger, lines)
    print(f"{hit} 件を「{args.as_kind}」にしました")


def ensure_kind_column(lines: list[str], table: Table) -> None:
    """承認区分の列が無ければ、最終判断者の承認の直前に追加する。"""
    if KIND_COL in table.header:
        return
    pos = table.header.index(APPROVAL_COL)
    header = table.header[:pos] + [KIND_COL] + table.header[pos:]
    lines[table.start] = join_row(header)
    lines[table.start + 1] = join_row(["---"] * len(header))
    for i, cells in table.rows():
        cells = cells[:pos] + ["未分類"] + cells[pos:]
        lines[i] = join_row(cells)


def set_approval(args, value_fn) -> None:
    lines = load(args.ledger)
    table = find_table(lines, "DEC")
    i_id, i_appr = col(table, "ID"), col(table, APPROVAL_COL)
    targets = set(expand_ids(args.ids))
    date = args.date or _dt.date.today().isoformat()
    hit = 0
    for i, cells in table.rows():
        if cells[i_id] in targets:
            cells[i_appr] = value_fn(args, date)
            lines[i] = join_row(cells)
            hit += 1
            targets.discard(cells[i_id])
    save(args.ledger, lines)
    print(f"{hit} 件を更新しました")
    if targets:
        print(f"見つからなかったID: {sorted(targets)}", file=sys.stderr)


def cmd_approve(args) -> None:
    set_approval(args, lambda a, d: f"承認済み（{d}・{a.by}）" + (f" {a.note}" if a.note else ""))


def cmd_hold(args) -> None:
    set_approval(args, lambda a, d: f"保留（{d}・{a.by}）" + (f" {a.note}" if a.note else ""))


def cmd_reject(args) -> None:
    set_approval(args, lambda a, d: f"却下（{d}・{a.by}）" + (f" {a.note}" if a.note else ""))


def cmd_request(args) -> None:
    """未承認の意思決定から承認依頼書を作る。"""
    lines = load(args.ledger)
    table = find_table(lines, "DEC")
    if KIND_COL not in table.header:
        raise SystemExit("先に classify で承認区分を付けてください")
    i_id, i_kind, i_appr = col(table, "ID"), col(table, KIND_COL), col(table, APPROVAL_COL)
    i_body, i_reason = col(table, "決定内容"), col(table, "理由")
    i_rel = col(table, "関連項目")
    groups: dict[str, list[list[str]]] = {k: [] for k in KINDS}
    for _, cells in table.rows():
        kind, appr = cells[i_kind], cells[i_appr]
        if kind not in KINDS or appr.startswith(("承認済", "却下")):
            continue
        groups[kind].append(cells)
    date = args.date or _dt.date.today().isoformat()
    out = args.out or Path(f"docs/01_Management/01_ScheduleProgress/承認依頼_{date.replace('-', '')}.md")
    doc = [f"# 意思決定の承認依頼（{date}）", "",
           "> 本書は `tools/decisions.py request` が未決事項・意思決定管理表から生成したもの。",
           "> 承認結果は同ツールで管理表へ反映する（この文書は記録として残す）。", ""]
    labels = {
        "個別承認": "1件ずつ諾否を確認するもの（費用・スコープ・責任が動く）",
        "一括承認": "まとめて承認できるもの（業務の進め方を決めるが、費用・スコープを動かさない）",
        "担当判断": "承認不要・報告のみ（実装方式に寄る）",
    }
    for kind in KINDS:
        rows = groups[kind]
        doc += [f"## {kind}（{len(rows)}件）", "", labels[kind], ""]
        if not rows:
            doc += ["（なし）", ""]
            continue
        if kind == "担当判断":
            doc += ["| ID | 決定内容 |", "|---|---|"]
            doc += [f"| {c[i_id]} | {c[i_body]} |" for c in rows]
            doc += [""]
            continue
        for c in rows:
            doc += [f"### {c[i_id]}", "",
                    f"- 決定内容：{c[i_body]}",
                    f"- 理由：{c[i_reason]}",
                    f"- 関連：{c[i_rel]}",
                    "- 諾否：（承認／保留／却下）", ""]
    Path(out).write_text("\n".join(doc), encoding="utf-8", newline="\n")
    print(f"承認依頼書を作成しました: {out}")
    for kind in KINDS:
        print(f"  {kind}: {len(groups[kind])} 件")


# ---------- 画面（HTML） ----------

def _is_empty_decision_table(lines: list[str]) -> bool:
    """DEC-*の表の見出しはあるが、行が1つも無い（決定がまだ無い案件）。find_table は行で表を見分けるため、
    行の無い表を見つけられない（「表が見つかりません」と、壊れた表と同じ扱いになる）。"""
    return (not any(line.startswith("| DEC-") for line in lines)
            and any(line.startswith("| ID |") and "| 決定内容 |" in line for line in lines))


def read_decisions(ledger: Path) -> list[dict]:
    lines = load(ledger)
    if _is_empty_decision_table(lines):
        return []
    table = find_table(lines, "DEC")
    i_id, i_body, i_reason, i_rel = (col(table, "ID"), col(table, "決定内容"),
                                     col(table, "理由"), col(table, "関連項目"))
    i_kind = table.header.index(KIND_COL) if KIND_COL in table.header else None
    i_appr = col(table, APPROVAL_COL)
    i_date = table.header.index("決定日") if "決定日" in table.header else None
    i_decider = table.header.index("決定者") if "決定者" in table.header else None
    out = []
    for _, c in table.rows():
        out.append({
            "id": c[i_id],
            "body": c[i_body],
            "reason": c[i_reason],
            "related": c[i_rel],
            "kind": c[i_kind] if i_kind is not None else "未分類",
            "approval": c[i_appr],
            "date": c[i_date] if i_date is not None else "",
            "decider": c[i_decider] if i_decider is not None else "",
        })
    return out


def confirm(ledger: Path, ids: list[str], by: str, date: str | None = None, note: str = "") -> list[str]:
    """確認待ちの決定を、ユーザーが確認したものとして管理表に記録する。記録したIDを返す。
    承認列を「承認済み（日付・承認者）…」に書き換える（approveと同じ書式）。"""
    import types
    args = types.SimpleNamespace(ledger=ledger, ids=",".join(ids), by=by, date=date, note=note)
    before = {d["id"]: d["approval"] for d in read_decisions(ledger)}
    set_approval(args, lambda a, d: f"承認済み（{d}・{a.by}）" + (f" {a.note}" if a.note else ""))
    after = {d["id"]: d["approval"] for d in read_decisions(ledger)}
    return [i for i in ids if i in after and after[i] != before.get(i)]


def build_html(ledger: Path, mode: str) -> str:
    import json
    template = (Path(__file__).parent / "approval_ui.html").read_text(encoding="utf-8")
    data = {
        "mode": mode,
        "ledger": str(ledger),
        "today": _dt.date.today().isoformat(),
        "decisions": read_decisions(ledger),
    }
    payload = json.dumps(data, ensure_ascii=False)
    marker = "/*__DATA__*/ {\"mode\": \"static\", \"ledger\": \"\", \"decisions\": []}"
    if marker not in template:
        raise SystemExit("approval_ui.html のデータ差込位置が見つかりません")
    return template.replace(marker, payload)


def cmd_export_html(args) -> None:
    out = args.out or Path(f"tools/approval_{_dt.date.today().isoformat().replace('-', '')}.html")
    Path(out).write_text(build_html(args.ledger, "static"), encoding="utf-8", newline="\n")
    print(f"承認画面を書き出しました: {out}")
    print("ブラウザで開き、選択後に『コマンドをコピーする』を押してください")


def cmd_ui(args) -> None:
    """ローカルサーバーを起動し、画面から管理表を直接更新する。"""
    import json
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    ledger = args.ledger

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # アクセスログは出さない
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path not in ("/", "/index.html"):
                self._send(404, b"not found", "text/plain")
                return
            self._send(200, build_html(ledger, "serve").encode("utf-8"), "text/html; charset=utf-8")

        def do_POST(self):
            if self.path != "/apply":
                self._send(404, b"not found", "text/plain")
                return
            length = int(self.headers.get("Content-Length", 0))
            try:
                req = json.loads(self.rfile.read(length) or b"{}")
                by = (req.get("by") or "").strip()
                date = req.get("date") or _dt.date.today().isoformat()
                if not by:
                    raise ValueError("承認者を入力してください")
                updated = apply_items(ledger, req.get("items", []), by, date)
                body = {"ok": True, "updated": updated, "decisions": read_decisions(ledger)}
            except Exception as e:  # noqa: BLE001  画面側へ理由を返す
                body = {"ok": False, "message": str(e)}
            self._send(200, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"承認画面: {url}（Ctrl+C で終了）")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n終了しました")


def apply_items(ledger: Path, items: list[dict], by: str, date: str) -> int:
    """画面からの承認結果を管理表へ反映する。"""
    label = {"approve": "承認済み", "hold": "保留", "reject": "却下"}
    lines = load(ledger)
    table = find_table(lines, "DEC")
    i_id, i_appr = col(table, "ID"), col(table, APPROVAL_COL)
    by_id = {}
    for it in items:
        act = it.get("action")
        if act not in label:
            raise ValueError(f"不正な操作: {act}")
        by_id[it["id"]] = (act, (it.get("note") or "").strip())
    hit = 0
    for i, cells in table.rows():
        if cells[i_id] in by_id:
            act, note = by_id[cells[i_id]]
            cells[i_appr] = f"{label[act]}（{date}・{by}）" + (f" {note}" if note else "")
            lines[i] = join_row(cells)
            hit += 1
    save(ledger, lines)
    return hit


def cmd_check(args) -> None:
    """DEC-*の「置き換え先／元」列を検査する。

    片方向だけの参照（AがBを置き換え先として書いているのに、BはAを指していない等）は、
    矛盾する決定がどちらも有効なまま下流へ渡る典型的な形なので検出する。
    列が無い管理表（この列を導入する前に作られたもの）は対象外（エラーにしない）。
    """
    lines = load(args.ledger)
    table = find_table(lines, "DEC")
    if "置き換え先／元" not in table.header or "状態" not in table.header:
        print("「状態」「置き換え先／元」列が無いため検査をスキップします（この管理表は未対応）", file=sys.stderr)
        return
    i_id = col(table, "ID")
    i_state = col(table, "状態")
    i_ref = col(table, "置き換え先／元")

    refers_to: dict[str, set[str]] = {}
    state_of: dict[str, str] = {}
    for _, cells in table.rows():
        did = cells[i_id]
        state_of[did] = cells[i_state].strip()
        refs = {r.strip().upper() for r in re.split(r"[、,]", cells[i_ref]) if r.strip()}
        refers_to[did] = refs

    problems = []
    for did, refs in refers_to.items():
        for other in refs:
            if other not in refers_to:
                problems.append(f"{did}: 置き換え先／元に書かれた{other}が管理表に見つかりません")
                continue
            if did not in refers_to[other]:
                problems.append(f"{did}→{other}の参照が片方向です（{other}側に{did}への参照がありません）")
        if not refs and state_of.get(did, "").startswith("置換済"):
            problems.append(f"{did}: 状態が「置換済み」ですが、置き換え先／元が空です")

    if problems:
        for p in problems:
            print(f"NG: {p}")
        raise SystemExit(1)
    print(f"OK: {len(refers_to)}件、片方向の参照は見つかりませんでした")


def _rows_or_empty(lines: list[str], id_prefix: str, marker_col: str) -> Table | None:
    """表を返す。見出しはあるが行が1つも無い表は None（find_table は行で表を見分けるので、行の無い表を見つけられない）。
    見出しも無いときは find_table と同じく止まる（無い表を、空の表として読まない）。"""
    if any(line.startswith(f"| {id_prefix}-") for line in lines):
        return find_table(lines, id_prefix)
    if any(line.startswith("| ID |") and f"| {marker_col} |" in line for line in lines):
        return None
    raise SystemExit(f"{id_prefix} の表が見つかりません: {LEDGER}")


def unsettled_decisions(lines: list[str]) -> dict[str, list[tuple[str, str, str]]]:
    """まだ人の確認が済んでいない決定を、(ID, 状況, 本文の冒頭) の3つ組で、種類ごとに返す。
    human：人が決める区分で諾否が済んでいない、または保留。ai：担当判断で、事後の確認を待っている。
    broken：済んだとも、待っているとも読めない書き方（担当判断で承認の値が読めない、承認区分が語彙に無く承認の値も済んでいない）。
    読めないものを、済んだものとして通さない。
    済んでいるのは、承認の値が承認済み・確認済み・却下で始まるものと、人が決める区分でない決定の「不要」。
    撤回（取り消し線）・置換済みの決定は数えない。"""
    out: dict[str, list[tuple[str, str, str]]] = {"human": [], "ai": [], "broken": []}
    table = _rows_or_empty(lines, "DEC", "決定内容")
    if table is None:
        return out
    i_id, i_body = col(table, "ID"), col(table, "決定内容")
    i_kind, i_appr = col(table, KIND_COL), col(table, APPROVAL_COL)
    i_state = table.header.index("状態") if "状態" in table.header else None
    for _, cells in table.rows():
        did, body, kind, appr = cells[i_id], cells[i_body], cells[i_kind], cells[i_appr]
        if is_struck(body) or (i_state is not None and cells[i_state].startswith("置換済")):
            continue
        head = body[:60]
        # 承認の値を先に読む：人の諾否が記録されていれば、承認区分の書き方によらず済んでいる
        # （承認区分を語彙の外の言葉で書いた古い管理表でも、済んだ決定を残りに数えない）
        if appr.startswith(SETTLED_PREFIXES):
            continue
        if kind in HUMAN_KINDS or appr.startswith(HELD_PREFIX):
            out["human"].append((did, f"{kind}・{appr or '承認の値が空'}", head))
        elif appr.startswith(NOT_REQUIRED_PREFIX):
            continue
        elif is_awaiting_confirmation(kind, appr):
            out["ai"].append((did, appr, head))
        elif kind.startswith("担当判断"):
            out["broken"].append((did, f"担当判断で、最終判断者の承認が「{appr}」です（{NOT_REQUIRED_PREFIX}／要（事後にユーザーへ報告）のどちらか）", head))
        else:
            out["broken"].append((did, f"承認区分が「{kind}」で、最終判断者の承認が「{appr}」です（承認区分は{'・'.join(KINDS)}のいずれか）", head))
    return out


def due_tbds(lines: list[str], phase: str) -> dict[str, list[tuple[str, str, str]]]:
    """閉じていない未決事項のうち、期限に工程の名前（phase）を含むもの（due）と、期限が空のもの（broken）。"""
    out: dict[str, list[tuple[str, str, str]]] = {"due": [], "broken": []}
    table = _rows_or_empty(lines, "TBD", "内容")
    if table is None:
        return out
    i_id, i_body, i_due, i_state = col(table, "ID"), col(table, "内容"), col(table, "期限"), col(table, "状態")
    for _, cells in table.rows():
        if not cells[i_state].startswith("Open"):
            continue
        if not cells[i_body] and not cells[i_due]:
            continue   # 番号だけを確保した空欄の行
        if not cells[i_due]:
            out["broken"].append((cells[i_id], "期限が空です（決める工程を書く）", cells[i_body][:60]))
        elif phase in cells[i_due]:
            out["due"].append((cells[i_id], f"期限：{cells[i_due]}", cells[i_body][:60]))
    return out


def cmd_pending(args) -> None:
    """人の確認が済んでいない決定と、工程が期限の未決事項を出す。残っていれば終了コード1（読めないときは2）。読み取りだけ。"""
    try:
        lines = load(args.ledger)
        found = unsettled_decisions(lines)
        tbds = due_tbds(lines, args.phase) if args.phase else {"due": [], "broken": []}
    except FileNotFoundError:
        print(f"エラー: 管理表がありません: {args.ledger}", file=sys.stderr)
        raise SystemExit(2) from None
    except SystemExit as exc:
        if isinstance(exc.code, str):
            print(f"エラー: {exc.code}", file=sys.stderr)
            raise SystemExit(2) from None
        raise
    groups = [
        ("人が決めるもの（諾否がまだ）", found["human"]),
        ("AIが決めたもの（確認待ち）", found["ai"]),
        ("書き方の不備（済んだものとして読めない）", found["broken"] + tbds["broken"]),
    ]
    if args.phase:
        groups.append((f"期限が「{args.phase}」の未決事項", tbds["due"]))
    total = 0
    for title, rows in groups:
        if not rows:
            continue
        total += len(rows)
        print(f"## {title}：{len(rows)}件")
        for did, state, head in rows:
            print(f"- {did}｜{state}｜{head}")
    if total:
        print(f"残り {total}件。確認の記録は approve・hold・reject（--by に承認者）で行う", file=sys.stderr)
        raise SystemExit(1)
    print("OK：人の確認を待つ決定" + (f"・期限が「{args.phase}」の未決事項" if args.phase else "") + "はありません")


class _ExactOptionParser(argparse.ArgumentParser):
    """選択肢の省略形（`--b` を `--by` と読む）を受け付けない解析器。理由は ledgerlib/cli.py の同じクラスの使用箇所のコメント
    （このファイルは ledgerlib から読まれる側なので、あちらを取り込まずに同じものを持つ。両方を tests/test_approval_command_coverage.py が検査する）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def main() -> None:
    p = _ExactOptionParser(description="未決事項・意思決定管理表を扱うツール")
    p.add_argument("--ledger", type=Path, default=LEDGER)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("list", help="一覧を表示する")
    s.add_argument("--pending", action="store_true", help="未承認・未解決のものだけ")
    s.add_argument("--kind", choices=["dec", "tbd"], default="dec")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("classify", help="承認区分を付ける")
    s.add_argument("ids", nargs="+", help=IDS_HELP)
    s.add_argument("--as", dest="as_kind", required=True, choices=list(KINDS))
    s.set_defaults(func=cmd_classify)

    s = sub.add_parser("request", help="承認依頼書を作る")
    s.add_argument("--out", type=Path)
    s.add_argument("--date")
    s.set_defaults(func=cmd_request)

    for name, fn, help_text in [("approve", cmd_approve, "承認する"),
                                ("hold", cmd_hold, "保留にする"),
                                ("reject", cmd_reject, "却下する")]:
        s = sub.add_parser(name, help=help_text)
        s.add_argument("ids", nargs="+", help=IDS_HELP)
        s.add_argument("--by", required=True, help="承認者（STK-XX 等）")
        s.add_argument("--date")
        s.add_argument("--note", default="")
        s.set_defaults(func=fn)

    s = sub.add_parser("ui", help="承認画面を開く（ローカルサーバー。画面から管理表を更新する）")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(func=cmd_ui)

    s = sub.add_parser("export-html", help="承認画面をHTMLファイルとして書き出す（サーバーを使わない）")
    s.add_argument("--out", type=Path)
    s.set_defaults(func=cmd_export_html)

    s = sub.add_parser("check", help="DEC-*の置き換え関係（状態・置き換え先／元）の整合を検査する")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("pending", help="人の確認が済んでいない決定と、工程が期限の未決事項を出す（残っていれば終了コード1。読み取りだけ）")
    s.add_argument("--phase", help="工程の名前（要件定義・基本設計・詳細設計など）。期限にこの名前を含む、閉じていない未決事項も出す")
    s.set_defaults(func=cmd_pending)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
