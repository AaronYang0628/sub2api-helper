#!/usr/bin/env node
// Static Pages demo: native row extensions use only in-memory example data.
import { writeFile, readFile, mkdir, cp, rm } from 'node:fs/promises';
import { dirname, resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';
const source = dirname(fileURLToPath(import.meta.url));
const root = resolve(source, '..');
const target = join(root, '_site');
const assets = join(target, 'assets');
await rm(target, { recursive: true, force: true });
await mkdir(assets, { recursive: true });
// The management console has no entry point in the demo any more: the native dialogs
// no longer open it, so only the assets of the list, gallery and results pages are copied.
for (const name of ['icons.js', 'style.css', 'native.css', 'benchmark-results.js', 'benchmark-results.css', 'gallery-view.js', 'gallery-view.css']) await cp(join(root, 'helper/static', name), join(assets, name));
const nativeScripts = await Promise.all(['key-guide-ui.js', 'native.js'].map(name => readFile(join(root, 'helper/static', name), 'utf8')));
await writeFile(join(assets, 'native.js'), nativeScripts.join('\n;\n'));
for (const name of ['demo-adapter.js', 'demo.css']) await cp(join(source, name), join(assets, name));
const nativeHtml = `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="referrer" content="no-referrer">
  <meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-src 'self'">
  <title>sub2api Helper · 原生列表演示</title>
  <link rel="icon" href="data:,">
  <link rel="stylesheet" href="./assets/style.css">
  <link rel="stylesheet" href="./assets/demo.css">
  <link rel="stylesheet" href="./assets/native.css">
  <script src="./assets/icons.js" defer></script>
  <script src="./assets/demo-adapter.js" defer></script>
  <script src="./assets/native.js" defer></script>
</head>
<body class="demo-native">
  <main class="demo-native-shell">
    <div class="demo-native-toolbar">
      <div class="demo-native-tabs" role="tablist" aria-label="原生列表演示">
        <button type="button" class="btn btn-secondary" id="demo-accounts" role="tab" aria-selected="true">账号管理</button>
        <button type="button" class="btn btn-ghost" id="demo-users" role="tab" aria-selected="false">用户管理</button>
      </div>
      <div class="demo-links"><a id="demo-benchmark-link" class="btn btn-secondary btn-sm" href="./gallery.html">检测结果示例</a><button type="button" class="btn btn-ghost btn-sm" id="demo-theme">深色</button><button type="button" class="btn btn-ghost btn-sm" id="demo-reset">重置演示</button><a class="btn btn-secondary btn-sm" href="https://github.com/AaronYang0628/sub2api-helper/blob/main/docs/deployment.md" target="_blank" rel="noopener noreferrer">部署说明</a></div>
    </div>
    <p class="demo-native-note">静态示例 · 点击账号行的闹钟设置运行时段，或点击用户行的邮件按钮。操作仅在本页模拟。</p>
    <section id="demo-native-list" aria-label="账号列表"></section>
    <p class="demo-native-footnote">实际使用时，按钮直接出现在 sub2api 原生列表中。未设置时段的账号保持原有调度状态。</p>
  </main>
</body>
</html>`;
await writeFile(join(target, 'index.html'), nativeHtml);
for (const page of ['accounts', 'users']) {
  const path = join(target, 'admin', page);
  await mkdir(path, { recursive: true });
  await writeFile(join(path, 'index.html'), nativeHtml.replaceAll('./assets/', '../../assets/').replace('href="./gallery.html"', 'href="../../gallery.html"'));
}
await writeFile(join(target, 'gallery.html'), `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="referrer" content="no-referrer">
  <meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'">
  <title>模型作品 · sub2api Helper</title>
  <link rel="icon" href="data:,">
  <link rel="stylesheet" href="./assets/style.css">
  <link rel="stylesheet" href="./assets/demo.css">
  <link rel="stylesheet" href="./assets/gallery-view.css">
  <script src="./assets/gallery-view.js" defer></script>
  <script src="./assets/demo-adapter.js" defer></script>
</head>
<body class="feature-body demo-gallery">
  <div class="feature-shell">
    <main class="feature-main">
      <div class="demo-native-toolbar"><a class="btn btn-secondary btn-sm" href="./admin/accounts/">返回账号列表</a><div class="demo-links"><a class="btn btn-secondary btn-sm" href="./results.html">固定题集结果</a><button id="demo-theme" type="button" class="btn btn-ghost btn-sm">深色</button></div></div>
      <section id="demo-gallery-main" aria-label="模型展示画廊"></section>
    </main>
  </div>
</body>
</html>`);
await writeFile(join(target, 'results.html'), `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="referrer" content="no-referrer">
  <meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'">
  <title>检测结果示例 · sub2api Helper</title>
  <link rel="icon" href="data:,">
  <link rel="stylesheet" href="./assets/style.css">
  <link rel="stylesheet" href="./assets/demo.css">
  <link rel="stylesheet" href="./assets/benchmark-results.css">
  <script src="./assets/benchmark-results.js" defer></script>
  <script src="./assets/demo-adapter.js" defer></script>
</head>
<body class="feature-body demo-benchmark">
  <div class="feature-shell">
    <main id="demo-result-main" class="feature-main">
      <div class="demo-native-toolbar"><a class="btn btn-secondary btn-sm" href="./admin/accounts/">返回账号列表</a><button id="demo-theme" type="button" class="btn btn-ghost btn-sm">深色</button></div>
      <p class="demo-native-note">离线检测结果示例 · 使用固定文本回答与内嵌 PNG、GIF，不调用模型、不消耗额度。</p>
    </main>
  </div>
</body>
</html>`);
await writeFile(join(target, '.nojekyll'), '');
console.log('Built _site/: native account/user row actions with local-only sample data.');
