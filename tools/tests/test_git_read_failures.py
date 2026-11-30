"""git の読み取りの失敗を、「無い」「変更なし」「合格」として読まないこと（BACKLOG の QC-24）。

git の出力が空なのは、成功して何も無いときと、失敗したときの両方。判定に使う箇所は、終了コードで2つを分け、失敗は止めるか
「確かめられない」と示す。ここでは、各箇所で git を失敗させ（存在しないコミット・壊したパス指定・差し替えた git の呼び出し）、
「無い」と読まないことを確かめる。あわせて、成功したときの読み方（値がある・本当に無い）が変わっていないことも確かめる。
本物の git で、一時ディレクトリの作業ツリーに対して動かす（実ワークスペースを使わない）。
"""
import subprocess
from pathlib import Path

import pytest

from conftest import load_ledger, patch_ledger

mod = load_ledger(Path(__file__).resolve().parents[1] / "ledger.py", "ledger_git_read_failures")

UNKNOWN_REVISION = "0123456789abcdef0123456789abcdef01234567"


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=root, check=True, capture_output=True, encoding="utf-8").stdout.strip()


@pytest.fixture()
def work(tmp_path, monkeypatch):
    """製品コード（src/）とテスト（tests/）を1回コミットした作業ツリー。ledger の REPO_ROOT をここへ向ける。"""
    git(tmp_path, "init", "-q", "-b", "master")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    patch_ledger(monkeypatch, mod, "REPO_ROOT", tmp_path)
    return tmp_path


def fail_git_out(monkeypatch, when):
    """`_git_out` を、when(引数) が真の呼び出しだけ失敗（終了コード128）にする。ほかは本物の git を呼ぶ。"""
    real = mod._git_out

    def fake(*args, **kwargs):
        if when(args):
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: テストで壊した")
        return real(*args, **kwargs)

    patch_ledger(monkeypatch, mod, "_git_out", fake)


# ---------- 共通の部品（gitops） ----------

def test_git_checked_returns_the_output_and_raises_on_failure(work):
    assert mod._git_checked("rev-parse", "--abbrev-ref", "HEAD").strip() == "master"
    with pytest.raises(mod.GitReadError, match="終了コード128"):
        mod._git_checked("diff", f"{UNKNOWN_REVISION}..HEAD")


def test_tracked_files_raise_instead_of_returning_nothing(work, monkeypatch):
    assert mod._tracked_files(["tests/"]) == ["tests/test_app.py"]
    fail_git_out(monkeypatch, lambda args: args[0] == "ls-files")
    with pytest.raises(mod.GitReadError):
        mod._tracked_files(["tests/"])


def test_config_get_tells_a_missing_key_from_a_failure(work, monkeypatch):
    git(work, "config", "--local", "ledger.blindworker", "DEV-1:42")
    assert mod._git_config_get("ledger.blindworker") == "DEV-1:42"
    assert mod._git_config_get("ledger.nothing") == ""                      # キーが無い（終了コード1）は、無い
    fail_git_out(monkeypatch, lambda args: args[:2] == ("config", "--local"))
    with pytest.raises(mod.GitReadError):
        mod._git_config_get("ledger.blindworker")                           # 作業ツリーの中での失敗は、無いと読まない


def test_config_get_outside_a_work_tree_is_empty(tmp_path, monkeypatch):
    patch_ledger(monkeypatch, mod, "REPO_ROOT", tmp_path)                   # git の作業ツリーでない：目印は置けない
    assert mod._git_config_get("ledger.blindworker") == ""


# ---------- 入口（cli）：読めなかったら、理由を出して止める ----------

def _main(monkeypatch, capsys, *argv):
    monkeypatch.setattr("sys.argv", ["ledger.py", *argv])
    with pytest.raises(SystemExit) as stopped:
        mod.main()
    return stopped.value.code, capsys.readouterr().err


def test_the_entry_stops_with_the_reason_when_a_command_cannot_read_git(work, monkeypatch, capsys):
    def unreadable(_args):
        raise mod.GitReadError("git status --porcelain が失敗しました（終了コード128）：fatal: テストで壊した")

    patch_ledger(monkeypatch, mod, "cmd_show", unreadable)
    code, err = _main(monkeypatch, capsys, "show", "task", "DEV-100-01")
    assert code == 1
    assert "テストで壊した" in err and "「無い」「変更なし」とは扱わず" in err


def test_the_entry_warns_when_it_cannot_check_for_a_stopped_run(work, monkeypatch, capsys):
    # 知らせるだけの確認なので止めない。ただし「止まった run は無い」と黙りもしない
    def unreadable():
        raise mod.GitReadError("git config --get ledger.runmarker が失敗しました")

    patch_ledger(monkeypatch, mod, "_run_guard", unreadable)
    patch_ledger(monkeypatch, mod, "cmd_show", lambda _args: 0)
    code, err = _main(monkeypatch, capsys, "show", "task", "DEV-100-01")
    assert code == 0
    assert "確かめられません" in err and "ledger.runmarker" in err


# ---------- テストを外す・戻す（hide） ----------

def test_an_unreadable_blind_marker_stops_instead_of_skipping_the_guard(work, monkeypatch):
    fail_git_out(monkeypatch, lambda args: args[:2] == ("config", "--local"))
    with pytest.raises(mod.BlindWorkerError, match="確かめられません"):
        mod._blind_guard()


def test_unhide_does_not_report_restored_when_tracked_files_cannot_be_read(work, monkeypatch):
    patch_ledger(monkeypatch, mod, "_hidden_patterns", lambda: ["tests/"])
    git(work, "config", "--local", "ledger.blindworker", "DEV-1:42")
    fail_git_out(monkeypatch, lambda args: args[0] == "ls-files")
    with pytest.raises(mod.BlindWorkerError, match="戻ったかを確かめられません"):
        mod._unhide_tests()
    assert git(work, "config", "--local", "--get", "ledger.blindworker") == "DEV-1:42"   # 目印は残す（次のコマンドが、また確かめる）


def test_unhide_clears_a_marker_with_several_values(work, monkeypatch):
    patch_ledger(monkeypatch, mod, "_hidden_patterns", lambda: ["tests/"])
    git(work, "config", "--local", "--add", "ledger.blindworker", "DEV-1:42")
    git(work, "config", "--local", "--add", "ledger.blindworker", "DEV-2:43")   # `--unset` は消せず、終了コード5を返す形
    mod._unhide_tests()
    assert mod._git_config_get("ledger.blindworker") == ""


def test_unhide_reports_a_marker_it_could_not_clear(work, monkeypatch):
    patch_ledger(monkeypatch, mod, "_hidden_patterns", lambda: ["tests/"])
    git(work, "config", "--local", "ledger.blindworker", "DEV-1:42")
    real = mod._git_out

    def unset_does_nothing(*args, **kwargs):
        if "--unset-all" in args:
            return subprocess.CompletedProcess(["git", *args], 0, "", "")
        return real(*args, **kwargs)

    patch_ledger(monkeypatch, mod, "_git_out", unset_does_nothing)
    with pytest.raises(mod.BlindWorkerError, match="目印"):
        mod._unhide_tests()


# ---------- 実行中の目印（run_marker）・run・recover ----------

def test_an_unreadable_run_marker_is_not_read_as_no_run(work, monkeypatch):
    git(work, "config", "--local", "ledger.runmarker", "EXEC-DEV-1-01:42:-")
    assert mod._run_marker()["execution_id"] == "EXEC-DEV-1-01"
    fail_git_out(monkeypatch, lambda args: args[:2] == ("config", "--local"))
    with pytest.raises(mod.GitReadError):
        mod._run_marker()


def test_new_commits_tell_none_from_unknown(work):
    head = git(work, "rev-parse", "HEAD")
    assert mod._new_commits(head) == ""                                     # 本当に無い
    (work / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(work, "commit", "-q", "-am", "worker")
    assert "worker" in mod._new_commits(head)
    assert mod._new_commits(UNKNOWN_REVISION) is None                       # 読めない：「無かった」として cancelled にしない
    assert mod._new_commits(None) is None


def test_recover_lines_tell_empty_from_unreadable(work):
    assert mod._git_lines("status", "--porcelain") == []
    assert mod._git_lines("log", "--oneline", f"{UNKNOWN_REVISION}..master") is None


def _discard(changes, commits):
    return "\n".join(mod._discard_steps("DEV-1-01", {"execution_id": "EXEC-DEV-1-01-01"}, "feature/DEV-1-01", "master",
                                        changes, commits))


def test_recover_discard_steps_keep_what_could_not_be_read(work):
    # 読めた・本当に無い：退避用の枝を作らない。枝が無いので、消す手順も出さない
    nothing = _discard([], [])
    assert "git switch -c" not in nothing and "git branch -d" not in nothing and "git branch -D" not in nothing
    # 読めない（None）は「有る」として、退避用の枝に残す手順を出す（「無い」として飛ばさない）
    unknown = _discard(None, None)
    assert "git switch -c recover/EXEC-DEV-1-01-01" in unknown and "git add -A" in unknown
    assert "stash" not in unknown


def test_recover_discard_steps_show_the_branch_removal_when_its_existence_cannot_be_read(work, monkeypatch):
    git(work, "branch", "feature/DEV-1-01")
    assert "git branch -d feature/DEV-1-01" in _discard([], [])                    # 有る・新しいコミットなし：-d
    fail_git_out(monkeypatch, lambda args: args[:2] == ("rev-parse", "--verify"))
    git(work, "branch", "-D", "feature/DEV-1-01")
    assert "git branch -d feature/DEV-1-01" in _discard([], [])                    # 読めない：無いとせず、消す手順を出す


# ---------- 品質のパック ----------

def test_quality_pack_stops_when_the_diff_cannot_be_read(work, monkeypatch):
    patch_ledger(monkeypatch, mod, "QUALITY_PACK_DIR", work / "pack")
    patch_ledger(monkeypatch, mod, "_review_component_dirs", lambda: ["src"])
    with pytest.raises(mod.GitReadError):
        mod._build_quality_pack("FUNC-100", {}, UNKNOWN_REVISION, "手指定")


# ---------- 結合テストの合格（合格の後に製品コードが変わったか） ----------

def _passed(revision):
    tc = {"id": "IT-001", "execution_result": "passed"}
    if revision is not None:
        tc["executed_revision"] = revision
    return tc


@pytest.fixture()
def ctx():
    return {"product_paths": ["src/**"]}


def test_a_pass_at_the_current_code_has_no_rerun_reason(work, ctx):
    assert mod._rerun_reason(_passed(git(work, "rev-parse", "HEAD")), ctx) is None


def test_a_change_after_the_pass_needs_a_rerun(work, ctx):
    head = git(work, "rev-parse", "HEAD")
    (work / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(work, "commit", "-q", "-am", "fix")
    assert "変わった" in mod._rerun_reason(_passed(head), ctx)


def test_a_change_outside_the_product_code_keeps_the_pass(work, ctx):
    head = git(work, "rev-parse", "HEAD")
    (work / "tests" / "test_app.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    git(work, "commit", "-q", "-am", "test only")
    assert mod._rerun_reason(_passed(head), ctx) is None


@pytest.mark.parametrize("revision", [None, "", "HEAD"])
def test_a_pass_without_its_commit_is_not_a_pass(work, ctx, revision):
    # "HEAD" で記録すると、git diff HEAD は「まだコミットしていない変更」しか見ず、合格の後のコミットを見逃す
    assert "記録されていない" in mod._rerun_reason(_passed(revision), ctx)


def test_a_commit_git_cannot_find_is_not_a_pass(work, ctx):
    assert "確かめられない" in mod._rerun_reason(_passed(UNKNOWN_REVISION), ctx)


def test_without_product_paths_a_pass_cannot_be_judged(work):
    reason = mod._rerun_reason(_passed(git(work, "rev-parse", "HEAD")), {"product_paths": []})
    assert "product_code_paths" in reason


def test_a_pass_that_cannot_be_judged_is_shown_as_rerun(work, ctx, monkeypatch):
    patch_ledger(monkeypatch, mod, "_test_case_waits", lambda _tc, _ctx: [])
    assert mod._test_case_state(_passed(UNKNOWN_REVISION), ctx) == "rerun"
    assert mod._test_case_state(_passed(git(work, "rev-parse", "HEAD")), ctx) == "pass"
