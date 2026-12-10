/* 流式更新包客户端（主站与三个子站共用）
   1) 读取 data/updates/manifest.json，按“最新包 → 较早包”顺序下载；
   2) 每个包用 DecompressionStream('gzip') 边下载边解压；
   3) 新包先写入缓存，旧包只补尚未写过的文件，因此先就绪的是最新数据；
   4) 全程静默写入缓存，不刷新页面，不打断用户当前浏览。
   若本地版本早于 manifest.cutoff，则回退到普通轻量预取，避免用残缺增量拼数据。
   浏览器不支持 DecompressionStream 时，按 manifest 的文件清单走普通 HTTP 数据加载。 */
(function () {
  var SITE = location.pathname.replace(/\/index\.html$/, '/');
  if (SITE.slice(-1) !== '/') SITE += '/';
  var PACK_KEY = 'tariffPack.v1:' + SITE;
  var BASE_KEY = 'tariffPackBase:' + SITE;
  /* v2：PACK_KEY 只代表“完整更新包已成功写入缓存”的版本。
     prefetch.js 的 tariffPrefetch.v1 只是首屏轻量预取版本，可能只抓了 latest/默认省，
     绝不能把它当成完整包基准，否则会把增量包永久跳过。 */
  var SCHEMA_KEY = 'tariffPackSchema.v2:' + SITE;
  var SCHEMA = '2';
  var BOOT_LOCAL = '';
  try { BOOT_LOCAL = localStorage.getItem(PACK_KEY) || ''; } catch (e) {}

  function norm(v) {
    var s = String(v || '').replace(/[^0-9]/g, '');
    if (s.length === 8) s += '000000';
    return s.slice(0, 14);
  }
  function abs(p) {
    try { return new URL(p, location.origin + SITE).href; } catch (e) { return p; }
  }
  function getJson(url) {
    return fetch(url, { cache: 'no-store' }).then(function (r) {
      return r && r.ok ? r.json() : null;
    }).catch(function () { return null; });
  }
  function readGzip(response) {
    if (!window.DecompressionStream || !response.body) {
      return Promise.reject(new Error('DecompressionStream unavailable'));
    }
    /* 静态托管若给 .gz 自动加了 Content-Encoding: gzip，浏览器已解压，
       不能再套一层 DecompressionStream。 */
    if ((response.headers.get('content-encoding') || '').toLowerCase() === 'gzip') {
      return response.text();
    }
    var stream = response.body.pipeThrough(new DecompressionStream('gzip'));
    var reader = stream.getReader();
    var chunks = [];
    function pump() {
      return reader.read().then(function (r) {
        if (r.done) {
          var size = 0, i;
          for (i = 0; i < chunks.length; i++) size += chunks[i].length;
          var out = new Uint8Array(size), off = 0;
          for (i = 0; i < chunks.length; i++) { out.set(chunks[i], off); off += chunks[i].length; }
          return new TextDecoder('utf-8').decode(out);
        }
        chunks.push(r.value);
        return pump();
      });
    }
    return pump();
  }
  function applyFiles(files) {
    if (!('serviceWorker' in navigator)) return Promise.resolve(false);
    return navigator.serviceWorker.ready.then(function (reg) {
      var worker = reg.active || navigator.serviceWorker.controller;
      if (!worker) return false;
      return new Promise(function (resolve) {
        var ch = new MessageChannel(), done = false;
        /* 一个更新包可能一次写入 40~70 个 JSON 文件，移动端 15 秒偏紧，
           会把成功应用误判为失败，导致 PACK_KEY 永远不前进。 */
        var timer = setTimeout(function () { if (!done) { done = true; resolve(false); } }, 90000);
        ch.port1.onmessage = function (ev) {
          if (done) return;
          done = true; clearTimeout(timer);
          resolve(!!(ev.data && ev.data.ok));
        };
        worker.postMessage({ type: 'apply-pack', files: files }, [ch.port2]);
      });
    }).catch(function () { return false; });
  }
  /* 不支持 DecompressionStream 的浏览器：不碰 .json.gz，
     直接按 manifest 记录的文件清单走普通 HTTP 数据加载，再写入同一份 SW 缓存。
     这样不会白屏，也不会把“无法解压”当成更新失败；网络请求仍然只是增量文件。 */
  function normalApply(manifest, localN) {
    var files = [], seen = Object.create(null);
    var packages = (manifest.packages || []).filter(function (p) {
      return p && p.to && norm(p.to) > localN;
    }).sort(function (a, b) {
      return norm(b.to).localeCompare(norm(a.to));
    });
    packages.forEach(function (p) {
      (p.files || []).forEach(function (path) {
        if (typeof path !== 'string' || path.indexOf('data/') !== 0 || seen[path]) return;
        seen[path] = 1; files.push(path);
      });
    });
    if (!files.length) return Promise.resolve(false);
    /* latest.json 负责页面顶部时间和版本判断，必须最先写入。 */
    if (!seen['data/latest.json']) files.unshift('data/latest.json');
    files.sort(function (a, b) {
      if (a === 'data/latest.json') return -1;
      if (b === 'data/latest.json') return 1;
      return 0;
    });
    var total = files.length, done = 0, failed = 0;

    function fetchJson(path) {
      var attempt = 0;
      function one() {
        var url = abs(path) + '?_fresh=1&_fallback=' + Date.now();
        return fetch(url, { cache: 'no-store' }).then(function (resp) {
          if (!resp || !resp.ok) throw new Error('HTTP ' + (resp && resp.status));
          return resp.json();
        }).catch(function (err) {
          attempt++;
          if (attempt >= 3) throw err;
          return new Promise(function (resolve) { setTimeout(resolve, 300 * attempt); }).then(one);
        });
      }
      return one();
    }

    function worker() {
      var path = files.shift();
      if (!path) return Promise.resolve();
      return fetchJson(path).then(function (json) {
        return applyFiles([{ url: abs(path), body: JSON.stringify(json) }]).then(function (ok) {
          if (ok) done++; else failed++;
          return worker();
        });
      }).catch(function () {
        failed++;
        return worker();
      });
    }

    var workers = [];
    /* 4 路并发：普通文件模式没有 gzip 的流式优势，串行下载 30~50 个文件会很慢。 */
    for (var i = 0; i < 4; i++) workers.push(worker());
    return Promise.all(workers).then(function () {
      if (failed || done !== total) return false;
      try {
        localStorage.setItem(PACK_KEY, String(manifest.version));
        localStorage.setItem(PACK_KEY + ':at', String(Date.now()));
        localStorage.setItem(SCHEMA_KEY, SCHEMA);
        sessionStorage.removeItem(BASE_KEY);
      } catch (e) {}
      try {
        window.dispatchEvent(new CustomEvent('tariff-pack-complete', {
          detail: { version: manifest.version, count: done, total: total, fallback: true }
        }));
      } catch (e) {}
      return true;
    });
  }

  function run() {
    if (!navigator.onLine || !('serviceWorker' in navigator)) return;
    var canStream = !!(window.DecompressionStream && window.ReadableStream && window.TextDecoder);
    var local = '';
    var savedBase = '';
    var packLocal = '';
    var schema = '';
    try {
      savedBase = sessionStorage.getItem(BASE_KEY) || '';
      packLocal = localStorage.getItem(PACK_KEY) || '';
      schema = localStorage.getItem(SCHEMA_KEY) || '';
      local = packLocal || savedBase || BOOT_LOCAL;
    } catch (e) { local = BOOT_LOCAL; }
    try { if (!savedBase && local) sessionStorage.setItem(BASE_KEY, local); } catch (e) {}
    if (!local) return; /* 首次打开没有本地基准，交给普通预取，不拼增量。 */
    getJson(abs('data/updates/manifest.json') + '?_fresh=1&_t=' + Date.now()).then(function (manifest) {
      if (!manifest || !manifest.version || !Array.isArray(manifest.packages)) return;

      /* v2 一次性自愈：旧客户端的 PACK_KEY 可能被轻量预取或半包推进到新版本，
         但实际只缓存了 latest/默认省。此时把基准退回最早的包起点，重放完整增量。 */
      if (packLocal && schema !== SCHEMA) {
        var earliest = '';
        manifest.packages.forEach(function (p) {
          if (p && p.from && (!earliest || norm(p.from) < norm(earliest))) earliest = p.from;
        });
        if (earliest) {
          local = earliest;
          try {
            localStorage.setItem(BASE_KEY, local);
            sessionStorage.setItem(BASE_KEY, local);
          } catch (e) {}
        }
      }

      var localN = norm(local), versionN = norm(manifest.version), cutoffN = norm(manifest.cutoff);
      if (localN && versionN && localN >= versionN) {
        try {
          localStorage.setItem(SCHEMA_KEY, SCHEMA);
          sessionStorage.removeItem(BASE_KEY);
        } catch (e) {}
        return;
      }
      if (cutoffN && localN && localN < cutoffN) return;
      if (!canStream) return normalApply(manifest, localN);
      var packages = manifest.packages.filter(function (p) {
        return p && p.to && p.file && norm(p.to) > localN;
      }).sort(function (a, b) {
        return norm(b.to).localeCompare(norm(a.to));
      });
      if (!packages.length) return;
      var seen = Object.create(null);
      var applied = 0;
      var failed = 0;
      function next(i) {
        if (i >= packages.length) return Promise.resolve();
        var p = packages[i];
        return fetch(abs(p.file) + '?_t=' + Date.now(), { cache: 'no-store' }).then(function (resp) {
          if (!resp || !resp.ok) { failed++; return next(i + 1); }
          return readGzip(resp).then(function (text) {
            var bundle = JSON.parse(text);
            var files = [], paths = [];
            Object.keys(bundle.files || {}).forEach(function (path) {
              if (seen[path]) return;
              paths.push(path);
              files.push({ url: abs(path), body: JSON.stringify(bundle.files[path]) });
            });
            return applyFiles(files).then(function (ok) {
              if (ok) {
                paths.forEach(function(path){ seen[path] = 1; });
                applied++;
                try {
                  window.dispatchEvent(new CustomEvent('tariff-pack-applied', {
                    detail: { version: p.to, done: i + 1, total: packages.length }
                  }));
                } catch (e) {}
              } else {
                failed++;
              }
              return next(i + 1);
            }).catch(function () { failed++; return next(i + 1); });
          }).catch(function () { failed++; return next(i + 1); });
        }).catch(function () { failed++; return next(i + 1); });
      }
      next(0).then(function () {
        /* 只有所有选中包都成功才推进本地版本；任何一包失败都保留下次重试，
           避免“最新包失败、旧包补位”却被误记为已完成。 */
        if (!applied || failed) return;
        try {
          localStorage.setItem(PACK_KEY, String(manifest.version));
          localStorage.setItem(PACK_KEY + ':at', String(Date.now()));
          localStorage.setItem(SCHEMA_KEY, SCHEMA);
          sessionStorage.removeItem(BASE_KEY);
        } catch (e) {}
        try {
          window.dispatchEvent(new CustomEvent('tariff-pack-complete', {
            detail: { version: manifest.version, count: applied, total: packages.length }
          }));
        } catch (e) {}
      });
    }).catch(function () {});
  }


  /* 更新包完整落盘后：整页刷新一次，刷新前保存现场，刷新后由页面脚本恢复。
     同一站点同一版本只执行一次，避免 SW/多包事件造成反复刷新。 */
  var RELOAD_KEY = 'tariffAutoReload.v1:' + SITE;
  function reloadOnce(version) {
    version = String(version || '');
    if (!version) return;
    try {
      if (localStorage.getItem(RELOAD_KEY) === version) return;
      localStorage.setItem(RELOAD_KEY, version);
    } catch (e) {}
    function doReload() {
      try {
        if (window.__saveUiState) window.__saveUiState();
      } catch (e) {}
      var u = location.href.split('#')[0]
        .replace(/([?&])_(t|fresh|sync|r)=[^&]*/g, '$1')
        .replace(/[?&]$/, '').replace(/\?&/g, '?');
      u += (u.indexOf('?') >= 0 ? '&' : '?') + '_fresh=1&_t=' + Date.now();
      location.replace(u);
    }
    if (document.visibilityState === 'hidden') {
      var onVis = function () {
        document.removeEventListener('visibilitychange', onVis);
        doReload();
      };
      document.addEventListener('visibilitychange', onVis);
      return;
    }
    setTimeout(doReload, 600);
  }
  window.__tariffReloadOnce = reloadOnce;
  window.addEventListener('tariff-pack-complete', function (ev) {
    reloadOnce(ev && ev.detail && ev.detail.version);
  });

  if (document.readyState === 'complete') run();
  else window.addEventListener('load', run);

  /* 页面长时间停留时也要能发现新落盘的包：每 10 分钟静默检查一次，
     回到前台立即检查。已有版本会直接返回，不会重复下载或刷新。 */
  setInterval(function () {
    if (document.visibilityState === 'visible') run();
  }, 10 * 60 * 1000);
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') run();
  });
})();