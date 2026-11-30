/* AI沼診断 デザインモック 共通スクリプト(外部通信なし) */
(() => {
  "use strict";

  /* ---------- 16タイプ(TYPES.md v0.3 より) ---------- */
  const TYPES = [
    // 水中・湿地の住人(④ W:拡張派)
    { code:"DRSW", name:"ナマズ", sub:"AI軍団の総帥",
      scene:"沼の底にどっしり構え、ヒゲで水の揺れを感じ取りながら、手下(サブエージェント)に仕事をさせる。自分は動かず、獲物が来たら一飲みで終わらせる。",
      voice:["やっといて","全部まとめて","終わったら呼んで"],
      habit:"おまかせなのに、仕上がりは外さない。ただ、沼が深すぎて、自分でも何が動いているか分からなくなる。",
      catch:"動かずして、沼ごと動かす", good:"DCSW", spark:"PREW" },
    { code:"DREW", name:"コイ", sub:"話の尽きない回遊仲間",
      scene:"沼をぐるぐる回遊しながら、気になる話題に口を開けて寄っていく。目的地はない。",
      voice:["そういえばさ","ちなみにこれって?","別の話だけど"],
      habit:"話があちこちに広がり、気づくと遠くまで泳いでいる。でも、思わぬ発見をよく持ち帰る。",
      catch:"寄り道こそ、本流", good:"DCEW", spark:"PRSW" },
    { code:"DCSW", name:"トノサマガエル", sub:"合唱を率いる指揮者",
      scene:"一声鳴けば、田んぼ中のカエル(ツールやエージェント)が一斉に鳴き出す。声は短いが、全体の響きをしっかり聞いている。",
      voice:["次","違う","そこ直して","よし"],
      habit:"説明は少ないのに、なぜか AI に伝わる。伝わらないときは、もう一声で足りる。",
      catch:"一声で、合唱が始まる", good:"DRSW", spark:"PCEW" },
    { code:"DCEW", name:"ホタル", sub:"光で語らう夜の仲間",
      scene:"夜の沼で、ぽつぽつ光を送り合う。気づけば、まわりに光る仲間(ツール、設定)が増えている。",
      voice:["ねえ、聞いて","こういうのできる?","ついでにこれも"],
      habit:"一回の会話は短いのに、毎日続く。道具はどんどん増えるが、作るものは気づけば後回し。",
      catch:"小さな光で、ずっと話してる", good:"DREW", spark:"PCSW" },
    { code:"PRSW", name:"ビーバー", sub:"現場を設計する棟梁",
      scene:"枝の太さ、組み方、水位まで設計してから、ダムを築く。着工後は、仲間と道具に任せて黙々と進める。",
      voice:["要件は以下","制約は3つ","完了条件はこれ"],
      habit:"準備に時間はかかるが、仕上がりは堅牢。途中の設計変更には、少し渋い顔をする。",
      catch:"図面ができたら、もう完成したも同然", good:"PCSW", spark:"DREW" },
    { code:"PREW", name:"アメンボ", sub:"波を読む参謀",
      scene:"水面を滑りながら、脚に伝わる細かな波で、沼全体の様子を測る。",
      voice:["前提を整理すると","論点は2つ","この場合はどうなる?"],
      habit:"精密に問いを立てるが、調べるのは AI と道具に任せる。返ってきた構想を、また細かく測り直す。",
      catch:"沈まずに、底まで読む", good:"PCEW", spark:"DRSW" },
    { code:"PCSW", name:"テナガエビ", sub:"二人羽織の師匠",
      scene:"長いハサミで細部をつまんだまま離さない。AI が動くたびに、横から調整する。",
      voice:["そこの2行目","もう少し右","それは違う、こう"],
      habit:"細かい指示で、仕上がりの精度は高い。ただ、自分で書いたほうが早いと思う瞬間もある。",
      catch:"細部は、このハサミが離さない", good:"PRSW", spark:"DCEW" },
    { code:"PCEW", name:"カワウソ", sub:"実験室の共同研究者",
      scene:"石を割る道具を見つけると、仲間と試して遊ぶ。精密に、楽しく、深く潜る。",
      voice:["仮説を立てよう","もう一回試して","ここ、おかしくない?"],
      habit:"好奇心で、実験環境(hooks、skills)まで自作する。成果物より、仕組みのほうが育つことがある。",
      catch:"遊びながら、仕組みごと作る", good:"PREW", spark:"DCSW" },
    // 岸辺の住人(④ B:標準派)
    { code:"DRSB", name:"ミサゴ", sub:"一撃で獲る発注者",
      scene:"空から水面を見て、獲物に一直線に飛び込み、魚だけを持って帰る。",
      voice:["これお願い","できたら教えて"],
      habit:"頼んだら任せて、完成まで口を挟まない。標準の機能だけで、成果は確実に持ち帰る。",
      catch:"狙いを決めたら、あとは一直線", good:"DCSB", spark:"PREB" },
    { code:"DREB", name:"カルガモ", sub:"ふらっと立ち寄る友達",
      scene:"水辺をのんびり散歩して、気が向いたら声をかける。",
      voice:["ちょっと聞いてもいい?","どう思う?"],
      habit:"気軽に使って、気軽に帰る。AI は、ちょうどいい距離の友達。",
      catch:"気が向いたら、また来るね", good:"DCEB", spark:"PRSB" },
    { code:"DCSB", name:"カワセミ", sub:"一言で通じ合う相棒",
      scene:"枝から水面を見て、合図ひとつで、一瞬でダイブする。",
      voice:["それ","頼む","OK"],
      habit:"少ない言葉で、無駄なく成果を取る。ただ、阿吽の呼吸が崩れると、一気に噛み合わなくなる。",
      catch:"言葉は少なく、仕事は速く", good:"DRSB", spark:"PCEB" },
    { code:"DCEB", name:"カピバラ", sub:"のんびり雑談相手",
      scene:"水辺でゆっくり浸かりながら、隣の相手と世間話をする。",
      voice:["今日はどうだった?","なんとなく聞きたくて"],
      habit:"目的がなくても話しかける。急がないから、AI との時間が穏やか。",
      catch:"用はないけど、話したい", good:"DREB", spark:"PCSB" },
    { code:"PRSB", name:"タヌキ", sub:"段取り一本の依頼主",
      scene:"水辺の巣穴に、道具を使わず段取りだけで準備を整え、あとは丸くなって待つ。",
      voice:["仕様はこのとおり","あとはお願い"],
      habit:"段取りは完璧で、始まったら昼寝。ただ、段取りを作り込みすぎて、計画を変えるのが面倒になる。",
      catch:"段取り八分、あとは寝て待つ", good:"PCSB", spark:"DREB" },
    { code:"PREB", name:"アオサギ", sub:"一本足の思索家",
      scene:"一本足で長い間動かず、考え尽くしてから、一撃で獲る。",
      voice:["論点を整理したい","その前提は正しい?"],
      habit:"問いが鋭く、AI の答えをじっくり吟味する。動くまでが長い。",
      catch:"動かないのは、考えているから", good:"PCEB", spark:"DRSB" },
    { code:"PCSB", name:"イシガメ", sub:"隣で甲羅干しする先輩",
      scene:"岸の石の上で、隣に並んで甲羅を干しながら、ときどき首を伸ばして手元をのぞき込む。",
      voice:["ここ、こう直して","そこはそのままで"],
      habit:"標準の機能だけで、精密に使いこなす。道具を増やさなくても、年季の入った腕で勝負する。",
      catch:"道具は増やさず、腕で勝負", good:"PRSB", spark:"DCEB" },
    { code:"PCEB", name:"オシドリ", sub:"肩を並べる読書仲間",
      scene:"並んで静かに水面を眺め、気づいたことをぽつりと伝え合う。",
      voice:["ここ、気になるんだけど","一緒に確認しよう"],
      habit:"丁寧に、時間をかけて、一緒に理解を深める。派手さはないが、信頼が厚い。",
      catch:"ゆっくり、一緒に分かっていく", good:"PREB", spark:"DCSB" },
  ];
  const BY = Object.fromEntries(TYPES.map(t => [t.code, t]));
  const LETTER = {
    D:"おまかせ", P:"こだわり", R:"放牧", C:"伴走", E:"相談", S:"制作", W:"拡張派", B:"標準派",
  };

  /* ---------- テーマ(?theme=dark|light でも指定可) ---------- */
  const root = document.documentElement;
  const qs = new URLSearchParams(location.search);
  const qTheme = qs.get("theme");
  let saved = null;
  try { saved = localStorage.getItem("numa-theme"); } catch (e) { /* file:// など */ }
  const initial = qTheme || saved;
  if (initial === "dark" || initial === "light") root.dataset.theme = initial;

  /* ---------- 公開版 / 手元版(?mode=local) ---------- */
  const mode = root.dataset.forceMode || (qs.get("mode") === "local" ? "local" : "web");
  root.dataset.mode = mode;

  const isDark = () => root.dataset.theme ? root.dataset.theme === "dark"
    : matchMedia("(prefers-color-scheme: dark)").matches;

  function labelTheme(btn) {
    btn.textContent = isDark() ? "☾ 夜の沼" : "☀ 昼の和紙";
    btn.setAttribute("aria-label", `配色を切り替える(いまは${isDark() ? "夜の沼" : "昼の和紙"})`);
  }

  /* ---------- かすれフィルタ(各ページに1つ差し込む) ---------- */
  const FILTER = `
<svg width="0" height="0" style="position:absolute" aria-hidden="true" focusable="false">
  <filter id="kasure" x="-4%" y="-4%" width="108%" height="108%" color-interpolation-filters="sRGB">
    <feTurbulence type="fractalNoise" baseFrequency="0.75" numOctaves="2" seed="7" result="n"/>
    <feDisplacementMap in="SourceGraphic" in2="n" scale="2.6" xChannelSelector="R" yChannelSelector="G" result="d"/>
    <feTurbulence type="fractalNoise" baseFrequency="0.22 0.9" numOctaves="3" seed="3" result="n2"/>
    <feColorMatrix in="n2" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  -2.4 0 0 0 2.05" result="m"/>
    <feComposite in="d" in2="m" operator="in"/>
  </filter>
</svg>`;

  function toast(msg) {
    let t = document.getElementById("toast");
    if (!t) { t = document.createElement("div"); t.id = "toast"; t.className = "toast"; t.setAttribute("role","status"); t.setAttribute("aria-live","polite"); document.body.append(t); }
    t.textContent = msg; t.classList.add("on");
    clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove("on"), 2800);
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.body.insertAdjacentHTML("afterbegin", FILTER);
    // サイト内リンクに、見本の状態(?mode=local / ?theme=)を引き継ぐ
    const carry = new URLSearchParams();
    if (mode === "local") carry.set("mode", "local");
    if (qTheme) carry.set("theme", qTheme);
    if ([...carry].length) document.querySelectorAll('a[href]:not([data-keep])').forEach(a => {
      const h = a.getAttribute("href"); const m = h.match(/^([\w-]+\.html)(\?[^#]*)?(#.*)?$/);
      if (!m) return;
      const q = new URLSearchParams(m[2] || ""); carry.forEach((v, k) => { if (!q.has(k)) q.set(k, v); });
      a.setAttribute("href", `${m[1]}?${q}${m[3] || ""}`);
    });
    // 見本の切り替えリンク(公開版 ⇔ 手元版)
    document.querySelectorAll("[data-mode-switch]").forEach(a => {
      const u = new URL(location.href); const to = a.dataset.modeSwitch;
      if (to === "local") u.searchParams.set("mode", "local"); else u.searchParams.delete("mode");
      a.href = u.pathname.split("/").pop() + (u.search || "") + u.hash;
    });
    const btn = document.getElementById("themeBtn");
    if (btn) {
      labelTheme(btn);
      btn.addEventListener("click", () => {
        root.dataset.theme = isDark() ? "light" : "dark";
        try { localStorage.setItem("numa-theme", root.dataset.theme); } catch (e) {}
        labelTheme(btn);
        document.dispatchEvent(new CustomEvent("themechange"));
      });
      matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => labelTheme(btn));
    }
  });

  window.NUMA = { TYPES, BY, LETTER, toast, isDark, mode, PUBLIC_URL: "https://<user>.github.io/ai-numa/", img: (c, s) => `img/${c}${s ? "-s" : ""}.jpg` };
})();
