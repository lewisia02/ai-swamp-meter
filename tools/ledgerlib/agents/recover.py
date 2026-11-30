"""途中で止まった run（ledger.py の強制終了・端末の終了）を、もう一度実行できる状態に戻す（recover）。

戻すのは台帳だけ：実行記録を failed・試行に数えない（人が止めた中断で、Workerの誤りではない）にし、Taskを ready にする。
作業ツリー（Taskのブランチ・Workerの未コミットの変更・コミット）には触らず、表示して、捨てる・使うの次の操作を知らせる。
"""
from __future__ import annotations

import argparse
import sys

from ledgerlib.domain.feature import _set_task_status
from ledgerlib.domain.run_marker import _alive_pids, _clear_run_marker, _run_marker
from ledgerlib.gitops import _git_out
from ledgerlib.store import _all_entities, entity_path, load_entity, now_iso, save_yaml

RECOVERED_REASON = "人が止めた中断（ledger.py のプロセスが途中で止まった。recover で戻した）"


def cmd_recover(args: argparse.Namespace) -> int:
    task_id = args.task_id
    task = load_entity("task", task_id)
    if task is None:
        print(f"エラー: Task {task_id} がLedgerに存在しません", file=sys.stderr)
        return 1
    if task.get("status") != "running":
        print(f"エラー: Task {task_id} はstatus={task.get('status')}です。recover は running のまま残った Task だけを戻します",
              file=sys.stderr)
        return 1
    running = sorted((e for e in _all_entities("execution")
                      if e.get("task_id") == task_id and e.get("status") == "running"),
                     key=lambda e: e.get("attempt") or 0)
    execution = running[-1] if running else None
    marker = _run_marker()
    own_marker = bool(marker and execution and marker["execution_id"] == execution.get("execution_id"))

    if own_marker:
        alive = _alive_pids(marker)
        if alive and not args.force:
            pids = ", ".join(map(str, alive))
            print(f"エラー: {execution['execution_id']} のプロセスがまだ動いています（pid {pids}）。実行中の run は戻しません。"
                  f"止めるなら、その端末で Ctrl+C を押すか、`taskkill /T /F /PID <pid>`（POSIXは kill）で止めてから、もう一度実行してください。"
                  "そのpidが、別のプロセスに使い回されていると確かめた場合だけ、--force で戻せます", file=sys.stderr)
            return 1
    elif not args.force:
        print(f"エラー: Task {task_id} の実行中の目印がこの端末にありません。別の端末で実行中か、目印を書く前の版で止まった可能性があり、"
              "この端末からは止まったかを判定できません。どこでも動いていないことを確かめてから、--force を付けて実行してください",
              file=sys.stderr)
        return 1

    if execution is not None:
        execution.update({"status": "failed", "finished_at": now_iso(),
                          "excluded_from_attempts": True, "excluded_reason": RECOVERED_REASON})
        save_yaml(entity_path("execution", execution["execution_id"]), execution)
    _set_task_status(task, "ready")
    if own_marker:
        _clear_run_marker()

    exec_label = execution["execution_id"] if execution else "（running の実行記録なし）"
    print(f"{exec_label}: 実行記録を failed（試行に数えない）にし、Task {task_id} を ready に戻しました")
    _show_work_tree(task_id, execution)
    return 0


def _git_lines(*args: str) -> list[str] | None:
    """git の出力の行（空行を除く）。失敗したら None（空の一覧と区別する）。"""
    r = _git_out(*args)
    if r.returncode != 0:
        return None
    return [line for line in r.stdout.rstrip().splitlines() if line.strip()]


def _show_work_tree(task_id: str, execution: dict | None) -> None:
    """作業ツリーには触らず、残っているもの（ブランチ・未コミットの変更・新しいコミット）と、次の操作を知らせる。"""
    branch = f"feature/{task_id}"
    base_revision = (execution or {}).get("base_revision")
    base_branch = (execution or {}).get("base_branch") or "<主ブランチ>"
    # 台帳はもう書き換えたので、git で読めなくても止めない。読めなかったことを表示する（「なし」と見せない）
    current = _git_lines("rev-parse", "--abbrev-ref", "HEAD")
    # 台帳（ledger/）の変更は、いま recover が書いたもの。Workerの変更と分けて示し、捨てる操作に巻き込まない
    changes = _git_lines("status", "--porcelain", "--", ".", ":(exclude)ledger")
    commits = _git_lines("log", "--oneline", f"{base_revision}..{branch}") if base_revision else []

    print("")
    print("作業ツリーには触っていません。残っているもの：")
    current_label = "（git で読めません）" if current is None else (current[0] if current else "-")
    print(f"  いまのブランチ：{current_label}（実行を始めたブランチ：{base_branch}、実装前のコミット：{base_revision or '-'}）")
    if changes is None:
        print("  未コミットの変更（台帳 ledger/ を除く）：git status が失敗したため、読めません。`git status` で確かめてください")
    elif changes:
        print(f"  未コミットの変更（台帳 ledger/ を除く。Workerが書いたもの）：{len(changes)}件")
        for line in changes[:20]:
            print(f"    {line}")
        if len(changes) > 20:
            print("    …")
    else:
        print("  未コミットの変更（台帳 ledger/ を除く）：なし")
    if commits is None:
        print(f"  {branch} の新しいコミット：git log が失敗したため、読めません。`git log {base_revision}..{branch}` で確かめてください")
    elif commits:
        print(f"  {branch} の新しいコミット（{base_revision} より後）：{len(commits)}件")
        for line in commits[:20]:
            print(f"    {line}")
    else:
        print(f"  {branch} の新しいコミット：なし")
    print("")
    print("次の操作（どちらかを選ぶ。台帳 ledger/ の変更は、どちらでも消さずに、主ブランチでコミットする）：")
    discard = _discard_steps(task_id, execution, branch, base_branch, changes, commits)
    adopt = [f"{branch} の上で、Workerの変更（ledger/ を除く）をコミットする",
             f"`git switch {base_branch}` で戻り、台帳の変更をコミットする",
             f"{branch} を {base_branch} の上に載せ直す：`git switch {branch}` → `git rebase {base_branch}` → `git switch {base_branch}`",
             f"`python tools/ledger.py run {task_id}` で続きを実行する",
             f"`python tools/ledger.py validate {task_id} <報告> --base-revision {base_revision or '<実装前のコミット>'}`"
             "（差分の基準を実装前のコミットにして、使った変更も検査に含める）"]
    for title, steps in (("捨てる", discard), ("使う", adopt)):
        print(f"  {title}：")
        for i, step in enumerate(steps, 1):
            print(f"    {i}. {step}")


def _discard_steps(task_id: str, execution: dict | None, branch: str, base_branch: str,
                   changes: list[str] | None, commits: list[str] | None) -> list[str]:
    """「捨てる」の手順。git stash を使わない（同じ作業ツリーの別のセッションの変更まで動かすため。Hook も git stash を止める）。
    Workerの変更とコミットは、退避用の枝にコミットして残す（消すのは、人が確かめてから）。次の run は Task の枝を再利用するので
    （runner.py）、Task の枝は消して、主ブランチの先頭から作り直させる（残すと、台帳のコミットで進んだ主ブランチを含まず、run が止まる）。
    読めなかったもの（None）は、有るものとして扱う（「無い」として退避を飛ばさない）。"""
    keep = f"recover/{(execution or {}).get('execution_id') or task_id}"
    has_changes = changes is None or bool(changes)
    has_commits = commits is None or bool(commits)
    steps = []
    if has_changes or has_commits:
        moves = [f"`git switch -c {keep}`"]
        if has_changes:
            moves += ["`git add -A -- . \":(exclude)ledger\"`", f"`git commit -m \"{task_id}: recover で退避した Worker の変更\"`"]
        steps.append(f"Workerの変更とコミットを、退避用の枝 {keep} に残す（台帳 ledger/ は含めない）：" + " → ".join(moves))
    steps.append(f"`git switch {base_branch}` で戻り、台帳の変更をコミットする：`git add -- ledger` → "
                 f"`git commit -m \"{task_id}: recover の記録\"`")
    # 枝の有無：終了コード1だけが「無い」。それ以外の失敗は、有るものとして案内する（読めないのを「無い」としない）
    if _git_out("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode != 1:
        if has_commits:
            steps.append(f"Task の枝を消す（コミットは {keep} に残っている）：`git branch -D {branch}`")
        else:
            steps.append(f"Task の枝を消す（新しいコミットは無い）：`git branch -d {branch}`")
    steps.append(f"もう一度 `python tools/ledger.py run {task_id}`（Task の枝を、主ブランチの先頭から作り直す）")
    if has_changes or has_commits:
        steps.append(f"退避用の枝が要らないと確かめたら：`git branch -D {keep}`")
    return steps
