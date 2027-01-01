# sub2api 接口兼容性

首次审阅记录为 [Wei-Shaw/sub2api](https://github.com/Wei-Shaw/sub2api) 的 `0.2.22`，正式标签 `v0.2.22` 的提交 `b0fa9f3e6eeab1968a53e1289b69daa4bb40ca2b`，检查日期为 2026-11-17。当前版本的精确基线以 [upstream-baseline.json](upstream-baseline.json) 及本次 Release 证据为准。源代码审阅和本地契约测试不等于已在生产实例验证；更新后的接口必须重新检查。

## v0.2.33 跟版核对

- [上游 v0.2.33](https://github.com/Wei-Shaw/sub2api/releases/tag/v0.2.33) 固定到 `efc24fdc0bc22376cb0c5652960c4637269155b9`。从上次已审阅的 v0.2.30 直接比较完整源码树，包含 v0.2.31 和 v0.2.32：662 项变化，除 6 项文档和版本文本外，650 项运行时/接口与 5 项合作方图片纳入审阅。上游样式和 Tailwind 配置与本仓库副本逐字节一致。
- **性能统计**：管理端用量日志新增可选 `total_is_lower_bound`。Helper 仍要求精确总数，明确只有下界时不发布残缺统计。上游无转发结果的拒绝日志可能只有零耗时占位值；`request_type=cyber` 且首字时间缺失、总耗时为 0 时只计请求，不把该值混入延迟分位数。其他记录的真实零值保留。
- **分组及费用**：组级 `image_price_8k` 与逐模型价卡分开，调价和同步不回写组级图片价。独立图像倍率、Gemini 联网搜索等费用以原站 `actual_cost` 为准，不能用 Token 参考价还原。`/v1/models` 可能因渠道限制返回空清单，不补回先前的模型。
- **收支核对**：逐项复核 [11 项支付契约](upstream-payment-contract.json)，5 个文件变化。权限目录扩展、分页标志增加，履约及退款金额容差改用十进制比较。管理订单列表仍以 `paid_at` 和 `pay_amount` 为准；`paid_unfulfilled` 不是新的入账状态，退款字段仍不能作为人民币凭证。
- **原站与入口**：原生侧栏、公告、行操作与使用密钥弹窗仍符合现有定位契约。菜单仍只提交 `custom_menu_items`；不覆盖密码重置域名白名单或 SMTP 配置。上游额度刷新可能设账号为 `error`；Helper 仅管理调度开关，不修改账号状态。`POST /v1beta/interactions`、`HEAD /health` 均由原站直接处理。

## v0.2.30 跟版核对

- [上游正式版 v0.2.30](https://github.com/Wei-Shaw/sub2api/releases/tag/v0.2.30) 固定到 `bbdd6de93857a7c3c1a678488f9a963ba4406896`。与 v0.2.29 的完整差异为 163 个文件，除 `VERSION` 外 162 个列入兼容性审阅。上游样式与 Tailwind 配置均与本仓库副本逐字节相同。
- 新增的 `POST /v1/files`、`DELETE /v1/files/:file_id`、对应的 `/files` 根路径别名和 `/manifest.webmanifest` 均绕过网页注入。Helper 不上传视频、不启动 `video_read`。上游部分非流式请求在客户端断开后仍可完成并计费；画廊超时不等于没有扣费，不能据此自动重发。
- OpenAI OAuth 的 `/v1/models` 可增加图片模型及映射别名。保留网关返回的公开 ID，不在 Helper 猜测映射目标、补造模型或假设别名的模态。新增 `context_window`、`max_context_window` 不等同于公开价格目录的输入、输出上限，不覆盖原有能力来源。Codex 回退版本由上游管理，Helper 不模拟客户端版本。
- 组合密钥的 CC Switch 导入与「使用密钥」是不同操作。原生指南仍只增强 `UseKeyModal.vue`。公告编辑、弹窗、铃铛详情与 `src_url` 的定位契约、公告受众过滤，以及版本徽标的自动和手动请求形状均未变。可选入口仍须用原站管理员中间件核验空查询，见[跳过自动检查更新](update-check.md)。
- 钱包用量仍用 `billing_type=0`，按模型聚合的 `cost` 与 `actual_cost` 分别对应倍率前、后的费用。上游账号统计口径不作为采购月费。独立[支付契约](upstream-payment-contract.json)的 11 个文件与 v0.2.29 逐一比对均未变化，订单仍以 `paid_at` 与 `pay_amount` 确认实收。

## v0.2.29 跟版核对

- 上游固定提交 `b0d97176144fddc6e860a011bb43e10397650165`。Codex 模型清单的 `default_reasoning_level` 兼容字符串和 `{effort}` 两种形式，且只展示网关明确列出的有效默认档。`max` 保留原值，不把 Codex 专用的 `ultra`、`persistent` 当作普通画廊请求的思考档位。
- 随包的公开价格快照已核验到 `model-price-repo` 的 `8994b45430f8944bf4ca735c322a1f069f3727e5`，包含 `gpt-6.3-astra` 的标准参考价和输入模态。参考价仍按四类 Token 的基准单价计算，不从汇总用量猜测 Fast、Ultrafast 或长上下文附加费；站内消费使用上游记录的 `actual_cost`。11 个支付契约文件与 v0.2.28 的哈希相同。

## 已使用的接口

管理请求使用 `x-api-key`，普通用户请求使用 `Authorization: Bearer <JWT>`。模型请求使用普通用户 API Key；管理员 API Key 不能用来代替模型密钥。成功响应要求 `code: 0` 与 `data`。列表响应要求 `data.items`、`total`、`page`，助手完整读取所有页，检测重复对象、数量变化和提前结束，避免悄悄遗漏对象。

原生列表增强依赖 `frontend/src/components/common/DataTable.vue` 的 `tr[data-row-id]`，以及 `views/admin/UsersView.vue`、`AccountsView.vue` 的 `row-key="id"` 和操作单元格。脚本在 `/admin/users`、`/admin/accounts` 和 `/admin/groups` 添加管理按钮；在 `/keys` 识别官方「使用密钥」按钮和 `UseKeyModal.vue` 的教程区域。点击时重新读取当前行的数字 ID，不从页面或弹窗提取密钥，不修改原站示例。移动端没有可靠 ID 时不添加操作，不按姓名或顺序推断。上游目前没有可用的全局自定义脚本或行扩展接口，所以通过同源网页代理注入外部脚本与样式，保留上游 CSP，不修改官方镜像。

默认接入只将 `/_helper/` 交给 Helper。原站 API、模型网关、SSE、WebSocket 及静态文件继续由入口直接转发到 sub2api。试点开启注入后，Helper 只接收网页导航 GET，核实返回内容是 SPA 入口后才注入脚本。网页代理独立于管理 API 客户端，使用配置的公网地址重写同源重定向，管理 Key 仅用于 Helper 自身的管理请求。原生身份验证要求 `session_binding_enabled` 明确为 `false`，并逐次核实启用中的管理员身份。入口排除清单已对照 v0.2.30 的 `backend/internal/server/routes/gateway.go` 复核（2026-12-19）：`/v1/files` 与 `/files` 都不作为文档路径。

| 功能 | 方法及路径 | 关键字段 |
| --- | --- | --- |
| 账号列表 | `GET /api/v1/admin/accounts?lite=true` | `id,name,status,schedulable,platform` |
| 调度开关 | `POST /api/v1/admin/accounts/:id/schedulable` | `{"schedulable":true/false}` |
| 用户列表/详情 | `GET /api/v1/admin/users`、`GET /api/v1/admin/users/:id` | `id,email,role,status,created_at,last_used_at` |
| 禁用/恢复用户 | `PUT /api/v1/admin/users/:id` | `{"status":"disabled"}` 或 `active` |
| 读取设置 | `GET /api/v1/admin/settings` | `custom_menu_items,session_binding_enabled`；`smtp_host,smtp_port,smtp_username,smtp_from_email,smtp_from_name,smtp_use_tls`，不会导出 SMTP 密码 |
| 订单同步 | `GET /api/v1/admin/settings`、`GET /api/v1/admin/payment/orders` | 先读 `payment_enabled`，再按页读订单；受限 Key 读订单需 `payment.read`。设置开关不可读不代表关闭，仍可尝试读订单。不需要取消、重新履约或退款权限。见[支付订单契约](#支付订单契约)。 |
| 更新菜单 | `PUT /api/v1/admin/settings` | 仅 `custom_menu_items` |
| 用户身份 | `GET /api/v1/user/profile` | 使用用户 JWT，验证真实 `id` 和 `role` |
| 本人密钥的分组接入指南 | `GET /api/v1/keys/:id` | Helper 用用户 JWT 核对 `id,user_id,group_id`，不接受前端指定的分组，不把上游返回的密钥写入模板、日志或响应。含密钥变量的代码显示时，浏览器直接用同一 JWT 请求同源用户接口，校验身份与分组后只在当前弹窗展开。管理员编辑前用 `GET /api/v1/admin/groups/:id` 核实分组。 |
| 使用前必读（登录菜单） | `GET /api/v1/auth/me`、`GET /api/v1/admin/settings` | 本人 JWT 核实 `id,run_mode`；仅使用已读取的设置判断用户侧入口是否开放，不向门户返回设置。教程不读取真实错误列表、订单或支付信息；内置截图为演示数据。 |
| 使用前必读（独立公开链接） | 无上游请求 | `/_helper/guide` 和 `GET /_helper/api/public/guide` 及其图片子路由每次核实本站的公开授权、启用状态与用户端位置，只提供当前文档和引用图片。登录链接仅取可信公开站点源加 `/login`，不使用请求头或查询参数。不新增上游菜单，也不改变已登录门户的鉴权。 |
| 作品画廊分组可见性 | `GET /api/v1/groups/available` | 使用当前用户 JWT，取有效分组 `id`，详情也重新验证；可用模型页与价格页同样以它限定普通用户可见的分组。带 `Accept-Language: <界面语言>`，上游据此返回该语言的分组名称并清空 `i18n` |
| 管理模型统计 | `GET /api/v1/admin/dashboard/models` | `data.models` |
| 价格统计分组授权 | `GET /api/v1/groups/available` | 普通用户每次用本人 JWT 读取可见分组，只列启用、公开、非专属的按量分组。查看价格、分摊和回本估算均不查 Key 绑定。越权选组返回 403。 |
| 用量排名 | `GET /api/v1/admin/dashboard/users-ranking` | `data.ranking`、总成本、请求数与 token 数；最多 50 行，没有 token 拆分，只供管理端分析接口 `/_helper/api/admin/analytics/ranking` 读取 |
| 用户用量明细 | `GET /api/v1/admin/dashboard/user-breakdown` | 传 `start_date,end_date,timezone,sort_by=actual_cost\|total_tokens,limit=200`；Helper 只保留 `user_id,email,requests,input_tokens,output_tokens,cache_tokens,total_tokens,actual_cost`，`cost` 与 `account_cost` 绝不透出。门户排名页取规则时区的本自然月至今，启用最省用户奖且费用榜满 200 行时补查 `sort_by=total_tokens` 覆盖 1B+ 低单价候选（满 200 且末行仍 ≥ 1B 时标 `tentative`），再用 `GET /api/v1/admin/users` 筛选启用且符合当前评奖资格的用户；响应在顶层返回 `ranking_admins` 布尔值与仅限本人的 `my_claims`，单行绝不返回管理员标识，普通用户看到经全目录碰撞校验的掩码标识 |
| 价格统计（全站用户） | `GET /api/v1/admin/dashboard/models` | 两种身份都按单个已授权 `group_id` 和 `billing_type=0` 汇总全站用户用量，以扣费时的分组和计费类型为准，不混入历史订阅。v0.2.30 默认 `model_source=requested`，按请求模型名（旧记录回退 `model`）聚合，不取 `upstream` 或 `mapping`。成员只返回白名单字段，不含用户身份、`account_cost` 或管理诊断。统计失败、缺 `models`、截断或日期不符时报错，不回退个人数据 |
| 官方模型价格 | 外部：`Wei-Shaw/model-price-repo` 的 `model_prices_and_context_window.json` 与同名 `.sha256` | 每 token 价格，Helper 换算为每百万 Token；先校验哈希再使用，可用模型页与价格统计共用上次通过 SHA-256 校验的公开价格表，持久缓存只保存目录，不保存任何人的用量。刷新失败时沿用旧价（有时间标记），无有效缓存时才报告目录暂不可用 |
| 默认模型单价 | `GET /api/v1/admin/channels/model-pricing?model=...` | `found,input_price,output_price,cache_write_price,cache_read_price` |
| 版本 | `GET /api/v1/admin/system/version` | `data.version`；v0.2.30 此接口也调用 `CheckUpdate(false)`。跳过自动更新时仅定时任务跳过版本和 GitHub 查询，管理员手动触发不受影响。 |
| 公告投票 | `GET /api/v1/announcements`、`GET /api/v1/admin/announcements?search=…` | 前者只用本人 JWT，含已读，由上游按时间、订阅和余额筛选；后者只用管理 Key，按投票标记定向核实归属。以公告 ID 和正文中的精确站内链接关联，不靠标题或页面参数授权。Helper 不代发公告或标记已读。 |
| 模型检测 | `POST /v1/chat/completions` | 使用普通用户 API Key，OpenAI 兼容协议 |
| 分组模型清单 | `GET /v1/models` | 使用该分组下管理员名下的普通 API Key；`{data:[{id}]}`，Grok 条目带 `reasoningEfforts`，固定的 Codex 清单为 `{models:[{slug,supported_reasoning_levels}]}`。Helper 只取模型名与网关自述的思考档位；响应包络不是 `code/data` |
| 管理员归属 | `GET /api/v1/admin/compliance` | `acknowledgement.admin_user_id` 是当前管理凭证对应身份 |
| 管理员模型密钥 | `GET /api/v1/admin/users/:id/api-keys` | 分页，包含原始 `key`、`user_id`、`group_id`、状态与额度，只在服务端使用 |
| 分组列表/详情 | `GET /api/v1/admin/groups`、`GET /api/v1/admin/groups/:id` | 完整分页；`rate_multiplier` 和日/周/月额度上限；可用模型页取 active 分组的 `id,name,platform` |
| 营销活动与分组描述同步 | `PUT /api/v1/admin/groups/:id` | 仅标准模式完整管理权限。营销只写 `rate_multiplier`；同步仅写 `model_pricing`，显式勾选时可附 `description`。不使用用户专属倍率接口。原站按 ID 读改写整行且会规范化部分字段，没有 If-Match；写前复查、写后回读，不能防止原站并发改写。仅有 `groups.models.write` 的受限 Key 只能改白名单。 |
| 今日模型性能 | `GET /api/v1/admin/usage` | 今日起止日期、时区，`sort_by=created_at&sort_order=asc&exact_total=true`，每页 1000 条；取 `items[].id,created_at,model,request_type,first_token_ms,duration_ms,output_tokens` 与 `total,page_size,total_is_lower_bound`。以首次返回的精确 `total` 为本轮范围；总数仅为下界、分页短缺、整页重复、日期越界或字段不兼容时整体报错，不展示部分结果。零记录时 `items` 为 `[]`。已核实至 v0.2.33 |
| 月奖统计与核对 | `GET /api/v1/admin/dashboard/users-trend`、`GET /api/v1/admin/usage/stats`、`GET /api/v1/admin/dashboard/groups` | 规则时区、自然月起止日期。按用户汇总趋势，再以 `nocache=true` 的全站总额、请求和 Token 核对；仅对测试资源所属管理员核对分组。 |
| 原站定时测试心跳 | `GET /api/v1/admin/accounts/:id/scheduled-test-plans` | v0.2.33 返回数组或 `null`，也兼容 `code=0` 数组包络。原生管理员浏览器用当前 JWT 直读同源原站，只用 `account_id`、布尔 `enabled` 和 `model_id`。仅查进入视口的账号，串行限速并短时缓存；不经 Helper 管理 Key，不查询结果或触发测试。 |
| 指纹汇总与调度预检 | `GET /api/v1/admin/accounts?lite=true`、`GET /api/v1/admin/accounts/:id` | 列表只作为可见范围及暂缓依据，不能授权试测。执行前复核 ID、`status`、布尔 `schedulable`、临时不可调度/限流/过载截止时间及有明确自动暂停标志的到期时间。`temp_unschedulable_until` 生效期间，仅解析 `temp_unschedulable_reason` 中 `source=account_scheduling_threshold` 的阈值及白名单窗口，不回显原文、不清除停调。管理台写入复核 `compliance` 当前管理员与确认时的计划及隔离状态。 |
| 指纹隔离通知 | `GET /api/v1/admin/users?role=admin&status=active&include_subscriptions=false`、`GET /api/v1/admin/users/:id` | 完整分页；逐封复核启用管理员身份与邮箱，使用现有 SMTP，不以发件地址代替收件人。仅新增隔离事件发信，回读与重启不重复投递。 |
| 指纹验证模型 | `GET /api/v1/admin/accounts/:id/models` | 复用原站账号测试列表（`accounts.read`），只取 `data[].id`，不调用同步接口。打开下拉、提交预览和执行任务时核对；状态轮询不加载模型。只有账号可选且指纹库有同名参考的模型才可验证。 |
| 指纹检测资源 | `POST /api/v1/admin/groups`、`GET/PUT /api/v1/admin/accounts/:id`、`POST /api/v1/keys`、`PUT /api/v1/admin/api-keys/:id` | 账号分组 `group_ids` 为全量替换，按顺序从 1 写入优先级，不允许猜测或重排。创建/核验本人普通 Key 和停用确认未绑定的新 Key 用本人 JWT，管理调用不附带 JWT。首次绑定新 Key 时上游给持有人追加专属组权限。 |
| 专用 Key 修复 | `GET /api/v1/groups/available`、`GET/POST /api/v1/keys`、`GET/PUT /api/v1/keys/:id` | 本人 JWT；只在单独确认后绑回原组或启用。只有详情返回 HTTP 404 且 `reason=API_KEY_NOT_FOUND`、完整本人清单无原 ID 和同名冲突、原组空且本人有权绑定，才可直接在原组补建。普通 404 可能是无权查看，不能据此补建。 |
| 指纹验证和停调度 | `GET /api/v1/admin/accounts?group=…`、`GET /api/v1/admin/groups/:id/api-keys`、`GET /api/v1/admin/usage?api_key_id=…`、`POST /api/v1/admin/accounts/:id/schedulable` | 专属组只允许一个账号、一把专用普通 Key。验证前后读取精确总数及最新记录，复核每轮 3 条新增记录的请求、组、账号、用户和模型。只改 `schedulable`，普通连通性成功不能解除隔离。 |
| 今日总消耗（标色规则） | `GET /api/v1/settings/public`、`POST /api/v1/admin/dashboard/users-usage` | v0.2.33 原站用户列表的只读查询。无凭据读取 `server_timezone`；完整分页读取普通启用用户，按 `user_ids` 默认每批 100 人，超过 2,000 人时扩大单批，使每轮查询最多 20 批、最多 4 批并发。该只读 POST 也计入上游管理 Key 的重查询限额（默认 60 次/分钟），额外请求或更低的站点限额仍可能触发 429。取 `data.stats[ID].today_actual_cost`（已含钱包与订阅，不再汇总 `by_platform` 或取近 30 天的 `total_actual_cost`）。不传日期或时区；跨原站午夜、缺少时区、用户或金额等异常时不发布新快照。受限管理 Key 需 `users.read`、`users.balance.read`、`dashboard.read` |
| 余额奖励（用户 7 天点击领取） | `POST /api/v1/admin/users/:id/balance` | `balance` 为增加额、`operation:add`、月结快照中的备注 `notes`（年月、名次或最省用户单价、奖励金额）和 `Idempotency-Key`；仅在获奖用户点击领奖后触发，结算冻结阶段不写入 |
| `/redeem` 余额自助兑换订阅 | `POST /api/v1/admin/users/:id/balance`（`operation:subtract`）、`GET /api/v1/admin/users/:id/subscriptions`、`POST /api/v1/admin/subscriptions/:id/revoke`、`POST /api/v1/admin/subscriptions/:id/restore`、`POST /api/v1/admin/redeem-codes/create-and-redeem` | 仅在 `run_mode=standard` 且 `session_binding_enabled=false` 时开放。扣款使用原子 `subtract`（注意上游余额不足返回 HTTP 500，任何 `5xx`/超时均冻结待人工核对，不重试）；同组已有活跃订阅时须用户勾选确认后先 `revoke` 重置再以服务端独立随机唯一码 `create-and-redeem`（`type=subscription`）全新发放；`suspended` 订阅返回 409 拒绝；异常恢复提供补发与 `restore`，绝不自动调用 `operation:add` 退款 |

对支持自定义日期的统计接口，传 `start_date`、`end_date`，格式 `YYYY-MM-DD`，结束日期含当天。显式传递时区，例如 `timezone=Asia/Shanghai`（门户排名页传规则时区，未启用规则时为配置时区）。模型统计的 `cost` 为标准计费，`actual_cost` 为实际扣除，`account_cost` 为管理端成本；普通用户页面不应暴露管理端成本。默认模型定价为每 token，换算每百万 token 需乘以一百万，不能直接将累计消费称为单价。

公告投票需要核对 `AnnouncementsView.vue` 的 `#announcement-form`、`AnnouncementPopup.vue` 与 `AnnouncementBell.vue` 的 Markdown 容器及链接保留行为，另核对 `embedded-url.ts` 的 `src_url`（只做定位）。原站 `silent` 和 `popup` 值保持不变。每次读投票、投票和查看本人结果都重新验证公告可见性，按站点与已认证用户去重。

以下接口除明确写出 `/_helper/api/portal/` 的门户只读接口外，均以 `/_helper/api/admin` 为前缀，只供管理会话：

- `GET/PUT /appearance` 读写当前绑定站点的 Helper 主题色 `accent`，未绑定时保存返回 409，改动记入审计。仅接受 `teal`（默认）、`blue`、`indigo`、`amber` 和 `rose`。管理台、功能页和获准公开的指南从 HTML 读取白名单色名，不新增公开设置接口，不改上游设置、原站明暗模式或营销横幅配色。
- `PUT /menu-settings` 只保存本地菜单地址；`POST /menu-settings/sync` 才按已保存地址核对并同步现有菜单。`PUT /modules` 变更页面开关或显示位置时仍会同步。切换管理台页签或修改主题色不触发同步。
- `GET/PUT /group-costs` 按站点、分组 ID 选择订阅流水原价 `platforms`、固定月费 `fixed_cny` 或订阅月费模板 `shares`。`platforms[].annual` 严格布尔，省略时沿用本站该平台的周期（默认月付）。月付取近 30 天，年付取付款日起一年内有效的原价合计除以 12 后分摊。保留字段名 `paid_cny`、`annual_paid_cny` 和 `source=paid`，金额均取有效付款的 `amount`（原币按入账汇率折算的人民币分），不取折扣后金额，不计计划。`If-Match` 核对日期窗口、平台周期、原价汇总、运维分摊、模板、历史展示标志等兼容字段和各组占比。旧 `lower_multiplier` / `upper_multiplier` 可成对读写，但不再用于判断状态。只改折扣不改变分组估算或其 ETag，不影响流水实际支出的独立计算。
- 成员与管理员在「模型价格统计」查看同一分组的近 30 天时均返回完整的 `group_estimate`；其中订阅流水来源的 `cost_breakdown` 按平台列出原价合计、有效笔数、折月金额和各组分摊比例、承担额，只把标记为 `current` 的份额计入本组月费。使用当前访客的分组目录，不读单笔凭证或逐组请求上游。倍率分母为站点近 30 天、`billing_type=0` 的全组 `Σcost`（v0.2.30 `usage_log_repo_trend.go` 以 `SUM(total_cost)` 返回，按模型汇总、无分页），不限定有官方参考价的行。历史平均收费倍率为 `Σactual_cost / Σcost`，`actual_cny` 为全组 `Σactual_cost / credits_per_cny`，不按显示倍率倒推。
- `break_even_multiplier` 是所需的平均倍率；`suggested_multiplier` 从未舍入的值向上取整至 0.001 步长，超过 999999.999 时为 `null`。`status` 用全组扣费 A = `Σactual_cost` 与月费对应额度 F = `monthly_cny × credits_per_cny` 精确比较：A < F 为 `loss`，F ≤ A ≤ 31F/30 为 `balanced`，再高为 `profit`。`difference_cny` 为 (A − F) ÷ 每元额度，`coverage_percent` 为 100A/F。仅为近 30 天估算，不写上游。
- `/_helper/api/portal/models` 对两种身份使用相同的 `summary`、`models`、`comparison` 和 `group_estimate` 结构，不再返回精简的 `group_meter`。回本计算复用本次查询的全组用量，不额外查询密钥或用量。旧 `public_meter` 和 `public_details` 字段仅为兼容历史配置，不限制统计展示。价格页不返回管理台原始用量响应、成本模板名称、付款凭证或流水备注。
- 有运维费时，管理台 `GET /group-costs` 及价格页 `group_estimate` 提供 `overhead`（分类、原价合计、组数和份额），估算中 `base_monthly_cny` 为基础月费，`monthly_cny` 为含运维的总额。近 30 天五类有效已付支出按完整管理目录中启用、非专属的标准组数均摊；成员先授权，再单独读取管理目录计数，不将其作为本人可见组或组名来源。目录不可用或缺本组时不按个人组数回退。运维汇总随编辑器 ETag 校验。
- `GET /_helper/api/portal/catalog` 两阶段只读 `ModelLatency.catalog_snapshot`，可选的 `latency` 仅含同站当日快照日期、时区、更新时间、次日零点失效时间及授权清单精确同名模型的逐小时 P50/P95（毫秒）。不调用性能统计接口，不等待进行中的统计。目录行内柱使用本站 Helper 主题色，仅在浮层显示数值，不展开明细。管理台的逐小时双折线和明细不受影响。
- `GET /group-ops` 的 `groups[].is_exclusive` 在上游未明确给出布尔值时为 `null`，不再将未知视为 `false`。自建客户端应以明确的 `false` 判断非专属。
- `POST /group-ops/campaigns/preview` 的 `banner_theme` 仅接受 `violet`（默认）、`blue`、`teal`、`amber` 和 `rose`。`banner_template` 为 `custom`（默认，允许留空）、`drop` 或 `compare`；后两者不接受非空 `banner_text`。服务端按重新核对的分组、原倍率和减值生成文案，随预览令牌冻结。只有全部为启用、非专属、按量分组且文案不超长时才自动带组名；否则只写组数和减值。复核发现组名或公开条件变化时，隐藏带组名的自动横幅，不改变活动到期恢复逻辑。原生横幅仅下发文案、截止时间、主题 ID，以及自动模板的 `banner_template`。旧活动沿用原主题，缺失或无效时回退到紫色。
- `DELETE /group-ops/campaigns/{id}` 仅删除本站已结束且所有组已恢复或取消的本地活动，保留审计，不调用分组写接口。时间到期不代表恢复已完成。
- `PUT /email-templates/{id}` 可覆盖本站内置模板，`POST /email-templates/{id}/reset` 恢复默认。`GET /mail-history` 的 `has_content` 标识是否有快照，`GET /mail-history/{id}` 仅同站管理会话可读完整主题与正文。
- `PUT /compatibility/update-policy` 只改本站自动检查策略。`GET /compatibility` 中 `skip_automatic` 是策略，`update_skipped` 是最近一次探测结果；`POST /compatibility/check` 始终手动检查。

- `GET /analytics/models` 保留上游行，并与门户 `/portal/models` 共用 `comparison`。每行标明参考来源和可比状态；可比时返回 `site_cny`、`reference_usd`、`reference_cny`、`difference_cny` 及 `percent`（参考价为零时为 `null`）。按当前基准用 Decimal 折算同一批用量：`site_cny = actual_cost / credits_per_cny`；`reference_cny = Σ(各类 Token × 对应美元单价 / 10⁶) × cny_per_usd`；价差为前者减后者。`comparison.official` 与 `.custom` 各自先加总可比行，再求百分比，不平均各行百分比；`excluded` 标明未计入的行数。仅当未比价的行非空、属于按量范围且扣费全部有效时，`excluded_usage` 返回这部分的 `actual_cost` 合计和对应的 `site_cny`（缺每元额度时为 `null`），不计入价差；成员与管理员均统计全组。订阅、混合或未知范围不比较，缺计数、无效扣费或已使用的 Token 缺单价整行排除。缺折算基准时保留可计算的额度和美元值。`pricing.coverage` 只说明公开库是否可用；`cost` 和 `account_cost` 不进入价差。门户兼容字段 `summary.net` 对两种身份均固定为 `null`，不再计算或返回旧口径的净盈亏金额。
- `GET/PUT /price-comparison` 单独读写 `credits_per_cny` 和 `cny_per_usd`。两者默认未设置，提供时必须是有限正数。`effective_at` 为当前数值生效时间；可用 `GET` 返回的 `ETag` 做 `If-Match` 条件更新，过期返回 412。设置只在 Helper 生效，不修改上游历史计费。
- `GET /pricing-models` 合并近 366 天的全站模型用量、启用分组的网关清单与已有补录项，排除已有公开价的模型。每项只返回 `name,used,priced`，不返回 Key；分组超过 500、部分读取失败或使用旧清单时以 `incomplete,notes` 提示。价格库不可用时 `coverage=unavailable`，仅返回已有补录项。
- `GET/PUT /pricing-settings` 读写本地文档，不依赖候选清单、不调用上游设置接口，也不改变历史计费。新成本项使用 `currency`/`original_amount` 及服务端折算快照，填写 `paid_at` 后同事务生成或维护唯一关联的现金支出。一次性付款与显式开启的月度或年度计划分别处理；月费按年月、年费按年份认领账期，不覆盖旧付款。「站点经营 → 运营流水」是成本项的唯一管理入口，在「站点经营 → 成本与定价」补录模型价格时仍须保留同一文档中的成本项和计划。两者都不调用支付平台。旧额度预算不会自动入账；管理端可在 `/operations/cost-items` 核对并补记原币实付。
- `GET /users/{id}/reminder-preview?rule_id=N` 用已保存规则和新读的用户资料渲染，不发信、不写审计或台账；`POST /users/{id}/reminder-test` 提交 `rule_id,token`，重读资料并校验收件人及正文、主题，变化返回 409，需重新预览。停用规则、未闲置用户及管理员均可测试。仅 SMTP 确认发送后写入 `mail_history` 和用户标记，`GET /reminder-marks` 提供各用户最后一次成功标记。测试不读写 `rule:` 台账、不修改用户状态；自动提醒不会因测试而取消或触发。

官方订阅的公开平台选项对应本次跟版上游 `backend/internal/domain/platforms.go` 的具体平台清单，跟版时须同步核对 ID 与展示名。`composite` 是分组而非账号平台，OAuth/API Key 是凭证类型，两者都不列作订阅平台。Helper 在上游清单末尾补充 Ollama、Devin、OpenDesign、OpenScale 四个订阅产品名，仅用于记账。流水只存管理员明确选定的平台，不扫描上游账号，不从流水备注猜测。

## 支付订单契约

当前已核对的精确标签和提交见[支付契约清单](upstream-payment-contract.json)。设置 DTO 的指纹在[正式基线](upstream-baseline.json)；支付路由、权限目录、分页、金额、币种、履约和退款实现的 SHA-256 单列在[支付契约清单](upstream-payment-contract.json)。**这份清单是独立的人工复核记录，不是正式发布基线或发布批准。** `sync_upstream_release.py` 使用正式基线和上游两棵完整源码树的差异；支付源码的变更仍会被列入运行时变更，但脚本不会读取、逐项核验或推进这份独立清单。跟版时须对照新标签逐项复核语义、核对指纹并跑 `tests/test_operations.py`；不能只看发布流程通过。

| 上游事实 | Helper 记账规则 |
| --- | --- |
| 订单列表按 `created_at` 倒序，最多 100 条/页，没有按支付日期过滤的参数。 | 一次只允许一个管理员同步；默认最多 200 页，读取阶段总时限 120 秒。校验总数、唯一 ID、返回的页码与可解析的创建时间顺序；遇到变化、超限或提前结束不提交部分账目。成功扫描才在本地事务中入账并推进截止时间。普通查看/翻页只读本地账本。上游没有跨页快照保证。 |
| 确认支付时上游写 `pay_amount` 与 `paid_at`；`amount` 是订单额度口径，可含充值奖励。自 v0.2.28 起，已经过验证的成功付款可恢复已过期订单，不再受原来的 5 分钟宽限期限制。 | 仅 `order_type=balance`、状态为 `PAID`/`RECHARGING`/`COMPLETED`、付款时间有效、金额为正且精确到分、人民币币种可核实时自动入账。记的是毛收款，不是支付商结算净额。以付款时刻换算站点当地日期，按绑定上游地址和订单 ID 去重；改变绑定地址会切换账本范围。 |
| 列表的 `currency` 在订单快照缺失或无效时也可能返回默认 `CNY`。`payment_type` 不等于提供商身份。 | 同时要求 `currency=CNY` 和已核对的 `provider_key`（`alipay`、`wxpay`、`easypay`）。Stripe、Airwallex、未知或缺失提供商即便显示 CNY 也不自动入账。外币、无法确认的已付款订单交管理员按人民币凭证处理，不自动换汇。 |
| `refund_amount` 按订单金额口径记录，实际网关退款可另行按比例、币种精度计算。 | 不将该字段视为人民币或自动扣款。保留原实收，核实后按实际退款日、金额及私有凭证编号登记关联支出；部分退款可多笔但不能重复或超过实收。首次同步就已退款的订单也不反推原收款；先核实收入，再处理退款。 |

Helper 仅从上游读取管理设置和订单列表，不请求支付凭证、订单详情、渠道配置、兑换码列表或执行任何支付操作。明确 `payment_enabled=false` 时转手工口径并保留最近完整同步时间；无权限、接口不可用、超时或分页失败都不等于零收入。处理待核对项时须绑定原订单，不要另记无关联收入。

**本地权限**：`/_helper/api/admin/operations` 的管理会话可以记账、同步、核对和查更正历史。新增用 `Idempotency-Key`；首次手工入账及成本付款未填 `paid_time` 时，使用站点时区保存时的时分。默认时分不改变原请求的幂等判定。编辑/作废提交当前 `revision` 与原因，旧值、新值与操作同事务保存。`GET /_helper/api/portal/operations` 受 `module_access` 保护：模块关闭返回 404，仅管理员端时普通用户返回 403。授权访客（包括管理员）收到所选期间的分类、合计、同步覆盖信息及公开明细：日期、站点当地时分 `paid_time`（未知不补零）、收支方向、分类、金额、备注 `note`、可识别的支付方式，以及官方订阅适用的公开平台和美元原额。备注直接展示当前值，包括旧记录与成本项自动写入的名称。不另传付款人、内部 ID、订单号、支付方式自由文本、凭证或修订历史。门户没有写入接口。

## 必须保留的行为与限制

- 调度只修改账号 `schedulable`，不恢复错误状态、刷新凭证或覆盖账号 `status`。适用于每天跨午夜的免费额度时段。
- 用户 `last_used_at` 是实际模型使用时间，`last_active_at` 是面板访问活动。上游 `admin_user.go` 在查询最后使用时间失败时可能只写日志、返回空值，因此空值不应自动当作长期未使用。自动禁用应排除管理员并在执行前重新读取用户状态和最后使用时间。
- 上游没有发送自定义主题和正文的管理邮件接口。`/admin/settings/send-test-email` 使用写死的测试内容；读取 SMTP 设置只返回密码是否已配置。Helper 用管理 Key 读取上游 SMTP 的主机、端口、账号、发件人与 TLS 开关并在每次发信前重新解析，密码由管理员在 Helper 另行填写、加密保存并与主机和账号绑定，不能凭管理 Key 取得；只有成功读到上游主机和发件人均为空时才整体回退到 Helper 环境变量；读取失败不回退。Helper 对上游配置仅在 `smtp_use_tls=true` 且端口为 465 时使用隐式 TLS，其余均强制 STARTTLS，始终验证证书。
- 智商检测作品画廊通过管理员凭证查找其所属账号已有的普通模型密钥，调用配置绑定的确切分组。每轮生成前重新验证密钥有效性，用量和费用记在所选模型 Key 上。浏览器只接收密钥名称和 ID，原始密钥只用于服务端请求。普通用户的画廊列表和作品详情均以当前 JWT 的可用分组为准。有同题名单时，所有门户身份还要按已保存的配置 ID 筛选，含轮次、预览和作品详情，管理接口不受此筛选影响。固定题检测后端保留原有调用方式与历史摘要，但「智商检测」管理页不再提供固定题自检入口。
- 画廊单条配置的 `prompt` 仅为旧库兼容保留，旧客户端提交该字段会被忽略。独立配置的手动及定时任务启动时读取已保存的同题提示词（不限同题成员）；无同题设置时使用 `DEFAULT_PROMPT`。作品记录的是实际执行的提示词，编辑或清除设置不改历史，同题轮次仍使用本轮快照。
- 管理台按选定分组和普通 API Key 读取 `/v1/models`；模型清单和档位仅供选择，不保证网关实际采用某一档。「测试生成」与正式生成共用单任务槽，只请求一次并消耗所选 Key 的额度，结果仅供管理端预览，不进入公开作品和统计。生成可预览作品后记录与分组、Key ID、模型、接口、档位和超时匹配的通过标记；新建或更改调用设置的配置在未通过测试时不得加入同题对比或周期生成。它不证明换题后一定成功。旧配置未修改时保留原计划。
- 新配置不接受 `reasoning_effort=none`。旧 `none` 在执行和重复检查时等同 `default`，Chat/Responses 都省略思考强度字段；历史作品保留当时的值。若转换后同组有相同模型、Key、接口格式和档位，阻止冲突旧配置及包含它的同题轮次发出手动/定时请求，不删除配置、不自动重试。
- 画廊生成不会转发网关错误正文。读取错误体的唯一例外是非 2xx 的画廊生成响应：仅接受完整、未压缩且不超过 16 KiB 的 JSON 对象，从 `error.{type,code,message}` 或顶层 `code`、`message` 提取脱敏摘要；`error.param` 只用于判断是否拒绝了思考力度，不保存。管理员日志另附 HTTP 状态及合法的 `X-Client-Request-ID`，不向门户返回诊断字段，不跟随重定向或重试。
- 内嵌普通用户通过本人 JWT 读取 `/api/v1/keys`，只能选择自己已有有效密钥绑定的分组，不能借用管理员密钥消费。
- **分组名称有基础名与多语言译文**（`groups.name` 与 `groups.i18n`）。上游前端用界面语言发出每一项请求（`Accept-Language`），嵌入页 URL 也带同一个 `lang`。用户侧接口按该语言返回译文名并清空 `i18n`；管理端接口不翻译，返回基础名和译文表（`dto/group_localize.go`）。Helper 的用户门户（可用模型、价格页的分组、画廊）因此以嵌入页的 `lang` 为界面语言，经 `X-Locale` 传给接口：普通用户的请求带 `Accept-Language`，管理员则在本地按上游 `GroupI18n.Lookup` 的同一规则取名（先完整语言再主语言、不区分大小写、空译文保留基础名）。语言参数只接受单个语言代码，其余一律忽略；译文表不透出。否则配置了译名的分组在 Helper 页面上会显示成基础名，与用户在 sub2api 里看到的名称不一致。
- **可用模型页不使用 `GET /api/v1/channels/available`**（上游原生「可用渠道」，`available_channel_handler.go`）。该接口向用户返回渠道名与描述、每个模型的渠道单价/缓存价/分区间价、分组倍率与高峰规则，等于公开站点自己的定价结构。Helper 不开启该功能（默认关闭，opt-in），不读取也不写入渠道或定价设置，不发推理请求；页面与接口不出现本站价格、倍率、渠道名或 Key。
- `GET /v1/models` 经过网关常规的 API Key 鉴权（`api_key_auth.go`）：订阅分组要求该 Key 的用户持有有效订阅（否则 `SUBSCRIPTION_NOT_FOUND`），标准分组要求余额高于阈值，Key 停用或额度耗尽同样被拒。因此清单用管理员名下的普通 Key 读取；**401/403 是网关当前的答复，不回落旧清单，也不借用其他用户的 Key**；超时、网络或 5xx 可沿用同一 Key 的上次清单并标记 `stale`。该鉴权会刷新 Key 的最后使用时间，订阅分组还可能维护用量窗口，所以不能声称“对上游零写入”。管理端的 `groups/:id/model-allowlist-candidates` 是配置白名单用的候选集（含平台默认模型），不等于网关实际公布的清单，不能用来补数。
- 公开价格库同时提供模型能力：`supported_modalities`/`supported_output_modalities`（缺失时由 `supports_vision`、`supports_audio_input`、`supports_video_input` 说明输入模态，缺失不等于不支持）、`max_input_tokens`、`max_output_tokens`、`mode`。思考档位先取网关自述，否则沿用 LiteLLM `resolve_supported_reasoning_efforts` 的推导（非 Azure 规则）：`reasoning_effort_levels` 显式列表优先；有条目级档位字段时为 `medium`/`high`，加上未显式关闭的 `minimal`/`low` 与显式开启的 `xhigh`/`max`；只有 `supports_reasoning` 的条目不公布档位。无论网关还是公开库提供档位，都剔除 `none`（也不能作为默认标记），不为只列 `none` 的模型补造其他档位。点击某档复制英文枚举值，「复制全部」仍只复制模型名。
- 可用模型页只给当前可见模型展示 USD/百万 Token 的四类单价：已验证的公开参考价整组优先，未读到公开价才使用该模型的管理员补录价，即使首次加载公开库失败也注明来源 `custom`，不把补录标为官方价。两种来源不逐列拼接；补录也不提供模态或思考能力。`catalog_prices=false` 时省略 `price` 和 `price_source`，不泄露价格设置或渠道费率。
- 授权不进缓存：每次请求先以当前 JWT 计算访客可见的 active 分组，只读取或刷新这些分组的清单；清单按分组惰性缓存 5 分钟并与产生它的管理员 Key 绑定，Key 失效、分组停用或重新绑定上游后不再沿用。
- 当前设置更新实现有 `omittedSettingKeys(sentFields)`：省略字段保持原值，因此菜单提交只写 `custom_menu_items`。更旧版本可能是整文档替换，助手不得声称任意旧版安全兼容。
- 菜单列表最多 20 项，ID 最多 32 字符（字母、数字、`-`、`_`），`visibility` 为 `user` 或 `admin`（单值：`user` 项出现在普通用户侧栏和管理员「我的账户」区，`admin` 项只出现在管理员侧栏）。助手只管理 ID 为 `sub2api-helper-<key>` 的已知模块，保留其他菜单。已有项就地更新，保留数组位置、`sort_order`（包括缺省）与未知字段；新增项排在末尾，下线项与重复项删除，不重新编号。只调整上游菜单顺序不会触发写入。每个功能页的显示位置写入对应项的 `visibility`，菜单 ID 不变，确认切换位置时由 Helper 同步菜单。服务端对全部 portal 数据路由按当前会话强制该位置，不只依赖菜单隐藏。上游没有 ETag 条件写入，两个管理员同时修改菜单存在最后写入覆盖的竞争窗口。
- 上游 iframe URL 会自动附带 `token`（用户 JWT）、`user_id`、主题和语言等参数。助手必须通过用户 profile 验证，不能信任 URL 中的用户 ID。立即移除 URL 敏感参数，不在日志、页面外链或 Referer 中传播它们；反向代理也应对查询参数脱敏。
- 上游启用 `session_binding_enabled` 后，服务器代理校验用户 JWT 若改变 IP 或 User-Agent，可能撤销原会话。未配置可信代理转发前应阻止这种校验并给出提示，不能随意信任客户端传来的 X-Forwarded-For。
- 管理员 Key 不应发送给浏览器、用户接口、模型接口或重定向目的地。适配器关闭重定向并去除注入 HTTP 客户端的默认认证头和 Cookie。
- `adm_sc_` 受限 Key 可授予 `accounts.read`、`accounts.status`、`users.read`、`users.balance.read`、`dashboard.read`、`system.read` 等权限。`users.read` 本身不含用户余额。用户禁用、菜单设置、模型定价目前缺少对应细粒度权限，需要旧管理 Key 或 FullAccess 管理 Key。
- 上游可能返回 HTTP 423、`ADMIN_COMPLIANCE_ACK_REQUIRED`。需管理员在 sub2api 自己的界面完成部署与运营确认，助手不代确认。

## 月度奖励与不能重复入账的边界

管理台「排名与奖励」展示近 30 天的用量，不能用于月结。上游 `dashboard/users-ranking` 将 `limit` 强制限制为 50，也没有分页；它按 `actual_cost DESC, tokens DESC, user_id ASC` 排序。月度奖励不能将这个接口称为“完整普通用户排行榜”。

门户排名页读取的是 `dashboard/user-breakdown`（`limit` 上限 200，含输入、输出、缓存 token 拆分）：取规则时区的本自然月至今数据，日界使用同一时区；Helper 仅保留符合当前 `ranking_admins` 开关的启用用户（默认包括管理员）。普通访客看到的行不含用户 ID 或角色，掩码避免与整个目录中的完整邮箱或用户名重合；管理员查看本人行时仍有 `is_me=true`。榜单按与结算相同的顺序（`actual_cost DESC, total_tokens DESC, user_id ASC`）在服务端固定名次，浏览器只能改变展示的排序。行内奖励是按当前名次与规则金额给出的预计值（零消费行与金额为零的名次没有奖励；金额按规则原值显示，至少两位、最多六位小数，不做四舍五入），响应中的 `settlement_at`（月末 23:59:59）只是统计截止时间，不是保证到账的时刻。上游结果达到 200 行时接口返回 `truncated=true`（按过滤前的上游行数判断），页面改为提示“已列出 N 位用户，榜单可能不完整”，即使截断出的行里没有可评奖用户也照常提示。上游只按 `actual_cost DESC` 截断、没有并列次序，因此被截断时与末行费用相同的行名次无法确定：接口对这些行返回 `tentative=true` 且不给奖励，页面不显示名次徽章，奖励一栏显示“暂定”。`user_id` 为 0 的无归属用量行（上游 `COALESCE(ul.user_id, 0)`）是合法数据，由资格过滤丢弃。该榜单只用于展示，不用于入账。

月结不使用展示榜单。`monthly_usage.py` 以规则时区查询 `GET /api/v1/admin/dashboard/users-trend`（`granularity=month`，`limit` 指不同用户数，给已删除用户留余量，满额扩大后重查），按 ID 合并数据库时区产生的相邻月份分桶。先用同期间全站 `GET /api/v1/admin/usage/stats?nocache=true` 对账请求数、总 Token 和实际费用，再按完整用户目录筛选启用、正消费且符合 `ranking_admins` 的用户。预览与执行可复用 30 秒内已核对的统计，但不缓存资格；仅复查实际得主。目录、时间窗口或总量有误不冻结；上游 429 遵循 `Retry-After`，无有效值按 60 秒冷却，不重试余额写入。新结算冻结名单、金额和管理员参与开关，7 天内由本人领取，复查资格后才入账。已冻结的快照仍按原记录执行。

登记过指纹测试组的站点，使用同期间 `GET /api/v1/admin/dashboard/groups?user_id=…` 按测试 Key 所属管理员核对各组，排除登记的组后再排序。本月榜也先按全量计算，再取 200 行；`user-breakdown` 此时仅补充能核对的分项 Token。上游趋势和分组接口末日固定加 24 小时，夏令时变化的末日另按 `GET /api/v1/admin/usage` 自然日精确分页校正，仅该特殊日最多读取 10,000 条，超出上限或无法完整核对时不结算。无夏令时的时区（如 Asia/Shanghai）没有这一明细上限。

奖励使用 `operation:add`，不读取旧余额后使用 `set`，避免覆盖同时发生的真实计费扣款。`balance` 是增加额，`notes` 在首次入账前与名单和金额一起冻结；缺少备注的旧快照沿用旧的固定奖励标识，不重算备注；同一奖励的 payload、用户、金额和幂等 Key 必须保持不变。管理员加余额可能触发上游的 `admin_recharge_rebate_enabled` 邀请返利设置；当前接口没有单次禁止返利的参数。

**上游 Idempotency-Key 不能单独保证跨崩溃永不重复入账。** 默认写入幂等记录只保留 24 小时（可由上游配置改变），且余额原子增加与幂等成功记录是不同事务。余额增加后，获取用户、生成流水、保存幂等响应等步骤仍可能失败或进程崩溃。过期记录可以被重新执行，某些失败状态也允许再次执行；轮换管理身份或受限 Key 权限还可能改变请求指纹。旧 Key 对应 `admin:<id>`，受限 Key 对应 `admin-key:<keyid>:<policyhash>`。

因此自动发奖必须先在助手持久化不可变月结快照及每笔唯一意图，再发送**一次**入账请求，成功后记录结果。超时、网络异常、非成功响应或助手在请求前后崩溃导致结果不明时，不得因为同一个幂等 Key 而自动重试；应保留“待人工核对”状态。上游余额流水 notes 的出现可辅助证明已发奖，但流水缺失不能证明未入账，因为上游记录流水失败可能被忽略。成功/不明奖励的永久本地台账不能随规则删除、修改奖励金额或重启而清除。适配器不实施任何自动重试。

月奖预览与执行需要 `users.read`、`dashboard.read` 和 `usage.read`，增加余额需要 `users.balance.write`。即使权限允许，助手也应保持冻结资格、正金额和完整榜单快照检查。只有余额接口的成功状态并不授予读取用户余额/资料的额外权限。

旧版 Helper 不认识运营流水菜单及显示位置；更早的版本也不认识 `ranking_admins` 或成本付款字段。回滚前须停机并保留含新流水、订单关联、更正历史和密钥的当前卷，在另一卷恢复升级前的配套备份供旧镜像使用。恢复不会撤销上游操作，重开自动化前先核对期间的发奖及发送记录。详见[部署与回滚](deployment.md#升级与回滚)。

## 上游更新检查

接口实现集中在 `helper/upstream.py`。`tests/test_upstream.py` 使用与上游相同的响应包络验证分页、状态修改、日期参数、认证隔离、异常脱敏和重定向隔离。

上游源代码中的检查点：

- `backend/internal/server/routes/admin.go`、`routes/user.go`
- `backend/internal/server/middleware/admin_auth.go`、`jwt_auth.go`、`session_binding.go`
- `backend/internal/handler/admin/account_handler.go`、`user_handler.go`、`setting_handler_update.go`、`setting_handler_email.go`
- `backend/internal/domain/group_i18n.go`、`backend/internal/handler/dto/group_localize.go`（分组名称的多语言取法）、`frontend/src/api/client.ts`（`Accept-Language` 的来源）
- `backend/internal/handler/gateway_handler.go`（`/v1/models` 的清单与包络）、`backend/internal/server/middleware/api_key_auth.go`、`backend/internal/handler/available_channel_handler.go`（仅用于确认不使用）
- `frontend/src/components/layout/AppSidebar.vue`、`frontend/src/views/user/CustomPageView.vue`（菜单 `visibility` 的呈现与 iframe 的 `allow` 属性）
- `backend/internal/handler/dto/settings.go`、`types.go`
- `backend/internal/pkg/usagestats/usage_log_types.go`
- `frontend/src/utils/embedded-url.ts`

持续集成应定期读取上游 main/release，比较以上路径和字段；发现变更时要求人工审阅并运行本地测试。部署前还应使用测试实例执行只读能力检查；修改账号、禁用用户、更新菜单的真实联调必须在授权的测试对象上进行。静态路径匹配只能发现部分变化，不能证明业务语义兼容。


## 正式版本基线

最初审阅的 main 提交为 `15871f904056f548dd874a1d069ffc6cdf777b78`。与官方 `v0.2.22` 标签作完整树比较后，只有 `backend/cmd/server/VERSION` 不同，其他 26 项受检查文件及 UI 源保持一致，因此已将基线固定到官方 tag。该 tag 中嵌入的 VERSION 为 `0.2.21`；正式 Release 的 tag 才是 Helper 跟版的版本权威，不能仅凭上游源码内版本文本判定发布号。新的发布流程见 [自动跟版与发布](releases.md)。
