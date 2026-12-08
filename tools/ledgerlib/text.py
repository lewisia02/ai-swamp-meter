"""文字列の整形（Markdownの表のセルなど）と、中身の指紋。"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_CELL_SEP = re.compile(r"(?<!\\)\|")


def _cells(line: str) -> list[str]:
    """表の1行の欄。フォームは値の中の | を \\| と書くので、区切りにせず | に戻す（フォームの閲覧の画面の splitTableRow と同じ読み方）。"""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in _CELL_SEP.split(s)]


def _digest(body: Any) -> str:
    """中身の指紋（sha256の16進）。キーの順に依らない。JSONにできない値（日付など）は文字列にしてから数える。
    計画・報告・パックの「同じ中身か」を見分けるときは、すべてこれを使う（作り方が食い違うと、同じ中身を別物と判定する）。"""
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _cell(text: Any) -> str:
    """Markdownテーブルの1セルに埋め込めるよう、改行を畳み、縦棒をエスケープする。"""
    return " ".join(str(text or "").split()).replace("|", "\\|") or "-"


def _truncate(text: str, limit: int, suffix: str = "…") -> str:
    """limit 字を超える文を、先頭から切り詰めて suffix を付ける。短ければそのまま。"""
    return text if len(text) <= limit else text[:limit] + suffix


def _short(text: Any, limit: int = 60) -> str:
    """一覧（実装チェックリスト）用に、セルの文を先頭から切り詰める。全文は単体テスト仕様書にある。"""
    return _truncate(_cell(text), limit)
