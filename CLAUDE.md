# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概述

sub2api-helper 是为 [Wei-Shaw/sub2api](https://github.com/Wei-Shaw/sub2api)（LLM API 网关）提供的 FastAPI 边车服务：账号定时调度（跨午夜时间窗切换 `schedulable`）、用户邮件维护、自动化规则（闲置提醒、月度余额奖励）、同步到 sub2api 自定义菜单的功能页（智商检测画廊、模型用量与费用统计、用户用量排名、可用模型、运营流水），以及可选的原生列表行按钮试点。Helper 的页面、资源与 API 全部挂载在 `/_helper/`。版本号（helper/VERSION）与上游正式 Release 保持一致，不独立递增。

## 常用命令

```sh
# 测试环境（Python 3.12）
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 全部单元测试（CI 同款，从仓库根目录运行）
.venv/bin/python -m unittest discover -s tests -v

# 单个测试
.venv/bin/python -m unittest discover -s tests -p 'test_engine.py' -k test_overnight_boundaries_and_opening_weekday

# 本地起服务（单 worker；关闭 access log 避免记录自定义菜单 URL 中的 JWT）
HELPER_DB_PATH="$(mktemp -d)/helper.db" .venv/bin/uvicorn helper.app:create_app --factory --host 127.0.0.1 --port 8080 --no-access-log --no-proxy-headers

# 共享样式：改动 ui/ 或静态页面类名后重新生成并提交 helper/static/style.css（CI 用 git diff 校验已提交）
npm --prefix ui ci && npm --prefix ui run build

# 静态 JS 语法检查（项目无通用 linter，CI 仅对静态脚本跑 node --check，工作流用 actionlint）
for script in helper/static/*.js; do node --check "$script" || exit 1; done

# GitHub Pages 演示站（复用生产前端 + site/demo-adapter.js 纯内存示例数据，无后端）
node site/build.mjs
python3 -m http.server 8090 --directory _site

# 版本一致性检查（VERSION / compose.yaml / README.md / ui/package*.json）
python scripts/version.py --check

# 容器与入口隔离冒烟（需先 docker build；ingress 冒烟使用真实 Nginx 与假上游）
docker build -t sub2api-helper:test .
python3 tests/container_smoke.py sub2api-helper:test
python3 tests/ingress_smoke.py sub2api-helper:test
```

浏览器回归（`tests/native_ui`、`benchmark_ui`、`gallery_ui`、`gallery_admin`、`console_ui`、`operations_view`，各自 `node tests/<套件>/test.cjs`）需要 Chromium 与 `playwright-core`，可配置 `HELPER_CHROMIUM_PATH`、`HELPER_PLAYWRIGHT_PATH`、`HELPER_PYTHON_PATH`，步骤见 `tests/native_ui/README.md`。单元测试全部离线：`tests/mock_upstream.py` 提供假上游，无真实 Key、无付费模型调用。

## 架构

### 应用组装与调度引擎（`helper/app.py`、`helper/engine.py`、`helper/automation.py`）

单进程、单 worker（`uvicorn` `workers=1`，`python -m helper`）：SQLite（WAL、`synchronous=FULL`）与后台任务都不支持多实例。`lifespan` 启动三个后台循环：`engine.run()`（约每 30 秒在 `_tick_lock` 下核对调度与规则，API 写操作与引擎 tick 共享该锁串行化）、`compatibility_loop()`（每 6 小时对照 `docs/upstream-baseline.json` 探测上游接口并存入 `settings`）、`gallery.run()`（画廊定时生成，tick 默认 15 秒）。核心协作对象：`Store`（`objects`/`settings`/`audit`/`ledger` 四张 SQLite 表，`helper/store.py`）、`CredentialVault`（管理 Key 与 SMTP 密码分别以 Fernet 加密落盘，主密钥在数据库旁 `<db_path>.key`，权限 `0600`，丢失不可恢复，`helper/credentials.py`）、`Upstream`（上游 API 唯一适配器）、`Engine` + `AutomationEngine`、`Gallery`。

调度与三类自动化规则：
- **启停时段（`_schedules`）**：仅按 `in_window()` 比对并切换上游账号 `schedulable`（一致则跳过写入，不碰账号 `status` 或凭据；跨午夜窗口归属开始日，如周五 23:00–周六 09:00 属周五）；冲突计划 fail-closed，显式保存“全天运行”会开启调度并清理该账号由行按钮创建的计划。
- **闲置提醒（`_rules`）**：通过 `store.ledger` 追踪状态，仅处理 `status=active`、`role=user` 且 `last_used_at` 明确的用户；SMTP 结果不确定（如 `DATA` 之后连接中断）记为待人工核对，绝不自动重发或禁用；发信前与可选禁用前均重新回读上游用户状态。发信前按「sub2api 的 SMTP 设置 + Helper 加密保存的密码」实时解析配置：主机、端口、账号、发件人、TLS 每次从上游读取，只有密码由管理员在 Helper 管理台「用户运营 → 邮件服务」填写一次，加密保存并与主机和账号绑定；上游设置读取失败视为未配置，不回退环境变量；上游未配置（或旧版上游没有这些字段）时才整体回退到 Helper 环境变量；始终校验证书并要求 TLS（`smtp_use_tls=true` 且 465 端口走隐式 TLS，其余强制 STARTTLS）。解析失败属于确定未发送：规则级预检不写用户台账，发信时失败记为 `mail_failed` 并退避 15 分钟，绝不进入待核对。管理台「用户维护」的「测试提醒」与规则行的「测试邮件」打开同一对话框：按已保存的规则（与引擎同一个 `reminder_mail`）渲染并可发送一封真实邮件；`reminder-preview` 只预览，`reminder-test` 发送时校验预览令牌。两者都不读写 `rule:` 台账、不改用户状态。成功后用邮件历史与标记标黄，不写旧 `reminder-test:` 台账。
- **定时指纹验证**：`fingerprints.py` 在账号「定时」中独立启用，使用 `fingerprint_resources.py` 的单账号专属组、管理员专用普通 Key 和固定版 `fingerprint_cli.py`。请求模型取原站 `GET /api/v1/admin/accounts/:id/models`，仅允许指纹库收录的同名 ID。旧跨模型配置暂停，重选保存后才能继续。首次准备资源和启用定时需明确确认；已有资源时点击「立即验证」直接执行单次试测，无额外付费确认。试测不改调度，结果保存当次请求模型。测试资源按绑定与 ID 从业务候选中排除。锁外执行 CLI；仅当每轮三次请求均归属目标账号且有有效报告时，模型不符或置信度严格低于账号 `threshold`（1–100 的整数百分比）算异常。定时 `strategy` 默认悲观 `pessimistic`、95%，一次异常即隔离；乐观 `optimistic` 合并两种异常，前两次各从完成起 10 分钟后复测，连续三次才隔离。一项定时任务最多计一次，双轮不重复计数。待复测次数 `streak` 与 `next_at` 同步持久化，预约执行时消费；通过、无效、跳过、重设、停用、恢复和解隔离均清零。手动试测不影响计数和时间，不安排复测。隔离先落盘再关闭 `schedulable`，所有 Helper 开启路径必须尊重隔离，停测不解停。未归属或无置信度只提示，不得自动重放。未调度时顺延，`last_skip` 与 `last` 分开；失败报告只提取白名单诊断，非零退出绝不采信评分。`fingerprint_alerts.py` 将告警和新隔离同事务保存，停调度回读后锁外逐封通知全部启用管理员；不确定绝不重放，不因投递失败解停。管理台「智商检测」的 `#fingerprints` 区块经 `fingerprint_admin.py` 只管理已有计划，恢复复核专属资源，解除按时段处理。新建、改参数、试测必须在原站账号弹窗用原生管理员身份操作；同源片段只定位，不触发写入或试测。
- **邮件模板与记录**：内置模板 ID 不变，按站点覆盖和恢复默认，不影响已保存的提醒规则。发送成功后留存实际主题和正文的加密快照（指纹告警 `fingerprint_alert` 独立筛选，不写用户标记、计数或色调），仅同站管理员可按记录读取或删除；删除历史不动标记、发送次数、台账和审计。列表、摘要、审计及错误不含正文。旧记录不反推，归档失败绝不重发。
- **行标色与余额标色**：用户行颜色只由服务端给出色调名（gray/yellow/green/red/blue），样式表持有颜色，浏览器不能指定。闲置提醒与测试提醒恒为黄；手动邮件由 `template_id` 经 `email_templates.resolve_template` 取模板颜色（内置「长期未使用提醒」默认黄、「服务维护通知」默认灰，自定义模板默认灰），自定义内容不上色也不擦除原有颜色（`mail_user_tones` 表，随清除标记一并删除）。`balance_below_usage` 规则（同时只允许一条启用，仅普通启用用户，只标注不写上游）约每 5 分钟完整分页读取用户，分批取原站 `dashboard/users-usage` 的 `today_actual_cost`（钱包＋订阅，含纯订阅），正的今日总消耗严格大于当前钱包余额才命中。不用前 200 名榜单，不再按钱包过滤。按无凭据 `settings/public` 的 `server_timezone` 切日；旧规则时区只为兼容保留。整轮成功才保存 `settings["user_flags"]`，不展示旧钱包快照。读取时要求规则启用、同站点、原站同一天、未满 15 分钟，并用普通启用用户当前余额复核，颜色取自当前规则。余额标记优先于邮件色；余额恢复时应露出原邮件色。清除余额标记仅忽略本次连续命中，不影响发信历史、台账或邮件标记。原生用户列表在充值后及时复核，前台定时批量更新，不读 DOM 中的金额，不拦截上游请求。此规则与模型价格统计的按余额计费筛选无关。
- **月度奖励（`AutomationEngine`）**：依赖 `store.ledger` 保证幂等。`monthly_rewards` 按规则时区结算上个完整自然月，用 `dashboard/users-trend` 完整汇总并以全站 `usage/stats` 核对，按 `actual_cost` 排名前三（见 `helper/monthly_usage.py`；不逐用户查用量，不以 200 人展示榜代替结算。检测组按所属管理员查 `dashboard/groups`，排除后再排榜）（候选是启用中的普通用户，`Modules.ranking_admins` 开启时——默认——还包括启用中的管理员，该开关取值随名单一起冻结进快照，领奖前按冻结值复查）。开启 `economical_enabled`（新建规则默认开启，存量未含此字段的旧规则默认关闭不扩大支出）且第 3 名金额 > 0 时，另按精确 `Decimal` 交叉相乘评选月用量 `total_tokens >= 1,000,000,000` 且 `actual_cost > 0` 单价最低的「最省用户」，奖金同第 3 名、使用独立幂等键；若与前三名重合则保留双冠荣誉并绑定同一 `choice_group`，由用户在领奖遮罩中**二选一**（先落盘 `pending` 并同事务将互斥项置 `forfeited`，绝不双发）。新月度结算冻结 `unclaimed` 快照与 `claim_expires_at = settled_at + 7天`，**结算时不直接入账**，由获奖用户在 7 天内经 `POST /_helper/api/portal/ranking/claim`（或原生注入 `POST /_helper/api/native/rewards/claim`）点击领取后才调用 `add_balance`（先写 `pending`，结果不确定置 `needs_review` 绝不重放）；超时由引擎 tick 与读写入口转为 `expired`。旧版已冻结的 `done/pending/needs_review` 快照保持不变，绝不重发或误判过期。已移除的「订阅到期倍率调整」规则类型：存量行保留在数据库中但完全惰性——调度器跳过、列表隐藏、所有操作返回 404，引擎不再执行或恢复它写入过的倍率，需要管理员在 sub2api 人工核对历史倍率。

三种鉴权路径，session 均为内存态：
- 管理端 `/_helper/api/admin/*`：`HELPER_ADMIN_TOKEN` 或绑定后的管理 Key 换取会话 token。
- 原生行按钮 `/_helper/api/*`（native_api.py）：浏览器中已登录的 sub2api 管理员 JWT；要求上游 `session_binding_enabled` 明确为 `false`，且逐次向上游重新验证身份。
- 用户门户 `/_helper/api/portal/*`（自定义菜单内嵌页）：sub2api 用户 JWT 换会话。普通用户看到去标识化榜单：邮箱或用户名掩码（本地部分保留首 2 个字符，不足 3 个字符时保留首 1 个，域名保留；掩码会等于原文时退回 `***`；既无邮箱也无用户名时为“用户 #N”），仅本人有 `is_me` 标记，响应不含 `user_id`、`email`、`username` 和完整地址；这是去标识化而非匿名；管理员看到完整邮箱；榜单上不显示也不返回任何能认出管理员的标记，管理员行与其他行完全相同，仅在顶层返回 `ranking_admins` 布尔值用于工具栏内提示参赛规则；掩码不得等于整个用户目录（含未列出的用户）中任何地址或用户名；榜单窗口为规则时区的本自然月，按结算排序给出 `rank`、单价 `unit_price` 与预计奖励 `reward`，并在截断 200 人时补查 `sort_by=total_tokens` 核实最省用户（仍可能遗漏时标 `tentative`）；排名页（`feature.js`）复刻上游 `UserTokenRanking.vue` 的用量表并追加「单价 (/1M)」「预计奖励」、可折叠「评奖规则与奖项说明」、顶部「🍽️ 本月干饭风云榜」（金银铜皇冠 + 拼单省钱王及个人 1B 进度）及 7 天全屏领奖遮罩，页内排序只改变显示顺序，名次和奖励始终取自接口。响应另附只读的奖项摘要 `rewards`、最省摘要 `economical` 及仅限本人的 `my_claims`。

### `/redeem` 余额自助兑换订阅与可关闭活动条幅（`helper/subscription_exchange.py`、`helper/group_campaigns.py`、`helper/static/native.js`）

- 活动条幅通知 `_notice` 携带不可变 `id`，`native.js` 在条幅右侧挂载关闭按钮，按当前登录账号单向短哈希隔离记录关闭签名（不存 JWT 原文），点击即收起本轮在播活动并释放 `--helper-campaign-height` 顶部偏移，新活动上线自动显示。
- 余额兑换订阅由管理员在「账号与分组 → 余额兑换订阅」按绑定站点配置总开关（默认关闭）与套餐（仅限 `active` 订阅分组、`validity_days`、`price`）。开启原生注入且存在可用套餐时，`native.js` 在 `/redeem` 原生提交按钮下方注入同风格同大小的「使用余额兑换订阅」按钮。服务端经 `GET /offers`（核验 `run_mode == "standard"`，仅上架的启用订阅套餐可购，含专属订阅组；不以按量分组的 `allowed_groups` 限制新购）→ `POST /quote`（5 分钟一次性报价令牌，绑定站点、用户、套餐条款与原订阅状态）→ `POST /redeem`（每用户锁 + 令牌幂等防重放 + 锁内复核价格/订阅/余额）串行执行：先持久化订单意图，再原子 `subtract_balance`（`5xx`/超时均置 `needs_review` 绝不重试），同组已有活跃订阅时须 `confirm_reset === true` 才 `revoke_subscription` 重置（同时期同组仅存一个订阅，清零额度、有效期从今日重算，严禁自助操作 `suspended` 订阅），最后用服务端独立随机并持久化的唯一 `redeem_code` 调用 `create_and_redeem_subscription` 发放。异常中断订单在管理台核对，支持复用原码补发或恢复原订阅（绝不自动调 `operation: "add"` 退款以防邀请返利滥用），`deduct_uncertain` 补发须管理员显式 `confirm_deducted: true`。

价格页（`/portal/models`）与管理台（`/admin/analytics/models`）共用 `PriceComparison`。只列启用的公开、非专属按量分组，并且只比较指定分组中上游实际记为余额扣费（`billing_type=0`）的记录；普通用户用本人 JWT 核验可见分组，无需绑定 Key。门户同一分组的管理员与成员共用全站用量、近 30 天回本估算和完整的订阅成本分摊，计算过程须代入实际数字；旧 `public_meter`、`public_details` 不再限制展示。成本编辑仍须管理权限。回本月费还要加上近 30 天服务器、网络、电费、运维、手续费已付流水的原价合计除以全站启用公开按量组数（含未设基础费和零用量组）；分母不是访客可见组数，不得用管理目录扩大授权。本站折算人民币 = `actual_cost` ÷ 每元额度；参考人民币 = Σ（各类 Token × 对应 USD 单价 / 百万）× 每美元人民币。折算基准由管理员在「站点经营 → 成本与定价」维护，默认不预填。缺基准、用量不完整、缺价或订阅/混合口径时不下贵便宜结论。SHA-256 校验的公开价格优先，管理员补录只作参考、分开汇总。旧预算成本项保留，但不扣减价差，不当作现金；旧 `summary.net` 固定 `null`，`cost`、`account_cost` 不参与人民币价差计算。补录模型下拉来自 `GET /_helper/api/admin/pricing-models`，不构成 `PUT pricing-settings` 的校验。

用户门户里的分组名称跟随访客的界面语言，与 sub2api 自己显示的一致：嵌入页 URL 的 `lang`（上游按其界面语言构造）由 `feature.js` 经 `X-Locale` 传给接口，`named_groups()` 对普通用户给上游带 `Accept-Language`，对管理员则用 `upstream.localized_group_name()` 按上游 `GroupI18n.Lookup` 的同一规则从 `i18n` 取名；只接受单个语言代码，译文表不透出。

菜单同步（app.py `sync_menu_modules`）只管理 ID 为 `sub2api-helper-<key>` 的 custom_menu_items 项，保留其他菜单，写后回读确认；已有项在原位置就地更新（保留数组位置、`sort_order` 与未知字段，不打乱操作者在 sub2api 中排好的顺序），新启用的页面追加到末尾，下线的项删除且不重新编号，只有 Helper 自有字段与上游不一致时才写入。每个功能页可独立选择显示在**用户端**还是**管理员端**（`Modules.visibility`，写入菜单项的 `visibility`；上游是单值，用户端项目同时出现在管理员「我的账户」区）。`module_access(module, identity)` 是全部 portal 数据路由（含画廊作品详情与旧路由别名）的唯一闸门：未启用 404，管理员端页面对已登录普通用户 403，切换对现有会话的下一次请求立即生效。`PUT /modules` 对原有三个开关保持整体替换（`{}` 即全部下线），请求未提交的 `catalog`、`catalog_prices`、`ranking_admins`、`operations`、`guide`、`visibility` 保持原值，旧控制台不会重置它们；`ranking_admins` 不是模块开关，改动它不写上游菜单。

「使用前必读」的公开授权 `guide_public` 默认关闭，不是新的菜单项。管理端 `PUT /modules` 只传 `{"guide_public": true/false}` 时仅切换本站公开许可，开启时须带 `GET /guide` 的 ETag 作为 `If-Match`，撤销不依赖版本，不重置其他开关、不同步菜单；普通写入不携带这一字段，下线或移到管理员端会撤销许可，移回不恢复。只有指南已启用、在用户端且本站明确授权时才允许 `GET /_helper/guide`、`GET /_helper/api/public/guide` 及当前文档引用的自定义图片；否则 404。公开读者不走门户会话、不访问上游、无 JWT 或个人快捷入口；管理端编辑 ETag 包含公开状态，防止旧草稿意外发布。独立 HTML 在 `helper/public-guide.html`，不能放到直接可读的静态目录。

### 运营流水（人民币现金，不是用量或利润估算）

`operations` 默认关闭、显示位置默认管理员端；Helper 管理台可以在未发布菜单时记账。`operations_api.py` 的门户接口始终只读，即使访客是管理员也返回同一白名单：日期、方向、分类、人民币金额、白名单内的支付方式与本地图标；不返回付款人（包括掩码）或支付方式自由文本。官方订阅可额外显示白名单内的公开平台；只有「官方订阅」支出原币为 USD 且该笔保存了有效美元分时，才返回 `original_usd_amount`（两位小数字符串），不从人民币或当前汇率反推，不公开管理端的原币字段或汇率。该字段不参与人民币合计。定期分录另向门户加 `planned: true`，展示「按计划登记，未核实扣款」；公开当前 `note`（含历史流水及成本项自动写入的名称）和已知的站点交易时分 `paid_time`，未知时分不伪造。独立的付款人、来源、凭证、订单及修订字段不公开。`operations.py` 复用 Store 的 SQLite 连接与锁，用独立的 `cashbook_*` 表按绑定的上游实例保存整数分；幂等新增，带版本及原因更正/作废，原值和新值同事务留存。手工流水接受 CNY/USD 原币金额，美元按记账时的汇率折算人民币分并保留快照；兑换额度或未付款预算不进入现金流水。`cost_items.py` 在同一个事务里保存成本和已付款支出，用稳定 ID 关联；日成本必须有付款日期，旧额度成本须先确认真实原币与日期。`bill_import.py` 只提供管理台预览/确认，点单助手导出按已完成商品行的单价 × 数量合计为订单实收；重复交易、跨来源疑似重复和未完成状态不能自动累加，不将原文件或交易对手资料存入账本。

成本项只在运营流水管理。月费、年费都可显式开启定期记账；年费选择月日、按年份认领，一年内改日、作废或重启不得重记，2 月 29 日在平年取 2 月 28 日，年费不按月分摊。按站点时区从下一个记账日开始，一次性付款与每期定期支出不能共用一个流水键。引擎重复 tick、重启或一期被作废均不能重复记账；修改未来月费不得改写以前分录。记账不代表支付平台确认扣款。分类使用预设或站点内自定义的公开类名，不能用成本名称或备注推断门户分类。

管理员点「同步订单」才会访问上游；普通查看只读本地。仅核实 CNY 的余额订单按 `paid_at` 的站点当地日期计入实收，使用 `pay_amount` 而非 `amount`。v0.2.24 列表可能把未知币种回退为 CNY，多币种渠道即使显示 CNY 也需人工核对。分页或同步失败保留上次完整结果；退款状态与 `refund_amount` 不是人民币退款凭证。按年/月的汇总覆盖整段期间，不受明细分页影响；无论所选月份，`annual_summary` 都按同一站点、所选自然年的有效已记账收入减支出，绝非会计利润；净现金流为收入减支出，桑基图的资金缺口或盈余只是两端之差。

### 可用模型页（纯展示）

`catalog` 模块（`/_helper/features/catalog`，`GET /_helper/api/portal/catalog`，`helper/model_catalog.py`）回答“每个分组能用哪些模型”并让用户一键复制模型名。它**不启用、不读取上游原生「可用渠道」**（`GET /api/v1/channels/available` 会向用户返回渠道名、各模型渠道价、分组倍率与高峰规则，会冲击站点自己的定价策略），也不读写任何渠道或定价配置、不发推理请求。

- **模型名**：用该分组下**管理员名下的普通 API Key**（复用 `Upstream._benchmark_keys()`，经 `admin_model_keys()`，浏览器只拿 Key 名称与 ID）调用网关 `GET /v1/models`，即该分组客户端实际看到的清单（账号映射、分组白名单、平台默认值已应用）。`/v1/models` 走网关常规 Key 鉴权：订阅分组要求该 Key 的用户持有有效订阅，标准分组要求余额高于阈值。被 401/403 拒绝不回落旧清单；瞬时故障可沿用同一 Key 的上次清单并标 `stale`。鉴权可能刷新 Key 的最后使用时间或维护订阅窗口，文档不得承诺“上游零写入”。
- **缓存**：按分组惰性缓存 5 分钟；失败或拒绝 60 秒内不重试；管理员 Key 列表 60 秒；每组单飞、最多 4 个并发、单次 8 秒超时；条目绑定产生它的 Key，Key 失效或重新绑定上游（`clear()`）即丢弃。**授权不缓存**：每次请求先按当前访客算出可见分组（普通用户取 `/api/v1/groups/available` 的 active 分组，管理员取全部分组中的 active 分组），只读取或刷新这些分组。
- **模态、思考强度、上下文、参考价**：能力取最近匹配的公开目录项，缺失不按模型名猜测。思考档位优先取网关自述（Grok `reasoningEfforts`、Codex `supported_reasoning_levels`），否则按公开库的 LiteLLM 非 Azure 规则推导；不展示 `none`，点击其余档位复制原始英文值。参考价按 `PriceCatalog.lookup()` 匹配；无公开价（含目录不可用）时才采用整组管理员补录价，标注来源，不使用 `actual_cost` 或倍率。关闭展示后响应省略 `price` 和 `price_source`。
- **今日性能**：quick/full 两种目录只读同站、同绑定、同一站点自然日最后完成的管理端性能快照，按授权清单精确同名投影。不得为目录发起或等待用量扫描。只在可见行按需加载本地 Chart.js。目录只展示与文字等高的主题色行内柱图；悬停、触控或键盘显示小时、指标、中位数和 P95，不在图前显示读数或下拉明细。管理台仍使用上游双折线样式。
- **分组三态**：`ok`、`empty`（网关返回空清单）、`unavailable`（没有可用的管理员 Key 或被网关拒绝）；`note`（原因）只发给管理员。**上线前提**：要展示的分组需有一个启用的管理员普通 Key，订阅分组还需管理员自己持有有效订阅。
- **复制**：上游 iframe 没有 `allow="clipboard-write"`，`navigator.clipboard` 不可用或被拒时回退到隐藏 textarea + `execCommand('copy')`，再失败则选中模型名并提示手动复制。

### 入口隔离与原生 UI 试点

默认部署不代理原站：nginx（deploy/nginx/sub2api-helper.conf）只把 `/_helper/` 交给 Helper，sub2api 的页面、管理 API、模型网关、SSE、WebSocket 全部直达原服务，Helper 停机不影响原站。原生行按钮需要两个开关同时开启：Helper 端 `HELPER_NATIVE_UI=true` 与 nginx 端 `set $helper_injection_enabled 1;`。

native_proxy.py 只代理“SPA 文档导航 GET”：`is_document_request` 要求 GET、Accept 含 text/html 或 xhtml、Sec-Fetch-Dest 为 document/iframe（或缺失）、且路径不属于 API/网关/静态资源根（NON_DOCUMENT_ROOTS）。非文档流量根本不会到达 Helper——nginx 直接送 sub2api；已进入文档路径的请求若返回内容不是可识别的 SPA shell（含 `id="app"` 挂载点与 `/assets/` 模块脚本），原样返回、不做注入。确认是 shell 后才复用上游 CSP nonce 注入 `/_helper/native.css` 与 `/_helper/native.js`；只有试点文档路径上的 404/502/503/504 由 nginx `error_page` 回退原站。nginx 的路由排除 map 与 native_proxy 的排除清单需同步维护（对照上游 gateway.go，见 docs/upstream-compatibility.md）。`HELPER_LEGACY_ROUTES=true` 仅用于旧独立域名迁移，临时暴露旧 `/api/*` 与 `/features/*` 别名。原生「定时」「邮件」面板只包含自身操作，不再内嵌管理台；`/_helper/console` 路由保留但没有界面入口（仅测试夹具使用）。

账号列表的闹钟与紫色指纹分别表示启停时段和定时验证已启用，允许并存，不表示当前 `schedulable`；隔离优先显示红色警示。`GET /_helper/api/accounts/schedule-summaries` 每次验证管理员身份，只按批查询当前可访问账号的窄摘要，无写入、无逐行上游请求。闹钟紧跟能唯一确认的原站同步按钮；无同步按钮的 OAuth 行将指纹放在账号名旁，名称无法可靠定位时放在 Helper「定时」按钮旁，行 ID 不明确时不展示标识。蓝色心跳独立表示原站已启用定时测试，排在指纹后；原生管理员浏览器只对进入视口的可靠账号 ID，用本人 JWT 串行限速直读同源 `GET /api/v1/admin/accounts/:id/scheduled-test-plans`，不拦截原站流量、不读取测试结果、不触发测试或写入。原站停调时只说明原因并跳过，不为检测恢复账号或补跑。原生「检查测试资源」只读，修复须独立预览确认，仅能处理登记的本人专用 Key；补建只允许明确已删除且原专属组空、本人已有权限，结果不明不得重放或按名称接管。

分组接入指南不改官方主站：管理员在 `/admin/groups` 分组行按客户端、系统、命令或文件块编辑，用户在 `/keys` 原「使用密钥」弹窗的教程区域查看。按分组补充或替换，未配置、鉴权失败或弹窗不匹配时保留官方内容；不读取弹窗里的密钥或代码块。查看时只接受密钥 ID，每次用本人 JWT 验证归属和当前分组；不能直接凭浏览器传来的组 ID 读取指南，也不能为此放宽管理员接口。正文不要写入日志，不执行其中的命令或 HTML。成员实际打开指南时，浏览器仅对有密钥变量的代码用本人 JWT 直读同源 `/api/v1/keys/:id`，核实 ID、归属与分组后在当前弹窗展开；预览、存储、日志和 Helper 响应均不含此密钥。`guide`「使用前必读」是独立门户菜单，不依赖注入。两处共用图文步骤；自定义图片受对应文档的鉴权和引用范围约束，禁止仅凭图片 ID 读取。

### 上游契约与安全边界（`helper/upstream.py`、`helper/schemas.py`）

Upstream 集中适配 sub2api 的管理与用户 API（含分页读取与菜单读写），便于对照 `docs/upstream-baseline.json` 审阅；模型调用由 `benchmark.py` 与 `gallery_generation.py` 直接发起，SPA 文档代理由 `native_proxy.py` 处理。管理请求用 `x-api-key`，用户请求用 `Authorization: Bearer <JWT>`。管理 Key 绝不附加到用户或模型网关请求；模型调用（benchmark、画廊）一律使用所选分组已有的普通 API Key，由服务端解析，浏览器只接收 Key 名称与 ID。输入模型（`schemas.py` `Input`）统一设置 `extra="forbid"`；对外错误与 Pydantic 校验响应不得回显原始输入、上游 URL、响应体或凭据（`app.py` 定制了 `validation_error` 处理）。唯一例外是画廊生成的失败诊断：网关返回非 2xx 时读取至多 16 KiB 错误体，只从两种已核实的 JSON 包络提取标量 type/code/message，脱敏后合计不超过 300 字符，与 HTTP 状态、网关返回的 X-Client-Request-ID 一起以版本化 JSON 存入 `gallery_runs.diagnostic`，仅经管理接口返回，绝不进入对外错误响应或门户投影。

### 画廊与智商检测

- `benchmark.py`：固定 5 题文字题的确定性冒烟（“固定题自检”），走 `/v1/chat/completions` 或 `/v1/responses`。
- `gallery.py`：模型配置（分组 + 模型 + 该分组的管理员普通 Key + 接口格式 + 思考强度 + 间隔，默认 30 分钟；没有单独的创作提示词）持久化在 SQLite 中，同一分组可保存多条配置，以 `config_id` 标识并各自保留作品与统计；`group_id` 不可变，决定可用 Key 与门户访问权限，不能用 `config_id` 代替分组授权。有同题名单时门户还须按已勾选 `config_id` 过滤所有展示和读取路径，含管理员门户、预览、统计与详情；暂停定时仍过滤，退出同题恢复独立展示，管理接口保留全量。新配置不接受 `none`；旧配置的 `none` 等效 `default`，后续请求不传思考强度，历史值保持不变。若转换后与同组已有配置冲突，先在管理台调整后再生成，不能重复发付费请求。重启把进行中任务标记为中断、过期时段直接跳过不补跑（避免付费重试）。“同题对比”（`gallery_comparison`）让多个配置收到完全相同的提示词、各自用本配置的模型与 Key 生成同一轮（round）作品；全局同时只允许一个生成任务。单独生成（手动或定时）沿用「同题对比」已保存的统一提示词，未保存过同题设置时用 `DEFAULT_PROMPT`；实际提示词随作品存入 `gallery_runs.prompt`。
- 「测试生成」复用画廊生成器与全局单任务槽，只由管理员显式触发，不自动重试。最近一次预览只留在进程内，不计入作品、轮次和画廊统计；SQLite 仅保存匹配当前站点、分组、普通 Key ID、模型、接口、档位、超时和输出预算的通过标记。旧配置与旧通过标记沿用当时固定的 8192；新配置留空时不传输出上限，Chat 的显式值发为 `max_tokens`，Responses 发为 `max_output_tokens`。只有可预览作品才通过，纯文字不算。未变更的旧配置保留原计划；新建或更改调用配置后，先测试再进入同题对比或周期生成。修改提示词不会改写旧作品，测试通过也不保证换题后的结果。档位显示的是请求原值，不是供应商实际采用的值。
- `gallery_generation.py`：模型输出经白名单净化（允许的 HTML/SVG 标签、CSS 属性与函数、本地引用），产物只有 html/text/image 三种；前端在空 `sandbox` iframe + 严格 CSP（`ARTWORK_CSP`）中渲染，绝不插入应用 DOM。
- 生成日志：管理台「智商检测」页的「生成日志」面板读取 `GET /_helper/api/admin/gallery/logs`（仅元数据，不含提示词、作品与预览；`failures` 过滤先于条数上限，前端 `limit=10`，按 `before_id` 游标翻页替换列表，批量只复制本页失败），每条含公开错误文案、HTTP 状态、上游错误类型/代码、脱敏摘要与 Request ID，供管理员复制后转交开发人员。
- 数据都在 `/data`（`helper.db` 与 `.key`），容器以 UID 10001 运行。

### 管理台与外观

- `helper/static/app.js` 的 `views` / `routes` 维护用户运营、账号与分组、智商检测、排名与奖励、站点经营、功能与菜单、外观、运行与系统八个入口。只保留一级导航，复用上游 `SettingsView.vue`；下方区块在同一页按顺序平铺，旧 hash 链接只定位。同页操作按区块刷新，不可清除邻区草稿。用户运营下「邮件管理」合并模板与历史，「用户自动化」维护闲置提醒、余额标色和月奖规则，「邮件服务」设置 SMTP；结算记录归排名与奖励，启停时段归账号与分组。站点经营仅管理台可见，本月现金收支和近 30 天单组回本分别呈现、不得相加或称作实际利润，用户端仍分别鉴权。运营流水和成本项在 `#operations`，`#costs` 直接展开分组成本。域名与同步在「功能与菜单 → 菜单访问地址」`#menu`，外观独立在 `#appearance`。「运行与系统 → 今日模型性能」点击查看或直达 `#latency` 才加载统计，`#system` 不触发扫描。切页注意 `generation`、未保存表单、监听器和轮询的清理。
- 原站自定义菜单嵌入的管理台仍为 `/_helper/setup`，不是隐藏导航的旧 `/_helper/console`。已验证后只有「运行与系统 → 运行概况」显示管理连接，恢复会话不展开 Key 表单。仅同源且确认 `CustomPageView.vue` 结构及原生样式时，由 setup 标记自己的 iframe 去掉重复外框；不可把 URL 中的 JWT 用于管理、复制到外链或记录。`tests/console_ui/setup_frame.cjs` 覆盖嵌入与回退。
- 站点主色由管理端 `/appearance` 按绑定站点保存预设名，`assets.py` 在 Helper HTML 根上设置 `data-accent`，管理台、用户功能页及获授权的公开指南共用。明暗模式、状态色、营销横幅和原站样式不由此重置。智商检测列表的勾选只是按配置 ID 保存的草稿，不触发生成或发布同题名单。

### 前端资源与 Pages 演示构建（`ui/build.mjs`、`site/build.mjs`）

- `helper/static/` 下 `chart.umd.js` 由构建脚本从锁定的 Chart.js 依赖复制，不手改；`helper/static/style.css` 也在构建时生成：由 `ui/build.mjs` 拼接 `ui/upstream.css`（vendored 自上游 `frontend/src/style.css`）、`ui/adapters.css` 和 `ui/accents.css`，经 Tailwind CLI 编译产出。修改 `ui/` 或静态页面中的 Tailwind 类名后必须运行 `npm --prefix ui run build` 并提交更新后的 `helper/static/style.css`。
- `site/build.mjs` 从生产 `helper/static/*` 构建静态演示站 `_site/`（模拟 sub2api 外壳，注入生产 `native.js` 的分组、账号、用户、密钥页，以及使用前必读、可用模型、价格与画廊功能页；Pages 在仓库子路径下，构建时给 `native.js` 套路径作用域），组件脚本与样式原样拷贝；注入 `site/demo-adapter.js`（拦截 `window.fetch` 返回纯内存示例数据，配合 CSP `connect-src 'none'`）。演示站不包含管理台页面。重构这些前端文件时需同步验证 `node site/build.mjs` 和 `node tests/pages_ui/test.cjs`（同一浏览器环境，离线模拟仓库子路径）。

### 发布与跟版（`scripts/sync_upstream_release.py`、`scripts/version.py`）

`.github/workflows/upstream.yaml` 每小时运行 `watch_upstream.py` 检查上游正式 Release，按序为最早未同步版本准备同步分支并由 `open_sync_pr.py` 维护唯一同步 PR。`scripts/sync_upstream_release.py`（`prepare` / `check` / `approve`，完整流程见 `docs/releases.md`）负责校验上游源码指纹（`docs/upstream-baseline.json`）、发布清单（`docs/upstream-release.json`）、审阅批准记录（`docs/upstream-release-approval.json`）以及 vendored 样式文件哈希（`ui/upstream.css`、`ui/upstream.tailwind.config.js`）。PR 合并并通过 CI 后由 `image.yaml` 调用 `publish_release.py` 发布同版本双架构镜像与 GitHub Release（无 `latest` 浮动 tag）。普通提交推送 `main` 时，`ci.yaml` 的 `publish` 作业另把通过测试的 amd64 镜像推到 GHCR 的 `sha-<完整提交 SHA>` 标签——只是逐提交镜像，不改版本标签、不建 Git tag 或 Release。`scripts/version.py` 统一校验或设置 `helper/VERSION`、`compose.yaml`、`README.md` 与 `ui/package*.json` 中的版本号。
