# tester・integration-tester の依頼文に載る「テストの共通の準備」の節（環境準備フェーズの実行計画 順1）の回帰テスト。
#
# 置き場は project_scope.yaml の test_runner.components.<component>.shared_test_setup（{path, for, use}）。
# tester（単体）には for に unit_test がある項目だけ、integration-tester（結合の後付け）には integration_test がある項目だけを渡す。
# for の無い項目は両方に渡す。形の違う項目・別のコンポーネントの項目・Dev Task の Worker には渡さない。
import pytest

from conftest import load_ledger
from test_reopen_test_task import DEV, TST, UT, _setup, _test_task, repo, write_yaml  # noqa: F401

SECTION = "## テストの共通の準備"

UNIT = {"path": "tests/conftest.py", "for": ["unit_test"], "use": "単体テスト用DB：savepoint_session を引く"}
INTEG = {"path": "tests/integration/conftest.py", "for": ["integration_test"], "use": "結合テスト用DB：db_session"}
BOTH = {"path": "tests/helpers.py", "use": "時刻の固定"}


def _scope(repo, backend_entries, frontend_entries=None):
    components = {"backend": {"cwd": "src/backend", "commands": {}}, "frontend": {"cwd": "src/frontend", "commands": {}}}
    if backend_entries is not None:
        components["backend"]["shared_test_setup"] = backend_entries
    if frontend_entries is not None:
        components["frontend"]["shared_test_setup"] = frontend_entries
    write_yaml(repo / "project_scope.yaml", {"test_runner": {"default_component": "backend", "components": components}})


def _pack(repo, agent="tester", **task_changes):
    task = _test_task("ready")
    task.update(task_changes)
    _setup(repo, test_task=task)
    mod = load_ledger(repo / "tools" / "ledger.py", f"ledger_shared_setup_{abs(hash(str(repo)))}_{agent}_{len(task_changes)}")
    task = mod.load_entity("task", DEV if agent == "dev-worker" else TST)
    return mod._build_context_pack(task, [], agent, [mod.load_entity("test_case", UT)])


def _listed_paths(prompt: str) -> list[str]:
    """節の中の箇条書きから、載ったパスだけを取り出す（並びも含めて断言するため）。"""
    section = prompt.split(SECTION)[1].split("\n## ")[0]
    return [line.split("`")[1] for line in section.splitlines() if line.startswith("- `")]


def test_tester_gets_only_the_unit_entries_and_their_use(repo):
    _scope(repo, [UNIT, INTEG])

    prompt = _pack(repo)

    assert _listed_paths(prompt) == ["tests/conftest.py"]
    assert "savepoint_session" in prompt
    assert "db_session" not in prompt
    assert "problems" in prompt.split(SECTION)[1].split("\n## ")[0]       # 足りないときは書き写さず報告する


def test_integration_tester_on_retrofit_gets_only_the_integration_entries(repo):
    _scope(repo, [UNIT, INTEG])

    prompt = _pack(repo, agent="integration-tester", test_mode="retrofit")

    assert "## 進め方：後付け" in prompt
    assert _listed_paths(prompt) == ["tests/integration/conftest.py"]
    assert "savepoint_session" not in prompt


def test_entry_without_for_goes_to_both_kinds(repo):
    _scope(repo, [UNIT, BOTH])

    assert _listed_paths(_pack(repo)) == ["tests/conftest.py", "tests/helpers.py"]
    assert _listed_paths(_pack(repo, agent="integration-tester", test_mode="retrofit")) == ["tests/helpers.py"]


@pytest.mark.parametrize("entries", [None, [], "tests/conftest.py", [INTEG]])
def test_no_section_when_nothing_applies(repo, entries):
    _scope(repo, entries)

    assert SECTION not in _pack(repo)


def test_malformed_entries_are_not_listed(repo):
    _scope(repo, [{"for": ["unit_test"], "use": "パスが無い"}, {"path": "  ", "for": ["unit_test"]},
                  {"path": "tests/bad_for.py", "for": "unit_test"}, "tests/str_entry.py", UNIT])

    assert _listed_paths(_pack(repo)) == ["tests/conftest.py"]


def test_entries_of_another_component_are_not_listed(repo):
    _scope(repo, [UNIT], frontend_entries=[{"path": "src/setup.ts", "for": ["unit_test"]}])

    assert _listed_paths(_pack(repo, component="frontend")) == ["src/setup.ts"]
    assert _listed_paths(_pack(repo, component="backend")) == ["tests/conftest.py"]


def test_dev_worker_never_gets_the_section(repo):
    _scope(repo, [UNIT, BOTH])

    assert SECTION not in _pack(repo, agent="dev-worker")
