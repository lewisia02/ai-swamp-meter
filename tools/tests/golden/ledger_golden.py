"""`ledger.py` の出力の同値比較（分割・改善の前後で、出力が変わっていないことを確かめる）。

案件の実データ（台帳）に対して、決まったサブコマンドの並びを実行し、終了コード・標準出力・標準エラー・
書き換えたファイルを保存する。コードを変えた後に同じことを行い、保存したものと比べる。

  1. 比べる台帳を固める（1回だけ。台帳の正本は変えない）:
       python tools/tests/golden/ledger_golden.py prepare --source <ワークスペース> --revision <コミット> --out <データの置き場所>
  2. 基準を取る（変える前のコード）:
       python tools/tests/golden/ledger_golden.py capture --data <データ> --code <変える前の tools/> --out <基準>
  3. 変えた後のコードで取って、比べる:
       python tools/tests/golden/ledger_golden.py capture --data <データ> --code tools --out <今回>
       python tools/tests/golden/ledger_golden.py compare <基準> <今回>

基準・データは案件固有なので、リポジトリの外に置く（コピー単位に入れない）。
実行のたびに、データを一時フォルダへ複製して使う（データの置き場所は変わらない）。

決まった結果にするための扱い:
  - 時刻は、`datetime.datetime.now()`・`datetime.date.today()` を固定の時刻に置き換えて動かす（FROZEN_NOW）。
  - 一時フォルダのパスは、比べる前に `<WS>` などに置き換える。
  - メインセッションの会話記録（`cost` が読む）は、空のフォルダを指す（手元の会話の増減で出力が変わるため）。
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FROZEN_NOW = "2030-01-02T03:04:05+09:00"
SAMPLE_PER_KIND = 25
COMMAND_TIMEOUT_SEC = 900
# データに含めない（比べない）もの
_NOT_COPIED_FROM_CODE = shutil.ignore_patterns("tests", "__pycache__", ".pytest_cache", "pytest.ini")
_SKIP_DIRS = {".git", "tools", "node_modules", ".next", "__pycache__", ".venv", "venv"}

# show の種類と、台帳のフォルダ
SHOW_KINDS = {
    "feature": "features", "functional_unit": "functional_units", "task": "tasks",
    "execution": "executions", "evidence": "evidence", "test_case": "test_cases",
    "review_finding": "review_findings", "environment": "environments",
}

_FREEZE_SITECUSTOMIZE = '''
import datetime as _d
import os as _os

_now = _os.environ.get("LEDGER_GOLDEN_FROZEN_NOW")
if _now:
    _real_dt, _real_date = _d.datetime, _d.date
    _fixed = _real_dt.fromisoformat(_now)

    class _DTMeta(type):
        def __instancecheck__(cls, obj):
            return isinstance(obj, _real_dt)

    class _DateMeta(type):
        def __instancecheck__(cls, obj):
            return isinstance(obj, _real_date)

    class _FrozenDateTime(_real_dt, metaclass=_DTMeta):
        @classmethod
        def now(cls, tz=None):
            return _fixed.astimezone(tz) if tz else _fixed.astimezone().replace(tzinfo=None)

        @classmethod
        def today(cls):
            return cls.now()

        @classmethod
        def utcnow(cls):
            return _fixed.astimezone(_d.timezone.utc).replace(tzinfo=None)

    class _FrozenDate(_real_date, metaclass=_DateMeta):
        @classmethod
        def today(cls):
            return _fixed.date()

    _d.datetime = _FrozenDateTime
    _d.date = _FrozenDate
'''


# ---------- 準備 ----------

def prepare(source: Path, revision: str, out: Path, copy_dirs: list[str]) -> None:
    if out.exists():
        raise SystemExit(f"既にあります：{out}（別の場所を指定するか、消してから実行する）")
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(source), str(out)], check=True)
    subprocess.run(["git", "-C", str(out), "checkout", "-q", "--detach", revision], check=True)
    for name in copy_dirs:  # Gitの管理外で、台帳のコマンドが読むもの（runs/ など）
        src = source / name
        if src.exists():
            shutil.copytree(src, out / name, dirs_exist_ok=True)
    (out / ".ledger-golden.json").write_text(json.dumps(
        {"source_revision": subprocess.run(["git", "-C", str(out), "rev-parse", "HEAD"], capture_output=True,
                                           text=True, check=True).stdout.strip(),
         "copied": copy_dirs}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"準備しました：{out}")


# ---------- 実行の並び ----------

def _ids(ws: Path, folder: str) -> list[str]:
    d = ws / "ledger" / folder
    return sorted(p.stem for p in d.glob("*.yaml")) if d.is_dir() else []


def _sample(ids: list[str], n: int = SAMPLE_PER_KIND) -> list[str]:
    if len(ids) <= n:
        return ids
    step = math.ceil(len(ids) / n)
    return ids[::step]


def _subcommands(ws: Path) -> list[str]:
    r = subprocess.run([sys.executable, str(ws / "tools" / "ledger.py"), "--help"], cwd=ws,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    for line in r.stdout.splitlines():
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return line[1:-1].split(",")
    return []


def generate_spec(ws: Path) -> list[list[str]]:
    """台帳の中身から、実行するコマンドの並びを作る（案件のIDはデータから読む）。

    読むだけのコマンドを先に、ファイルを書くコマンド（report・unit-spec・checklist・retro・board）を後にする。
    `stale` は、引数なしでは書かない（一覧だけ）。書き換えていた頃の並びのまま、最後に置いてある。
    """
    spec: list[list[str]] = [["--help"]]
    spec += [[c, "--help"] for c in _subcommands(ws)]
    for kind, folder in SHOW_KINDS.items():
        spec += [["show", kind, i] for i in _sample(_ids(ws, folder))]
    spec += [["trace", i] for i in _sample(_ids(ws, "functional_units"))]
    spec += [["trace", i] for i in _sample(_ids(ws, "test_cases"))]
    spec += [["it-board"], ["handover"], ["check-adapters"], ["check-adapters", "--brief"]]
    features = _ids(ws, "features")
    spec += [["cost", f] for f in features]
    for f in features:
        spec += [["report", f], ["unit-spec", f], ["checklist", f], ["retro", f]]
    spec += [["board"], ["stale"]]
    return spec


# ---------- 取得 ----------

def _snapshot(ws: Path) -> dict[str, tuple[int, int]]:
    snap = {}
    for dirpath, dirnames, filenames in os.walk(ws):
        rel_dir = Path(dirpath).relative_to(ws)
        if rel_dir == Path("."):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        else:
            dirnames[:] = [d for d in dirnames if d not in {"__pycache__", "node_modules", ".next"}]
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                st = p.stat()
            except OSError:
                continue
            snap[(rel_dir / fn).as_posix()] = (st.st_size, st.st_mtime_ns)
    return snap


def _path_variants(p: Path) -> list[str]:
    s = str(p)
    out = {s, s.replace("\\", "/"), p.as_posix()}
    if len(s) > 2 and s[1] == ":":  # Windows のドライブ（c: と C:、/c/ の形）
        for v in list(out):
            out.add(v[0].lower() + v[1:])
            out.add(v[0].upper() + v[1:])
        posix = p.as_posix()
        out.add(f"/{posix[0].lower()}{posix[2:]}")
    out.add(s.replace("\\", "\\\\"))
    return sorted(out, key=len, reverse=True)


def normalize(text: str, replacements: list[tuple[str, str]]) -> str:
    text = text.replace("\r\n", "\n")
    for old, new in replacements:
        text = text.replace(old, new)
    return text


def _file_record(path: Path, replacements: list[tuple[str, str]]):
    data = path.read_bytes()
    try:
        return normalize(data.decode("utf-8"), replacements)
    except UnicodeDecodeError:
        return {"sha256": hashlib.sha256(data).hexdigest()}


def capture(data: Path, code: Path, out: Path, spec_file: Path | None) -> int:
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"既にあります：{out}（空のフォルダか、新しい場所を指定する）")
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="ledger-golden-"))
    ws = tmp / "ws"
    try:
        shutil.copytree(data, ws, symlinks=True)
        if (ws / "tools").exists():
            shutil.rmtree(ws / "tools")
        shutil.copytree(code, ws / "tools", ignore=_NOT_COPIED_FROM_CODE)
        freeze = tmp / "freeze"
        freeze.mkdir()
        (freeze / "sitecustomize.py").write_text(_FREEZE_SITECUSTOMIZE, encoding="utf-8")
        claude_cfg = tmp / "claude-config"
        (claude_cfg / "projects").mkdir(parents=True)
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
               "PYTHONPATH": os.pathsep.join([str(freeze)] + ([os.environ["PYTHONPATH"]]
                                                               if os.environ.get("PYTHONPATH") else [])),
               "LEDGER_GOLDEN_FROZEN_NOW": FROZEN_NOW, "CLAUDE_CONFIG_DIR": str(claude_cfg)}
        for k in ("LEDGER_HEADLESS", "LEDGER_BLIND_WORKER"):
            env.pop(k, None)
        replacements = [(v, "<WS>") for v in _path_variants(ws)]
        replacements += [(v, "<TMP>") for v in _path_variants(tmp)]
        spec = (json.loads(spec_file.read_text(encoding="utf-8")) if spec_file else generate_spec(ws))
        (out / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
        cmd_dir = out / "cmd"
        cmd_dir.mkdir()
        snap = _snapshot(ws)
        for n, args in enumerate(spec):
            try:
                r = subprocess.run([sys.executable, str(ws / "tools" / "ledger.py"), *args], cwd=ws, env=env,
                                   capture_output=True, timeout=COMMAND_TIMEOUT_SEC)
                exit_code, so, se = r.returncode, r.stdout, r.stderr
            except subprocess.TimeoutExpired:
                exit_code, so, se = "timeout", b"", b""
            after = _snapshot(ws)
            files = {}
            for path in sorted(set(after) | set(snap)):
                if after.get(path) != snap.get(path):
                    files[path] = _file_record(ws / path, replacements) if path in after else None
            snap = after
            rec = {"argv": args, "exit": exit_code,
                   "stdout": normalize(so.decode("utf-8", "replace"), replacements),
                   "stderr": normalize(se.decode("utf-8", "replace"), replacements),
                   "files": files}
            (cmd_dir / f"{n:04d}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"[{n + 1}/{len(spec)}] {' '.join(args)} → {exit_code}", flush=True)
        (out / "manifest.json").write_text(json.dumps(
            {"data": str(data), "code": str(code), "frozen_now": FROZEN_NOW, "commands": len(spec)},
            ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"保存しました：{out}")
    return 0


# ---------- 比較 ----------

def _load(d: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((d / "cmd").glob("*.json"))]


def _diff(a: str, b: str, label: str, limit: int = 40) -> list[str]:
    lines = list(difflib.unified_diff(a.splitlines(), b.splitlines(), f"基準:{label}", f"今回:{label}", lineterm="", n=2))
    return lines[:limit] + ([f"…（ほか {len(lines) - limit} 行）"] if len(lines) > limit else [])


def compare(base: Path, cand: Path, max_report: int = 20) -> int:
    a, b = _load(base), _load(cand)
    problems: list[list[str]] = []
    if [r["argv"] for r in a] != [r["argv"] for r in b]:
        problems.append(["実行したコマンドの並びが違う（spec.json を比べる）"])
    for ra, rb in zip(a, b):
        name = " ".join(ra["argv"])
        out: list[str] = []
        if ra["exit"] != rb["exit"]:
            out.append(f"終了コード：{ra['exit']} → {rb['exit']}")
        for key in ("stdout", "stderr"):
            if ra[key] != rb[key]:
                out += _diff(ra[key], rb[key], key)
        for path in sorted(set(ra["files"]) | set(rb["files"])):
            fa, fb = ra["files"].get(path, "<書かれていない>"), rb["files"].get(path, "<書かれていない>")
            if fa != fb:
                if isinstance(fa, str) and isinstance(fb, str):
                    out += _diff(fa, fb, path)
                else:
                    out.append(f"{path}：{fa!r:.80} → {fb!r:.80}")
        if out:
            problems.append([f"■ {name}"] + out)
    for p in problems[:max_report]:
        print("\n".join(p))
    if len(problems) > max_report:
        print(f"…（ほか {len(problems) - max_report} 件のコマンドで違い）")
    print(f"比べたコマンド：{min(len(a), len(b))}件、違い：{len(problems)}件")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("prepare", help="比べる台帳（データ）を固める")
    pr.add_argument("--source", required=True, type=Path)
    pr.add_argument("--revision", required=True)
    pr.add_argument("--out", required=True, type=Path)
    pr.add_argument("--copy", nargs="*", default=["runs"], help="Gitの管理外で複製するフォルダ（既定：runs）")
    ca = sub.add_parser("capture", help="コマンドの並びを実行し、出力を保存する")
    ca.add_argument("--data", required=True, type=Path)
    ca.add_argument("--code", required=True, type=Path, help="使う tools/ フォルダ")
    ca.add_argument("--out", required=True, type=Path)
    ca.add_argument("--spec", type=Path, help="実行するコマンドの並び（JSON）。無ければ台帳から作る")
    co = sub.add_parser("compare", help="2回の取得を比べる（違いがあれば終了コード1）")
    co.add_argument("base", type=Path)
    co.add_argument("cand", type=Path)
    args = p.parse_args(argv)
    if args.cmd == "prepare":
        prepare(args.source.resolve(), args.revision, args.out.resolve(), args.copy)
        return 0
    if args.cmd == "capture":
        return capture(args.data.resolve(), args.code.resolve(), args.out.resolve(),
                       args.spec.resolve() if args.spec else None)
    return compare(args.base, args.cand)


if __name__ == "__main__":
    sys.exit(main())
