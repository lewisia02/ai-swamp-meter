#!/usr/bin/env python3
"""SessionStart Hook：セッション開始時に、作業に必要な環境が動くかを確かめて、動かないものだけを報告する。

検査の中身は案件ごとに違うため、ワークスペース直下の ``project_scope.yaml`` の
``environment_checks`` に書く（このファイルは案件の値を持たない）。各項目：

  - name:    表示名
  - cwd:     実行する場所（ワークスペース直下からの相対。省略時は直下）
  - run:     実行するコマンド（引数のリスト）。終了コード0なら合格。先頭の実行ファイルは、
             cwd配下の ``.venv`` にあればそれを、無ければPATH上のものを使う
  - tcp:     {host, port}。接続できれば合格（``run`` の代わりに書く）
  - timeout: 秒（省略時は ``DEFAULT_TIMEOUT``）
  - fix:     動かないときの直し方（文字列）
  - env:     任意。``run`` に足して渡す環境変数（名前: 値）。``ledger.py check-env`` が導いた項目が使う（test_env）

手書きの項目とは別に、``test_runner.components`` から導いた「存在」の段（道具が起動できる・スクリプトと共通の準備のファイルがある）も
確かめる（``ledger.py check-env --stage presence --derived-only --brief``。導出の中身は ledger.py が持つ）。

環境の検査とは別に、言語に対応する変換器（``test_runner.components``ごとの ``test_references``・``symbol_index``）が
用意されているか、用意しない理由（``code_checks_waiver``）が書かれているかも確かめる（``ledger.py check-adapters --brief``）。

作業場所（``cwd``）がまだ無いコンポーネント（プロジェクトのはじめ〜コーディング工程の開発ルールまで）は、導いた項目も変換器も確かめず、
不合格ではない注記を AI にだけ渡す（毎回の不合格の報告が、本来の故障の報告を埋もれさせないため。黙って飛ばさないため）。
手書きの項目は、作業場所が無ければ今までどおり知らせる。

``runs/`` の直下に、決まり（``tools/ledger_rules.yaml`` の ``runs_layout.top_level``）の外のもの（手で置いた出力の控え・作業用の
フォルダ）があれば、件数と名前を、不合格ではない注記として AI にだけ渡す（案件の CLAUDE.md の「作業用の出力の置き場所」）。

作業場所が git のリポジトリ（直下に ``.git`` がある）なら、``git status`` が通るかも確かめる（``project_scope.yaml`` が無くても）。
フォルダの持ち主と今の OS のユーザーが違う（git の "dubious ownership"）と、作業の途中までコミットできないと気づかないため。

全項目が合格なら何も出力しない。**直さない・止めない**（常に終了コード0）。作り直しは
環境を消す操作を含むことがあるため、報告に留めて人の確認を取る。
"""
from __future__ import annotations

import json
import locale
import os
import shutil
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEFAULT_TIMEOUT = 20
TCP_TIMEOUT = 3
DETAIL_LIMIT = 300


def _project_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])


def _resolve_executable(cwd: Path, name: str) -> str:
    """cwd配下の.venvにあればそれを、無ければPATH上の実行ファイル（Windowsの.cmd等を含む）を返す。"""
    for sub in ("Scripts", "bin"):  # Windows / POSIX
        candidate = cwd / ".venv" / sub / (f"{name}.exe" if sub == "Scripts" else name)
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name) or name


def _tail(text: str) -> str:
    text = " ".join((text or "").split())
    return text[-DETAIL_LIMIT:]


def _decode(data: bytes) -> str:
    """子の出力を読む。UTF-8 を先に試し（Node・PYTHONIOENCODING を渡した Python）、読めなければ端末の既定の
    文字コード（Windows の cp932 など）で読む。"""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False), errors="replace")


def _check_one(root: Path, item: dict) -> tuple[str, str, str] | None:
    """1項目を検査する。合格ならNone、不合格なら (名前, 状況, 直し方)。"""
    name = str(item.get("name") or "（名前なし）")
    fix = str(item.get("fix") or "")
    timeout = item.get("timeout") or DEFAULT_TIMEOUT
    tcp = item.get("tcp")
    if tcp:
        host, port = str(tcp.get("host", "localhost")), int(tcp.get("port", 0))
        try:
            with socket.create_connection((host, port), timeout=TCP_TIMEOUT):
                return None
        except OSError as exc:
            return name, f"{host}:{port} に接続できません（{_tail(str(exc))}）", fix
    run = item.get("run")
    if not run or not isinstance(run, list):
        return name, "検査の定義に run も tcp もありません（project_scope.yaml の environment_checks を確認）", fix
    cwd = root / str(item.get("cwd") or ".")
    if not cwd.is_dir():
        return name, f"実行する場所がありません: {cwd.relative_to(root) if cwd.is_relative_to(root) else cwd}", fix
    argv = [_resolve_executable(cwd, str(run[0]))] + [str(a) for a in run[1:]]
    try:
        extra = {str(k): str(v) for k, v in (item.get("env") or {}).items()} if isinstance(item.get("env"), dict) else {}
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              env={**os.environ, **extra, "PYTHONIOENCODING": "utf-8"})
    except subprocess.TimeoutExpired:
        return name, f"{timeout}秒以内に終わりませんでした", fix
    except OSError as exc:
        return name, f"実行できません（{_tail(str(exc))}）", fix
    if proc.returncode == 0 or proc.returncode in (item.get("ok_exit_codes") or []):   # ok_exit_codes：0 のほかに合格とする終了コード（任意）
        return None
    detail = _tail(_decode(proc.stderr)) or _tail(_decode(proc.stdout)) or "出力なし"
    return name, f"終了コード{proc.returncode}（{detail}）", fix


ADAPTER_FIX = ("変換器（テストが参照しているもの・公開関数の一覧を取り出すコマンド）を用意して、project_scope.yaml の "
               "test_runner.components.<コンポーネント>.commands に設定する。用意しない場合は、コンポーネントに code_checks_waiver（理由）を書く。"
               "確認：python tools/ledger.py check-adapters")


def _adapter_failures(root: Path, scope: dict) -> list[tuple[str, str, str]]:
    """言語に対応する変換器が、コンポーネントごとに用意されているか（用意しない理由が書かれているか）。確認の中身は
    ``ledger.py check-adapters --brief`` が持つ（重複して持たない）。tools/ が無い・コンポーネントが無いときは確かめない。"""
    components = (scope.get("test_runner") or {}).get("components") or {}
    ledger_py = root / "tools" / "ledger.py"
    if not components or not ledger_py.is_file():
        return []
    name = "言語に対応する変換器が足りません"
    try:
        # LEDGER_NO_BLIND_GUARD：このHookはWorkerのセッションの開始時にも動く。ledger.pyの「外れたままのテストを戻す」処理を、ここでは動かさない
        # （実行中のテストを、判定の誤りで戻すと、Workerにテストが見える）。出力は、UTF-8で読む（ledger.pyが、標準出力をUTF-8にする）
        proc = subprocess.run([sys.executable, str(ledger_py), "check-adapters", "--brief", "--skip-missing-workdir"], cwd=root, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL,
                              env={**os.environ, "LEDGER_NO_BLIND_GUARD": "1", "PYTHONUTF8": "1"})
    except (subprocess.TimeoutExpired, OSError) as exc:
        return [("言語に対応する変換器の確認", f"実行できませんでした（{_tail(str(exc))}）", "")]
    if proc.returncode == 0:
        return []
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if not lines:  # 問題の一覧が出ていない失敗＝確認そのものの失敗（依存パッケージが無い等）
        return [("言語に対応する変換器の確認", f"実行できませんでした（{_tail(proc.stderr) or '出力なし'}）", "")]
    return [(name, "：".join([""]) + " ／ ".join(lines), ADAPTER_FIX)]


DERIVED_TIMEOUT = 60
# ledger.py check-env --brief --skip-missing-workdir が、確かめなかったコンポーネントを出す行の印（ledgerlib/checks/environment.py の
# SKIPPED_WORKDIR_TAG と同じ。突き合わせはテスト）
SKIPPED_WORKDIR_TAG = "作業場所なし"


def _derived_failures(root: Path, scope: dict) -> tuple[list[tuple[str, str, str]], list[str]]:
    """test_runner.components から導いた「存在」の段の、(動かないもの, 作業場所がまだ無いため確かめなかったコンポーネント)。導出と判定の中身は
    ``ledger.py check-env --stage presence --derived-only --brief --skip-missing-workdir`` が持つ（1行が1件。名前・状況・直し方をタブで区切る。
    確かめなかったものは、印とコンポーネントの名前の1行）。"""
    components = (scope.get("test_runner") or {}).get("components") or {}
    ledger_py = root / "tools" / "ledger.py"
    if not components or not ledger_py.is_file():
        return [], []
    label ="使う道具の確認（project_scope.yaml の test_runner から導いたもの）"
    try:
        proc = subprocess.run([sys.executable, str(ledger_py), "check-env", "--stage", "presence", "--derived-only", "--brief",
                               "--skip-missing-workdir"],
                              cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=DERIVED_TIMEOUT,
                              stdin=subprocess.DEVNULL, env={**os.environ, "LEDGER_NO_BLIND_GUARD": "1", "PYTHONUTF8": "1"})
    except (subprocess.TimeoutExpired, OSError) as exc:
        return [(label, f"実行できませんでした（{_tail(str(exc))}）", "")], []
    lines = proc.stdout.splitlines()
    skipped = [name for line in lines if line.startswith(SKIPPED_WORKDIR_TAG + "\t")
               for name in line.split("\t", 1)[1].split("・") if name.strip()]
    if proc.returncode == 0:
        return [], skipped
    rows = [line.split("\t") for line in lines if line.count("\t") == 2]
    if not rows:  # 一覧が出ていない失敗＝確認そのものの失敗
        return [(label, f"実行できませんでした（{_tail(proc.stderr) or _tail(proc.stdout) or '出力なし'}）", "")], skipped
    return [(r[0], r[1], r[2]) for r in rows], skipped


def collect(root: Path) -> tuple[list[tuple[str, str, str]], list[str]]:
    """(動かないもの, 作業場所がまだ無いため確かめなかったコンポーネント)。"""
    scope_path = root / "project_scope.yaml"
    if not scope_path.is_file():
        return [], []
    import yaml  # PyYAMLが無い環境では、呼び出し側が検出して報告する

    scope = yaml.safe_load(scope_path.read_text(encoding="utf-8")) or {}
    # 3つは独立なので並行して流す（セッション開始を遅らせない）
    with ThreadPoolExecutor(max_workers=3) as pool:
        handwritten = pool.submit(check_items, root, scope.get("environment_checks") or [])
        adapters = pool.submit(_adapter_failures, root, scope)
        derived = pool.submit(_derived_failures, root, scope)
        derived_failures, skipped = derived.result()
        return handwritten.result() + adapters.result() + derived_failures, skipped


GIT_NAME = "git（作業場所のリポジトリ）"


def git_failure(root: Path) -> tuple[str, str, str] | None:
    """作業場所が git のリポジトリなら、git status が通るかを確かめる。合格・リポジトリでないなら None。"""
    if not (root / ".git").exists():   # worktree では .git がファイルなので、exists で見る
        return None
    git = shutil.which("git")
    if not git:
        return GIT_NAME, "git が見つかりません（PATH）", "git を入れるか、PATH に足す"
    try:
        proc = subprocess.run([git, "status", "--porcelain", "--untracked-files=no"], cwd=root, capture_output=True,
                              timeout=DEFAULT_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return GIT_NAME, f"git status が {DEFAULT_TIMEOUT}秒以内に終わりませんでした", ""
    except OSError as exc:
        return GIT_NAME, f"git を実行できません（{_tail(str(exc))}）", ""
    if proc.returncode == 0:
        return None
    output = (_decode(proc.stderr) or _decode(proc.stdout)).strip()
    detail = _tail(output.splitlines()[0]) if output else "出力なし"   # 1行目が理由（続く行は直し方の例で長い）
    if "dubious ownership" in output:
        fix = ("フォルダの持ち主と今の OS のユーザーが違います。持ち主を確かめてから、"
               f"git config --global --add safe.directory {root.resolve().as_posix()}")
    else:
        fix = "git status を手で流して、出力を確かめる"
    return GIT_NAME, f"git status が終了コード{proc.returncode}（{detail}）", fix


def skipped_note(skipped: list[str]) -> str:
    """確かめなかったことの注記（不合格ではない。黙って飛ばさないため、AI に渡す）。"""
    return (f"環境の確認の注記：作業場所（project_scope.yaml の cwd）がまだ無いコンポーネント（{'・'.join(skipped)}）は、"
            "使う道具と変換器を確かめていません。作業場所はコーディング工程の開発ルールで決めて作り、できると確かめます"
            "（全体は python tools/ledger.py check-env）。不合格ではないため、ユーザーに伝える必要はありません。")


RUNS_NOTE_SHOWN = 5   # 注記に名前を出す件数（残りは件数だけ）


def runs_name_allowed(name: str, entries: list[str]) -> bool:
    """runs/ の直下の名前が、runs_layout.top_level の1件に当たるか（末尾の / はフォルダの印、* は任意の文字）。"""
    import fnmatch
    return any(fnmatch.fnmatchcase(name, str(e).rstrip("/")) for e in entries)


def runs_note(root: Path) -> str:
    """runs/ の直下に、決まり（tools/ledger_rules.yaml の runs_layout.top_level）の外のものがあれば、その注記。不合格ではない。
    runs/ が無い・決まりの外が無ければ空。決まりを読めないときは、確かめていないことを注記する（読めないことを「無い」と読まない）。"""
    runs = root / "runs"
    if not runs.is_dir():
        return ""
    try:
        import yaml
        rules = yaml.safe_load((root / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8")) or {}
        entries = (rules.get("runs_layout") or {}).get("top_level")
        if not isinstance(entries, list) or not entries:
            raise ValueError("runs_layout.top_level がありません")
    except Exception as exc:  # noqa: BLE001  読めない・壊れている：確かめずに黙らない
        return (f"環境の確認の注記：runs/ の直下の決まり（tools/ledger_rules.yaml の runs_layout.top_level）を読めず、"
                f"決まりの外のものがあるかを確かめていません（{type(exc).__name__}: {_tail(str(exc))}）。")
    outside = sorted(p.name + ("/" if p.is_dir() else "") for p in runs.iterdir() if not runs_name_allowed(p.name, entries))
    if not outside:
        return ""
    shown = "・".join(outside[:RUNS_NOTE_SHOWN]) + (f" ほか{len(outside) - RUNS_NOTE_SHOWN}件" if len(outside) > RUNS_NOTE_SHOWN else "")
    return (f"環境の確認の注記：runs/ の直下に、決まり（tools/ledger_rules.yaml の runs_layout.top_level）の外のものが"
            f"{len(outside)}件あります（{shown}）。CLAUDE.md の「作業用の出力の置き場所」に従い、件数と名前をユーザーに伝え、"
            "移すか消すかを確かめてください。AI の判断で消さないでください。")


def check_items(root: Path, items: list[dict]) -> list[tuple[str, str, str]]:
    """environment_checks の各項目を並行して確かめ、動かないものだけを (名前, 状況, 直し方) で返す。
    ledger.py run・run-review も、実行の前にこれを使う（検査の定義と判定を1か所にするため）。"""
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        results = list(pool.map(lambda it: _check_one(root, it), items))
    return [r for r in results if r]


def format_report(failures: list[tuple[str, str, str]]) -> str:
    lines = [f"環境の確認：{len(failures)}件、動きません。作業の前に直すか、確認してください。"]
    for name, status, fix in failures:
        lines.append(f"- {name}：{status}")
        if fix:
            lines.append(f"  直し方：{fix}")
    return "\n".join(lines)


def main() -> int:
    skipped: list[str] = []
    try:
        failures, skipped = collect(_project_dir())
    except Exception as exc:  # noqa: BLE001  検査自体の不具合で、セッションの開始を妨げない
        failures = [("環境の検査", f"検査を実行できませんでした（{type(exc).__name__}: {_tail(str(exc))}）", "")]
    try:
        git = git_failure(_project_dir())
    except Exception as exc:  # noqa: BLE001  検査の不具合で、セッションの開始を妨げない
        git = (GIT_NAME, f"確かめられませんでした（{type(exc).__name__}: {_tail(str(exc))}）", "")
    if git:
        failures = [git, *failures]
    try:
        runs = runs_note(_project_dir())
    except Exception as exc:  # noqa: BLE001  注記の不具合で、セッションの開始を妨げない
        runs = f"環境の確認の注記：runs/ の直下を確かめられませんでした（{type(exc).__name__}: {_tail(str(exc))}）。"
    if not failures and not skipped and not runs:
        return 0
    report = format_report(failures) if failures else ""
    context = "\n\n".join(part for part in (report, skipped_note(skipped) if skipped else "", runs) if part)
    output: dict = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    if report:      # 注記だけのときは、ユーザー向けの表示を出さない（不合格ではない）
        output["systemMessage"] = report
    print(json.dumps(output))  # ASCIIのエスケープで出す（Windowsの標準出力の文字コードに依存しない）
    return 0


if __name__ == "__main__":
    sys.exit(main())
