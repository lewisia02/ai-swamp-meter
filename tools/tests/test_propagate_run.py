# 決定の波及の修正案を作る（`ledger.py propagate-run`。MV-01 手順3）のテスト。
#
# claude は起動せず、書き手の応答を差し替える（起動のコマンドと依頼文は記録する）。会話記録は、書き手が読んだ道具の呼び出しとして
# 書いて、本物の監査（policy.yaml の decision-propagator）にかける。何も起きないのが正常な検査（監査・文書に当てる検査）は、
# 落ちる入力を先に確かめる。通った修正案は、案内された次の手順（propagate-apply）をそのまま実行して、文書が変わるところまで確かめる。
import argparse
import json
import shutil
from pathlib import Path

import pytest
import yaml

import test_propagate_pack as pack_tests
from conftest import load_ledger, patch_ledger
from test_mutant_queue import SID, fake_writer
from test_propagate_apply import REQ, edit, req_edits

REAL_ROOT = Path(__file__).resolve().parents[2]
repo = pack_tests.repo
run, write = pack_tests.run, pack_tests.write


def snapshot(root: Path) -> dict[str, bytes]:
    """文書・台帳・設定の中身（監査が読み込む Hook の __pycache__ と、会話記録の置き場所は除く）。"""
    return {k: v for k, v in pack_tests.snapshot(root).items() if "__pycache__" not in k and not k.startswith("claude-config")}

CLEAN_CALLS = [
    ("Read", {"file_path": "runs/propagation/DEC-300/decisions.md"}),
    ("Read", {"file_path": "runs/propagation/DEC-300/candidates.md"}),
    ("Read", {"file_path": REQ}),
    ("Glob", {"pattern": "*.md", "path": "docs/03_Requirements"}),
]


@pytest.fixture()
def prepared(repo, tmp_path, monkeypatch):
    """隔離した台帳に、Hook の定義（監査が読む policy.yaml）と、policy.yaml が参照する project_scope.yaml の値を足す。"""
    shutil.copytree(REAL_ROOT / ".claude" / "hooks", repo / ".claude" / "hooks", ignore=shutil.ignore_patterns("__pycache__", "*.bak"))
    scope = repo / "project_scope.yaml"
    scope.write_text(scope.read_text(encoding="utf-8") + "product_code_paths: ['src/backend/app/**']\n", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return repo


def load(root: Path):
    return load_ledger(root / "tools" / "ledger.py", f"ledger_propagate_run_{abs(hash(str(root)))}")


def report(**over) -> dict:
    base = {"decision_id": "DEC-300", "edits": req_edits(), "not_changed": [{"file": "docs/00_ProjectInfo/無関係.md", "reason": "関係しない"}],
            "open_questions": [{"question": "期限は？", "derivable": False}]}
    base.update(over)
    return base


def run_it(mod, **over) -> int:
    args = {"decision_id": "DEC-300", "also": None, "word": None, "steps": None, **over}
    return mod.cmd_propagate_run(argparse.Namespace(**args))


def pack_dir(root: Path) -> Path:
    return root / "runs" / "propagation" / "DEC-300"


def test_a_valid_answer_is_saved_and_can_be_applied_with_the_next_step(prepared, monkeypatch, capsys):
    mod = load(prepared)
    seen = fake_writer(monkeypatch, mod, [report()], calls=CLEAN_CALLS, root=prepared)
    before = snapshot(prepared)

    assert run_it(mod) == 0

    answer = yaml.safe_load((pack_dir(prepared) / "answer.yaml").read_text(encoding="utf-8"))
    assert answer["decision_id"] == "DEC-300" and len(answer["edits"]) == 4
    assert snapshot(prepared) == before                          # 書き手の修正案を作るだけ。文書は変わらない
    cmd = seen[0]["cmd"]
    assert cmd[cmd.index("--agent") + 1] == "decision-propagator"
    rules = yaml.safe_load((REAL_ROOT / "tools" / "ledger_rules.yaml").read_text(encoding="utf-8"))
    assert float(cmd[cmd.index("--max-budget-usd") + 1]) == rules["propagation"]["writer_max_budget_usd"]       # 費用の上限は設定のとおり
    prompt = seen[0]["input"]
    assert "runs/propagation/DEC-300/" in prompt and "decision_id は DEC-300 です" in prompt
    assert f"反映の日付は {__import__('datetime').date.today().isoformat()} です" in prompt
    assert "前の修正案" not in prompt
    out = capsys.readouterr().out
    assert "次は `python tools/ledger.py propagate-apply DEC-300` で文書に当てます" in out
    assert "編集 4件（うち決定から導けないと書き手が言うもの 0件）、直さない文書 1件、人への問い 1件" in out
    applied = run(prepared, "propagate-apply", "DEC-300")              # 案内された手順を、そのまま実行する
    assert applied.returncode == 0, applied.stderr
    assert "| 第2次で着手（DEC-300） |" in (prepared / REQ).read_text(encoding="utf-8")


def test_steps_file_is_copied_into_the_pack_and_named_in_the_prompt(prepared, monkeypatch):
    mod = load(prepared)
    steps = prepared / "steps_input.txt"
    steps.write_text("要件定義書の REQ を直す\n", encoding="utf-8")
    seen = fake_writer(monkeypatch, mod, [report()], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod, steps=str(steps)) == 0
    assert (pack_dir(prepared) / "steps.md").read_text(encoding="utf-8") == "要件定義書の REQ を直す\n"
    assert "decisions.md と candidates.md・steps.md を読み" in seen[0]["input"]

    seen2 = fake_writer(monkeypatch, mod, [report()], calls=CLEAN_CALLS, root=prepared)
    assert run_it(mod) == 0
    assert not (pack_dir(prepared) / "steps.md").exists()               # 前の実行の進め方を引きずらない
    assert "steps.md" not in seen2[0]["input"]


def test_a_missing_steps_file_stops_before_the_writer_runs(prepared, monkeypatch):
    mod = load(prepared)
    seen = fake_writer(monkeypatch, mod, [report()], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod, steps=str(prepared / "無い.txt")) == 1
    assert seen == []


# ---------- 使わない修正案（落ちる入力を先に） ----------

def test_a_transcript_with_a_forbidden_read_is_not_used(prepared, monkeypatch, capsys):
    mod = load(prepared)
    fake_writer(monkeypatch, mod, [report()], root=prepared,
                calls=CLEAN_CALLS + [("Read", {"file_path": "ledger/review_findings/RVF-010.yaml"})])

    assert run_it(mod) == 1

    assert not (pack_dir(prepared) / "answer.yaml").exists()
    assert (pack_dir(prepared) / "answer-a1.rejected.yaml").is_file()
    assert "違反があった" in capsys.readouterr().err


def test_a_search_without_a_path_is_a_violation(prepared, monkeypatch):
    mod = load(prepared)
    fake_writer(monkeypatch, mod, [report()], root=prepared, calls=CLEAN_CALLS + [("Grep", {"pattern": "DEC-300"})])

    assert run_it(mod) == 1
    assert not (pack_dir(prepared) / "answer.yaml").exists()


def test_reading_product_code_is_a_violation(prepared, monkeypatch):
    mod = load(prepared)
    fake_writer(monkeypatch, mod, [report()], root=prepared, calls=CLEAN_CALLS + [("Read", {"file_path": "src/backend/app/today.py"})])

    assert run_it(mod) == 1


def test_an_answer_without_a_transcript_is_not_used(prepared, monkeypatch, capsys):
    mod = load(prepared)
    fake_writer(monkeypatch, mod, [report()], root=prepared, calls=None)

    assert run_it(mod) == 1
    assert not (pack_dir(prepared) / "answer.yaml").exists()
    assert "会話記録を確かめられない" in capsys.readouterr().err


def test_an_answer_for_another_decision_is_not_used(prepared, monkeypatch, capsys):
    mod = load(prepared)
    fake_writer(monkeypatch, mod, [report(decision_id="DEC-301")], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod) == 1
    assert not (pack_dir(prepared) / "answer.yaml").exists()
    assert "decision_id（DEC-301）が、指定した DEC-300 と違います" in capsys.readouterr().err


def test_a_failed_run_does_not_leave_the_previous_answer_behind(prepared, monkeypatch):
    mod = load(prepared)
    fake_writer(monkeypatch, mod, [report()], calls=CLEAN_CALLS, root=prepared)
    assert run_it(mod) == 0 and (pack_dir(prepared) / "answer.yaml").is_file()

    fake_writer(monkeypatch, mod, [report()], root=prepared, calls=None, sid="ffff6666-0000-0000-0000-000000000006")   # 会話記録なし
    assert run_it(mod) == 1
    assert not (pack_dir(prepared) / "answer.yaml").exists()           # 古い修正案を propagate-apply が使わない


# ---------- 書き直させる ----------

def test_an_answer_that_fails_the_check_is_rewritten_with_the_reasons(prepared, monkeypatch, capsys):
    mod = load(prepared)
    bad = report(edits=[edit(REQ, "文書に無い文字列", "x")])
    seen = fake_writer(monkeypatch, mod, [bad, report()], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod) == 0

    assert len(seen) == 2
    second = seen[1]["input"]
    assert "前の修正案（`runs/propagation/DEC-300/previous_answer.yaml`）は、文書に当てる検査に通りませんでした" in second
    assert "old_string が文書に0回現れます" in second
    assert (pack_dir(prepared) / "previous_answer.yaml").is_file()      # 書き手が前の修正案を読める
    assert (pack_dir(prepared) / "answer.yaml").is_file()
    assert "書き直させます（1/2回目）" in capsys.readouterr().out


def test_an_answer_that_does_not_fit_the_schema_is_rewritten_with_the_reasons(prepared, monkeypatch):
    mod = load(prepared)
    broken = report()
    del broken["edits"][0]["derivable"]
    seen = fake_writer(monkeypatch, mod, [broken, report()], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod) == 0

    assert len(seen) == 2 and "derivable" in seen[1]["input"]
    assert (pack_dir(prepared) / "previous_answer.yaml").is_file()       # Schema に合わなかった修正案も、書き手が読める場所へ


def test_the_limit_of_attempts_stops_with_the_last_problems_and_no_answer(prepared, monkeypatch, capsys):
    mod = load(prepared)
    bad = report(edits=[edit(REQ, "文書に無い文字列", "x")])
    seen = fake_writer(monkeypatch, mod, [bad, bad], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod) == 1

    assert len(seen) == 2                                              # propagation.max_writer_attempts
    err = capsys.readouterr().err
    assert "2回の上限" in err and "old_string が文書に0回現れます" in err
    assert not (pack_dir(prepared) / "answer.yaml").exists()
    assert (pack_dir(prepared) / "answer-a2.yaml").is_file()           # 最後の修正案は残す（使わない）


def test_a_violation_in_the_second_attempt_is_not_used(prepared, monkeypatch):
    mod = load(prepared)
    bad = report(edits=[edit(REQ, "文書に無い文字列", "x")])
    seen = fake_writer(monkeypatch, mod, [bad, report()], calls=CLEAN_CALLS, root=prepared)

    def audit(session_id, agent):
        return ("ok", []) if len(seen) == 1 else ("violation", ["禁止のパスを読んだ"])
    patch_ledger(monkeypatch, mod, "_audit_readonly_transcript", audit)

    assert run_it(mod) == 1
    assert len(seen) == 2                                                # 書き直しの実行は行われ、その修正案を使わない
    assert not (pack_dir(prepared) / "answer.yaml").exists()
    assert (pack_dir(prepared) / "answer-a2.rejected.yaml").is_file()


# ---------- 始められない入力 ----------

def test_without_the_propagation_rules_nothing_is_run(prepared, monkeypatch, capsys):
    rules = prepared / "tools" / "ledger_rules.yaml"
    data = yaml.safe_load(rules.read_text(encoding="utf-8"))
    del data["propagation"]
    rules.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    mod = load(prepared)
    seen = fake_writer(monkeypatch, mod, [report()], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod) == 1
    assert seen == []
    assert "propagation（max_writer_attempts・writer_max_budget_usd）がありません" in capsys.readouterr().err


@pytest.mark.parametrize("decision", ["DEC-999", "DEC-301"])
def test_an_unknown_or_struck_decision_is_not_run(prepared, monkeypatch, decision):
    pack_tests.write_register(prepared, ("DEC-300", "DEC-301"))
    mod = load(prepared)
    seen = fake_writer(monkeypatch, mod, [report(decision_id=decision)], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod, decision_id=decision) == 1
    assert seen == []


def test_the_run_records_the_cost_of_every_attempt(prepared, monkeypatch, capsys):
    mod = load(prepared)
    bad = report(edits=[edit(REQ, "文書に無い文字列", "x")])
    fake_writer(monkeypatch, mod, [bad, report()], calls=CLEAN_CALLS, root=prepared)

    assert run_it(mod) == 0

    record = yaml.safe_load((pack_dir(prepared) / "answer-a2-exec.yaml").read_text(encoding="utf-8"))
    assert (record["agent_type"], record["decision_id"], record["attempt"], record["session_id"]) == ("decision-propagator", "DEC-300", 2, SID)
    assert "費用の合計 約0.40ドル" in capsys.readouterr().out
    assert json.loads(json.dumps(record["total_cost_usd"])) == 0.2
