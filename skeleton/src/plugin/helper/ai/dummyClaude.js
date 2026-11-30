// 【スケルトン・仮】Claude に頼む機能2つの「呼び出し口」。実際の Claude は呼ばない。決まったダミーの答えを2秒待って返す。
// plan/AI・ML一覧.md：発言の分類 → 解説文を書く。呼ぶのは補助プログラム（server.js）だけ。
'use strict';

const WAIT_MS = Number(process.env.NUMA_AI_WAIT_MS || 2000);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 発言の分類。渡すもの：[{no, aiHead(100字), body(300字)}]（最大500件）。返すもの：発言ごとのラベル（8種）と具体さ（1〜5）
// ラベル：ask do ok dec st paste fix etc
async function classifyUtterances(items, { signal } = {}) {
  await waitOrAbort(signal);
  // 【仮】失敗を試せるように、環境変数 NUMA_AI_FAIL=1 で分類を失敗させる
  if (process.env.NUMA_AI_FAIL === '1') throw new Error('発言の分類に失敗しました（スケルトン：NUMA_AI_FAIL=1 による仮の失敗）');
  return items.map((it) => ({ no: it.no, label: 'do', specificity: 3 })); // 【仮】全部 do / 3
}

// 解説文を書く。渡すもの：集計した数値・タイプ・称号（発言の本文は渡さない）。
async function writeCommentary(_summary, { signal } = {}) {
  await waitOrAbort(signal);
  return {
    description: '【ダミー】あなたは沼の底にどっしり構えて、ヒゲで水の揺れを感じ取るタイプ。指示は短く、細かい手順は AI にまかせます。どちらに寄っても長所です。',
    oneLiner: '【ダミー】『やっといて』で沼が回る人。たまには底まで潜って、手下の仕事ぶりも見てあげてください。',
    transitionComment: '【ダミー】サブエージェントを使い始めた週から、沼の底に腰を据えはじめたようです。',
  };
}

function waitOrAbort(signal) {
  return new Promise((resolve, reject) => {
    const t = setTimeout(resolve, WAIT_MS);
    if (signal) {
      signal.addEventListener('abort', () => { clearTimeout(t); reject(new Error('aborted')); }, { once: true });
    }
  });
}

module.exports = { classifyUtterances, writeCommentary, sleep };
