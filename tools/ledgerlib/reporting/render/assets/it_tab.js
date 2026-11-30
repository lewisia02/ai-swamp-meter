// 結合テストのタブ。データは reporting/graph.py の _integration_tab_data が集めたもの（id="data-it" の JSON）。
// 条件がそろっているか・上の枠の件数・札で絞り込む行は、データの値を使う（ここでは判定しない）。esc・$ は page.js が定義する
(function () {
  const el = $("data-it");
  if (!el) return;
  const DATA = JSON.parse(el.textContent);
  if (!DATA.rows.length) return;
  const R = DATA.rows, ORDER = {fail: 0, rerun: 1, ready: 2, wait: 3, pass: 4};
  let filter = null;   // {key, label, ids:Set}
  const p = DATA.plan;
  $("it-title").innerHTML = `結合テスト ${R.length}件<small>${esc(p.id)}（計画の版 ${esc(p.version)}・${esc(p.status)}）</small>`;

  // 上の枠：条件ごとに「通っている件数 / 全体」と、通っていない理由の札
  const chips = [];
  $("gates").innerHTML = DATA.gates.map(g => `<div class="gate${g.key === "runnable" ? " run" : ""}"><div class="h">${esc(g.title)}</div>
    <div class="v">${g.n}<small> / ${g.total}${g.excluded ? `（手で確かめる ${g.excluded} 件は対象外）` : ""}</small></div>
    <div class="chips">${g.chips.map(c => { chips.push({label: g.title + "：" + c.label, ids: new Set(c.ids)}); return `<button class="chip ${esc(c.cls)}" data-c="${chips.length - 1}">${esc(c.label)}</button>`; }).join("")}</div></div>`).join("");

  // 上の枠の下：新たに着手できるようになったもの・次の一手・引き継いだ観点・テストが無いつなぎ目
  const li = (id, text, sub) => `<div class="li"><b>${esc(id)}</b>${esc(text)}${sub ? ` <span class="s">${esc(sub)}</span>` : ""}</div>`;
  const none = '<div class="li s">無し</div>';
  const unlock = DATA.unlock.map(u => { chips.push({label: "次の一手：" + u.label, ids: new Set(u.ids)}); return `<div class="act" data-c="${chips.length - 1}"><b>+${u.only}</b> ${esc(u.label)} <span class="s">関係 ${u.related} 件</span></div>`; }).join("");
  $("boxes").innerHTML = `<div class="box"><h2>前回の生成から新たに着手できるようになった<b>${DATA.new.length}</b></h2>${DATA.new.map(n => li(n.id, n.name)).join("") || none}</div>
    <div class="box"><h2>次の一手（それだけで着手できるようになる件数の順）</h2>${unlock || none}</div>
    <div class="box"><h2>Featureから引き継いだ観点（未取り込み）<b>${DATA.unimported.length}</b></h2>${DATA.unimported.map(u => li(u.id, u.name, u.unit)).join("") || none}</div>
    <div class="box"><h2>テストが無いつなぎ目<b>${DATA.gaps.length}</b></h2>${DATA.gaps.map(g => li(g.id, `${g.from.join(", ")} → ${g.to.join(", ")}`, g.description)).join("")
      || (DATA.map_missing ? '<div class="li s">連携の地図がありません（ledger.py import-map）</div>' : none)}</div>`;

  // 上の枠の上：見取り図。左は締めまでの残り、右は機能 × 種類の表（マスを押すと、札と同じく一覧を絞り込む）
  const ov = DATA.overview, names = ov.state_names;
  const sum = c => Object.values(c).reduce((a, n) => a + n, 0);
  const max = Math.max(1, ...ov.rows.flatMap(r => Object.values(r.cells).map(c => sum(c.counts))));
  const cell = (r, cat) => {
    const c = r.cells[cat];
    if (!c) return `<td class="empty">·</td>`;
    const n = sum(c.counts);
    chips.push({label: `見取り図：${r.id} × ${cat}`, ids: new Set(c.ids)});
    // 数字は合計と、合格以外の状態の件数（その色で）。合格の件数は「合計 − 合格以外」
    const rest = Object.keys(names).filter(s => s !== "pass" && c.counts[s]).map(s => `<span class="c-${s}">${esc(names[s][1])} ${c.counts[s]}</span>`).join("・");
    return `<td class="cell" data-c="${chips.length - 1}"><div style="width:${Math.max(12, 100 * n / max)}%">${stateBar(c.counts, names)}</div><span class="n"><b>${n}</b>${rest}</span></td>`;
  };
  const left = ov.closing.reduce((a, c) => a + c.n, 0);
  $("it-ov").innerHTML = `<div class="left"><h2>締めまでの残り</h2>
      <div class="big">${ov.states.pass}<small> / ${ov.total} 件が今のコードで合格</small></div>${stateBar(ov.states, names, ov.total)}${stateKey(ov.states, names)}
      <div class="rest">${ov.closing.map(c => `<div class="${c.n ? "" : "zero"}"><span>${esc(c.label)}</span><b>${c.n}</b></div>`).join("")}</div>
      <div class="note">${left ? `締めまでに片付けること ${left} 件` : "締めの前提はそろっている"}</div></div>
    <div><h2>どの機能の、どんな結合テストか（マスを押すと、下の一覧を絞り込む）</h2>
      <table class="mx"><colgroup><col style="width:200px">${ov.categories.map(() => "<col>").join("")}</colgroup>
        <thead><tr><th></th>${ov.categories.map(k => `<th>${esc(k)}</th>`).join("")}</tr></thead>
        <tbody>${ov.rows.map(r => `<tr><td class="fn" title="${esc(r.id + " " + r.name)}">${esc(r.id)} ${esc(r.name)}</td>${ov.categories.map(k => cell(r, k)).join("")}</tr>`).join("")}</tbody></table>
      <div class="note">1件の結合テストが、使う機能のすべての行に出る（機能をまたぐもの ${ov.multi} 件。行の合計は延べ）。マスの帯の長さは件数、色は状態</div></div>`;

  $("it-filter").innerHTML += DATA.filters.map(f => `<option value="${esc(f.id)}">${esc(f.label)}</option>`).join("");

  const ok = s => `<span class="ok mark">✓</span>${s ? `<span class="sub">${esc(s)}</span>` : ""}`;
  const wt = s => `<span class="wt mark">…</span><span class="wt">${s}</span>`;
  function row(r) {
    const fw = Object.entries(r.waiting_features);
    const res = {pass: `<span class="ok mark">✓</span>${esc(names.pass[0])}<div class="sub">${esc(r.revision)}</div>`,
      fail: `<span class="ng mark">✗</span><span class="ng">${esc(names.fail[0])}</span>`,
      rerun: `<span class="wt mark">↻</span><span class="wt">${esc(names.rerun[0])}</span><div class="sub">合格 ${esc(r.revision)} の後に製品コードが変わった</div>`,
      ready: `<span class="na">${esc(names.ready[0])}</span>`, wait: `<span class="na">―</span>`}[r.state];
    let ev;
    if (r.state === "fail") ev = r.failure_class ? `分類：${esc(r.failure_class)}<div class="sub">戻し先：${esc(r.failure_fix || "-")}</div>` : `<span class="ng">未分類</span>`;
    else if (r.manual) ev = `<span class="na">対象外（${esc(r.method)}）</span>`;
    else ev = {done: ok("済"), exempt: ok("免除"), none: r.state === "pass" || r.state === "rerun" ? `<span class="wt">無し</span>` : `<span class="na">―</span>`}[r.sensitivity];
    const waits = r.env_waits.concat(r.decision_waits);
    return `<tr data-id="${esc(r.id)}" data-state="${esc(r.state)}"${r.new ? ' data-new="1"' : ""}>
      <td><div class="id">${esc(r.id)}${r.new ? '<span class="nb">NEW</span>' : ""}</div><div class="nm" title="${esc(r.name + "\n期待：" + r.expected)}">${esc(r.name)}</div>
        <div class="sub">${esc(r.features.concat(r.components).join("・"))}</div></td>
      <td class="sub">${esc(r.level)}${r.kind ? "・" + esc(r.kind) : ""}<br>${esc(r.method)}</td>
      <td class="l">${fw.length ? wt(fw.map(([f, els]) => `<span title="${esc(els.join("、"))}">${esc(f)}</span>`).join("、") + " が未完了") : ok("")}</td>
      <td class="l">${waits.length ? wt(esc(waits.join("、")) + " が未用意・未決") : `<span class="ok mark">✓</span><div class="env">${esc(r.env.join(" "))}</div>`}</td>
      <td>${r.ok.spec ? ok("") : wt("未承認")}</td>
      <td>${r.manual ? `<span class="na">不要（${esc(r.method)}）</span>` : r.code_written ? ok(r.task) : `<span class="wt">まだ</span><div class="sub">${esc(r.task)}</div>`}</td>
      <td class="l">${r.ok.runnable ? `<span class="ok mark">✓</span><span class="ok">実行できる</span>` : `<span class="na">✗ できない</span><div class="sub">${esc(r.missing.join("・"))} が未</div>`}</td>
      <td class="l">${res}</td>
      <td>${ev}</td>
      <td class="l nx ${esc(r.next.kind)}">${esc(r.next.text)}${r.next.cmd ? `<code>${esc(r.next.cmd)}</code>` : ""}</td></tr>`;
  }
  function render() {
    const f = $("it-filter").value, q = $("it-q").value.trim();
    const rows = R.filter(r => (!f || r.features.includes(f) || r.components.includes(f)) && (!q || (r.id + r.name).includes(q)) && (!filter || filter.ids.has(r.id)))
      .sort((a, b) => ORDER[a.state] - ORDER[b.state] || a.id.localeCompare(b.id));
    $("it-rows").innerHTML = rows.map(row).join("");
    $("it-count").textContent = `${rows.length} 件を表示` + (filter ? `（${filter.label}）` : "");
    document.querySelectorAll("#t-it [data-c]").forEach(c => c.classList.toggle("on", !!filter && filter.key === c.dataset.c));
  }
  $("t-it").addEventListener("click", e => {
    const c = e.target.closest("[data-c]");
    if (!c) return;
    const ch = chips[+c.dataset.c];
    filter = filter && filter.key === c.dataset.c ? null : {key: c.dataset.c, label: ch.label, ids: ch.ids};
    render();
  });
  $("it-filter").onchange = render;
  $("it-q").oninput = render;
  $("it-clear").onclick = () => { filter = null; $("it-filter").value = ""; $("it-q").value = ""; render(); };
  const qs = new URLSearchParams(location.search);   // ?chip=<番号>（画面写真用。札の番号は上の枠の左から通し）
  if (qs.get("chip") !== null && chips[+qs.get("chip")]) filter = {key: qs.get("chip"), label: chips[+qs.get("chip")].label, ids: chips[+qs.get("chip")].ids};
  render();
})();
