# 搜搜 SOUSOU Telegram Mini App（V1.5）

这是 tg-index-bot 的独立模块。它不启动 Telegram polling，不导入 bot.py，不修改生产数据库，不修改现有机器人命令和定时任务。主站为 Telegram 内部小程序，而非另一个网页搜索平台。

## 已实现：V1.5

- 手机优先中文搜索界面、资源分类、分页、设备本地收藏、我的页面。
- 与现有 PostgreSQL 的 resources / categories 表只读连接；仅显示已批准且分类启用的公开 Telegram 资源。
- Telegram 用户名规范化，同一频道主页/预览/帖子去重。不显示普通网站、私密邀请链接、伪造 Telegram 主机名或者未批准目录记录。
- 通过 Telegram 官方 WebApp SDK 获取 initData；服务端验证 HMAC、有效时间、用户 ID。在非演示模式中，未签名请求返回 401。
- 可选 Tavily Telegram 搜索补充：智能搜索在关键词站内无匹配时触发，用户也可主动切换外部搜索，只保留合法 Telegram 公共链接、剔除数据库屏蔽资源，清晰标注未经审核，不自动入库。默认关闭，开启前先验证配额；暂未接入 VPS 上的 websearch.fast 主接口。
- 收藏只针对目录已收录资源；每次打开收藏重新从目录验证状态，不展示已移除资源。
- 发现页近 7 日热搜及群频道榜。热搜仅聚合固定公开主题和已收录分类的准确匹配，单用户同词 10 分钟去重（进程内），累计至少 3 次才上榜。只持久化 UTC 日期、公开词和次数；不保存原始任意查询、用户 ID 或签名。热搜默认关闭；启用后写入独立本地 SQLite，不修改 PostgreSQL。榜单采用现有 Bot 的 resource_click_daily 最近 7 个日历日真实点击数，严格匹配仍上架的目录 ID、名称和分类，不虚构热度/人数/资源类型。无记录时显示空状态，不影响正常搜索。

- V1.2 增加推广页和本人订单页：读取现有 plans（只显示启用套餐、精确 USDT 金额）、merchant_profiles（只读当前用户商家名称）、orders（按 Telegram 签名身份限定本人，排除测试订单）和 advertisements（本人订单对应广告状态）。
- 所有商业化读取为只读事务，不展示付款凭证、交易哈希、审核备注、他人订单或商家联系方式。未验证用户拒绝访问；客户端不能传入 user_id。广告下单、付款和审核继续使用原 Bot 的 /advertise 和 /myorders，不在 Mini App 创建订单、收款或发布广告。演示模式显示空状态，不模拟真实报价或订单。

- V1.3 搜索：添加智能搜索 / 已收录 / 外部搜索三种模式，精确 Telegram 用户名及公开链接查询，支持全半角、大小写、紧凑中英混合词、多关键词匹配；标题与用户名优先，描述补充。外部结果按相关性调整、清理标题，剔除所有已收录和屏蔽链接及明显不相关结果。普通关键词由 Tavily 索引提供，每次最多取 20 个候选，不承诺覆盖全部 Telegram 资源。
- 规范化关键词缓存 5 分钟，并发同词请求合并，避免重复消耗 API 配额。前端取消过时请求、25 秒超时和错误重试，搜索结果页缩减占用空间，显示公开 @用户名。
- “我的 → 提交资源”引导现有 Bot 的 /submitresource 审核流程，不绕过审核，不写入生产数据库。保持 V1.2.1 的管理员专用测试策略；/health 返回版本 1.5。可继续使用已经建立的临时 HTTPS 通道，暂不购买域名。

- V1.4 精准查询：仅当外部搜索启用且明确输入有效公开 @用户名或链接，才尝试 Telegram Bot API 的只读 getChat。仅允许返回 username 与查询完全一致的公开 channel/supergroup；只投影标题、公开简介、规范链接和实际类型，不返回原始 ChatFullInfo、ID、成员、邀请链接或账户数据。请求访问固定 Telegram API 主机，不追随重定向、不记录 token。若无法确认则回退既有 Tavily 精确查询，不虚构结果。别名命中当前屏蔽或收录链接时拦截；任意非精确外部查询不会调用 getChat。getChat 可能因权限、网络或 Telegram 限制无结果，不能保证覆盖全部公开资源。成功也仅表示元数据可查询，不代表内容已经审核。
- 中文文本优先：在相关性筛选后给标题或简介中的汉字适量加权，精确名称和用户名匹配仍优先。不依赖语言识别服务，不保证文本语言判定正确。
- 最近搜索：当前设备、Telegram 账号及同一网页来源内保存最近 10 个普通关键词，可清空，链接和 @用户名不进入历史。建议仅根据本机历史及已加载的目录、分类生成，不发送输入中的内容给后端；点击建议后才查询。临时 HTTPS 地址变化时本机历史和收藏可能不可见。
- 详情页显示当前已加载的资源信息、复制链接和反馈模板。反馈仍通过现有官方群人工提交，不自动发消息、不创建数据库举报记录、不绕过现有 Bot 审核流程。
- Mini App 点击榜：设 MINIAPP_CLICK_STATS=1 后通过签名验证的 POST /api/click 只记录当前已收录资源的打开操作（非确认访问或加入人数）。单用户同资源 10 分钟去重（进程内），只持久化 UTC 日期、公开链接、标题和次数到原独立 SQLite 的 mini_click_daily 表；近7日单独排行，不与 Bot 点击榜混合。下架资源不展示；30日前记录在写入时清理。演示或关闭状态不计数；点击发送失败不阻止打开资源。

- V1.5 首页：紧凑搜索区，增加群组、频道及全部已收录资源快捷入口；目录可不输入关键词直接分页浏览。分类按实际收录数量排序，分类推荐在当前已收录目录中轮转选取不超过 6 条，优先覆盖不同分类；推荐不代表真实点击量、排名或付费置顶。
- 类型筛选：全部类型 / 群组 / 频道 / 待确认。只有 Telegram getChat 实际返回的 channel/supergroup 才标注类型，不按名称、分类或搜索摘要猜测。普通搜索和首页不额外调用 getChat；主动选择群组/频道时并发核验最多 8 条未核验候选，4 个工作线程，单用户每分钟最多 12 次、全服务每小时最多 48 次独立的类型查询（另有原外部搜索任务配额）。成功缓存 15 分钟、未确认缓存 2 分钟，等待最多 8 秒，缓存/额度/权限不足时保留为待确认，筛选结果可能不完整，可继续核验。外部搜索关闭、演示模式不发起类型核验。按当前搜索来源筛选，不自动改变站内优先策略。
- 管理员审核工作台：仅真正签名的 ADMIN_USER_ID 可在“我的 → 资源审核”阅读 PostgreSQL 当前 pending 记录（只读事务、分页，每页 10 条；不显示提交者身份、内部审核备注或密钥）。普通用户与本地预览无权访问，即使将来关闭管理员专用测试模式亦如此。核查链接、复制 /approveresource 编号 或 /rejectresource 编号 原因；实际审核仍需管理员在原机器人私聊中确认发送，Mini App 不直接批准/拒绝、不创建订单、不改变机器人原有审计与目录同步逻辑。分类未启用或非公开 Telegram 入口时只提示去 Bot 核查，不提供直接复制通过命令。
- 保持 V1.4 精准查询、历史、资源详情以及独立点击统计。无需新增依赖、环境变量或数据库迁移。

## 本地预览（无需域名/真实数据）

Python 3.10+。打开 PowerShell，进入包含 miniapp 文件夹的项目根目录：

```powershell
python .\miniapp\server.py --demo --port 8765
```

在该电脑打开 http://127.0.0.1:8765/ 。明确标记预览，仅有两条搜搜官方入口示例。关闭时 Ctrl+C。**不要将 --demo 端口暴露到公网。**

测试（项目根目录）：

```powershell
python -m unittest discover -s miniapp -p "test_*.py" -v
```

## VPS 预检

VPS 路径：C:\apps\tg-index-bot。建议将本模块从独立开发分支下载到暂存目录，比较后只复制 miniapp 子目录，不覆盖 bot.py、database.py、data.json、.env、密钥文件或启动任务。

现有 requirements.txt 的 python-dotenv 和 psycopg[binary] 已满足依赖。不需要安装新的 Web 框架。确认 .venv 环境存在：

```powershell
Set-Location C:\apps\tg-index-bot
& .\.venv\Scripts\python.exe -m unittest discover -s miniapp -p "test_*.py" -v
```

生产启动仅在填写已存在的环境变量（或项目根目录 .env）后执行：

```powershell
& .\.venv\Scripts\python.exe .\miniapp\server.py --port 8765
```

必要配置：
- BOT_TOKEN：当前机器人的 token，仅服务器端使用。不要提交到 GitHub、聊天、浏览器或日志。
- DATABASE_URL：当前 PostgreSQL 连接串；建议今后为 Mini App 单独创建仅 SELECT 的数据库角色。当前代码使用只读事务。
- DB_SSLMODE：与机器人一致，默认 require。
- MINIAPP_INCLUDE_LEGACY：默认 0，仅已批准数据库资源。若需保留现有 data.json 静态目录（例如未下架的旧资源），确认目录内容后可设为 1。代码在合并时按数据库全部状态、链接/目录 ID 屏蔽下架资源；无法读取数据库时返回错误，不以旧 JSON 冒充实时结果。
- MINIAPP_EXTERNAL_SEARCH：默认 0。若希望启用外部补充，设为 1；使用 TAVILY_API_KEY 环境变量或现有 search_backup_key.txt。当前搜索任务每用户每分钟最多 4 次，全服务每小时最多 40 次；精确任务可能由 Telegram 查询再回退 Tavily；相同关键词缓存 5 分钟，目录缓存 5 秒。
- MINIAPP_HOT_SEARCH：默认 0，设 1 启用公开主题热搜聚合。热搜统计默认保存到运行账户家目录下 .sousou-miniapp/trends.sqlite3；可用 MINIAPP_STATS_PATH 指定项目外的持久化路径。不可提交运行时统计数据库到 GitHub。统计按单进程去重，服务重启后去重窗口重置；30 日前数据会在写入时清理。只统计 Mini App，不统计 Bot 对话的关键词；榜单仅使用现有 Bot 点击数据。
- MINIAPP_CLICK_STATS：默认 0，设 1 启用独立本地 Mini App 点击统计，复用 MINIAPP_STATS_PATH 指向的 SQLite（独立表）。不写 PostgreSQL。
- MINIAPP_ADMIN_ONLY：默认 0；临时公网测试应设置 1。启用后服务端仅允许签名身份与 ADMIN_USER_ID 完全一致的用户访问全部数据 API，其他有效签名用户返回 403，无签名返回 401。管理 ID 配置无效时拒绝启动。静态页面与不含用户数据的健康接口仍可访问；/health 的 admin_only 字段用于验证是否启用。这是临时预发布访问策略，不影响原机器人。
- MINIAPP_BOT_USERNAME：设为当前机器人真实公开用户名（例如以 bot 结尾的用户名，无需 Token）。设置后资源提交、推广和订单页可以打开机器人聊天；未设置则仅提示复制原命令。不会替用户自动发送命令。
- MINIAPP_PORT：可覆盖默认 8765；建议避免与机器人健康端口冲突。

服务默认仅监听 127.0.0.1，不直接暴露。首次生产预检先请求 /health，确认进程正常；真实数据和鉴权需在 Telegram 内进行下一阶段验收。/health 只表示进程在线，不代表 PostgreSQL 已连接。API 不在日志里记录关键词、token、用户身份或 initData。

## HTTPS 与 Telegram 入口（后续部署）

1. 购买并控制域名（计划 sousoutg.com），配置 DNS。
2. 在 VPS 使用可信证书与 HTTPS 反向代理，将拟定 Mini App 主机名（如 app.sousoutg.com）全路径代理到 http://127.0.0.1:8765。不要直接公网开放 8765；限制代理连接数、请求头和超时，关闭 API 请求查询串日志或作隐私脱敏。
3. 确认证书正常后，使用 @BotFather 配置当前机器人的 Main Mini App / Menu Button URL（https://app.sousoutg.com/）。
4. 从机器人重新打开：验证真实 initData、分类数量、资源链接、下架资源不出现、外部搜索开关与配额、收藏、Telegram 手机和桌面客户端。
5. 验收通过后，另建独立计划任务（建议名 TG-SOUSOU-MiniApp-VPS），不更改 TG-Index-Bot-VPS。设置故障重启并保留日志。失败时只停 Mini App 计划任务和下线小程序入口，不影响 Bot。

## 当前范围与限制

当前为只读目录、可选外部补充及商业化数据展示，真实 VPS 数据、密钥、HTTPS、BotFather 尚未在本分支验证；暂不宣称已上线。旧目录下架与审核状态定期同步，不启用自动采集、自动发布或支付。账户服务端收藏同步、直接在 Mini App 下单、付款、商家资料编辑及审核后台待后续与现网接口对接，避免虚构热度和改动生产结构。V1.1 热搜及点击榜均需在 VPS 验收；演示模式不生成模拟排行。V1.2 商业化查询需在 VPS 对真实数据库验证（建议使用仅有 SELECT 权限的数据库角色）。

Telegram 官方文档：https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
