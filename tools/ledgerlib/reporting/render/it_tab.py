"""結合テストのタブの描画。入力は reporting/graph.py の _integration_tab_data が集めたもの。一覧と絞り込みは、
埋め込んだデータから assets/it_tab.js が描く。"""
from __future__ import annotations

import html

from ledgerlib.reporting.render.common import _asset, _json_script

IT_TAB_CSS = _asset("it_tab.css")
IT_TAB_JS = _asset("it_tab.js")


def _render_integration_tab(data: dict) -> str:
    if not data["rows"]:
        e = html.escape
        unimported = "".join(f'<div class="li"><b>{e(u["id"])}</b>{e(u["name"])} <span class="s">{e(u["unit"])}</span></div>'
                             for u in data["unimported"])
        return ('<p class="hint">結合テスト計画がまだありません。結合テスト計画（INT-*）を <code>ledger.py import-plan</code> で'
                '取り込むと、ここに出ます。</p>'
                + (f'<div class="hint">Featureから引き継いだ観点（未取り込み {len(data["unimported"])}）{unimported}</div>'
                   if data["unimported"] else "") + _json_script("data-it", data))
    return f"""<header>
  <h1 id="it-title"></h1>
  <div class="ov" id="it-ov"></div>
  <div class="gates" id="gates"></div>
  <div class="boxes" id="boxes"></div>
</header>
<div class="bar">
  <label>機能・共通部品 <select id="it-filter"><option value="">すべて</option></select></label>
  <label>探す <input id="it-q" placeholder="IT の番号・名前" size="22"></label>
  <span class="count" id="it-count"></span>
  <button class="chip clear" id="it-clear">絞り込みを外す</button>
</div>
<table>
  <colgroup><col style="width:25%"><col style="width:7%"><col style="width:8%"><col style="width:8%"><col style="width:6%">
    <col style="width:7%"><col style="width:7%"><col style="width:8%"><col style="width:9%"><col style="width:15%"></colgroup>
  <thead>
    <tr class="grp"><th colspan="2" style="text-align:left;border-left:0">結合テスト</th><th>依存</th><th colspan="3">実行の準備</th><th>許可</th><th colspan="2">終わった後の評価</th><th>次にやること</th></tr>
    <tr class="col"><th>IT</th><th>種類・確かめ方</th><th class="l">機能</th><th class="l">環境・決定</th><th>テストリスト</th><th>テストコード</th><th class="l">実行できる</th><th class="l">結果</th><th>感度確認・失敗の分類</th><th class="l"></th></tr>
  </thead>
  <tbody id="it-rows"></tbody>
</table>
<div class="hint">許可（実行できる）は、依存と実行の準備がすべてそろっていること。依存の機能は、その IT が使う設計要素の担当の機能が閉じたか。環境は ENV-* が用意済みか（用意したら <code>ledger.py env-ready ENV-xxx --by STK-xxx</code>）、決定は未決でないか。テストリストは、結合テスト計画の承認（plan-gate）。テストコードは、テストコードで確かめるもの（自動・画面の自動）だけ。手で確かめるもの（画面をAIが操作・人が確かめる・業務シナリオ）は、結果を record-check で記録する。評価の「感度確認」は、壊すと落ちることを確かめた記録（締めの前提）。</div>
{_json_script("data-it", data)}"""
