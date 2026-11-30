"""Claude Code のステータスライン：長い実行（テストの全件・出力の同値比較など）の経過を1行で出す。

経過のログの置き場所（PROGRESS_DIR）にある *.log のうち、最近更新されたものを要約する。長い実行をバックグラウンドで
回すときは、出力をこの置き場所の *.log に書く（名前がそのまま表示される）。
  - pytest（-q）のログ：最後の [ NN%] と、不合格（F・E）の件数。終わっていれば「済 F不合格/全件」（全件合格なら「済 全件 合格」）
  - [n/m] の形で経過を出すログ：最後の n/m
実行中なのに更新が STALE_SEC より古いログには注意を付ける。終わったログは更新から DONE_HIDE_SEC、
実行中のログは HIDE_SEC を過ぎたら出さない（終わったことが分かれば足り、実行中のものの表示を邪魔しないため）。
置き場所は、環境変数 CLAUDE_PROGRESS_DIR で変えられる。既定は %LOCALAPPDATA%/claude-progress（Windows 以外は
~/.cache/claude-progress）。リポジトリの外に置くのは、ログが端末ごとの一時的なもので、作業ツリーを汚さないため。
"""
import json
import os
import re
import sys
import time
from pathlib import Path


def progress_dir() -> Path:
    if os.environ.get("CLAUDE_PROGRESS_DIR"):
        return Path(os.environ["CLAUDE_PROGRESS_DIR"])
    if os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "claude-progress"
    return Path.home() / ".cache" / "claude-progress"


HIDE_SEC = 30 * 60     # 実行中のログは、更新からこの時間が過ぎたら出さない
DONE_HIDE_SEC = 5 * 60  # 終わったログは、更新からこの時間が過ぎたら出さない
STALE_SEC = 10 * 60    # 実行中なのにこの時間更新が無ければ注意を付ける
TAIL_BYTES = 64 * 1024

PCT = re.compile(r"\[\s*(\d+)%\]")
DOTS = re.compile(r"^[.FEsxX]+\s*(\[\s*\d+%\])?\s*$")
# 最後の集計の行。-q では「3 failed, 1206 passed in 2888.20s (0:48:08)」、-q なしでは前後を = で囲む
SUMMARY = re.compile(r"^=*\s*(\d+ (?:passed|failed|errors?|skipped|deselected)\b.* in [\d.]+s\b.*?)\s*=*$")
STEP = re.compile(r"\[(\d+)/(\d+)\]")
COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped)\b")


def short_summary(summary: str) -> str:
    """「3 failed, 1206 passed, 3 skipped, 6 warnings in …」→「F3/1212」。不合格が無ければ「1212 合格」。"""
    counts = {}
    for n, kind in COUNT.findall(summary):
        counts[kind.rstrip("s") if kind.startswith("error") else kind] = int(n)
    bad = counts.get("failed", 0) + counts.get("error", 0)
    total = bad + counts.get("passed", 0) + counts.get("skipped", 0)
    return f"F{bad}/{total}" if bad else f"{total} 合格"


def tail(path: Path) -> str:
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        return f.read().decode("utf-8", errors="replace")


def summarize(path: Path, age: float):
    """（表示の文字列, 終わったか）。要約できないログは None。"""
    text = tail(path)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    name = path.stem
    summary = next((m.group(1) for line in reversed(lines) if (m := SUMMARY.match(line))), None)
    if summary:  # pytest が終わった
        return f"{name}: 済 {short_summary(summary)}", True
    pcts = PCT.findall(text)
    if pcts or any(DOTS.match(line) for line in lines):
        whole = path.read_text(encoding="utf-8", errors="replace") if path.stat().st_size <= TAIL_BYTES * 4 else text
        bad = sum(line.count("F") + line.count("E") for line in whole.splitlines() if DOTS.match(line.strip()))
        s = f"{name}: {pcts[-1] if pcts else '?'}%" + (f" F{bad}" if bad else "")
    else:
        steps = STEP.findall(text)
        if not steps:
            return None
        n, m = steps[-1]
        if n == m and age > 60:
            return f"{name}: 済 {n}/{m}", True
        s = f"{name}: {n}/{m}"
    if age > STALE_SEC:
        s += f" (更新なし{int(age // 60)}分。止まっている？)"
    return s, False


def main() -> None:
    try:
        info = json.load(sys.stdin)
    except Exception:  # noqa: BLE001  入力が読めなくても、状態の表示は止めない（空として続ける）
        info = {}
    model = (info.get("model") or {}).get("display_name", "")
    now = time.time()
    parts = []
    d = progress_dir()
    if d.is_dir():
        for p in sorted(d.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True):
            age = now - p.stat().st_mtime
            if age > HIDE_SEC:
                continue
            try:
                result = summarize(p, age)
            except OSError:
                continue
            if result is None:
                continue
            s, done = result
            if done and age > DONE_HIDE_SEC:
                continue
            parts.append(s)
    out = " | ".join(([model] if model else []) + parts)
    sys.stdout.buffer.write(out.encode("utf-8"))


main()
