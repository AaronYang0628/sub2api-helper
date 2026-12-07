# GitHub Pages 界面演示

Pages 地址：<https://aaronyang0628.github.io/sub2api-helper/>。

这是静态交互演示，展示 Helper 加进 sub2api 原站页面里的功能。演示站模拟原站的侧栏、顶栏和列表页，复用生产的增强脚本、弹窗和上游样式，Helper 的脚本按线上的同一套结构把按钮和标签页加进去。为了看清哪些是新增的，演示里给它们上了色：定时为青色，邮件为靛蓝色，接入指南为琥珀色；实际部署沿用 sub2api 原生配色。

可以依次试这几处：

1. **分组管理**：点分组行的「编辑接入指南」，在结构化编辑器里按客户端、系统、代码块修改，右侧实时预览密钥持有人将看到的内容，然后保存。
2. **API 密钥**（「我的账户」）：点「使用密钥」。原站弹窗里多了该密钥所属分组的接入教程：追加的指南是一个与官方客户端并排的「接入指南」标签页，可按客户端和系统切换、逐块复制；替换的指南直接取代官方教程。上一步保存的内容在这里就能看到。
3. **账号管理、用户管理**：点账号行的「定时」设置运行时段（如 `23:00 → 09:00`）；点用户行的「邮件」选模板、预览并发信。
4. **模型价格统计、智商检测**：侧栏「我的账户」里带绿色图标的两项是 Helper 的自定义菜单页，和线上一样嵌在原站页面内。前者是生产的价格页，把本站折算价与公开参考价并排比较；后者是作品画廊。

没有设置接入指南的分组，「使用密钥」弹窗保持官方原样。示例里没有真实密钥：教程代码一律写 `YOUR_API_KEY`。列表、指南、用量、价格和作品都是固定的示例，不代表任何站点的数据或模型表现。
弹窗里只有操作本身；演示不包含管理台，时段规则、提醒规则、菜单开关和画廊配置需要部署真实服务。
不需要填写真实管理员 Key；操作只影响演示数据，不访问真实 sub2api，不发送邮件、不调用付费模型、不充值。
示例修改只保存在页面内存，刷新即重置；站内切换页面不重新加载，所以刚保存的指南会留着。实际的定时任务、发信和接入指南需要部署 Docker 镜像，并将入口的 `/_helper/` 分流给 Helper。原生行按钮使用可选的网页注入。[部署文档](deployment.md)

## 首次启用

1. 打开 [仓库 Settings → Pages](https://github.com/AaronYang0628/sub2api-helper/settings/pages)。
2. 将 **Build and deployment → Source** 设为 **GitHub Actions**。
3. 在 [Deploy GitHub Pages demo](https://github.com/AaronYang0628/sub2api-helper/actions/workflows/pages.yaml) 运行工作流，或重新运行先前因未启用 Pages 而失败的部署。

这一步是仓库管理设置。GitHub 官方 `actions/configure-pages@v5` 明确说明，自动开启站点需要
`GITHUB_TOKEN` 以外的管理凭证；正常部署只需工作流内置的 Pages 权限，不需要额外 PAT。
所以本项目不把额外管理凭证放进工作流，也不声称仅推送代码就已经打开了站点设置。

后续修改 `site/`、实际界面资源或 `helper/VERSION` 并推送 `main` 后自动更新。部署地址和结果可在
Actions 的 `deploy` 作业及 `github-pages` environment 查看。即使首次部署设置未完成，成功的 `build`
作业也会生成可下载的静态站点制品，保留 7 天。

## 本地检查

```sh
node site/build.mjs
python3 -m http.server 8090 --directory _site
npm --prefix ui ci && npm --prefix ui run build && git diff --exit-code -- helper/static/style.css
```

构建只使用 Node.js 内置模块，不需要安装额外依赖。根地址打开分组管理；每个页面各有一个静态目录（`keys/`、`admin/groups/` 等），切换后刷新仍可回到同一页，资源路径全部相对，支持仓库子路径。
没有演示页面的侧栏项（仪表盘、系统设置等）只提示未包含，不会改变地址。画廊早期的地址 `gallery.html` 仍然可用。
最后的样式检查不能省：`ui/tailwind.config.js` 会扫描 `site/` 下的 JS、MJS 和 HTML，其中出现的 Tailwind 类名会进入 `helper/static/style.css`，CI 要求重新生成的结果与已提交的一致。演示站的布局因此写在 `site/demo.css`；注释或变量名里恰好同名的英文单词（如 `sidebar`、`transition`）也算类名，详见 [site/README.md](../site/README.md)。

部署在仓库子路径下（`/sub2api-helper/`）时，`native.js` 按根路径认页面的逻辑会落空，构建为此给打包后的脚本套了一层只读的 `location` 视图。改动构建或路由后，除了根路径，还要按子路径检查一遍：把 `_site` 软链到临时目录下的 `sub2api-helper/` 再起服务，确认分组行、账号行、用户行上出现 Helper 的按钮，「使用密钥」弹窗里出现「接入指南」。
页面以 CSP `connect-src 'none'` 阻止网络 API 请求；Helper 的接口全部由 `site/demo-adapter.js` 在内存中应答，固定的演示身份也只由它提供，不写入浏览器凭据存储，不会进入部署镜像。
生成目录 `_site/` 不提交到源码仓库。GitHub Actions 构建后上传 Pages 制品并部署。
