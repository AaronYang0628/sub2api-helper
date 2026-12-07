# GitHub Pages 交互演示

在仓库根目录执行 `node site/build.mjs`，生成 `_site/`。构建只用 Node.js 内置模块：生产的原站增强脚本、弹窗、价格页和画廊组件原样拷贝，再接上纯内存的示例数据。

演示站模拟一个 sub2api 站点：侧栏、顶栏，以及分组管理、账号管理、用户管理和「我的账户 → API 密钥」四个列表（`site/demo-site.js`）。Helper 的生产脚本 `native.js` 按线上的同一套结构认出这些页面，把自己的按钮和标签页加进去，所以看到的就是部署后原站里的样子。为了分清哪些是新增的，演示站给它们上了色；实际部署沿用 sub2api 原生配色。

- **分组管理 →「编辑接入指南」**（琥珀色）：打开 Helper 的结构化编辑器，按客户端、系统和代码块编辑，右侧是密钥持有人将看到的预览。保存只写进本页内存。
- **API 密钥 →「使用密钥」**：打开的是原站弹窗，密钥所属分组的指南已加在里面。「追加」的指南多出一个与官方客户端并排的「接入指南」标签页，可按客户端、系统切换；「替换」的指南直接取代官方教程；只有正文的旧版指南显示为一段说明。没有指南的分组，弹窗保持原样。先在分组管理里保存，再切到 API 密钥，就能看到刚才的修改。
- **账号管理 →「定时」、用户管理 →「邮件」**（青色、靛蓝色）：在行内弹窗里设置运行时段，或选模板、预览并发信。
- **侧栏「我的账户」里带绿色图标的两项**是 Helper 的自定义菜单项：「模型价格统计」是生产的 `feature.js` 价格页，「智商检测」是画廊。它们和线上一样嵌在原站页面内。

示例里没有真实密钥：教程代码一律写 `YOUR_API_KEY`，接口地址用不会解析的 `example.invalid`。列表、指南、价格和用量都是固定的示例，不代表任何站点的数据或模型表现。操作只改页面内存，刷新即重置；不连接服务、不发信、不调用模型。

演示不包含管理台。时段规则、闲置提醒、菜单开关和画廊配置需要部署真实服务，安装方式见[部署文档](../docs/deployment.md)。

## 地址与部署

GitHub Pages 发布 `_site/` 即可。资源全部使用相对路径，支持 `/sub2api-helper/` 这样的仓库子路径。根地址打开分组管理，站内切换不重新加载页面（刚保存的指南才会留着）；每个页面各有一个静态目录（`keys/`、`admin/groups/` 等），刷新或直接打开也能回到同一页。画廊早期的地址 `gallery.html` 仍然可用，打开后转到画廊页。

仓库子路径下，页面的地址是 `/sub2api-helper/admin/groups`，而 `native.js` 按根路径（`/admin/groups`）认页面。构建因此给打包后的脚本套了一层作用域，只让这份脚本看到一个去掉仓库前缀的 `location.pathname`；地址栏和 `window.location` 都不变。打包顺序与线上一致：`key-guide-ui.js` 在前，`native.js` 在后，以换行、分号、换行连接。

页面以 CSP `connect-src 'none'` 阻止网络 API 请求，Helper 的接口全部由 `site/demo-adapter.js` 在内存中应答；功能页经同源 iframe 嵌入（`frame-src 'self'`）。画廊预览沿用实际组件的空 `sandbox` iframe：作品页没有脚本或同源权限；画廊页面仅放开内联样式，以显示作品自带的 CSS，页面脚本仍只能来自本站。固定的演示身份只由适配器提供，不读写浏览器凭据存储。生成目录 `_site/` 不提交。

## 改动 `site/` 之后

`ui/tailwind.config.js` 同时扫描 `site/*.{js,mjs,html}`，这些文件里出现的 Tailwind 类名会进入 `helper/static/style.css`；CI 要求重新生成的样式表与已提交的完全一致。所以：

- 演示站的布局样式写在 `demo.css`，不新增 Tailwind 工具类。
- 改完 `site/` 下的 JS、MJS、HTML 后执行 `npm --prefix ui run build`，确认 `git diff helper/static/style.css` 为空。扫描按整词匹配，注释或变量名里的英文单词若是类名（例如 `sidebar`、`transition`、`outline`）也会算数；反过来，删掉仍在用的类名（如 `badge-success`）同样会让样式表变化。

## 本地预览

```sh
node site/build.mjs
python3 -m http.server 8080 --directory _site
```

要按仓库子路径检查，把 `_site` 软链到一个临时目录下的 `sub2api-helper/`，再对该目录起服务。

「固定题集结果」（`results.html`）保留自第一版演示，可从画廊右上角的「固定题集结果」进入：文本、PNG 与两帧 GIF 都是内嵌的离线示例，分数不代表真实模型表现。

单独预览「站点收支公开」时，可运行 `node site/build-cashbook-preview.mjs`，打开输出的 `.tmp/cashbook-preview.html`。这个文件内嵌生产流水组件和虚构账目，无需起服务也不会访问真实账本。
