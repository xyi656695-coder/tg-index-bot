# tg-index-bot：第五至第七阶段合并升级方案

## 目标与部署边界

- 范围：第五阶段智能推荐、第六阶段资源审核、第七阶段商业化运营。
- 收款：USDT TRC20，必须由管理员独立核实到账后手动批准；机器人不自动判定链上到账。
- 部署：分模块测试，最后统一合并上线。
- 运行：保留 Render 现有单实例 Telegram polling，不增加第二个 polling 实例或第二个 Render 服务。
- 数据：保留现有 PostgreSQL 数据和 data.json 目录数据；禁止清库、重置序列或覆盖生产数据。
- 管理员：继续使用现有 ADMIN_USER_ID 单超级管理员鉴权。

## 当前仓库基线（main）

仓库：xyi656695-coder/tg-index-bot

已检查的现有文件：
- bot.py：当前入口仍从 data.json 读取分类和目录资源；使用 PostgreSQL 提供部分点击热度、用户提交资源同步、反馈举报及商业订单能力。
- database.py：已有 app_users、categories、resources、resource_click_stats、resource_click_daily、resource_click_dedupe、resource_click_events、resource_click_anomalies、plans、orders、advertisements、audit_logs、resource_feedback、resource_reports 等表。
- data.json：当前目录主数据包含 15 个分类和两条目录资源（目录编号 1、2）。
- requirements.txt：使用 python-telegram-bot、python-dotenv、psycopg。

因此，本次升级不能另建一套重复订单、举报、反馈或点击统计表；必须先复用现有结构，再以增量迁移补齐缺口。

## 功能设计

### A. 智能资源推荐
1. 今日、近 7 天、近 30 天热门资源榜。
2. 分类内推荐、首页精选、最新收录。
3. 推荐分数采用可解释规则：有效点击、近期点击、评分均值、评分数量、资源状态及人工精选权重。
4. 只有 approved 且有效的资源可进入公开推荐；pending、rejected、disabled 不得展示。
5. 防止单一用户短时间重复点击灌水；保留现有 click dedupe 和 anomaly 机制。
6. 管理员可手动精选、取消精选、调整推荐权重；操作写入 audit_logs。

### B. 资源审核
1. 用户提交后进入 pending，不直接写入公开目录。
2. 管理员可通过、拒绝、要求补充资料。
3. 保存每次审核动作、操作者、备注和时间。
4. 举报成立可将资源 disabled；恢复必须由管理员操作并记录原因。
5. 链接检查为辅助信号，不自动删除资源；超时、限流、Telegram 页面拦截均不得直接判定资源失效。
6. 所有状态变更必须事务化，并同步维护现有目录数据，避免 PostgreSQL 与 data.json 双写产生不一致。

### C. 商业化运营
1. 复用现有 plans、orders、advertisements、audit_logs。
2. 复用现有 USDT 网络、钱包地址、付款凭证和交易哈希字段。
3. 订单状态必须保持明确：awaiting_payment、pending_review、approved、rejected、expired、cancelled。
4. 仅管理员核实交易哈希、网络、金额、收款地址和到账状态后批准；交易哈希必须防重。
5. 仅真实 approved 订单可创建正式广告并发布；is_test_order=true 的测试订单绝不可收款、发布或计入收入。
6. 广告发布保存 Telegram channel_message_id；到期时删除对应消息并更新状态，失败需记录并可重试。
7. 收入统计只汇总真实、审核通过订单；退款和测试记录单独列示，不混入实际收入。
8. 套餐价格、周期和描述以数据库 plans 为准，代码不硬编码覆盖管理员调整。

## 数据库增量迁移设计

使用 migrations/ 目录及 schema_migrations 版本表。每个迁移在事务内执行；记录版本号；重复运行不得重复创建或破坏数据。

拟增加（先检查是否已存在同等字段/表，再创建）：
- resource_review_events：资源审核历史（资源目录 ID、动作、管理员 ID、备注、时间）。
- resource_link_checks：链接检查记录（资源 ID、检查状态、HTTP 状态码、错误摘要、检查时间）；保留历史，不据此自动删除。
- merchant_profiles：商家资料及联系信息（只存业务必需字段）。
- promotion_events：推广曝光、点击等事件，用于商家效果报表。
- recommendation_settings：推荐参数和全局开关；管理员可调整。
- 对现有表补充必要索引或字段前，先用 information_schema 检查；迁移采用 ADD COLUMN IF NOT EXISTS / CREATE INDEX IF NOT EXISTS。

严禁：
- DROP TABLE、TRUNCATE、删除现有订单/反馈/举报/点击记录。
- 重置 BIGSERIAL 序列。
- 将历史测试订单改成真实订单。
- 将 data.json 资源编号重新编号。
- 将测试收入计入真实收入。

## data.json 与 PostgreSQL 一致性

当前公开目录从 data.json 读取，而提交审核、订单、点击统计等使用 PostgreSQL。升级必须先明确唯一写入源。建议分阶段将目录资源迁移为 PostgreSQL canonical source：
1. 先备份 data.json，并导入/核对分类、资源 ID、名称、链接、介绍。
2. 建立目录 ID 对照和唯一约束，确保 1、2 等现有 ID 不变。
3. 双读核对阶段：比较 PostgreSQL 与 data.json 数量和内容，不允许自动覆盖冲突。
4. 通过管理员确认后切换读取源。
5. 保留 data.json 只读备份，经过验证后再考虑移除运行时依赖。

## 分模块测试与统一上线

1. 备份：导出 PostgreSQL、下载当前 main 代码、保存 data.json 和 Render 环境变量名称清单（不导出或分享密钥）。
2. 测试环境：仅在新分支和独立测试数据库验证；不得对生产数据库运行实验性迁移。
3. 模块测试：推荐排序与点击防刷；资源提交/审核/驳回/恢复；商家下单/付款凭证/人工批准/发布/到期/续费；报表排除测试订单。
4. 回归：/start、分类、搜索、资源打开、公告、评分、举报、商家订单、频道发布、健康检查。
5. 统一上线：确认备份可恢复、迁移通过、单实例配置正确后，再将功能合并到 main 并由 Render 部署。
6. 部署后观察日志、数据库连接、Telegram polling 和频道消息；任何异常先回滚代码，不执行破坏性数据库回滚。

## 上线验收标准

- 旧分类、资源 ID、订单、评分、举报记录均保留。
- 每个资源状态均与公开可见性一致。
- 推荐结果可解释且不展示待审核/禁用资源。
- 未经人工核实的订单不能发布广告。
- 测试订单不会发布、收款或进入真实收入。
- 广告到期可下架，失败有日志和重试机制。
- 管理员命令均服务端鉴权。
- Render 只运行一个 polling 实例。

## 2026-12-10 开发分支实施进度

开发分支：`feature/phase-5-7-platform-upgrade`。以下内容已在该分支实现，尚未合并到 main，也未部署到 Render：

- `/recommend`：综合推荐榜，使用近7天点击、近30天点击、评分均值、评分数量和精选加权。
- `/recommendweights`：超级管理员查看/调整五项权重，变更写入审计日志。
- `/checklinks [数量1-20] [起始序号]` 与 `/linkhealth`：分批检查 Telegram 公共链接并保存检查历史；限制域名、拒绝非公网解析和重定向，不自动下架或删除资源。
- `/requestchanges` 与 `/resubmitresource`：管理员要求修改，原申请人可更新仍待审核的申请。
- 资源提交、审核、下架、恢复和移出公开目录均记录审核历史；“永久移除”采用保留记录的软移除，避免破坏审核外键和审计链。
- `scripts/validate_phase_5_7_test.py`：只允许 `TEST_DATABASE_URL` 指向 Neon `neondb`，用于检查推荐、资源审核生命周期、零金额测试订单、测试广告到期状态、模拟续费和提醒测试记录；脚本清理测试夹具，不发 Telegram 消息、不进行真实收款。
- `.github/workflows/phase57-validation.yml`：Python 3.12 compileall 与隔离单元测试。

上线前仍必须完成：
1. 在本地更新开发分支文件，运行 Neon 专用验收脚本并核对输出。
2. 完成 Telegram 频道发布/删除权限、实际到期任务的沙盒演练；自动化脚本不会真实发送或删除频道消息。
3. 对生产 PostgreSQL 做备份与目录 ID 重复预检，确认可恢复后才应用增量迁移。
4. 将开发分支合并到 main，并在 Render 单实例环境部署；不增加第二个 polling 实例。

CI 曾发现并修复测试脚本的换行语法问题；后续提交已通过编译与单元测试。生产数据库迁移和 Render 部署均未执行。

### 2026-12-10 安全预检补充

- 生产 Neon 与测试 Neon 都使用数据库名 `neondb`，因此仅检查 Neon 域名和数据库名不足以隔离环境。
- 已在开发分支增加 `scripts/database_target_guard.py`，仅允许精确匹配已确认的测试项目主机名及 `neondb`；其他 Neon endpoint、其他数据库名、非 PostgreSQL URL 均 fail closed。
- `scripts/validate_phase_5_7_test.py` 在导入数据库模块和建立连接前执行上述校验。
- 新增 `tests/test_database_target_guard.py`，覆盖正确测试端点、其他 Neon endpoint、错误数据库名、非 PostgreSQL scheme、空值和畸形 URL。
- 此保护仅用于测试脚本；生产数据库未被访问或修改。本次代码变更仅提交到开发分支，尚未合并或部署。


### 2026-12-10 启动目录同步一致性补充

- 启动目录恢复改为读取 PostgreSQL 中的已审核资源，以及带有正式目录编号的已下架/软移除资源状态。
- 启动时仅恢复 approved 资源；disabled/rejected 资源按稳定 directory_id 从 JSON 公开目录移除，避免重启后重新显示。
- 静态 JSON 目录项不会仅因数据库中存在其他资源而被清理；分配目录编号时同时避开 JSON 已占用编号和数据库已有编号。
- 数据库读取失败时保留现有 data.json，不执行清空或覆盖。
- 新增 `tests/test_directory_startup_reconciliation.py`，检查启动快照状态范围、下架/移除清理、编号冲突防护及数据库异常保留策略。
- 当前开发分支最新 CI run #46：Python 编译通过，25 项单元测试通过。
- 本次改动只在 `feature/phase-5-7-platform-upgrade`；未合并 main、未部署 Render、未连接或修改生产数据库。
