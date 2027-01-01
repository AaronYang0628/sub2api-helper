# Docker 部署与可回退接入

默认部署不代理原站。原 sub2api 的页面、登录、管理 API、静态文件、模型请求、SSE 和 WebSocket 继续直达原服务；只有 `/_helper/` 交给 Helper。Helper 停止时，原站继续工作。定时、邮件、奖励规则和画廊都在 `/_helper/setup` 管理台配置，原生行按钮属于可选 Beta。

```text
浏览器 → 原有 HTTPS / Nginx ┬─ /_helper/* → Helper:8080 → 原管理 API
                          └─ 其他路径 → 原 sub2api
                                           Helper /data 持久化规则与凭据
```

以下说明适用于路由隔离版源码与镜像，版本号以 [helper/VERSION](../helper/VERSION) 为准，与上游 sub2api 的正式 Release 同号。历史 `v0.2.22` 早期镜像属于此前的完整代理实现，不适用本文的隔离保证。

镜像有三个来源，内容范围不同，上线前先确认用的是哪一个：

- **Release 镜像**：同步 PR 合并后发布到 `ghcr.io/aaronyang0628/sub2api-helper`，公开可拉取，同时带 `v<版本>` 与 `<版本>` 两个标签，例如 `v0.2.24` 和 `0.2.24`。它只包含该版本发布时的内容。
- **`main` 逐提交镜像**：每次推送 `main`，CI 在全部测试通过后，把测试过的同一个镜像推到 `ghcr.io/aaronyang0628/sub2api-helper:sha-<完整提交 SHA>`，只有 linux/amd64。已合并但尚未随新版本发布的改动用这一类。同一次运行还会生成保留 14 天的归档 `sub2api-helper-<版本>-<提交 SHA>-linux-amd64`，见 [CI 构建记录](https://github.com/AaronYang0628/sub2api-helper/actions/workflows/ci.yaml)。
- **本地构建**：从已审阅的提交执行 `docker build`。

无论哪一种，都记录源码提交与镜像 ID 或 digest。

## 1. 构建与配置

准备 Docker、现有 sub2api 和原有 HTTPS 代理。首次取得源码：

```sh
git clone https://github.com/AaronYang0628/sub2api-helper.git
cd sub2api-helper
git rev-parse HEAD
HELPER_VERSION=$(cat helper/VERSION)
HELPER_IMAGE="sub2api-helper:${HELPER_VERSION}"
docker build -t "$HELPER_IMAGE" .
docker image inspect "$HELPER_IMAGE" --format '{{.Id}}'
```

已有审阅 checkout 时直接在该目录构建，先核对其提交。也可在对应 `main` 提交的 CI 制品下载 `linux/amd64` 归档。解包后用 `sha256sum -c` 核对随附校验文件，再执行 `docker load -i` 加载 `.tar.gz`，镜像标签中的版本与归档文件名一致。[CI 构建记录](https://github.com/AaronYang0628/sub2api-helper/actions/workflows/ci.yaml)

将 Helper 加入原 sub2api 的用户自定义 Docker 网络：

```sh
docker inspect sub2api \
  --format '{{range $name, $network := .NetworkSettings.Networks}}{{println $name}}{{end}}'
SUB2API_DOCKER_NETWORK="替换为上一步的网络名"
cp .env.example .env
chmod 600 .env
```

编辑 `.env`，以下均为示例：

```dotenv
SUB2API_URL=http://sub2api:8080
SUB2API_PUBLIC_URL=https://sub2api.example.com
HELPER_PUBLIC_URL=https://sub2api.example.com
SUB2API_ADMIN_KEY=
HELPER_NATIVE_UI=false
HELPER_LEGACY_ROUTES=false
HELPER_DB_PATH=/data/helper.db
TZ=Asia/Shanghai
```

`SUB2API_URL` 是直达原后端的内网根地址，不带 `/api/v1`，不能指向经 Helper 的入口。容器中的 `localhost` 指容器自己。公网配置填写浏览器实际协议、主机和端口；保留原域名有助于维持登录来源。

管理 Key 可通过受保护环境变量提供，也可留空后在 `/_helper/setup` 绑定。推荐预设可信的 `SUB2API_URL`；服务地址也为空时，首次绑定前仅在受控网络开放 Helper。管理 Key 不加入统一 Nginx 请求头、网页链接或仓库。`HELPER_ADMIN_TOKEN` 仅用于可选自动化管理凭据，正常绑定不需要另设密码。

### 画廊配置迁移

升级前停掉旧 Helper，备份整个 `/data` 卷（含 `.key`），再用新版本挂载原卷启动一个实例。首次启动会把旧画廊的单组配置、作品历史、统计和同题成员迁移到配置 ID：旧配置的 `config_id` 等于原 `group_id`，新配置由服务端分配递增 ID。无需手工建表或重新生成作品。回滚时请恢复升级前的备份，不要让旧版本打开已迁移的数据库。

自编脚本应从 `GET /gallery` 响应的 `groups` 读取配置摘要，不再根据上游分组号拼接详情 URL。`config_id` 标识一条模型配置及其作品，`group_id` 是不可修改的上游分组，仍决定可用 Key 和门户访问权限。以下路径相对于 `/_helper/api/admin`：

| 操作 | 接口 |
| --- | --- |
| 选分组及普通 Key | `GET /gallery/options`（不变） |
| 新增模型配置 | `POST /gallery/configs`，提交原配置字段及 `group_id`，从响应的 `group.config_id` 读取 ID |
| 查看、编辑、删除配置 | `GET`、`PUT`、`DELETE /gallery/configs/{config_id}`；编辑不提交 `group_id` |
| 暂停或手动生成 | `POST /gallery/configs/{config_id}/pause` 或 `/run` |
| 读取作品 | `GET /gallery/configs/{config_id}/works/{work_id}` |
| 保存同题成员 | `PUT /gallery/comparison` 使用 `config_ids`，不再使用 `group_ids` |
| 终止本轮 | 管理端 `POST /gallery/comparison/rounds/{round_id}/stop`；仅针对所选轮次，停止完成后再编辑。不取消未来定时计划。 |

创建、查看及编辑配置仍返回 `{group, stats, works}`。门户以 `/_helper/api/portal` 为前缀，配置和作品详情使用相同的只读路径；`GET /gallery/feed` 仍是作品总览，旧参数与预览格式不变。内置阅读器使用 `GET /gallery/feed?view=summary`（仅元数据），必要时携带上次响应的 `revision` 复核，未变时只返回 `unchanged` 和版本。只有进入视口的作品才通过 `POST /gallery/previews` 按配置与作品 ID 批量读取预览（最多 16 件，JSON 最大 256 KiB）；该 POST 只读，不提交生成任务。门户的每次请求都按当前会话、功能开关和分组权限验证；管理台走管理鉴权。即使两条配置属于同组，作品也只能通过所属配置的路径读取。旧 `/gallery/{group_id}` 及其子路径不再提供，返回 404。重复的模型配置、删除生成中或仍参与同题对比的配置等冲突返回 409。

单条配置不再设置创作提示词；旧客户端提交的 `prompt` 会被忽略。手动或定时单独生成时，即使配置不是同题成员，也使用「同题对比」已保存的统一提示词；未保存或清除同题设置后使用服务端默认提示词。任务启动时就把实际提示词记入作品，之后编辑不会改变进行中或历史作品。

新建或编辑配置时不要提交 `reasoning_effort=none`。旧配置中的 `none` 在下次请求时按「默认」处理：Chat 不发 `reasoning_effort`，Responses 不发 `reasoning.effort`；不改过去作品记录的值。同组中若旧配置因此与另一配置的模型、Key、接口格式和档位完全相同，旧配置及包含它的同题轮次不会发出手动或定时请求。给旧配置选择不同档位，或将它移出同题成员以恢复其他成员的轮次；无需删除作品。

### 画廊生成等待时间与故障定位

在「智商检测 → 测评配置」找到对应模型，点「编辑」设置**生成超时（秒）**，可填 `30`～`900`，例如 `600` 表示 10 分钟；留空继承服务端默认。每条模型配置独立保存，同题对比使用本轮开始时各配置的快照。修改只对之后的新任务生效，保存本身不会调用模型。

`HELPER_GALLERY_TIMEOUT_SECONDS` 控制未单独设置超时的模型配置的总等待时限，默认 `240` 秒，可设为 `30`～`900`。高思考强度模型生成完整作品可能比简单模型测试慢得多；必要时可由部署者提高时限，并同步检查上游网关的等待时限。延长等待不保证模型能完成，不会重试已经超时的请求，也不会恢复旧的失败任务。

门户只显示固定的失败提示。管理员可在「智商检测 → 生成日志」按配置筛选失败记录，每页 10 条，复制单条诊断或本页失败记录。遇到 HTTP 503，可先检查分组是否有可调度账号；需要网关侧排查时，用日志中的 Request ID 对照同一次请求。网关返回非 2xx 时，Helper 最多读取 16 KiB 未压缩错误体，仅从两种已识别的 JSON 格式提取错误类型、代码和消息。摘要先脱敏再截短，合计不超过 300 字符；不保存原始错误体。压缩、超限或不完整的响应没有消息摘要，但仍保留 HTTP 状态。升级不会给旧记录补出摘要或 Request ID。

HTTP 400/422 若明确点名 `reasoning_effort` 并列出允许值，是该次请求的档位被拒，不是超时。例如配置填 `medium`、网关列 `low / high / max`，应编辑对应配置选 `low` 等已列出的值；没有证据需要更换接口或提示词。此结论只针对该路由，不代表所有同名模型。Helper 不自动改档重试。

同一编辑页可设置 **最大输出 Token**（`1`～`393216` 的整数）。新建时留空，Helper 不发送输出预算，由网关决定；已有配置升级后保留 `8192`。Chat 使用 `max_tokens`，Responses 使用 `max_output_tokens`。这是请求参数，不是费用硬上限。上游 v0.2.33 在 Chat 转 Responses 时，若供应商明确拒绝 `max_output_tokens` 参数，网关可能去掉该字段后重试；实际输出可能超过填写值。改预算后，用「测试生成」验证当前设置，再按周期运行。这个字段不改变响应体、作品预览大小或等待时限。

超时或连接中断表示结果未确认，模型端可能已消耗额度，不自动重发。Chat 返回 `finish_reason=length` 且没有作品，表示网关报告长度截断，不是超时；不能据此确定实际用了多少 Token，也不能由 `thought=0` 判断没有思考。可先核对网关支持的档位和输出预算，再用私有测试验证；Helper 不会自动增加预算或重试。共享提示词变更也影响之后的其他任务。

## 2. 启动 Helper

宿主机使用 `18080`，避免占用原站的 `8080`：

```sh
docker volume create sub2api-helper-data
docker run -d \
  --name sub2api-helper \
  --restart unless-stopped \
  --network "$SUB2API_DOCKER_NETWORK" \
  --env-file .env \
  --publish 127.0.0.1:18080:8080 \
  --volume sub2api-helper-data:/data \
  --security-opt no-new-privileges:true \
  --cap-drop ALL \
  "$HELPER_IMAGE"

curl --fail http://127.0.0.1:18080/_helper/healthz
docker logs --tail 100 sub2api-helper
```

健康检查仅确认进程与版本，不证明上游写权限、SMTP 或规则正确。SQLite 与后台任务仅支持一个实例、一个 worker。

## 3. 默认入口：只分流 `/_helper/`

完整样例见 [deploy/nginx/sub2api-helper.conf](../deploy/nginx/sub2api-helper.conf)。默认 `set $helper_injection_enabled 0;`，原站请求不经过 Helper；只新增 `/_helper/` 路由。将两个内网 origin、域名及监听与现有站点合并，保留 TLS、证书和原站访问控制。样例的 `map` 位于 `http` 层，不能放进 `server`。

样例使用宿主机回环地址，Nginx 可在 Helper 容器不存在时启动或重载。Nginx 在容器中时，`127.0.0.1` 指向自己；改用可达内网地址。使用容器 DNS 时，应配置实际 resolver 和变量 `proxy_pass`，避免加载配置时依赖 Helper DNS。不要把原站上游地址改为 Helper。

```sh
sudo nginx -t
sudo systemctl reload nginx
```

以上由部署者确认实际配置后执行；仓库测试不会修改现有 Nginx。

访问 `https://sub2api.example.com/_helper/setup` 绑定 Key，之后在同一个管理台的各标签页里操作。先对测试账号保存计划、向受控邮箱发测试邮件，再启用规则。管理 Key 权限决定可用操作，当前适配推荐 FullAccess 或原有全权限 Key；上游运营确认在原站完成。

若已手动把 `/_helper/setup` 放入原站自定义菜单，请只给管理员显示。原站登录态不能代替 Helper 的管理会话。启用页内增强时，同源管理台复用原站背景和留白；如果原菜单允许「新窗口打开」，该操作移到管理台导航右端，不复制嵌入 URL 的查询参数。未开启增强或跨域时仍保留原站的外框和浮钮。更换 Key 和退出当前会话在「运行与系统 → 运行概况 → 管理连接」。

### 设置菜单地址和主题色

1. 到「功能与菜单 → 菜单访问地址」（`/_helper/setup#menu`），核对浏览器访问 sub2api 的协议、域名和端口，例如 `https://sub2api.example.com`，不含 `/_helper/`。可用「使用 sub2api 地址」或「使用当前域名」填入后再核对。宿主机的 `127.0.0.1:18080` 只用于 Nginx 转发。
2. 修改后点「保存域名」。**保存只更新 Helper，尚未更新上游菜单。** 若已有上线的页面，再点「同步菜单」并核对结果，旧地址与图标会一并更新。
3. 到「功能与菜单」上方的功能卡（`/_helper/setup#modules`）逐项选择「用户端」或「管理员端」，启用需要的页面。确认启用、下线或变更显示位置时，Helper 会同步菜单。刷新 sub2api，分别用普通用户和管理员打开菜单，确认登录与分组权限。

已保存的菜单地址优先于 `HELPER_PUBLIC_URL`。两者都为空时，使用配置的 `SUB2API_PUBLIC_URL` 或可公开访问的 `SUB2API_URL`。启用 IP/UA 会话绑定时，菜单的登录验证暂不可用。

主题色在一级入口「外观」（`/_helper/setup#appearance`）设置，默认青绿，另有蓝、靛紫、琥珀和玫红。管理员保存后，当前管理台立即生效，本站的 Helper 功能页和已获准公开的指南下次打开或刷新时生效。换色不需要同步菜单、重启服务或修改 sub2api。

「功能与菜单 → 用户用量排名 → 管理员参与排名」默认开启。启用中的管理员与普通用户同榜、按相同名次拿月度奖励；如只想奖励普通用户，请在首次结算前关闭。此开关不写上游菜单；它立即改变门户榜单，只影响尚未冻结的结算。已冻结的名单按当时开关发放，旧快照无此字段按关闭处理；发放前失去资格的获奖者跳过，不递补。自动闲置提醒仍只处理普通用户。

### 余额兑换订阅、月奖预览和指纹验证升级

- **升级前请检查「账号与分组 → 余额兑换订阅」**：总开关和套餐都已启用时，专属订阅组的套餐也会向所有已登录的活跃用户开放购买。仅限邀请的套餐请先停用；其他套餐无需重建或预先授权。升级后完整刷新 `/redeem`。这不会改变原站的模型访问权限。

- 只更换 Helper 镜像，保留 `/data` 与 `.key`，无需手工迁移。月奖改用批量统计：受限管理 Key 需 `users.read`、`dashboard.read`、`usage.read`，实际领奖还需 `users.balance.write`。统计缓存与汇总未同步时稍后刷新；出现 429 时按页面提示等待，不要反复点击。已冻结结算不重算。
- [定时指纹验证](features.md#定时指纹验证) 默认关闭。镜像自带固定版本的 Node、lmfpd 和参考库；源码启动如需此功能，先安装 Node 22+ 并运行 `npm --prefix fpd ci --ignore-scripts`。CLI 直接使用 Helper 绑定的网关，不另填供应商地址。建议使用 HTTPS；明文 HTTP 仅限 CLI 认可的本机、内网 IP 或服务名。看不到入口先完整刷新原站，核实两个页内增强开关、原站标准模式、会话绑定关闭、当前管理员与 Helper 管理凭证归属一致。仅有账号读取权限的 Key 不足以一键创建资源。
- 升级后完整刷新账号页。指纹验证改用原站账号模型列表（管理 Key 需 `accounts.read`），只按所选请求模型判定。原请求模型与预期指纹相同的计划不必重建；两者不同的旧计划暂停自动验证，请重新选择模型并更新定时验证。原有隔离不会解除。旧试测记录没有保存请求模型时显示「未记录」。
- 工具与参考库在镜像内，运行不依赖 `lm.ikale.io` 官网。此次升级不补发历史隔离通知，也无法还原旧版丢弃的样本诊断。请完整刷新账号页及 Helper 管理台，在「智商检测 → 指纹检测汇总与管理」核对原计划和隔离。更改计划须能核实绑定的管理员身份；不能以仅有 `accounts.read` 的受限 Key 代替。
- 隔离策略无需迁移 SQL。旧计划保留「悲观 · 95%」，不会自动开启额外付费复测。需要容忍偶发异常时，在原站账号「定时 → 定时指纹验证」按账号设置「乐观」和百分比后确认保存。模型不符与低置信度合并计数，前两次异常各在 10 分钟后复测，连续 3 次才隔离。重启保留未来的复测，错过或中断的不补跑。回滚到不支持策略的旧版前，先停用使用新策略或自定义阈值的计划并等在途验证完成，避免旧版按固定 95% 一次即隔离。
- **新隔离会自动通知所有启用的原站管理员**。请在「用户运营 → 邮件服务」核实已有 SMTP 配置，确认管理凭证能读取管理员角色、状态与邮箱（`users.read`），并检查原站管理员邮箱。无法通知或 SMTP 结果不明不影响隔离，需到面板检查投递情况。原站停调度写入未确认时请立即人工核实。
- 验证频率是目标间隔，不是准点保证。每个引擎周期最多启动 1 个任务，前一个结束后才轮到下一个；按 30 秒周期估算，每半小时最多启动约 60 个账号，慢请求会进一步降低数量。账号多时建议延长间隔。Node 在测试时会与 Helper 共用内存；离线测试镜像连假网关时测得容器峰值约 302 MiB，建议开启检测时至少预留 512 MiB，并按实际并发和用量调整。
- 新建测试资源会修改原站组绑定。Helper 不改官方程序，不拦截原站 API，不能消除原站并发编辑产生的竞争，也不会撤销既有检测开销。**停用、回滚或迁移前**先停验证，等在途请求结束，核对并处理已隔离账号；旧镜像不认识隔离标记，可能按启停规则重新打开调度。专属组、授权和 Key 留在原站；如要永久停用请在原站核实并清理，保留最新台账。仅关闭 Nginx 注入会隐藏操作入口，不会停止正在运行的后台任务。

### 静态资源缓存与压缩

`/_helper/static/*`、`/_helper/native.js` 与 `/_helper/native.css` 以 `?v=<内容哈希>` 形式被引用，带该参数的请求返回 `Cache-Control: public, max-age=31536000, immutable`；不带 `?v=` 或版本不符的请求返回 `no-cache`，用 ETag 重新校验，未变化时只有 304。API、功能页、使用前必读和自定义必读图片一律 `no-store`。Helper 自己对文本类静态文件做 gzip，也对体积较大的只读门户 GET 数据（可用模型清单、画廊作品流与预览）做 gzip；`/session` 与管理 API 永不压缩。nginx 样例在 `/_helper/` 里另开了 gzip 作为补充，但 `gzip_types` 刻意不含 `application/json`，所以管理 API 与 `/session` 的 JSON 在入口处同样不压缩；响应已带 `Content-Encoding` 时 nginx 会跳过，不会二次压缩。使用前必读另有两条规则：内置插图随脚本的 `?v=` 同样长期缓存；管理员上传的图片按随机 ID 以 `private, max-age=31536000, immutable` 缓存（ID 对应的内容不会改变，换图会得到新 ID），教程正文每次带 `ETag` 向服务器校验，未修改时只返回 304，所以改动、关闭、撤销免登录后下一次打开立即生效。管理员移除某张图后，已看过它的浏览器仍可能保留旧副本，但图片 ID 只能从已鉴权的文档里得知。更换镜像后哈希随内容变化，`?v=` 随之改变，缓存自动失效，无需手动清理。不需要配置 CDN；如果前面有 CDN，它必须尊重 `Vary: Accept-Encoding`。

### 可选：分享免登录的使用前必读

管理台「功能与菜单 → 使用前必读」启用并放在用户端后，可另行打开「允许免登录访问」（默认关闭）。先检查所有章节及配图是否已脱敏，再将卡片上的 `https://sub2api.example.com/_helper/guide` 公开链接分享给访客。原有 `/_helper/` 分流已覆盖该页面，不用启用网页注入或修改上游菜单 URL。登录按钮指向配置的 sub2api 公开地址下的 `/login`；只配置了内网服务地址时，请设置 `SUB2API_PUBLIC_URL`，否则只显示登录说明。

该入口不经过上游的登录路由。如果站点只供内部使用，请保持关闭。开放后，建议在可信反向代理上按客户端 IP 对公开接口限流。如入口另有全站认证，按需允许访客 GET `/_helper/guide`、`/_helper/api/public/guide`、`/_helper/api/public/guide/images/{id}` 及所需的 `/_helper/static/` 资源，不要放开管理台、门户或其他 API。代理和 CDN 须尊重 `Cache-Control: no-store`，不得缓存公开页面、正文和上传图片。建议用无痕窗口验收：公开后应能读五章，关闭后重新请求应返回 404。

### 设置价格比较基准

「可用模型」与「模型价格统计」共用数据库旁 `price-catalog-*.cache` 中上次校验通过的公开价格目录。正常 6 小时内不重复下载；过期先返回缓存并标注上次核验时间，再后台刷新。网络失败或文件校验失败不清除旧价，5 分钟后才重试。默认价格源在首次安装、数据卷未带缓存或缓存损坏时，立即使用随镜像提供、已固定 SHA-256 的公开目录，并显示「内置参考价」及快照日期；后台取价成功后自动切回在线核验目录。自定义源只用自己的已核验缓存，不混入默认价。只有完全没有可信目录才报「参考价暂不可用」；目录里没有对应单价则显示「未收录参考价」。若只有人民币估算无法计算，检查该行显示的缺失项（如汇率或某类 Token 单价），不必重建缓存。Helper 服务日志按网络、HTTP、校验或格式分类记录刷新失败，不输出源地址或响应体。缓存按来源隔离，不含凭据、用户用量或账单，也不代替网关的分组权限判断。

在「站点经营 → 成本与定价 → 价格比较基准」填入**每元对应的站内额度**和**每美元对应的人民币金额**。两项均为正数，没有默认值，不抓取汇率。这两项用于用量比较和新录入的成本换算；美元流水使用入账时的美元汇率。它们不改变上游充值或历史扣费。价格页分别计算本站与参考金额；缺少一侧的数据不隐藏另一侧。只有双方都可比才给出人民币价差。

验收时选一个按量分组：本站折算价 = `actual_cost` ÷ 每元额度。表里的「官方定价」是美元/百万 Token；「官方标准价」是各类 Token 数分别乘对应官方定价，除以一百万后相加，再按汇率折合人民币。缺汇率时只列可计算的美元总额。本站折算减参考价为负表示比参考价便宜，不表示亏损。公开库与管理员补录的参考价分别汇总；某类已使用 Token 缺价或数据无效时整行不计入。价格统计只提供启用中的公开按量分组，普通用户还须有该组访问权；不能通过不选分组混入订阅或专属用量。可用模型页的分组授权与此独立，不受这项筛选影响。`cost` 是站内计费基数，`account_cost` 是上游账号记账成本，都不是现金，不能拿来判断盈亏。

**升级时核对展示范围：** 「模型价格统计」放在用户端后，有权查看该分组的所有登录成员都能看到与管理员相同的月费、订阅平台原价汇总、各组分摊和回本计算。旧版关闭过分组回本卡或经营明细的分组也一样，不要求成员绑定密钥。如需只向管理员展示，请在升级前把整个「模型价格统计」菜单切换到管理员端。编辑分组成本仍需管理权限。

**核对一行“比官方便宜”的结果：** 在「本站折算价」「与官方比较」「官方定价」或「官方标准价」的数值上悬停、键盘聚焦或点按，查看计算明细和价格来源。比如扣了 72 额度，每元 10 额度，本站折算 `72 ÷ 10 = ¥7.20`，不再乘倍率；参考的是同一批用量：100 万输入 Token 按 US$1/百万、6.25 万输出 Token 按 US$4/百万，合计 US$1.25，再以 ¥7.20/美元折算为 ¥9.00。预计节省 `9.00 − 7.20 = ¥1.80`，百分比的分母是参考价 `1.80 ÷ 9.00 = 20%`。页首以可比行的总差额除以总参考额，不是各行百分比的平均。上游表里带 `$` 的站内扣费是额度，不是已付美元；“每元额度”不要填成“每额度多少元”。差距较大时先核对兑换方向、参考来源、模型和四类 Token 单价，再对照实际充值和订单。按模型汇总的数据不能还原逐次请求的所有定价条件，也不能单凭价差推断补贴、利润或个人实付。

新增补录价时，`GET /pricing-models` 的候选来自近 366 天用量、启用分组的模型清单和已有补录，排除已有公开价的模型。清单不完整时可从已读到的候选中选择；价格库不可用时不能在界面新增，仍可编辑原条目。成本项只在「运营流水」管理。新成本项输入实际原币金额与币种（人民币或美元），由 Helper 根据保存时的基准折合站点额度。按日成本必须有日期；一次性付款在填写实际付款日期后入账，重复保存不会多记。月费未启用定期、且没有支付日期时只作预算。需要每月记一笔固定支出时，选好公开分类并打开「每月自动记账」，核对下次日期和原币金额即可；不需要每月再填付款日期。旧版仅有站点额度的成本项会列在运营流水的成本清单中：确认真实原币金额和付款日期后再入账，不用重新填写整条记录。

**固定月费示例：** 按站点时区，12 月 3 日新开每月 1 日记账，首期是 1 月 1 日；设为每月 15 日，首期是 12 月 15 日。每月 31 日遇短月取当月最后一天，下个月恢复原日号。已有本期关联付款时不会再记一笔。修改未来金额、类别或停止计划，不会重算历史分录。请核对平台实际扣款，特别是订阅已取消或价格有变化时；Helper 只在本地登记。

**固定年费示例：** 6 月 15 日已登记 ¥1,200 年费，开启「每年自动记账」、选择 6 月 15 日并把未来金额改为 ¥1,500。旧付款保留，从下一个未入账的续费年度起，每年只记一笔 ¥1,500，不按月分摊。2 月 29 日在平年取 2 月 28 日，闰年恢复 29 日。跨过到期月份的漏期需要人工核对，不按今天的汇率补旧账。

**分类可见性：** 选择「官方订阅」「服务器」等预设分类，或新建适合对访客公开的分类。开启用户端「站点收支公开」后，公开类名会出现在该期间的图和明细中。不要把账号、订单号、私有成本名称或其他不应公开的信息写入类名。新记「官方订阅」要选公开的订阅平台。用户看到例如「官方订阅 · OpenAI」或「官方订阅 · 智谱 GLM」，还会看到备注（包括成本项名称）。请把私有编号填在凭证字段，不要写入备注。旧订阅没有记录平台时显示「平台未记录」，可由管理员核对后补选；不从备注或成本名称猜测。

**官方订阅的双币明细：** 如果该笔支出以美元记账，访客可在同一格看到折算人民币和账本保存的美元原额。例如以 US$20.00、汇率 7.20 记账，明细显示 ¥144.00 和 US$20.00，收支汇总只计 ¥144.00 一次。以人民币登记、或历史分录没有美元原额时，不反推美元；其他支出的原币信息不公开。定期分录的美元数同样取自当期记账快照，不代表已核实平台扣款。

### 记账和订单核对

1. 绑定上游后打开「站点经营 → 运营流水」（`/_helper/setup#operations`）。新旧库均不会在启动时同步订单、导入预算或自动公开流水。先在管理台记账，核对无误后再到「功能与菜单」上线「站点收支公开」（原「运营流水」）。默认关闭、位置预设为管理员端；切到用户端前确认愿意展示每笔日期、已知时分、分类、金额及备注。新增手工收支和首次登记成本付款时，支付时间留空自动填入保存当刻的站点当地时分，不改变所选日期。补录历史交易时如知道准确时间，请手动填写。导入和订单同步按交易时间换算，不用录入时间替代。旧账没有可靠支付时间时仅显示原日期。两种嵌入位置都是只读的，管理员也须通过 Helper 管理台鉴权才能记账。
2. 未开在线支付或收付款发生在线下，点「记一笔」，按实际收付款的当地日期填写人民币或美元原币金额。美元按当时设置的汇率四舍五入到人民币分；更改基准不会重算旧账。购买年订阅按付款日记一次支出，不拆成十二笔。开在线支付的站点可点「同步订单」；这是管理员触发的只读全表检查，不会充值、兑码、退款或更改上游余额。订单收款记用户支付毛额；实际手续费另记支出。预计会被同步的充值不要先记成无关联的手工收入，系统不能根据相似金额认出线下录入的同一笔。
3. 在「待核对订单」处理币种、收款状态或金额无法确认的记录。用支付凭证核实**实际人民币金额**再关联原订单补记，不用到账额度或汇率猜测收入。退款保留原收款；仅在款项实际退回后按退款日登记支出，填本次退款的私有凭证编号（不是原订单号）。可分次登记，每次凭证不同，累计不超过已确认实收。请求退款或处理中并不等于已付款；确认无需入账时记录核对原因，不虚设一笔支出。
4. 核对选定月/年的分类和已记账净现金流。图和合计取全期间的有效记录，不受明细翻页影响；「待核对」是全站订单状态，不是某个月的退款金额。同步失败时看最近**完整**同步日期，保留其后的手工账和原有实收，不把错误当作零收入。支付明确关闭后仍保留旧订单和截止日期。
5. 填错的手工记录可填写原因更正或作废；作废后退出合计，但保留原记录和历史。自动收入不能直接改金额、日期或关联订单，要改时先核对关联退款，再作废并关联原单按实收重记。同期已记账净现金流反映的只是已记录的现金流入减流出，不等于利润，也不能据此判定站点的法律性质。

**导入支付宝和微信账单：** 在「运营流水 → 导入账单」上传原始交易明细 CSV 或支持的单工作表 XLSX。预览本身不记账。先看预览状态，只勾选属于本站的收支，再点「确认入账」。点单助手按行读取「订单状态」：已完成行的收入为「商品金额（元）」（单价）乘「商品数量」，同单商品合计一次，不要求重填金额。未完成行不作收入。不支持的表头不会猜测解析，不保存原始文件。已导入的相同交易不能再次入账，跨来源同日同额的疑似重合记录需另行核对。单文件最多 4 MiB、2,000 行明细；超限请缩小导出期间。

### 管理页面慢请求

网络饱和时，先在浏览器 Network 的 Timing 面板区分排队、等待首字节与内容下载。同一页面在空闲和高峰时分别记录路径（去掉查询串）、耗时、传输字节和 `Content-Encoding`，对照服务端响应时间。上游启用 `ENABLE_SERVER_TIMING` 时，在管理员请求上可进一步看 `Server-Timing`；`/_helper/api/portal/` 自带 `app;dur=…`。不要转发含 Cookie、JWT 或完整响应的 HAR。

- 管理侧栏首次挂载会异步查更新。v0.2.30 上游成功后可缓存 20 分钟，GitHub 不通时失败不写缓存，整页重载可能再次等待 30 秒。该请求的总耗时不等于页面被阻塞的时间。「运行与系统 → 兼容性与审计 → 跳过自动检查更新」按站点保存，默认关；开启后 Helper 定时任务继续检查本地接口，不调 `/system/version` 或 GitHub。原站要另外在**原入口**接入[可选精确规则](update-check.md)，不能将管理 API 发给后面的 `sub2api-web`。不安装规则时原站照旧。手动检查不跳过。
- 原站多个栏目各自请求 `groups/all` 填筛选器；启用分组与含停用分组的查询不能互换。`settings` 可能被其他管理员、设备或菜单同步改变；不能把完整管理设置长期存在浏览器、仅靠本地保存按钮失效。原站账号列表已支持轻量模式，自动刷新能用 ETag，304 仍可能需要上游查询。Helper 不截获或缓存这些接口。应先按实际瓶颈排查，不要为缓解带宽把整个管理 API 或模型流开启共享缓存。
- Helper 的账号行只在本批可能有定时标识时才读上游账号目录；运行页的账号计数独立加载。价格、排名、流水页由各自数据接口直接验证权限，省去一次 `/modules` 和对应的上游鉴权读取。

## 4. 可选 Beta：网页注入

原生邮件、定时按钮和顶部活动条需要两个开关：Helper 的 `HELPER_NATIVE_UI=true`，以及 Nginx 的 `set $helper_injection_enabled 1;`。更改环境变量后重建 Helper 并保留数据卷。默认两者均关闭，原站不依赖 Helper。

在「账号与分组 → 营销活动」填写横幅后，所选分组全部确认生效时，已注入的原站顶层页面在侧栏与吸顶导航上方展示全宽文案和倒计时。面向所有登录用户，不限活动分组；需要 `session_binding_enabled` 明确关闭。横幅单独选色，不随 Helper 主题色改变。后台限时调价和分组描述同步本身不依赖页面增强，详情见[账号与分组](features.md#账号与分组)。

sub2api 使用 History SPA。从 `/`、`/login` 或其他页面首次加载后，切到 `/admin/accounts` 通常不会再请求 HTML。若希望从任意页面首次进入后站内跳转都能增强，就要覆盖所有 SPA 首次文档入口。对于要求保持 API/模型流量原入口不变的 Kubernetes Ingress，可只放行第 6 节列出的页面地址；从其他页面进入时需在目标页刷新。Helper 仅对含 `id="app"` 容器及 `/assets/` 模块脚本标记的原站 shell 注入，任意 HTML、错误页或文件不作为 SPA 增强。

样例仅分流 GET、Accept 含 `text/html` 或 `application/xhtml+xml`、且不属于 API/网关/静态文件的请求。`Sec-Fetch-Dest` 必须为空、`document` 或 `iframe`；有 Upgrade 或 WebSocket Key 的请求直连原站。HTML 的 `q=0` 保守地禁用本次注入，即使另一个 HTML 类型权重非零。只有符合条件的文档 GET 的 `404/502/503/504` 会回原站；关闭 Helper 注入的 404 也回退。连接超时 1 秒、读取超时 3 秒。没有 HTML Accept 的老客户端直接获得原页面，不保证显示按钮。

`/api/v1/`、模型 POST、SSE、WebSocket、上传与静态文件仍直连原站，不因 Helper 失败自动重试。原站认证和登出保持原路由。网关不只有 `/v1/`：样例也排除 `/v1beta/`、`/backend-api/`、`/antigravity/`、`/responses`、`/chat/completions`、`/images/*`、`/videos/*`、语音、搜索和视频任务根别名，按已审阅的 v0.2.24 `routes/gateway.go` 维护。上游增加路由时重新核对；保留流式、Upgrade 和 `proxy_next_upstream off`。

原生按钮在浏览器里追加到原站操作列，不替换官方控件。账号「定时」、用户「邮件」、分组「编辑接入指南」都要求当前原站管理员身份。用户在 `/keys` 点原「使用密钥」后，Helper 用本人的 JWT 核实该密钥的归属和当前绑定组，在原弹窗的教程区域显示该组指南。指南只存于 Helper 数据卷，旧版纯文本保留为说明。「补充」保留官方教程，「替换」只切换教程区域，不改弹窗外壳或主站源码。未配置、读取失败或不能确认弹窗和行 ID 时，保留官方界面。显示及复制均不会执行模板中的命令；浏览器在展示需要密钥的代码时会用本人 JWT 向同源 `/api/v1/keys/:id` 读取当前密钥，填入后的代码切勿转发。不要把真实密钥写入共享模板或截图。使用前必读和接入指南的图片上传上限为每张 2 MiB；如有外层代理，请确保其请求体限制不低于此值。上传图片保存在 Helper 数据库，按站点和使用范围授权，不需要额外挂载公开图片目录。当前要求 `session_binding_enabled` 明确关闭；启用或读不到时停止增强操作，不修改此设置、不强行验证可能撤销会话的 JWT。可继续用独立管理页面。注入保留上游 CSP 和 nonce；没有可靠行 ID 时不猜测目标。上游调整表格结构后，新增按钮可能暂时不显示，需要重新适配和验证。

开启增强后，首次打开页面的 HTML 会多经过一次 Helper；原站登录 API、管理 API、模型请求和流式连接仍直达 sub2api。Helper 不可用时，入口会回到原站，首次加载 HTML（例如首次打开登录页或后台页）可能多等一个连接或读取超时，但登录提交和业务 API 不经过 Helper。

隔离验收应覆盖：首页/登录页再进账号列表、直接打开列表、前进后退与刷新、静态资源；停止 Helper 后登录、用户管理、模型 POST、SSE 和 WebSocket 仍可用。仓库测试使用真实 Nginx、当前镜像与假上游，无真实 Key、无付费模型调用：

```sh
python3 tests/ingress_smoke.py "$HELPER_IMAGE"
```

这不是 ZJLAB 现场验收。长期若上游提供稳定的脚本加载和行扩展接口，可去掉 HTML 层，仅保留 `/_helper/`。当前插件配置 iframe 不提供原列表行扩展。

## 5. 回切与旧菜单

将 Nginx 的 `set $helper_injection_enabled 0;` 后检查并重载，新文档立即走原站，无需先重启或停 Helper。已打开的 SPA 标签页需完整刷新才能移除脚本。彻底撤掉接入时可移除 `/_helper/` location，保留其他原站路由。

入口回切不等于业务回滚。**停用、降级或更换数据卷前，先在「账号与分组 → 营销活动」结束活动并确认各组已恢复。** 已写入上游的活动倍率不会随 Helper 停机而撤销，恢复依赖原数据库和同一站点的管理写权限。规则仍可运行；停止容器只停止未来执行，不恢复已修改的可调度状态、邮件或余额，也不撤销已发出的模型请求。停规则应按业务语义操作，不能因页面回切重复奖励。保留 `/data`，不要删除数据卷来重置结算记录。

仅从旧独立域名迁移、仍在使用 `/features/benchmark`、`/features/pricing`、`/features/ranking` 的站点，才需要重新同步功能菜单，把这些历史链接更新为 `/_helper/features/...`。迁移时可显式开启 `HELPER_LEGACY_ROUTES=true`，并在 Nginx server 中临时增加三个**精确**别名：

```nginx
location = /features/benchmark { proxy_pass $helper_origin$request_uri; }
location = /features/pricing   { proxy_pass $helper_origin$request_uri; }
location = /features/ranking   { proxy_pass $helper_origin$request_uri; }
```

确认菜单同步后删除别名并关闭 legacy。不要扩大为整个 `/features/`、`/api/` 或根路径代理。旧书签改为新 `/_helper/` 入口。

## SMTP、数据与升级

邮件默认跟随 sub2api 后台的 SMTP 设置，Helper 自己的环境变量只在 sub2api 未配置 SMTP 时作为回退。管理 Key 不能替代凭据：sub2api 管理 API 不导出它保存的 SMTP 密码，需要账号登录的 SMTP 要由管理员在 Helper 再填一次密码。

**跟随 sub2api（默认）**。每次发信前用管理 Key 读取 `smtp_host`、`smtp_port`、`smtp_username`、`smtp_from_email`、`smtp_from_name` 与 `smtp_use_tls`：

- `smtp_username` 为空（无需登录）时直接可用，什么都不用填。
- `smtp_username` 非空时，在管理台「用户运营 → 邮件服务」填写 sub2api 后台使用的同一个 SMTP 密码。密码用数据卷中的主密钥加密保存，并与当前的主机和账号绑定；sub2api 后来改了主机或账号会提示「SMTP 密码与 sub2api 当前的 SMTP 账号不匹配」，需要重新填写。「清除」只删除 Helper 保存的这份密码。
- 「保存并测试连接」先保存密码，再测试连接和登录，不发送邮件。输入框留空时只测试当前生效的配置（已保存的密码、遗留变量或无需登录的服务器）；仅端口改变不需要重新填写。
- 读取上游设置失败，或设置不完整时，邮件暂停，**不会**改用 Helper 环境变量。

**遗留回退变量**：仅当读到的 sub2api SMTP 主机与发件人都为空时（旧版 sub2api 不返回这些字段也算），整组使用以下配置，不与上游字段混用：

```dotenv
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=
SMTP_TLS=starttls
```

仅支持 `starttls` 或 `ssl` 并验证证书；配置 host 必须提供 from。环境变量只在容器启动时由 `Config.from_env()` 读取一次，之后不再重读：修改 Kubernetes ConfigMap/Secret 或 Docker Compose 的环境变量后，必须重新创建 Helper 容器才会生效，例如 `kubectl rollout restart deployment/sub2api-helper`；compose 部署执行 `docker compose up -d --force-recreate --no-deps helper`（`helper` 是 [compose.yaml](../compose.yaml) 中的服务名，带上服务名与 `--no-deps` 以免连带重建同一 compose 项目里的原站）；按第 2 节用 `docker run --env-file .env` 启动的容器不会读取 `.env` 的后续修改，需先 `docker rm -f sub2api-helper` 再重新运行。此回退沿用环境变量里的密码，管理台不能改写或绑定它；发件人名称为空。

**TLS 与投递结果**。使用上游设置时，仅 `smtp_use_tls=true` 且端口为 465 时使用隐式 TLS，其余组合均强制 STARTTLS。两种模式都校验证书，握手失败不会登录或发信。连接测试不投递邮件；要验证送达，请向测试邮箱发信。闲置提醒的规则预检失败不写用户台账；投递前确定失败时退避 15 分钟。邮件正文可能已被服务器接收而结果不确定时，保留待人工核对记录，不自动重发或禁用。

**测试提醒不是自动提醒的试运行。** 在「用户运营 → 闲置用户提醒规则」点规则行的「测试邮件」，或在「运行与系统 → 备用管理 → 用户维护」点用户行的「测试提醒」。先选已保存的规则与受控收件人，再确认发送。管理 API `GET /users/{id}/reminder-preview?rule_id=N` 仅预览；`POST /users/{id}/reminder-test` 发送与定时任务同模板的真实邮件。收件地址或邮件内容变化时须重新预览；投递失败不更新标记，结果不确定时先查收件箱或 SMTP 日志，不要直接重发。`GET /reminder-marks` 只列每位用户最后一次确认发送的测试记录；即使规则已暂停或用户未闲置也可测试。测试不读写自动规则台账、不触发禁用，也不阻止之后的自动提醒。

**升级提示**。旧版本只读 Helper 环境变量。升级后，只要 sub2api 后台配置了带账号登录的 SMTP，发信就改为跟随 sub2api，旧的环境变量不再生效，邮件服务会显示「尚未在 Helper 填写 SMTP 密码」直到填好；期间闲置提醒只记录原因、不发信也不禁用。

管理台「用户运营 → 邮件服务」显示当前来源（跟随 sub2api 或使用 Helper 环境变量）与固定的原因文案，不显示主机、发件人或凭据。

`/data` 保存计划、规则、审计、结算去重、画廊、定价与成本设置、运营流水（含订单关联、公开备注、凭证编号和更正历史），以及分别加密的管理 Key、SMTP 密码和已发送邮件的内容快照。仅用环境变量配置时，保存邮件快照也需要配套密钥。备份按私有账目保护，不要当作门户的脱敏数据分发。主密钥在数据库旁 `.key` 文件中，备份整个卷和权限，并保护 `.env`。停 Helper 后可复制卷再启动，原站不受影响。恢复数据库与对应密钥，确保 UID/GID `10001:10001` 可读写、密钥 `0600`。密钥丢失不能通过重新生成恢复。

升级前记录源码 SHA、镜像 ID 并备份数据，使用同一网络、环境和卷重建单实例。切旧镜像前也备份，不假定旧版理解新版数据。发布与上游审阅见 [发布说明](releases.md)。

### 管理台改版升级与回退

适用于从正式镜像 `0.2.33` / `v0.2.33` 或上一版逐提交镜像 `sha-e69981d68f78f16c640a0fbd04ee3db185c8d7a2` 升级到本次管理台改版。**不需要执行迁移 SQL、重建数据库、重新绑定管理 Key 或重填 SMTP 密码**。未改动上游地址和公开域名时，也不需要重配 Nginx、重新同步 `/_helper/features/` 菜单或重建规则。更早的版本仍请核对[画廊配置迁移](#画廊配置迁移)、[旧菜单](#5-回切与旧菜单)和 SMTP 设置。

1. **换镜像前**：记录旧镜像标签和 digest，保存草稿，等画廊生成结束，避开营销活动启停和月奖结算时段。停旧实例后，备份整个 `/data`（含 `helper.db`、配套 `helper.db.key` 及卷权限），再按原环境和原卷启动一个新实例。不要让两个版本同时写库。使用本次 CI 的 `sha-<完整提交 SHA>`（仅 `linux/amd64`）；正式版标签不变，健康检查仍报 `0.2.33`，请用镜像标签或 digest 区分。Helm 部署要同步更新 values 中的镜像引用。
2. **更新后**：确认 `/_helper/healthz` 正常，完整刷新原站和管理台，不只刷新 iframe。旧的营销活动和分组描述同步预览令牌随重启失效，未确认的操作需重新预览；若已点过确认，先查活动列表或原站状态，不要盲目重提。已有活动保留原文案、主题和到期恢复逻辑，重启后重新核实倍率才展示横幅。新横幅模板不会改写旧活动。站点主题默认青绿，选择后写入原 `settings` 表。
3. **核对入口**：[管理台导航](features.md#管理台导航)已调整。更换 Key 和退出会话在「运行与系统 → 运行概况」，SMTP 在「用户运营 → 邮件服务」，访问域名和同步在「功能与菜单 → 菜单访问地址」。如需恢复「可用模型」的当日迷你图，在「运行与系统」的「今日模型性能」区块点「查看今日性能」（或直达 `/_helper/setup#latency`），等统计完成后刷新模型页。打开运行概况或模型目录都不会触发统计。

**如果从正式版直接升级**：还会包含 `e69981d` 的余额标色变更。已启用的规则按原站自然日，以正的今日总消耗（钱包及订阅，含纯订阅）严格大于钱包余额为准，不再限前 200 名。旧钱包快照不再展示，首次完整扫描后命中人数可能增加；只影响标色，不改变扣费或模型比价。使用受限管理 Key 时核对 `users.read`、`users.balance.read` 和 `dashboard.read`，以及[批量查询限额](upstream-compatibility.md)。已运行 `e69981d` 的站点无需重复调整。

**回退前（重要）**：
1. 先取消预约、结束营销活动并核实各组倍率已恢复，同时核实没有处于 `needs_review` 的余额兑换订阅订单，再备份当前 `/data`。
2. **禁止在新版产生月度点击领奖快照后直接原库回退旧镜像**：新版月度结算会在 `ledger` 写入 `unclaimed` / `expired` / `forfeited` 等状态（含双冠二选一互斥组），而旧版镜像的 `_run_rewards()` 仅跳过 `done`/`skipped`/`pending`/`needs_review`，若直接用含新版结算快照的数据库启动旧镜像并再次触发同月结算，旧镜像可能把 `unclaimed`、`expired` 或 `forfeited` 误当成待直接发放项自动入账甚至导致双冠双发！如确实必须降级，须先在管理台停用月度奖励规则，或在停机核对原站余额历史后仅回退到升级前留存的 `/data` 备份（绝不用旧库盲目覆盖最新台账，数据库与 `.key` 必须配套）。
3. 旧版本也不复核自动横幅中组名的公开条件，且旧 API 不接受 `banner_template` 与 `economical_enabled` 字段；切回后请完整刷新页面。旧备份不能撤销原站已执行的发信、发奖、扣款、订阅重置或调价，恢复前要逐项核对。

## 6. 生产上线

下面以 Kubernetes 为例。Helper 是旁路服务，与 sub2api 并列运行，不在模型转发链路上。上线顺序和验收标准同样适用于 Docker 部署。

### Helper 故障时的影响

入口只把 `/_helper/` 交给 Helper；开启网页注入后，再增加一类页面导航的 HTML 请求。其余流量始终直达 sub2api。

| 场景 | Helper 不可用期间 |
| --- | --- |
| 模型请求、管理 API、SSE、WebSocket、上传、静态文件 | 不经过 Helper，停止或卡死都不受影响 |
| 自定义菜单的三个页面、`/_helper/setup` | 打不开，恢复后即正常 |
| 原生行按钮 | 按钮消失，原站页面照常使用 |
| 启停时段规则 | 暂停核对，参与调度状态停留在最后一次设置：窗口结束不会自动关闭，窗口开始也不会自动开启。靠时段开启的账号在这段时间保持关闭，所属分组可能没有可用账号；靠时段关闭的账号则持续参与调度。恢复后约 30 秒内按当前时间纠正 |
| 闲置提醒 | 暂停，恢复后继续检查 |
| 月度奖励 | 暂停。自动模式在结算月的次月内恢复时，首次核对即补结；审核模式需要手动执行。发放记录带幂等保护，不会重复入账；结果不确定的发放保留待人工核对，不会自动重发 |
| 开启网页注入，且 Helper 无响应 | 首次加载页面外壳要等到 nginx 的读取超时（样例为 3 秒）才回到原站；连接不上时约为连接超时 1 秒。健康检查也失败时，存活探针约 30 秒内重启容器 |

依赖启停时段或奖励规则的部署，应给 `/_helper/healthz` 配置告警。生产环境不需要原生行按钮时保持 `$helper_injection_enabled 0`，Helper 的任何故障都不会触及原站的页面加载。镜像更新和修改环境变量都采用 `Recreate`：旧 Pod 先退出，新 Pod 就绪前 `/_helper/` 不可用，时长取决于镜像拉取与启动，影响同上表。

### 作为 extraDeploy 部署

sub2api Helm chart 的 `extraDeploy` 接受一组 manifest。Helper 需要一个 Deployment、一个 Service 和一个数据卷。`extraDeploy` 是一个列表，Helm 不会合并列表：下面的两项要追加到已有列表里，并保留其中已有的对象，否则它们会在升级时被删除。数据卷单独创建一次，不放进 `extraDeploy`。

```sh
kubectl -n SUB2API_NAMESPACE apply -f - <<'EOF'
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: sub2api-helper-data
spec:
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 1Gi
EOF
```

把下面两项追加到 sub2api values 的 `extraDeploy` 列表，替换镜像、sub2api 的 Service 地址和公网域名：

```yaml
extraDeploy:
  - apiVersion: v1
    kind: Service
    metadata:
      name: sub2api-helper
    spec:
      selector:
        app: sub2api-helper
      ports:
        - name: http
          port: 8080
          targetPort: http
  - apiVersion: apps/v1
    kind: Deployment
    metadata:
      name: sub2api-helper
    spec:
      replicas: 1
      strategy:
        type: Recreate
      selector:
        matchLabels:
          app: sub2api-helper
      template:
        metadata:
          labels:
            app: sub2api-helper
        spec:
          automountServiceAccountToken: false
          securityContext:
            runAsUser: 10001
            runAsGroup: 10001
            fsGroup: 10001
            fsGroupChangePolicy: OnRootMismatch
            seccompProfile:
              type: RuntimeDefault
          containers:
            - name: helper
              image: ghcr.io/aaronyang0628/sub2api-helper:<标签> # 例如 v0.2.24，或 sha-<完整提交 SHA>
              ports:
                - name: http
                  containerPort: 8080
              env:
                - name: SUB2API_URL
                  value: http://sub2api.SUB2API_NAMESPACE.svc.cluster.local:8080
                - name: SUB2API_PUBLIC_URL
                  value: https://sub2api.example.com
                - name: HELPER_PUBLIC_URL
                  value: https://sub2api.example.com
                - name: HELPER_NATIVE_UI
                  value: "false"
                - name: HELPER_LEGACY_ROUTES
                  value: "false"
                - name: TZ
                  value: Asia/Shanghai
                # 邮件默认跟随 sub2api；需要登录时在 Helper 管理台「用户运营 → 邮件服务」填写密码。
                # 以下是遗留回退变量，仅在成功读到上游主机和发件人都为空时整组使用。
                # SMTP_USER 与 SMTP_PASSWORD 用 valueFrom.secretKeyRef 注入，不要写进 values。
                # 环境变量仅在容器启动时读取，修改 Secret 或 values 后需重新创建 Pod（kubectl rollout restart deployment/sub2api-helper）。
                # - name: SMTP_HOST
                #   value: smtp.example.com
                # - name: SMTP_PORT
                #   value: "587"
                # - name: SMTP_TLS
                #   value: starttls
                # - name: SMTP_FROM
                #   value: helper@sub2api.example.com
                # - name: SMTP_USER
                #   valueFrom:
                #     secretKeyRef:
                #       name: sub2api-helper-smtp
                #       key: username
                # - name: SMTP_PASSWORD
                #   valueFrom:
                #     secretKeyRef:
                #       name: sub2api-helper-smtp
                #       key: password
              resources:
                requests:
                  cpu: 50m
                  memory: 96Mi
                limits:
                  cpu: 500m
                  memory: 384Mi
              readinessProbe:
                httpGet:
                  path: /_helper/healthz
                  port: http
                periodSeconds: 10
                timeoutSeconds: 1
              livenessProbe:
                httpGet:
                  path: /_helper/healthz
                  port: http
                initialDelaySeconds: 10
                periodSeconds: 10
                timeoutSeconds: 1
              securityContext:
                runAsNonRoot: true
                allowPrivilegeEscalation: false
                capabilities:
                  drop: [ALL]
              volumeMounts:
                - name: data
                  mountPath: /data
          volumes:
            - name: data
              persistentVolumeClaim:
                claimName: sub2api-helper-data
```

- 镜像标签只是占位。Release 镜像只包含发布该版本时的内容；要上线的改动如果还没有随新版本发布，就用对应提交的 `sha-<提交 SHA>` 镜像，把标签或 digest 写进 values。导入到某个节点的本地镜像（例如 `localhost/sub2api-helper:*`）只能在那个节点上使用。
- `SUB2API_URL` 填 sub2api Service 的集群内地址（`<Service 名>.<命名空间>.svc.cluster.local:8080`），不带 `/api/v1`。两个公网地址填浏览器访问 sub2api 的域名。
- 保持 `replicas: 1` 和 `Recreate`。SQLite 与后台任务只支持一个实例，滚动更新会让新旧 Pod 同时挂载数据卷。因此改环境变量（例如把 `HELPER_NATIVE_UI` 设为 `true`）和换镜像一样是一次维护窗口：旧 Pod 先退出，新 Pod 就绪前 `/_helper/`、自定义菜单和后台任务都不可用，影响见上表，时长取决于镜像拉取与启动，不要按固定秒数估计。
- 管理 Key 建议部署后在 `/_helper/setup` 绑定，加密保存在数据卷里。也可以用 `valueFrom.secretKeyRef` 注入 `SUB2API_ADMIN_KEY`；SMTP 的账号和密码同理，放进 Secret，不要写进 values。
- 镜像写进 values 后执行 `helm upgrade`。`kubectl set image` 能临时生效，但下一次 `helm upgrade` 会改回 values 里的值。
- `HELPER_NATIVE_UI=true` 只在同时开启入口注入时才有意义，见下文「入口分流」和第 4 节。

### 入口分流

沿用第 3 节的 nginx 样例，改三处：

- 两个 origin 改为集群内的 Service 地址，例如 `http://sub2api.SUB2API_NAMESPACE.svc.cluster.local:8080` 和 `http://sub2api-helper.SUB2API_NAMESPACE.svc.cluster.local:8080`。
- 在 `http` 层加上 `resolver <集群 DNS 地址> valid=30s ipv6=off;`。配合变量形式的 `proxy_pass`，nginx 在 Helper Service 没有 endpoint 时也能启动和重载。
- 其余保持不变：`location ^~ /_helper/` 指向 Helper，`proxy_next_upstream off`，`/_helper/` 不记录带 query 的访问日志，因为菜单链接里带有用户的 JWT。Helper 容器自身已关闭 access log。

使用 Kubernetes Ingress 时，为同一个主机增加一条 `/_helper` 前缀路由到 Helper Service，其余路径保持原样。仓库的隔离冒烟只覆盖自带的 nginx 样例。

**Ingress 后开启网页注入。** Ingress 直接把请求转给 sub2api 时分不出「文档 GET」，第 3 节的写法不能照搬。仓库另有一份放在 Ingress 后面的 nginx 样例 [deploy/nginx/sub2api-behind-ingress.conf](../deploy/nginx/sub2api-behind-ingress.conf)，配套的 ConfigMap、Deployment 和 Service 在 [deploy/k8s/sub2api-web.example.yaml](../deploy/k8s/sub2api-web.example.yaml)，ConfigMap 内嵌的就是这份 conf，按现场改两个 origin 和 resolver。服务名是 `sub2api-web`，只接收 Ingress 明确列出的页面地址：

| 请求 | Ingress 规则 | 去向 |
| --- | --- | --- |
| `/_helper/` | 现有的前缀路由，不改 | Helper |
| `/login`、`/keys`、`/admin/accounts`、`/admin/users`、`/admin/groups`、`/admin/announcements` | 新增六条 `pathType: Exact` | `sub2api-web`：文档 GET 交给 Helper 注入；不是文档请求，或 Helper 返回 404、502、503、504 时回到 sub2api |
| 其余全部路径：`/`、其他页面（含带尾斜杠的写法）、`/api/`、模型网关、SSE、WebSocket、静态文件 | 现有的 `/`，不改 | sub2api，与接入前相同 |

**不要把 `/` 的后端换成 `sub2api-web`。** sub2api 未设置 `SERVER_TRUSTED_PROXIES` 时不信任任何代理：取客户端地址的环节看到的是 TCP 对端，原样复制 `X-Forwarded-For` 改变不了它（v0.2.24 里 API Key 访问控制与会话绑定在默认开启的旧版兼容开关 `security.trust_forwarded_ip_for_api_key_acl` 下仍直接读取转发头）。API 和模型请求一旦经过 web nginx，sub2api 看到的对端就从 Ingress 控制器变成这个 Pod。因此 Ingress 只按页面地址放行，web nginx 也只接受这几个页面和 `/_helper/`，其他路径一律返回 404：被误配成全站代理时 API 会立刻报错，而不是悄悄换掉对端。API、模型请求和其他页面根本不经过 web nginx；只有这六个地址上最终回到 sub2api 的请求（非文档请求和回退）对端是 web nginx。

把下面六条追加到现有 Ingress 同一主机的 `rules[].http.paths`。`tls`、annotations、主机名、`/_helper` 和 `/` 都保持原样：

```yaml
- path: /login
  pathType: Exact
  backend: {service: {name: sub2api-web, port: {number: 80}}}
- path: /keys
  pathType: Exact
  backend: {service: {name: sub2api-web, port: {number: 80}}}
- path: /admin/accounts
  pathType: Exact
  backend: {service: {name: sub2api-web, port: {number: 80}}}
- path: /admin/users
  pathType: Exact
  backend: {service: {name: sub2api-web, port: {number: 80}}}
- path: /admin/groups
  pathType: Exact
  backend: {service: {name: sub2api-web, port: {number: 80}}}
- path: /admin/announcements
  pathType: Exact
  backend: {service: {name: sub2api-web, port: {number: 80}}}
```

`/admin/announcements` 用于在原站公告表单中插入投票。用户在已注入的页面上打开铃铛或弹窗可原地投；从未注入的地址进入，公告仍显示站内投票链接。需在「功能与菜单」先启用「公告投票」，用户端投票不要把该菜单设为管理员专用。不要增设 `/api/v1/announcements` 转发。

`Exact` 只匹配写明的地址。请把以下几点如实告诉使用的管理员：

- 带尾斜杠的地址（`/keys/`、`/admin/accounts/`）不匹配，页面由 sub2api 照常打开，但没有按钮。去掉尾斜杠，在写明的地址上完整刷新即可。不要为这种写法把规则改成 `Prefix`，也不要改大小写：web nginx 只接受写明的六个地址，其余一律返回 404。
- 从其他页面冷启动（直接打开 `/`、`/dashboard`、`/admin` 等未列出的地址）时，页面由 sub2api 原样返回，不带脚本。SPA 内部切到五个列表页不会重新加载 HTML，所以没有按钮，要在列表页完整刷新一次。直接打开 `/login` 登录，或直接打开、刷新这五个列表页，则一次到位。
- 同一主机的任一 Ingress 带有 `use-regex` 或 `rewrite-target` 注解时，该主机所有路径都变成不区分大小写的前缀正则（如 `~* "^/keys"`），`Exact` 不再精确：`/keys/`、`/keysX` 这类地址会被送到 web nginx 并得到 404。切流前在控制器 Pod 里执行 `nginx -T`：应看到 `location = /login` 等六条，其 `set $service_name` 为 `sub2api-web`，而 `location /` 的仍是 `sub2api`。确认不了就不要切流。

上线顺序，验收全程只读：

1. 应用 `sub2api-web.example.yaml`，此时没有流量到 `sub2api-web`；`kubectl -n application exec deploy/sub2api-web -- nginx -t` 应通过。如果某个主机的 `/` 已经指向 `sub2api-web`，先改回 sub2api，再滚动这份 ConfigMap，否则该主机的 API 会立刻 404。
2. Helper 设 `HELPER_NATIVE_UI=true` 并重建 Pod。这是共用 Helper 的一次维护窗口，停顿见上文 `Recreate` 的说明；此时原站不受影响，Ingress 还没有路径指向 web nginx。
3. 先不经过 Ingress 核对链路：`kubectl -n application port-forward deploy/sub2api-web 18080:8080`，再执行 `curl -sS -H 'Accept: text/html' http://127.0.0.1:18080/admin/accounts | grep -c '_helper/native.js'`，结果应为 1。不要为此另开域名：新域名需要自己的证书，也不是生产的访问路径。
4. 通过管理该 Ingress 的来源（Helm values、GitOps）追加六条路径；直接手改会被下一次 `helm upgrade` 覆盖。
5. 用真实域名验收：直接打开五个列表页出现按钮；`/login` 登录后切到列表页出现按钮；`/dashboard` 打开后切到列表页没有按钮、刷新后出现，属于预期。在第一跳 Ingress 的上游日志或指标核实：页面入口到 `sub2api-web`，API 和模型路径仍到原 `sub2api` Service；HTTP 状态码不能证明走了哪条路。必要时再用后置 nginx 的 `helper_route` 检查页面注入和回退；不要记录带 JWT 的查询串。
6. 回滚：删除六条路径，之后加载的页面不再注入；已打开的 SPA 标签页要完整刷新才去掉脚本。

Helper 是与生产功能页共用的单副本实例，没有独立的验收实例。验收只做只读请求，也就是打开页面、看按钮是否出现。不要把它缩到 0 个副本来观察故障回退，不要在管理台保存规则、发测试邮件、触发生成或记账，也不要另起一个 Helper 挂同一个数据卷：这些都会改动共享卷上的生产数据。故障与写入测试只在独立环境做。仓库的真实 nginx 冒烟覆盖第 3 节样例的 Helper 停机回退，不直接运行这份 Ingress 样例。

第 4 节要求注入覆盖所有 SPA 首次文档入口。Ingress 上按地址放行做不到这一点，代价就是上面第二条：从其他页面进入列表页时要多刷新一次。

### 上线顺序

隔离验收安排在启用任何规则之前。有条件时先在预发环境完整走一遍。

1. 按第 1 节确认镜像来源，记录提交和镜像 ID。
2. 创建数据卷，把对象追加到 `extraDeploy` 并更新 values。执行 `helm template` 或 `helm diff upgrade`，确认只新增了上述对象、既有资源没有变化，再 `helm upgrade`。等 `/_helper/healthz` 返回 200；健康检查只说明进程在运行。
3. 配置入口的 `/_helper/` 分流并重载。此时原站应与接入前完全一致。
4. 验收隔离：此时还没有启用的规则。在独立的预发环境把 Helper 缩到 0 个副本，确认登录、用户管理、模型请求、SSE 和 WebSocket 仍可用，菜单页打不开属于预期；然后恢复副本。共用的生产 Helper 是单副本，不做缩容，只做只读验收。
5. 打开 `https://sub2api.example.com/_helper/setup` 绑定管理 Key。
6. 在「功能与菜单 → 菜单访问地址」核对域名，修改已有菜单地址时先保存再同步。在「功能与菜单」选择位置并启用需要的页面。刷新 sub2api，分别用普通用户和管理员打开各菜单页。详见[设置菜单地址和主题色](#设置菜单地址和主题色)。
   上线「可用模型」前，确认每个要展示的分组都有一个启用的管理员普通 API Key（画廊用的 Key 即可），订阅分组还需要管理员账号自己持有有效订阅；否则该分组显示「暂时无法读取」，管理员在页面上能看到原因。
7. 保存规则并保持停用，先用「预览 / 执行」核对命中的对象，再启用。月度奖励的自动结算要求规则在月初之前已启用，审核模式需要手动执行。

### 升级与回滚

从 `v0.2.33` 或 `e69981d` 换到新版管理台，先看[本次升级与回退说明](#管理台改版升级与回退)。下面是跨版本的保守操作流程；增建流水表、没有现金账入口等情况仅适用于尚不支持运营流水的更早版本。

> **升级前先核查旧账。**「站点收支公开」会直接显示有效流水的已有及新增备注，包括曾标为「仅管理端」的内容和由成本项自动写入的名称，备注里的个人信息不会被自动遮盖。如不适合公开，请在升级前下线该菜单或把它切换到管理员端，核查后再开放。无需重新保存流水即可生效。
>
> **另查分组月费。** 近 30 天有效的服务器、网络、电费、运维及手续费支出会自动平摊至全部启用的公开按量组。若固定月费已经含这些费用，请剔除重复部分。即使收支菜单未公开，价格页依然会显示各类汇总与本组分摊，不会展示单笔备注。

1. **升级前留一份旧卷。** 记录旧镜像 digest、绑定的上游地址、站点时区及原本启用的任务清单。在旧实例里暂停可能发奖、发信或触发付费请求的任务；再停 Helper（Kubernetes 缩到 0，可用临时 Pod 挂卷）。备份整个 `/data`，含 `helper.db`、存在的 `-wal`、`-shm` 及对应的 `helper.db.key`，保留文件属主、权限。用备份副本验证可恢复后，仅启动一个新实例。升级会增建本地流水表，不导入旧预算，不自动同步订单或开启流水菜单。确认新实例、数据和上游连接正常后，按升级前的清单恢复任务；先核对期间的投递和发奖记录，不手动补跑不确定的任务。
2. **回滚前保留另一份新卷。** 先用新版下线并同步旧版不认识的菜单，暂停相关自动化，然后停实例并完整备份此刻的新版 `/data`。这份卷保留升级期间的手工收付款、退款凭证、更正历史、订单同步记录和发奖去重记录；不要覆盖它，也不要指望从上游订单重建手工流水。
3. **旧镜像只挂升级前备份的副本。** 不让旧版打开新版数据库或修改新版设置（例如 `modules.operations`、`visibility.operations`；更早的版本也不认识 `ranking_admins` 和成本付款字段）。恢复匹配的镜像、数据及密钥，确认 UID/GID 与权限后再启动。恢复旧库不会撤销上游已发放的奖励、邮件或已付的款；重开任务前，用两份备份与上游流水、投递记录逐项核对，结果不确定的操作不要重放。
4. 旧版没有现金账入口。回退期间单独记录新发生的实收实付；再次升级时先核对两段台账，保留升级后及回退期间的更正、凭证和去重记录，不把旧库直接覆盖到新版卷。
