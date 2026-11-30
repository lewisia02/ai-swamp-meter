"""描画の共通の部品：render/assets/ の静的なファイルの読み込みと、集めたデータの埋め込み。"""
from __future__ import annotations

import json

from ledgerlib.paths import RENDER_ASSETS_DIR


def _asset(name: str) -> str:
    """render/assets/ のファイルの中身。改行は \\n にそろえて読む（core.autocrlf で作業ツリーのファイルが CRLF に
    なっていても、生成する HTML を変えないため）。"""
    with open(RENDER_ASSETS_DIR / name, encoding="utf-8") as f:
        return f.read()


def _json_script(element_id: str, data: object) -> str:
    """集めたデータを、JS が読む JSON としてページに埋め込む（実行されない type="application/json"）。
    台帳の文字列（機能名など）がページの構造を壊さないよう、< > & を \\uXXXX にする（</script> で閉じられない）。"""
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/json" id="{element_id}">{text}</script>'
