// ページの枠：2つのタブ（progress.js・it_tab.js）が使う共通の部品と、タブの切り替え。この後に progress.js・it_tab.js を続けて置く。
// 台帳の文字列を HTML に入れるときは、必ず esc を通す
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const $ = id => document.getElementById(id);

// 結合テストの状態ごとの帯と凡例。names は Python が渡す並びと表示名（{状態: [名前, 短い名前]}。並びは合格 → 再実行 → 失敗 → 未実行 → 前提待ち）。
// 帯の長さは total（省略時は counts の合計）に対する割合
const stateBar = (counts, names, total) => {
  const keys = Object.keys(names).filter(s => counts[s]);
  const n = total || keys.reduce((a, s) => a + counts[s], 0);
  return `<div class="sbar" title="${esc(keys.map(s => names[s][0] + " " + counts[s]).join("・"))}">${keys.map(s => `<i class="${s}" style="width:${100 * counts[s] / n}%"></i>`).join("")}</div>`;
};
const stateKey = (counts, names) => `<div class="skey">${Object.keys(names).filter(s => counts[s]).map(s => `<span class="k ${s}">${esc(names[s][0])}<b>${counts[s]}</b></span>`).join("")}</div>`;

// タブの切り替え。進み具合のタブは、見えたときに枠の大きさに合わせて描き直す（tabshown）
window.showTab = function (t) {
  document.querySelectorAll(".tabs button, .tab").forEach(x => x.classList.remove("on"));
  document.querySelector('.tabs button[data-t="' + t + '"]').classList.add("on");
  const tab = $("t-" + t);
  tab.classList.add("on");
  tab.dispatchEvent(new Event("tabshown"));
};
document.querySelectorAll(".tabs button").forEach(b => { b.onclick = () => window.showTab(b.dataset.t); });
