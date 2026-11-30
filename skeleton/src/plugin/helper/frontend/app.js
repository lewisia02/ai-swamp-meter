// 【スケルトン・使い捨て】画面8つを1ファイルで。見た目は作り込まない。画面は補助プログラムの受け口だけを呼ぶ。
'use strict';
const $app = document.getElementById('app');
const ctx = { projects: null, hasZip: false, zipName: null, prefetched: null, preview: null, notice: null };

// 【仮】画面の紹介用（dummyData.js と同じ内容の控え。住人のくくり・生き物の名前）
const GROUPS = { W: { name: '水中・湿地の住人', note: '道具や仲間を従える拡張派' }, B: { name: '岸辺の住人', note: '身ひとつで使いこなす標準派' } };
const TYPE_NAMES = { DRSW: 'ナマズ', DREW: 'コイ', DCSW: 'トノサマガエル', DCEW: 'ホタル', PRSW: 'ビーバー', PREW: 'アメンボ', PCSW: 'テナガエビ', PCEW: 'カワウソ', DRSB: 'ミサゴ', DREB: 'カルガモ', DCSB: 'カワセミ', DCEB: 'カピバラ', PRSB: 'タヌキ', PREB: 'アオサギ', PCSB: 'イシガメ', PCEB: 'オシドリ' };
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
async function api(method, url, body) {
  const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });
  const j = await r.json();
  if (!r.ok) { const e = new Error(j.error || r.status); e.body = j; throw e; }
  return j;
}
const GET = (u) => api('GET', u);
const POST = (u, b) => api('POST', u, b || {});
const go = (h) => { location.hash = h; };
const tmp = (t) => `<span class="tmp">仮：${esc(t)}</span>`;
const $ = (s) => $app.querySelector(s);
const $$ = (s) => [...$app.querySelectorAll(s)];
let timers = [];
const later = (fn, ms) => { const t = setTimeout(fn, ms); timers.push(t); return t; };
const every = (fn, ms) => { const t = setInterval(fn, ms); timers.push(t); return t; };

async function route() {
  timers.forEach((t) => { clearTimeout(t); clearInterval(t); }); timers = [];
  const [p, qs] = (location.hash.slice(1) || '/').split('?');
  const q = new URLSearchParams(qs || '');
  const locked = p === '/aggregating' || p === '/waiting'; // 演出の間は帯から移動させない
  document.querySelectorAll('#bar a').forEach((a) => a.classList.toggle('off', locked));
  try {
    const f = { '/': start, '/scope': scope, '/storage': storage, '/aggregating': aggregating, '/result': result, '/confirm': confirm_, '/waiting': waiting, '/settings': settings }[p] || start;
    await f(q);
  } catch (e) { $app.innerHTML = `<div class="card warn">エラー：${esc(e.message)}</div>`; }
}
window.addEventListener('hashchange', route);
route();

// 1. 最初の画面
async function start() {
  const s = await GET('/api/state');
  $app.innerHTML = `
  <h1>AI沼診断</h1>
  <p>「どれだけ使ったか」ではなく「どう付き合っているか」を診断します。結果は型を示すだけで、良い・悪いは示しません。</p>
  <div class="card"><h3>4軸と生き物</h3><p>①指示スタイル ②関与度 ③目的 ④拡張度 の4軸で、16種類の生き物に分かれます。使い方の変遷も見られます。</p>
  <p>④で2つの住人にくくります。${tmp('くくりと添える一言はデザイン由来')}</p>
  <div class="cols">${['W', 'B'].map((g) => `<div><strong>${esc(GROUPS[g].name)}</strong>「${esc(GROUPS[g].note)}」<br><span class="muted">${Object.keys(TYPE_NAMES).filter((k) => k[3] === g).map((k) => esc(TYPE_NAMES[k])).join('・')}</span></div>`).join('')}</div>
  <p class="muted">使い方の動きは「傾向」として描き、言い切るのは確かめの判定を通った軸だけです。${tmp('デザイン由来')}</p></div>
  <div class="card"><h3>ログは外に出ません</h3><ul><li>PC の中の補助プログラムだけがログを読みます</li><li>Claude に送るのは、確かめた抜粋だけです</li><li>結果カードに載るのは、決まった項目だけです</li></ul>${tmp('文言はデザイン由来')}</div>
  <p>所要時間の目安：約2〜3分${tmp('デザイン由来の「約1分＋Claude で 1〜2分」を、はじめから Claude を使う形に合わせた')}</p>
  <p>はじめ方：1.読み込む範囲を確かめる → 2.Claude に送る内容を確かめる → 3.Claude の診断を待つ → 4.結果と変遷を見る</p>
  <button class="primary" id="go">診断をはじめる</button>
  ${s.isFirst ? '' : `<div class="card"><button id="prev">前回の診断を開く</button> 前回の診断：${esc(s.lastDate)}<br><span class="muted">30日以内にもう一度診断すると、記録が途切れずにつながります</span></div>`}`;
  $('#go').onclick = () => go('#/scope');
  if ($('#prev')) $('#prev').onclick = async () => { ctx.prefetched = await GET('/api/result'); go('#/result?id=' + ctx.prefetched.id); };
}

// 2. 読み込む範囲を確かめる
async function scope() {
  const [{ projects }, s] = await Promise.all([GET('/api/projects'), GET('/api/state')]);
  if (!ctx.projects) ctx.projects = Object.fromEntries(projects.map((p) => [p.name, !p.excluded]));
  const notice = ctx.notice; const noticeSettings = ctx.noticeSettings; ctx.notice = null; ctx.noticeSettings = false;
  $app.innerHTML = `
  <h2>読み込む範囲を確かめる</h2>
  ${notice ? `<div class="card warn"><strong>${esc(notice)}</strong>${noticeSettings ? ' <a href="#/settings">設定を開く（作業フォルダの指示書）</a>' : ''}</div>` : ''}
  <p class="warn">ログには業務のコードや会話が含まれます。社内規程を確認してください。</p>
  <div class="card"><h3>全履歴（${projects.filter((p) => p.changeable).length} 個のプロジェクト）を読み込みます</h3>
  <p id="exsum" class="muted"></p>
  <details id="exbox" ${Object.entries(ctx.projects).some(([k, v]) => !v && projects.find((p) => p.name === k)?.changeable) ? 'open' : ''}><summary>プロジェクトを外す（任意）</summary>
  <p class="muted">チェックを外したプロジェクトは、集計にも Claude への送信にも使いません。</p>
  ${projects.map((p) => `<label style="display:block"><input type="checkbox" data-p="${esc(p.name)}" ${ctx.projects[p.name] ? 'checked' : ''} ${p.changeable ? '' : 'disabled'}> ${esc(p.name)} ${p.reason ? `<span class="muted">（${esc(p.reason)}）</span>` : ''}</label>`).join('')}</details></div>
  <div class="card"><h3>claude.ai の会話も診断する（任意）</h3>
  <input type="file" id="zip" accept=".zip"> <span id="zipname">${ctx.hasZip ? esc(ctx.zipName) : ''}</span> <button id="zipcancel" ${ctx.hasZip ? '' : 'hidden'}>取り消す</button>
  <p class="muted">${tmp('zip の中身は補助プログラムに渡しません。渡したかどうかだけ渡します')}</p></div>
  <button class="primary" id="run">診断する</button>`;
  const exsum = () => { const ex = projects.filter((p) => p.changeable && !ctx.projects[p.name]).map((p) => p.name); $('#exsum').textContent = ex.length ? `外すプロジェクト：${ex.join('、')}` : '外すプロジェクトはありません（全履歴）'; };
  exsum();
  $$('input[data-p]').forEach((c) => { c.onchange = () => { ctx.projects[c.dataset.p] = c.checked; exsum(); }; });
  $('#zip').onchange = (e) => { const f = e.target.files[0]; ctx.hasZip = !!f; ctx.zipName = f ? f.name : null; $('#zipname').textContent = ctx.zipName || ''; $('#zipcancel').hidden = !f; };
  $('#zipcancel').onclick = () => { ctx.hasZip = false; ctx.zipName = null; $('#zip').value = ''; $('#zipname').textContent = ''; $('#zipcancel').hidden = true; };
  $('#run').onclick = async () => {
    if (!s.storagePrepared) { ctx.storage = await POST('/api/storage/prepare'); go('#/storage'); } else { await runAggregate(); }
  };
}
async function runAggregate() {
  const projects = Object.keys(ctx.projects).filter((k) => ctx.projects[k]);
  let id;
  try { ({ id } = await POST('/api/aggregate', { projects, hasZip: ctx.hasZip })); }
  catch (e) {
    if (!(e.body && e.body.refused)) throw e;
    // 断られた（指示書が書き換えられている）。診断できないことを出し、設定へ案内する
    ctx.notice = e.message; ctx.noticeSettings = true;
    if (location.hash.startsWith('#/scope')) return route(); return go('#/scope');
  }
  go('#/aggregating?id=' + id);
}

// 3. 保存場所を用意しました（初回だけ）
async function storage() {
  if (!ctx.storage) return go('#/scope');
  const pl = ctx.storage.places;
  $app.innerHTML = `
  <h2>保存場所を用意しました</h2>
  <p class="muted">${tmp('実際にはフォルダを作っていません。「開く」を押しても何も開きません')}</p>
  <div class="card"><table>
  <tr><th>保存場所</th><td>${esc(pl.storage)}</td><td><button class="open">開く</button></td></tr>
  <tr><th>記録</th><td>${esc(pl.data)}</td><td><button class="open">開く</button></td></tr>
  <tr><th>作業フォルダ</th><td>${esc(pl.work)}</td><td><button class="open">開く</button></td></tr>
  <tr><th>設定フォルダ</th><td>${esc(pl.config)}</td><td><button class="open">開く</button></td></tr></table>
  <p id="opened" class="muted"></p></div>
  <details class="card"><summary>作業フォルダの指示書の中身を見る</summary><pre>${esc(ctx.storage.instruction)}</pre></details>
  <button class="primary" id="run">このまま診断する</button> <a href="#/settings">設定を開く</a>`;
  $$('.open').forEach((b) => { b.onclick = () => { $('#opened').textContent = 'スケルトンでは、フォルダは開きません。'; }; });
  $('#run').onclick = runAggregate;
}

// 4. 集計中の演出
async function aggregating(q) {
  const id = q.get('id');
  const steps = ['藍の版を刷っています…', '苔の版を刷っています…', '黄土の版を刷っています…', '白の版を刷っています…'];
  $app.innerHTML = `<h2>集計中</h2><div class="card" id="steps"></div><p class="muted">${tmp('実際のログは読んでいません。文字で順に出すだけの演出です')}</p><button id="skip">先へ進む</button>`;
  let i = 0; let done = false;
  const finish = async () => { if (done) return; done = true; ctx.preview = await GET('/api/send-preview?id=' + id); go('#/confirm?id=' + id); }; // 演出が終わったら「送る内容を返す」を取る
  every(() => { if (i < steps.length) { $('#steps').insertAdjacentHTML('beforeend', `<div>${steps[i++]}</div>`); } else finish(); }, 700);
  $('#skip').onclick = finish;
}

// 5. 結果
function axesTable(axes, showStars) {
  return `<table><tr><th>軸</th><th>寄り</th><th>バー（左↔右）</th>${showStars ? '<th>★</th>' : ''}<th>数値</th></tr>${axes.map((a) => `<tr><td>${a.no} ${esc(a.name)}<br><span class="muted">${esc(a.left)} ↔ ${esc(a.right)}</span></td><td>${esc(a.lean)}</td><td style="width:30%"><div class="bar"><i style="left:${a.value}%"></i></div></td>${showStars ? `<td>${'★'.repeat(a.stars)}</td>` : ''}<td>${a.value}</td></tr>`).join('')}</table>`;
}
async function result(q) {
  let r = ctx.prefetched && (!q.get('id') || ctx.prefetched.id === Number(q.get('id'))) ? ctx.prefetched : null;
  ctx.prefetched = null;
  if (!r) r = await GET('/api/result' + (q.get('id') ? '?id=' + q.get('id') : ''));
  const c = r.code;
  const typeName = `${c.type.name}型`;
  const t = c.transition;
  $app.innerHTML = `
  <h2>結果 <span class="muted">（診断 #${r.id}・${esc(r.date)}${r.isFirst ? '・初回' : ''}）</span></h2>
  ${r.claudeAi ? '<div class="cols"><div>' : ''}
  <div class="card"><h3>${r.claudeAi ? 'Claude Code：' : ''}${esc(typeName)}</h3>
  <p>${esc(c.type.group)}　${tmp('住人のくくりは④から')}</p>
  <p>記号：<strong>${esc(c.symbol)}</strong>　浸かり具合：<strong>${esc(c.soak)}</strong>${c.soakNote ? `（${esc(c.soakNote)}）${tmp('一言は頭までだけ。足湯・肩までは未定')}` : ''}</p>
  <p>${esc(c.type.subtitle)}／「${esc(c.type.tagline)}」</p>
  <p>② は汽水域（${esc(c.brackish.nearType)}寄り）　観測 ${c.observed} 発言　判定の確かさ ${'★'.repeat(c.reliabilityStars)}</p>
  ${tmp('名前・副題・記号・浸かり具合の3段階は資料由来')}</div>
  <div class="card"><h3>4軸</h3>${axesTable(c.axes, true)}</div>
  ${r.claudeAi ? `</div><div><div class="card"><h3>claude.ai：${esc(r.claudeAi.type.name)}型</h3><p>記号：${esc(r.claudeAi.type.code)}　浸かり具合：${esc(r.claudeAi.soak)}</p>${axesTable(r.claudeAi.axes, false)}<p class="muted">${tmp('タイプ・浸かり具合・4軸まで。変遷・称号・統計・カードは Claude Code だけ')}</p></div></div></div>` : ''}
  <div class="card"><h3>使い方の変遷</h3><p><strong>${esc(t.summary)}</strong></p>
  <p class="muted">${esc(t.scale.text)}。測り直せない理由の例：${t.scale.reasons.map(esc).join('／')}　${tmp('物差しは算出方法の版と較正の時期。デザイン由来')}</p>
  <p>今の物差し：<strong>算出方法 ${esc(t.scale.method)}・較正 ${esc(t.scale.calibration)}</strong></p>
  <h4>推移</h4>
  ${t.allPeriod ? '<p><label><input type="radio" name="span" value="30" checked> この30日</label> <label><input type="radio" name="span" value="all"> 蓄積の全期間</label></p>' : `<p class="muted">この30日だけです（初回は切り替えを出しません）${tmp('初回は30日だけ')}</p>`}
  <div id="trans"></div>
  <h4>これまでの道のり</h4>${t.journey ? `<p>${esc(t.journey)}</p><p class="muted">${esc(t.journeyNote)}</p>` : '<p class="muted">30日以内にもう一度診断すると、ここに道のりが伸びます</p>'}
  ${t.compare ? `<h4>比べる相手</h4><p><select id="cmpsel"><option value="">選んでください</option>${t.compare.map((x) => `<option value="${x.key}">${esc(x.label)}</option>`).join('')}</select></p><div id="cmp" class="muted">相手を選ぶと、その時から今回までの変化を出します</div>` : ''}
  <h4>きっかけの印</h4><ul>${t.marks.map((m) => `<li><strong>${esc(m.sym)}</strong>　${esc(m.text)} → ${esc(m.detail)}　<mark>${esc(m.kind)}</mark></li>`).join('')}</ul>
  <p class="muted">「変化あり」と言い切るのは、確かめの判定を通った軸の動きだけです。それ以外は「傾向」です。作業の中身（調査か実装か）が違うだけでも線は動きます。印は「この頃に何かあった」という目安で、原因とは限りません。${tmp('甲乙丙の記号・添え書きはデザイン由来')}</p>
  <p>変遷へのコメント：${esc(c.commentary.transitionComment)}</p></div>
  <div class="card"><h3>称号</h3><ul>${c.titles.map((x) => `<li><strong>${esc(x.name)}</strong>（${esc(x.condition)}）</li>`).join('')}</ul></div>
  <div class="card"><h3>統計</h3><table>${[['発言数', c.stats.utterances], ['セッション数', c.stats.sessions], ['アクティブ日数', `${c.stats.activeDays}（${c.stats.activeDaysOf}日のうち）`], ['ツール実行数', c.stats.toolRuns], ['最長セッション', c.stats.longestSession], ['いちばん使ったツール', c.stats.topTool], ['プロジェクト数', c.stats.projects], ['深夜の発言の割合', c.stats.lateNightRate], ['追加・削除した行', c.stats.lines], ['費用（API 換算）', c.stats.cost]].map(([k, v]) => `<tr><th>${k}</th><td>${esc(v)}</td></tr>`).join('')}</table></div>
  <div class="card"><h3>Claude が書いた解説</h3><p>${esc(c.commentary.description)}</p><p>${esc(c.commentary.oneLiner)}</p>
  <h4>相性</h4><p>補い合う相手：${esc(c.affinity.complement)}／刺激し合う相手：${esc(c.affinity.stimulate)}</p>
  <h4>回遊度</h4><p>${c.wander.value}　${esc(c.wander.note)}</p>
  <a href="#/confirm?id=${r.id}&ro=1">送った内容をもう一度見る</a></div>
  <div class="card"><p>ログは約30日で消えます。30日以内にもう一度実行すると、記録が途切れずにつながります。</p><a href="#/settings">記録の確認・削除</a></div>
  <div class="card"><h3>結果カード</h3>
  <p>載せる称号（2つまで）：</p>${c.titles.map((x, i) => `<label><input type="checkbox" class="ct" value="${i}" ${i < 2 ? 'checked' : ''}> ${esc(x.name)}</label>`).join(' ')}
  <p>載せる統計：</p>${['観測発言数', 'アクティブ日数', 'いちばん使ったツール'].map((k) => `<label><input type="checkbox" class="cs" value="${k}" checked> ${k}</label>`).join(' ')}
  <p class="muted">カードに載せないもの：発言の本文、Claude が書いた文章、プロジェクト名、パス、費用、★ ／ ${tmp('1200×630 だけ・文字だけ')}</p>
  <canvas id="cv" width="1200" height="630" style="width:100%;max-width:600px;border:1px solid #999"></canvas><br>
  <button id="save">画像で保存</button> <button id="post">投稿する</button>
  <p id="posttext"></p></div>`;
  // 推移の切り替えと、比べる相手の選択（どちらも画面の中だけ。受け取った結果から出す）
  const row = (x, withRef) => `<tr><td>${x.range}</td>${x.gap ? '<td colspan="5" class="muted">空白（前後をつなぎません）</td>' : `<td>${x.a1}</td><td>${x.a2}</td><td>${x.a3 ?? '—'}${withRef && x.ref ? ' <mark>参考</mark>' : ''}</td><td>${x.a4}${withRef && x.ref ? ' <mark>参考</mark>' : ''}</td><td>${x.soak}</td>`}</tr>`;
  const head = '<tr><th>区間</th><th>①</th><th>②</th><th>③</th><th>④</th><th>浸かり具合</th></tr>';
  const showSpan = (v) => { $('#trans').innerHTML = v === 'all' ? `<table>${head}${t.allPeriod.map((x) => row(x, true)).join('')}</table><p class="muted">記録のある全期間を週ごとに。実行の間が30日を超えた期間は「空白」。測り直せない③④は「参考」。</p>` : `<table>${head}${t.last30.map((x) => row(x, false)).join('')}</table>`; };
  showSpan('30');
  $$('input[name=span]').forEach((r) => { r.onchange = () => showSpan(r.value); });
  if ($('#cmpsel')) $('#cmpsel').onchange = (e) => {
    const x = t.compare.find((y) => y.key === e.target.value);
    $('#cmp').innerHTML = x ? `<p><strong>${esc(x.label)}から今回まで</strong></p><table>${x.axes.map((a, i) => `<tr><th>${i + 1} ${esc(c.axes[i].name)}</th><td>${a.no ? `<span class="warn">${esc(a.t)}</span>` : esc(a.t)}</td></tr>`).join('')}<tr><th>浸かり具合</th><td>${esc(x.soak)}</td></tr></table>` : '相手を選ぶと、その時から今回までの変化を出します';
  };
  const draw = () => {
    const cv = $('#cv'); const g = cv.getContext('2d');
    g.fillStyle = '#f4efe3'; g.fillRect(0, 0, 1200, 630); g.fillStyle = '#222'; g.font = 'bold 56px sans-serif';
    g.fillText(typeName, 60, 110); g.font = '28px sans-serif';
    g.fillText(`${c.type.subtitle}　「${c.type.tagline}」`, 60, 165);
    g.fillText(`記号 ${c.symbol}　浸かり具合 ${c.soak}`, 60, 220);
    c.axes.forEach((a, i) => { const y = 270 + i * 40; g.fillText(a.name, 60, y); g.fillStyle = '#ddd'; g.fillRect(260, y - 18, 500, 12); g.fillStyle = '#2d4a6b'; g.fillRect(260 + a.value * 5 - 3, y - 24, 6, 24); g.fillStyle = '#222'; });
    const ts = $$('.ct:checked').slice(0, 2).map((x) => c.titles[x.value].name);
    g.fillText('称号：' + (ts.join(' / ') || '—'), 60, 460);
    const map = { '観測発言数': `観測発言数 ${c.observed}`, 'アクティブ日数': `アクティブ日数 ${c.stats.activeDays}`, 'いちばん使ったツール': `いちばん使ったツール ${c.stats.topTool}` };
    g.fillText($$('.cs:checked').map((x) => map[x.value]).join('　'), 60, 510);
    g.font = '22px sans-serif'; g.fillStyle = '#a00'; g.fillText('【スケルトン・ダミーのカード】#AI沼診断', 60, 590);
    return ts;
  };
  draw();
  $$('.ct,.cs').forEach((x) => { x.onchange = () => { if ($$('.ct:checked').length > 2) x.checked = false; draw(); }; });
  $('#save').onclick = () => { draw(); const a = document.createElement('a'); a.download = 'numa-card.png'; a.href = $('#cv').toDataURL('image/png'); a.click(); };
  $('#post').onclick = () => { $('#posttext').textContent = `投稿の文面：「私は${typeName}(${c.soak})でした #AI沼診断」（スケルトンでは投稿画面は開きません）`; };
}

// 6. Claude に送る前の確認
async function confirm_(q) {
  const id = q.get('id'); const ro = q.get('ro') === '1';
  const v = ctx.preview && String(ctx.preview.id) === String(id) && !ro ? ctx.preview : await GET('/api/send-preview?id=' + id);
  ctx.preview = null;
  const exP = new Set(v.sentOptions ? v.sentOptions.excludedProjects : []); const exW = new Set(v.sentOptions ? v.sentOptions.excludedWords : []);
  const dis = ro ? 'disabled' : '';
  $app.innerHTML = `
  <h2>Claude に送る前の確認 ${ro ? '<span class="muted">（見るだけ）</span>' : ''}</h2>
  <div class="card"><p>送る件数：<strong id="cnt"></strong> / 最大${v.maxCount}件（個人情報などを隠した発言の抜粋）</p>
  <p>隠した箇所：<span id="mask"></span> ${tmp('件数に応じて按分')}</p>
  <p>概算トークン：約<span id="tok"></span>　概算の費用：約$<span id="cost"></span>　モデル：${esc(v.model)}</p>
  <p>送り先：${esc(v.destination)}　アカウント：${esc(v.account)}</p></div>
  <div class="card"><p id="ppsum"></p>
  <details ${exP.size ? 'open' : ''}><summary>送る発言を外す（任意）</summary><p class="muted">チェックを外したプロジェクトの発言は送りません。</p>${v.projectCounts.map((p) => `<label style="display:block"><input type="checkbox" class="pp" value="${esc(p.project)}" ${exP.has(p.project) ? '' : 'checked'} ${dis}> ${esc(p.project)}（${p.count}件）</label>`).join('')}</details></div>
  <div class="card"><h3 class="warn">疑わしい語（隠されずに残った固有名詞らしい語）</h3>${v.suspicious.map((w) => `<label style="display:block"><input type="checkbox" class="ww" value="${esc(w.word)}" ${exW.has(w.word) ? 'checked' : ''} ${dis}> <mark>${esc(w.word)}</mark>（${w.count}件）その語を含む発言を外す</label>`).join('')}</div>
  <details class="card"><summary>送る全文を見る</summary><pre id="full"></pre></details>
  ${ro ? '<a href="#/result?id=' + id + '">結果へ戻る</a>' : `<div class="card"><label><input type="checkbox" id="agree"> Claude を起動します。利用中のプランの利用枠、または API 料金を消費することを理解しました</label></div>
  <button class="primary" id="send" disabled>送って診断する</button> <button id="cancel">やめる</button> <span class="muted">（やめると、結果を出さず「読み込む範囲を確かめる」へ戻ります）</span>`}`;
  const recalc = () => {
    const eP = new Set($$('.pp').filter((x) => !x.checked).map((x) => x.value)); const eW = new Set($$('.ww:checked').map((x) => x.value));
    $('#ppsum').textContent = eP.size ? `全プロジェクトから送ります（外したプロジェクト：${[...eP].join('、')}）。` : '全プロジェクトから送ります。';
    const items = v.items.filter((i) => !eP.has(i.project) && !(i.word && eW.has(i.word)));
    const ratio = v.totalCount ? items.length / v.totalCount : 0;
    $('#cnt').textContent = items.length;
    const m = v.masked; $('#mask').textContent = `${Math.round(m.total * ratio)}（パス${Math.round(m.path * ratio)}・URL${Math.round(m.url * ratio)}・鍵やトークン${Math.round(m.secret * ratio)}・メール${Math.round(m.email * ratio)}）`;
    $('#tok').textContent = Math.round(v.tokens * ratio).toLocaleString(); $('#cost').textContent = (v.cost * ratio).toFixed(2);
    $('#full').textContent = items.map((i) => `#${i.no} [${i.project}]\n  直前のAI：${i.aiHead}\n  発言：${i.body}`).join('\n');
    return { eP: [...eP], eW: [...eW], n: items.length };
  };
  recalc();
  $$('.pp,.ww').forEach((x) => { x.onchange = recalc; });
  if (!ro) {
    $('#agree').onchange = () => { $('#send').disabled = !$('#agree').checked; };
    $('#cancel').onclick = () => go('#/scope');
    $('#send').onclick = async () => {
      const o = recalc();
      await POST('/api/claude-diagnose', { id: Number(id), agreed: $('#agree').checked, excludedProjects: o.eP, excludedWords: o.eW });
      go('#/waiting?id=' + id);
    };
  }
}

// 7. Claude の実行を待つ演出
async function waiting(q) {
  const id = q.get('id'); let shown = 0;
  $app.innerHTML = `<h2>Claude の実行を待っています</h2><p id="prog">…</p><div class="card" id="st"></div><p class="muted">${tmp('実際の Claude は呼んでいません。2秒ずつ待つダミーです')}</p><button id="stop">中止する</button>`;
  let finished = false;
  $('#stop').onclick = async () => { try { await POST('/api/diagnosis-cancel', { id: Number(id) }); } catch (e) { /* すでに終わっていれば、次の確かめで分かる */ } };
  every(async () => {
    if (finished) return;
    const p = await GET('/api/diagnosis-progress?id=' + id);
    if (finished) return;
    $('#prog').textContent = p.stepLabel || '開始待ち';
    if (shown < p.stats.length) { const [k, v] = p.stats[shown++]; $('#st').insertAdjacentHTML('beforeend', `<div>${esc(k)}：<strong>${esc(v)}</strong></div>`); }
    if (p.state === 'done') { finished = true; ctx.prefetched = await GET('/api/result?id=' + id); go('#/result?id=' + id); }
    // 中止・失敗は、結果を出さず「読み込む範囲を確かめる」へ戻る。失敗は、そのことと理由を出してから戻る
    else if (p.state === 'cancelled') { finished = true; go('#/scope'); }
    else if (p.state === 'failed') { finished = true; ctx.notice = `Claude の呼び出しに失敗しました。結果は出さず、記録にも足していません。理由：${p.reason || '不明'}`; go('#/scope'); }
  }, 600);
}

// 8. 設定
// 設定の画面の中だけの状態（確かめた結果・移した結果・メッセージ）。確認ダイアログは使わず、画面の中に確かめの欄を出す
let SET = null;
async function settings() { SET = { check: null, move: null, msg: {}, delAsk: null, oldAsk: false }; return renderSettings(); }
const MARK = { ok: '○', warn: '△注意', ng: '×', info: '！既存', skip: '—' };
async function renderSettings() {
  const s = await GET('/api/settings');
  const rv = s.records; const ins = s.instruction; const fx = s.fixed; const ck = SET.check; const mv = SET.move;
  const canMoveBase = ck && ck.kind !== 'ng' && !fx;
  $app.innerHTML = `
  <h2>設定</h2>
  <div class="card"><h3>保存場所</h3>${s.storagePrepared ? '' : '<p class="muted">まだ作っていません（初回の診断で作ります）</p>'}
  <table>${[['保存場所', s.places.storage], ['記録', s.places.data], ['作業フォルダ', s.places.work], ['設定フォルダ', s.places.config]].map(([k, v]) => `<tr><th>${k}</th><td>${esc(v)}</td></tr>`).join('')}</table>
  ${fx ? `<p class="warn">保存場所は環境変数 <code>${esc(fx.env)}</code> で固定されています：<code>${esc(fx.value)}</code>。画面からは変えられません（変えるには、環境変数を変えて起動し直します）。</p>` : ''}
  <p><input id="newpath" size="48" placeholder="新しい保存場所のパス（例 D:\\numa-data）" value="${esc(ck ? ck.path : '')}" ${fx ? 'disabled' : ''}> <button id="chk" ${fx ? 'disabled' : ''}>確かめる</button></p>
  ${ck ? `<div class="card" id="chkres"><strong>${esc(ck.label)}</strong>
    <table>${ck.items.map((i) => `<tr><td>${esc(i.name)}</td><td>${MARK[i.result]} ${esc(i.detail)}</td></tr>`).join('')}</table>
    ${ck.warnings.length ? `<ul class="warn">${ck.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul><label><input type="checkbox" id="understood" ${SET.understood ? 'checked' : ''}> 警告の内容を理解したうえで、この場所を使います</label><br>` : ''}
    ${ck.existing ? `<p>既存の記録：${esc(ck.existing.from)}〜${esc(ck.existing.to)}、${ck.existing.count.toLocaleString()} 件</p>` : ''}
    <p class="muted">${esc(ck.note)}</p>
    <button id="mv" ${canMoveBase && (!ck.warnings.length || SET.understood) ? '' : 'disabled'}>この場所へ移す</button>
    ${ck.existing ? `<button id="take" ${canMoveBase && (!ck.warnings.length || SET.understood) ? '' : 'disabled'}>この記録を引き継ぐ</button> <span class="muted">（その場所の記録と今の記録を日付で合わせ、重なる日は新しい方を使います）</span>` : ''}</div>` : ''}
  ${mv ? `<div class="card"><strong>${mv.takeover ? '記録を引き継ぎました' : '移しました'}</strong>
    <table>${mv.steps.map((x, i) => `<tr><th>${i + 1}. ${esc(x.name)}</th><td>${esc(x.result)}</td></tr>`).join('')}</table>
    <p>新しい場所：${esc(mv.newPlace)}<br>古い場所：${esc(mv.oldPlace || '（なし）')}（残してあります）</p><p class="muted">${esc(mv.note)}</p></div>` : ''}
  ${s.oldPlace ? `<div class="card"><p>古い場所：<code>${esc(s.oldPlace)}</code></p>
    ${SET.oldAsk ? `<p class="warn">古い場所を消します。新しい場所に同じ記録があることを確かめたうえで、よければ「削除する」と入力してください。</p><input id="oldans" size="10"> <button id="oldgo" disabled>消す</button> <button id="oldno">取りやめ</button>` : '<button id="oldask">古い場所を削除する</button>'}</div>` : ''}
  <p id="stmsg" class="muted">${esc(SET.msg.storage || '')}</p></div>
  <div class="card"><h3>作業フォルダの指示書</h3>
  <p>${ins.ok ? '<strong>正常</strong>（3項目とも問題ありません）' : '<strong class="warn">書き換えられています</strong>。作り直すまで診断できません。'}</p>
  <table>${ins.items.map((i) => `<tr><td>${esc(i.name)}</td><td>${i.ok ? '○' : '×'} ${esc(i.detail)}</td></tr>`).join('')}</table>
  ${ins.diff ? `<h4>生成したときとの違い</h4>${ins.diff.map((d) => `<pre>- ${esc(d.before)}\n+ ${esc(d.after)}</pre>`).join('')}<details><summary>今の中身</summary><pre>${esc(ins.current)}</pre></details><button id="rebuild">作り直す</button>` : ''}
  <p class="muted">${esc(SET.msg.instruction || '')} ${tmp('スケルトンは、NUMA_INSTRUCTION_TAMPERED=1 で起動したときだけ「書き換えられている」にする')}</p></div>
  <div class="card"><h3>隠す語（Claude に送る前に必ず隠す語。1行に1語）</h3><textarea id="words" rows="4" cols="40">${esc(s.hideWords.join('\n'))}</textarea><br><button id="savew">保存する</button> <span id="savedw"></span></div>
  <div class="card"><h3>モード</h3>
  <label><input type="checkbox" id="m-nr" ${s.noRecord ? 'checked' : ''}> 記録を貯めないモード</label> <span id="modemsg" class="muted"></span></div>
  <div class="card"><h3>貯めた記録</h3>
  <p>記録のある期間：${rv.period ? `${rv.period.from} 〜 ${rv.period.to}` : 'なし'}　${tmp('期間と空白は、実行日から計算したダミー')}</p>
  <p>空白の期間：${rv.gaps.length ? rv.gaps.map((g) => `${g.from} 〜 ${g.to}`).join('、') : 'なし'}</p>
  <table><tr><th>診断を実行した日</th><th>当時の表示</th><th>そのときの物差し（算出方法・較正）</th><th>③の分類モデル</th><th>④の設定の有無</th></tr>${rv.days.map((d) => `<tr><td>${d.date}</td><td>${esc(d.shown)}</td><td>${esc(d.scale)}</td><td>${esc(d.model)}</td><td>${esc(d.setting)}</td></tr>`).join('') || '<tr><td colspan="5">なし</td></tr>'}</table>
  <p class="muted">「当時の表示」は残すだけです。比べるときは使わず、今の物差しで測り直した値を使います。</p>
  <h4>記録の統計</h4><table>${[['セッション数', rv.stats.sessions], ['記録の件数（日ごと）', `${rv.stats.dailyRecords.toLocaleString()} 件`], ['診断の回数', `${rv.stats.diagnoses} 回`], ['③を分類済みの日数', `${rv.stats.classifiedDays} 日分 / ${rv.stats.classifiedOf} 日`], ['記録のファイルの大きさ', rv.stats.fileSize]].map(([k, v]) => `<tr><th>${k}</th><td>${esc(v)}</td></tr>`).join('')}</table>
  <p>削除する期間：<input id="from" placeholder="開始日 2026-08-01" size="14" value="${esc(SET.delAsk ? SET.delAsk.from : '')}"> 〜 <input id="to" placeholder="終了日 2026-09-30" size="14" value="${esc(SET.delAsk ? SET.delAsk.to : '')}"> <button id="del">この期間を削除</button> <span id="delmsg">${esc(SET.msg.del || '')}</span></p>
  ${SET.delAsk ? `<div class="card warn"><p>${esc(SET.delAsk.from)} 〜 ${esc(SET.delAsk.to)} の記録 ${SET.delAsk.n} 件が消えます。よければ「削除する」と入力してください。</p><input id="delans" size="10"> <button id="delgo" disabled>削除を確定</button> <button id="delno">取りやめ</button></div>` : ''}</div>`;
  const again = async () => { await renderSettings(); };
  if (!fx) {
    $('#newpath').oninput = () => { SET.check = null; SET.understood = false; if ($('#chkres')) $('#chkres').hidden = true; }; // 入れ直したら、確かめ直す
    $('#chk').onclick = async () => {
      const p = $('#newpath').value.trim(); if (!p) return;
      SET.check = await POST('/api/storage/check', { path: p }); SET.move = null; SET.understood = false; SET.msg.storage = ''; await again();
    };
    if ($('#understood')) $('#understood').onchange = (e) => { SET.understood = e.target.checked; again(); };
    const doMove = (takeover) => async () => {
      try { SET.move = await POST('/api/storage/move', { path: ck.path, understood: !!SET.understood, takeover }); SET.check = null; SET.understood = false; SET.msg.storage = ''; }
      catch (e) { SET.msg.storage = `移せませんでした：${e.message}`; }
      await again();
    };
    if ($('#mv')) $('#mv').onclick = doMove(false);
    if ($('#take')) $('#take').onclick = doMove(true);
  }
  if ($('#oldask')) $('#oldask').onclick = () => { SET.oldAsk = true; again(); };
  if ($('#oldno')) $('#oldno').onclick = () => { SET.oldAsk = false; again(); };
  if ($('#oldans')) $('#oldans').oninput = () => { $('#oldgo').disabled = $('#oldans').value !== '削除する'; };
  if ($('#oldgo')) $('#oldgo').onclick = async () => {
    try { const r = await POST('/api/storage/delete-old'); SET.msg.storage = `古い場所を消しました：${r.place}（${r.note}）`; SET.move = SET.move ? { ...SET.move, oldPlace: null } : null; }
    catch (e) { SET.msg.storage = e.message; }
    SET.oldAsk = false; await again();
  };
  if ($('#rebuild')) $('#rebuild').onclick = async () => { const r = await POST('/api/instruction/rebuild'); SET.msg.instruction = `作り直しました。3項目とも正常です。診断できます。（${r.note}）`; await again(); };
  $('#savew').onclick = async () => { const r = await POST('/api/hide-words', { words: $('#words').value.split('\n') }); $('#savedw').textContent = `${r.saved}語を保存しました`; };
  $('#m-nr').onchange = async (e) => { const r = await POST('/api/mode', { on: e.target.checked }); $('#modemsg').textContent = `記録を貯めないモード：${r.on ? '入' : '切'}`; };
  $('#del').onclick = async () => {
    const from = $('#from').value.trim(); const to = $('#to').value.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to)) { $('#delmsg').textContent = '日付は YYYY-MM-DD で入れてください'; return; }
    const n = rv.days.filter((d) => d.date >= from && d.date <= to).length;
    SET.delAsk = { from, to, n }; SET.msg.del = ''; await again(); // 確かめは画面の中に出す
  };
  if ($('#delans')) $('#delans').oninput = () => { $('#delgo').disabled = $('#delans').value !== '削除する'; };
  if ($('#delno')) $('#delno').onclick = () => { SET.delAsk = null; SET.msg.del = '取りやめました'; again(); };
  if ($('#delgo')) $('#delgo').onclick = async () => {
    const { from, to } = SET.delAsk; const r = await POST('/api/records/delete', { from, to });
    SET.delAsk = null; SET.msg.del = `${r.deleted} 件を消しました`; await again();
  };
}
