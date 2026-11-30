"""Claude Code の会話記録（メインのセッション）を、メインの作業の物差し（下記）で測り、メインの作業を分類する。

会話記録（`<設定ディレクトリ>/projects/<パス>/<セッション>.jsonl`）は読むだけで、書き換えない。
報告に残すのは**件数・分類・場所（セッション ID と行番号）だけ**で、会話の文章・コマンドの中身・ファイルの中身は書かない。
書き出す前に、秘密らしい文字列が無いことを検査する（見つかったら書かずに終わる）。

使い方:
  python tools/measure_transcripts.py --dir <会話記録のフォルダ> [--dir ...] --token <印> [--token ...] [--min-mentions 20] [--out 報告.md]

  --token       対象の会話を選ぶ印（Feature の ID など）。その文字列が --min-mentions 回以上出るメインの会話を、その印の会話として測る
  --sample      手で読む標本の数（分類できないもの・やり直し候補から、決まった間隔で選ぶ。再実行しても同じ）

物差し: 文書などへの書き込みの数・メインに入ったサブエージェントの報告の文字数・人の発言の数・補助スクリプトの数。
分類（機械で分けられる範囲）: 機械的な手順（`ledger.py`・git・テスト・読み取り）／計画済みのエージェントへの委譲／書き込み／そのほか（標本を読む）。
やり直し候補: エラー直後（直前のツールの結果がエラーだった呼び出し）と、同じファイルを3回以上直した箇所を、別に数える。メイン自身の誤りの修復かは、標本を読んで決める。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ledgerlib.domain.waits import _SECRET_PATTERNS  # noqa: E402  秘密らしい文字列の柵は1つだけ持つ

WRITE_TOOLS = {"Edit", "Write", "NotebookEdit"}
DELEGATE_TOOLS = {"Agent", "Task", "SendMessage"}
SHELL_TOOLS = {"Bash", "PowerShell"}                      # コマンドの中身で種類を分ける
READ_TOOLS = {"Read", "Grep", "Glob", "ToolSearch"}       # 読み取り・道具の読み込み（機械的な手順に数える）
SCRIPT_SUFFIXES = {".py", ".sh", ".ps1", ".js", ".mjs", ".bat"}
# 人の発言ではない、Claude Code が user の役で差し込む文の書き出し
_NOT_HUMAN_PREFIXES = ("<local-command", "<command-name>", "<command-message>", "<system-reminder>", "<task-notification>",
                       "<pasted_content", "This session is being continued", "Caveat:", "[Request interrupted")
_REPAIR_EDIT_COUNT = 3
_LEDGER_SUB = re.compile(r"ledger\.py\s+([a-z][a-z0-9-]*)")
_BASH_KINDS = (("ledger", re.compile(r"ledger\.py")), ("pytest", re.compile(r"\bpytest\b")), ("git", re.compile(r"(^|[\s;&|(])git\s")),
               ("python", re.compile(r"(^|[\s;&|(])python3?(\.exe)?\s")))
_READ_ONLY_BASH = re.compile(r"^\s*(ls|cat|head|tail|grep|rg|find|wc|echo|pwd|sed -n|diff|stat|type|dir)\b")


def _text_length(content: Any) -> int:
    """ツールの結果の文字数（文字列、または text ブロックの並び）。"""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    return 0


def _human_text(record: dict) -> str | None:
    """人の発言の文（人の発言でなければ None）。ツールの結果・差し込まれた文・メタ行は人の発言に数えない。"""
    if record.get("type") != "user" or record.get("isSidechain") or record.get("isMeta"):
        return None
    content = (record.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        content = "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(content, str) or not content.strip():
        return None
    return None if content.lstrip().startswith(_NOT_HUMAN_PREFIXES) else content


def _top_dir(file_path: str, repo_roots: list[str]) -> str:
    """書き込み先の最上位のフォルダ名（どのリポジトリ・worktree の中でもなければ「(外)」）。案件の語を持たないよう、名前の分類はしない。"""
    norm = file_path.replace("\\", "/")
    for root in repo_roots:
        prefix = root.replace("\\", "/").rstrip("/") + "/"
        if norm.lower().startswith(prefix.lower()):
            rest = norm[len(prefix):]
            return rest.split("/", 1)[0] if "/" in rest else "(直下)"
    if repo_roots or re.match(r"^([A-Za-z]:)?/", norm):
        return "(外)"
    first = norm.split("/", 1)[0]
    return first if "/" in norm else "(直下)"


def _bash_kind(command: str) -> str:
    for kind, pattern in _BASH_KINDS:
        if pattern.search(command):
            return kind
    return "読み取り" if _READ_ONLY_BASH.match(command) else "その他"


def scan_records(records: Iterable[tuple[int, dict]], repo_roots: list[str] | None = None) -> dict:
    """1セッションの記録（行番号, レコード）から、物差しと分類を数える。

    メインの記録（isSidechain でない assistant / user）だけを見る。API 要求の写し（api-request-blob）は数えない。
    ツール呼び出しは id で、応答は message.id で重複を除く。
    """
    roots = repo_roots or []
    seen_tool_use: set[str] = set()
    tool_names: dict[str, str] = {}
    counts: Counter = Counter()
    bash_kinds: Counter = Counter()
    ledger_subs: Counter = Counter()
    write_dirs: Counter = Counter()
    edit_counts: Counter = Counter()
    edit_first_line: dict[str, int] = {}
    script_files: set[str] = set()
    inline_scripts = 0
    delegate_report_chars = 0
    delegate_reports = 0
    human_count = human_chars = 0
    other_lines: list[int] = []
    repair_lines: list[int] = []
    reedit_lines: list[int] = []
    previous_error = False
    for line_no, record in records:
        kind = record.get("type")
        if kind == "assistant" and not record.get("isSidechain"):
            content = (record.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if not (isinstance(block, dict) and block.get("type") == "tool_use"):
                    continue
                tool_id, name, params = str(block.get("id") or ""), block.get("name") or "", block.get("input") or {}
                if tool_id in seen_tool_use:
                    continue
                seen_tool_use.add(tool_id)
                tool_names[tool_id] = name
                counts[name] += 1
                if previous_error:
                    repair_lines.append(line_no)
                if name in WRITE_TOOLS:
                    path = str(params.get("file_path") or params.get("notebook_path") or "")
                    write_dirs[_top_dir(path, roots)] += 1
                    edit_counts[path] += 1
                    edit_first_line.setdefault(path, line_no)
                    if Path(path).suffix.lower() in SCRIPT_SUFFIXES and _top_dir(path, roots) == "(外)":
                        script_files.add(path)
                elif name in SHELL_TOOLS:
                    command = str(params.get("command") or "")
                    bash_kinds[_bash_kind(command)] += 1
                    match = _LEDGER_SUB.search(command)
                    if match:
                        ledger_subs[match.group(1)] += 1
                    if re.search(r"python3?(\.exe)?\s+(-\s*<<|-c\s)", command):
                        inline_scripts += 1
                    if _bash_kind(command) in ("その他", "python"):
                        other_lines.append(line_no)
                elif name not in DELEGATE_TOOLS and name not in READ_TOOLS:
                    other_lines.append(line_no)
        elif kind == "user" and not record.get("isSidechain"):
            text = _human_text(record)
            if text is not None:
                human_count += 1
                human_chars += len(text)
            content = (record.get("message") or {}).get("content")
            previous_error = False
            for block in content if isinstance(content, list) else []:
                if not (isinstance(block, dict) and block.get("type") == "tool_result"):
                    continue
                if block.get("is_error"):
                    previous_error = True
                if tool_names.get(str(block.get("tool_use_id"))) in DELEGATE_TOOLS:
                    delegate_reports += 1
                    delegate_report_chars += _text_length(block.get("content"))
    for path, n in edit_counts.items():
        if n >= _REPAIR_EDIT_COUNT:
            reedit_lines.append(edit_first_line[path])
    writes = sum(counts[t] for t in WRITE_TOOLS)
    delegated = sum(counts[t] for t in DELEGATE_TOOLS)
    return {
        "tool_calls": sum(counts.values()), "by_tool": dict(counts), "writes": writes, "write_dirs": dict(write_dirs),
        "bash": dict(bash_kinds), "ledger_subcommands": dict(ledger_subs),
        "delegated_calls": delegated, "delegate_reports": delegate_reports, "delegate_report_chars": delegate_report_chars,
        "human_utterances": human_count, "human_chars": human_chars,
        "helper_script_files": len(script_files), "inline_scripts": inline_scripts,
        "mechanical_calls": sum(bash_kinds[k] for k in ("ledger", "pytest", "git", "読み取り")) + sum(counts[t] for t in READ_TOOLS),
        "other_lines": sorted(set(other_lines)), "repair_lines": sorted(set(repair_lines)),
        "reedit_lines": sorted(set(reedit_lines)),
    }


def read_session(path: Path) -> tuple[list[tuple[int, dict]], int]:
    """会話記録（JSONL）を (行番号, レコード) の並びで読む。読めない行の数も返す（無いことにしない）。"""
    records: list[tuple[int, dict]] = []
    unreadable = 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                unreadable += 1
                continue
            if isinstance(record, dict):
                records.append((line_no, record))
    return records, unreadable


def mentions(path: Path, token: str) -> int:
    """その会話に、印の文字列が何回出るか（api-request-blob の写しは数えない）。"""
    total = 0
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if token not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and not str(record.get("type", "")).startswith("api-request"):
                total += line.count(token)
    return total


def sample_lines(lines: list[int], count: int) -> list[int]:
    """決まった間隔で count 個を選ぶ（乱数を使わない。再実行しても同じ）。"""
    if count <= 0 or not lines:
        return []
    if len(lines) <= count:
        return list(lines)
    step = len(lines) / count
    return [lines[int(i * step)] for i in range(count)]


def measure(dirs: list[Path], tokens: list[str], min_mentions: int, repo_roots: list[str]) -> dict:
    """印ごとに、該当するメインの会話を測る。サブエージェントの会話（フォルダ <セッション>/subagents/）は数えない。"""
    result: dict[str, Any] = {}
    for token in tokens:
        sessions = []
        for directory in dirs:
            for path in sorted(directory.glob("*.jsonl")):
                n = mentions(path, token)
                if n >= min_mentions:
                    records, unreadable = read_session(path)
                    scanned = scan_records(records, repo_roots)
                    scanned.update(session=path.stem, mentions=n, unreadable_lines=unreadable)
                    sessions.append(scanned)
        result[token] = sessions
    return result


_SUM_KEYS = ("tool_calls", "writes", "delegated_calls", "delegate_reports", "delegate_report_chars", "human_utterances",
             "human_chars", "helper_script_files", "inline_scripts", "mechanical_calls", "unreadable_lines")


def render(measured: dict, sample: int) -> str:
    """報告の本文（Markdown）。数と場所だけを書く。"""
    out = ["# 会話記録の測定（メインの作業の物差しと分類）", "",
           "件数・分類・場所（セッション ID:行番号）だけ。会話の文は書いていない。", ""]
    out += ["| 印 | 会話の数 | ツール呼び出し | 書き込み | 委譲の報告（通数・文字数） | 人の発言 | 補助スクリプト（外のファイル・その場の python） | 機械的な手順 | 読む候補（そのほか・エラー直後・同じファイルを繰り返し直した） | 読めなかった行 |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for token, sessions in measured.items():
        total = {k: sum(s.get(k, 0) for s in sessions) for k in _SUM_KEYS}
        other_total = sum(len(s["other_lines"]) for s in sessions)
        repair_total = sum(len(s["repair_lines"]) for s in sessions)
        reedit_total = sum(len(s["reedit_lines"]) for s in sessions)
        out.append(f"| {token} | {len(sessions)} | {total['tool_calls']} | {total['writes']} | {total['delegate_reports']} 通・{total['delegate_report_chars']} 字"
                   f" | {total['human_utterances']} | {total['helper_script_files']}・{total['inline_scripts']} | {total['mechanical_calls']}"
                   f" | {other_total}・{repair_total}・{reedit_total} | {total['unreadable_lines']} |")
    for token, sessions in measured.items():
        out += ["", f"## {token}", ""]
        if not sessions:
            out.append("該当する会話が無い。")
            continue
        write_dirs: Counter = Counter()
        for s in sessions:
            write_dirs.update(s["write_dirs"])
        out.append("書き込み先（最上位のフォルダ別）：" + "、".join(f"{d} {n}" for d, n in write_dirs.most_common()))
        out.append("")
        out.append("| セッション | 出現 | 呼び出し | 書き込み | 人の発言 | 標本（そのほか） | 標本（エラー直後） | 標本（繰り返し直した） |")
        out.append("|---|---|---|---|---|---|---|---|")
        for s in sessions:
            cells = [",".join(f"{s['session'][:8]}:{line}" for line in sample_lines(s[key], sample)) for key in ("other_lines", "repair_lines", "reedit_lines")]
            out.append(f"| {s['session'][:8]} | {s['mentions']} | {s['tool_calls']} | {s['writes']} | {s['human_utterances']} | {' | '.join(cells)} |")
    return "\n".join(out) + "\n"


def secret_problem(text: str) -> str | None:
    """報告に秘密らしい文字列があれば、その柵の説明。無ければ None。"""
    return "秘密らしい文字列が含まれている" if any(p.search(text) for p in _SECRET_PATTERNS) else None


def _int_at_least(minimum: int):
    def parse(text: str) -> int:
        value = int(text)
        if value < minimum:
            raise argparse.ArgumentTypeError(f"{minimum} 以上の整数にしてください（{text}）")
        return value
    return parse


def _non_blank(text: str) -> str:
    if not text.strip():
        raise argparse.ArgumentTypeError("空の印は指定できません（全部の会話が当てはまってしまう）")
    return text


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # 端末の既定（Windows は cp932）に依らず UTF-8 で出す（引数エラーの文も）
    parser =argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", action="append", required=True, type=Path, help="会話記録のフォルダ（複数可）")
    parser.add_argument("--token", action="append", required=True, type=_non_blank, help="対象の会話を選ぶ印（複数可）")
    parser.add_argument("--min-mentions", type=_int_at_least(1), default=20)
    parser.add_argument("--sample", type=_int_at_least(0), default=10)
    parser.add_argument("--repo-root", action="append", default=[], help="書き込み先の分類で「中」とみなすリポジトリ・worktree のパス（複数可。省略時は絶対パスをすべて外とする）")
    parser.add_argument("--out", type=Path, help="報告の書き出し先（省略時は標準出力）")
    args = parser.parse_args(argv)
    missing = [str(d) for d in args.dir if not d.is_dir()]
    if missing:
        print(f"会話記録のフォルダが無い: {', '.join(missing)}", file=sys.stderr)
        return 2
    report = render(measure(args.dir, args.token, args.min_mentions, args.repo_root), args.sample)
    problem = secret_problem(report)
    if problem:
        print(f"報告を書かずに終わる：{problem}", file=sys.stderr)
        return 3
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
