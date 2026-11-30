"""文面が参照するコマンド名・オプション名・設定のキー名が、正本に実在するかを調べる部品（test_text_references.py が使う）。

正本は、引数の定義（ledger.py・decisions.py の `main()` が組み立てるパーサー）と、設定ファイル
（tools/ledger_rules.yaml・project_scope.yaml・その雛形）。写しの一覧は持たず、文面から決まった形を取り出して正本と比べる
（散文に値を写さず、キー名で参照するときに、参照の側が改名・誤記で腐らないようにするため）。
"""
from __future__ import annotations

import pathlib
import re
import sys

import yaml

from approval_cli_options import all_subcommands

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
TEXT_SUFFIXES = {".md", ".py", ".yaml", ".yml", ".json", ".txt"}
SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules"}
SKIP_NAMES = {"settings.local.json"}

# `ledger.py <サブコマンド> …` の形。サブコマンドの直後が英数字・`_` でないこと（`ledger.py cmd_run` を除く。日本語の語尾は許す）
COMMAND = re.compile(r"\b(ledger|decisions)\.py\s+([a-z][a-z0-9*-]*)(?![A-Za-z0-9_])([^`\n]*)")
# `--オプション`。`--ex*` のように `*` で終わるパターンは除く
OPTION = re.compile(r"(?<![A-Za-z0-9_-])(--[a-z][a-z0-9-]*)(?![A-Za-z0-9_*-])")
# 記録の行（決定・未決事項・変更履歴の表の行）は、その時点の事実で、今の名前に合わせて直すものではない
RECORD_ROW = re.compile(r"^\|\s*(?:DEC-\d+|TBD-\d+|\d+(?:\.\d+)+\s*\|\s*20\d\d-\d\d-\d\d|20\d\d-\d\d-\d\d)")
# バッククォートで囲んだ設定のキー名。ドット区切りのパスと、キー名だけの形
BARE_KEY = re.compile(r"`((?:max_[a-z_]+|[a-z_]+_(?:sec|seconds|usd)|required_from_process_version|gate_phrase|hidden_paths|current_version))`")


def subcommand_tables() -> dict[str, dict[str, set[str]]]:
    return {tool: {name: set(options) for name, options in all_subcommands(tool).items()} for tool in ("ledger", "decisions")}


def command_problems(line: str, tables: dict[str, dict[str, set[str]]]) -> tuple[int, list[str]]:
    """1行の（取り出したコマンドの数, 食い違いの説明）。`*` を含む名前（パターン）と `--help` は除く。"""
    checked, problems = 0, []
    for m in COMMAND.finditer(line):
        tool, sub, rest = m.group(1), m.group(2), m.group(3)
        if "*" in sub:
            continue
        checked += 1
        table = tables[tool]
        if sub not in table:
            problems.append(f"{tool}.py に `{sub}` というサブコマンドが無い")
            continue
        problems += [f"`{tool}.py {sub}` に `{opt}` というオプションが無い" for opt in OPTION.findall(rest)
                     if opt != "--help" and opt not in table[sub]]
    return checked, problems


def config_keys() -> tuple[set[str], set[str], set[str]]:
    """（ドット区切りのパス全部, キー名全部, 最上位のキー名）。ledger_rules.yaml・project_scope.yaml・その雛形から。"""
    paths: set[str] = set()
    names: set[str] = set()
    tops: set[str] = set()

    def walk(node, prefix: tuple[str, ...]) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                here = prefix + (str(key),)
                paths.add(".".join(here))
                names.add(str(key))
                if len(here) == 1:
                    tops.add(str(key))
                walk(value, here)

    for rel in ("tools/ledger_rules.yaml", "project_scope.yaml", "tools/project_scope.template.yaml"):
        path = ROOT / rel
        if path.is_file():
            walk(yaml.safe_load(path.read_text(encoding="utf-8")), ())
    return paths, names, tops


def config_key_problems(line: str, keys: tuple[set[str], set[str], set[str]]) -> tuple[int, list[str]]:
    """1行の（取り出したキー名の数, 食い違いの説明）。"""
    paths, names, tops = keys
    dotted = re.compile(r"`((?:" + "|".join(sorted(map(re.escape, tops), key=len, reverse=True)) + r")\.[a-z_][a-z0-9_.]*)`")
    checked, problems = 0, []
    for token in dotted.findall(line):
        checked += 1
        stem = token.rstrip(".")
        if stem not in paths:
            problems.append(f"設定に `{token}` というキーが無い")
    for token in BARE_KEY.findall(line):
        checked += 1
        if token not in names:
            problems.append(f"設定に `{token}` というキーが無い")
    return checked, problems


def _skip(path: pathlib.Path) -> bool:
    return bool(set(path.parts) & SKIP_DIRS) or path.name in SKIP_NAMES


def reference_files() -> list[pathlib.Path]:
    """文面を調べる対象：コピー単位（.claude/・tools/ のうちテストを除く・docs/README.md）と、案件の文書のうち書いてよい種別のもの。
    テストは、わざと間違った名前を書く入力を持つため除く。生成される文書・過去の記録は、その時点の事実のため除く。"""
    files: list[pathlib.Path] = [ROOT / "docs" / "README.md"]
    for base in (ROOT / ".claude", TOOLS):
        for path in base.rglob("*"):
            if path.is_file() and path.suffix in TEXT_SUFFIXES and not _skip(path) and TOOLS / "tests" not in path.parents:
                files.append(path)
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    from ledgerlib.domain.propagate import PropagationError, kind_of, propagation_config, searchable_files
    from ledgerlib.vocab import PROPAGATION_WRITABLE
    try:
        conf = propagation_config()
    except PropagationError:
        return files        # 案件の設定が無い（別案件のコピー先）。コピー単位だけを調べる
    found, _ = searchable_files(conf["searchable_paths"])
    files += [ROOT / rel for rel in found
              if rel.startswith("docs/") and rel.endswith(".md") and kind_of(rel, conf) == PROPAGATION_WRITABLE]
    return sorted(set(files))


def scan_text(rel: str, text: str, tables, keys) -> tuple[int, int, list[str]]:
    """1つのファイルの（取り出したコマンドの数, 取り出したキー名の数, 食い違いの一覧「ファイル:行　説明」）。記録の行は調べない。"""
    commands = key_refs = 0
    problems: list[str] = []
    check_keys = pathlib.PurePosixPath(rel).suffix in {".md", ".yaml", ".yml", ".py"} and rel not in ("tools/ledger_rules.yaml", "project_scope.yaml")
    for number, line in enumerate(text.splitlines(), 1):
        if RECORD_ROW.match(line):
            continue
        c, found = command_problems(line, tables)
        commands += c
        problems += [f"{rel}:{number}　{why}" for why in found]
        if check_keys:
            k, found = config_key_problems(line, keys)
            key_refs += k
            problems += [f"{rel}:{number}　{why}" for why in found]
    return commands, key_refs, problems


def scan(files: list[pathlib.Path], tables, keys) -> tuple[int, int, list[str]]:
    """（取り出したコマンドの数, 取り出したキー名の数, 食い違いの一覧「ファイル:行　説明」）。"""
    commands = key_refs = 0
    problems: list[str] = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            problems.append(f"{rel}：読めない")
            continue
        c, k, found = scan_text(rel, text, tables, keys)
        commands, key_refs, problems = commands + c, key_refs + k, problems + found
    return commands, key_refs, problems
