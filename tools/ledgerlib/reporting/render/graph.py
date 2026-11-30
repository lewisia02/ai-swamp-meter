"""機能一覧と結合テストのページ（docs/overview.html）の描画。入力は reporting/graph.py の _graph_data が集めたもの。
タブは「進み具合」（いつも最初に開く）と「結合テスト」の2つ。"""
from __future__ import annotations

import html

from ledgerlib.reporting.render.common import _asset
from ledgerlib.reporting.render.it_tab import IT_TAB_CSS, IT_TAB_JS, _render_integration_tab
from ledgerlib.reporting.render.progress import PROGRESS_CSS, PROGRESS_JS, _render_progress_tab

PAGE_CSS = _asset("page.css")
PAGE_JS = _asset("page.js")   # 2つのタブの JS が使う共通の部品（esc・$）とタブの切り替え。タブの JS より前に置く


def _render_graph_html(data: dict) -> str:
    it = data["it"]
    new_badge = f'<span class="new">+{it["new_count"]}</span>' if it["new_count"] else ""
    version = f"機能一覧 版{data['catalog_version'] or '-'}（承認：{data['approved_by'] or '-'}）"
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<title>機能一覧と結合テスト</title>
<style>
{PAGE_CSS}
{PROGRESS_CSS}
{IT_TAB_CSS}
</style>
</head>
<body>
<nav class="tabs" title="{html.escape(version)}。Task Ledger から毎回作る（ledger.py board）"><button data-t="progress">進み具合</button><button data-t="it">結合テスト{new_badge}</button></nav>
<div class="tab" id="t-progress">
{_render_progress_tab(data["progress"])}
</div>
<div class="tab" id="t-it">
{_render_integration_tab(it)}
</div>
<script>
{PAGE_JS}
{PROGRESS_JS}
{IT_TAB_JS}
// ?tab=it で結合テストのタブを開く（画面写真用）
window.showTab(new URLSearchParams(location.search).get("tab") === "it" ? "it" : "progress");
</script>
</body>
</html>
"""
