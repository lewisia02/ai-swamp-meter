"""ledger.py・decisions.py の引数の定義から、`--by` を持つサブコマンドと、その選択肢（フラグ）を取り出す。

両ツールは main() の中で引数の定義を組み立てるため、parse_args の呼び出しで止めて、組み立て済みの定義を読む
（ツールの本体は実行しない）。test_approval_command_coverage.py が使う。
"""
from __future__ import annotations

import argparse
import importlib
import pathlib
import sys

TOOLS = pathlib.Path(__file__).resolve().parents[1]


class _Captured(Exception):
    def __init__(self, parser: argparse.ArgumentParser):
        super().__init__("captured")
        self.parser = parser


def _capture_parser(module_name: str) -> argparse.ArgumentParser:
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    module = importlib.import_module(module_name)
    original = argparse.ArgumentParser.parse_args

    def stop(self, *args, **kwargs):
        raise _Captured(self)

    argparse.ArgumentParser.parse_args = stop
    try:
        try:
            module.main()
        except _Captured as captured:
            return captured.parser
    finally:
        argparse.ArgumentParser.parse_args = original
    raise AssertionError(f"{module_name}.main() が parse_args を呼ばなかった")


def all_subcommands(module_name: str) -> dict[str, list[str]]:
    """{サブコマンド名: そのサブコマンドの選択肢（--で始まるもの）}。すべてのサブコマンド。"""
    parser = _capture_parser(module_name)
    result: dict[str, list[str]] = {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                result[name] = sorted({o for a in sub._actions for o in a.option_strings if o.startswith("--")})
    return result


def all_parsers(module_name: str) -> dict[str, argparse.ArgumentParser]:
    """{サブコマンド名: その解析器}。最上位の解析器は、名前を "" にして含める。"""
    parser = _capture_parser(module_name)
    result = {"": parser}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            result.update(action.choices)
    return result


def subcommands_with_by(module_name: str) -> dict[str, list[str]]:
    """{サブコマンド名: そのサブコマンドの選択肢（--で始まるもの）}。`--by` を持つものだけ。"""
    return {name: options for name, options in all_subcommands(module_name).items() if "--by" in options}
