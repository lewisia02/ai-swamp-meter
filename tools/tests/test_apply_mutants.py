# 変異の待ち行列（MT-02 手順4）：apply-mutants（変異を隔離した作業ツリーに当てて、テストを流し、結果を記録する）。
#
# - 編集を当てるのは、HEAD から作った隔離した作業ツリーの中だけ。主の作業ツリーは書き換えない（実行の前後で同じことを確かめる）。
# - 当てる前の検査（当てられないものは apply_failed）：製品コードの範囲の中、テストコードでない、old_string がちょうど1回、
#   old_string と new_string が違う。ファイルの改行が CRLF で編集が LF なら、変換して当てる。
# - 変異を当てない状態のテスト（前提）が通らなければ、変異の結果にせず baseline_failed。
# - 分類：落ちた＝killed（時間切れも、テストが終わらない誤りとして killed）、落ちたのが全て構文・取り込み・収集の失敗＝broken、
#   全て通った＝survived（書き手が等価の理由を付けていれば equivalent_suspected）。killed は指摘を解消し、やり直しで変われば戻す。
# - 実行は直列で、ロック（runs/.mutation.lock）を取る。動いている実行のロックがあれば止まり、止まった実行のロックと作業ツリーは自動で片付ける。
# - 中断（本物の Ctrl+C・強制終了）でも、作業ツリーとロックを残さない／次のコマンドで片付く。
# 何も起きないのが正常な検査があるので、拒否・検出の側を先に確かめる。
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml
from conftest import load_ledger

FEATURE = "FUNC-100"
REAL_ROOT = Path(__file__).resolve().parents[2]

CALC = "def add(a, b):\n    return a + b\n\n\ndef label(n):\n    return f\"n={n}\"\n"
TEST_CALC = ("from app.calc import add\n\n\ndef test_add_UT_100():\n    assert add(2, 3) == 5\n")


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, encoding="utf-8").stdout


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "ws"
    (root / "tools").mkdir(parents=True)
    from conftest import copy_tools, write_empty_decision_register

    copy_tools(root / "tools")
    write_empty_decision_register(root)
    # 作業ツリーに要るのは製品コードとテストだけ。仕組み・台帳は git の外に置き、準備を速くする
    (root / ".gitignore").write_text("runs/\n__pycache__/\n.pytest_cache/\ntools/\nledger/\ndocs/\n.env\n", encoding="utf-8")
    write_yaml(root / "project_scope.yaml", {
        # 製品コードの置き場所の中にテストを置く構成（部品の隣のテスト）も、テストコードとして扱う
        "product_code_paths": ["src/backend/app/**"], "test_code_paths": ["src/backend/tests/**", "src/backend/app/test_*.py"],
        "test_runner": {"default_component": "backend", "components": {"backend": {
            "cwd": "src/backend", "mutation": True,
            "commands": {"unit_test": [sys.executable, "-m", "pytest", "tests/", "-p", "no:cacheprovider", "-q",
                                       "--continue-on-collection-errors", "--junitxml={junit}"]}}}}})
    app = root / "src" / "backend" / "app"
    app.mkdir(parents=True)
    (app / "__init__.py").write_text("", encoding="utf-8")
    (app / "calc.py").write_bytes(CALC.encode("utf-8"))
    (app / "test_inline.py").write_text("def test_inline():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    tests = root / "src" / "backend" / "tests"
    tests.mkdir()
    (tests / "test_calc.py").write_text(TEST_CALC, encoding="utf-8")
    (root / "src" / "backend" / "conftest.py").write_text("# 根\n", encoding="utf-8")    # app を取り込めるよう、根を src/backend にする
    L = root / "ledger"
    write_yaml(L / "features" / f"{FEATURE}.yaml", {"feature_id": FEATURE, "title": "x", "status": "executing", "plan_version": 3})
    write_yaml(L / "tasks" / "DEV-100-01.yaml", {"id": "DEV-100-01", "feature_id": FEATURE, "status": "completed", "component": "backend"})
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    git(root, "config", "core.autocrlf", "false")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def finding(root: Path, fid: str = "RVF-010", action: str = "queue_mutation", status: str = "open") -> None:
    write_yaml(root / "ledger" / "review_findings" / f"{fid}.yaml", {
        "id": fid, "feature_id": FEATURE, "review_point": "plan_adversary", "type": "passing_mutant", "severity": "major",
        "status": status, "targets": ["DEV-100-01"], "triage": {"action": action, "reason": "x", "at": "2026-10-18T00:00:00+09:00"}})


def mutant(root: Path, mid: str = "MUT-001", fid: str = "RVF-010", old: str = "    return a + b\n", new: str = "    return a - b\n",
           file: str = "src/backend/app/calc.py", **extra) -> None:
    finding(root, fid) if not (root / "ledger" / "review_findings" / f"{fid}.yaml").exists() else None
    data = {"id": mid, "feature_id": FEATURE, "finding_id": fid, "plan_version": 3, "attempt": 1, "summary": "s",
            "scope_check": "一致", "edits": [{"file": file, "old_string": old, "new_string": new}], "status": "queued"}
    data.update(extra)
    write_yaml(root / "ledger" / "mutants" / f"{mid}.yaml", data)


def load(root: Path):
    return load_ledger(root / "tools" / "ledger.py", f"ledger_apply_{abs(hash(str(root)))}")


def apply(root: Path) -> int:
    return load(root).cmd_apply_mutants(argparse.Namespace(feature_id=FEATURE))


def m(root: Path, mid: str = "MUT-001") -> dict:
    return read_yaml(root / "ledger" / "mutants" / f"{mid}.yaml")


def rvf(root: Path, fid: str = "RVF-010") -> dict:
    return read_yaml(root / "ledger" / "review_findings" / f"{fid}.yaml")


def leftovers(root: Path) -> list[str]:
    """後に残ったもの：作業ツリー（git の登録と置き場所）とロック。"""
    out = [line for line in git(root, "worktree", "list", "--porcelain").splitlines() if line.startswith("worktree ")][1:]
    if (root / "runs" / ".mutation.lock").exists():
        out.append("lock")
    if (root / "runs" / "mutation-worktree").exists():
        out.append("dir")
    return out


# ---------- 当てる前の検査（apply_failed） ----------

@pytest.mark.parametrize("edit", [
    {"old": "    return a * b\n"},                                                    # 現れない
    {"old": "    return ", "new": "    return 0 * "},                               # 2回現れる
    {"old": "    return a + b\n", "new": "    return a + b\n"},                      # 変わらない
    {"file": "src/backend/tests/test_calc.py", "old": "== 5", "new": "== 6"},       # テストコードを書き換える
    {"file": "src/backend/app/test_inline.py", "old": "== 2", "new": "== 3"},      # 製品コードの置き場所の中のテスト
    {"file": "src/backend/conftest.py", "old": "# 根\n", "new": "x = 1\n"},         # 製品コードの範囲の外
    {"file": "src/backend/app/../tests/test_calc.py", "old": "== 5", "new": "== 6"},  # .. でテストコードへ
    {"file": "src/backend/app/missing.py"},                                         # ファイルが無い
])
def test_an_edit_that_cannot_be_applied_is_apply_failed(repo, edit):
    mutant(repo, **edit)
    assert apply(repo) == 0
    got = m(repo)
    assert got["status"] == "apply_failed", got
    assert got["result"]["note"]
    assert (repo / "src" / "backend" / "tests" / "test_calc.py").read_text(encoding="utf-8") == TEST_CALC


# ---------- 前提（変異を当てない状態のテスト） ----------

def test_a_failing_baseline_is_not_a_mutant_result(repo):
    (repo / "src" / "backend" / "tests" / "test_calc.py").write_text(TEST_CALC + "\n\ndef test_broken():\n    assert False\n", encoding="utf-8")
    git(repo, "commit", "-qam", "壊れたテスト")
    mutant(repo)
    assert apply(repo) == 0
    got = m(repo)
    assert got["status"] == "baseline_failed" and any("test_broken" in f["test"] for f in got["result"]["failed"])
    assert rvf(repo)["status"] == "open"


# ---------- 分類 ----------

def test_a_mutant_the_tests_catch_is_killed_and_resolves_the_finding(repo):
    mutant(repo)
    assert apply(repo) == 0
    got = m(repo)
    assert got["status"] == "killed"
    assert any("test_add_UT_100" in f["test"] for f in got["result"]["failed"])
    assert got["result"]["tests"] == ["component:backend"]
    assert got["result"]["base_revision"] == git(repo, "rev-parse", "--short", "HEAD").strip()
    f = rvf(repo)
    assert f["status"] == "resolved" and f["resolved_by_mutant"] == "MUT-001"
    assert load(repo).validate_against_schema(got, "mutant", "mutant") == []


@pytest.mark.parametrize("scope_check", ["広い：共通の呼び出しを変えたので、反例の条件の外も誤る", "反例の前提がコードと違う：分岐が1つ"])
def test_a_killed_mutant_wider_than_the_counterexample_leaves_the_finding_to_a_person(repo, scope_check):
    # 反例より広く壊した変異は、関係ない別のテストに捕まって killed に見えることがある（MT-01 の RVF-138）。
    # 書き手が「一致」と申告したときだけ、指摘を自動で解消する
    mutant(repo, scope_check=scope_check)
    assert apply(repo) == 0
    got = m(repo)
    assert got["status"] == "killed" and "人が確かめる" in got["result"]["note"]
    f = rvf(repo)
    assert f["status"] == "open" and "resolved_by_mutant" not in f


def test_a_mutant_the_tests_miss_survives_and_the_finding_stays_open(repo):
    mutant(repo, old='    return f"n={n}"\n', new='    return f"m={n}"\n')
    assert apply(repo) == 0
    assert m(repo)["status"] == "survived" and m(repo)["result"]["failed"] == []
    assert rvf(repo)["status"] == "open"


def test_a_survivor_the_writer_called_equivalent_is_equivalent_suspected(repo):
    mutant(repo, old='    return f"n={n}"\n', new='    return "n=" + str(n)\n', equivalent_reason="同じ文字列になる")
    assert apply(repo) == 0
    assert m(repo)["status"] == "equivalent_suspected"


def test_a_mutant_that_only_breaks_the_syntax_is_broken(repo):
    mutant(repo, new="    return a +\n")
    assert apply(repo) == 0
    assert m(repo)["status"] == "broken"
    assert rvf(repo)["status"] == "open"


def test_a_crlf_file_takes_an_lf_edit(repo):
    (repo / "src" / "backend" / "app" / "calc.py").write_bytes(CALC.replace("\n", "\r\n").encode("utf-8"))
    git(repo, "commit", "-qam", "CRLF")
    mutant(repo)
    assert apply(repo) == 0
    assert m(repo)["status"] == "killed"


def test_a_mutant_that_hangs_the_tests_is_killed_at_the_limit(repo):
    rules = read_yaml(repo / "tools" / "ledger_rules.yaml")
    rules["mutation"]["test_timeout_seconds"] = 5
    write_yaml(repo / "tools" / "ledger_rules.yaml", rules)
    mutant(repo, new="    import time\n    time.sleep(600)\n    return a + b\n")
    started = time.monotonic()
    assert apply(repo) == 0
    assert time.monotonic() - started < 120
    got = m(repo)
    assert got["status"] == "killed" and "時間" in got["result"]["note"]


def test_each_mutant_runs_on_a_clean_tree(repo):
    # 1件目の編集が作業ツリーに残ると、2件目（テストが捕まえない編集）が killed に見える
    mutant(repo, "MUT-001", "RVF-010")
    mutant(repo, "MUT-002", "RVF-011", old='    return f"n={n}"\n', new='    return f"m={n}"\n')
    assert apply(repo) == 0
    assert (m(repo, "MUT-001")["status"], m(repo, "MUT-002")["status"]) == ("killed", "survived")


def test_tests_that_read_the_components_env_file_see_it_in_every_run(repo):
    # テストが、コンポーネントの .env から値を直接読む構成（git の外のファイルなので、HEAD から作った作業ツリーには無い）。
    # 前提の実行でも、変異ごとの実行（作業ツリーを戻した後）でも、主の作業ツリーと同じ .env が見えること
    (repo / "src" / "backend" / "tests" / "test_env_file.py").write_text(
        "from pathlib import Path\n\n\ndef test_env_file():\n"
        "    assert 'MT_TEST_KEY=from-env' in (Path(__file__).parents[1] / '.env').read_text(encoding='utf-8')\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", ".env を読むテスト")
    env_file = repo / "src" / "backend" / ".env"
    env_file.write_text("MT_TEST_KEY=from-env\n", encoding="utf-8")
    mutant(repo, "MUT-001", "RVF-010")
    mutant(repo, "MUT-002", "RVF-011", old='    return f"n={n}"\n', new='    return f"m={n}"\n')
    assert apply(repo) == 0
    assert (m(repo, "MUT-001")["status"], m(repo, "MUT-002")["status"]) == ("killed", "survived")
    assert not any("test_env_file" in f["test"] for f in m(repo, "MUT-001")["result"]["failed"])
    assert env_file.read_text(encoding="utf-8") == "MT_TEST_KEY=from-env\n" and leftovers(repo) == []


def test_a_stale_bytecode_cache_does_not_hide_a_same_size_mutant(repo):
    # Python は、ソースの更新時刻（秒）と大きさが前の版と同じなら、前の .pyc を使う。変異（a + b → a - b は同じ大きさ）が、
    # 前提の実行と同じ秒に当たると、変異が効かず survived になる（全件の実行で、速い順に1度だけ起きた）。
    # 同じ秒になる状況を、当てた後に更新時刻を元の版に揃えて作る
    mutant(repo)
    mod = load(repo)
    real_apply = mod.cmd_apply_mutants.__globals__["_apply_to_worktree"]

    def same_second(mutant_, product_paths, test_paths):
        target = mod.cmd_apply_mutants.__globals__["WORKTREE_PATH"] / "src" / "backend" / "app" / "calc.py"
        before = target.stat().st_mtime_ns
        problem = real_apply(mutant_, product_paths, test_paths)
        os.utime(target, ns=(before, before))
        return problem

    mod.cmd_apply_mutants.__globals__["_apply_to_worktree"] = same_second
    assert mod.cmd_apply_mutants(argparse.Namespace(feature_id=FEATURE)) == 0
    assert m(repo)["status"] == "killed"


def test_an_unreadable_test_result_is_not_a_survivor(repo):
    # テストの結果（JUnit XML）を読めないことを、「全て通った」と読まない
    mod = load(repo)
    assert mod._classify_run([None], False, False)[0] is None
    assert mod._classify_run([], False, False)[0] == "survived"


# ---------- 主の作業ツリー・後始末 ----------

def test_the_main_tree_is_not_changed_and_nothing_is_left(repo):
    mutant(repo)
    before = (repo / "src" / "backend" / "app" / "calc.py").read_bytes()
    assert apply(repo) == 0
    assert (repo / "src" / "backend" / "app" / "calc.py").read_bytes() == before
    assert git(repo, "status", "--porcelain", "--", "src") == ""
    assert leftovers(repo) == []


def test_uncommitted_product_changes_stop_the_run(repo):
    # 変異は HEAD に当てる。製品コード・テストコードに未コミットの変更があると、結果がどの版のものか分からない
    mutant(repo)
    (repo / "src" / "backend" / "app" / "calc.py").write_text(CALC + "\n# 作業中\n", encoding="utf-8")
    assert apply(repo) == 1
    assert m(repo)["status"] == "queued"


def test_a_live_lock_stops_the_run(repo):
    mutant(repo)
    write_yaml(repo / "runs" / ".mutation.lock", {"pid": os.getpid(), "worktree": "runs/mutation-worktree"})
    assert apply(repo) == 1
    assert m(repo)["status"] == "queued"


def test_a_stale_lock_and_its_worktree_are_cleaned_up(repo):
    mutant(repo)
    git(repo, "worktree", "add", "--detach", "-q", "runs/mutation-worktree", "HEAD")
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    write_yaml(repo / "runs" / ".mutation.lock", {"pid": dead.pid, "worktree": "runs/mutation-worktree"})
    assert apply(repo) == 0
    assert m(repo)["status"] == "killed" and leftovers(repo) == []


# ---------- やり直し ----------

def test_a_current_result_is_not_run_again_but_a_stale_one_is(repo):
    mutant(repo)
    apply(repo)
    ran_at = m(repo)["result"]["ran_at"]
    apply(repo)
    assert m(repo)["result"]["ran_at"] == ran_at                     # HEAD が同じ：やり直さない
    (repo / "src" / "backend" / "tests" / "test_calc.py").write_text(TEST_CALC.replace("add(2, 3) == 5", "add(2, 2) == 4"), encoding="utf-8")
    git(repo, "commit", "-qam", "テストを変えた")
    apply(repo)
    assert m(repo)["result"]["ran_at"] != ran_at                     # HEAD が変わった：やり直す


def test_a_baseline_failure_is_run_again_at_the_same_head_after_the_environment_is_fixed(repo):
    # baseline_failed は環境の問題で、コードは変わらない。直した後に、同じ HEAD でも流し直せること（Human Gate の案内どおり）
    (repo / "src" / "backend" / "tests" / "test_env_file.py").write_text(
        "from pathlib import Path\n\n\ndef test_env_file():\n    assert (Path(__file__).parents[1] / '.env').is_file()\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", ".env が要るテスト")
    mutant(repo)
    assert apply(repo) == 0
    assert m(repo)["status"] == "baseline_failed"
    (repo / "src" / "backend" / ".env").write_text("X=1\n", encoding="utf-8")     # 環境を直す
    assert apply(repo) == 0
    assert m(repo)["status"] == "killed"


def test_a_finding_resolved_by_a_mutant_reopens_when_the_mutant_survives_later(repo):
    mutant(repo, new="    return a * b if a == 2 and b == 3 else a + b\n")
    apply(repo)
    assert (m(repo)["status"], rvf(repo)["status"]) == ("killed", "resolved")
    (repo / "src" / "backend" / "tests" / "test_calc.py").write_text(TEST_CALC.replace("add(2, 3) == 5", "add(2, 2) == 4"), encoding="utf-8")
    git(repo, "commit", "-qam", "テストを弱くした")
    apply(repo)
    assert m(repo)["status"] == "survived"
    f = rvf(repo)
    assert f["status"] == "open" and "resolved_by_mutant" not in f


def test_a_ruling_does_not_carry_over_to_a_new_result(repo):
    # 等価の裁定は、裁定した時点の結果に対するもの。コードが変わってやり直したら、裁定を外して指摘を開き直す（人が見直す）
    mutant(repo, old='    return f"n={n}"\n', new='    return f"m={n}"\n')
    apply(repo)
    assert m(repo)["status"] == "survived"
    mod = load(repo)
    mod._record_ruling(m(repo), "equivalent", "STK-004", "resolved", reason="表示だけ")
    assert rvf(repo)["status"] == "resolved"
    (repo / "src" / "backend" / "tests" / "test_calc.py").write_text(TEST_CALC + "\n", encoding="utf-8")
    git(repo, "commit", "-qam", "テストを変えた")
    apply(repo)
    assert "resolution" not in m(repo)
    f = rvf(repo)
    assert f["status"] == "open" and "resolved_by_mutant" not in f


def test_only_the_latest_attempt_of_a_finding_is_run(repo):
    # 反例より広かった1回目（killed）は、作り直した2回目に置き換わった履歴。コードが変わっても流し直さない
    mutant(repo, "MUT-001", scope_check="広い：両方の分岐を誤らせた", status="killed",
           result={"base_revision": "0000000", "tests": ["component:backend"], "failed": [], "ran_at": "2026-10-18T00:00:00+09:00"})
    mutant(repo, "MUT-002", attempt=2)
    assert apply(repo) == 0
    assert m(repo, "MUT-002")["status"] == "killed"
    assert m(repo, "MUT-001")["result"]["base_revision"] == "0000000"


def test_mutants_of_a_finding_taken_out_of_the_queue_are_not_run(repo):
    mutant(repo)
    finding(repo, action="fix_test_design")
    assert apply(repo) == 0
    assert m(repo)["status"] == "queued"


# ---------- 本物の信号での中断 ----------

HANG_EDIT = ("    import os, pathlib, time\n    pathlib.Path(os.environ['HANG_PID_FILE']).write_text(str(os.getpid()))\n"
             "    time.sleep(600)\n    return a + b\n")


def _wait_for(path: Path, seconds: float = 120) -> str:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists() and path.read_text(encoding="utf-8").strip():
            return path.read_text(encoding="utf-8").strip()
        time.sleep(0.2)
    raise AssertionError(f"{path} が書かれませんでした")


def _gone(pid: int) -> bool:
    # 読み込んだ ledger の関数を使う（ledgerlib を sys.path から取り込むと、先に流れたテストの順序に左右される）
    pid_alive = load(REAL_ROOT)._pid_alive
    for _ in range(100):
        if not pid_alive(pid):
            return True
        time.sleep(0.2)
    return False


CTRL_C = ("import ctypes, sys, threading, time, pathlib, argparse\n"
          "ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)\n"
          "root, pid_file, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])\n"
          "sys.path.insert(0, str(root / 'tools'))\n"
          "from ledgerlib.checks.mutation import cmd_apply_mutants\n"
          "def press():\n"
          "    while not (pid_file.exists() and pid_file.read_text().strip()):\n"
          "        time.sleep(0.1)\n"
          "    time.sleep(1)\n"
          "    ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0)\n"
          "threading.Thread(target=press, daemon=True).start()\n"
          "try:\n"
          "    cmd_apply_mutants(argparse.Namespace(feature_id='FUNC-100'))\n"
          "    out.write_text('returned')\n"
          "except KeyboardInterrupt:\n"
          "    out.write_text('interrupted')\n")


def test_a_real_ctrl_c_stops_the_tests_and_leaves_nothing(repo, tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windowsのコンソールの Ctrl+C の確認")
    mutant(repo, new=HANG_EDIT)
    pid_file, out = tmp_path / "hang.pid", tmp_path / "out.txt"
    env = {**os.environ, "HANG_PID_FILE": str(pid_file)}
    proc = subprocess.Popen([sys.executable, "-c", CTRL_C, str(repo), str(pid_file), str(out)], cwd=repo, env=env,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        # 原因を後から分けられるように、止めた時点の状態を残す（変異を当てたテストが起動したか、Ctrl+C を送ったか。QC-27）
        state = {"テストのpid": pid_file.read_text(encoding="utf-8").strip() if pid_file.exists() else None,
                 "結果の記録": out.read_text(encoding="utf-8") if out.exists() else None}
        raise AssertionError(f"Ctrl+C を送っても、apply-mutants が戻りませんでした（待った時間 180 秒。{state}）")
    hang = int(_wait_for(pid_file))                     # 肯定側：変異を当てたテストが本当に動いていた
    assert out.read_text(encoding="utf-8") == "interrupted"
    assert _gone(hang), f"テストのプロセス（pid {hang}）が、Ctrl+C の後も動いています"
    assert leftovers(repo) == []
    assert m(repo)["status"] == "queued"                # 結果は記録しない
    assert git(repo, "status", "--porcelain", "--", "src") == ""


def test_a_killed_run_is_cleaned_up_by_the_next_run(repo, tmp_path):
    # 強制終了（後始末の処理が走らない）。ロックと作業ツリーが残り、次のコマンドが最初に片付ける
    mutant(repo, new=HANG_EDIT)
    pid_file = tmp_path / "hang.pid"
    env = {**os.environ, "HANG_PID_FILE": str(pid_file)}
    proc = subprocess.Popen([sys.executable, str(repo / "tools" / "ledger.py"), "apply-mutants", FEATURE], cwd=repo, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    hang = int(_wait_for(pid_file))
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/PID", str(proc.pid)], capture_output=True)   # ledger.py だけを止める（後始末は走らない）
    else:
        proc.kill()
    proc.wait(timeout=60)
    subprocess.run(["taskkill", "/F", "/PID", str(hang)], capture_output=True) if sys.platform == "win32" else os.kill(hang, 9)
    assert _gone(hang)
    assert leftovers(repo) != []                       # 肯定側：後始末が走らず、残っている
    mutant(repo)                                         # 同じ変異を、止まる形に書き直して流し直す
    assert apply(repo) == 0
    assert m(repo)["status"] == "killed" and leftovers(repo) == []
