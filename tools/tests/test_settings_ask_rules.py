# .claude/settings.json の permissions.ask（人の判断を記録するコマンドの確認）の回帰テスト。
#
# - plan-gate は、記録する操作（--approve・--reject）だけ確認を挟む。--check（承認の前提の検査だけ。何も記録しない）は、
#   ユーザーに承認を求める前に読み取りで確かめるためのもので、確認を挟むと、確かめる手段として使いにくい。
# - human-gate など、ほかの規則は変えない。
# 一致は、規則の中の `*` を任意の文字列とみなして確かめる（`Bash(...)`・`PowerShell(...)`の括弧の中身）。
import fnmatch
import json
import re
from pathlib import Path

import pytest

SETTINGS = Path(__file__).resolve().parents[2] / ".claude" / "settings.json"


def asks(tool: str) -> list[str]:
    rules = json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]["ask"]
    return [m.group(1) for r in rules if (m := re.fullmatch(rf"{tool}\((.*)\)", r))]


def needs_confirmation(tool: str, command: str) -> bool:
    return any(fnmatch.fnmatchcase(command, pattern) for pattern in asks(tool))


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("command", [
    "python tools/ledger.py plan-gate FUNC-XXX --approve --by STK-XX",
    "python tools/ledger.py plan-gate FUNC-XXX --by STK-XX --approve",
    "python tools/ledger.py plan-gate FUNC-XXX --reject --by STK-XX --note x",
    "python tools/ledger.py plan-gate FUNC-XXX --by STK-XX --note x --reject",
    "python tools/ledger.py human-gate FUNC-XXX --approve --by STK-XX",
    "python tools/ledger.py human-gate FUNC-XXX --check",          # human-gateの規則は変えない
])
def test_recording_commands_still_ask(tool: str, command: str):
    assert needs_confirmation(tool, command), command


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("command", [
    "python tools/ledger.py plan-gate FUNC-XXX --check",
    "python tools/ledger.py plan-gate INT-XXX --check",
    "python tools/ledger.py plan-gate FUNC-XXX --check --accept-major RVF-001 --accept-major-ref TBD-001",
])
def test_plan_gate_check_does_not_ask(tool: str, command: str):
    assert not needs_confirmation(tool, command), command
