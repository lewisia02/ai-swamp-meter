# 環境の確認の導出（checks/env_derive.py）と ledger.py check-env の回帰テスト。
#
# 「何も起きない」が正常な仕組みなので、わざと動かない入力で反応することを先に確かめ、その後に通る入力を確かめる。
# 導出の鍵は「cwd と、起動の道具の後ろの実際の道具」。先頭のコマンド（npx・python）で比べると、欠けている確認が消える。
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import TOOLS_DIR, copy_tools, load_ledger

REAL_ROOT = TOOLS_DIR.parent

MISSING_TOOL = "zz-no-such-tool-for-check-env"


@pytest.fixture()
def repo(tmp_path):
    copy_tools(tmp_path / "tools")
    (tmp_path / ".claude" / "hooks").mkdir(parents=True)
    shutil.copy(REAL_ROOT / ".claude" / "hooks" / "check_environment.py", tmp_path / ".claude" / "hooks" / "check_environment.py")
    (tmp_path / "comp").mkdir()
    return tmp_path


def _write_scope(root: Path, components: dict, environment_checks: list | None = None) -> None:
    scope = {"test_runner": {"default_component": next(iter(components)), "components": components}}
    if environment_checks is not None:
        scope["environment_checks"] = environment_checks
    (root / "project_scope.yaml").write_text(yaml.safe_dump(scope, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _derive(root: Path, components: dict, stages, environment_checks=None):
    _write_scope(root, components, environment_checks)
    mod = load_ledger(root / "tools" / "ledger.py")
    return mod.derive(mod._load_project_scope(), root, stages)


def _check_env(root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "tools" / "ledger.py"), "check-env", *args], cwd=root, capture_output=True,
                          encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1", **(env or {})})


def _names(items) -> list[str]:
    return [i["name"] for i in items]


# --- 道具の取り出し ------------------------------------------------------------------------


@pytest.mark.parametrize("argv, expected", [
    (["npx", "eslint", "--max-warnings", "0", "."], (["npx", "eslint"], "eslint")),
    (["npx", "--no", "--", "tsc", "--noEmit"], (["npx", "tsc"], "tsc")),
    (["python", "-m", "mypy", "."], (["python", "-m", "mypy"], "mypy")),
    (["python3", "scripts/adapter.py", "refs"], (["python3", "scripts/adapter.py"], "scripts/adapter.py")),
    (["C:/py/python.exe", "-m", "pytest", "tests/"], (["C:/py/python.exe", "-m", "pytest"], "pytest")),
    (["node", "e2e/run.mjs", "--list"], (["node", "e2e/run.mjs"], "e2e/run.mjs")),
    (["uv", "run", "ruff", "check"], (["uv", "run", "ruff"], "ruff")),
    (["ruff", "check", "."], (["ruff"], "ruff")),
])
def test_tool_is_the_one_after_the_launcher(repo, argv, expected):
    mod = load_ledger(repo / "tools" / "ledger.py")
    assert mod.tool_of(argv) == expected


@pytest.mark.parametrize("argv", [["python", "-c", "import x"], [], ["npx"], ["node"]])
def test_tool_cannot_be_taken(repo, argv):
    mod = load_ledger(repo / "tools" / "ledger.py")
    assert mod.tool_of(argv) is None


# --- 存在の段 ---------------------------------------------------------------------------------------


def test_presence_checks_every_tool_once_and_npx_without_downloading(repo):
    comp = {"cwd": "comp", "commands": {
        "lint": ["npx", "eslint", "."], "type_check": ["npx", "tsc", "--noEmit"], "unit_test": ["npx", "vitest", "run", "{junit}"],
        "test_collection": ["npx", "vitest", "list"]}}

    items, static = _derive(repo, {"front": comp}, ["presence"])

    assert static == []
    assert {i["name"]: i["run"] for i in items} == {
        "front：eslint（存在）": ["npx", "--no", "--", "eslint", "--version"],
        "front：tsc（存在）": ["npx", "--no", "--", "tsc", "--version"],
        "front：vitest（存在）": ["npx", "--no", "--", "vitest", "--version"],
    }
    assert {i["cwd"] for i in items} == {"comp"}


def test_handwritten_check_suppresses_only_the_same_tool_in_the_same_cwd(repo):
    """先頭のコマンド（npx・python）が同じでも、道具が違えば消さない（frontend・backend を同じ道具の起動で分ける構成）。"""
    comp = {"cwd": "comp", "commands": {"lint": ["npx", "eslint", "."], "unit_test": ["npx", "vitest", "run", "{junit}"],
                                        "type_check": ["python", "-m", "mypy", "."]}}
    handwritten = [{"name": "手書きの vitest", "cwd": "comp", "run": ["npx", "vitest", "--version"]},
                   {"name": "手書きの python -c", "cwd": "comp", "run": ["python", "-c", "import mypy"]},
                   {"name": "別の場所の eslint", "cwd": "other", "run": ["npx", "eslint", "--version"]}]

    items, _ = _derive(repo, {"c": comp}, ["presence"], handwritten)

    assert sorted(_names(items)) == ["c：eslint（存在）", "c：mypy（存在）"]


def test_same_tool_in_two_components_of_the_same_cwd_is_checked_once(repo):
    a = {"cwd": "comp", "commands": {"lint": ["npx", "eslint", "."]}}
    b = {"cwd": "comp", "commands": {"lint": ["npx", "eslint", "e2e"]}}

    items, _ = _derive(repo, {"a": a, "b": b}, ["presence"])

    assert _names(items) == ["a：eslint（存在）"]


def test_script_must_exist_and_its_launcher_is_checked_in_the_component_cwd(repo):
    (repo / "comp" / "run.mjs").write_text("", encoding="utf-8")
    comp = {"cwd": "comp", "commands": {"integration_test": ["node", "run.mjs", "{junit}"],
                                        "symbol_index": ["python", "scripts/missing_adapter.py", "symbols"]}}

    items, static = _derive(repo, {"c": comp}, ["presence"])

    assert [(f[0], f[1]) for f in static] == [("c：scripts/missing_adapter.py（存在）", "symbol_index のスクリプトがありません（. からの相対）")]
    assert {i["name"]: (i["cwd"], i["run"]) for i in items} == {
        "c：node（存在）": ("comp", ["node", "--version"]),
        "c：python（存在）": ("comp", ["python", "--version"]),   # 変換器も、実行ファイルは作業場所の .venv から引く
    }


def test_shared_test_setup_paths_must_exist(repo):
    (repo / "comp" / "tests").mkdir()
    (repo / "comp" / "tests" / "conftest.py").write_text("", encoding="utf-8")
    comp = {"cwd": "comp", "commands": {"lint": ["ruff", "check", "."]}, "shared_test_setup": [
        {"path": "tests/conftest.py", "for": ["unit_test"]}, {"path": "tests/integration/conftest.py"}, {"for": ["unit_test"]}]}

    _, static = _derive(repo, {"c": comp}, ["presence"])

    assert [(f[0], f[1]) for f in static] == [
        ("c：テストの共通の準備（tests/integration/conftest.py）", "ファイルがありません"),
        ("c：テストの共通の準備", "宣言の形が違います（path がありません）"),
    ]


def test_component_without_commands_is_undefined_unless_a_reason_is_given(repo):
    _, static = _derive(repo, {"c": {"cwd": "comp"}}, ["presence"])
    assert [(f[0], f[1]) for f in static] == [("c：使う道具", "未定義（commands がありません）")]

    _, static = _derive(repo, {"c": {"cwd": "comp", "env_checks_waiver": "ドキュメントだけのコンポーネント"}}, ["presence"])
    assert static == []


# --- 動作・依存サービス・結果の取り方 -----------------------------------------------------------------


def test_operation_runs_test_collection_with_the_resolved_test_env(repo, monkeypatch):
    monkeypatch.setenv("CHECK_ENV_SRC_URL", "from-os")
    comp = {"cwd": "comp", "test_env": {"DATABASE_URL": "CHECK_ENV_SRC_URL", "OTHER": "CHECK_ENV_UNSET_NAME"},
            "commands": {"test_collection": ["python", "-m", "pytest", "--collect-only"]}}

    items, _ = _derive(repo, {"c": comp}, ["operation"])

    assert len(items) == 1
    assert items[0]["run"] == ["python", "-m", "pytest", "--collect-only"]
    assert items[0]["env"] == {"DATABASE_URL": "from-os"}     # 解決できない OTHER は渡さない（services が報告する）


def test_services_reports_names_that_resolve_nowhere(repo, monkeypatch):
    monkeypatch.setenv("CHECK_ENV_FROM_OS", "x")
    monkeypatch.delenv("CHECK_ENV_FROM_DOTENV", raising=False)
    monkeypatch.delenv("CHECK_ENV_NOWHERE", raising=False)
    monkeypatch.delenv("CHECK_ENV_REQ_NOWHERE", raising=False)
    (repo / "comp" / ".env").write_text("CHECK_ENV_FROM_DOTENV=secret-value\n", encoding="utf-8")
    comp = {"cwd": "comp", "commands": {"lint": ["ruff"]},
            "test_env": {"A": "CHECK_ENV_FROM_OS", "B": "CHECK_ENV_FROM_DOTENV", "C": "CHECK_ENV_NOWHERE"},
            "requires": {"env": ["CHECK_ENV_REQ_NOWHERE"], "services": [{"name": "DB", "tcp": {"host": "localhost", "port": 1}}],
                         "checks": [{"name": "汎用", "run": ["python", "-c", "pass"]}]}}

    items, static = _derive(repo, {"c": comp}, ["services"])

    assert [(f[0], f[1]) for f in static] == [
        ("c：環境変数 CHECK_ENV_NOWHERE", "OS環境変数にも comp/.env にもありません（test_env）"),
        ("c：環境変数 CHECK_ENV_REQ_NOWHERE", "OS環境変数にも comp/.env にもありません（requires.env）"),
    ]
    assert all("secret-value" not in str(f) for f in static)
    assert items == [{"name": "DB", "tcp": {"host": "localhost", "port": 1}, "fix": ""},
                     {"name": "汎用", "run": ["python", "-c", "pass"], "cwd": "comp"}]


def test_result_requires_the_junit_placeholder(repo):
    comp = {"cwd": "comp", "commands": {"unit_test": ["pytest", "tests/"], "integration_test": ["pytest", "it/", "--junitxml={junit}"]}}

    _, static = _derive(repo, {"c": comp}, ["result"])

    assert [f[0] for f in static] == ["c：unit_test の結果（結果の取り方）"]


# --- ledger.py check-env（実際に流す） -------------------------------------------------------------


def test_check_env_reacts_to_a_missing_tool_first(repo):
    _write_scope(repo, {"c": {"cwd": "comp", "commands": {"lint": [MISSING_TOOL, "."]}}})

    proc = _check_env(repo)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert f"c：{MISSING_TOOL}（存在）" in proc.stdout
    brief = _check_env(repo, "--stage", "presence", "--derived-only", "--brief")
    assert brief.returncode == 1
    rows = [line.split("\t") for line in brief.stdout.splitlines()]
    assert [r[0] for r in rows] == [f"c：{MISSING_TOOL}（存在）"] and all(len(r) == 3 for r in rows)


def test_check_env_passes_when_everything_works(repo):
    _write_scope(repo, {"c": {"cwd": "comp", "commands": {"lint": [sys.executable, "-m", "pip", "check"],
                                                          "test_collection": [sys.executable, "-c", "pass"]}}})

    proc = _check_env(repo)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "すべての段で動きます" in proc.stdout
    assert _check_env(repo, "--brief").stdout == ""


def test_check_env_operation_fails_when_collection_fails(repo):
    _write_scope(repo, {"c": {"cwd": "comp", "commands": {"test_collection": [sys.executable, "-c", "import sys; sys.exit(4)"]}}})

    proc = _check_env(repo, "--stage", "operation")

    assert proc.returncode == 1
    assert "c：テストの収集（動作）：終了コード4" in proc.stdout


EXIT = [sys.executable, "-c"]


@pytest.mark.parametrize("code, no_tests, passes", [
    (5, 5, True),        # テストが0件（pytest の no tests collected）：収集は動いた
    (5, None, False),    # 宣言が無ければ、0以外は不合格のまま
    (4, 5, False),       # 宣言した終了コード以外は不合格（収集の失敗・使い方の誤り）
    (1, 5, False),
])
def test_operation_accepts_the_declared_no_tests_exit_code_only(repo, code, no_tests, passes):
    comp = {"cwd": "comp", "commands": {"test_collection": EXIT + [f"import sys; sys.exit({code})"]}}
    if no_tests is not None:
        comp["no_tests_exit_code"] = no_tests
    _write_scope(repo, {"c": comp})

    proc = _check_env(repo, "--stage", "operation")

    assert (proc.returncode == 0) is passes, proc.stdout
    assert (f"c：テストの収集（動作）：終了コード{code}" in proc.stdout) is not passes


@pytest.mark.parametrize("value", [0, "5", True, [5]])
def test_wrong_no_tests_exit_code_is_reported(repo, value):
    _write_scope(repo, {"c": {"cwd": "comp", "no_tests_exit_code": value,
                              "commands": {"test_collection": EXIT + ["import sys; sys.exit(5)"]}}})

    proc = _check_env(repo, "--stage", "operation")

    assert proc.returncode == 1
    assert "no_tests_exit_code は0以外の整数にしてください" in proc.stdout


def test_real_pytest_without_tests_passes_with_the_python_profile(repo):
    """実物：テストの無いフォルダで、Python のプロファイルの収集のコマンドが終了コード5を返し、宣言で合格になる。"""
    profile = yaml.safe_load((TOOLS_DIR / "env_profiles" / "python.yaml").read_text(encoding="utf-8"))
    (repo / "comp" / "tests").mkdir()
    collection = [sys.executable if a == "python" else a for a in profile["commands"]["test_collection"]]
    _write_scope(repo, {"c": {"cwd": "comp", "commands": {"test_collection": collection}}})
    assert "終了コード5" in _check_env(repo, "--stage", "operation").stdout          # 宣言が無いと落ちる（反応の確認）

    _write_scope(repo, {"c": {"cwd": "comp", "commands": {"test_collection": collection},
                              "no_tests_exit_code": profile["no_tests_exit_code"]}})
    assert _check_env(repo, "--stage", "operation").returncode == 0


def test_run_gate_stops_on_derived_presence_and_services_only(repo, monkeypatch):
    """run の前は、存在と依存サービスで止める。動作・結果の取り方・未定義では止めない（構想 6節の 7、4.4 の 6）。"""
    monkeypatch.delenv("CHECK_ENV_NOWHERE", raising=False)
    cases = [
        ({"c": {"cwd": "comp", "commands": {"lint": [MISSING_TOOL, "."]}}}, f"c：{MISSING_TOOL}（存在）"),
        ({"c": {"cwd": "comp", "commands": {"lint": [sys.executable, "-m", "pip"]}, "test_env": {"X": "CHECK_ENV_NOWHERE"}}},
         "c：環境変数 CHECK_ENV_NOWHERE"),
        ({"c": {"cwd": "comp", "commands": {}}}, None),                                                       # 未定義
        ({"c": {"cwd": "comp", "commands": {"test_collection": [sys.executable, "-c", "import sys; sys.exit(4)"]}}}, None),  # 動作
        ({"c": {"cwd": "comp", "commands": {"unit_test": [sys.executable, "-c", "pass"]}}}, None),            # 結果の取り方
    ]
    for components, expected in cases:
        _write_scope(repo, components)
        mod = load_ledger(repo / "tools" / "ledger.py")
        report = mod._environment_report()
        if expected is None:
            assert report is None, (components, report)
        else:
            assert report is not None and expected in report, (components, report)


def test_session_start_hook_reports_the_derived_presence(repo):
    _write_scope(repo, {"c": {"cwd": "comp", "commands": {"lint": [MISSING_TOOL, "."]}}}, environment_checks=[])
    hook = load_hook(repo)

    failures, _ = hook.collect(repo)

    assert [f[0] for f in failures if "（存在）" in f[0]] == [f"c：{MISSING_TOOL}（存在）"]


# --- 作業場所がまだ無いコンポーネント ------------------------------------------------------------
# init-scope はプロジェクトのはじめに仮の src/<名前> を書く。作業場所はコーディング工程で作られる。


FRESH = {"web": {"cwd": "src/web", "commands": {"lint": ["npx", "eslint", "."], "test_collection": ["npx", "vitest", "list"],
                                                "unit_test": ["npx", "vitest", "run"]},
                 "shared_test_setup": [{"path": "tests/setup.ts"}],
                 "requires": {"services": [{"name": "DB", "tcp": {"host": "localhost", "port": 1}}]}},
         "tool": {"cwd": "src/tool"}}


def test_missing_workdir_is_one_failure_instead_of_one_per_tool(repo):
    items, static = _derive(repo, FRESH, ["presence", "operation", "services", "result"])

    assert [(f[0], f[1]) for f in static] == [
        ("web：作業場所", "まだありません（src/web）"),
        ("web：unit_test の結果（結果の取り方）", "コマンドに {junit} がありません（テストごとの結果を読めません）"),  # 作業場所が無くても確かめる
        ("tool：作業場所", "まだありません（src/tool）"),
        ("tool：使う道具", "未定義（commands がありません）"),          # check-env は今までどおり未定義を知らせる（構想 4.4 の 6）
    ]
    assert "コーディング工程の開発ルール" in static[0][2] and "eslint を入れる" not in static[0][2]
    assert _names(items) == ["DB"]       # 作業場所で動かす項目（存在・収集）は出さない。TCP は作業場所に関係なく確かめる


def test_missing_workdir_is_reported_once_in_the_first_stage_asked(repo):
    _, static = _derive(repo, FRESH, ["operation"])
    assert [f[0] for f in static if f[0].endswith("作業場所")] == ["web：作業場所", "tool：作業場所"]
    _, static = _derive(repo, FRESH, ["services", "result"])
    assert not [f for f in static if f[0].endswith("作業場所")]


def test_check_env_shows_a_missing_workdir_once_across_the_stages(repo):
    """check-env は段ごとに導く。作業場所が無いことは、最初の段（存在）にだけ出す。"""
    _write_scope(repo, {"web": FRESH["web"]})
    proc = _check_env(repo, "--derived-only")
    assert proc.stdout.count("web：作業場所：まだありません（src/web）") == 1, proc.stdout
    assert "web：テストの収集" not in proc.stdout
    assert _check_env(repo, "--derived-only", "--stage", "operation").stdout.count("web：作業場所") == 1


def test_existing_workdir_is_checked_as_before(repo):
    """反応の確認：作業場所を作ると、道具ごとの項目に戻る（作業場所の有無だけで分けている）。"""
    (repo / "src" / "web").mkdir(parents=True)
    items, static = _derive(repo, {"web": FRESH["web"]}, ["presence"])
    assert _names(items) == ["web：eslint（存在）", "web：vitest（存在）"]
    assert [f[0] for f in static] == ["web：テストの共通の準備（tests/setup.ts）"]


def test_session_start_skips_components_without_workdir_only(repo):
    _write_scope(repo, {**FRESH, "c": {"cwd": "comp", "commands": {"lint": [MISSING_TOOL, "."]}}})
    mod = load_ledger(repo / "tools" / "ledger.py")

    items, static = mod.derive(mod._load_project_scope(), repo, ["presence"], skip_missing_workdir=True)

    assert _names(items) == [f"c：{MISSING_TOOL}（存在）"] and static == []
    assert mod.missing_workdirs(mod._load_project_scope(), repo) == ["web", "tool"]


def test_check_env_brief_names_the_skipped_components_on_a_line_of_its_own(repo):
    _write_scope(repo, FRESH)
    proc = _check_env(repo, "--stage", "presence", "--derived-only", "--brief", "--skip-missing-workdir")
    assert proc.returncode == 0, proc.stdout + proc.stderr          # 確かめなかったものは不合格ではない
    assert proc.stdout.splitlines() == ["作業場所なし\tweb・tool"]

    _write_scope(repo, {**FRESH, "c": {"cwd": "comp", "commands": {"lint": [MISSING_TOOL, "."]}}})
    proc = _check_env(repo, "--stage", "presence", "--derived-only", "--brief", "--skip-missing-workdir")
    assert proc.returncode == 1
    assert [line.count("\t") for line in proc.stdout.splitlines()] == [2, 1]

    proc = _check_env(repo, "--stage", "presence", "--derived-only", "--brief")      # 印が無ければ、今までどおり知らせる
    assert "web：作業場所\tまだありません（src/web）" in proc.stdout and "作業場所なし" not in proc.stdout


def test_skipping_without_brief_is_refused_rather_than_read_as_a_full_pass(repo):
    """全体の表示には「作業場所なし」の行が無い。飛ばしたまま「すべての段で動きます」と出さない。"""
    _write_scope(repo, {"web": FRESH["web"]}, environment_checks=[])
    proc = _check_env(repo, "--derived-only", "--stage", "presence", "--skip-missing-workdir")
    assert proc.returncode == 1 and "--brief と一緒に" in proc.stderr and "動きます" not in proc.stdout, proc.stdout + proc.stderr
    proc = subprocess.run([sys.executable, str(repo / "tools" / "ledger.py"), "check-adapters", "--skip-missing-workdir"], cwd=repo,
                          capture_output=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1"})
    assert proc.returncode == 1 and "--brief と一緒に" in proc.stderr and "web" not in proc.stdout, proc.stdout + proc.stderr


def test_run_gate_stops_on_a_missing_workdir(repo):
    _write_scope(repo, {"web": FRESH["web"]})
    report = load_ledger(repo / "tools" / "ledger.py")._environment_report()
    assert report is not None and "web：作業場所：まだありません（src/web）" in report


def test_check_adapters_skips_components_without_workdir_only_when_asked(repo):
    _write_scope(repo, {**FRESH, "c": {"cwd": "comp", "commands": {"lint": ["ruff"]}}})

    def run(*a: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(repo / "tools" / "ledger.py"), "check-adapters", "--brief", *a], cwd=repo,
                              capture_output=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1"})

    assert [line.split("：")[0] for line in run().stdout.splitlines()] == ["web", "tool", "c"]
    assert [line.split("：")[0] for line in run("--skip-missing-workdir").stdout.splitlines()] == ["c"]


def test_session_start_hook_gives_a_note_not_a_failure_for_missing_workdirs(repo, monkeypatch, capsys):
    hook = load_hook(repo)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    _write_scope(repo, FRESH, environment_checks=[{"name": "手書き", "cwd": "src/missing", "run": ["python", "--version"]}])

    hook.main()
    out = json.loads(capsys.readouterr().out)

    context = out["hookSpecificOutput"]["additionalContext"]
    assert "手書き：実行する場所がありません" in out["systemMessage"]       # 手書きの項目は今までどおり（反応の確認を兼ねる）
    assert "1件、動きません" in out["systemMessage"] and "注記" not in out["systemMessage"]
    assert "（web・tool）は、使う道具と変換器を確かめていません" in context and "変換器が足りません" not in context

    _write_scope(repo, FRESH, environment_checks=[])
    hook.main()
    out = json.loads(capsys.readouterr().out)
    assert "systemMessage" not in out                                # 注記だけ：ユーザー向けの表示は出さない
    assert "動きません" not in out["hookSpecificOutput"]["additionalContext"]   # CLAUDE.md の「最初の返答で伝える」の対象にならない

    (repo / "src" / "web").mkdir(parents=True)                         # 作業場所ができると、確かめる
    (repo / "src" / "tool").mkdir(parents=True)
    hook.main()
    out = json.loads(capsys.readouterr().out)
    assert "web：eslint（存在）" in out["systemMessage"] and "tool：使う道具" in out["systemMessage"]
    assert "変換器が足りません" in out["systemMessage"] and "注記" not in out["hookSpecificOutput"]["additionalContext"]


def test_the_skipped_line_tag_is_the_same_in_the_hook_and_ledger(repo):
    assert load_hook(repo).SKIPPED_WORKDIR_TAG == load_ledger(repo / "tools" / "ledger.py").SKIPPED_WORKDIR_TAG


def load_hook(root: Path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"hook_{abs(hash(str(root)))}", root / ".claude" / "hooks" / "check_environment.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
