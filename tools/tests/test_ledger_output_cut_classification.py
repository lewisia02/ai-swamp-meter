# `ledger.py` の全サブコマンドが、「台帳・docs を書き換えない」か「書き換える（または、書き換えないと確かめていない）」の
# どちらかに分類されていることの検査。分類は、Hook（LED-02）と ledger.py 自身（`_refuse_in_headless`）が使う（policy.yaml の ledger_command_classes.non_writing）。
# 新しいサブコマンドを足したら、ここで分類を決める。決めるまで、Hook は「書き換える」側（出力を切る呼び出しを確認）に、
# ledger.py はヘッドレスの印があるとき拒否する側に倒れる。
#
# 書き換えない側に入れるのは、実行かコードで、書き換えないと確かめたものだけ。
import pathlib

import pytest
import yaml

from approval_cli_options import all_subcommands

ROOT = pathlib.Path(__file__).resolve().parents[2]
POLICY = yaml.safe_load((ROOT / ".claude" / "hooks" / "policy.yaml").read_text(encoding="utf-8"))
NON_WRITING = set(POLICY["ledger_command_classes"]["non_writing"])

# 台帳（ledger/）か docs/ を書き換える。または、書き換えないと確かめていない（`run-*` は `--override` で台帳に記録する）
WRITING = {
    "apply-mutants", "board", "cancel", "carry-over", "cycle", "env-ready", "human-gate", "import-adversary", "import-catalog",
    "import-failure-review", "import-map", "import-plan", "import-quality", "import-review", "import-test-code-review",
    "init", "init-scope", "legacy", "loop", "plan-gate", "propagate-apply", "propagate-run", "record-check", "record-elements", "record-failure",
    "record-gate", "record-pattern", "record-permanent-fix", "record-reaction", "record-sensitivity", "record-sweep", "recover", "reopen-test-task", "rerun-integration", "resolve-finding",
    "resolve-mutant", "retro", "run", "run-adversary", "run-failure-review", "run-fact-check", "run-integration-analysis", "run-mutants",
    "run-plan", "run-quality-check", "run-review", "run-test-analysis", "run-test-code-review", "stale", "start", "triage-adversary",
    "unit-spec", "validate", "verify-rejects", "wait-open", "wait-resolve",
}


def test_every_subcommand_is_classified():
    subcommands = set(all_subcommands("ledger"))
    unclassified = subcommands - NON_WRITING - WRITING
    assert not unclassified, (
        f"分類されていないサブコマンド：{sorted(unclassified)}。書き換えないなら policy.yaml の ledger_command_classes.non_writing に、"
        "書き換える（または確かめていない）なら、このファイルの WRITING に足す")


def test_classified_names_exist_and_are_not_in_both():
    subcommands = set(all_subcommands("ledger"))
    assert not (NON_WRITING | WRITING) - subcommands, f"存在しないサブコマンド：{sorted((NON_WRITING | WRITING) - subcommands)}"
    assert not NON_WRITING & WRITING, f"両方に分類されている：{sorted(NON_WRITING & WRITING)}"


@pytest.mark.parametrize("name", ["run-adversary", "run-review", "run-quality-check", "run-test-code-review", "run-failure-review"])
def test_run_commands_with_override_are_not_marked_non_writing(name):
    # `--override --by --reason` は、台帳（feature の review_overrides）に判断を記録する
    assert name not in NON_WRITING
