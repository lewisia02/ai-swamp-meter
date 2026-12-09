# 人の判断を記録するコマンド（`--by` を持つサブコマンド）が、どの層で確認されるかの網羅の検査。
#
# 確認の主は settings.json の permissions.ask（Hookがallowを返しても確認が出る・Hookが動かなくても効く）。
# Hook（policy.yaml の human_decision_commands）は、そのうち状態を進める承認を、二重の歯止めとして持つ（.claude/README.md）。
# 以前は、2つの層の一覧がずれ、どちらにも無い承認（decisions.py approve 等）や、Hookにしか無い承認（legacy・cancel）があった。
# ここでは、ledger.py・decisions.py の引数の定義から `--by` を持つサブコマンドを取り出し、次を検査する。
# - すべてが下の CLASSIFICATION のどれかに分類されている（新しいサブコマンドを足したら、ここで分類を決める）
# - "settings" の行は、settings.json の ask に Bash・PowerShell の両方の形がある。例のコマンドが、そのどれかに一致する
# - "hook" を含む行は、Hookが例のコマンドを ask にする。含まない行は、Hookは ask にしない（分担を保つ）
import fnmatch
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

import pytest
import yaml

from approval_cli_options import all_parsers, subcommands_with_by

# 設定（settings.json・policy.yaml・Hook）の置き場所。APPROVAL_COVERAGE_ROOT に別の版を指定すると、その版に当てられる（直す前の版で落ちることの確認用）
ROOT = pathlib.Path(os.environ.get("APPROVAL_COVERAGE_ROOT") or pathlib.Path(__file__).resolve().parents[2])
SETTINGS = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
POLICY = yaml.safe_load((ROOT / ".claude" / "hooks" / "policy.yaml").read_text(encoding="utf-8"))
HOOK = ROOT / ".claude" / "hooks" / "enforce_scope.py"
_LOG_DIR = tempfile.mkdtemp(prefix="approval_coverage_logs_")

# (ツール, サブコマンド): (層, settings.json の ask の形, 例のコマンド, 確認しない理由)
#   層："settings+hook"（状態を進める承認）／"settings"／"none"（確認しない。理由を書く）
CLASSIFICATION = {
    ("ledger", "plan-gate"): ("settings+hook", ["*ledger.py plan-gate *--approve*", "*ledger.py plan-gate *--reject*"],
                              "python tools/ledger.py plan-gate F-1 --approve --by S", None),
    ("ledger", "human-gate"): ("settings+hook", ["*ledger.py human-gate *"],
                               "python tools/ledger.py human-gate F-1 --approve --by S", None),
    ("ledger", "legacy"): ("settings+hook", ["*ledger.py legacy *"],
                           "python tools/ledger.py legacy F-1 --accept --by S --reason x", None),
    ("ledger", "cancel"): ("settings+hook", ["*ledger.py cancel *"],
                           "python tools/ledger.py cancel T-1 --by S --reason x", None),
    ("ledger", "cycle"): ("settings+hook", ["*ledger.py cycle *--override*"],
                          "python tools/ledger.py cycle T-1 --override --by S --reason x", None),
    ("ledger", "loop"): ("settings+hook", ["*ledger.py loop *--max-cost*"],
                         "python tools/ledger.py loop F-1 --until 18:00 --max-cost 20 --by S", None),
    ("ledger", "run-adversary"): ("settings+hook", ["*ledger.py run-*--override*"],
                                  "python tools/ledger.py run-adversary F-1 --override --by S --reason x", None),
    ("ledger", "run-quality-check"): ("settings+hook", ["*ledger.py run-*--override*"],
                                      "python tools/ledger.py run-quality-check F-1 --override --by S --reason x", None),
    ("ledger", "run-review"): ("settings+hook", ["*ledger.py run-*--override*"],
                               "python tools/ledger.py run-review F-1 --override --by S --reason x", None),
    ("ledger", "run-test-code-review"): ("settings+hook", ["*ledger.py run-*--override*"],
                                         "python tools/ledger.py run-test-code-review F-1 --override --by S --reason x", None),
    ("ledger", "run-failure-review"): ("settings+hook", ["*ledger.py run-*--override*"],
                                       "python tools/ledger.py run-failure-review T-1 --override --by S --reason x", None),
    ("ledger", "import-catalog"): ("settings", ["*ledger.py import-catalog *--by*"],
                                   "python tools/ledger.py import-catalog runs/c.yaml --by S", None),
    ("ledger", "import-map"): ("settings", ["*ledger.py import-map *--by*"],
                               "python tools/ledger.py import-map runs/m.yaml --by S", None),
    ("ledger", "env-ready"): ("settings", ["*ledger.py env-ready *"],
                              "python tools/ledger.py env-ready ENV-1 --by S", None),
    ("ledger", "record-check"): ("settings", ["*ledger.py record-check *"],
                                 "python tools/ledger.py record-check IT-1 --result pass --by S", None),
    ("ledger", "validate"): ("settings", ["*ledger.py validate *--accept-error*", "*ledger.py validate *--accept-unaudited*"],
                             "python tools/ledger.py validate T-1 --accept-unaudited --by S", None),
    ("ledger", "record-sensitivity"): ("settings", ["*ledger.py record-sensitivity *--ex*"],
                                       "python tools/ledger.py record-sensitivity IT-1 --exempt x --by S", None),
    ("ledger", "record-gate"): ("settings", ["*ledger.py record-gate *--accept-major*"],
                                "python tools/ledger.py record-gate F-1 --method m --accept-major RVF-1 --by S", None),
    ("ledger", "record-failure"): ("settings", ["*ledger.py record-failure *--final*"],
                                   "python tools/ledger.py record-failure T-1 --class c --note n --final --by S", None),
    ("ledger", "resolve-mutant"): ("settings", ["*ledger.py resolve-mutant *"],
                                   "python tools/ledger.py resolve-mutant MUT-1 --equivalent --reason x --by S", None),
    ("decisions", "approve"): ("settings", ["*decisions.py approve *"], "python tools/decisions.py approve DEC-1 --by S", None),
    ("decisions", "hold"): ("settings", ["*decisions.py hold *"], "python tools/decisions.py hold DEC-1 --by S", None),
    ("decisions", "reject"): ("settings", ["*decisions.py reject *"], "python tools/decisions.py reject DEC-1 --by S", None),
    # start は、--reason の有無で層が違う。--reason なし（依存先が完了済み・待つ未決事項が決まった着手）は日常の操作で、確認を増やすと承認が反射的になるため、確認しない。
    # --reason 付き（依存先が未完了のまま・待つ未決事項が決まる前に着手する、人の判断）は確認する
    ("ledger", "start", ""): ("none", [], "python tools/ledger.py start F-1 --by S",
                              "依存先が完了済み・待つ未決事項が決まった着手の記録（draft→ready）。日常の操作で、確認を増やすと承認が反射的になる"),
    ("ledger", "start", "--reason"): ("settings", ["*ledger.py start *--reason*"],
                                      "python tools/ledger.py start F-1 --by S --reason x", None),
    ("ledger", "record-elements"): ("settings", ["*ledger.py record-elements *"],
                                    "python tools/ledger.py record-elements F-1 --elements x --by S --reason x", None),
    # triage-adversary も、--without-fact-check の有無で層が違う。仕分けそのものは AI の日常の操作。
    # 事実確認の記録なしで仕分けるのは、人の判断（--by が必須）なので確認する
    ("ledger", "triage-adversary", ""): ("none", [], "python tools/ledger.py triage-adversary RVF-1 --action fix_plan --reason x",
                                         "仕分けは、事実確認の記録を読んだ AI が行う日常の操作。致命的・重要は、記録が無ければ ledger.py が拒否する"),
    ("ledger", "triage-adversary", "--without-fact-check"): (
        "settings", ["*ledger.py triage-adversary *--without-fact-check*"],
        "python tools/ledger.py triage-adversary RVF-1 --action fix_plan --reason x --without-fact-check y --by S", None),
}
# キーは (ツール, サブコマンド) か、(ツール, サブコマンド, 区別するオプション)。同じサブコマンドで、層が違う形を分けて書ける。前者は区別なし("")にそろえる
CLASSIFICATION = {(key + ("",))[:3] if len(key) == 2 else key: value for key, value in CLASSIFICATION.items()}


def _ask_rules() -> list[str]:
    return SETTINGS.get("permissions", {}).get("ask", [])


def _hook_decision(command: str) -> str | None:
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(ROOT), ENFORCE_SCOPE_LOG_DIR=_LOG_DIR)
    payload = {"tool_name": "Bash", "agent_type": None, "tool_input": {"command": command}, "cwd": str(ROOT)}
    proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env)
    # 何も出力しない＝通す、と読むため、Hook が動かなかった場合を「通す」と取り違えない
    assert proc.returncode == 0, f"Hook が異常終了しました（終了コード {proc.returncode}）：{proc.stderr.decode('utf-8', errors='replace')[-400:]}"
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


def test_every_subcommand_with_by_is_classified():
    actual = {("ledger", name) for name in subcommands_with_by("ledgerlib.cli")}
    actual |= {("decisions", name) for name in subcommands_with_by("decisions")}
    classified = {key[:2] for key in CLASSIFICATION}
    missing = actual - classified
    stale = classified - actual
    assert not missing, f"--by を持つのに、確認の層が決まっていないサブコマンド: {sorted(missing)}"
    assert not stale, f"分類にあるが、--by を持たない（または無い）サブコマンド: {sorted(stale)}"


@pytest.mark.parametrize("key", sorted(CLASSIFICATION), ids=lambda k: f"{k[0]}:{k[1]}" + (f":{k[2]}" if k[2] else ""))
def test_each_subcommand_is_asked_by_the_classified_layer(key):
    layer, patterns, example, reason_none = CLASSIFICATION[key]
    if layer == "none":
        assert reason_none, f"{key}: 確認しないなら理由を書く"
        assert not any(fnmatch.fnmatchcase(example, rule[len("Bash("):-1]) for rule in _ask_rules() if rule.startswith("Bash("))
        assert _hook_decision(example) != "ask"
        return
    for pattern in patterns:
        for tool in ("Bash", "PowerShell"):
            assert f"{tool}({pattern})" in _ask_rules(), f"settings.json の ask に無い: {tool}({pattern})"
    assert any(fnmatch.fnmatchcase(example, p) for p in patterns), f"{key}: 例のコマンドが settings の形に一致しない: {example}"
    if "hook" in layer:
        assert _hook_decision(example) == "ask", f"{key}: Hookが確認にしない: {example}"
    else:
        assert _hook_decision(example) != "ask", f"{key}: settings だけで確認するはずが、Hookも確認にしている: {example}"


@pytest.mark.parametrize("module_name", ["ledgerlib.cli", "decisions"])
def test_no_parser_accepts_abbreviated_options(module_name):
    # 確認の規則は完全な綴り（--approve）に当てる。解析器が省略形（--ap）を受け付けると、確認に当たらない綴りで同じ操作ができる
    loose = [name for name, parser in all_parsers(module_name).items() if parser.allow_abbrev]
    assert not loose, f"{module_name}: 選択肢の省略形を受け付ける解析器: {loose}"


@pytest.mark.parametrize("module_name, argv", [
    ("ledgerlib.cli", ["plan-gate", "F-1", "--ap", "--by", "S"]),
    ("ledgerlib.cli", ["cycle", "T-1", "--ov"]),
    ("decisions", ["approve", "DEC-1", "--b", "S"]),
])
def test_an_abbreviated_option_is_rejected(module_name, argv):
    parser = all_parsers(module_name)[""]
    with pytest.raises(SystemExit) as stopped:
        parser.parse_args(argv)
    assert stopped.value.code == 2


def test_the_full_spelling_is_still_accepted():
    # 上の拒否が、綴りと無関係に落ちているのでないこと
    args = all_parsers("ledgerlib.cli")[""].parse_args(["plan-gate", "F-1", "--approve", "--by", "S"])
    assert args.approve and args.by == "S"


_HUMAN_ONLY = re.compile(r"人の判断|ユーザーが判断|ユーザーの判断|ユーザーだけ")


@pytest.mark.parametrize("module_name", ["ledgerlib.cli", "decisions"])
def test_an_option_described_as_a_human_decision_belongs_to_a_subcommand_with_by(module_name):
    # 説明に「人の判断」と書いた選択肢を持つサブコマンドは --by を持つ（持てば、上の分類の検査が確認の層を決めさせる）
    without_by = []
    for name, parser in all_parsers(module_name).items():
        options = {o for a in parser._actions for o in a.option_strings}
        human = [a.option_strings[0] for a in parser._actions if a.option_strings and _HUMAN_ONLY.search(a.help or "")]
        if name and human and "--by" not in options:
            without_by.append((name, human))
    assert not without_by, f"{module_name}: 人の判断と説明するのに、--by を持たないサブコマンド: {without_by}"


def test_every_hook_approval_rule_is_also_in_settings():
    # Hookの承認の規則は、settings.json にもある承認の二重の歯止めに限る（Hookにしか無い承認を作らない）
    hook_ids = {rule["id"] for rule in POLICY["human_decision_commands"]}
    covered = set()
    for key, (layer, patterns, example, _) in CLASSIFICATION.items():
        if "hook" in layer:
            for rule in POLICY["human_decision_commands"]:
                if re.search(rule["pattern"], example):
                    covered.add(rule["id"])
    assert hook_ids == covered, f"settings.json に対応する分類が無いHookの規則: {sorted(hook_ids - covered)}"
