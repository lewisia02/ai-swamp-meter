"""許される次の一手と止める理由（domain/next_move.py と `ledger.py next`）。

判定の中身（段・種類）は test_progress_data.py が画面のデータで確かめる。ここでは、止める理由のコード、語彙の置き場所、
`next` が読むだけであることを確かめる。"""
import ast
import hashlib
import json
import pathlib

import pytest
import yaml

from test_integration_readiness import PLAN, import_plan, ledger, put_feature, repo  # noqa: F401  repo はフィクスチャ
from test_progress_data import put, put_task

from approval_cli_options import all_subcommands
from conftest import seed_fact_check

TOOLS = pathlib.Path(__file__).resolve().parents[1]
NEXT_MOVE_PY = TOOLS / "ledgerlib" / "domain" / "next_move.py"
PROGRESS_PY = TOOLS / "ledgerlib" / "reporting" / "progress.py"
VOCAB_PY = TOOLS / "ledgerlib" / "vocab.py"
GATES_PY = TOOLS / "ledgerlib" / "domain" / "gates.py"


def next_rows(root, *args):
    r = ledger(root, "next", *args, "--json")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def row_of(root, fid):
    (row,) = next_rows(root, fid)
    return row


def ledger_digest(root):
    """ledger/ の全ファイルの中身の指紋。読むだけのコマンドが、台帳を変えていないことの確認に使う。"""
    h = hashlib.sha256()
    for p in sorted((root / "ledger").rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


# ---- 止める理由のコード：止める種類（blocked・decide）のときだけ付き、語彙に載っている ----

STOP_CASES = [
    ({"status": "planning", "adversary": {"checked_version": 1}}, [("DEV-101-01", "ready"), ("TST-101-01", "ready")], "plan_approval"),
    ({"status": "executing"}, [("DEV-101-01", "blocked"), ("TST-101-01", "failed")], "task_failed"),
    ({"status": "human_review"}, [("DEV-101-01", "completed")], "final_approval"),
    ({"status": "ready"}, [], ""),
    ({"status": "planning", "adversary": {"checked_version": 0}}, [("DEV-101-01", "ready"), ("TST-101-01", "ready")], ""),
    ({"status": "executing"}, [("DEV-101-01", "blocked"), ("TST-101-01", "ready")], ""),
]


@pytest.mark.parametrize("fields, tasks, stop", STOP_CASES)
def test_stop_reason_is_set_exactly_when_the_move_waits_for_a_person(repo, fields, tasks, stop):
    put_feature(repo, "FUNC-101", **fields)
    for tid, status in tasks:
        put_task(repo, tid, "FUNC-101", status)
    row = row_of(repo, "FUNC-101")
    assert row["stop"] == stop, row["todo"]
    assert (row["kind"] in ("blocked", "decide")) == bool(stop)
    assert bool(row["stop_label"]) == bool(stop)


def test_untriaged_and_blocking_findings_have_their_own_stop_reasons(repo):
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    put(repo, "review_findings", "RVF-001", id="RVF-001", feature_id="FUNC-101", type="gap", severity="major", status="open",
        review_point="plan_adversary", description="d")
    # 致命的・重要の指摘は、仕分けの前に事実確認（run-fact-check）。コマンドで進むので止める理由は付かない
    row = row_of(repo, "FUNC-101")
    assert (row["stage"], row["kind"], row["stop"]) == ("計画の点検（AI）", "command", "")
    assert row["cmd"] == "python tools/ledger.py run-fact-check FUNC-101" and "RVF-001" in row["todo"]
    seed_fact_check(repo, "RVF-001", "does_not_hold")
    row = row_of(repo, "FUNC-101")
    assert (row["stage"], row["stop"]) == ("計画の点検（AI）", "plan_findings_untriaged")
    assert any("RVF-001" in line and "成り立たない" in line for line in row["fact_checks"])   # 1件1行で判定が出る
    # 仕分けた（受け入れた）あとの未解決の重要な指摘は、計画の承認の手前で止まる
    put(repo, "review_findings", "RVF-001", id="RVF-001", feature_id="FUNC-101", type="gap", severity="major", status="open",
        review_point="plan_adversary", description="d", triage={"action": "keep", "reason": "r"})
    row = row_of(repo, "FUNC-101")
    assert row["stop"] in ("plan_findings_blocking", "plan_approval"), row


def test_test_code_findings_are_fact_checked_then_triaged_then_reviewed_again(repo):
    # 段5a：ゲート待ちの Test Task の未仕分けの重要な指摘は、事実確認（コマンド）→ 仕分け（人の判断）。無ければレビューを流す
    put_feature(repo, "FUNC-101", status="executing")
    gate = {"id": "TST-101-01-C01", "description": "テストコードの敵対レビューで、致命的・重要が解消されている",
            "verified_by": ["gate"], "required": True}
    put(repo, "tasks", "TST-101-01", id="TST-101-01", feature_id="FUNC-101", title="t", objective="o", status="verification",
        checklist=[gate])
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    assert row_of(repo, "FUNC-101")["cmd"] == "python tools/ledger.py run-test-code-review TST-101-01"
    put(repo, "review_findings", "RVF-001", id="RVF-001", feature_id="FUNC-101", task_id="TST-101-01", type="weak_assertion",
        severity="major", status="open", review_point="test_code_adversary", description="d")
    row = row_of(repo, "FUNC-101")
    assert (row["kind"], row["cmd"]) == ("command", "python tools/ledger.py run-fact-check FUNC-101") and "RVF-001" in row["todo"]
    seed_fact_check(repo, "RVF-001")
    row = row_of(repo, "FUNC-101")
    assert (row["kind"], row["stop"]) == ("decide", "plan_findings_untriaged") and "RVF-001" in row["todo"]


def test_closed_feature_without_recorded_elements_asks_for_the_record(repo):
    put_feature(repo, "FUNC-101", status="closed")
    row = row_of(repo, "FUNC-101")
    assert row["kind"] == "decide"
    assert row["stop"] in ("design_elements_unrecorded", "design_elements_uncovered")
    assert row["stage"] == "完了"


def test_integration_plan_stop_reasons(repo):
    assert import_plan(repo, PLAN).returncode == 0
    row = row_of(repo, "INT-001")
    assert (row["stage"], row["kind"], row["stop"]) == ("計画の承認", "decide", "plan_approval")
    assert row["needs"]["title"] == "計画の承認の前に片付けること"


# ---- next は読むだけ ----

def test_next_does_not_change_the_ledger_or_the_documents(repo):
    put_feature(repo, "FUNC-101", status="planning", adversary={"checked_version": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "ready")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    before = (ledger_digest(repo), (repo / "docs").exists() and sorted(p.as_posix() for p in (repo / "docs").rglob("*")))
    assert ledger(repo, "next").returncode == 0
    assert ledger(repo, "next", "FUNC-101").returncode == 0
    assert (ledger_digest(repo), (repo / "docs").exists() and sorted(p.as_posix() for p in (repo / "docs").rglob("*"))) == before


# ---- 承認系の停止では、判断の材料（brief）を指し、推奨を出さない ----

@pytest.mark.parametrize("fields, tasks, shown", [
    ({"status": "planning", "adversary": {"checked_version": 1}}, [("DEV-101-01", "ready"), ("TST-101-01", "ready")], True),
    ({"status": "human_review"}, [("DEV-101-01", "completed")], True),
    ({"status": "executing"}, [("DEV-101-01", "blocked"), ("TST-101-01", "failed")], False),     # 失敗の扱いは承認系ではない
    ({"status": "executing"}, [("DEV-101-01", "running"), ("TST-101-01", "completed")], False),
])
def test_next_points_at_brief_only_at_approval_stops(repo, fields, tasks, shown):
    put_feature(repo, "FUNC-101", **fields)
    for tid, status in tasks:
        put_task(repo, tid, "FUNC-101", status)
    out = ledger(repo, "next", "FUNC-101").stdout
    assert ("判断の材料：`ledger.py brief FUNC-101`" in out) is shown, out
    if shown:
        assert "推奨は出さない" in out
    assert "判断の材料" not in json.dumps(next_rows(repo, "FUNC-101"), ensure_ascii=False)     # JSON の出力は変えない


# ---- 差し戻し（rework）：終端なので、レビュー・承認ではなく、計画へ戻す一手を出す ----

def test_a_reworked_feature_is_told_to_return_to_the_plan_not_to_run_the_review(repo):
    put_feature(repo, "FUNC-101", status="rework")
    put_task(repo, "DEV-101-01", "FUNC-101", "completed")
    put_task(repo, "TST-101-01", "FUNC-101", "completed")
    row = row_of(repo, "FUNC-101")
    assert (row["stage"], row["kind"], row["stop"]) == ("計画づくり", "command", "")      # 戻る先の段（新しい段は作らない）
    assert row["cmd"] == "python tools/ledger.py import-plan <計画> --reason-ref <DEC>"
    commands = [row["cmd"], *(m["command"] for m in row["moves"])]
    assert not any("run-review" in c or "human-gate" in c for c in commands)       # 案内どおりに打つと断られるコマンドは出さない
    assert row["needs"]["items"] == []      # 承認できない状態なので、承認の前に片付けることは出さない


def test_an_executing_feature_with_every_task_done_still_goes_to_the_review(repo):
    put_feature(repo, "FUNC-101", status="executing", review_rounds={"quality_check": 1})
    put_task(repo, "DEV-101-01", "FUNC-101", "completed")
    put_task(repo, "TST-101-01", "FUNC-101", "completed")
    row = row_of(repo, "FUNC-101")
    assert row["stage"] in ("品質の確認", "レビュー")      # 今までどおり（rework だけを分けた）


def test_a_reworked_integration_plan_is_told_to_return_to_the_plan(repo):
    assert import_plan(repo, PLAN).returncode == 0
    data = yaml.safe_load((repo / "ledger" / "features" / "INT-001.yaml").read_text(encoding="utf-8"))
    data["status"] = "rework"
    (repo / "ledger" / "features" / "INT-001.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    row = row_of(repo, "INT-001")
    assert (row["stage"], row["kind"]) == ("計画の改訂が要る", "command")
    assert "import-plan <計画> --reason-ref <DEC>" in row["cmd"]
    assert not any("human-gate" in c for c in [row["cmd"], *(m["command"] for m in row["moves"])])


# ---- next の先頭に、計画に対応が無い決定（[gap]）を出す（決定を登録した後、gaps を流し忘れても気づく） ----

def test_next_shows_decisions_the_plan_does_not_cover_before_the_moves(repo):
    put_feature(repo, "FUNC-101", status="planning", design_elements=["API-001"])    # DEC-001 の関連項目
    r = ledger(repo, "next")
    assert r.returncode == 0, r.stderr
    assert "計画に対応が無い決定（[gap]）があります" in r.stdout and "FUNC-101（planning）：DEC-001" in r.stdout
    assert r.stdout.startswith("計画に対応が無い決定（[gap]）があります")       # 先頭
    assert "ledger.py gaps" in r.stdout
    # 判定は gaps と同じ
    assert "DEC-001" in ledger(repo, "gaps").stdout


def test_next_says_nothing_about_gaps_when_every_decision_is_covered_or_unrelated(repo):
    put_feature(repo, "FUNC-101", status="planning", design_elements=["SCR-001"])    # DEC-001 と関係しない
    r = ledger(repo, "next")
    assert r.returncode == 0, r.stderr
    assert "[gap]" not in r.stdout and "確かめられません" not in r.stdout


def test_next_json_is_not_changed_by_the_gap_notice(repo):
    put_feature(repo, "FUNC-101", status="planning", design_elements=["API-001"])
    assert isinstance(next_rows(repo), list)       # 先頭の知らせは、JSON の出力に混ざらない


def test_next_does_not_read_an_unreadable_register_as_no_gaps(repo):
    put_feature(repo, "FUNC-101", status="planning", design_elements=["API-001"])
    (repo / "docs" / "01_Management" / "01_ScheduleProgress" / "未決事項・意思決定管理表.md").write_text(
        "# 管理表\n\n見出しの無い表\n", encoding="utf-8", newline="\n")
    r = ledger(repo, "next")
    assert r.returncode == 0, r.stderr                 # next は止めない
    assert "決定の対応（[gap]）を確かめられません" in r.stdout


def test_next_lists_urgent_moves_first_and_one_id_shows_the_needs(repo):
    put_feature(repo, "FUNC-101", status="human_review", design_elements=["API-001"])
    put_task(repo, "DEV-101-01", "FUNC-101", "completed")
    put(repo, "review_findings", "RVF-002", id="RVF-002", feature_id="FUNC-101", type="unverified", severity="minor",
        status="open", description="d")
    rows = next_rows(repo)
    kinds = [r["kind"] for r in rows if r["id"].startswith("FUNC-")]
    urgency = {"blocked": 0, "decide": 1, "running": 2, "command": 3, "startable": 4}
    assert kinds == sorted(kinds, key=lambda k: urgency.get(k, 9)), kinds
    assert next(r for r in rows if r["id"] == "FUNC-101")["needs"]["items"] == []    # 一覧には付けない
    assert any("RVF-002" in x for x in row_of(repo, "FUNC-101")["needs"]["items"])


def test_next_refuses_an_unknown_id(repo):
    r = ledger(repo, "next", "FUNC-999")
    assert r.returncode == 1 and "FUNC-999" in r.stderr


def test_the_first_move_is_the_one_the_screen_shows(repo):
    put_feature(repo, "FUNC-101", status="executing")
    put_task(repo, "DEV-101-01", "FUNC-101", "blocked")
    put_task(repo, "TST-101-01", "FUNC-101", "ready")
    row = row_of(repo, "FUNC-101")
    assert row["moves"][0] == {"command": row["cmd"], "summary": row["todo"]}
    assert row["cmd"].endswith("run TST-101-01")
    # 追加の一手（extra）は1つ目の後ろに付く。blocked の Task は中止できる
    assert any(" cancel DEV-101-01 " in m["command"] for m in row["moves"][1:])


# ---- 追加の一手（extra）：コマンドが受け付ける状態のときだけ付く ----

def subs_of(row):
    return {m["command"].split("ledger.py ")[1].split()[0] for m in row["moves"]}


def test_extra_moves_follow_the_state_the_commands_accept(repo):
    put_feature(repo, "FUNC-101", status="executing")
    put_task(repo, "DEV-101-01", "FUNC-101", "failed")
    put_task(repo, "TST-101-01", "FUNC-101", "completed")
    assert {"run", "validate", "cancel"} <= subs_of(row_of(repo, "FUNC-101"))     # 失敗した Task は、再実行・検証・中止ができる
    put_task(repo, "DEV-101-01", "FUNC-101", "completed")
    done = subs_of(row_of(repo, "FUNC-101"))
    assert not done & {"run", "validate", "cancel"}                              # 完了した Task にはどれも付かない


def test_extra_moves_for_a_task_under_verification_and_for_open_findings(repo):
    put_feature(repo, "FUNC-101", status="executing")
    put_task(repo, "DEV-101-01", "FUNC-101", "verification")
    put_task(repo, "TST-101-01", "FUNC-101", "completed")
    subs = subs_of(row_of(repo, "FUNC-101"))
    assert "validate" in subs and "cancel" not in subs and "resolve-finding" not in subs
    put(repo, "review_findings", "RVF-003", id="RVF-003", feature_id="FUNC-101", type="gap", severity="minor", status="open",
        review_point="quality", description="d")
    assert "resolve-finding" in subs_of(row_of(repo, "FUNC-101"))


def test_extra_moves_do_not_change_the_first_move(repo):
    put_feature(repo, "FUNC-101", status="executing")
    put_task(repo, "DEV-101-01", "FUNC-101", "failed")
    put_task(repo, "TST-101-01", "FUNC-101", "completed")
    row = row_of(repo, "FUNC-101")
    assert row["moves"][0]["command"] == row["cmd"] and row["moves"][0]["summary"] == row["todo"]
    assert len({m["command"] for m in row["moves"]}) == len(row["moves"])         # 重複しない


# ---- 語彙と置き場所（SSoT） ----

def _calls_to(source: str, name: str):
    return [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == name]


def _literal(path: pathlib.Path, name: str):
    """モジュールの先頭の代入 `name = <リテラル>` の値（モジュールを import せずに読む）。"""
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path.name} に {name} が無い")


def test_every_literal_in_next_move_comes_from_the_vocabulary():
    stages = set(_literal(VOCAB_PY, "STAGES")) | set(_literal(VOCAB_PY, "IT_STAGES"))
    kinds, reasons = _literal(VOCAB_PY, "MOVE_KINDS"), _literal(VOCAB_PY, "STOP_REASONS")
    calls = _calls_to(NEXT_MOVE_PY.read_text(encoding="utf-8"), "NextMove")
    assert len(calls) >= 20       # 判定の分岐をひとつも拾えない検査（呼び方を変えて空になる）にしない
    for c in calls:
        stage, kind = c.args[0], c.args[1]
        if isinstance(stage, ast.Constant):
            assert stage.value in stages, ast.dump(c)
        assert isinstance(kind, ast.Constant) and kind.value in kinds, ast.dump(c)
        stop = c.args[4] if len(c.args) > 4 else None
        if stop is not None:
            assert isinstance(stop, ast.Constant) and stop.value in reasons, ast.dump(c)
        # 止まる種類には止める理由が付く。ほかの種類には付かない
        assert (kind.value in ("blocked", "decide")) == (stop is not None), ast.dump(c)


def test_stage_names_are_defined_only_in_the_vocabulary():
    names = {n.targets[0].id for n in ast.parse(PROGRESS_PY.read_text(encoding="utf-8")).body
             if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
    assert not names & {"STAGES", "IT_STAGES", "_APPROVAL_STAGES", "APPROVAL_STAGES", "_URGENCY", "URGENCY"}


def test_stop_reason_codes_are_all_used_by_the_decision():
    used = {c.args[4].value for c in _calls_to(NEXT_MOVE_PY.read_text(encoding="utf-8"), "NextMove") if len(c.args) > 4}
    assert used == set(_literal(VOCAB_PY, "STOP_REASONS"))


def test_every_command_template_names_a_real_subcommand_and_its_options():
    """次の一手が示すコマンドの雛形は、実在するサブコマンドとオプションの名前だけを使う（手順の文書と食い違う前に、実物に突き合わせる）。"""
    calls = _calls_to(NEXT_MOVE_PY.read_text(encoding="utf-8"), "cmd")
    templates = {}
    for c in calls:
        consts = [a.value for a in c.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        if consts and isinstance(c.args[0], ast.Constant):
            templates.setdefault(consts[0], set()).update(x for x in consts[1:] if x.startswith("--"))
    assert len(templates) >= 12     # 雛形を拾えない検査にしない
    # 引数の定義そのものを読む（サブコマンドごとに `--help` を起動しない。起動は1回に数秒かかる）
    defined = all_subcommands("ledger")
    for sub, options in sorted(templates.items()):
        assert sub in defined, f"サブコマンド `{sub}` が無い"
        for option in sorted(options):
            assert option in defined[sub], f"`{sub}` に {option} が無い"


def test_adversary_problem_prefixes_still_start_the_sentences_of_the_gate():
    """次の一手の分岐は、計画の点検の前提を返す関数の文の書き出しに頼っている。文が変わると、分岐が黙って外れる。"""
    source = GATES_PY.read_text(encoding="utf-8")
    tree = ast.parse(source)
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_adversary_gate_problems")
    body = ast.get_source_segment(source, func)
    prefixes = _literal(NEXT_MOVE_PY, "ADVERSARY_PROBLEM_PREFIXES")
    assert set(prefixes) == {"stale", "untriaged", "blocking"}
    for prefix in prefixes.values():
        assert f'"{prefix}' in body or f'f"{prefix}' in body, prefix
