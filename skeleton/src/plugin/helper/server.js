// 【スケルトン・使い捨て】補助プログラム。127.0.0.1 だけで待ち受ける。外部ライブラリなし。
// 状態はメモリの中だけ（止めると初めに戻る）。ログは読まない・フォルダは作らない・実際の Claude は呼ばない。
'use strict';
const http = require('http');
const fs = require('fs');
const path = require('path');
const D = require('./dummyData');
const AI = require('./ai/dummyClaude');

const PORT = Number(process.env.NUMA_PORT || 47321);
const WEB = path.join(__dirname, 'frontend');

const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };

// ---- 状態（メモリのみ）----
const CONFIG_DIR = 'C:\\Users\\<user>\\AppData\\Roaming\\ai-numa\\';
const placesFor = (root) => ({ storage: root + '\\', data: root + '\\data\\', work: root + '\\work\\', config: CONFIG_DIR });
// 【仮】環境変数 AI_NUMA_HOME があれば、それを保存場所として出し、画面からは変えられない
const HOME = process.env.AI_NUMA_HOME ? String(process.env.AI_NUMA_HOME).replace(/[\\/]+$/, '') : null;
// 【仮】NUMA_INSTRUCTION_TAMPERED=1 で、指示書が書き換えられた状態から始まる（指示書があるので、保存場所は用意済みとする）
const TAMPERED_AT_START = process.env.NUMA_INSTRUCTION_TAMPERED === '1';
const rec = (date, shown, scale, model, setting) => ({ date, shown, scale, model, setting });
const S = {
  storagePrepared: TAMPERED_AT_START,
  places: placesFor(HOME || 'C:\\Users\\<user>\\AppData\\Local\\ai-numa'),
  oldPlace: null, // 直前に移した古い場所（消せる）
  tampered: TAMPERED_AT_START,
  hideWords: ['ExampleCorp'], // 【仮】初期値
  noRecord: false,
  records: [ // 診断を実行した日（ダミー）、当時の表示、そのときの物差し、③の分類モデル、④の設定の有無
    rec('2026-08-27', 'カワセミ型（肩まで）', 'v0.2・未較正', 'v1', '記録なし'),
    rec('2026-10-27', 'トノサマガエル型（肩まで）', 'v0.3・2026-10', 'v2', '2 / 6'),
    rec('2026-11-12', 'トノサマガエル型（頭まで）', 'v0.3・2026-10', 'v2', '3 / 6'),
    rec('2026-11-27', 'ナマズ型（頭まで）', 'v0.3・2026-11', 'v2', '3 / 6'),
  ],
  diagnoses: [], // {id, isFirst, projects, hasZip, date, done, job}。done があるのは、Claude での診断が済んだものだけ
};
const doneDiagnoses = () => S.diagnoses.filter((d) => d.done);

const json = (res, code, obj) => { res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(obj)); };
const findDiag = (id) => S.diagnoses.find((d) => d.id === Number(id));
// 結果は、済んだ診断だけ。番号を省くと、いちばん新しい済んだ診断
const findDone = (id) => (id == null || id === '' ? doneDiagnoses().slice(-1)[0] : doneDiagnoses().find((d) => d.id === Number(id)));

// 蓄積の全期間の推移（ダミー）：7/28〜11/26 を週ごとに。8/28〜9/26 は空白。8/27 までの③④は参考
function allPeriodRows() {
  const U = (s) => new Date(s + 'T00:00:00Z');
  const md = (d) => `${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
  const end = U('2026-11-26'); const gapFrom = U('2026-08-28'); const gapTo = U('2026-09-26'); const refTo = U('2026-08-27');
  const rows = []; let start = U('2026-07-28'); const n = 18;
  for (let i = 0; start <= end; i++) {
    const e = new Date(Math.min(start.getTime() + 6 * 86400000, end.getTime()));
    const t = i / (n - 1);
    const lerp = (a, b) => Math.round(a + (b - a) * t);
    const gap = start >= gapFrom && start <= gapTo;
    const ref = start <= refTo;
    rows.push({ range: `${md(start)}〜${md(e)}`, gap, ref, a1: lerp(60, 28), a2: lerp(65, 46), a3: lerp(45, 70), a4: lerp(50, 33), soak: t < 0.5 ? '肩まで' : '頭まで' });
    start = new Date(start.getTime() + 7 * 86400000);
  }
  return rows;
}

function codeResult(diag) {
  const c = diag.done; // 結果は、Claude での診断が済んだものにだけ作る
  const axes = D.AXES.map((a, i) => {
    const lean = [a.left, a.left, a.right, a.left][i];
    return { ...a, lean: i === 1 ? '放牧寄り（汽水域）' : lean + '寄り', stars: i === 1 ? 1 : 3, value: [28, 46, 70, 33][i] };
  });
  return {
    symbol: 'DRSW',
    type: D.typeInfo('DRSW'),
    soak: '頭まで',
    soakNote: '使い倒し型', // 【仮】足湯・肩までの一言は未定なので、頭までだけ
    brackish: { axis: 2, nearType: 'トノサマガエル' },
    observed: 1236, reliabilityStars: 1,
    axes,
    titles: D.TITLES,
    stats: D.STATS,
    transition: {
      summary: 'この30日で、おまかせ度が上がり、岸辺から水中へ',
      last30: [ // 7日ごとの区間（決め打ち）
        { range: '10/31〜11/6', a1: 40, a2: 55, a3: 60, a4: 30, soak: '肩まで' },
        { range: '11/7〜11/13', a1: 36, a2: 52, a3: 63, a4: 31, soak: '肩まで' },
        { range: '11/14〜11/20', a1: 31, a2: 49, a3: 67, a4: 32, soak: '頭まで' },
        { range: '11/21〜11/27', a1: 28, a2: 46, a3: 70, a4: 33, soak: '頭まで' },
      ],
      journey: diag.isFirst ? null : '3か月前 カワセミ → 1か月前 トノサマガエル → 今回 ナマズ',
      journeyNote: diag.isFirst ? null : '3か月前は③④は参考（今の物差しで測り直せない部分）',
      scale: { method: 'v0.3', calibration: '2026-11', text: '同じ物差し（算出方法 v0.3・較正 2026-11）で、過去の分も測り直しています。測り直せない部分だけ「参考」と添えます', reasons: ['③は当時の分類モデルが古い', '④は当時の設定の有無（作り込みの度合い）の記録が無い'] },
      allPeriod: diag.isFirst ? null : allPeriodRows(), // 初回は「この30日」だけ
      compare: diag.isFirst ? null : [
        { key: 'prev', label: '前回の診断（11/12）', axes: [{ t: 'おまかせ側へ少し' }, { t: '放牧側へ（いまは汽水域）' }, { t: '制作のまま' }, { t: '拡張派のまま' }], soak: '頭までのまま' },
        { key: 'm1', label: '1か月前（10/27）', axes: [{ t: 'おまかせ側へ' }, { t: '放牧側へ' }, { t: '制作のまま' }, { t: '拡張派のまま' }], soak: '肩まで→頭まで' },
        { key: 'm3', label: '3か月前（8/27）', axes: [{ t: 'おまかせ側へ' }, { t: '放牧側へ' }, { t: '当時は分類モデルが違うため比べられません', no: true }, { t: '当時は設定の有無の記録がありません', no: true }], soak: '肩まで→頭まで' },
      ],
      marks: [
        { sym: '甲', text: 'MCP サーバーを導入した', kind: '変化あり', detail: '④が拡張派の側へ' },
        { sym: '乙', text: 'サブエージェントを初めて使った', kind: '傾向', detail: '②が放牧側へ' },
        { sym: '丙', text: '自動承認に切り替えた', kind: '傾向', detail: '②の放牧寄りが続いている' },
      ],
    },
    commentary: c.commentary,
    affinity: { complement: 'トノサマガエル型', stimulate: 'アメンボ型' },
    wander: { value: 0.21, note: '【仮】セッションの間で、付き合い方はあまり変わりません' },
  };
}

function resultOf(diag) {
  return {
    id: diag.id, date: diag.date, isFirst: diag.isFirst,
    code: codeResult(diag),
    claudeAi: diag.hasZip ? { // 【仮】タイプ・浸かり具合・4軸まで
      type: D.typeInfo('DREB'), soak: '肩まで',
      axes: D.AXES.map((a, i) => ({ ...a, lean: [a.left, a.left, a.left, a.right][i] + '寄り', value: [30, 35, 25, 68][i] })),
    } : null,
  };
}

const STEP_LABELS = ['', '1/2 発言を分類しています', '2/2 解説文を書いています', '済み', '中止しました', '失敗しました'];
function progressOf(diag) {
  const j = diag.job;
  return { id: diag.id, state: !j ? 'idle' : j.state, step: j ? j.step : 0, stepLabel: j ? STEP_LABELS[j.step] : '', reason: j && j.reason ? j.reason : null,
    stats: D.WAIT_STATS }; // 結果の統計とは別の項目
}

// 「Claude で診断する」の中身：発言の分類 → 解説文を書く。済んだときだけ結果を作り、記録に1件足す（記録を貯めないモードを除く）。
async function runDiagnose(diag, opts) {
  const ac = new AbortController();
  const job = { state: 'classifying', step: 1, ac, opts };
  diag.job = job;
  try {
    const items = D.buildItems(diag.projects).filter((it) => !opts.excludedProjects.includes(it.project) && !(it.word && opts.excludedWords.includes(it.word)));
    const labels = await AI.classifyUtterances(items.map((i) => ({ no: i.no, aiHead: i.aiHead, body: i.body })), { signal: ac.signal });
    job.labels = labels;
    job.state = 'writing'; job.step = 2;
    const commentary = await AI.writeCommentary({ type: 'DRSW', stats: D.STATS, titles: D.TITLES }, { signal: ac.signal });
    if (ac.signal.aborted) throw new Error('aborted');
    diag.done = { commentary, sent: opts };
    diag.date = today();
    if (!S.noRecord) S.records.push(rec(diag.date, 'ナマズ型（頭まで）', 'v0.3・2026-11', 'v2', '3 / 6'));
    job.state = 'done'; job.step = 3;
  } catch (e) {
    if (ac.signal.aborted) { job.state = 'cancelled'; job.step = 4; }
    else { job.state = 'failed'; job.step = 5; job.reason = e.message; } // 結果も記録も作らない
  }
}

function sendPreview(diag) {
  const items = D.buildItems(diag.projects);
  return {
    id: diag.id, sent: !!diag.done, sentOptions: diag.done ? diag.done.sent : null, // sent=true は「送った後」（外したものを見られる）
    totalCount: items.length, maxCount: 500,
    masked: D.MASKED, tokens: 130000, cost: 0.15, costNote: '【仮】送る件数に比例して増減',
    model: 'Haiku（仮）', destination: '利用者自身の claude コマンドだけ', account: '【仮】利用中のアカウント',
    suspicious: D.SUSPICIOUS,
    projectCounts: diag.projects.map((p) => ({ project: p, count: items.filter((i) => i.project === p).length })),
    items,
  };
}

// 【仮】スケルトンでの出し分け（plan/画面一覧.md 8）。実際のフォルダは見ない
function checkPath(p) {
  const abs = /^[A-Za-z]:[\\/]/.test(p);
  const sys = /^C:[\\/]Windows/i.test(p);
  const sync = /OneDrive/i.test(p);
  const up = /[\\/]dev[\\/]/i.test(p);
  const existing = /old-numa/.test(p);
  const items = [
    { name: '絶対パスか', result: abs ? 'ok' : 'ng', detail: abs ? '絶対パスです' : '絶対パスではありません' },
    { name: '書き込めるか', result: !abs ? 'skip' : sys ? 'ng' : 'ok', detail: !abs ? '確かめません（絶対パスでないため）' : sys ? '書き込めません' : '書き込めます' },
    { name: '同期フォルダ（OneDrive など）やネットワークドライブの中でないか', result: sync ? 'warn' : 'ok', detail: sync ? '同期フォルダの中です' : '同期フォルダの中ではありません' },
    { name: '上の階層に CLAUDE.md・.claude・git のリポジトリが無いか', result: up ? 'warn' : 'ok', detail: up ? '上の階層に CLAUDE.md と .git があります' : '見つかりません' },
    { name: '既に記録があるか', result: existing ? 'info' : 'ok', detail: existing ? '既存の記録があります' : '記録はありません' },
  ];
  const warnings = [];
  if (sync) warnings.push('同期フォルダの中です。記録の集計値がクラウドへ同期されます。');
  if (up) warnings.push('上の階層に CLAUDE.md と .git があります。Claude が診断用の指示にほかの指示を混ぜて読むおそれがあります。');
  const kind = !abs || sys ? 'ng' : existing ? 'existing' : warnings.length ? 'warn' : 'ok';
  const label = { ok: '使えます', warn: '使えますが、注意があります', ng: 'この場所は使えません', existing: '既存の記録が見つかりました' }[kind];
  return { path: p, kind, label, items, warnings, existing: existing ? { from: '7/28', to: '11/12', count: 1106 } : null, note: '【仮】実際のフォルダは見ていません。パスの文字で出し分けています' };
}

// 既存の記録（old-numa）のダミー。日付で合わせ、重なる日は新しい方を使う（今の記録を残す）
const INCOMING = [rec('2026-07-28', 'コイ型（肩まで）', 'v0.2・未較正', 'v1', '記録なし'), rec('2026-09-05', 'カワセミ型（肩まで）', 'v0.2・未較正', 'v1', '記録なし'), rec('2026-11-12', 'カワセミ型（肩まで）', 'v0.2・未較正', 'v1', '記録なし')];
function mergeIncoming() {
  const have = new Set(S.records.map((r) => r.date)); let added = 0; let overlap = 0;
  for (const r of INCOMING) { if (have.has(r.date)) overlap++; else { S.records.push(r); added++; } }
  return { added, overlap };
}

function instructionView() {
  const t = S.tampered;
  const items = [
    { name: '生成したときと中身が一致する', ok: !t, detail: t ? '書き換えられています' : '一致しています' },
    { name: '作業フォルダの中身が指示書だけ（.claude/ やリンクが無い）', ok: true, detail: '指示書だけです' },
    { name: '保存場所の上の階層（ホームまで）に CLAUDE.md や .claude/ が無い', ok: true, detail: '見つかりません' },
  ];
  return { ok: !t, items, diff: t ? [{ before: D.INSTRUCTION_LINES[3], after: D.TAMPERED_LINE }] : null, current: t ? D.INSTRUCTION_TAMPERED_TEXT : null };
}

function recordsView() {
  const rs = [...S.records].sort((a, b) => a.date.localeCompare(b.date));
  const addDays = (s, n) => { const d = new Date(s + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
  const gaps = [];
  for (let i = 1; i < rs.length; i++) {
    const diff = (new Date(rs[i].date) - new Date(rs[i - 1].date)) / 86400000;
    if (diff > 30) gaps.push({ from: addDays(rs[i - 1].date, 1), to: addDays(rs[i - 1].date, 30) });
  }
  const stats = { sessions: 214, dailyRecords: 1284, diagnoses: rs.length, classifiedDays: 58, classifiedOf: 92, fileSize: '412 KB' }; // 【仮】診断の回数だけ、記録の一覧に連動
  return { period: rs.length ? { from: addDays(rs[0].date, -30), to: addDays(rs[rs.length - 1].date, -1) } : null, gaps, days: rs, stats };
}

const routes = {
  'GET /api/state': () => {
    const last = doneDiagnoses().slice(-1)[0]; // 初回・前回の日付は、結果まで済んだ診断で数える
    return { isFirst: !last, lastDate: last ? last.date : null, storagePrepared: S.storagePrepared };
  },
  'GET /api/projects': () => ({ projects: D.PROJECTS }),
  'POST /api/storage/prepare': () => { S.storagePrepared = true; return { places: S.places, instruction: D.INSTRUCTION_TEXT, note: '【仮】実際にはフォルダを作っていません' }; },
  // 集計する：ログを読んで集計し、送る抜粋を作るところまで（スケルトンでは決め打ち）。Claude は呼ばない。記録にも足さない。
  'POST /api/aggregate': (b) => {
    if (S.tampered) return [409, { refused: 'instruction-tampered', error: '作業フォルダの指示書が書き換えられているため、診断できません。診断は必ず Claude を使うため、設定で指示書を作り直してください。' }];
    const diag = { id: S.diagnoses.length + 1, isFirst: doneDiagnoses().length === 0, projects: Array.isArray(b.projects) ? b.projects : [], hasZip: !!b.hasZip, date: today(), done: null, job: null };
    S.diagnoses.push(diag);
    return { id: diag.id };
  },
  // 結果を返す：済んだ診断だけ。番号を省くと、いちばん新しい済んだ診断
  'GET /api/result': (_b, q) => { const d = findDone(q.get('id')); return d ? resultOf(d) : [404, { error: '結果まで済んだ診断はありません' }]; },
  'GET /api/send-preview': (_b, q) => { const d = findDiag(q.get('id')); return d ? sendPreview(d) : [404, { error: 'その診断はありません' }]; },
  // Claude で診断する：受け付けて、中で 発言の分類 → 解説文を書く を進める
  'POST /api/claude-diagnose': (b) => {
    const d = findDiag(b.id);
    if (!d) return [404, { error: 'その診断はありません' }];
    if (!b.agreed) return [400, { error: '同意が必要です' }];
    if (d.done) return [409, { error: 'この診断は済んでいます' }];
    if (d.job && (d.job.state === 'classifying' || d.job.state === 'writing')) return [409, { error: '実行中です' }];
    if (S.diagnoses.some((x) => x.job && (x.job.state === 'classifying' || x.job.state === 'writing'))) return [409, { error: '別の診断が実行中です' }];
    runDiagnose(d, { excludedProjects: b.excludedProjects || [], excludedWords: b.excludedWords || [] });
    return { accepted: true };
  },
  'GET /api/diagnosis-progress': (_b, q) => { const d = findDiag(q.get('id')); return d ? progressOf(d) : [404, { error: 'その診断はありません' }]; },
  'POST /api/diagnosis-cancel': (b) => {
    const d = findDiag(b.id);
    if (!d) return [404, { error: 'その診断はありません' }];
    if (!d.job || !(d.job.state === 'classifying' || d.job.state === 'writing')) return [409, { error: '実行中の診断ではありません' }];
    d.job.ac.abort();
    return { cancelled: true };
  },
  'GET /api/settings': () => ({
    places: S.places, storagePrepared: S.storagePrepared,
    fixed: HOME ? { env: 'AI_NUMA_HOME', value: HOME } : null,
    oldPlace: S.oldPlace,
    instruction: instructionView(), hideWords: S.hideWords, noRecord: S.noRecord, records: recordsView(),
  }),
  'POST /api/storage/check': (b) => checkPath(String(b.path || '').trim()),
  // 写す → 照合する → 切り替える。古い場所は残す（消すのは「古い場所を消す」だけ）
  'POST /api/storage/move': (b) => {
    if (HOME) return [409, { error: `保存場所は環境変数 AI_NUMA_HOME で固定されています（${HOME}）。変えるには、環境変数を変えて起動し直してください` }];
    const p = String(b.path || '').trim().replace(/[\\/]+$/, '');
    const c = checkPath(p);
    if (c.kind === 'ng') return [400, { error: 'この場所は使えません' }];
    if (c.warnings.length && !b.understood) return [400, { error: '警告の内容を理解したことの確認が必要です' }];
    if (b.takeover && !c.existing) return [400, { error: '引き継げる記録がありません' }];
    const old = S.places.storage;
    if (placesFor(p).storage.toLowerCase() === old.toLowerCase()) return [400, { error: '今と同じ場所です。別の場所を指定してください' }];
    let merge = null;
    if (b.takeover) merge = mergeIncoming();
    const n = S.records.length;
    S.places = placesFor(p);
    S.oldPlace = S.storagePrepared ? old : null;
    const steps = b.takeover
      ? [
        { name: '写す', result: `その場所の記録 ${c.existing.count.toLocaleString()} 件（${c.existing.from}〜${c.existing.to}）と今の記録を、日付で合わせました（重なる日 ${merge.overlap} 日は新しい方を使用。仮：実際には写していません）` },
        { name: '照合する', result: `診断の記録 ${n} 件が一致しました（仮）` },
        { name: '切り替える', result: '設定の保存場所を書き換えました（仮：メモリの中だけ）' },
      ]
      : [
        { name: '写す', result: `記録（診断 ${n} 件）と作業フォルダを新しい場所へ写しました（仮：実際には写していません）` },
        { name: '照合する', result: `件数 ${n} 件と中身が一致しました（仮）` },
        { name: '切り替える', result: '設定の保存場所を書き換えました（仮：メモリの中だけ）' },
      ];
    return { takeover: !!b.takeover, steps, newPlace: S.places.storage, oldPlace: S.oldPlace, note: '【仮】実際には移していません。古い場所は残ります（消すのは「古い場所を削除する」）' };
  },
  // 直前に移した古い場所だけを消す。実際には何も消さない
  'POST /api/storage/delete-old': () => {
    if (!S.oldPlace) return [409, { error: '消せる古い場所がありません（移した直後だけ消せます）' }];
    const place = S.oldPlace; S.oldPlace = null;
    return { deleted: true, place, note: '【仮】実際には消していません' };
  },
  // 指示書を生成したときの中身に戻す
  'POST /api/instruction/rebuild': () => { S.tampered = false; return { instruction: instructionView(), note: '【仮】実際には作り直していません' }; },
  'POST /api/hide-words': (b) => { S.hideWords = (Array.isArray(b.words) ? b.words : []).map(String).map((s) => s.trim()).filter(Boolean); return { saved: S.hideWords.length }; },
  'POST /api/mode': (b) => {
    S.noRecord = !!b.on; // 切り替えるのは、記録を貯めないモードだけ
    return { on: S.noRecord };
  },
  'POST /api/records/delete': (b) => {
    const before = S.records.length;
    S.records = S.records.filter((r) => !(r.date >= b.from && r.date <= b.to));
    return { deleted: before - S.records.length };
  },
};

const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8' };

const server = http.createServer(async (req, res) => {
  const u = new URL(req.url, 'http://127.0.0.1');
  const key = `${req.method} ${u.pathname}`;
  if (routes[key]) {
    let body = {};
    if (req.method === 'POST') {
      const chunks = []; for await (const c of req) chunks.push(c);
      try { body = JSON.parse(Buffer.concat(chunks).toString() || '{}'); } catch { return json(res, 400, { error: 'JSON が不正です' }); }
    }
    const out = routes[key](body, u.searchParams);
    return Array.isArray(out) ? json(res, out[0], out[1]) : json(res, 200, out);
  }
  if (u.pathname.startsWith('/api/')) return json(res, 404, { error: 'そのAPIはありません' });
  const rel = u.pathname === '/' ? 'index.html' : u.pathname.slice(1);
  const file = path.join(WEB, rel);
  if (!file.startsWith(WEB) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) { res.writeHead(404); return res.end('not found'); }
  res.writeHead(200, { 'Content-Type': MIME[path.extname(file)] || 'application/octet-stream' });
  res.end(fs.readFileSync(file));
});

server.listen(PORT, '127.0.0.1', () => console.log(`[numa skeleton] http://127.0.0.1:${PORT}/`));
server.on('error', (e) => { console.error(e.message); process.exit(1); });
