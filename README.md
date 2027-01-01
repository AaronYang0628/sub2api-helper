<div align="center">

<img src="docs/assets/banner.svg" alt="sub2api Helper：不碰主站，给 sub2api 补上定时、邮件与运营面板" width="100%">

<br>

**sub2api 的边车：主站一行不改，它停机你也无感。**<br>
*A zero-touch sidecar for [sub2api](https://github.com/Wei-Shaw/sub2api) — schedules, mail, rewards, self-service subscription exchange and insight pages that live inside the original UI.*

<br>

[![CI](https://img.shields.io/github/actions/workflow/status/AaronYang0628/sub2api-helper/ci.yaml?branch=main&label=CI&logo=github)](https://github.com/AaronYang0628/sub2api-helper/actions/workflows/ci.yaml)
[![Release](https://img.shields.io/github/v/release/AaronYang0628/sub2api-helper?label=release&color=0f9f87)](https://github.com/AaronYang0628/sub2api-helper/releases)
[![GHCR](https://img.shields.io/badge/ghcr.io-sub2api--helper-2088ff?logo=docker&logoColor=white)](https://github.com/AaronYang0628/sub2api-helper/pkgs/container/sub2api-helper)
[![Python](https://img.shields.io/badge/python-3.12-3776ab?logo=python&logoColor=white)](requirements.txt)
[![FastAPI](https://img.shields.io/badge/FastAPI-sidecar-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Demo](https://img.shields.io/badge/demo-live-10d3b0)](https://aaronyang0628.github.io/sub2api-helper/)
[![Last commit](https://img.shields.io/github/last-commit/AaronYang0628/sub2api-helper)](https://github.com/AaronYang0628/sub2api-helper/commits/main)
[![Stars](https://img.shields.io/github/stars/AaronYang0628/sub2api-helper?style=flat&logo=github)](https://github.com/AaronYang0628/sub2api-helper/stargazers)

<br>

[✨ 核心特性](#-核心特性) • [🧩 架构](#-它是怎么接进去的) • [📸 界面导览](#-界面导览) • [🚀 部署](#-docker-部署) • [🧪 开发](#-本地开发与验证) • [📚 文档](#-文档索引) • [🔒 安全](#-安全与数据边界)

[**👉 在线演示（无需部署，直接点）**](https://aaronyang0628.github.io/sub2api-helper/)

</div>

<br>

<p align="center">
  <img src="docs/assets/console.png" alt="sub2api Helper 单页平铺管理台：复用官方设置页导航风格，一站式管理账号时段、营销活动、分组描述同步与余额兑换订阅" width="92%">
</p>
<p align="center"><sub>
  新版管理台复用官方 <code>SettingsView</code> 一级胶囊导航与单页纵向平铺排版，支持嵌入原站自定义菜单无缝融合；下方各截图均由生产前端代码在离线示例数据上渲染，部分核心页面（账号定时、用户标色、价格回本、可用模型、智商画廊与使用前必读）也可直接在<a href="https://aaronyang0628.github.io/sub2api-helper/">在线演示站</a>体验。
</sub></p>

运营 [sub2api](https://github.com/Wei-Shaw/sub2api) 久了，总会想要一些主站没有的东西：夜里自动停掉某些账号、给不活跃的用户发封提醒、月底给用量榜和“最省用户”发奖励、让用户用余额自助换订阅、算清楚“在你这儿用到底比官方价省多少、分组收几倍才回本”。

改主站意味着从此要自己维护一个分叉。**Helper 走另一条路：并列运行，把这些功能长进原站的界面里。** 官方升级，它跟着跟版，而不是反过来。

---

## ✨ 核心特性

- 🧪 **不改主站**：与 sub2api 并列运行，不替换官方镜像、不改源码。
- 🔌 **不进数据通路**：入口只把 `/_helper/` 交给 Helper，登录、管理 API、模型网关、SSE、WebSocket 全部直达原站。
- 🛟 **停机无感**：Helper 挂了，原站照常服务；只是它的功能页打不开、后台规则暂停，已写入的状态不会被撤销。
- 🎛️ **单页平铺管理台与站点主题色**：对齐官方 `SettingsView` 风格，提供「用户运营 / 账号与分组 / 智商检测 / 排名与奖励 / 站点经营 / 功能与菜单 / 外观 / 运行与系统」8 个一级入口，无嵌套二级页签，自定义菜单内嵌自动去重外框；「外观」提供青绿、蓝、靛紫、琥珀、玫红 5 套全站 Helper 主题色，不改动原站配色。
- ⏰ **账号启停时段**：跨午夜运行窗口，在账号行里直接设置；状态一致不重复写入，冲突计划一律按“不参与调度”处理。
- 🔎 **[定时指纹验证](docs/features.md#定时指纹验证)**：在账号行「定时」中从该账号的模型列表选择模型，用 [lmfpd](https://lm.ikale.io/docs/cli/) 做文字、图片或两轮复测。工具与参考库随镜像提供，不依赖官网。首次确认创建专属测试组和普通 Key，之后「立即验证」只试测。原站停调时说明原因并跳过；可在原生弹窗检查测试资源，单独确认修复专用 Key。按账号选择隔离策略和置信度阈值。定时验证核实归属后，模型不符或置信度低于阈值均算异常。悲观策略一次即隔离（默认 95%）；乐观策略间隔 10 分钟复测，连续 3 次异常才隔离。隔离时通知所有启用的管理员。管理台「智商检测」可集中查看诊断、停用或恢复原计划、手动解除隔离。默认关闭，检测会消耗额度。
- ✉️ **闲置提醒与邮件管理**：N 天没用量就发信，可选随后禁用；内置模板可编辑与恢复默认，发送记录和加密正文可按条删除，不影响标色和提醒台账。发信配置跟随原站 SMTP 设置，结果不确定的邮件标记待核对，**绝不自动重发**。
- 👑 **用量排名、最省用户与 7 天点击领奖**：页面工具栏直接写明管理员是否参与排名与获奖（绝不暴露单行管理员标识），并提供可折叠的「📜 评奖规则与奖项说明」；顶部「🍽️ 本月干饭风云榜」展示金/银/铜三冠（🍖 头牌干饭王 / 🍜 招牌常客 / 🧋 快乐续杯党）与「🧾 拼单省钱王」（月用量 ≥ 1B Token 且单价最低，额度同第 3 名）及个人 1B 干饭进度条；月结冻结名单后由获奖用户在 **7 天内点击全屏领奖遮罩**入账，逾期自动作废；双料获奖保留 `👑×🧾` 干饭省钱王荣誉与动效，现金奖励由用户在弹窗中**自主二选一**，**绝不重放**。
- 💳 **`/redeem` 余额自助兑换订阅**：在官方 `/redeem` 表单「兑换」按钮下方注入同风格同大小的「使用余额兑换订阅」按钮；管理台按站点配置可兑换订阅分组、有效天数与美元余额售价；通过一次性报价令牌防重放、原子扣款，若同组已有活跃订阅则在二次确认后撤销旧订阅并全新发放（清零额度、重算有效期，同组同时仅存一个订阅），暂停中订阅禁止自助兑换，异常中断转管理台人工安全核对。
- 🏷️ **用户行标色**：发过提醒标黄，钱包余额低于原站今日总消耗（钱包＋订阅，含纯订阅）标绿，模板邮件按模板颜色；清除余额标记后自动露出原有邮件色。颜色只由服务端给出，浏览器不能自行指定。
- 🎉 **营销活动条幅与分组描述同步**：按平台多选按量组和订阅组，立即或预约限时下调默认倍率，到期核对后恢复；预设时长与 5 种主题色，支持自动生成「倍率直降」「前后对比」横幅并贯穿页面顶部倒计时，**条幅右侧带关闭按钮**（按登录账号隔离关闭状态，刷新不重弹、新活动自动弹出）。同平台逐模型定价支持预览后批量合并或镜像。[操作与限制](docs/features.md#账号与分组)
- 💸 **模型价格统计与分组回本**：按可比模型对比本站折算价与官方标准价，单列未比价模型的扣费。在订阅流水原价（月付取近 30 天，年付折月）、固定月费或预算上加计全站运维分摊，给出近 30 天分组回本倍率建议与覆盖率；同一分组的成员与管理员共享完整分摊、经营明细和代入数字的计算过程。
- 🧭 **可用模型与行内性能迷你图**：按访客可见分组展示真实网关 `/v1/models` 清单、模态、思考强度与参考价，一键复制模型名与思考档位（不碰上游「可用渠道」）；「今日性能」列展示与文字等高的主题色迷你柱图，悬停、触控或键盘聚焦即可查看每小时中位数与 P95，复用管理台「运行与系统 → 今日模型性能」当日快照，不另扫日志。
- 🎨 **智商检测画廊**：同一道题让多个模型生成 HTML / SVG / 图片作品并排展示，经白名单净化后在空 `sandbox` iframe 中渲染；支持测试生成门槛、生成日志诊断，有同题名单时门户只展示当前勾选且有权查看的配置。
- 📒 **站点经营与运营流水**：管理台分开呈现本月现金收支与近 30 天单组回本估算；支持订单同步、支付宝/微信账单导入与定期记账；「站点收支公开」门户接口始终只读且白名单化，展示年度/月度汇总与资金流向图，不含付款人或订单号。
- 📖 **使用前必读、接入指南与公告投票**：图文标注的新手指南（可单独开启[免登录公开阅读](docs/deployment.md#可选分享免登录的使用前必读) `/_helper/guide`）；按分组定制客户端接入步骤，在 `/keys`「使用密钥」弹窗里自动填入本人 Key；在原站公告中嵌入单选/多选投票。
- 🔐 **凭据隔离**：管理 Key 与 SMTP 密码仅在服务端加密保存；画廊与可用模型调用一律使用分组已有的普通 Key，浏览器只拿到名称和 ID。

## 🧩 它是怎么接进去的

```mermaid
flowchart LR
    B["浏览器 / API 客户端"] --> N{"入口 Nginx"}
    N -- "/_helper/*" --> H["Helper<br/>FastAPI + SQLite"]
    N -- "其余一切，直达" --> S["sub2api"]
    H -- "管理 Key<br/>（服务端加密保存）" --> S
    H -. "同步自定义菜单<br/>可选：页内注入按钮" .-> S
```

功能页通过 sub2api 自带的**自定义菜单**嵌进侧栏，样式直接复用上游；列表行按钮、顶部营销条幅、`/redeem` 余额兑换订阅、公告投票和「使用密钥」接入指南是**可选**的页内增强，要在入口和 Helper 两端同时打开开关才生效。默认部署里，Helper 一个字节的原站流量都不碰。

## 📸 界面导览

> 下面每张图都由生产前端代码在离线示例数据上真实渲染，零真实账号与凭据。

### 1. 本月干饭风云榜、🧾 拼单省钱王与 7 天领奖遮罩

工具栏一行内写明管理员是否参与排名与获奖（绝不标记单行身份），下方可展开「📜 评奖规则与奖项说明」；顶部「🍽️ 本月干饭风云榜」展示前三名金/银/铜冠（🍖 头牌干饭王 / 🍜 招牌常客 / 🧋 快乐续杯党）与「🧾 拼单省钱王」（月用量 ≥ 1B Token 且单价最低，奖金同第 3 名）及个人 1B 干饭进度条；表格追加可按最低单价排序的 `单价 (/1M)` 列。月初结算后获奖用户需在 **7 天内点击领奖遮罩**入账，逾期作废；同时命中消费前三名与最省特别奖时，保留 `👑×🧾` 干饭省钱王荣誉与动效，由用户在弹窗内**自主二选一**入账。

<p align="center"><img src="docs/assets/ranking.png" alt="用户用量排名页：管理员参赛提示、评奖规则说明、本月干饭风云榜与拼单省钱王" width="92%"></p>
<p align="center"><img src="docs/assets/ranking-claim.png" alt="全屏领奖遮罩动画：干饭省钱王二选一卡片、7 天失效倒计时与入账动效" width="92%"></p>

### 2. `/redeem` 余额自助兑换订阅与可关闭营销条幅

开启页内增强并在管理台「账号与分组 → 余额兑换订阅」配置套餐后，官方 `/redeem` 页的「兑换」按钮正下方会出现同风格、同大小的「使用余额兑换订阅」按钮。兑换前由服务端锁定一次性报价令牌，若用户已持有同组活跃订阅，弹窗会强制二次确认重置（清零额度、从今日起重算天数，同组同时仅存一个订阅）。页面顶部同时展示可手动关闭的限时营销倒计时条幅，点击右侧 `×` 即刻收起并恢复页面布局，新活动上线自动再现。

<p align="center"><img src="docs/assets/redeem-sub.png" alt="/redeem 页面：顶部带关闭按钮的限时特惠条幅与下方同风格「使用余额兑换订阅」按钮" width="92%"></p>

### 3. 可用模型与行内今日性能迷你图

直接读取分组管理员普通 Key 在网关看到的真实 `/v1/models` 清单，一键复制模型名与思考强度档位；「今日性能」列仅渲染与文字等高的主题色迷你柱图，悬停、触控或键盘聚焦即可查看对应小时的中位数与 P95 延迟。

<p align="center"><img src="docs/assets/catalog.png" alt="可用模型页：一键复制模型名、思考档位与主题色行内迷你延迟柱图悬停浮层" width="92%"></p>

### 4. 价格对比与近 30 天分组回本

管理员在「站点经营 → 成本与定价」填写折算基准后，成员和管理员都能在「模型价格统计」按分组查看**全站用户的余额扣费对比**、订阅成本分摊（月付近 30 天、年付折月）、全站运维分摊、回本倍率建议和代入真实数字的计算过程，无需绑定 API Key。

<p align="center"><img src="docs/assets/pricing.png" alt="模型价格统计页：预计节省、回本倍率建议与订阅成本分摊" width="92%"></p>

### 5. 智商检测画廊：同题竞技、作品并排

在「智商检测」配置分组、模型与该组普通 Key，通过测试生成后勾选同题名单，让多个模型用**同一道题**定期或手动产出 HTML / SVG / 图片作品并排对比，全部在空 `sandbox` iframe 内安全渲染。

<p align="center"><img src="docs/assets/gallery.png" alt="智商检测画廊：按同题名单过滤，每个模型一行并排展示作品缩略图" width="92%"></p>

### 6. 账号定时与用户维护：长进原站列表

在账号行点击「定时」配置跨午夜运行窗口，闹钟表示有启停时段，紫色指纹表示已启用定时指纹验证，隔离时显示红色警示。蓝色心跳表示启用了原站定时测试，不代表测试通过；在用户行直接发信并由服务端驱动行标色（提醒标黄，钱包余额低于今日钱包＋订阅总消耗标绿，清除余额标记后自动恢复原邮件色）。

<p align="center"><img src="docs/assets/accounts.png" alt="账号管理页：行末定时按钮与生效时段闹钟标识" width="92%"></p>
<p align="center"><img src="docs/assets/users.png" alt="用户管理页：行末邮件按钮与合并订阅消耗的余额不足标绿" width="92%"></p>

### 7. 站点收支公开：透明现金账本

管理台在「站点经营 → 运营流水」记录人民币收支、同步余额订单、导入微信/支付宝账单并配置定期记账；开启门户菜单后向获准用户展示只读白名单化的年度/月度汇总、资金流向图与备注明细，不含任何付款人或交易凭据。

<p align="center"><img src="docs/assets/operations.png" alt="站点收支公开页：年度与月度汇总及资金流向桑基图" width="92%"></p>

更多管理台入口与细则见 **[功能详解 · 管理台导航](docs/features.md#管理台导航)**。

## 🧱 工程上的小执念

- **宁可不做，也不做错。** 凡是会动钱、动订阅、动账号状态的路径（7 天领奖入账、余额换订阅扣款重置、邮件发送、禁用用户），都严格遵循“先写意图、再执行、结果不确定就停下转人工核对”，绝不允许自动重放造成重复扣款或重复发奖。
- **离线可测。** 超过 1400 个单元测试加 15 套 Chromium 浏览器回归脚本，全部离线跑：假上游、无真实 Key、无付费模型调用。
- **紧跟上游。** 每小时检查 sub2api 的正式 Release，自动开同步 PR，核对接口指纹与样式哈希；版本号与上游同号，不自己另起一套。
- **不信任任何输入。** 输入模型一律 `extra="forbid"`；对外错误不回显原始输入、上游地址或凭据；模型输出过白名单净化再渲染。
- **演示即产品。** [在线演示站](https://aaronyang0628.github.io/sub2api-helper/)用的是生产前端代码，只把后端换成了内存示例数据。

## 🐳 Docker 部署

三步上线。版本号以 [helper/VERSION](helper/VERSION) 为准，与上游 sub2api 的正式 Release 同号。

| 方式 | 命令 | 适合 |
| :-- | :-- | :-- |
| 源码构建 | `docker compose up -d --build` | 想看着源码跑 |
| 发布镜像 | `docker pull ghcr.io/aaronyang0628/sub2api-helper:0.2.33` | 直接上生产 |
| 逐提交镜像 | `ghcr.io/aaronyang0628/sub2api-helper:sha-<提交 SHA>` | 尝鲜尚未发版的改动（amd64） |

```sh
cp .env.example .env
# 把 SUB2API_URL 指向 Helper 容器能访问的 sub2api 地址，
# 并把 SUB2API_PUBLIC_URL / HELPER_PUBLIC_URL 设为原有的公网 HTTPS 地址
docker compose up -d --build
```

1. **接入入口**：只把 `/_helper/` 转给 Helper，其余保持原样。Nginx 样例见 [deploy/nginx/sub2api-helper.conf](deploy/nginx/sub2api-helper.conf)，Compose 默认监听宿主机回环的 `18080`。
2. **绑定管理 Key**：打开原公网域名下的 `/_helper/setup`，绑定管理员 API Key。
3. **上线功能页**：在「功能与菜单 → 菜单访问地址」确认访问域名，再到上方的功能卡选择**用户端**或**管理员端**并启用页面。已有菜单换域名时，保存后还要在「菜单访问地址」点「同步菜单」。
4. **（可选）页内增强**：设置 `HELPER_NATIVE_UI=true` 并在入口开启网页注入，行按钮、营销条幅、`/redeem` 余额兑换订阅、主站领奖提醒和接入指南就出现在原站里。

发布镜像带 `v<版本>` 与 `<版本>` 两个标签。最新提交的功能请拉取对应 `sha-<完整提交 SHA>` 镜像，正式版标签随上游 Release 更新。升级与回退注意事项见[升级与回退指南](docs/deployment.md#管理台改版升级与回退)。默认接入、SMTP、备份和 Kubernetes 上线见[部署文档](docs/deployment.md)。

> **注意**：SQLite 与后台任务只支持单实例、单 worker。数据都在 `/data`（`helper.db` 与加密主密钥 `.key`），备份时整卷复制，`.key` 丢失无法恢复。

## 🧪 本地开发与验证

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v   # 全部离线
node site/build.mjs                                   # 构建演示站
python3 -m http.server 8090 --directory _site
```

改了共享样式后用 `npm --prefix ui ci && npm --prefix ui run build` 重新生成 CSS。浏览器回归见[测试说明](tests/native_ui/README.md)；构建镜像后可运行 `python3 tests/container_smoke.py sub2api-helper:0.2.33` 验证容器流程。

## 📚 文档索引

| 文档 | 内容 |
| --- | --- |
| [功能详解](docs/features.md) | 每个功能页、自动化规则与安全边界的完整说明 |
| [部署文档](docs/deployment.md) | 构建与配置、默认入口、网页注入、回切、SMTP、备份与升级、Kubernetes 上线 |
| [Nginx 样例](deploy/nginx/sub2api-helper.conf) | 把 `/_helper/` 分流给 Helper 的完整配置，含可选的注入开关 |
| [.env.example](.env.example) | 环境变量与默认值 |
| [上游兼容性](docs/upstream-compatibility.md) | 使用的 sub2api 接口、必须保留的行为与版本基线 |
| [自动跟版与发布](docs/releases.md) | 同步上游 Release 与发布镜像的流程 |
| [界面演示](docs/pages.md) | GitHub Pages 演示站说明 |
| [排障：没有「邮件」按钮](docs/native-list-troubleshooting.md) | 页内按钮不出现时的对照检查 |

## 🔒 安全与数据边界

- **凭据**：管理 Key 与 SMTP 密码分别加密保存在数据卷，主密钥是数据库旁的 `.key`（权限 `0600`）。管理 Key 不放进 Nginx 请求头、网页链接或仓库，也不会附加到用户或模型网关请求上。
- **身份**：功能页用访客自己的 sub2api 登录态换会话，页内按钮与余额换订阅每次请求都向上游重新验证；上游启用了会话绑定时，页内操作自动停用。
- **资金与订阅边界**：月度奖励采用 7 天内由本人点击领取，双料获奖互斥锁定仅发一笔；余额换订阅全部按服务端配置与一次性报价令牌执行，扣款或发放异常转人工核对，绝不自动重试扣款或自动调用加余额退款。
- **模型调用**：只用分组已有的普通 API Key，由服务端解析；这类鉴权可能刷新 Key 的最后使用时间，Helper 不承诺对上游零写入。
- **公开数据**：榜单对普通用户掩码且永不暴露管理员行标记；运营流水的门户接口始终只读，不返回付款人、订单号或凭证字段。**升级前请核查历史流水备注和成本项名称**：这些内容会随明细向获准用户展示，含已知交易时分。
- **日志**：菜单链接带有用户的 JWT，Nginx 样例不记录 `/_helper/` 带 query 的访问日志，Helper 容器自身关闭 access log。

更完整的说明见[功能详解 · 安全与数据边界](docs/features.md#安全与数据边界)。

## 📄 许可与致谢

站点界面样式与部分图标源自上游 [Wei-Shaw/sub2api](https://github.com/Wei-Shaw/sub2api)（LGPL-3.0-or-later），内置价格目录来自 [model-price-repo](https://github.com/Wei-Shaw/model-price-repo)（MIT）。完整声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，许可文本在 [LICENSES/](LICENSES/)。

## ⭐ Star History

<a href="https://star-history.com/#AaronYang0628/sub2api-helper&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=AaronYang0628/sub2api-helper&type=Date&theme=dark">
    <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=AaronYang0628/sub2api-helper&type=Date">
  </picture>
</a>

<div align="center">

<br>

<img src="docs/assets/logo.svg" alt="" width="64">

**如果它帮你省下了半夜起来改账号开关的时间，点个 ⭐ 就是最好的反馈。**

</div>
