<div align="center">

<img src="docs/assets/banner.svg" alt="sub2api Helper：不碰主站，给 sub2api 补上定时、邮件与运营面板" width="100%">

<br>

**sub2api 的边车：主站一行不改，它停机你也无感。**<br>
*A zero-touch sidecar for [sub2api](https://github.com/Wei-Shaw/sub2api) — schedules, mail, rewards and insight pages that live inside the original UI.*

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
  <img src="docs/assets/users.png" alt="sub2api 用户管理页：Helper 加进来的邮件按钮，已发提醒的用户行标黄，余额不足的标绿" width="92%">
</p>
<p align="center"><sub>
  真实前端代码跑在示例数据上，<a href="https://aaronyang0628.github.io/sub2api-helper/">你也可以自己点</a>。图中的编号标注见下文「界面导览」。
</sub></p>

运营 [sub2api](https://github.com/Wei-Shaw/sub2api) 久了，总会想要一些主站没有的东西：夜里自动停掉某些账号、给不活跃的用户发封提醒、月底给用量前三名发奖励、算清楚“在你这儿用到底比官方价省多少”。

改主站意味着从此要自己维护一个分叉。**Helper 走另一条路：并列运行，把这些功能长进原站的界面里。** 官方升级，它跟着跟版，而不是反过来。

---

## ✨ 核心特性

- 🧪 **不改主站**：与 sub2api 并列运行，不替换官方镜像、不改源码。
- 🔌 **不进数据通路**：入口只把 `/_helper/` 交给 Helper，登录、管理 API、模型网关、SSE、WebSocket 全部直达原站。
- 🛟 **停机无感**：Helper 挂了，原站照常服务；只是它的功能页打不开、后台规则暂停，已写入的状态不会被撤销。
- ⏰ **账号定时**：跨午夜运行窗口，在账号行里直接设置；状态一致不重复写入，冲突计划一律按“不参与调度”处理。
- ✉️ **闲置提醒与邮件**：N 天没用量就发信，可选随后禁用；内置模板可编辑、恢复默认，管理员可在发送记录中查看新邮件发出时的内容。结果不确定的邮件标记待核对，**绝不自动重发**。
- 🎁 **月度奖励**：按规则时区结算上个自然月，前三名发放余额。名单与金额先冻结再入账，**绝不重放**。
- 🏷️ **用户行标色**：发过提醒标黄，余额低于今日消耗标绿，模板邮件按模板颜色。颜色只由服务端给出，浏览器不能自己指定。
- 💸 **价格对比**：按可比模型对比本站折算价与官方标准价，单列未比价模型的扣费。在订阅流水原价（月付取近 30 天，年付折月）、固定月费或预算上加计全站运维分摊，给出分组回本倍率建议，用近 30 天的实际扣费判断是否覆盖月费。在同一分组的「模型价格统计」页，成员和管理员都能查看订阅成本分摊、回本倍率、经营明细和代入数字的计算过程。
- 🎉 **账号与分组**：管理账号的启停时段、营销活动和分组同步。按平台多选按量组和订阅组，立即或预约限时下调默认倍率，到期核对后恢复；可用预设时长，按所选分组和倍率减值自动生成「倍率直降」或「前后对比」横幅，向全体登录用户展示顶部倒计时，已结束活动可删除。同平台逐模型定价支持预览后批量合并或镜像，默认保留各组描述。[操作与限制](docs/features.md#账号与分组)
- ⏱️ **模型性能**：在「运行与系统 → 今日模型性能」查看今天各模型的首字延迟、总耗时和逐小时趋势。「可用模型」的性能列只显示主题色迷你柱图，悬停、触摸或键盘聚焦即可查看每小时的中位数和 P95。数据复用当日最近一次完整统计，不另扫日志。
- 🎨 **智商检测画廊**：同一道题让多个模型生成 HTML / SVG / 图片作品并排展示，在空 `sandbox` iframe 里渲染。有同题名单时，门户只展示当前勾选且有权查看的配置。
- 🏆 **用量排名**：沿用上游用量表并追加预计奖励；普通用户看到去标识化榜单，管理员行与其他行完全一样。
- 🧭 **可用模型**：每个分组能用哪些模型，一键复制模型名与思考档位；不碰上游「可用渠道」。
- 📒 **运营流水**：人民币现金收支，订单同步、支付宝微信账单导入、定期记账；对外只读且白名单化，不含付款人。
- 📖 **使用前必读**：用标注图讲清怎么建密钥、充值、看状态、找模型，报错后先查哪里。管理员可单独开启[免登录阅读](docs/deployment.md#可选分享免登录的使用前必读)，分享 `/_helper/guide`。
- 🗳️ **公告投票**：在原站公告里插入单选或多选投票，沿用原站受众和生效时间；没有页内增强时，可点站内链接投票。
- 🧩 **接入指南**：每个分组按客户端和系统配置图文步骤，用户在「使用密钥」里复制已填好本人 Key 的代码。
- 🔐 **凭据隔离**：管理 Key 只在服务端加密保存；画廊等模型调用只用分组已有的普通 Key，浏览器只拿到名称和 ID。

## 🧩 它是怎么接进去的

```mermaid
flowchart LR
    B["浏览器 / API 客户端"] --> N{"入口 Nginx"}
    N -- "/_helper/*" --> H["Helper<br/>FastAPI + SQLite"]
    N -- "其余一切，直达" --> S["sub2api"]
    H -- "管理 Key<br/>（服务端加密保存）" --> S
    H -. "同步自定义菜单<br/>可选：页内注入按钮" .-> S
```

功能页通过 sub2api 自带的**自定义菜单**嵌进侧栏，样式直接复用上游；列表行里的按钮和「使用密钥」弹窗里的接入指南是**可选**的页内增强，要在入口和 Helper 两端同时打开开关才生效。默认部署里，Helper 一个字节的原站流量都不碰。

## 📸 界面导览

> 下面每张图都是演示站的真实页面，编号标注对应图下方的说明。

### 1. 账号定时：在原站列表里直接设

在账号行点「定时」，设一个跨午夜的运行窗口（例如 `23:00 → 次日 09:00`）。Helper 约每 30 秒核对一次，只在状态不一致时写入，不碰账号状态和凭据。

<p align="center"><img src="docs/assets/accounts.png" alt="账号管理页：定时按钮、闹钟标识、调度状态" width="92%"></p>

### 2. 用户维护：一眼看出谁需要关照

在用户行直接发邮件，并按状态给整行上色：黄色是收到过闲置提醒，默认绿色表示钱包余额低于原站用户列表中的今日总消耗（钱包和订阅合计，纯订阅也算），模板邮件按你给模板选的颜色。在管理台「用户运营」中设置提醒、编辑邮件模板、查看发送记录和配置用户自动化。邮件通过 SMTP 发送。闲置提醒、月度奖励、余额标色都是**先预览、后启用**，新建默认关闭。

<p align="center"><img src="docs/assets/users.png" alt="用户管理页：邮件按钮与行标色" width="92%"></p>

### 3. 价格对比：到底省了多少

管理员在「站点经营 → 成本与定价」填写折算基准（每元额度、每美元人民币），用户就能在「模型价格统计」里按分组查看**全站用户的用量**，比较同一批用量在本站和按官方价的差距。无需绑定 API Key，只统计本人可见、启用中的公开非专属按量分组里按余额扣费的记录，不含订阅用量、用户身份或上游账号成本。

<p align="center"><img src="docs/assets/pricing.png" alt="模型价格统计页：折算基准、预计节省、逐模型对比" width="92%"></p>

### 4. 智商检测画廊：让模型自己出作品

在「智商检测 → 测评配置」选定分组、模型和该组已有的普通 Key。测试通过后，勾选多条配置并保存同题名单，手动生成或开启定时（默认间隔 30 分钟），让模型用**同一道题**生成作品，并排展示。勾选不会调用模型，测试和正式生成都会消耗 Key 的额度。

<p align="center"><img src="docs/assets/gallery.png" alt="智商检测画廊：每个模型一行，作品并排缩略图" width="92%"></p>

管理台入口见 **[功能详解 · 管理台导航](docs/features.md#管理台导航)**。「排名与奖励」依次展示近 30 天排名和自然月结算；「站点经营」分开核对本月现金收支与近 30 天的分组回本估算，两者都不是实际利润。「外观」可为本站的 Helper 管理台、功能页和公开指南统一选择主题色，不改原站配色。

## 🧱 工程上的小执念

- **宁可不做，也不做错。** 凡是会动钱、动账号状态的路径（奖励入账、邮件发送、禁用用户），都是“先写意图、再执行、结果不确定就停下等人确认”，没有任何自动重试能让同一笔钱发两次。
- **离线可测。** 近千个单元测试加六套浏览器回归，全部离线跑：假上游、无真实 Key、无付费模型调用。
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
4. **（可选）页内增强**：设置 `HELPER_NATIVE_UI=true` 并在入口开启网页注入，行按钮和接入指南就出现在原站里。

发布镜像带 `v<版本>` 与 `<版本>` 两个标签。**新版管理台和营销横幅模板请用对应的 `sha-<完整提交 SHA>` 镜像**，正式版标签不会随普通提交更新。从 `v0.2.33` 或上一版逐提交镜像升级，先看[管理台改版升级与回退](docs/deployment.md#管理台改版升级与回退)。默认接入、SMTP、备份和 Kubernetes 上线见[部署文档](docs/deployment.md)。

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
- **身份**：功能页用访客自己的 sub2api 登录态换会话，页内按钮每次请求都向上游重新验证；上游启用了会话绑定时，页内操作自动停用。
- **模型调用**：只用分组已有的普通 API Key，由服务端解析；这类鉴权可能刷新 Key 的最后使用时间，Helper 不承诺对上游零写入。
- **公开数据**：榜单对普通用户掩码；运营流水的门户接口始终只读，不返回付款人、订单号或凭证字段。**升级前请核查历史流水备注和成本项名称**：这些内容会随明细向获准用户展示，含已知交易时分。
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
