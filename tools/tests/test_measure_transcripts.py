# tools/measure_transcripts.py（会話記録の測定・分類）の検査。会話記録は、一時フォルダに合成した最小のものを使う。
import json
import pathlib
import subprocess
import sys

import pytest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import measure_transcripts as mt  # noqa: E402

ROOT = "/repo"


def _use(tool_id, name, **params):
    return {"type": "assistant", "message": {"id": "m-" + tool_id, "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": params}]}}


def _result(tool_id, text="ok", is_error=False):
    block = {"type": "tool_result", "tool_use_id": tool_id, "content": text}
    if is_error:
        block["is_error"] = True
    return {"type": "user", "message": {"content": [block]}}


def _human(text):
    return {"type": "user", "message": {"content": text}}


def _scan(records, roots=(ROOT,)):
    return mt.scan_records(list(enumerate(records, 1)), list(roots))


def test_each_metric_is_counted_from_its_own_kind_of_record():
    result = _scan([
        _human("次はこれをお願いします"),
        _use("a", "Edit", file_path="/repo/docs/x.md"),
        _result("a"),
        _use("b", "Write", file_path="/tmp/helper.py"),
        _result("b"),
        _use("c", "Agent", prompt="p"),
        _result("c", "あ" * 40),
        _use("d", "Bash", command="python tools/ledger.py show X"),
        _result("d"),
    ])
    assert result["writes"] == 2
    assert result["write_dirs"] == {"docs": 1, "(外)": 1}
    assert result["helper_script_files"] == 1          # リポジトリの外に書いたスクリプトだけ
    assert (result["delegate_reports"], result["delegate_report_chars"]) == (1, 40)
    assert result["human_utterances"] == 1
    assert result["ledger_subcommands"] == {"show": 1}


def test_a_duplicated_tool_use_is_counted_once():
    record = _use("a", "Edit", file_path="/repo/docs/x.md")
    assert _scan([record, record, _result("a")])["writes"] == 1


def test_copies_of_requests_and_subagent_records_are_not_counted():
    blob = {"type": "api-request-blob", "message": {"content": [{"type": "tool_use", "id": "z", "name": "Edit", "input": {"file_path": "/repo/a"}}]}}
    side = {**_use("s", "Edit", file_path="/repo/a"), "isSidechain": True}
    assert _scan([blob, side])["tool_calls"] == 0


@pytest.mark.parametrize("text", [
    "<local-command-caveat>The command below</local-command-caveat>",
    "<command-name>/clear</command-name>",
    "<system-reminder>x</system-reminder>",
    "This session is being continued from a previous conversation",
    "   ",
])
def test_text_the_harness_put_in_the_user_role_is_not_a_human_utterance(text):
    assert _scan([_human(text)])["human_utterances"] == 0


def test_a_tool_result_and_a_meta_line_are_not_human_utterances():
    meta = {**_human("見えない文"), "isMeta": True}
    assert _scan([_use("a", "Read", file_path="/repo/a"), _result("a", "本文"), meta])["human_utterances"] == 0


def test_a_call_right_after_an_error_result_is_a_repair_candidate():
    result = _scan([_use("a", "Bash", command="false"), _result("a", "fail", is_error=True), _use("b", "Bash", command="true"), _result("b")])
    assert result["repair_lines"] == [3]


def test_a_file_edited_three_times_is_a_reedit_candidate_and_two_times_is_not():
    edits = lambda n: [r for i in range(n) for r in (_use(f"e{i}", "Edit", file_path="/repo/a.py"), _result(f"e{i}"))]  # noqa: E731
    assert _scan(edits(3))["reedit_lines"] == [1]
    assert _scan(edits(3))["repair_lines"] == []        # エラー直後とは別に数える
    assert _scan(edits(2))["reedit_lines"] == []


def test_only_a_non_mechanical_bash_goes_to_the_reading_sample():
    result = _scan([_use("a", "Bash", command="ls -la"), _use("b", "Bash", command="curl http://x"), _use("c", "Read", file_path="/repo/a")])
    assert result["other_lines"] == [2]
    assert result["mechanical_calls"] == 2


def test_powershell_commands_are_classified_like_bash_commands():
    result = _scan([_use("a", "PowerShell", command="git status"), _use("b", "PowerShell", command="Invoke-WebRequest http://x"),
                    _use("c", "ToolSearch", query="select:Read")])
    assert result["bash"] == {"git": 1, "その他": 1}
    assert result["other_lines"] == [2]
    assert result["mechanical_calls"] == 2          # git と ToolSearch


def test_sample_lines_is_even_and_repeatable():
    lines = list(range(100, 200))
    assert mt.sample_lines(lines, 4) == mt.sample_lines(lines, 4) == [100, 125, 150, 175]
    assert mt.sample_lines([1, 2], 5) == [1, 2]
    assert mt.sample_lines(lines, 0) == []


def test_a_secret_looking_text_stops_the_report():
    assert mt.secret_problem("token: abcdef123456") is not None
    assert mt.secret_problem("| FUNC-1 | 3 | 10 |") is None


def _write_session(directory, name, records):
    (directory / f"{name}.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")


def _run(*args):
    return subprocess.run([sys.executable, str(TOOLS / "measure_transcripts.py"), *args], capture_output=True, text=True, encoding="utf-8")


def test_the_command_measures_only_sessions_that_mention_the_token_enough(tmp_path):
    _write_session(tmp_path, "aaaaaaaa-1", [_human("FUNC-X " * 3), _use("a", "Edit", file_path="/repo/docs/x.md")])
    _write_session(tmp_path, "bbbbbbbb-2", [_human("FUNC-X"), _use("a", "Edit", file_path="/repo/docs/x.md")])
    done = _run("--dir", str(tmp_path), "--token", "FUNC-X", "--min-mentions", "3", "--repo-root", ROOT)
    assert done.returncode == 0, done.stderr
    assert "| FUNC-X | 1 | 1 | 1 |" in done.stdout
    assert "aaaaaaaa" in done.stdout and "bbbbbbbb" not in done.stdout


@pytest.mark.parametrize("args", [
    ["--min-mentions", "0"], ["--min-mentions", "-5"], ["--sample", "-3"], ["--token", ""], ["--token", "  "],
])
def test_a_value_that_would_select_every_session_or_nothing_is_refused(tmp_path, args):
    _write_session(tmp_path, "ffffffff-6", [_human("FUNC-X")])
    argv = ["--dir", str(tmp_path), "--token", "FUNC-X", *args]
    if args[0] == "--token":
        argv = ["--dir", str(tmp_path), *args]
    done = _run(*argv)
    assert done.returncode == 2 and "usage" in done.stderr and done.stdout == ""


def test_the_output_folder_is_created_when_it_does_not_exist(tmp_path):
    _write_session(tmp_path, "gggggggg-7", [_human("FUNC-X")])
    out = tmp_path / "nodir" / "deeper" / "report.md"
    done = _run("--dir", str(tmp_path), "--token", "FUNC-X", "--min-mentions", "1", "--out", str(out))
    assert done.returncode == 0, done.stderr
    assert "FUNC-X" in out.read_text(encoding="utf-8")


def test_the_report_never_contains_text_from_the_conversation(tmp_path):
    secretish = "SECRET_MARKER_TEXT"
    _write_session(tmp_path, "cccccccc-3", [_human(f"FUNC-X {secretish}"), _use("a", "Bash", command=f"echo {secretish}"), _result("a", secretish)])
    done = _run("--dir", str(tmp_path), "--token", "FUNC-X", "--min-mentions", "1")
    assert done.returncode == 0 and secretish not in done.stdout


def test_a_missing_folder_is_an_error_not_an_empty_report(tmp_path):
    done = _run("--dir", str(tmp_path / "none"), "--token", "FUNC-X")
    assert done.returncode == 2 and "無い" in done.stderr


def test_unreadable_lines_are_counted_not_hidden(tmp_path):
    path = tmp_path / "dddddddd-4.jsonl"
    path.write_text('{"type": "user", "message": {"content": "FUNC-X"}}\nnot json FUNC-X\n', encoding="utf-8")
    records, unreadable = mt.read_session(path)
    assert (len(records), unreadable) == (1, 1)
    done = _run("--dir", str(tmp_path), "--token", "FUNC-X", "--min-mentions", "1")
    assert done.returncode == 0 and done.stdout.splitlines()[6].rstrip().endswith("| 1 |")


def test_a_record_that_carries_a_tool_result_is_not_a_human_utterance_even_with_text():
    mixed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": "x"}, {"type": "text", "text": "追加の文"}]}}
    assert _scan([_use("a", "Read", file_path="/repo/a"), mixed])["human_utterances"] == 0


def test_a_script_written_inside_the_repository_is_not_a_helper_script():
    result = _scan([_use("a", "Write", file_path="/repo/tools/x.py"), _use("b", "Write", file_path="/tmp/y.sh")])
    assert result["helper_script_files"] == 1


def test_a_token_that_appears_only_in_a_request_copy_does_not_select_the_session(tmp_path):
    blob = {"type": "api-request-blob", "message": {"content": "FUNC-X FUNC-X FUNC-X"}}
    _write_session(tmp_path, "eeeeeeee-5", [blob, _human("関係の無い話")])
    assert mt.mentions(tmp_path / "eeeeeeee-5.jsonl", "FUNC-X") == 0
