# 用户管理页没有「邮件」按钮时怎么查

`/admin/users` 是 sub2api 原站页面。「邮件」来自可选的 Helper 原生增强，不随上游版本、Helper 管理台或自定义菜单自动开启。以下检查不发邮件、不调用模型、不需要复制任何凭据。

## 先做两次对照

用同一浏览器、同一管理员账号和同一站点入口，在开发者工具的 Network（网络）面板打开 **Disable cache**，等用户列表加载出至少一行：

1. 在用户管理页**完整刷新**，看是否有「邮件」或「助手暂不可用 · 重试」。
2. 在另一个标签页从平常的首页或登录入口**完整加载**，然后点侧栏「用户管理」。这通常是 SPA 站内跳转，不会再请求 HTML。若只有第 1 次有按钮，先查第 2 次的**首个 Document**，不要改用户表。

在两个标签页分别检查以下三项。无需执行代码也能用 Network 和 Elements（元素）面板逐项核对。

| 观察结果 | 含义与下一步 |
| --- | --- |
| 首个 Document 的响应没有 `data-sub2api-helper-native="script"` | 这份页面没注入。核对实际站点入口是否按[部署文档 §4](deployment.md#4-可选-beta网页注入)分流 SPA 文档；只有 `/_helper/` 指向 Helper 不够。Helper 需启用 `HELPER_NATIVE_UI=true` 并绑定上游地址；样例 Nginx 还需 `set $helper_injection_enabled 1;`。入口可能回退到可正常使用的原站。已打开的旧标签页也要完整刷新。单独访问 `/_helper/native.js` 返回 200 不能证明注入。 |
| 有注入标记，但没有执行标记（见下方 `started`） | 看当前文档加载的 `/_helper/native.js` 的状态和类型是否为 JavaScript；若浏览器报 CSP 拒绝，检查是否保留同一文档的上游 CSP/nonce。不关闭 CSP，不手工加载脚本。 |
| 已执行，但没有按钮 | 看**由页面自己发起**的 `GET /_helper/api/status`，不要在地址栏另开接口或重放请求。有令牌时，脚本进入支持的管理页才请求状态，成功后才添加按钮；未登录不会请求。401/403 先查原站当前管理员身份；409 表示上游会话绑定启用或状态未知，保留安全策略，用 `/_helper/setup` 独立管理。404 查 Helper 开关及路由，5xx 查绑定和上游设置读取是否正常。有可识别行时，验证失败通常会显示「助手暂不可用 · 重试」。 |
| 状态为 200，列表有数据但看不到按钮 | 确认是在原站 `/admin/users` 的操作列；桌面依赖 `tr[data-row-id]` 加原生操作按钮，**隐藏 ID 显示列不影响**。宽度小于 768 CSS 像素时，v0.2.27 使用卡片；在列设置中显示 ID，卡片才有可确认的身份。无可靠标记时不按邮箱、勾选框或行序号猜测。SMTP 未配置只会禁用弹窗里的「发送邮件」，不会隐藏行按钮。 |

## 可选：在当前标签页只读自检

下面的完整表达式可在开发者工具 Console 中查看上述标记。它只读取当前页面，**不联网、不读存储、不改 DOM**；输出只有布尔值。也可以直接在 Elements 中搜索这些选择器。不需要导出 HAR、截取用户列表、粘贴整份 HTML、请求头、URL 查询串、JWT、Key 或邮箱。

```js
(() => {
  const shown = selector => Array.from(document.querySelectorAll(selector)).some(node =>
    node.getClientRects().length > 0 && !node.closest('[hidden], [aria-hidden="true"]'));
  const table = '.table-page-layout .table-scroll-container ';
  return {
    usersPage: /\/admin\/users\/?$/.test(location.pathname),
    injected: !!document.querySelector('script[data-sub2api-helper-native="script"][src="/_helper/native.js"]'),
    started: window.__sub2apiHelperNative === true,
    desktopRowMarker: shown(table + '.table-wrapper > table > tbody > tr[data-row-id]'),
    mobileFields: shown(table + '[data-field]'),
    mobileIdField: shown(table + '[data-field="id"]'),
    mailButton: shown('[data-helper-native-action="users"]'),
    retry: shown('[data-helper-native-unavailable]'),
    mobileHint: shown('[data-helper-native-mobile-hint]'),
  };
})()
```

`injected` 表示当前文档中有标签，`started` 表示脚本至少运行到了入口标记，并不等于鉴权成功。`desktopRowMarker` 和 `mobileIdField` 只表示看到了标记，不代表该行内容可用。需要协助时，分别给出「完整刷新／侧栏跳转」、上述布尔值和 `status` 的 HTTP 状态码（或「无请求」）即可。

**验证依据：** 上游 v0.2.27 [`UsersView.vue`](https://github.com/Wei-Shaw/sub2api/blob/v0.2.27/frontend/src/views/admin/UsersView.vue) 使用 `row-key="id"`，操作列固定在列清单末尾；[`DataTable.vue`](https://github.com/Wei-Shaw/sub2api/blob/v0.2.27/frontend/src/components/common/DataTable.vue) 的桌面数据行保留 `data-row-id`，卡片按显示列渲染 `data-field`。这些条件能解释特定场景，不能代替实际站点的观测。
