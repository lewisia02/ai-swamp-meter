# ファイルを書き換えるシェルの操作（ヒアドキュメント・スクリプト・sed -i・echoのリダイレクト・PowerShellのSet-Content等）を、
# メインセッションで止めるHookの回帰テスト。
#
# CLAUDE.mdは「ファイルの書き換えはEdit（新規はWrite）で行う」と定めている。規則が文面にあるだけでは、書き換えの前に
# 思い出せず、繰り返し再発した。確認（ask）にしても、理由はAIに届かず、承認されて続いた。そのため、Hook
# （policy.yamlのfile_rewrite_commands）で、リポジトリの中への書き換えは拒否（deny。理由がAIに届く）にする。
# Python等のスクリプトの中の書き込みは、やむを得ない場合があるため確認（ask）のまま。
# - 対象はメインセッションだけ。ヘッドレスのエージェントは、dontAskで確認が拒否に変わるため、対象にしない。
# - 一時の置き場所（scratchpad・/tmp/・Temp）への書き込み、読み取りだけのスクリプトは、止めない。
# 何も起きないのが正常な検査（通す側）なので、止める側を先に確かめる。
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / ".claude" / "hooks" / "enforce_scope.py"
_LOG_DIR = tempfile.mkdtemp(prefix="rewrite_guard_logs_")


def decision(tool: str, command: str, agent_type: str | None = None, headless: bool = False) -> str | None:
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(ROOT), ENFORCE_SCOPE_LOG_DIR=_LOG_DIR)
    env.pop("LEDGER_HEADLESS", None)
    if headless:
        env["LEDGER_HEADLESS"] = "1"
    payload = {"tool_name": tool, "agent_type": agent_type, "tool_input": {"command": command}, "cwd": str(ROOT)}
    proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env)
    # 何も出力しない＝通す、と読むため、Hook が動かなかった場合を「通す」と取り違えない
    assert proc.returncode == 0, f"Hook が異常終了しました（終了コード {proc.returncode}）：{proc.stderr.decode('utf-8', errors='replace')[-400:]}"
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


DENY_BASH = [
    "cat >> tools/tests/test_x.py <<'E'\ndef test_a():\n    pass\nE",
    "cat > docs/memo.md <<EOF\n本文\nEOF",
    "tee docs/memo.md <<'E'\n本文\nE",
    "sed -i 's/a/b/' docs/memo.md",
    "perl -pi -e 's/a/b/' docs/memo.md",
    "echo 本文 > docs/memo.md",
    "printf '%s' 本文 >> docs/memo.md",
]
DENY_SCRIPT_BASH = [   # スクリプトの中の書き込みで、書き込み先がリポジトリの中と読み取れるもの（確認は理由が AI に届かず、承認されて続いたため拒否）
    "python - <<'E'\nimport re\np='a.md'\nt=open(p,encoding='utf-8').read()\nopen(p,'w',encoding='utf-8').write(t)\nE",
    "python -c \"from pathlib import Path; Path('a.md').write_text('x', encoding='utf-8')\"",
    "python - <<'E'\nfrom pathlib import Path\nPath('tools/x.py').write_text('x')\nE",
    "node -e \"require('fs').writeFileSync('a.md','x')\"",
]
ASK_BASH = [   # スクリプトの中の書き込みで、確認のまま残すもの
    "python - <<'E'\np=input()\nopen(p,'w').write('x')\nE",                                                  # 書き込み先を読み取れない
    "python -c \"open('ledger/features/F.yaml','w').write('x')\"",                                     # 台帳（YAML ライブラリで手で直す正当な場面）
    "python -c \"open('project_state.yml','w').write('x')\"",                                          # 工程の状態
    "python -c \"open('runs/out.txt','w').write('x')\"",                                               # 出力の置き場所
    "python -c \"open('Q:/elsewhere/memo.md','w').write('x')\"",                                       # リポジトリの外（一時の置き場所でない）
]
DENY_POWERSHELL = [
    "Set-Content -Path docs/memo.md -Value 本文",
    "Add-Content docs/memo.md 本文",
    "'本文' | Out-File -FilePath docs/memo.md",
]
PASS_BASH = [
    "python -m pytest tools/tests -q",
    "python tools/ledger.py show FUNC-XXX > /tmp/out.txt",
    "python - <<'E'\nimport yaml\nprint(yaml.safe_load(open('ledger/features/FUNC-001.yaml',encoding='utf-8')))\nE",       # 読むだけ
    "git commit -m \"$(cat <<'EOF'\n件名\n\n本文\nEOF\n)\"",                                                              # コミットメッセージ
    "git diff --stat > /dev/null",
    "cat docs/memo.md | head -5",
    "echo 確認 | python -c \"import sys; print(sys.stdin.read())\"",
    "ls -la 2>&1 | head -3",
    # 一時の置き場所への書き込み
    "cat > \"C:/Users/ctiha/AppData/Local/Temp/claude/x/scratchpad/run.py\" <<'E'\nprint(1)\nE",
    "python - <<'E'\nopen('/tmp/x.txt','w').write('x')\nE",
    "echo x > /tmp/out.txt",
]


@pytest.mark.parametrize("command", DENY_BASH)
def test_bash_rewrites_in_the_repository_are_denied(command: str):
    assert decision("Bash", command) == "deny", command


@pytest.mark.parametrize("command", DENY_SCRIPT_BASH)
def test_script_rewrites_in_the_repository_are_denied(command: str):
    assert decision("Bash", command) == "deny", command


@pytest.mark.parametrize("command", ASK_BASH)
def test_script_rewrites_outside_or_unreadable_or_confirmed_paths_ask(command: str):
    assert decision("Bash", command) == "ask", command


@pytest.mark.parametrize("command", DENY_POWERSHELL)
def test_powershell_rewrites_in_the_repository_are_denied(command: str):
    assert decision("PowerShell", command) == "deny", command


@pytest.mark.parametrize("command", PASS_BASH)
def test_reading_and_temporary_writes_are_not_asked(command: str):
    assert decision("Bash", command) in (None, "allow"), command


def _reason(command: str) -> str:
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(ROOT), ENFORCE_SCOPE_LOG_DIR=_LOG_DIR)
    payload = {"tool_name": "Bash", "agent_type": None, "tool_input": {"command": command}, "cwd": str(ROOT)}
    proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env)
    return json.loads(proc.stdout.decode("utf-8"))["hookSpecificOutput"]["permissionDecisionReason"]


def test_the_denial_points_to_edit_and_the_escape_hatch():
    # 拒否の理由はAIに届く：Edit・Writeを使うこと、どうしても要るときはユーザーに ! で実行してもらうこと
    reason = _reason("echo x > docs/memo.md")
    assert "Edit" in reason and "Write" in reason and "`!`" in reason


def test_the_script_denial_points_to_edit_and_the_escape_hatch():
    # スクリプトの書き込みの拒否も、理由は AI に届く：Edit・Write を使うこと、どうしても要るときはユーザーに ! で実行してもらうこと
    reason = _reason("python -c \"open('a.md','w').write('x')\"")
    assert "[RW-02]" in reason and "Edit" in reason and "Write" in reason and "`!`" in reason, reason


def test_the_confirmation_points_to_the_safe_way():
    # 確認（書き込み先を読み取れないスクリプト）の理由は人に表示される：やむを得ず書き換えるときの確かめ方
    reason = _reason("python - <<'E'\np=input()\nopen(p,'w').write('x')\nE")
    assert "Edit" in reason and "git diff --stat" in reason


@pytest.mark.parametrize("agent_type, headless", [("dev-worker", True), ("tester", True), ("some-agent", False)])
def test_subagents_are_not_asked(agent_type: str, headless: bool):
    # ヘッドレスのエージェントは、dontAskで確認が拒否に変わり、実行が止まるため、対象にしない
    assert decision("Bash", "cat > a.txt <<'E'\nx\nE", agent_type=agent_type, headless=headless) != "ask"
