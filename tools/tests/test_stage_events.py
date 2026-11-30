"""段の出入りのイベント（ledger/events/EVT-*.yaml。6b の順5）。

台帳を書き換えたコマンドの前後で、機能・結合テスト計画の段が変わったときに書く（`next` と同じ判定の段）。イベントは派生の記録で、
正本ではない：台帳の判定にも画面にも読み戻さない。書き込みに失敗しても、コマンドの結果は変えない。"""
import ast
import json
import pathlib
import shutil
import sys

import pytest
import yaml

from test_integration_readiness import PLAN, import_plan, ledger, put_feature, repo  # noqa: F401  repo はフィクスチャ
from test_progress_data import put_task

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
SCHEMA = json.loads((TOOLS / "schemas" / "event.schema.json").read_text(encoding="utf-8"))["properties"]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from ledgerlib import scope  # noqa: E402
from ledgerlib.vocab import EVENT_TYPES, IT_STAGES, STAGE_SETS, STAGES  # noqa: E402


@pytest.fixture
def eventful_repo(repo):  # noqa: F811
    """分類の一覧（policy.yaml）を持つ隔離した台帳。隔離した台帳は .claude/ を持たないため、Hook の規則の置き場所を複製する。"""
    hooks = repo / ".claude" / "hooks"
    hooks.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / ".claude" / "hooks", hooks, ignore=shutil.ignore_patterns("__pycache__", "*.log", "logs"), dirs_exist_ok=True)
    return repo


def events(root):
    d = root / "ledger" / "events"
    return [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted(d.glob("EVT-*.yaml"))] if d.exists() else []


# ---- 固定語彙：Schema の enum と vocab.py が同じ ----

def test_schema_vocabulary_matches_vocab_py():
    assert SCHEMA["event_type"]["enum"] == list(EVENT_TYPES)
    assert SCHEMA["stage"]["enum"] == list(dict.fromkeys([*STAGES, *IT_STAGES]))          # 2つの語彙の和集合（重なる名前は1つ）
    assert SCHEMA["stage_set"]["enum"] == list(STAGE_SETS)
    assert set(STAGE_SETS["feature"]) | set(STAGE_SETS["integration"]) == set(SCHEMA["stage"]["enum"])
    assert STAGE_SETS["feature"] is STAGES and STAGE_SETS["integration"] is IT_STAGES


# ---- 書く：前後で段が変わったコマンドだけ、2件 ----

def test_a_stage_change_writes_an_exit_and_an_entry_with_the_same_group(eventful_repo):
    repo = eventful_repo
    r = ledger(repo, "start", "FUNC-101", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    mine = [e for e in events(repo) if e["feature_id"] == "FUNC-101"]
    assert [e["event_type"] for e in mine] == ["stage_exited", "stage_entered"]
    out, inn = mine
    assert out["stage"] != inn["stage"] and out["stage"] == "着手"                             # 着手の前の段から出る
    assert out["stage_set"] == inn["stage_set"] == "feature" and out["command"] == inn["command"] == "start"
    assert out["id"].endswith("-1") and inn["id"].endswith("-2") and out["id"][:-2] == inn["id"][:-2]
    assert out["execution_id"] is None and "段の出入りを" in r.stderr
    nxt = json.loads(ledger(repo, "next", "FUNC-101", "--json").stdout)[0]
    assert inn["stage"] == nxt["stage"]                                                          # イベントの段は、next が今返す段と同じ


def test_a_command_that_does_not_change_any_stage_writes_nothing(eventful_repo):
    repo = eventful_repo
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    assert ledger(repo, "wait-open", "DEV-101-01", "--kind", "task_cancel").returncode == 0     # 台帳を書くが、段は変わらない
    assert events(repo) == []


def test_read_only_commands_write_nothing(eventful_repo):
    repo = eventful_repo
    for args in (("next",), ("show", "feature", "FUNC-101"), ("it-board",)):
        ledger(repo, *args)
    assert events(repo) == []


def test_a_new_integration_plan_writes_an_entry_without_an_exit(eventful_repo):
    repo = eventful_repo
    assert import_plan(repo, PLAN).returncode == 0
    mine = [e for e in events(repo) if e["feature_id"] == "INT-001"]
    assert [e["event_type"] for e in mine] == ["stage_entered"] and mine[0]["stage_set"] == "integration"
    assert mine[0]["stage"] in IT_STAGES and mine[0]["command"] == "import-plan"                  # 前の段が無い（初めて現れた）ので、入るだけ


def test_events_are_valid_against_the_schema_and_ids_are_unique(eventful_repo):
    repo = eventful_repo
    assert ledger(repo, "start", "FUNC-101", "--by", "STK-001").returncode == 0
    assert import_plan(repo, PLAN).returncode == 0
    es = events(repo)
    assert es and len({e["id"] for e in es}) == len(es)
    from ledgerlib.store import validate_against_schema
    for e in es:
        assert validate_against_schema(e, "event", e["id"]) == []


# ---- 失敗してもコマンドの結果は変わらない（失敗を注入して確かめる） ----

def test_a_failure_to_write_events_does_not_change_the_command_result(eventful_repo):
    repo = eventful_repo
    shutil.rmtree(repo / "ledger" / "events", ignore_errors=True)                                 # init が作った空のフォルダを消し、
    (repo / "ledger" / "events").write_text("フォルダの代わりにファイルがある", encoding="utf-8")      # 同じ名前のファイルを置いて、書き込みを失敗させる
    r = ledger(repo, "start", "FUNC-101", "--by", "STK-001")
    assert r.returncode == 0, r.stderr
    assert "段の出入りのイベントを書けませんでした" in r.stderr
    feature = yaml.safe_load((repo / "ledger" / "features" / "FUNC-101.yaml").read_text(encoding="utf-8"))
    assert feature["status"] == "ready"                                                           # 本来の処理は済んでいる


def test_without_the_classification_no_events_are_written_and_nothing_fails(repo):
    r = ledger(repo, "start", "FUNC-101", "--by", "STK-001")      # 隔離した台帳は .claude/ を持たない：分類を読めない＝書かない側に倒れる
    assert r.returncode == 0, r.stderr
    assert events(repo) == [] and "警告" not in r.stderr


# ---- 分類を読む関数 ----

def test_load_non_writing_commands_reads_the_policy_and_returns_none_when_unreadable(tmp_path, monkeypatch):
    assert "show" in scope.load_non_writing_commands() and "start" not in scope.load_non_writing_commands()
    for name, text in (("missing", None), ("broken", "a: [1,\n"), ("no_key", "other: 1\n"), ("wrong_shape", "ledger_command_classes:\n  non_writing: 3\n")):
        path = tmp_path / f"{name}.yaml"
        if text is not None:
            path.write_text(text, encoding="utf-8")
        monkeypatch.setattr(scope, "POLICY_FILE", path)
        assert scope.load_non_writing_commands() is None, name


# ---- 正本（SSoT）：イベントを読み戻して判定に使わない ----

def test_no_module_reads_events_back_except_the_writer():
    # stop_stats.py は、止まるたびの記録を数えて表示するだけ（判定に使わない。6d の 3.5・D8）。判定の側へ漏れないことは下のテスト
    allowed = {"paths.py", "stage_events.py", "stop_stats.py"}
    offenders = []
    for path in sorted((TOOLS / "ledgerlib").rglob("*.py")):
        if path.name in allowed:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and node.value == "event":
                offenders.append(f"{path.relative_to(TOOLS)}:{node.lineno}")
    assert not offenders, f"イベントの種類（\"event\"）を名指しするモジュール：{offenders}。イベントは判定に読み戻さない"


def test_the_stop_stats_that_read_events_are_imported_only_by_the_command_line():
    importers = []
    for path in sorted((TOOLS / "ledgerlib").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("stop_stats"):
                importers.append(path.name)
            elif isinstance(node, ast.Import) and any(a.name.endswith("stop_stats") for a in node.names):
                importers.append(path.name)
    assert importers == ["cli.py"]


def test_the_writer_only_writes_events():
    source = (TOOLS / "ledgerlib" / "reporting" / "stage_events.py").read_text(encoding="utf-8")
    calls = {n.func.id for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not calls & {"_all_entities", "load_entity", "load_yaml"}                              # 台帳もイベントも読み戻さない（段は next の関数から取る）


# ---- 書き込みの途中で失敗したとき、対になる片方だけを残さない ----

def test_a_failure_in_the_second_write_leaves_neither_event_of_the_pair(tmp_path, monkeypatch):
    import types
    from ledgerlib.reporting import stage_events
    from ledgerlib.store import save_yaml

    monkeypatch.setattr(stage_events, "entity_path", lambda kind, entity_id: tmp_path / f"{entity_id}.yaml")
    calls = []

    def flaky_save(path, data):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("disk full")
        save_yaml(path, data)

    monkeypatch.setattr(stage_events, "save_yaml", flaky_save)
    with pytest.raises(OSError):
        stage_events.record_changes({"FUNC-1": ("着手", "feature")}, {"FUNC-1": ("計画づくり", "feature")}, types.SimpleNamespace(command="start"))
    assert len(calls) == 2
    assert list(tmp_path.glob("EVT-*.yaml")) == []              # 出た段だけが残らない


def test_the_writer_takes_the_event_types_from_vocab():
    source = (TOOLS / "ledgerlib" / "reporting" / "stage_events.py").read_text(encoding="utf-8")
    assert '"stage_exited"' not in source and '"stage_entered"' not in source
