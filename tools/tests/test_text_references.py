# 文面が参照するコマンド名・オプション名・設定のキー名が、正本に実在することの検査。
#
# 数字を書かずにキー名で参照する（写しを持たない）ようにすると、参照の側が改名・誤記で腐っても、何も落ちない。
# ここでは、`ledger.py <サブコマンド> --<オプション>` と、`headless_execution.…` などの設定のキー名を文面から取り出し、
# 引数の定義（パーサー）・設定ファイルと突き合わせる。写しの一覧は持たない（部品は reference_check.py）。
#
# 「何も起きない」のが正常な検査なので、先に、わざと間違えた入力で反応することを確かめる（引数の定義と設定は実物から作る）。
import pytest

import reference_check as rc

TABLES = rc.subcommand_tables()
KEYS = rc.config_keys()


def some_subcommand() -> tuple[str, str, list[str]]:
    """オプションを2つ以上持つサブコマンド（実物の引数の定義から）。"""
    for name, options in sorted(TABLES["ledger"].items()):
        if len(options) >= 2:
            return name, sorted(options)[0], sorted(options)
    raise AssertionError("オプションを持つサブコマンドが見つかりません")


def some_dotted_key() -> str:
    paths, _, tops = KEYS
    return sorted(p for p in paths if "." in p and p.split(".")[0] in tops and p.count(".") == 1)[0]


# ---------- 反応の確認（わざと間違えた入力） ----------

def test_a_command_that_does_not_exist_is_reported():
    checked, problems = rc.command_problems("`python tools/ledger.py no-such-subcommand-xyz F-1`", TABLES)

    assert checked == 1 and problems == ["ledger.py に `no-such-subcommand-xyz` というサブコマンドが無い"]


def test_an_option_that_does_not_exist_is_reported():
    name, _, _ = some_subcommand()

    checked, problems = rc.command_problems(f"`python tools/ledger.py {name} F-1 --no-such-option-xyz`", TABLES)

    assert checked == 1 and problems == [f"`ledger.py {name}` に `--no-such-option-xyz` というオプションが無い"]


def test_the_same_tool_name_for_the_other_tool_is_checked_against_that_tool():
    name = sorted(TABLES["ledger"])[0]
    assert name not in TABLES["decisions"]

    _, problems = rc.command_problems(f"`python tools/decisions.py {name}`", TABLES)

    assert problems == [f"decisions.py に `{name}` というサブコマンドが無い"]


def test_a_real_subcommand_with_real_options_passes():
    name, first, options = some_subcommand()

    checked, problems = rc.command_problems(f"`python tools/ledger.py {name} X {first} v {options[-1]}` で…", TABLES)

    assert (checked, problems) == (1, [])


@pytest.mark.parametrize("line", [
    "*ledger.py run-*--override*",                    # サブコマンドのパターン
    "`ledger.py plan-gate *--ex*`",                   # オプションのパターン
    "# ledger.py cmd_run が起動する",                 # 関数名（サブコマンドではない）
    "`ledger.py --help`",                             # サブコマンドを持たない
])
def test_patterns_and_function_names_are_not_taken_as_commands(line):
    checked, problems = rc.command_problems(line, TABLES)

    assert problems == []


def test_help_is_always_allowed():
    name, _, _ = some_subcommand()

    assert rc.command_problems(f"`ledger.py {name} --help`", TABLES) == (1, [])


def test_a_config_path_that_does_not_exist_is_reported():
    top = some_dotted_key().split(".")[0]

    checked, problems = rc.config_key_problems(f"`{top}.no_such_key_xyz` を見る", KEYS)

    assert checked == 1 and problems == [f"設定に `{top}.no_such_key_xyz` というキーが無い"]


def test_a_bare_key_name_that_does_not_exist_is_reported():
    checked, problems = rc.config_key_problems("`max_no_such_key_xyz` を超えたら", KEYS)

    assert checked == 1 and problems == ["設定に `max_no_such_key_xyz` というキーが無い"]


def test_a_real_config_path_and_a_real_key_name_pass():
    path = some_dotted_key()
    leaf = path.split(".")[-1]

    assert rc.config_key_problems(f"`{path}` と `{leaf}` を見る", KEYS)[1] == []


def test_a_path_that_is_not_inside_a_known_top_level_key_is_not_taken_as_a_config_key():
    assert rc.config_key_problems("`some_module.some_function` を呼ぶ", KEYS) == (0, [])


DIGITS = "9" * 3        # 具体的な ID を文面に書かない（コピー単位の検査）。実行時に組み立てる


@pytest.mark.parametrize("line", [
    f"| DEC-{DIGITS} | `ledger.py no-such-subcommand-xyz` を使う |",
    f"| TBD-{DIGITS} | `ledger.py no-such-subcommand-xyz` を使う |",
    f"| 1.5 | {2000 + 26}-01-01 | メイン | `ledger.py no-such-subcommand-xyz` を足した |",
])
def test_record_rows_are_not_checked(line):
    # 決定・未決事項・変更履歴の行は、その時点の事実で、今の名前に合わせて直すものではない
    assert rc.RECORD_ROW.match(line)


def test_scanning_skips_record_rows_and_reports_the_other_rows_of_the_same_file():
    text = "\n".join([f"| DEC-{DIGITS} | `ledger.py no-such-subcommand-xyz` |",
                      "| 手順 | `ledger.py no-such-subcommand-xyz` |",
                      "`max_no_such_key_xyz`"])

    commands, key_refs, problems = rc.scan_text("docs/x.md", text, TABLES, KEYS)

    assert (commands, key_refs) == (1, 1)
    assert problems == ["docs/x.md:2　ledger.py に `no-such-subcommand-xyz` というサブコマンドが無い",
                        "docs/x.md:3　設定に `max_no_such_key_xyz` というキーが無い"]


def test_config_keys_are_not_checked_in_a_file_that_is_not_text_documentation():
    commands, key_refs, problems = rc.scan_text("tools/data.json", "`max_no_such_key_xyz`", TABLES, KEYS)

    assert (key_refs, problems) == (0, [])


@pytest.mark.parametrize("line", [
    "| REQ-XXX | `ledger.py no-such-subcommand-xyz` を使う |",
    "| 手順 | `ledger.py no-such-subcommand-xyz` を使う |",
])
def test_ordinary_table_rows_are_checked(line):
    assert not rc.RECORD_ROW.match(line)
    assert rc.command_problems(line, TABLES)[1]


# ---------- 実物 ----------

def test_the_checker_reads_the_real_definitions():
    assert TABLES["ledger"] and TABLES["decisions"]
    assert set(rc.subcommand_tables()["ledger"]) == set(TABLES["ledger"])
    assert KEYS[0] and KEYS[2]


def test_every_command_and_option_written_in_the_text_exists():
    commands, _, problems = rc.scan(rc.reference_files(), TABLES, KEYS)

    assert commands > 0                                        # 何も取り出せていない（検査が空で通る）ことを防ぐ
    assert not [p for p in problems if "というサブコマンドが無い" in p or "というオプションが無い" in p], "\n".join(problems)


def test_every_config_key_written_in_the_text_exists():
    _, key_refs, problems = rc.scan(rc.reference_files(), TABLES, KEYS)

    assert key_refs > 0
    assert not [p for p in problems if "というキーが無い" in p], "\n".join(problems)


def test_no_file_in_the_scanned_range_is_unreadable():
    _, _, problems = rc.scan(rc.reference_files(), TABLES, KEYS)

    assert not [p for p in problems if "読めない" in p]


def test_the_scanned_range_includes_the_skills_and_the_tools():
    files = {p.relative_to(rc.ROOT).as_posix() for p in rc.reference_files()}

    assert any(f.startswith(".claude/skills/") for f in files) and any(f.startswith("tools/ledgerlib/") for f in files)
    assert not any(f.startswith("tools/tests/") for f in files)         # テストは、わざと間違った名前を持つ
