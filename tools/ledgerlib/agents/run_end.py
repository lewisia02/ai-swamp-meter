"""ヘッドレスの起動（`claude -p`）が終わったことを、登録された関数に知らせる中立の呼び出し口。

台帳のコードは、通知の先（開発の記録の送信など）を知らない。入口の `ledger.py`（`ledgerlib` の外）が、`register` で関数を登録する。
登録が無ければ（テスト・別の入口）、何も起きない。関数の名前は、ledgerlib 全体で1回だけ定義する決まり（conftest が検査）のため、`run_end` を含める。通知の先がどんな例外で終わっても、実行の結果は変えない。

通知するのは、起動の結果が記録として確定した点だけ：Task の実行（成功・失敗・打ち切り・claude が無い）と、独立分析・レビューなどの
軽量な記録の保存の後。途中で止めた実行（Ctrl+C・recover）は、結果を持たないので通知しない。
"""
from __future__ import annotations

import sys
from typing import Callable

#: 通知先の関数。引数：種類（"task"＝台帳の実行の記録／"local"＝台帳を通さない軽量な記録）、記録の辞書、軽量な記録のファイル名（拡張子なし）
RunEndHandler = Callable[[str, dict, str], None]

_handlers: list[RunEndHandler] = []


def register_run_end_handler(handler: RunEndHandler) -> None:
    """通知先を足す（同じ関数は1回だけ）。"""
    if handler not in _handlers:
        _handlers.append(handler)


def unregister_all_run_end_handlers() -> None:
    """登録をすべて外す（テストが、登録を空にして確かめ、終わったら戻すために使う）。"""
    _handlers.clear()


def notify_run_end(kind: str, record: dict, stem: str = "") -> None:
    """登録された関数に、1回分の起動の結果を知らせる。関数が例外を投げても、型名を1行出すだけで、呼び出し元には出さない。"""
    for handler in list(_handlers):
        try:
            handler(kind, record, stem)
        except Exception as exc:  # noqa: BLE001  付随の通知の境界。実行の結果を守る。メッセージは出さない（接続文字列などを含みうる）
            print(f"注意：実行の終了の通知先が、エラーで終わりました（{type(exc).__name__}）。実行の結果は変わりません", file=sys.stderr)
