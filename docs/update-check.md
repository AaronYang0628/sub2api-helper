# 跳过自动检查更新（可选）

「运行与系统 → 兼容性检查 → 跳过自动检查更新」默认关闭，按 Helper 绑定的站点保存。开启后，Helper 的定时任务继续检查账号、用户、设置等本地接口，但不再查 GitHub 或 `/api/v1/admin/system/version`（v0.2.29 中这个接口也会查 GitHub）。「立即检查」不受影响。

**要同时跳过原站侧栏的自动检查，需要在原入口安装下面的规则。** 单独升级 Helper 或只启用网页注入不会改变原站 API 路由。原站仍会发出请求；入口在核实会话后回答「未检查」，避免上游缓存未命中时等待 GitHub。上游成功结果缓存约 20 分钟，失败不缓存，GitHub 客户端超时 30 秒。这个请求在后台发起，减少它的等待时间并不保证整个页面同比提速。

## 独立 Nginx 入口

适用于已有 [sub2api-helper.conf](../deploy/nginx/sub2api-helper.conf) 的站点。需要 `ngx_http_js_module`（njs），先确认所用发行包提供此模块；不能保留现有鉴权、客户端地址和转发链时请维持原路由。

1. 将 [skip-auto-updates.conf](../deploy/nginx/skip-auto-updates.conf) 和 [skip-auto-updates.js](../deploy/nginx/skip-auto-updates.js) 放入 `/etc/nginx/helper/`，不要放到会自动加载所有 `.conf` 的目录。
2. 在主 `nginx.conf` 中、`events {}` 和 `http {}` 之前加载模块（已经加载则不重复）：

   ```nginx
   load_module /etc/nginx/modules/ngx_http_js_module.so;
   ```

3. 在原站 `server {}` 内，已有 `$sub2api_origin`、`$helper_origin` 定义之后，与原有 `location` 并列加入：

   ```nginx
   include /etc/nginx/helper/skip-auto-updates.conf;
   ```

   使用自定义代理头时，务必把核验子请求的 Host、协议和转发地址规则与原入口对齐。Nginx 的 `proxy_set_header` **整组继承**，不能只追加一个头就假设其余仍会继承。不要将同一 Helper 的策略用于其他站点。
4. 执行 `nginx -t` 通过再重载。打开 Helper 开关，按下一节检查。回滚时先关闭开关，移除 `include`，重新检查并重载；没有其他规则依赖时再移除模块加载行。

**Kubernetes**：本仓库的 `sub2api-web` Pod 只接收列出的 HTML 页面，不能在该 Pod 上装这条规则，也不要把 `/api` 或单一管理 API 路由指向它，否则上游看到的客户端地址可能变化。只有实际入口具备 njs 或等价能力、已核实信任链和错误回退时才在该层接入。不要为了这个功能开放不受控的 Ingress snippet。无法满足条件时，只使用 Helper 自身的定时检查开关。

## 如何验证

用原站管理员登录，打开浏览器开发者工具的 Network，筛选 `check-updates`。不要把 JWT 复制到命令行、工单或 HAR。

- 完整刷新页面，自动请求应返回 `HTTP 200`、`Cache-Control: no-store`、`Server-Timing: helper-skip-update;dur=0`。响应体的 `reason` 为 `HELPER_AUTO_UPDATE_CHECK_SKIPPED`，`code` 非零，不伪造 `data`、版本号、构建类型或 `has_update`。
- v0.2.29 的 Axios 把非零业务码当作未成功查询；`fetchVersion` 会在浏览器控制台输出 `Failed to fetch version`，不会因此刷新身份、登出或自动重试。已注入且支持资源计时的页面会提示「未自动检查更新」。**未注入时原站可能仍显示默认的「已是最新版本」，这不是检查结果。**
- 点原站版本下拉的刷新按钮。带 `force=true` 的手动请求应走原站，不带跳过标记；手动检查后才有真实的版本和构建信息。查询失败不能证明没有更新。关闭开关再刷新，自动请求也应恢复原站行为。
- 离线验收：构建测试镜像后运行 `python tests/update_ingress_smoke.py sub2api-helper:test`。使用临时网络、真实 Nginx、假上游和测试 Helper，不要在生产环境停服务模拟故障。

## 精确路由和跟版检查

1. 仅匹配原路径 `/api/v1/admin/system/check-updates`、无正文的 GET、原站管理 UI 标记 `X-Admin-UI-Request: 1`、Bearer 登录且不带 API Key，查询串为空或只有一个 `timezone`。有 `force`、陌生或重复参数、升级头或其他请求方法均直达。不会拦截更新、回滚、重启 POST，不改网关、SSE 或 WebSocket。
2. 入口剥离客户端请求头、参数和正文，向 `GET /_helper/internal/auto-update-policy` 询问一位策略。仅 `204` 且 `X-Helper-Skip-Auto-Update: 1` 视为启用，连接超时 300 ms、读取超时 500 ms；否则走原站。启用后才进行下一步。即使开关关闭，装了规则的自动请求仍会多一次策略探测。
3. 核验子请求在原入口直达 sub2api 的 `GET /api/v1/admin/usage/search-users`，固定无参数。v0.2.29 的 `usage_handler.go:SearchUsers` 在 `q` 为空时不查用户，立即返回空数组；与更新检查共用管理员鉴权、面板限流、合规等中间件。只接受 HTTP 200、`code: 0` 且 `data` 是空数组；不转发成功探测数据。401、403、423、429 保留状态、正文和必要的响应头，不重复鉴权。探测超时、其他状态或格式异常一律回原站，此时可能有第二次鉴权或限流开销。普通 `auth_request` 不能直接保留 423/429 和合规响应体，因此此处用 njs。
4. 跟版时重新核对上述空查询、管理员中间件链、`VersionBadge.vue`、`stores/app.ts`、`api/admin/system.ts`、`api/client.ts`、`system_handler.go` 和 `update_service.go`。契约不明时先撤下规则。
