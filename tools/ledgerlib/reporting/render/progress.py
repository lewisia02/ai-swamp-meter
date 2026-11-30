"""進み具合のタブの描画。入力は reporting/progress.py の _progress_data が集めたもの。地図・右の枠は、埋め込んだデータから
assets/progress.js が描く（枠の大きさに合わせて地図を縮めるため）。"""
from __future__ import annotations

from ledgerlib.reporting.render.common import _asset, _json_script

PROGRESS_CSS = _asset("progress.css")
PROGRESS_JS = _asset("progress.js")


def _render_progress_tab(data: dict) -> str:
    return f"""<div class="top">
  <div class="brand" id="brand" title="全体の表示に戻る"><b id="proj"></b><span id="phase"></span></div>
  <div class="flow" id="flow"></div>
  <div class="cost" id="cost"></div>
  <div class="upd" id="upd"></div>
</div>
<main>
  <div class="mapwrap">
    <div class="now" id="now"></div>
    <svg id="map" preserveAspectRatio="xMidYMid meet"></svg>
    <div class="legend" id="legend"></div>
  </div>
  <aside class="side" id="side"></aside>
</main>
{_json_script("data-progress", data)}"""
