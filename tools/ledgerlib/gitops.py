"""git の操作（分岐点・先頭のコミット・追跡しているファイルなど）と、外部プロセスの生存の確認・子まで含めた停止。台帳は読まない。"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

from ledgerlib.paths import REPO_ROOT


def _is_ancestor(commit: str, ref: str) -> bool:
    return subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, ref],
        cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace",
    ).returncode == 0


def _merge_base(ref: str) -> str | None:
    r = subprocess.run(
        ["git", "merge-base", "HEAD", ref],
        cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace",
    )
    out = r.stdout.strip()
    return out[:7] if r.returncode == 0 and out else None


class GitReadError(RuntimeError):
    """判定に使う git の読み取りが失敗した。「無い」「変更なし」として読まず、止める（cli が理由を出して終える）。
    OSError（git が無い）とは分ける。cli の、git が無い場所で黙る扱いに、失敗を紛れ込ませないため。"""


def _git_out(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace", input=input_text)


def _git_checked(*args: str) -> str:
    """git の出力。失敗したら GitReadError（git の stderr つき）。出力が空であることを「無い」と読む判定に使う。"""
    r = _git_out(*args)
    if r.returncode != 0:
        raise GitReadError(f"git {' '.join(args)} が失敗しました（終了コード{r.returncode}）：{(r.stderr or '').strip()[:300]}")
    return r.stdout


def _git_config_get(key: str) -> str:
    """この作業コピーの git の設定（--local）の値。キーが無い（終了コード1）、または git の作業ツリーでない（目印を置けない）
    ときは空文字。それ以外の失敗は GitReadError（「目印が無い」と読むと、外したテスト・止まった実行を見逃すため）。"""
    r = _git_out("config", "--local", "--get", key)
    if r.returncode == 0:
        return r.stdout.strip()
    if r.returncode == 1:
        return ""
    inside, out = _git_text("rev-parse", "--is-inside-work-tree")
    if inside != 0 or out.strip() != "true":
        return ""
    raise GitReadError(f"git config --get {key} が失敗しました（終了コード{r.returncode}）：{(r.stderr or '').strip()[:300]}")


def _unquote_paths_for_children(env=None) -> None:
    """子として起動するgit（このプロセスが流すもの、Worker・testerが流すもの）に、core.quotePath=false を渡す
    （環境変数 GIT_CONFIG_COUNT・GIT_CONFIG_KEY_n・GIT_CONFIG_VALUE_n。git 2.31以上）。gitの既定では、パッチ・記録・表示の
    日本語のファイル名が"\\345\\215..."の形にエスケープされ、レビュー役に渡す設計書の差分などが読めなくなるため。
    既にある設定は残し、番号を足す。既に足してあれば何もしない。数でない GIT_CONFIG_COUNT は触らない（gitがそもそも失敗する）。"""
    env = os.environ if env is None else env
    raw = env.get("GIT_CONFIG_COUNT", "0")
    if not raw.isdigit():
        return
    count = int(raw)
    if any(env.get(f"GIT_CONFIG_KEY_{i}", "").lower() == "core.quotepath" and env.get(f"GIT_CONFIG_VALUE_{i}") == "false"
           for i in range(count)):
        return
    env[f"GIT_CONFIG_KEY_{count}"] = "core.quotePath"
    env[f"GIT_CONFIG_VALUE_{count}"] = "false"
    env["GIT_CONFIG_COUNT"] = str(count + 1)


def _git_path_list(*args: str) -> tuple[list[str] | None, str]:
    """`git ls-files`・`git diff --name-only`等の出力を、パスの一覧にする。gitが失敗したら（None, gitのエラーの文）。
    -z（NUL区切り）で読む：日本語のファイル名は、gitの既定（core.quotepath=true）では"\\345\\215..."の形にエスケープされ、
    パスとの照合が常に失敗するため。判定に使う読み方は、起動時の設定（_unquote_paths_for_children）に頼らない。"""
    r = _git_out(args[0], "-z", *args[1:])      # -zは、`--`（パスの指定）より前に置く
    if r.returncode != 0:
        return None, (r.stderr or "").strip()
    return [p for p in r.stdout.split("\0") if p], ""


def _git_paths_checked(*args: str) -> list[str]:
    """`_git_path_list` と同じ。gitが失敗したら GitReadError（空の一覧を「無い」として読まない）。"""
    paths, error = _git_path_list(*args)
    if paths is None:
        raise GitReadError(f"git {' '.join(args)} が失敗しました：{error[:300]}")
    return paths


def _tracked_files(patterns: list[str]) -> list[str]:
    return _git_paths_checked("ls-files", "--", *patterns)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # 判定できないとき（tasklistが動かない・失敗）は、「動いている」とみなす。止まっているとみなして戻すと、実行中のWorkerにテストが見える
        try:
            proc = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return True
        if proc.returncode != 0:
            return True
        return re.search(rf"\b{pid}\b", proc.stdout) is not None
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _run_tree(cmd: list[str], *, cwd, env: dict[str, str] | None = None, input_text: str | None = None,
              timeout: float | None = None, on_start=None) -> subprocess.CompletedProcess:
    """外部のコマンドを実行し、終わりを待つ（subprocess.run と同じ結果を返す）。時間切れ（subprocess.TimeoutExpired）・
    中断（Ctrl+C 等）のときは、コマンドが起動した子のプロセスまで止めてから、例外をそのまま通す。
    subprocess.run の時間の上限は、Windowsでは直接の子しか止めず、その子（Bash・テスト・node 等）が作業ツリーに書き続ける。
    コマンドは別のプロセスグループで起動する（端末の Ctrl+C はこちらだけが受け、止め方をここに揃える）。
    on_start は、起動の直後に、起動したプロセスのpidを渡して呼ぶ（止まったかを後で見分けるため、呼ぶ側が記録する）。"""
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace", **group,
    )
    try:
        if on_start is not None:
            on_start(proc.pid)
        if input_text is not None:
            # 入力は別のスレッドで書く。Windowsの communicate は、時間を測る前に入力を書き切ろうとし、
            # 相手が読まずに固まると、管（パイプ）の容量を超えたところで、時間の上限に関係なく止まる。
            # 管は communicate から外す（入力が無くても閉じようとし、書きかけのスレッドを待って止まるため）
            stdin, proc.stdin = proc.stdin, None
            threading.Thread(target=_write_and_close, args=(stdin, input_text), daemon=True).start()
        stdout, stderr = _communicate_interruptibly(proc, timeout)
    except BaseException:
        _kill_tree(proc)
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


_POLL_SEC = 0.5


def _communicate_interruptibly(proc: subprocess.Popen, timeout: float | None) -> tuple[str, str]:
    """communicate を短い間隔で区切って繰り返す。Windowsの communicate は、出力を読むスレッドの終わりを待つ間、
    端末の Ctrl+C を受け取らない（KeyboardInterrupt が、待ちが終わるまで、上限の時間いっぱい起きない）。
    区切るごとに Python に戻るため、Ctrl+C がその場で KeyboardInterrupt になる。"""
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        step = _POLL_SEC if deadline is None else max(0.0, min(_POLL_SEC, deadline - time.monotonic()))
        try:
            return proc.communicate(timeout=step)
        except subprocess.TimeoutExpired:
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(proc.args, timeout) from None


def _write_and_close(stream, text: str) -> None:
    try:
        stream.write(text)
        stream.close()
    except (OSError, ValueError):
        pass                     # 相手が止まった・止めた（管が閉じた）。出力と終了コードで分かる


def _kill_tree(proc: subprocess.Popen) -> None:
    """プロセスと、それが起動した子のプロセスをすべて止める。止めた後、出力の読み取りを終わらせる。"""
    if not isinstance(proc.pid, int) or proc.pid <= 0:
        pass                     # 番号が正でなければ、まとめて止めない（POSIXの -1 は、全プロセスを指す）
    elif os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()              # taskkill が使えなかったときの、最低限の停止
    except OSError:
        pass
    try:
        proc.communicate(timeout=30)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        pass


def _current_head() -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace",
    )
    return result.stdout.strip() or None


def executor_name(root: Path | None = None) -> str:
    """実行する人の名前（環境変数 TELEMETRY_USER_NAME、無ければ `git config user.name`）。取れなければ空文字。
    台帳の実行の記録（`executor`）と、開発の記録の送信（tools/ の送信の道具のイベントの `user_name`）が、この関数で取る
    （取り方を2か所に書かない。送信の道具がこの関数を使い、台帳のコードは送信の道具を使わない向き）。root は、gitを呼ぶ作業コピー（省くとこのリポジトリ）。"""
    name = os.environ.get("TELEMETRY_USER_NAME")
    if name:
        return name
    try:
        r = subprocess.run(["git", "config", "user.name"], cwd=root or REPO_ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def executor_fields() -> dict[str, str]:
    """実行の記録に足す実行者の項目。名前が取れないときは足さない（空の値を事実として残さない）。"""
    name = executor_name()
    return {"executor": name} if name else {}


def _git_text(*args: str) -> tuple[int, str]:
    r = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace")
    return r.returncode, r.stdout


def _commit_exists(rev: str) -> bool:
    return _git_text("cat-file", "-e", f"{rev}^{{commit}}")[0] == 0


def _task_branch_exists(task_id: str) -> bool:
    return _git_text("rev-parse", "--verify", "--quiet", f"refs/heads/feature/{task_id}")[0] == 0


def _task_branch_head(task_id: str) -> str | None:
    """Taskの枝（feature/<Task ID>）の先頭のコミット（完全な形）。枝が無い・gitの作業ツリーでないときはNone。"""
    rc, out = _git_text("rev-parse", "--verify", "--quiet", f"refs/heads/feature/{task_id}")
    return out.strip() or None if rc == 0 else None


def _task_branch_problem(task_id: str) -> str | None:
    """Taskの枝（feature/<Task ID>）があるのに、今のブランチがそれでないとき、止める理由を返す（問題なしはNone）。
    別のブランチ（master等）で実行すると、Taskの実装・テストが作業ツリーに無く、検査が誤って failed や食い違いになる。
    枝が無い（まだ run していない・枝を作らない運用）、またはgitの作業ツリーでないときは、確認の対象外（Noneを返す）。
    枝の有無・今のブランチをgitから読めないときは、「問題なし」とせず、読めなかったことを理由にして止める。"""
    inside, out = _git_text("rev-parse", "--is-inside-work-tree")
    if inside != 0 or out.strip() != "true":
        return None
    branch = f"feature/{task_id}"
    rc, _ = _git_text("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if rc == 1:
        return None
    if rc != 0:
        return f"枝 {branch} の有無を確かめられません（git rev-parse の終了コード{rc}）"
    rc, current = _git_text("branch", "--show-current")
    if rc != 0:
        return f"今のブランチを確かめられません（git branch の終了コード{rc}）"
    current = current.strip()
    if current == branch:
        return None
    return (f"今のブランチは {current or '（detached HEAD）'} です。Task {task_id} の枝 {branch} で実行してください"
            f"（別のブランチで実行すると、Taskの実装・テストが無く、誤って failed や食い違いになります）: git checkout {branch}")


def _run_branch_problem(declared: str | None) -> str | None:
    """run を始めてよいブランチか。問題があれば、止める理由を返す（問題なしはNone）。
    run は、今のブランチを「実行を始めたブランチ（主ブランチ）」として実行記録に残し、validate が、Taskの枝との分岐点を差分検査の
    基準にする。Taskの枝の上で始めると、記録が枝自身になり、基準が取れない（「変更ファイルがありません」で誤って不合格になる）。
    declared（project_scope.yaml の integration_branch）があれば、今のブランチがそれであることを求める。無い案件は、Taskの枝
    （feature/*）の上でだけ止める（宣言を勧める）。gitの作業ツリーでないときは対象外。今のブランチを読めない・detached HEAD は、
    主ブランチを決められないので止める（「問題なし」にしない）。"""
    inside, out = _git_text("rev-parse", "--is-inside-work-tree")
    if inside != 0 or out.strip() != "true":
        return None
    rc, current = _git_text("branch", "--show-current")
    if rc != 0:
        return f"今のブランチを確かめられません（git branch の終了コード{rc}）"
    current = current.strip()
    if not current:
        return ("今は detached HEAD です。実行を始めたブランチ（主ブランチ）を記録できないため、始めません"
                + (f"（git switch {declared}）" if declared else ""))
    if declared:
        if current == declared:
            return None
        return (f"今のブランチは {current} です。run は、宣言された主ブランチ {declared}（project_scope.yaml の integration_branch）から"
                f"始めます（Taskの枝は run が作って切り替えます）: git switch {declared}")
    if current.startswith("feature/"):
        return (f"今のブランチは Task の枝 {current} です。Taskの枝の上で始めると、実行記録の base_branch が枝自身になり、"
                "validate の差分の基準が取れません。主ブランチへ移ってから実行してください。"
                "主ブランチは project_scope.yaml の integration_branch に宣言できます")
    return None
