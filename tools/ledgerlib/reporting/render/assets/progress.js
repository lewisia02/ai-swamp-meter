// 進み具合のタブ。データは reporting/progress.py の _progress_data が集めたもの（id="data-progress" の JSON）。判定はしない（データの値を描くだけ）。
// esc・$ は page.js が定義する
(function () {
  const DATA = JSON.parse($("data-progress").textContent);
  const RANK = {blocked: 0, decide: 1, running: 2, command: 3, idle: 4, startable: 5};
  const SAY = {blocked: "止まっています", decide: "あなたの判断を待っています", running: "AI が実行中です", command: "コマンドを流せば進みます",
    startable: "着手できます", idle: "待っています", done: "完了"};
  const STAGES = DATA.stages, root = $("t-progress");

  // ?n=80：件数が増えたときの見え方を確かめるための仮のデータ（画面写真用。台帳には無い）
  const N = +(new URLSearchParams(location.search).get("n") || 0);
  const feats = DATA.features.map(f => ({...f}));
  const edges = DATA.edges.map(e => e.slice());
  for (let i = 0; N && feats.length < N; i++) {
    const r = (i * 37) % 100, kinds = ["decide", "command", "command", "running", "blocked", "command"];
    const kind = r < 45 ? "done" : r < 62 ? "idle" : r < 70 ? "startable" : kinds[i % kinds.length];
    const stage = kind === "done" ? "完了" : kind === "idle" || kind === "startable" ? "着手" : STAGES[1 + (i % 8)];
    const deps = feats.length > 2 ? [...new Set([feats[(i * 7) % (feats.length - 2)].id, feats[(i * 3 + 1) % (feats.length - 2)].id])] : [];
    const id = "FUNC-" + (900 + i);
    feats.push({id, title: "仮の機能 " + (i + 1), order: 900 + i, stage, kind, status: kind === "idle" || kind === "startable" ? "draft" : "executing",
      todo: kind === "done" ? "" : kind === "decide" ? "計画（版2）を読んで承認する" : `次の Task DEV-${900 + i}-02 を流す`,
      cmd: kind === "done" ? "" : `python tools/ledger.py run DEV-${900 + i}-02`, deps, history: [], docs: [], blocks_features: [],
      blocks_its: i % 5, blocks_its_only: i % 2, dev: kind === "done" ? "4/4" : "1/4", ut: "—", pending_extends: false, tasks: [],
      loops: {replans: i % 4, adversary: i % 3, runs: i % 9, runs_not_ok: i % 3, review: kind === "done" ? 1 : 0, runs_without_cost: 0},
      usd: (i * 1.7) % 20, needs: {title: "", items: [], collapsed: false}});
    deps.forEach(d => edges.push([d, id]));
  }
  const byId = Object.fromEntries(feats.map(f => [f.id, f]));
  // 節目（機能一覧の stages。Feature のサイクルの段とは別）と、Feature の組ごとの依存の線（承認した版の写し。無い案件は null）
  const MS = DATA.milestones || [], PAIRS = DATA.link_pairs, LBL = DATA.link_labels;
  const pairOf = Object.fromEntries((PAIRS || []).map(p => [p.from + ">" + p.to, p]));   // 使う側 > 使われる側
  const kindsText = p => p.kinds.map(k => [["required", k.required], ["replaceable", k.replaceable]].filter(x => x[1])
    .map(([s, n]) => `${LBL.kinds[k.kind] || k.kind} ${LBL.strengths[s]} ${n}`).join("・")).join("・");
  // 進行中：着手した後で、完了していないもの（Task の完了を待つ機能も含む）。未着手の「待っている」は進行中にしない
  const isActive = f => f.kind !== "done" && f.kind !== "startable" && !(f.kind === "idle" && f.status === "draft");
  const isBad = f => f.kind === "blocked";
  const isTurn = f => f.kind === "decide";
  const kindCls = k => k === "blocked" ? "bad" : k === "decide" ? "turn" : "";
  let sel = new URLSearchParams(location.search).get("sel");   // 最初は機能を選ばず、工程全体を見せる（?sel= は画面写真用）

  function topBar() {
    $("proj").textContent = DATA.project || "進み具合";
    $("phase").textContent = [DATA.phase, `今回の範囲 ${feats.length} 機能`].filter(Boolean).join("・");
    const done = feats.filter(f => f.kind === "done").length, it = DATA.it, c = it.counts;
    const act = feats.filter(isActive), fCls = act.some(isBad) ? " bad" : act.some(isTurn) ? " turn" : "";
    const iCls = it.kind === "blocked" ? " bad" : it.kind === "decide" ? " turn" : "";
    const step = (cls, h, v, total, sub, attr, bar) => `<div class="stepk${cls}"${attr || ""}><span class="h">${h}</span><span class="v">${v}<small> / ${total}</small></span>${bar || `<span class="bar"><i style="width:${total ? 100 * v / total : 0}%"></i></span>`}<span class="sub">${sub}</span></div>`;
    const reached = MS.filter(m => m.features.length && m.done === m.features.length).length;
    const fSub = (done === feats.length ? "すべて完了" : `進行中 ${act.length}・着手できる ${feats.filter(f => f.kind === "startable").length}`) +
      (MS.length ? `・節目 ${reached}/${MS.length} 到達` : "");
    // 着手できる（台帳の ready）は、実行できる（流す）とテストを書くに分けて出す（決定13）
    const iSub = !it.id ? "計画なし" : [c.fail ? `失敗 ${c.fail}` : "", c.rerun ? `${DATA.it_states.rerun[0]} ${c.rerun}` : "", it.runnable ? `実行できる ${it.runnable}` : "",
      it.to_write ? `テストを書く ${it.to_write}` : "", c.wait ? `前提待ち ${c.wait}` : ""].filter(Boolean).join("・") || it.stage;
    $("flow").innerHTML = step(fCls, "機能の完了", done, feats.length, fSub) +
      // 結合テストの帯は、状態ごとの色（合格 緑・再実行 黄・失敗 赤。page.js の stateBar）
      step(" it" + iCls + (sel === "IT" ? " sel" : ""), "結合テストの合格 ▸", c.pass, it.total, esc(iSub), ' data-id="IT" title="押すと、結合テスト計画の中身を右に出す"',
        it.total ? stateBar(c, DATA.it_states, it.total) : "");
    const usd = feats.reduce((a, f) => a + (f.usd || 0), 0) + (it.usd || 0);
    $("cost").innerHTML = `<span class="h">コスト（AI の Task 実行分）</span><span class="v">$${usd.toFixed(2)}</span>`;
    $("upd").innerHTML = `生成 ${esc(DATA.generated_at.slice(5, 16).replace("T", " "))}<br>${esc((DATA.head || "-").slice(0, 8))}${N ? `・仮のデータ ${N} 件` : ""}`;
  }

  function nowStrip() {
    const alert = DATA.running.length ? `<div class="alert">${DATA.running.map(r => `<div class="${r.state === "running" ? "run" : ""}"><b>${r.state === "running" ? "実行中" : "要対応"}</b>${esc(r.task)}：${esc(r.label.replace(/`/g, ""))}</div>`).join("")}</div>` : "";
    const act = feats.filter(isActive).sort((a, b) => RANK[a.kind] - RANK[b.kind] || a.order - b.order);
    const go = feats.filter(f => f.kind === "startable").sort((a, b) => a.order - b.order);
    const pill = f => `<span class="pill${isTurn(f) ? " turn" : ""}${isBad(f) ? " bad" : ""}${f.kind === "startable" ? " go" : ""}${f.id === sel ? " sel" : ""}" data-id="${esc(f.id)}">${esc(f.id)} ${esc(f.title)}</span>`;
    const pills = xs => xs.slice(0, 6).map(pill).join("") + (xs.length > 6 ? `<span>ほか ${xs.length - 6}</span>` : "");
    $("now").innerHTML = alert + `<span class="grp">進行中 ${act.length ? pills(act) : "なし"}</span><span class="grp">次に着手できる ${go.length ? pills(go) : "なし"}</span>`;
  }

  function drawMap() {
    // 多いとき（40件を超える。境目は仮の値）は、完了した機能を番号と ✓ だけの細い印にたたみ、未完了の箱を大きく残す
    const many = feats.length > 40, W = many ? 132 : 176, H = many ? 40 : 58, Hd = many ? 18 : 58, GX = many ? 40 : 56, GY = many ? 8 : 14;
    const hOf = f => f.kind === "done" ? Hd : H;
    const depth = {}, d = id => depth[id] ??= 1 + Math.max(-1, ...((byId[id] && byId[id].deps) || []).filter(x => byId[x]).map(d));
    // 節目があれば、節目ごとの帯（上から節目の順）に分け、帯の中を依存の深さの列で並べる。節目の無い機能は最後の帯
    const LH = 24, LG = 16;   // 帯の見出しの高さ・帯の間
    const groups = (MS.length ? [...MS.map(m => ({m, fs: feats.filter(f => f.milestone === m.id)})),
      {m: null, fs: feats.filter(f => !MS.some(m => m.id === f.milestone))}] : [{m: null, fs: feats}]).filter(g => g.fs.length);
    groups.forEach(g => {
      g.cols = {};
      g.fs.forEach(f => (g.cols[d(f.id)] ??= []).push(f));
      g.order = Object.keys(g.cols).map(Number).sort((a, b) => a - b);
      g.order.forEach(c => g.cols[c].sort((a, b) => a.order - b.order));
      g.hdr = MS.length ? LH : 0;
    });
    const layout = maxH => {   // 列の高さが maxH を超えたら、隣に折り返す
      const pos = {}, bands = []; let y0 = 0, maxX = 0;
      groups.forEach(g => {
        let x = 0, maxY = 0;
        g.order.forEach(c => {
          let y = 0, sub = 0;
          g.cols[c].forEach(f => {
            if (y > 0 && y + hOf(f) > maxH) { sub++; y = 0; }
            pos[f.id] = [x + sub * (W + 12), y0 + g.hdr + y]; y += hOf(f) + GY; maxY = Math.max(maxY, y - GY);
          });
          x += (sub + 1) * (W + 12) - 12 + GX;
        });
        maxX = Math.max(maxX, x - GX);
        bands.push({g, y: y0, h: g.hdr + maxY});
        y0 += g.hdr + maxY + LG;
      });
      return {pos, bands, vw: maxX, vh: y0 - LG};
    };
    const svg = $("map"), cw = svg.clientWidth || 900, ch = svg.clientHeight || 500;
    const tallest = Math.max(H, ...groups.flatMap(g => g.order.map(c => g.cols[c].reduce((a, f) => a + hOf(f) + GY, 0))));
    let best = null;   // 枠に最も大きく描ける折り返しの高さ
    for (let mh = H; mh <= tallest + H; mh += H / 2) { const l = layout(mh), s = Math.min(cw / (l.vw + 24), ch / (l.vh + 24)); if (!best || s > best.s) best = {...l, s}; }
    const {pos, bands, vw, vh} = best, scale = Math.min(best.s, 1.25), pw = cw / scale, ph = ch / scale;
    svg.setAttribute("viewBox", `${(vw - pw) / 2} ${(vh - ph) / 2} ${pw} ${ph}`);
    const fsel = sel && byId[sel] ? sel : null;   // 結合テストを選んでいるときは、地図の線を強調しない
    svg.classList.toggle("dimmed", !!fsel);
    // 選んだ機能の上流・下流（省いた線の上でたどる）
    const up = new Set(), down = new Set();
    if (fsel) {
      const walkUp = id => edges.forEach(([a, b]) => { if (b === id && !up.has(a)) { up.add(a); walkUp(a); } });
      const walkDown = id => edges.forEach(([a, b]) => { if (a === id && !down.has(b)) { down.add(b); walkDown(b); } });
      walkUp(fsel); walkDown(fsel);
    }
    const path = (a, b, cls) => {
      const [ax, ay] = pos[a], [bx, by] = pos[b], ha = hOf(byId[a]), hb = hOf(byId[b]);
      // 下の帯へ（節目をまたいで）左に戻る線は、箱の下から、先の箱の上へ
      if (bx <= ax && by > ay + ha) { const m = (ay + ha + by) / 2; return `<path class="e ${cls}" d="M${ax + W / 2},${ay + ha} C${ax + W / 2},${m} ${bx + W / 2},${m} ${bx + W / 2},${by}"/>`; }
      if (bx <= ax) { const low = Math.max(ay + ha, by + hb) + GY; return `<path class="e ${cls}" d="M${ax + W / 2},${ay + ha} C${ax + W / 2},${low + 20} ${bx + W / 2},${low + 20} ${bx + W / 2},${by + hb}"/>`; }
      const x1 = ax + W, y1 = ay + ha / 2, x2 = bx, y2 = by + hb / 2, c = (x2 - x1) / 2;
      return `<path class="e ${cls}" d="M${x1},${y1} C${x1 + c},${y1} ${x2 - c},${y2} ${x2},${y2}"/>`;
    };
    let base = "", hi = "";
    // 線の形は、組の関係の強さ（写しがある案件だけ）：強い＝太い、弱い（作り物で代えられる線だけ）＝点線、線の一覧に無い依存＝そのまま
    const relCls = (a, b) => { const p = pairOf[b + ">" + a]; return !p ? "" : p.relation === "strong" ? " rs" : p.relation === "weak" ? " rw" : ""; };
    edges.forEach(([a, b]) => {
      if (!pos[a] || !pos[b]) return;
      const r = !fsel ? "" : (b === fsel || (up.has(a) && up.has(b))) ? "up" : (a === fsel || (down.has(a) && down.has(b))) ? "down" : "";
      r ? hi += path(a, b, r + relCls(a, b)) : base += path(a, b, relCls(a, b));
    });
    // 後から足す作業の線（破線）は、選んだ機能の分だけ描く
    if (fsel) DATA.ext_edges.forEach(([a, b]) => { if (pos[a] && pos[b] && (a === fsel || b === fsel)) hi += path(a, b, "ext " + (b === fsel ? "up" : "down")); });
    // 依存にならない線（共有の状態など）だけの組は、選んだ機能の分だけ、別の色の点線で描く
    // 間に別の箱があっても重ならないよう、箱の上辺どうしを、上に膨らむ弧で結ぶ
    const arc = (a, b) => { const [ax, ay] = pos[a], [bx, by] = pos[b], top = Math.min(ay, by) - 18 - Math.abs(bx - ax) / 8;
      return `<path class="e nd" d="M${ax + W / 2},${ay} C${ax + W / 2},${top} ${bx + W / 2},${top} ${bx + W / 2},${by}"/>`; };
    if (fsel) (PAIRS || []).forEach(p => { if (!p.dependency && pos[p.from] && pos[p.to] && (p.from === fsel || p.to === fsel)) hi += arc(p.to, p.from); });
    // 節目の帯（箱と線の後ろ）と、その見出し（線の上。縁取りで、通る線から読めるようにする）。見出しは名前・完了の数・到達点（確かめ方はマウスを乗せると出る）
    let bandSvg = "", bandHead = "";
    if (MS.length) bands.forEach(({g, y, h}) => {
      const m = g.m, n = g.fs.length, k = m ? m.done : g.fs.filter(f => f.kind === "done").length;
      const head = m ? `${m.id} ${m.name}　${k}/${n} 完了　到達点：${m.goal}` : `節目なし　${k}/${n} 完了`;
      bandSvg += `<g class="band${m && n && k === n ? " reached" : ""}"><rect x="-10" y="${y - 6}" width="${vw + 20}" height="${h + 12}" rx="8"/></g>`;
      bandHead += `<g class="bandh"><title>${esc(m ? `${m.id} ${m.name}\n到達点：${m.goal}\n確かめ方：${m.check}` : "節目の無い機能")}</title><text x="0" y="${y + 13}">${esc(head)}</text></g>`;
    });

    // 箱の下の細い帯：その機能に関わる結合テストの状態（数は書かず、箱の title に出す）。細い印（たたんだ完了の機能）には描かない
    const itBar = (f, x, y, h) => {
      const keys = Object.keys(DATA.it_states).filter(s => f.its && f.its[s]);
      const n = keys.reduce((a, s) => a + f.its[s], 0);
      if (!n) return "";
      const bw = W - 24, by = y + h - 5;
      let cx = x + 12, out = `<rect class="itbg" x="${cx}" y="${by}" width="${bw}" height="3" rx="1"/>`;
      keys.forEach(s => { const sw = bw * f.its[s] / n; out += `<rect class="itbar ${s}" x="${cx}" y="${by}" width="${sw}" height="3"/>`; cx += sw; });
      return out;
    };
    const nodes = feats.map(f => {
      const [x, y] = pos[f.id], active = isActive(f), h = hOf(f);
      const cls = ["n", active ? "active" : f.kind, isTurn(f) ? "turn" : "", isBad(f) ? "bad" : "", f.id === sel ? "sel" : ""].join(" ");
      const its = Object.keys(DATA.it_states).filter(s => f.its && f.its[s]);
      const tip = `<title>${esc(f.id + " " + f.title + "\n" + SAY[f.kind] + (f.todo ? "：" + f.todo : "") + (f.pending_extends ? "\n後から足す作業の記録が無い" : "")
        + (its.length ? `\n結合テスト ${its.reduce((a, s) => a + f.its[s], 0)} 件：` + its.map(s => `${DATA.it_states[s][0]} ${f.its[s]}`).join("・") : ""))}</title>`;
      const short = esc(f.id.replace(/^[A-Z]+-/, ""));
      if (many && f.kind === "done")
        return `<g class="${cls}" data-id="${esc(f.id)}">${tip}<rect class="b" x="${x}" y="${y}" width="${W}" height="${h}" rx="4"/><text class="id" x="${x + 8}" y="${y + 13}">${short}</text><text class="ck" x="${x + W - 8}" y="${y + 13}" text-anchor="end">✓</text></g>`;
      const max = many ? 8 : 11, t = f.title.length > max ? f.title.slice(0, max - 1) + "…" : f.title;
      let extra = "";
      if (f.kind === "done") extra = `<text class="ck" x="${x + W - 12}" y="${y + 16}" text-anchor="end">✓</text>` +
        (f.pending_extends ? `<text class="ext" x="${x + W - 12}" y="${y + h - 8}" text-anchor="end">＋足す作業</text>` : "");
      if (active) {
        const [a, b] = (f.dev || "0/0").split("/").map(Number), w = W - 24;
        extra = `<text class="st" x="${x + W - 10}" y="${y + (many ? 13 : 16)}" text-anchor="end">${esc(isTurn(f) ? "判断待ち" : isBad(f) ? "止まっている" : f.kind === "running" ? "実行中" : f.stage)}</text>` +
          (many ? "" : `<rect class="bar0" x="${x + 12}" y="${y + h - 10}" width="${w}" height="3" rx="1.5"/><rect class="bar1" x="${x + 12}" y="${y + h - 10}" width="${b ? w * a / b : 0}" height="3" rx="1.5"/>`);
      }
      if (f.kind === "startable") extra = `<text class="st" x="${x + W - 10}" y="${y + (many ? 13 : 16)}" text-anchor="end">着手できる</text>`;
      extra += itBar(f, x, y, h);
      return `<g class="${cls}" data-id="${esc(f.id)}">${tip}<rect class="b" x="${x}" y="${y}" width="${W}" height="${h}" rx="8"/>
        <text class="id" x="${x + 12}" y="${y + (many ? 14 : 18)}">${short}</text>
        <text class="nm" x="${x + 12}" y="${y + (many ? 30 : 37)}">${esc(t)}</text>${extra}</g>`;
    }).join("");
    svg.innerHTML = bandSvg + base + hi + bandHead + nodes;
    $("legend").innerHTML = `<span><i style="background:#191d24"></i>完了 ✓</span><span><i style="background:#232a35;border-color:#4a5566"></i>進行中（帯は Dev Task の完了の割合）</span>
      <span><i style="border-color:var(--accent)"></i>あなたの判断待ち</span><span><i style="border-color:var(--red)"></i>止まっている</span>
      <span><i style="border:1.5px dashed var(--muted)"></i>着手できる</span><span><i style="background:none"></i>未着手</span>
      ${DATA.it.total ? `<span>箱の下の細い帯：その機能に関わる結合テスト（緑 合格・黄 再実行が必要・赤 失敗・点 未実行・枠 前提待ち）</span>` : ""}
      <span>線 A → B：A が作る部品を B が使う（間接的に言える線は省く）。${fsel ? `${esc(fsel)} を選択中：太い白線＝この機能が使うもの、灰の線＝この機能を使うもの、破線＝後から足す作業` : "機能を選ぶと、その前後の線を強く描く"}</span>
      ${PAIRS ? `<span>線の形＝組の関係の強さ：太い＝${esc(LBL.relations.strong)}、細い＝${esc(LBL.relations.medium)}、点線＝${esc(LBL.relations.weak)}（作り物で代えられる線だけ）。${fsel ? "色の点線＝依存にならない線（共有の状態など）。" : ""}種類は機能を選ぶと右に出る</span>` : ""}
      ${MS.length ? `<span>帯＝節目（上から順に。見出しにマウスを乗せると確かめ方）</span>` : ""}`;
  }

  // ループの回数とコスト。記録を始める前に閉じた機能は、回数を「記録なし」と出す（データが null）
  const num = v => v === null || v === undefined ? "記録なし" : `<b>${v}</b>`;
  // 地点ごとの周回の数と上限。あと1周で止まる地点と、上限に達した地点を太字にする（上限はデータの round_limit。ここに値を持たない）
  const ROUND_LABEL = {plan_adversary: "計画の点検", quality_check: "品質チェック", feature_review: "レビュー"};
  function roundsLine(L) {
    if (!L.rounds) return "";
    const parts = Object.keys(ROUND_LABEL).filter(k => (L.rounds[k] || 0) > 0).map(k => {
      const n = L.rounds[k], text = `${ROUND_LABEL[k]} ${n}/${L.round_limit}`;
      return n >= L.round_limit ? `<b>${text}（上限）</b>` : n === L.round_limit - 1 ? `<b>${text}</b>` : text;
    });
    return parts.length ? `<br>周回（地点ごと。上限で止まる） ${parts.join('<span class="s">·</span>')}` : "";
  }
  function numbersLine(L, usd, noRecord) {
    return `<div class="line">計画の取り直し <b>${L.replans}</b><span class="s">·</span>AI の点検 ${num(L.adversary)}${L.adversary === null ? "" : " 周"}<span class="s">·</span>Task の実行 <b>${L.runs}</b>（失敗 ${L.runs_not_ok}）<span class="s">·</span>レビュー ${num(L.review)}
      ${roundsLine(L)}<br>コスト <b>$${(usd || 0).toFixed(2)}</b>${L.runs_without_cost ? `<span class="s">·</span>金額の記録が無い実行 ${L.runs_without_cost} 回は含まない` : ""}${noRecord ? `<br><span class="why">${esc(noRecord)}</span>` : ""}</div>`;
  }
  // 「止まります」は、片付けることが前提になっている承認のコマンド（plan-gate・human-gate）にだけ添える
  function cmdBlock(cmd, warn) {
    warn = warn && /plan-gate|human-gate/.test(cmd || "");
    return cmd ? `<div class="cmd"><code title="${esc(cmd)}">${esc(cmd)}</code><button data-copy="${esc(cmd)}">コピー</button></div>${warn ? `<div class="cmdnote">上の片付けることが残っている間は、このコマンドは止まります</div>` : ""}` : "";
  }
  const docsBlock = docs => docs.length ? `<div class="docs">${docs.map(([l, u]) => `<a href="${esc(u)}">${esc(l)}</a>`).join("")}</div>` : "";
  // 承認の前に片付けること。承認の段より前は件数の1行にたたむ（データの collapsed）
  function needsBlock(n) {
    if (!n || !n.title) return "";
    if (!n.items.length) return `<span class="why">${esc(n.title)}：なし</span>`;
    if (n.collapsed) return `<span class="why">${esc(n.title)} ${n.items.length} 件（承認の段で見る）</span>`;
    return `<div class="needs"><span class="lab">${esc(n.title)}（${n.items.length}）</span><ul>${n.items.map(needItem).join("")}</ul></div>`;
  }
  // 片付けることの1件。1行目が「何が問題か。直し方」、2行目以降が「[種類] ID：本文」の形のときは、要点と ID だけを出し、
  // 直し方と本文は畳む（決定の本文が数百字あり、そのまま並べると枠が埋まる）。形が違えば、そのまま出す
  function needItem(x) {
    const [head, ...rest] = String(x).split("\n").map(s => s.trim()).filter(Boolean);
    if (!rest.length) return `<li>${esc(head)}</li>`;
    const point = head.split("。")[0].replace(/（\[\w+\]）$/, "");
    const key = s => s.split("：")[0].replace(/^\[\w+\]\s*/, "");
    return `<li>${esc(point)}：${rest.map(s => `<span class="chip" title="${esc(s)}">${esc(key(s))}</span>`).join("")}
      <details><summary>直し方と全文</summary><p>${esc(head)}</p><ul>${rest.map(s => `<li>${esc(s)}</li>`).join("")}</ul></details></li>`;
  }
  const blocking = n => !!(n && n.items.length && !n.collapsed);
  // 人の答えを待つ記録（ledger/waits/。判定と種類の名前はデータのもの＝`ledger.py next` と同じ）。一覧は出さず、「次にやること」に
  // 外されない行で添える：今の止まりと一致する記録／状態では既に解けている記録（食い違い）／止まりと結び付かない記録。色は付けない
  // （黄は判断待ち、赤は止まっている、の意味のため）。一覧の置き場所は、本物の待ち（6c）を見てから決める
  const misCount = ws => (ws || []).filter(w => w.state === "mismatch").length;
  const ids = ws => ws.slice(0, 4).map(w => esc(w.id)).join("・") + (ws.length > 4 ? ` ほか ${ws.length - 4}` : "");
  const targets = ws => ws.slice(0, 4).map(w => esc(w.target)).join("・") + (ws.length > 4 ? ` ほか ${ws.length - 4}` : "");
  // 今の止まりと一致する記録は、状態の文の横に「いつから待っているか」だけを添える（記録の ID はマウスを乗せると出る）
  const stamp = s => { const d = new Date(s); return isNaN(d) ? "" : `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`; };
  function waitSince(waits) {
    const matched = (waits || []).filter(w => w.state === "open" && w.stop_reason);
    return matched.length ? `<span class="since" title="記録 ${ids(matched)}">${stamp(matched[0].opened_at)} から</span>` : "";
  }
  // 状態と結び付かない記録（済んでいるのに残っている記録・止まりと別に答えを待っているもの）だけを、文で添える
  function waitNote(waits) {
    if (!waits || !waits.length) return "";
    const mis = waits.filter(w => w.state === "mismatch"), other = waits.filter(w => w.state === "open" && !w.stop_reason);
    const lines = [];
    if (mis.length) lines.push(`<b>済んでいるのに、答えを待つ記録が残っています</b>（${ids(mis)}・${[...new Set(mis.map(w => esc(w.label)))].join("・")}）。記録を閉じてください`);
    if (other.length) lines.push(`あなたの答えを待っているもの ${other.length} 件：${[...new Set(other.map(w => esc(w.label)))].join("・")}（${targets(other)}）`);
    return lines.length ? `<span class="wnote">${lines.join("<br>")}</span>` : "";
  }

  // 機能を選んでいないとき：工程全体の次にやること（機能と結合テストの2行）、範囲全体のループとコスト、やり直しの多い機能
  function overview() {
    const act = feats.filter(f => isActive(f) || f.kind === "startable").sort((a, b) => RANK[a.kind] - RANK[b.kind] || a.order - b.order);
    const parts = [`<div><div class="fid"><span>${esc(DATA.phase)}</span></div><h1>工程全体</h1></div>`];
    let fl;
    if (act.length) {
      const f = act[0], cls = kindCls(f.kind);
      fl = `<div class="lane ${cls}"><span class="k"><span>機能・<b>${esc(SAY[f.kind])}</b>${act.length > 1 ? `（ほかに ${act.length - 1} 件）` : ""}</span><a class="go" data-id="${esc(f.id)}">この機能を開く ›</a></span>
        <span class="what">${esc(f.id)} ${esc(f.title)}：${esc(f.todo)}</span>${cmdBlock(f.cmd, blocking(f.needs))}</div>`;
    } else {
      fl = `<div class="lane"><span class="k"><span>機能・<b>完了</b></span></span><span class="what">全機能が完了</span></div>`;
    }
    const it = DATA.it;
    const il = `<div class="lane ${kindCls(it.kind)}"><span class="k"><span>結合テスト・<b>${esc(SAY[it.kind] || "")}</b></span><a class="go" data-id="IT">結合テスト計画を開く ›</a></span>
      <span class="what">${esc(it.todo || "結合テスト計画は完了")}</span>${it.detail ? `<span class="why">${esc(it.detail)}</span>` : ""}${cmdBlock(it.cmd, blocking(it.needs))}</div>`;
    // 記録された待ちがあるときだけ、全体の件数と、持ち主の分からない待ち（TBD・DEC）を「次にやること」に1行で添える
    const owned = feats.flatMap(f => f.waits || []).concat(it.waits || []), orphans = DATA.orphan_waits || [];
    const all = owned.length + orphans.length, mis = misCount(owned) + misCount(orphans);
    const wl = all ? `<span class="wnote">あなたの答えを待つ記録 ${all} 件${mis ? `（<b>済んでいるのに残っている記録 ${mis} 件</b>）` : ""}${orphans.length ? `・機能に属さないもの：${targets(orphans)}` : ""}</span>` : "";
    parts.push(`<div class="next"><span class="lab">次にやること</span>${fl}${il}${wl}</div>`);
    if (MS.length) parts.push(`<div class="opt" data-opt="3"><h3>節目（上から順に到達する）</h3><ul class="rank">${MS.map(m =>
      `<li title="${esc(`到達点：${m.goal}\n確かめ方：${m.check}`)}"><span>${esc(m.id)} ${esc(m.name)}</span><span>${m.done}/${m.features.length} 完了${m.features.length && m.done === m.features.length ? "・到達" : ""}</span></li>`).join("")}</ul></div>`);
    const sum = k => feats.reduce((a, f) => a + (f.loops[k] || 0), 0);
    const none = k => feats.filter(f => f.loops[k] === null).length;
    const tot = {replans: sum("replans"), adversary: sum("adversary"), runs: sum("runs"), runs_not_ok: sum("runs_not_ok"), review: sum("review"),
      runs_without_cost: sum("runs_without_cost")};
    const nr = none("adversary") || none("review") ? `AI の点検・レビューの回数は、記録を始める前に閉じた機能（${Math.max(none("adversary"), none("review"))} 件）を含まない` : "";
    parts.push(`<div><h3>機能の範囲全体で何回まわったか・いくらかかったか</h3>${numbersLine(tot, feats.reduce((a, f) => a + (f.usd || 0), 0), nr)}</div>`);
    const score = f => f.loops.replans * 3 + f.loops.runs_not_ok;
    const top = feats.filter(f => score(f) > 0).sort((a, b) => score(b) - score(a)).slice(0, 3);
    if (top.length) parts.push(`<div class="opt" data-opt="2"><h3>やり直しの多い機能</h3><ul class="rank">${top.map(f => `<li data-id="${esc(f.id)}"><span>${esc(f.id)} ${esc(f.title)}</span><span>取り直し ${f.loops.replans}・失敗 ${f.loops.runs_not_ok}・$${(f.usd || 0).toFixed(2)}</span></li>`).join("")}</ul></div>`);
    if ((DATA.bundled || []).length) parts.push(`<div class="why">束ねた機能（宿主の機能で一緒に閉じる）：${DATA.bundled.map(f => esc(`${f.id} ${f.title} → ${f.host}`)).join("、")}</div>`);
    if (DATA.deferred.length) parts.push(`<div class="why opt" data-opt="1">今回の範囲外：${DATA.deferred.map(f => esc(f.id + " " + f.title)).join("、")}</div>`);
    return parts.join("");
  }

  // 選んだ機能の依存：使うもの・使われるものを、種類と強さの本数つきで（地図で省いた間接の線も含む）。
  // 写しが無い案件、または依存（uses）にあって線の一覧に無いものは「種類の記録なし」
  function depsBlock(f) {
    const name = id => `${esc(id)} ${esc((byId[id] || {}).title || "")}`;
    const item = (other, p) => `<li data-id="${esc(other)}"><span>${name(other)}${p ? `<span class="rel ${esc(p.relation)}">${esc(LBL.relations[p.relation] || "")}</span>` : ""}</span>
      <span class="why">${p ? esc(kindsText(p)) + (p.dependency ? "" : "（依存にならない：着手の順番は縛らない）") : "種類の記録なし"}</span></li>`;
    const uses = [...new Set([...f.deps, ...(PAIRS || []).filter(p => p.from === f.id).map(p => p.to)])];
    const usedBy = [...new Set([...feats.filter(g => g.deps.includes(f.id)).map(g => g.id), ...(PAIRS || []).filter(p => p.to === f.id).map(p => p.from)])];
    if (!uses.length && !usedBy.length) return "";
    const list = (label, ids, pairKey) => ids.length ? `<span class="lab">${label}（${ids.length}）</span><ul class="deps">${ids.map(o => item(o, pairOf[pairKey(o)])).join("")}</ul>` : "";
    return `<div><h3>依存（どのような依存か）</h3>${list("使うもの", uses, o => f.id + ">" + o)}${list("使われるもの", usedBy, o => o + ">" + f.id)}
      ${PAIRS ? "" : `<span class="why">依存の線の一覧の写しが無いため、種類は出せない（機能一覧を --links つきで取り込むと出る）</span>`}</div>`;
  }

  function featureView(f) {
    const si = STAGES.indexOf(f.stage), cls = kindCls(f.kind);
    const say = f.kind === "done" && f.pending_extends ? "完了（後から足す作業の記録が無い）" : SAY[f.kind];
    // 記録された待ちは、状態の文のすぐ下に添える（枠は縦に流れないので、下に置くと長い「片付けること」に押し出されて見えなくなる）
    const parts = [`<div><div class="fid"><span>${esc(f.id)}</span><a data-back="1">× 工程全体に戻る</a></div><h1>${esc(f.title)}</h1>
      <div class="state"><b class="${cls}">${esc(say)}</b>${waitSince(f.waits)}</div>${waitNote(f.waits)}</div>`];
    if (f.todo && f.kind !== "done") {
      parts.push(`<div class="next ${cls}"><span class="lab">次にやること</span><span class="what">${esc(f.todo)}</span>
        ${needsBlock(f.needs)}${cmdBlock(f.cmd, blocking(f.needs))}${docsBlock(f.docs)}
        ${f.history.length ? `<span class="why">経緯：${f.history.map(esc).join(" → ")}</span>` : ""}</div>`);
    } else {
      parts.push(docsBlock(f.docs));
    }
    parts.push(`<div><h3>段</h3>${f.kind === "done" ? `<div class="line">完了（全 ${STAGES.length} 段）</div>` :
      `<div class="track">${STAGES.map((s, i) => `<i class="${i < si ? "p" : i === si ? "c" : ""}" title="${esc(s)}"></i>`).join("")}</div>
       <div class="trackcap">いまの段：<b>${esc(f.stage)}</b>（${si + 1} / ${STAGES.length}）${si + 1 < STAGES.length ? `　次：${esc(STAGES[si + 1])}` : ""}</div>`}</div>`);
    const m = MS.find(x => x.id === f.milestone);
    if (m) parts.push(`<div><h3>節目</h3><div class="line"><b>${esc(m.id)} ${esc(m.name)}</b>（${m.done}/${m.features.length} 完了${f.effort_days != null ? `・この機能の見込み ${f.effort_days} 日` : ""}）<br>到達点：${esc(m.goal)}<br><span class="why">確かめ方：${esc(m.check)}</span></div></div>`);
    parts.push(depsBlock(f));
    parts.push(`<div><h3>何回まわったか・いくらかかったか</h3>${numbersLine(f.loops, f.usd)}</div>`);
    // この機能の完了を待っている結合テスト。完了した機能では出さない
    if (f.kind !== "done") parts.push(`<div class="line">この機能の完了を待つ結合テスト <b>${f.blocks_its}</b> 件${f.blocks_its ? `（うち、この機能だけを待つもの <b>${f.blocks_its_only}</b> 件）` : ""}</div>`);
    if (f.tasks.length) parts.push(`<div id="taskbox"><h3>Task（実装 ${esc(f.dev)}・単体テスト ${esc(f.ut)}）</h3><div class="tasks">${f.tasks.map(t => `<span class="tk ${esc(t.status)}" title="${esc(t.status)}・実行 ${t.runs} 回">${esc(t.id)}${t.runs > 1 ? `<sup>×${t.runs}</sup>` : ""}</span>`).join("")}</div></div>`);
    return parts.join("");
  }

  // 結合テストの帯を押したとき：機能を選んだときと同じ形で、結合テスト計画の中身を出す
  function itView() {
    const it = DATA.it, c = it.counts, cls = kindCls(it.kind), ST = DATA.it_stages, si = ST.indexOf(it.stage);
    const parts = [`<div><div class="fid"><span>${esc(it.id || "結合テスト計画")}${it.plan_version ? `・計画版 ${esc(it.plan_version)}` : ""}</span><a data-back="1">× 工程全体に戻る</a></div>
      <h1>${esc(it.title)}</h1><div class="state"><b class="${cls}">${esc(SAY[it.kind] || "")}</b>${waitSince(it.waits)}</div>${waitNote(it.waits)}</div>`];
    if (it.todo) parts.push(`<div class="next ${cls}"><span class="lab">次にやること</span><span class="what">${esc(it.todo)}</span>
        ${it.detail ? `<span class="detail">${esc(it.detail)}</span>` : ""}${needsBlock(it.needs)}${cmdBlock(it.cmd, blocking(it.needs))}${docsBlock(it.docs)}</div>`);
    else parts.push(docsBlock(it.docs));
    // 締めまでの残り（全体感の (a)）。入りきらないときも外さない
    if (it.total) parts.push(`<div><h3>締めまでの残り（${c.pass} / ${it.total} 件が今のコードで合格）</h3>${stateBar(c, DATA.it_states, it.total)}${stateKey(c, DATA.it_states)}</div>`);
    // 段の帯は、入りきらないときに外す（環境ごとの内訳・ループの回数とコストの後。PG-02 の判断1）
    parts.push(`<div class="opt" data-opt="4"><h3>段</h3><div class="track" style="grid-template-columns:repeat(${ST.length},1fr)">${ST.map((s, i) => `<i class="${i < si ? "p" : i === si ? "c" : ""}" title="${esc(s)}"></i>`).join("")}</div>
      <div class="trackcap">いまの段：<b>${esc(it.stage)}</b>（${si + 1} / ${ST.length}）　機能と並行して進む</div></div>`);
    const wk = it.wait_kinds, env = Object.entries(it.env_waits);
    const wparts = [["機能の実装", wk.elements], ["環境", wk.env], ["決定", wk.decisions], ["テストリストの承認", wk.spec]].filter(x => x[1]).map(([k, v]) => `${k} ${v}`);
    parts.push(`<div><h3>結合テスト ${it.total} 件の内訳</h3><div class="kv">
      <span>結果</span><span>合格 <b>${c.pass}</b>・失敗 <b>${c.fail}</b>・再実行が必要 <b>${c.rerun}</b></span>
      <span>着手できる</span><span><b>${c.ready}</b>（実行できる ${it.runnable}・テストを書く ${it.to_write}）</span>
      <span>前提待ち</span><span><b>${c.wait}</b>${wparts.length ? `（${wparts.join("・")}）` : ""}</span>
      <span>計画への取り込み</span><span>引き継いだ観点 <b>${it.unimported_due}</b>・テストが無いつなぎ目 <b>${it.map_gaps}</b>${it.unimported_later ? `（進行中の機能から引き継ぎ予定 ${it.unimported_later}）` : ""}</span></div>
      ${env.length ? `<div class="why opt" data-opt="2" style="margin-top:6px">環境待ち：${env.slice(0, 4).map(([k, v]) => `${esc(k)} ${v} 件`).join("、")}${env.length > 4 ? `、ほか ${env.length - 4}` : ""}</div>` : ""}</div>`);
    if (it.id) parts.push(`<div class="opt" data-opt="3"><h3>何回まわったか・いくらかかったか</h3>${numbersLine(it.loops, it.usd)}</div>`);
    parts.push(`<button class="open" data-tab="it">結合テストタブを開く（1件ずつの一覧）</button>`);
    return parts.join("");
  }

  function side() {
    const el = $("side");
    el.innerHTML = sel === "IT" ? itView() : sel && byId[sel] ? featureView(byId[sel]) : overview();
    const tb = $("taskbox"), f = byId[sel];
    if (tb && el.scrollHeight > el.clientHeight) {   // 入りきらなければ、Task の一覧を件数の1行にたたむ
      const c = s => f.tasks.filter(t => t.status === s).length;
      tb.innerHTML = `<h3>Task（実装 ${esc(f.dev)}・単体テスト ${esc(f.ut)}）</h3><span class="why">全 ${f.tasks.length} 件：完了 ${c("completed")}・不合格 ${c("failed")}・残り ${f.tasks.length - c("completed") - c("failed")}</span>`;
    }
    // まだ入りきらなければ、補足の塊（範囲外の一覧・やり直しの多い機能・環境の内訳）を、番号の小さい順に外す
    for (const o of [...el.querySelectorAll(".opt")].sort((a, b) => a.dataset.opt - b.dataset.opt)) {
      if (el.scrollHeight <= el.clientHeight + 1) break;
      o.remove();
    }
    el.querySelectorAll("[data-copy]").forEach(b => b.onclick = e => { e.stopPropagation(); copy(b); });
    el.querySelectorAll("[data-back]").forEach(a => a.onclick = () => { sel = null; render(); });
    el.querySelectorAll("[data-tab]").forEach(b => b.onclick = () => window.showTab(b.dataset.tab));
  }
  function copy(b) {
    const done = () => { b.textContent = "コピーした"; setTimeout(() => b.textContent = "コピー", 1200); };
    const fallback = () => {   // ファイルとして開いたとき、クリップボードの API が使えないことがある
      const t = document.createElement("textarea"); t.value = b.dataset.copy; document.body.appendChild(t); t.select();
      try { document.execCommand("copy"); done(); } finally { t.remove(); }
    };
    navigator.clipboard ? navigator.clipboard.writeText(b.dataset.copy).then(done, fallback) : fallback();
  }

  function render() {
    if (!root.classList.contains("on")) return;   // 隠れている間は、枠の大きさが取れないので描かない
    topBar(); nowStrip(); drawMap(); side();
    root.querySelectorAll("[data-id]").forEach(x => x.onclick = () => { sel = sel === x.dataset.id ? null : x.dataset.id; render(); });
  }
  $("brand").onclick = () => { sel = null; render(); };
  document.addEventListener("keydown", e => { if (e.key === "Escape" && sel) { sel = null; render(); } });
  window.addEventListener("resize", render);
  root.addEventListener("tabshown", render);
})();
