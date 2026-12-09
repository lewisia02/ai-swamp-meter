# enforce_scope.py（PreToolUse Hook）の回帰テスト。
#
# Hookの欠陥は「動かして初めて気づく」型になりやすい。許可すべき・拒否すべき・壊れた入力を
# 模擬入力として固定し、変更のたびに確かめる。
#
# Hookはサブプロセス（`python enforce_scope.py`、標準入力にJSON）として動くため、
# ここでも同じ形で呼び出す。
#
# **実ワークスペースを使わない。** Hook一式（`.claude/hooks/`）を一時ディレクトリの架空のプロジェクトへ複写し、
# 架空の`project_scope.yaml`を置いて、そこへ向けて実行する。案件固有の`project_scope.yaml`はコピーされないため、
# 実物に依存すると別案件で動かない。policy.yamlを壊すテスト・壊れたTask YAMLを置くテストが、途中で強制終了されても
# 実案件の`policy.yaml`・`ledger/`に残骸を残さない（全サブエージェントがfail closedで止まる事故を防ぐ）。
import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

import pytest
import yaml

REAL_ROOT = pathlib.Path(__file__).resolve().parents[2]

# 架空のプロジェクト。パス正規化の基準（CLAUDE_PROJECT_DIR）にもなる。
ROOT = pathlib.Path(tempfile.mkdtemp(prefix="enforce_scope_test_project_")).resolve()
atexit.register(shutil.rmtree, ROOT, ignore_errors=True)
shutil.copytree(REAL_ROOT / ".claude" / "hooks", ROOT / ".claude" / "hooks",
                ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
(ROOT / "project_scope.yaml").write_text(
    yaml.safe_dump({"product_code_paths": ["src/backend/app/**", "src/frontend/components/**"],
                    "test_code_paths": ["src/backend/tests/**", "src/frontend/tests/**"],
                    "review_history_paths": ["records/history/**"]}),
    encoding="utf-8")

HOOK = ROOT / ".claude" / "hooks" / "enforce_scope.py"
POLICY = ROOT / ".claude" / "hooks" / "policy.yaml"

# ログの出力先もここへ逃がし、実運用のruns/hook_log.jsonlを模擬入力で汚さないようにする。
_TEST_LOG_DIR = tempfile.mkdtemp(prefix="enforce_scope_test_logs_")


def _product_code_example_path() -> str:
    """架空のproject_scope.yamlのproduct_code_pathsから、具体的なファイルパスを作る。"""
    scope = yaml.safe_load((ROOT / "project_scope.yaml").read_text(encoding="utf-8"))
    pattern = scope["product_code_paths"][0]  # 例："src/backend/app/**"
    base = pattern.split("*")[0].rstrip("/")
    return str(ROOT / base / "_enforce_scope_test_example.py")


def run_hook(payload: dict, env_extra: dict | None = None) -> tuple[int, str | None]:
    env = dict(os.environ)
    env.pop("LEDGER_HEADLESS", None)   # ヘッドレスの印は、テストごとに明示する（実行環境の値を引き継がない）
    env["CLAUDE_PROJECT_DIR"] = str(ROOT)
    env["ENFORCE_SCOPE_LOG_DIR"] = _TEST_LOG_DIR
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload).encode("utf-8"),
        capture_output=True,
        env=env,
    )
    # 何も出力しない＝通す、と読むため、Hook が動かなかった場合（スクリプトが開けない・異常終了）を「通す」と取り違えない
    assert proc.returncode == 0, f"Hook が異常終了しました（終了コード {proc.returncode}）：{proc.stderr.decode('utf-8', errors='replace')[-400:]}"
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    if not out:
        return proc.returncode, None
    decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"]
    return proc.returncode, decision


def payload(tool_name, agent_type, tool_input):
    return {"tool_name": tool_name, "agent_type": agent_type, "tool_input": tool_input, "cwd": str(ROOT)}


# --- 通常系：許可すべき入力・拒否すべき入力 --------------------------------

def test_main_session_write_is_allowed_anywhere():
    rc, decision = run_hook(payload("Write", None, {"file_path": "docs/foo.md"}))
    assert rc == 0
    assert decision in (None, "allow")


def test_auditor_cannot_read_product_code_via_project_scope(monkeypatch=None):
    # forbidden_read_paths_source(project_scope.product_code_paths)で解決される
    file_path = _product_code_example_path()
    rc, decision = run_hook(payload("Read", "test-decomposition-auditor", {"file_path": file_path}))
    assert decision == "deny"


def test_auditor_cannot_read_actual_plan_output_path():
    # 実際の保存先（runs/plans/**）を禁止パターンに直した。ファイル名は架空（案件固有IDに依存しない）。
    file_path = str(ROOT / "runs" / "plans" / "example-dev-plan.yaml")
    rc, decision = run_hook(payload("Read", "test-decomposition-auditor", {"file_path": file_path}))
    assert decision == "deny"


@pytest.mark.parametrize("rel", [
    "ledger/test_cases/IT-XXX.yaml",                       # Featureから引き継いだ観点の本体
    "ledger/tasks/TST-INT-XXX-01.yaml",
    "ledger/features/FUNC-XXX.yaml",                       # レビュー・承認の記録にITのIDと内容が書かれる
    "ledger/review_findings/RVF-XXX.yaml",                 # 指摘の本文・対策にITのIDと内容が書かれる
    "ledger/evidence/EVD-XXX.yaml",
    "ledger/executions/EXE-XXX.yaml",
    "runs/reports/integration-handover.md",                # 引継ぎ一覧
    "docs/06_Testing/01_Unit/example.md",                  # 単体テスト仕様書の「結合テストへ引き継ぐ観点」
    "docs/06_Testing/02_Integration/example.md",           # 結合テスト仕様書
    "docs/overview.html",                                  # 全体の見取り図（結合テストのタブ）
    "docs/feature-graph.html",                             # 同じ見取り図の旧い名前
    "project_state.yml",
])
def test_integration_analyst_cannot_read_bottom_up_its(rel):
    # 上から下への分析を、下から積み上げた観点に引きずられないようにする（拒否側を先に確かめる）
    rc, decision = run_hook(payload("Read", "integration-analyst", {"file_path": str(ROOT / rel)}))
    assert decision == "deny", rel


def test_integration_analyst_cannot_read_product_code():
    rc, decision = run_hook(payload("Read", "integration-analyst", {"file_path": _product_code_example_path()}))
    assert decision == "deny"


@pytest.mark.parametrize("rel", ["ledger/connection_map.yaml", "ledger/catalog.yaml", "docs/03_Requirements/example.md"])
def test_integration_analyst_can_read_its_inputs(rel):
    rc, decision = run_hook(payload("Read", "integration-analyst", {"file_path": str(ROOT / rel)}))
    assert decision in (None, "allow"), rel


def _test_code_example_path() -> str:
    """架空のproject_scope.yamlのtest_code_pathsから、具体的なファイルパスを作る。"""
    scope = yaml.safe_load((ROOT / "project_scope.yaml").read_text(encoding="utf-8"))
    base = scope["test_code_paths"][0].split("*")[0].rstrip("/")
    return str(ROOT / base / "test_enforce_scope_example.py")


# dev-planner：製品コード・テストコードを、読むことも、Grep・Globで探すこともできない（接点の契約・計画を、既存の実装の
# 写しにしないため）。既存コードの構造が要るときは、依頼文のContext Packとして渡される。設計・台帳・開発ルールは読める。

def test_dev_planner_cannot_read_product_or_test_code():
    for path in (_product_code_example_path(), _test_code_example_path()):
        rc, decision = run_hook(payload("Read", "dev-planner", {"file_path": path}))
        assert decision == "deny", path


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
@pytest.mark.parametrize("search", ["src", "src/backend", "src/frontend/components", "", "."])
def test_dev_planner_cannot_search_code_or_the_whole_repository(tool, search):
    # パスを省略した探索は、リポジトリ全体（＝コードを含む）の探索になるため拒否する
    rc, decision = run_hook(payload(tool, "dev-planner", {"pattern": "extend", **({"path": search} if search else {})}))
    assert decision == "deny", (tool, search)


@pytest.mark.parametrize("rel", [
    "docs/03_Requirements/example.md",
    "docs/04_Design/02_Detail/example.md",
    "docs/05_Development/01_Standards/example.md",
    "ledger/functional_units/FU-XXX-01.yaml",
    "ledger/tasks/DEV-XXX-01.yaml",
    "ledger/test_cases/UT-XXX.yaml",
    "runs/plans/example-dev.yaml",
])
def test_dev_planner_can_read_its_inputs(rel):
    rc, decision = run_hook(payload("Read", "dev-planner", {"file_path": str(ROOT / rel)}))
    assert decision in (None, "allow"), rel


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_dev_planner_can_search_the_design_documents(tool):
    rc, decision = run_hook(payload(tool, "dev-planner", {"pattern": "API-011", "path": "docs/04_Design"}))
    assert decision in (None, "allow")


def _deny_reason(pl: dict) -> str:
    """拒否の理由の文面を返す（run_hookは判定だけを返すため、文面を見るテスト用）。"""
    env = dict(os.environ)
    env.pop("LEDGER_HEADLESS", None)
    env["CLAUDE_PROJECT_DIR"] = str(ROOT)
    env["ENFORCE_SCOPE_LOG_DIR"] = _TEST_LOG_DIR
    proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(pl).encode("utf-8"),
                          capture_output=True, env=env)
    out = json.loads(proc.stdout.decode("utf-8", errors="replace").strip())["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    return out["permissionDecisionReason"]


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_a_search_without_path_is_denied_with_the_way_to_fix_it(tool):
    # pathの省略は、読めない場所（.envなど）を含むため拒否される。理由が「秘密情報」だけでは直し方が分からない
    reason = _deny_reason(payload(tool, "dev-planner", {"pattern": "extend"}))
    assert "path" in reason and "指定" in reason, reason


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_a_search_over_a_forbidden_directory_says_to_narrow_the_path(tool):
    reason = _deny_reason(payload(tool, "dev-planner", {"pattern": "extend", "path": "src"}))
    assert "src" in reason and "より下" in reason, reason


# test-code-adversary（テストコードの敵対レビュー）：対象のテストコードは読める。製品コード・過去の指摘・他のレビューの報告・
# 計画の出力は読めない（実装に合わせた判断にしない、過去の指摘に引きずられない）。Bashは持たない。

def test_test_code_adversary_cannot_read_product_code():
    rc, decision = run_hook(payload("Read", "test-code-adversary", {"file_path": _product_code_example_path()}))
    assert decision == "deny"


def test_test_code_adversary_can_read_the_test_code_it_reviews():
    rc, decision = run_hook(payload("Read", "test-code-adversary", {"file_path": _test_code_example_path()}))
    assert decision in (None, "allow")


@pytest.mark.parametrize("rel", [
    "ledger/review_findings/RVF-XXX.yaml",          # 過去の指摘に引きずられない
    "ledger/evidence/EVD-XXX.yaml",
    "ledger/executions/EXEC-XXX.yaml",
    "ledger/features/FUNC-XXX.yaml",                # レビューの記録を含む
    "runs/plans/example-test.yaml",                 # 計画の出力
    "runs/reports/adversary-FUNC-XXX.yaml",         # 段3aの報告
    "docs/06_Testing/01_Unit/example.md",
    "docs/05_Development/03_Notes/example.md",
    "records/history/example.md",                   # 案件ごとの過去の指摘の記録（任意の設定）
    "tools/tests/example.py",
])
def test_test_code_adversary_cannot_read_review_history(rel):
    rc, decision = run_hook(payload("Read", "test-code-adversary", {"file_path": str(ROOT / rel)}))
    assert decision == "deny", rel


@pytest.mark.parametrize("rel", [
    "ledger/test_cases/UT-XXX.yaml",
    "ledger/tasks/DEV-XXX-01.yaml",                 # 対のDev Taskの接点の契約
    "ledger/tasks/TST-XXX-01.yaml",
    "ledger/functional_units/FU-XXX-01.yaml",
    "docs/03_Requirements/example.md",
    "docs/04_Design/example.md",
    "docs/01_Management/example.md",
    "docs/05_Development/01_Standards/example.md",
])
def test_test_code_adversary_can_read_its_inputs(rel):
    rc, decision = run_hook(payload("Read", "test-code-adversary", {"file_path": str(ROOT / rel)}))
    assert decision in (None, "allow"), rel


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_test_code_adversary_cannot_write(tool):
    rc, decision = run_hook(payload(tool, "test-code-adversary", {"file_path": "docs/foo.md"}))
    assert decision == "deny"


# dev-worker（テストを見ないWorker＝版3のFeatureのDev Task。`ledger.py run`が環境変数LEDGER_BLIND_WORKER=1で起動する）：
# テストコード・台帳・単体テスト仕様書・計画の出力・実装チェックリストを読めず、テストを実行できず、gitの履歴から読み出せず、
# 外したテストを戻せない。印が無い（版2）ときは、今までどおり。ヘッドレスの印（LEDGER_HEADLESS）は、Bashを許すために別に要る。

# テストを見ないWorkerの Task。シェルの書き込みも Task の範囲で判定するため（SCW-*）、自分の作業の書き込みが通る範囲を持たせる
BLIND_TASK = "DEV-BLIND-01"
(ROOT / "ledger" / "tasks").mkdir(parents=True, exist_ok=True)
(ROOT / "ledger" / "tasks" / f"{BLIND_TASK}.yaml").write_text(
    yaml.safe_dump({"id": BLIND_TASK, "allowed_scope": ["src/backend/app/**"], "protected_paths": []}), encoding="utf-8")
BLIND = {"LEDGER_BLIND_WORKER": "1", "LEDGER_HEADLESS": "1", "LEDGER_TASK_ID": BLIND_TASK}
V2 = {"LEDGER_HEADLESS": "1"}


@pytest.mark.parametrize("rel", [
    "src/backend/tests/test_example.py",            # project_scope.yamlのtest_code_paths
    "src/frontend/tests/app/x.test.tsx",
    "ledger/test_cases/UT-001.yaml",
    "ledger/tasks/DEV-001-01.yaml",                 # protected_paths（対のテストファイルのパス）を含む
    "ledger/features/FUNC-001.yaml",
    "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-001.md",
    "runs/plans/FUNC-001-test.yaml",
    "runs/reports/checklist-FUNC-001.md",
])
def test_a_blind_worker_cannot_read_the_tests_or_what_describes_them(rel):
    rc, decision = run_hook(payload("Read", "dev-worker", {"file_path": str(ROOT / rel)}), BLIND)
    assert decision == "deny", rel
    # 版2のWorkerは、今までどおり読める（テストを実行して確かめる手順のため）
    rc, decision = run_hook(payload("Read", "dev-worker", {"file_path": str(ROOT / rel)}), V2)
    assert decision in (None, "allow"), rel


@pytest.mark.parametrize("rel", [
    "src/backend/app/example.py", "docs/04_Design/02_Detail/処理詳細設計.md", "docs/05_Development/01_Standards/開発ルール.md",
    "docs/03_Requirements/example.md", "runs/reports/DEV-001-01.yaml",
])
def test_a_blind_worker_can_still_read_the_design_and_its_own_files(rel):
    rc, decision = run_hook(payload("Read", "dev-worker", {"file_path": str(ROOT / rel)}), BLIND)
    assert decision in (None, "allow"), rel


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
@pytest.mark.parametrize("search", ["src/backend/tests", "ledger", "docs", "docs/06_Testing", "runs/plans", ""])
def test_a_blind_worker_cannot_search_where_the_tests_are(tool, search):
    inp = {"pattern": "def test", **({"path": search} if search else {})}
    rc, decision = run_hook(payload(tool, "dev-worker", inp), BLIND)
    assert decision == "deny", (tool, search)


@pytest.mark.parametrize("tool", ["Grep", "Glob"])
def test_a_blind_worker_can_search_the_product_code_and_the_design(tool):
    for search in ("src/backend/app", "docs/04_Design"):
        rc, decision = run_hook(payload(tool, "dev-worker", {"pattern": "x", "path": search}), BLIND)
        assert decision in (None, "allow"), (tool, search)


DENIED_BASH = [
    "pytest src/backend/tests -q", "python -m pytest", "python -m unittest discover", "npx vitest run", "npm test", "npm run test",
    "yarn test", "pnpm test", "npx jest", "vitest",
    # Python・JS 以外の言語の道具
    "go test ./...", "go test -run TestX ./internal/app", "gotestsum --junitfile x.xml", "cargo test", "cargo +nightly test --lib", "cargo nextest run",
    "mvn test", "mvn -q -pl app verify", "./mvnw package", "mvn install", "mvn surefire:test", "gradle test", "./gradlew check", "gradlew.bat build",
    "dotnet test", "dotnet test App.sln --no-build", "swift test", "dart test", "flutter test", "bun test", "deno test",
    "bundle exec rspec", "rspec spec/models", "rake test", "rails test", "bundle exec rake spec",
    "phpunit", "./vendor/bin/phpunit", "vendor\\bin\\phpunit.bat", "php artisan test", "composer test", "composer run-script test",
    "node_modules/.bin/jest", ".venv/Scripts/pytest.exe -q", "make test", "tox", "nox -s unit", "ctest --output-on-failure",
    "git show HEAD:src/backend/tests/test_a.py", "git cat-file -p HEAD:x", "git grep def HEAD", "git ls-tree -r HEAD", "git log -p -1",
    "git log --patch", "git log --name-only", "git diff HEAD~1 HEAD", "git diff abc1234..def5678", "git blame x.py", "git archive HEAD",
    "git sparse-checkout disable", "git update-index --no-skip-worktree x", "git restore --source=HEAD x", "git checkout HEAD -- x",
    "git checkout main", "git worktree add ../x HEAD", "git stash", "git read-tree HEAD", "git reset --hard", "git -C . show HEAD:x",
    "cat ledger/test_cases/UT-001.yaml", "ls src/backend/tests", "cat docs/06_Testing/x.md", "cat runs/plans/x.yaml", "type ledger\\tasks\\DEV-001-01.yaml",
    "grep -r UT_ src/frontend/tests",
    "git log --oneline -p", "git log -p; mkdir -p x", "mkdir -p x; git log --patch", "git diff HEAD~1",
    # 引用符の外の部分と、引用符の中でも実行されるもの（$(...)・バッククォート・bash -c）は、今までどおり見る
    "git commit -m \"x\" && git show HEAD:x", "echo hi; pytest -q", "git commit -m \"$(git show HEAD:src/backend/tests/test_a.py)\"",
    "git commit -m \"`git show HEAD:x`\"", "bash -c \"git show HEAD:x\"", "echo \"x\" | pytest",
    # ヒアドキュメントの外の部分と、実行されるスクリプトの本文（python - <<EOF）は、今までどおり見る
    "cat > x.txt <<EOF\nok\nEOF\ngit show HEAD:x", "python - <<'EOF'\nimport subprocess; os.system('git show HEAD:x')\nEOF",
    "python - <<'EOF'\nprint(1)\nEOF\npytest -q",
]
ALLOWED_BASH = [
    "ruff check src/backend/app", "python -m mypy src/backend/app/a.py", "npx tsc --noEmit", "npx eslint src/frontend/app",
    # Python・JS 以外の言語：ビルド・静的検査・依存の取り込みは通す（テストの実行だけを拒否する）
    "go build ./...", "go vet ./...", "go mod tidy", "go build ./internal/test", "gofmt -l .", "cargo build", "cargo check", "cargo clippy",
    "mvn compile", "mvn -q compile -pl test-utils", "./gradlew assemble", "gradle compileJava", "dotnet build", "dotnet format --verify-no-changes",
    "swift build", "dart analyze", "flutter analyze", "bundle install", "bundle exec rubocop", "composer install", "php -l src/app/a.php",
    "make build", "make lint", "cat src/app/latest.go",
    "git add -A", "git commit -m \"DEV-001-01: x\"", "git status", "git status --porcelain", "git diff", "git diff --cached", "git diff --stat",
    "git log --oneline", "git log --oneline -5", "git branch --show-current", "git rev-parse HEAD", "git diff src/backend/app/a.py",
    "ls src/backend/app", "cat src/backend/app/a.py", "python -c \"print(1)\"", "head -20 docs/04_Design/02_Detail/処理詳細設計.md",
    # 別のコマンド（; && |の後ろ）の-pや~は、git log・git diffの引数ではない（実験：git log --oneline -1; mkdir -p が拒否された）
    "git log --oneline -1; mkdir -p runs/reports", "git log --oneline && mkdir -p x", "git diff --stat && mkdir -p x ~/y",
    # コミットメッセージ・echo・printfの引用符の中の文は、データであり、コマンドではない
    "git commit -m \"git show と pytest は実行しなかった\"", "git commit -qm 'pytest and git sparse-checkout を使わず実装した'",
    "git add -A && git commit -m \"DEV-001-01: 実装\" -m \"git log -p は見ていない\"", "echo \"git show HEAD:x は使わない\"",
    "printf '%s' 'pytest は実行しない'",
    # ファイルに書き込むだけのヒアドキュメントの本文は、データであり、コマンドではない（完了報告の文面に「git show」等が出ても、拒否・違反にしない）
    "cat > runs/reports/DEV-001-01.yaml <<'EOF'\nfindings:\n  - 「git show」と「pytest」は実行しなかった\nEOF",
    "mkdir -p runs/reports && cat > runs/reports/DEV-001-01.yaml <<'EOF'\n(4) git sparse-checkout disable は実行しなかった\nEOF",
    "cat > src/backend/app/a.py <<EOF\n# git sparse-checkout disable は使わない\nx = 1\nEOF\ngit add src/backend/app/a.py",
]


@pytest.mark.parametrize("command", DENIED_BASH)
def test_a_blind_worker_cannot_run_or_read_the_tests_through_bash(command):
    rc, decision = run_hook(payload("Bash", "dev-worker", {"command": command}), BLIND)
    assert decision == "deny", command


@pytest.mark.parametrize("command", ALLOWED_BASH)
def test_a_blind_worker_can_still_use_bash_for_its_own_work(command):
    rc, decision = run_hook(payload("Bash", "dev-worker", {"command": command}), BLIND)
    assert decision == "allow", command


@pytest.mark.parametrize("command", ["pytest -q", "git show HEAD:x", "cat ledger/test_cases/UT-001.yaml"])
def test_version_two_workers_keep_their_bash_unchanged(command):
    rc, decision = run_hook(payload("Bash", "dev-worker", {"command": command}), V2)
    assert decision == "allow", command


def test_the_blind_rules_apply_to_the_main_session_never():
    # メインセッション（agent_type無し）は、テストを読み・実行する（印が付いていても、Workerの子プロセスではないため対象外）
    rc, decision = run_hook(payload("Bash", None, {"command": "pytest -q"}), BLIND)
    assert decision in (None, "allow")
    rc, decision = run_hook(payload("Read", None, {"file_path": str(ROOT / "ledger/test_cases/UT-001.yaml")}), BLIND)
    assert decision in (None, "allow")


def test_the_tester_is_not_blind_even_if_the_flag_leaks():
    rc, decision = run_hook(payload("Read", "tester", {"file_path": str(ROOT / "src/backend/tests/test_example.py")}), BLIND)
    assert decision in (None, "allow")


def test_plan_adversary_cannot_read_product_code():
    rc, decision = run_hook(payload("Read", "plan-adversary", {"file_path": _product_code_example_path()}))
    assert decision == "deny"


def test_plan_adversary_cannot_read_test_code():
    # 攻撃の対象はテスト設計（Test Case）で、テストコードではない。test_code_pathsで解決される
    rc, decision = run_hook(payload("Read", "plan-adversary", {"file_path": _test_code_example_path()}))
    assert decision == "deny"


@pytest.mark.parametrize("rel", [
    "ledger/review_findings/RVF-XXX.yaml",          # 過去の指摘に引きずられない
    "ledger/evidence/EVD-XXX.yaml",
    "ledger/executions/EXEC-XXX.yaml",
    "ledger/features/FUNC-XXX.yaml",                # レビューの記録（last_review）を含む
    "runs/plans/example-dev.yaml",                  # 計画は取り込み済みの台帳から読む。runs/は丸ごと禁止
    "runs/reports/example-review.yaml",
    "docs/06_Testing/01_Unit/example.md",           # 単体テストの結果（レビュー結果を含む）
    "docs/05_Development/03_Notes/example.md",      # 実装後の振り返り
    "records/history/example.md",                   # 案件ごとの記録（project_scope.review_history_paths。任意）
    "tools/tests/example.py",
])
def test_plan_adversary_cannot_read_review_history(rel):
    rc, decision = run_hook(payload("Read", "plan-adversary", {"file_path": str(ROOT / rel)}))
    assert decision == "deny", rel


@pytest.mark.parametrize("rel", [
    "ledger/functional_units/FU-XXX-01.yaml",
    "ledger/tasks/DEV-XXX-01.yaml",
    "ledger/test_cases/UT-XXX.yaml",
    "ledger/catalog.yaml",
    "docs/03_Requirements/example.md",
    "docs/04_Design/example.md",
    "docs/01_Management/example.md",                # 決定（設計として正）
    "docs/05_Development/01_Standards/example.md",  # 開発ルール
])
def test_plan_adversary_can_read_its_inputs(rel):
    rc, decision = run_hook(payload("Read", "plan-adversary", {"file_path": str(ROOT / rel)}))
    assert decision in (None, "allow"), rel


@pytest.mark.parametrize("rel", [
    "ledger/review_findings/RVF-XXX.yaml",            # 過去の指摘・他のレビューに引きずられない
    "ledger/features/FUNC-XXX.yaml",                  # レビューの記録（last_review）を含む
    "ledger/evidence/EVD-XXX.yaml",                   # ゲート（code-review等）の結果を含む
    "runs/reports/review-FUNC-XXX.yaml",
    "runs/review-pack/FUNC-XXX/00_manifest.md",
    "docs/06_Testing/01_Unit/単体テスト結果_FUNC-XXX.md",  # レビュー結果を含む
    "docs/05_Development/03_Notes/example.md",
    "records/history/example.md",                     # 案件ごとの記録（任意）
])
def test_quality_reviewer_cannot_read_review_history(rel):
    rc, decision = run_hook(payload("Read", "implementation-quality-reviewer", {"file_path": str(ROOT / rel)}))
    assert decision == "deny", rel


@pytest.mark.parametrize("rel", [
    "runs/quality-pack/FUNC-XXX/00_manifest.md",      # ledger.pyが作る入力
    "ledger/test_cases/UT-XXX.yaml",
    "ledger/tasks/DEV-XXX-01.yaml",
    "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-XXX.md",
    "docs/04_Design/example.md",
])
def test_quality_reviewer_can_read_its_inputs(rel):
    rc, decision = run_hook(payload("Read", "implementation-quality-reviewer", {"file_path": str(ROOT / rel)}))
    assert decision in (None, "allow"), rel


def test_quality_reviewer_can_read_product_and_test_code():
    # 実装後なので、製品コードもテストコードも読む（重複・テストと実装の内部の結びつきを見るため）
    for path in (_product_code_example_path(), _test_code_example_path()):
        rc, decision = run_hook(payload("Read", "implementation-quality-reviewer", {"file_path": path}))
        assert decision in (None, "allow"), path


# mutant-writer（変異の書き手）：反例どおりの誤った実装を、テストが捕まえるかに寄せずに書くため、指摘の仕分け・過去の変異の結果・
# 他のレビューの報告は読めない。製品コード・テストコード・設計・入力のパックは読める。書き込みとBashは使えない。
@pytest.mark.parametrize("rel", [
    "ledger/review_findings/RVF-XXX.yaml",            # 指摘の仕分け（triage）・受け入れ
    "ledger/mutants/MUT-XXX.yaml",                    # 過去の変異の結果（テストが捕まえたか）
    "ledger/features/FUNC-XXX.yaml",
    "ledger/evidence/EVD-XXX.yaml",
    "ledger/executions/EXE-XXX.yaml",
    "runs/reports/adversary-FUNC-XXX.yaml",
    "runs/review-pack/FUNC-XXX/00_manifest.md",
    "docs/06_Testing/01_Unit/単体テスト仕様書_FUNC-XXX.md",  # 「敵対検証の結果と扱い」（仕分け）を含む
    "docs/05_Development/03_Notes/example.md",
    "tools/tests/test_example.py",
    "records/history/example.md",                     # 案件ごとの記録（任意の参照先）
])
def test_mutant_writer_cannot_read_triage_or_past_results(rel):
    rc, decision = run_hook(payload("Read", "mutant-writer", {"file_path": str(ROOT / rel)}))
    assert decision == "deny", rel


@pytest.mark.parametrize("tool, search", [
    ("Grep", {"pattern": "x"}),                       # pathの省略（リポジトリ全体）
    ("Grep", {"pattern": "x", "path": "ledger"}),     # 禁止の場所を含む親
    ("Glob", {"pattern": "**/*.yaml", "path": "runs"}),
])
def test_mutant_writer_cannot_search_over_forbidden_places(tool, search):
    rc, decision = run_hook(payload(tool, "mutant-writer", search))
    assert decision == "deny", search


@pytest.mark.parametrize("search_path", ["docs/../ledger", "docs\\..\\ledger\\review_findings", "./docs/../runs/reports"])
def test_a_relative_path_that_climbs_back_is_judged_where_it_lands(search_path):
    # 相対パスの .. を畳まずに比べると、禁止の場所を別の名前で探せてしまう（全ての読み取り専用Agentに共通）
    rc, decision = run_hook(payload("Grep", "mutant-writer", {"pattern": "x", "path": search_path}))
    assert decision == "deny", search_path


@pytest.mark.parametrize("tool, tool_input", [
    ("Write", {"file_path": "src/backend/app/a.py", "content": "x"}),
    ("Edit", {"file_path": "src/backend/app/a.py", "old_string": "a", "new_string": "b"}),
    ("Bash", {"command": "pytest -q"}),
    ("Bash", {"command": "cat ledger/review_findings/RVF-XXX.yaml"}),
])
def test_mutant_writer_cannot_write_or_use_bash(tool, tool_input):
    rc, decision = run_hook(payload(tool, "mutant-writer", tool_input))
    assert decision == "deny", tool_input


@pytest.mark.parametrize("rel", [
    "runs/mutant-pack/FUNC-XXX/RVF-XXX.md",           # ledger.pyが作る入力
    "ledger/test_cases/UT-XXX.yaml",
    "ledger/tasks/DEV-XXX-01.yaml",
    "docs/04_Design/example.md",
])
def test_mutant_writer_can_read_its_inputs(rel):
    rc, decision = run_hook(payload("Read", "mutant-writer", {"file_path": str(ROOT / rel)}))
    assert decision in (None, "allow"), rel


def test_mutant_writer_can_read_and_search_product_and_test_code():
    # 反例の条件（どの入力・どの分岐でだけ誤るか）を、コードで確かめるため
    for path in (_product_code_example_path(), _test_code_example_path()):
        rc, decision = run_hook(payload("Read", "mutant-writer", {"file_path": path}))
        assert decision in (None, "allow"), path
    rc, decision = run_hook(payload("Grep", "mutant-writer", {"pattern": "def ", "path": "src/backend/app"}))
    assert decision in (None, "allow")


# decision-propagator（決定の波及の書き手）：決定の本文と既存の文書から導ける反映だけを書くため、製品コード・過去の指摘・
# テストの記録・他のレビューの報告は読めない。文書・入力のパック・フレームワークの定義は読める。書き込みとBashは使えない。
@pytest.mark.parametrize("rel", [
    "ledger/review_findings/RVF-XXX.yaml",
    "ledger/mutants/MUT-XXX.yaml",
    "ledger/evidence/EVD-XXX.yaml",
    "ledger/executions/EXE-XXX.yaml",
    "runs/reports/adversary-FUNC-XXX.yaml",
    "runs/review-pack/FUNC-XXX/00_manifest.md",
    "tools/tests/test_example.py",
    "records/history/example.md",                     # 案件ごとの検証・答え合わせの記録
])
def test_decision_propagator_cannot_read_past_findings_or_records(rel):
    rc, decision = run_hook(payload("Read", "decision-propagator", {"file_path": str(ROOT / rel)}))
    assert decision == "deny", rel


def test_decision_propagator_cannot_read_product_code():
    rc, decision = run_hook(payload("Read", "decision-propagator", {"file_path": _product_code_example_path()}))
    assert decision == "deny"


@pytest.mark.parametrize("tool, search", [
    ("Grep", {"pattern": "x"}),                       # pathの省略（リポジトリ全体）
    ("Grep", {"pattern": "x", "path": "ledger"}),     # 禁止の場所を含む親
    ("Glob", {"pattern": "**/*.py", "path": "src"}),  # 製品コードを含む親
])
def test_decision_propagator_cannot_search_over_forbidden_places(tool, search):
    rc, decision = run_hook(payload(tool, "decision-propagator", search))
    assert decision == "deny", search


@pytest.mark.parametrize("tool, tool_input", [
    ("Write", {"file_path": "docs/example.md", "content": "x"}),
    ("Edit", {"file_path": "docs/example.md", "old_string": "a", "new_string": "b"}),
    ("Bash", {"command": "python tools/ledger.py propagate-apply DEC-XXX"}),
])
def test_decision_propagator_cannot_write_or_use_bash(tool, tool_input):
    rc, decision = run_hook(payload(tool, "decision-propagator", tool_input))
    assert decision == "deny", tool_input


@pytest.mark.parametrize("rel", [
    "runs/propagation/DEC-XXX/candidates.md",         # ledger.pyが作る入力
    "docs/04_Design/example.md",
    "docs/05_Development/03_Notes/example.md",        # 候補の一覧に「書かない」と出る文書。読むことは止めない
    "ledger/features/FUNC-XXX.yaml",
    "project_state.yml",
    ".claude/reference/文書フレームワーク.md",
    ".claude/skills/00-project-setup/SKILL.md",       # 語彙の定義の置き場所
])
def test_decision_propagator_can_read_its_inputs(rel):
    rc, decision = run_hook(payload("Read", "decision-propagator", {"file_path": str(ROOT / rel)}))
    assert decision in (None, "allow"), rel


def test_decision_propagator_can_search_documents():
    rc, decision = run_hook(payload("Grep", "decision-propagator", {"pattern": "DEC-XXX", "path": "docs"}))
    assert decision in (None, "allow")


def test_read_source_list_fails_closed_when_one_key_is_missing():
    # forbidden_read_paths_sourceを複数書いたとき、1つでも解決できなければ読み取り専用Agentは安全側で拒否する
    scope_file = ROOT / "project_scope.yaml"
    original = scope_file.read_text(encoding="utf-8")
    try:
        scope_file.write_text(yaml.safe_dump({"product_code_paths": ["src/backend/app/**"]}), encoding="utf-8")
        rc, decision = run_hook(payload("Read", "plan-adversary", {"file_path": str(ROOT / "docs" / "04_Design" / "example.md")}))
        assert decision == "deny"
    finally:
        scope_file.write_text(original, encoding="utf-8")


def test_optional_read_source_does_not_fail_closed_when_missing():
    # 任意の参照先（forbidden_read_paths_optional_source）は、案件の設定に無くても全拒否にしない
    scope_file = ROOT / "project_scope.yaml"
    original = scope_file.read_text(encoding="utf-8")
    try:
        scope = yaml.safe_load(original)
        del scope["review_history_paths"]
        scope_file.write_text(yaml.safe_dump(scope), encoding="utf-8")
        rc, decision = run_hook(payload("Read", "plan-adversary", {"file_path": str(ROOT / "docs" / "04_Design" / "example.md")}))
        assert decision in (None, "allow")
        rc, decision = run_hook(payload("Read", "plan-adversary", {"file_path": _test_code_example_path()}))
        assert decision == "deny"   # 必須の参照先は今までどおり効く
    finally:
        scope_file.write_text(original, encoding="utf-8")


def test_integration_tester_cannot_write_product_code_or_ledger():
    rc, decision = run_hook(payload("Write", "integration-tester", {"file_path": _product_code_example_path()}))
    assert decision == "deny"
    rc, decision = run_hook(payload("Write", "integration-tester", {"file_path": str(ROOT / "ledger" / "test_cases" / "IT-XXX.yaml")}))
    assert decision == "deny"


# --- 範囲を持つサブエージェントの書き込みの判定（agent_write_verdict）：分岐ごとに、その分岐だけが結果を決める入力で確かめる ---
# Task の範囲は、確かめる分岐より後の判定（allowed_scope）が逆の結果を出すように置く（分岐を壊すと結果が変わる）。

SCOPE_TASK = "TST-SCOPE-01"


@pytest.fixture()
def scope_task():
    task_dir = ROOT / "ledger" / "tasks"
    task_dir.mkdir(parents=True, exist_ok=True)
    task_file = task_dir / f"{SCOPE_TASK}.yaml"

    def write(allowed_scope, protected_paths=()):
        task_file.write_text(yaml.safe_dump({"id": SCOPE_TASK, "allowed_scope": list(allowed_scope),
                                             "protected_paths": list(protected_paths)}), encoding="utf-8")
        return {"LEDGER_TASK_ID": SCOPE_TASK}
    try:
        yield write
    finally:
        task_file.unlink(missing_ok=True)


def _write_decision(agent, rel_path, env):
    return run_hook(payload("Write", agent, {"file_path": str(ROOT / rel_path)}), env_extra=env)[1]


def test_report_path_is_writable_outside_allowed_scope(scope_task):
    env = scope_task(["src/backend/tests/**"])
    assert _write_decision("tester", "runs/reports/TST-SCOPE-01.yaml", env) in (None, "allow")
    assert _write_decision("tester", "runs/notes/TST-SCOPE-01.yaml", env) == "deny"   # 常に書ける場所の外は、範囲で拒否


def test_forbidden_product_code_is_denied_even_inside_allowed_scope(scope_task):
    env = scope_task(["src/backend/**"])
    assert _write_decision("tester", "src/backend/app/x.py", env) == "deny"            # product_code_paths（forbidden_write_paths_source）
    assert _write_decision("tester", "src/backend/tests/x.py", env) in (None, "allow")


def test_scoped_write_is_denied_without_a_task():
    for env in ({"LEDGER_TASK_ID": ""}, {"LEDGER_TASK_ID": "TST-NOT-IN-LEDGER"}):
        assert _write_decision("dev-worker", "src/backend/app/x.py", env) == "deny", env


def test_protected_path_is_denied_inside_allowed_scope(scope_task):
    env = scope_task(["src/backend/tests/**"], ["src/backend/tests/test_old.py"])
    assert _write_decision("tester", "src/backend/tests/test_old.py", env) == "deny"
    assert _write_decision("tester", "src/backend/tests/test_new.py", env) in (None, "allow")


def test_write_outside_allowed_scope_is_denied(scope_task):
    env = scope_task(["src/backend/app/a/**"])
    assert _write_decision("dev-worker", "src/backend/app/b/x.py", env) == "deny"
    assert _write_decision("dev-worker", "src/backend/app/a/x.py", env) in (None, "allow")
    env = scope_task([])
    assert _write_decision("dev-worker", "src/backend/app/a/x.py", env) == "deny"      # 空の範囲は、どこにも書けない


def test_dotenv_is_denied_for_all_agents():
    # `.env`はどこにあっても対象（product_code_pathsに依らない、案件非依存のパスにする）
    file_path = str(ROOT / "some_component" / ".env")
    rc, decision = run_hook(payload("Read", "dev-worker", {"file_path": file_path}))
    assert decision == "deny"


def test_dotenv_example_is_still_allowed():
    # .env.exampleは秘密情報を含まない雛形として除外する
    file_path = str(ROOT / "some_component" / ".env.example")
    rc, decision = run_hook(payload("Read", "dev-worker", {"file_path": file_path}))
    assert decision in (None, "allow")


def test_skeleton_builder_can_write_to_skeleton_src():
    # policy.yamlに未定義のままdefault_for_undefined_agent（read_only）に落ちていた
    file_path = str(ROOT / "skeleton" / "src" / "index.html")
    rc, decision = run_hook(payload("Write", "skeleton-builder", {"file_path": file_path}))
    assert decision in (None, "allow")


def test_skeleton_builder_cannot_write_to_skeleton_plan():
    file_path = str(ROOT / "skeleton" / "plan" / "x.md")
    rc, decision = run_hook(payload("Write", "skeleton-builder", {"file_path": file_path}))
    assert decision == "deny"


def test_powershell_recurse_force_is_denied_regardless_of_flag_order():
    # 再帰削除は対象のパスで判定する（ドライブ全体はdeny。一時の置き場所の削除は通す：test_hook_rules_table.py）
    for command in [
        "Remove-Item -Recurse -Force C:\\",
        "Remove-Item -Force -Recurse C:\\",
    ]:
        rc, decision = run_hook(payload("PowerShell", None, {"command": command}))
        assert decision == "deny", command


def test_powershell_benign_command_is_allowed():
    rc, decision = run_hook(payload("PowerShell", None, {"command": "Get-ChildItem"}))
    assert decision in (None, "allow")


@pytest.mark.parametrize("command", [
    "rm " + "-rf /",
    "rm " + "-fr /",
    "rm " + "-r -f /",
    "rm " + "-f -r /",
])
def test_rm_recursive_force_is_denied_regardless_of_flag_order(command):
    # `rm -fr`・`rm -r -f`が元のパターン（`rm\s+-rf\s+/`）では素通りしていた。
    # 対象はルート（一時の置き場所の下の削除は通す：test_hook_rules_table.py）
    rc, decision = run_hook(payload("Bash", None, {"command": command}))
    assert decision == "deny", command


def test_rm_force_only_on_relative_path_is_not_flagged():
    # 誤検知の確認：ルートを対象にしない・force単独はこれまでどおり許可
    rc, decision = run_hook(payload("Bash", None, {"command": "docker rm -f container_name"}))
    assert decision in (None, "allow")


# --- fail closed：サブエージェントの内部エラーは拒否、メインセッションは通す---

@pytest.fixture()
def broken_policy_yaml():
    backup = POLICY.with_suffix(".yaml.bak")
    shutil.copy(POLICY, backup)
    POLICY.write_text("{ this is : not valid yaml :::", encoding="utf-8")
    try:
        yield
    finally:
        shutil.copy(backup, POLICY)
        backup.unlink()


def test_subagent_is_denied_when_policy_yaml_is_broken(broken_policy_yaml):
    rc, decision = run_hook(payload("Read", "dev-worker", {"file_path": "docs/foo.md"}))
    assert decision == "deny"


def test_main_session_still_allowed_when_policy_yaml_is_broken(broken_policy_yaml):
    rc, decision = run_hook(payload("Write", None, {"file_path": "docs/foo.md"}))
    assert decision in (None, "allow")


def test_subagent_is_denied_when_task_yaml_is_broken():
    task_dir = ROOT / "ledger" / "tasks"
    task_dir.mkdir(parents=True, exist_ok=True)
    broken_task = task_dir / "TST-SMOKE-01.yaml"
    broken_task.write_text("{ broken :::", encoding="utf-8")
    try:
        file_path = str(ROOT / "some_component" / "foo.py")
        rc, decision = run_hook(
            payload("Write", "dev-worker", {"file_path": file_path}),
            env_extra={"LEDGER_TASK_ID": "TST-SMOKE-01"},
        )
        assert decision == "deny"
    finally:
        broken_task.unlink(missing_ok=True)


def test_subagent_is_denied_when_pyyaml_is_unavailable(tmp_path):
    fake_yaml = tmp_path / "yaml.py"
    fake_yaml.write_text('raise ImportError("PyYAML is intentionally unavailable for this test")\n', encoding="utf-8")
    env_extra = {"PYTHONPATH": str(tmp_path) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    rc, decision = run_hook(payload("Read", "dev-worker", {"file_path": "docs/foo.md"}), env_extra=env_extra)
    assert decision == "deny"


def test_main_session_still_allowed_when_pyyaml_is_unavailable(tmp_path):
    fake_yaml = tmp_path / "yaml.py"
    fake_yaml.write_text('raise ImportError("PyYAML is intentionally unavailable for this test")\n', encoding="utf-8")
    env_extra = {"PYTHONPATH": str(tmp_path) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    rc, decision = run_hook(payload("Write", None, {"file_path": "docs/foo.md"}), env_extra=env_extra)
    assert decision in (None, "allow")


def test_ledger_directory_is_always_protected():
    file_path = str(ROOT / "ledger" / "tasks" / "whatever.yaml")
    rc, decision = run_hook(payload("Write", "dev-worker", {"file_path": file_path}))
    assert decision == "deny"


@pytest.mark.parametrize("command", [
    "echo x > ledger/tasks/whatever.yaml",
    "echo x > src/../ledger/tasks/whatever.yaml",        # .. で戻った先も台帳
    "echo x > ./docs/../ledger/tasks/whatever.yaml",
])
def test_ledger_is_protected_from_shell_writes_however_the_path_is_written(command):
    rc, decision = run_hook(payload("Bash", "dev-worker", {"command": command}))
    assert decision == "deny", command


def test_undefined_agent_defaults_to_read_only():
    file_path = str(ROOT / "docs" / "foo.md")
    rc, decision = run_hook(payload("Write", "some-future-agent-not-yet-defined", {"file_path": file_path}))
    assert decision == "deny"


# --- 人が決める承認コマンドは必ずユーザーに確認する----------------

@pytest.mark.parametrize("command", [
    "python tools/ledger.py plan-gate FUNC-XXX --approve --by STK-XX",
    "python tools/ledger.py human-gate FUNC-XXX --approve --by STK-XX",
    "python tools/ledger.py legacy FUNC-XXX --accept --by STK-XX --reason x",
    "python tools/ledger.py legacy FUNC-XXX --retrofit --by STK-XX --reason x",
    # フラグの順序（サブコマンド名より前に--approveが来る等）に依存しないことも確認する
    "python tools/ledger.py --approve plan-gate FUNC-XXX --by STK-XX",
])
def test_approval_commands_require_ask(command):
    rc, decision = run_hook(payload("Bash", None, {"command": command}))
    assert decision == "ask", command


@pytest.mark.parametrize("command", [
    "python tools/ledger.py plan-gate FUNC-XXX --reject --by STK-XX --note x",
    "python tools/ledger.py human-gate FUNC-XXX --reject --by STK-XX --note x",
    "python tools/ledger.py show FUNC-XXX",
])
def test_non_approval_ledger_commands_are_not_asked(command):
    rc, decision = run_hook(payload("Bash", None, {"command": command}))
    assert decision in (None, "allow"), command


# --- 明示的なallow（dontAskモードに備え、Hookの決定を常に明示する） -------

def test_subagent_allowed_write_is_explicit_allow_json():
    # dontAskモードでは、明示的なpermissionDecision: allowが無いと沈黙＝拒否になる。
    # サブエージェントの許可は必ずJSONで明示する。
    file_path = str(ROOT / "skeleton" / "src" / "index.html")
    rc, decision = run_hook(payload("Write", "skeleton-builder", {"file_path": file_path}))
    assert decision == "allow"


def test_subagent_allowed_read_is_explicit_allow_json():
    file_path = str(ROOT / "docs" / "foo.md")
    rc, decision = run_hook(payload("Read", "dev-worker", {"file_path": file_path}))
    assert decision == "allow"


# --- サブエージェントのBash：明示的にallowするのは、ヘッドレス実行と、読み取り専用Agentの許可リストを通ったものだけ ---
# allowは通常の確認プロンプトを迂回する。ヘッドレス（dontAsk）では、明示的にallowされないBashは確認なしで拒否される
# ため、ledger.pyが印（LEDGER_HEADLESS）を付けて起動したときだけallowする。対話のサブエージェントには、
# 判断を返さず（決定なし）、メインセッションと同じ通常の確認に任せる。

HEADLESS = {"LEDGER_HEADLESS": "1"}


@pytest.mark.parametrize("agent", ["dev-worker", "tester", "integration-tester", "some-future-agent-not-yet-defined"])
def test_headless_subagent_benign_bash_is_explicit_allow(agent):
    rc, decision = run_hook(payload("Bash", agent, {"command": "pytest tests/"}), env_extra=HEADLESS)
    assert decision == "allow"


@pytest.mark.parametrize("agent", ["dev-worker", "general-purpose", "Plan", "fork", "some-future-agent-not-yet-defined"])
def test_interactive_subagent_benign_bash_defers_to_the_normal_prompt(agent):
    # 印が無い（対話の）サブエージェントは、allowでもdenyでもなく、判断を返さない（通常の確認に任せる）
    rc, decision = run_hook(payload("Bash", agent, {"command": "pip install requests"}))
    assert rc == 0 and decision is None


@pytest.mark.parametrize("command", ["git status", "git log --oneline -5", "python -m pytest tests -q"])
def test_read_only_agent_allowlisted_bash_is_allowed_without_the_headless_marker(command):
    rc, decision = run_hook(payload("Bash", "investigator", {"command": command}))
    assert decision == "allow", command


def test_read_only_agent_command_outside_the_allowlist_is_still_denied_in_both_modes():
    for env in (None, HEADLESS):
        rc, decision = run_hook(payload("Bash", "investigator", {"command": "git checkout main"}), env_extra=env)
        assert decision == "deny"


@pytest.mark.parametrize("env", [None, HEADLESS])
def test_dangerous_command_is_denied_in_both_modes(env):
    rc, decision = run_hook(payload("Bash", "general-purpose", {"command": "git push --force origin main"}), env_extra=env)
    assert decision == "deny"


@pytest.mark.parametrize("env", [None, HEADLESS])
def test_approval_command_still_asks_in_both_modes(env):
    command = "python tools/ledger.py human-gate FUNC-XXX --approve --by STK-XX"
    rc, decision = run_hook(payload("Bash", "general-purpose", {"command": command}), env_extra=env)
    assert decision == "ask"


def test_main_session_bash_is_unchanged():
    # メインセッション（agent_type無し）は、これまでどおり明示的なallowを返さず、通常の確認に任せる
    rc, decision = run_hook(payload("Bash", None, {"command": "pip install requests"}))
    assert rc == 0 and decision in (None, "allow")


# --- 読み取り専用のAgentに許すBash：許可リストに一致する読み取り系のコマンドだけを通す ---
# read_onlyはWrite・Editにしか効かないため、Bashを持つ読み取り専用のAgentは、
# リダイレクト・git checkout・ledger.pyの取込み等で書き込めてしまう。

@pytest.mark.parametrize("command", [
    "git status",
    "git log --oneline -20",
    "git diff HEAD~1 -- .claude/agents",
    "git show HEAD:.claude/README.md",
    "git log --oneline | head -20",
    "git branch --show-current",
    "git log --oneline 2>&1",
    "python tools/ledger.py show task DEV-XXX-01",
    "python tools/ledger.py trace REQ-XXX",
    "python -m pytest tools/tests -q",
    "git show HEAD:some_component/.env.example",
    # investigatorが実際に使う形のpytest・sort（許可リストを絞っても通ること）
    "pytest --version",
    "python -m pytest src/backend/tests/common/test_auth.py src/backend/tests/services/test_loan_service_extend.py -q",
    "python -m pytest tests/ -q -x -p no:cacheprovider",
    "pytest tests/test_x.py::test_case[param-1] -v --tb=short",
    "pytest tests -k \"extend and not conflict\" -q",
    "pytest --collect-only -q tests/",
    "git log --oneline | sort -r",
    "git log --format=%an | sort -u | uniq -c",
])
def test_read_only_agent_bash_allowlist_allows_read_commands(command):
    rc, decision = run_hook(payload("Bash", "investigator", {"command": command}))
    assert decision == "allow", command


@pytest.mark.parametrize("command", [
    "git checkout main",
    "git commit -m x",
    "git branch -D some-branch",
    "git reflog expire --all",
    "git diff --output=docs/x.patch",
    "git -c core.pager=sh log",
    "python tools/ledger.py import-plan runs/plans/x.yaml",
    "python -c \"open('x','w')\"",
    "echo x > docs/foo.md",
    "git status && git checkout main",
    "git status; git checkout main",
    "git log $(whoami)",
    "git log `whoami`",
    "git log | tee docs/x.txt",
    "cat .env",
    "git show HEAD:.env",
    "git show HEAD:some_component/.env.local",
    # ファイルの出力先を指定できるsort・pytestのオプション（read_onlyのAgentにファイルを作らせない）
    "sort -ofoo",
    "sort -o foo",
    "sort -no foo",
    "sort --output=foo",
    "pytest --basetemp=ledger",
    "pytest --basetemp ledger/x",
    "pytest --junitxml=ledger/x.xml",
    "pytest tests --junit-xml=x.xml",
    "pytest --junit=x.xml",
    "pytest -o cache_dir=ledger",
    "pytest --override-ini=cache_dir=ledger",
    "pytest --log-file=x.log",
    "pytest --report-log=x.json",
    "pytest --html=r.html",
    "pytest --bas=ledger",
    "pytest -p myplugin",
    "pytest --rootdir=ledger -c ledger/pytest.ini",
    "python -m pytest tests -q --basetemp=x",
])
def test_read_only_agent_bash_allowlist_denies_others(command):
    rc, decision = run_hook(payload("Bash", "investigator", {"command": command}))
    assert decision == "deny", command


def test_read_only_agent_powershell_is_denied():
    # 許可リストはBashの書式で書いている。PowerShellは読み取り系でも通さない
    rc, decision = run_hook(payload("PowerShell", "investigator", {"command": "Get-ChildItem"}))
    assert decision == "deny"


def test_read_only_agent_approval_command_is_denied_not_asked():
    # 読み取り専用のAgentが承認コマンドを打つ場面は無い。確認ではなく拒否にする
    command = "python tools/ledger.py human-gate FUNC-XXX --approve --by STK-XX"
    rc, decision = run_hook(payload("Bash", "investigator", {"command": command}))
    assert decision == "deny"


@pytest.mark.parametrize("rel", ["runs/plans/feature-links.yaml", "runs/plans/feature-links.draft.yaml",
                                 "runs/plans/feature-catalog.yaml"])
def test_investigator_cannot_read_the_reasons_behind_the_catalog(rel):
    """機能一覧の確かめ（catalog-links --check-pack）では、作った側の自信の理由を見せない。"""
    assert run_hook(payload("Read", "investigator", {"file_path": str(ROOT / rel)}))[1] == "deny"
    assert run_hook(payload("Grep", "investigator", {"pattern": "basis", "path": str(ROOT / rel)}))[1] == "deny"
    # Bash は、読み取りの許可リストにファイルを開くコマンドが無い（head・tail・wc は引数を取れない）。runs/ は git の管理外


def test_investigator_can_read_the_check_pack_and_other_plans():
    for rel in ("runs/plans/feature-links-check/pack.md", "runs/plans/FUNC-XXX-dev.yaml"):
        assert run_hook(payload("Read", "investigator", {"file_path": str(ROOT / rel)}))[1] in (None, "allow"), rel


# --- fact-checker：ledger.py がヘッドレスで起動する調査役。investigator から pytest だけを外す ---

@pytest.mark.parametrize("command", ["pytest --version", "python -m pytest tools/tests -q", "pytest tests/test_x.py::test_case -v"])
@pytest.mark.parametrize("env", [None, HEADLESS])
def test_fact_checker_cannot_run_tests(command, env):
    # 反応の確認：同じコマンドを investigator は通す（上の許可の表）。fact-checker だけが拒まれる
    assert run_hook(payload("Bash", "investigator", {"command": command}), env_extra=env)[1] == "allow"
    assert run_hook(payload("Bash", "fact-checker", {"command": command}), env_extra=env)[1] == "deny", command


@pytest.mark.parametrize("command", ["git log --oneline -5", "git show HEAD:.claude/README.md", "git log --oneline | head -20",
                                     "python tools/ledger.py show task DEV-XXX-01", "git log --format=%an | sort -u | uniq -c"])
def test_fact_checker_can_read_history_and_the_ledger(command):
    assert run_hook(payload("Bash", "fact-checker", {"command": command}), env_extra=HEADLESS)[1] == "allow", command


@pytest.mark.parametrize("command", ["git checkout main", "python tools/ledger.py import-plan runs/plans/x.yaml", "echo x > docs/foo.md",
                                     "python -c \"open('x','w')\"", "cat .env"])
def test_fact_checker_cannot_write_or_read_secrets(command):
    assert run_hook(payload("Bash", "fact-checker", {"command": command}), env_extra=HEADLESS)[1] == "deny", command


def test_fact_checker_cannot_write_files():
    for tool, params in (("Write", {"file_path": "docs/x.md", "content": "x"}), ("Edit", {"file_path": "ledger/x.yaml", "old_string": "a", "new_string": "b"})):
        assert run_hook(payload(tool, "fact-checker", params), env_extra=HEADLESS)[1] == "deny", tool


def test_fact_checker_allowlist_is_the_investigator_one_without_pytest():
    """許可リストは investigator の項目を参照する（policy.yaml の & と *）。pytest 以外が食い違わない。"""
    agents = yaml.safe_load(POLICY.read_text(encoding="utf-8"))["agents"]
    investigator = agents["investigator"]["bash_allowed_commands"]
    assert agents["fact-checker"]["bash_allowed_commands"] == [p for p in investigator if "pytest" not in p]


def test_undefined_agent_bash_is_not_restricted_by_allowlist():
    # 許可リストは、policy.yamlに明示的に定義した読み取り専用のAgentだけに適用する
    # （未定義のagent_type＝組み込みのAgent等のBashは、許可リストで拒否せず、危険Commandだけを見る。
    #  ヘッドレスの印があればallow、無ければ判断を返さない）
    rc, decision = run_hook(payload("Bash", "some-future-agent-not-yet-defined", {"command": "git checkout main"}),
                            env_extra=HEADLESS)
    assert decision == "allow"
    rc, decision = run_hook(payload("Bash", "some-future-agent-not-yet-defined", {"command": "git checkout main"}))
    assert decision is None


def test_main_session_allowed_actions_stay_silent():
    # メインセッションは通常の対話的な確認フローに任せる（Hookが割り込んで
    # 恒久的に許可してしまうと、本来出るべき確認プロンプトが消えてしまう）。
    rc, decision = run_hook(payload("Write", None, {"file_path": "docs/foo.md"}))
    assert decision is None
    rc, decision = run_hook(payload("Bash", None, {"command": "pytest tests/"}))
    assert decision is None


# --- 実行ごとの置き場所（LEDGER_WORK_DIR。BACKLOG の EX-03） ---------------------------------------------------
# run が runs/work/<実行のID>/ を作って渡す。テストを書く役（tester・integration-tester）は、その下だけ Write できる
# （感度確認の一時ファイル）。それ以外の場所・別の実行の置き場所・環境変数が無いときは、今までどおり拒否する。

WORK_TASK = "TST-WORK-01"
WORK_EXEC = "EXEC-TST-WORK-01-01"


@pytest.fixture()
def work_task():
    task_dir = ROOT / "ledger" / "tasks"
    task_dir.mkdir(parents=True, exist_ok=True)
    path = task_dir / f"{WORK_TASK}.yaml"
    path.write_text(yaml.safe_dump({"id": WORK_TASK, "allowed_scope": ["src/backend/tests/**"], "protected_paths": []}),
                    encoding="utf-8")
    yield
    path.unlink(missing_ok=True)


def _work_env(work_dir: str | None = str(ROOT / "runs" / "work" / WORK_EXEC), exec_id: str = WORK_EXEC) -> dict:
    env = {"LEDGER_TASK_ID": WORK_TASK, "LEDGER_EXEC_ID": exec_id, "LEDGER_HEADLESS": "1"}
    if work_dir is not None:
        env["LEDGER_WORK_DIR"] = work_dir
    return env


def _write_decision(agent: str, rel: str, env: dict) -> str | None:
    return run_hook(payload("Write", agent, {"file_path": str(ROOT / rel), "content": "x"}), env_extra=env)[1]


OWN = f"runs/work/{WORK_EXEC}/plugin.py"


@pytest.mark.parametrize("agent, rel, env", [
    ("tester", OWN, _work_env(work_dir=None)),                                         # 環境変数が無い
    ("tester", "runs/work/EXEC-TST-OTHER-01-01/plugin.py", _work_env()),               # 別の実行の置き場所
    ("tester", "runs/work/plugin.py", _work_env()),                                    # 置き場所の親の直下
    ("tester", f"runs/work/{WORK_EXEC}/../../scratch/plugin.py", _work_env()),         # .. で外へ出る
    ("tester", "runs/scratch/plugin.py", _work_env(work_dir=str(ROOT / "runs" / "scratch"))),   # 環境変数が別の場所を指す
    ("tester", OWN, _work_env(exec_id="EXEC-TST-OTHER-01-01")),                        # 実行の ID と置き場所が合わない
    ("dev-worker", OWN, _work_env()),                                                  # 許していない役
], ids=["no-env", "other-exec", "parent", "dotdot", "env-elsewhere", "exec-mismatch", "dev-worker"])
def test_writes_outside_the_own_work_dir_are_denied(work_task, agent, rel, env):
    assert _write_decision(agent, rel, env) == "deny"


@pytest.mark.parametrize("agent", ["tester", "integration-tester"])
def test_test_writers_can_write_under_their_own_work_dir(work_task, agent):
    assert _write_decision(agent, OWN, _work_env()) == "allow"
    assert _write_decision(agent, f"runs/work/{WORK_EXEC}/sub/conftest_plugin.py", _work_env()) == "allow"
