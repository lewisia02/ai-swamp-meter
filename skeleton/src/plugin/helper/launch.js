// 【スケルトン】/numa の起動部分。補助プログラムを切り離して起動し、ブラウザを開き、1行だけ出して終わる。
// 既に動いていれば、起動し直さずブラウザだけ開く。
'use strict';
const { spawn, spawnSync } = require('child_process');
const http = require('http');
const path = require('path');

const PORT = Number(process.env.NUMA_PORT || 47321);
const URL_ = `http://127.0.0.1:${PORT}/`;

function ping() {
  return new Promise((resolve) => {
    const req = http.get({ host: '127.0.0.1', port: PORT, path: '/api/state', timeout: 800 }, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on('error', () => resolve(false));
    req.on('timeout', () => { req.destroy(); resolve(false); });
  });
}

function openBrowser(url) {
  if (process.env.NUMA_NO_OPEN) return;
  if (process.platform === 'win32') {
    spawn('cmd', ['/c', 'start', '""', url], { detached: true, stdio: 'ignore', windowsHide: true }).unref();
  } else if (process.platform === 'darwin') {
    spawn('open', [url], { detached: true, stdio: 'ignore' }).unref();
  } else {
    spawn('xdg-open', [url], { detached: true, stdio: 'ignore' }).unref();
  }
}

(async () => {
  if (!(await ping())) {
    const child = spawn(process.execPath, [path.join(__dirname, 'server.js')], {
      detached: true, stdio: 'ignore', windowsHide: true,
      env: { ...process.env, NUMA_PORT: String(PORT) },
    });
    child.unref();
    for (let i = 0; i < 30 && !(await ping()); i++) await new Promise((r) => setTimeout(r, 100));
  }
  openBrowser(URL_);
  console.log('沼の水面を開きました。ブラウザをご覧ください。');
  process.exit(0);
})();
