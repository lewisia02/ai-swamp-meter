# tools/measure_hook_decisions.py（Hook の確認・拒否の件数を数える道具）の検査。記録は、一時フォルダに合成した最小のものを使う。
import json
import pathlib
import subprocess
import sys

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import measure_hook_decisions as mhd  # noqa: E402


def _rec(time, decision, rule="", **extra):
    return {"time": time, "tool_name": "Bash", "decision": decision, "rule": rule, "judged_path": extra.pop("path", "cmd " + time), **extra}


def _write(path, records, raw_lines=()):
    lines = [json.dumps(r, ensure_ascii=False) for r in records] + list(raw_lines)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def test_asks_denies_and_rules_are_counted_per_day(tmp_path):
    log = _write(tmp_path / "a.jsonl", [
        _rec("2026-01-01T10:00", "ask", "R-A"),
        _rec("2026-01-01T11:00", "ask", "R-A"),
        _rec("2026-01-01T12:00", "deny", "R-B"),
        _rec("2026-01-01T13:00", "allow"),
        _rec("2026-01-02T09:00", "ask"),
    ])
    c = mhd.count_decisions([log])
    assert c.days == {"2026-01-01": 4, "2026-01-02": 1}
    assert sum(c.asks.values()) == 3 and sum(c.denies.values()) == 1
    assert c.ask_rules == {"R-A": 2, mhd._NO_RULE: 1}
    assert c.deny_rules == {"R-B": 1}


def test_subagent_decisions_are_not_counted(tmp_path):
    log = _write(tmp_path / "a.jsonl", [
        _rec("2026-01-01T10:00", "ask", "R-A", agent_type="tester"),
        _rec("2026-01-01T10:01", "ask", "R-A"),
    ])
    assert sum(mhd.count_decisions([log]).asks.values()) == 1


def test_since_is_inclusive_and_until_is_inclusive(tmp_path):
    log = _write(tmp_path / "a.jsonl", [_rec(f"2026-01-01T10:0{i}", "ask", "R") for i in range(5)])
    c = mhd.count_decisions([log], since="2026-01-01T10:01", until="2026-01-01T10:03")
    assert sum(c.asks.values()) == 3


def test_same_record_in_rotated_files_is_counted_once_but_distinct_targets_are_not(tmp_path):
    same = _rec("2026-01-01T10:00", "ask", "R", path="x")
    other = _rec("2026-01-01T10:00", "ask", "R", path="y")
    f1 = _write(tmp_path / "a.jsonl", [same])
    f2 = _write(tmp_path / "b.jsonl", [same, other])
    assert sum(mhd.count_decisions([f1, f2]).asks.values()) == 2


def test_unreadable_lines_are_reported_not_hidden(tmp_path):
    log = _write(tmp_path / "a.jsonl", [_rec("2026-01-01T10:00", "ask", "R")], raw_lines=["{壊れた行", "[1, 2]"])
    c = mhd.count_decisions([log])
    assert c.unreadable == 2 and sum(c.asks.values()) == 1


def test_records_without_time_are_skipped(tmp_path):
    log = _write(tmp_path / "a.jsonl", [{"decision": "ask", "rule": "R"}])
    assert not mhd.count_decisions([log]).days


def test_show_lists_only_requested_rules_with_ask_or_deny_and_truncates(tmp_path):
    log = _write(tmp_path / "a.jsonl", [
        _rec("2026-01-01T10:00", "ask", "R-A", path="a  b\nc " + "z" * 50),
        _rec("2026-01-01T10:01", "ask", "R-B"),
        _rec("2026-01-01T10:02", "allow", "R-A"),
    ])
    c = mhd.count_decisions([log], show_rules=frozenset({"R-A"}), width=10)
    # 空白・改行は1つの空白にそろえ、先頭から width 文字で切る。R-B（別の規則）と allow（ask・deny でない判定）は入らない
    assert c.shown == [("2026-01-01T10:00", "ask", "R-A", "a b c zzzz")]


def test_cli_exit_codes_and_output(tmp_path):
    log = _write(tmp_path / "a.jsonl", [_rec("2026-01-01T10:00", "ask", "R-A")])
    script = str(TOOLS / "measure_hook_decisions.py")
    ok = subprocess.run([sys.executable, script, "--logs", log], capture_output=True, text=True, encoding="utf-8")
    assert ok.returncode == 0 and "確認（ask）: 1件" in ok.stdout
    empty = subprocess.run([sys.executable, script, "--logs", log, "--since", "2027-01-01"], capture_output=True, text=True, encoding="utf-8")
    assert empty.returncode == 1 and "この期間にメインセッションの判断が無い" in empty.stdout
    missing = subprocess.run([sys.executable, script, "--logs", str(tmp_path / "none*.jsonl")], capture_output=True, text=True, encoding="utf-8")
    assert missing.returncode == 1 and "記録が1本も見つからない" in missing.stderr
