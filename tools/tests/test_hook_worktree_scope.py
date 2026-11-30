# 同じリポジトリの作業ツリー（git worktree）を、Hook の「リポジトリの中」に数える。
#
# 本体の作業ツリーだけを「中」にしていたため、CLAUDE.md が「別のセッションがいるときは worktree で書く」と定める worktree の中では、
# シェルでの書き換えの拒否（RW-01・03・04・05）が確認に格下げされ、確認は理由が AI に届かないので承認されて続いた。
# 一時フォルダに git のリポジトリと worktree を作り、Hook 一式を本体へ複写して判定させる（実ワークスペースの worktree の配置に依らない）。
# 止める側（必ず反応する入力）を先に並べる（CLAUDE.md）。
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

REAL_ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = pathlib.Path(os.environ.get("HOOK_RULES_SOURCE_DIR") or REAL_ROOT / ".claude" / "hooks")
SCOPE = "product_code_paths: []\ntest_code_paths: []\n"    # 案件の project_scope.yaml はコピー単位に無いので、実物に依らない


def _git(cwd: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture(scope="module")
def repos(tmp_path_factory):
    base = tmp_path_factory.mktemp("hook_worktree")
    main = base / "main"
    (main / "docs").mkdir(parents=True)
    (main / "docs" / "a.md").write_text("x\n", encoding="utf-8")
    shutil.copytree(SOURCE, main / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__"))
    (main / "project_scope.yaml").write_text(SCOPE, encoding="utf-8")
    _git(main, "init", "-q")
    _git(main, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", "-A")
    _git(main, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", "init")
    wt = base / "wt_a"
    _git(main, "worktree", "add", "-q", "-b", "a", str(wt))
    other = base / "wt_b"
    _git(main, "worktree", "add", "-q", "-b", "b", str(other))
    # 指す先が無い登録（別の端末から移した・手で消した。prunable）。一時の置き場所でない場所を指させる
    stale = main / ".git" / "worktrees" / "gone"
    stale.mkdir(parents=True)
    (stale / "gitdir").write_text("Q:/no_such_drive/wt_gone/.git\n", encoding="utf-8")
    return {"main": main, "wt": wt, "other": other}


def judge(root: pathlib.Path, tool: str, command: str, logs: pathlib.Path) -> tuple[str | None, str]:
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), ENFORCE_SCOPE_LOG_DIR=str(logs))
    for key in ("LEDGER_HEADLESS", "LEDGER_TASK_ID", "LEDGER_BLIND_WORKER"):
        env.pop(key, None)
    payload = {"tool_name": tool, "agent_type": None, "tool_input": {"command": command}, "cwd": str(root)}
    proc = subprocess.run([sys.executable, str(root / ".claude" / "hooks" / "enforce_scope.py")],
                          input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")[-400:]
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    if not out:
        return None, ""
    spec = json.loads(out)["hookSpecificOutput"]
    return spec["permissionDecision"], spec.get("permissionDecisionReason", "")


def _posix(p: pathlib.Path) -> str:
    """Git Bash の形（/c/…）。"""
    s = p.as_posix()
    return f"/{s[0].lower()}{s[2:]}" if len(s) > 1 and s[1] == ":" else s


# (セッションの作業ツリー, ツール, コマンドの雛形, 期待, 理由に出る規則)。{wt}・{main}・{other} は各作業ツリー、{wt_posix} は Git Bash の形
CASES = [
    # 本体のセッションから、worktree の中への書き換え：拒否（今までは確認だった）
    ("main", "Bash", "sed -i s/a/b/ {wt}/docs/a.md", "deny", "RW-03"),
    ("main", "Bash", "cat > {wt}/docs/a.md <<'E'\nx\nE", "deny", "RW-01"),
    ("main", "Bash", "echo x > {wt}/docs/a.md", "deny", "RW-04"),
    ("main", "Bash", "cd {wt} && sed -i s/a/b/ docs/a.md", "deny", "RW-03"),
    ("main", "Bash", "sed -i s/a/b/ {wt_posix}/docs/a.md", "deny", "RW-03"),
    ("main", "PowerShell", "Set-Content -Path {wt}\\docs\\a.md -Value x", "deny", "RW-05"),
    ("main", "Bash", "cd {wt} && python -c \"open('docs/a.md','w').write('x')\"", "deny", "RW-02"),   # スクリプトの書き込み（P2）
    ("main", "Bash", "cd {wt} && python -c \"open('ledger/a.yaml','w').write('x')\"", "ask", "LED-01"),
    # worktree のセッションから、本体・ほかの worktree への書き換え：拒否
    ("wt", "Bash", "sed -i s/a/b/ {main}/docs/a.md", "deny", "RW-03"),
    ("wt", "Bash", "sed -i s/a/b/ {other}/docs/a.md", "deny", "RW-03"),
    ("wt", "Bash", "sed -i s/a/b/ docs/a.md", "deny", "RW-03"),
    # worktree の中の台帳・出力の置き場所：今までの本体と同じく確認（台帳の理由）
    ("main", "Bash", "echo x > {wt}/ledger/features/F.yaml", "ask", "LED-01"),
    ("main", "Bash", "echo x > {wt}/runs/out.txt", "ask", "RW-04"),
    # 指す先が無い登録（prunable）は数えない：リポジトリの外として確認（今までどおり）
    ("main", "Bash", "sed -i s/a/b/ Q:/no_such_drive/wt_gone/docs/a.md", "ask", "RW-03"),
    # 通す：一時の置き場所・読み取り
    ("main", "Bash", "cat {wt}/docs/a.md", "pass", ""),
    ("main", "Bash", "git -C {wt} status --short", "pass", ""),
]


@pytest.mark.parametrize("session, tool, template, expected, rule", CASES,
                         ids=[f"{c[0]}:{c[3]}:{i}" for i, c in enumerate(CASES)])
def test_worktrees_of_the_same_repository_count_as_inside(repos, tmp_path, session, tool, template, expected, rule):
    paths = {k: (str(v).replace("/", "\\") if tool == "PowerShell" else v.as_posix()) for k, v in repos.items()}
    command = template.format(main=paths["main"], wt=paths["wt"], other=paths["other"], wt_posix=_posix(repos["wt"]))
    decision, reason = judge(repos[session], tool, command, tmp_path)
    if expected == "pass":
        assert decision in (None, "allow"), f"{command!r} -> {decision}（{reason}）"
    else:
        assert decision == expected, f"{command!r} -> {decision}（{reason}）"
        assert f"[{rule}]" in reason, reason


def test_a_directory_that_is_not_a_repository_keeps_the_old_judgement(tmp_path):
    # .git が無い（読めない）ときは、ほかの作業ツリーを数えず、今までどおりリポジトリの外として確認にする（誤りの向きは今と同じ）
    root = tmp_path / "plain"
    shutil.copytree(SOURCE, root / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "project_scope.yaml").write_text(SCOPE, encoding="utf-8")
    decision, reason = judge(root, "Bash", "sed -i s/a/b/ Q:/elsewhere/docs/a.md", tmp_path)
    assert decision == "ask" and "[RW-03]" in reason, (decision, reason)
