# 广告系统（开发分支）

本分支为现有索引机器人增加广告系统基础模块，当前只建立数据层与投放引擎，不会自动启动投放。

## 安全默认值

- 新增投放目标默认 `authorized: false`。
- 新建广告默认 `status: paused`。
- 只有目标明确标记为 `authorized: true` 且 `enabled: true` 时，投放引擎才会发送。
- 机器人必须由频道/群组管理员邀请加入，并取得发消息/发图片权限。
- 必须先取得频道/群组管理者明确许可；不能把“机器人能发消息”当成广告授权。

## 广告数据

`ads.json` 保存：
- `targets`: 频道/群组目标、授权状态
- `ads`: 图片、标题、文案、链接、目标 ID、自定义每日时间（HH:MM）
- `delivery_log`: 每个广告向每个目标的发送结果

图片字段可使用 Telegram file_id 或 Telegram Bot API 支持的图片 URL。时间默认使用 `AD_TIMEZONE`，未设置时为 `Asia/Manila`。

## 环境变量（后续集成时配置）

- `ADMIN_IDS`: 管理员 Telegram 数字用户 ID，多个 ID 用英文逗号分隔
- `AD_TIMEZONE`: 时区，例如 `Asia/Manila`
- `AD_CHECK_INTERVAL_SECONDS`: 定时检查间隔，默认 30 秒

## 重要部署说明

当前 Render 免费 Web Service 可能休眠或重启，不能保证定时广告准点执行；本地 JSON 文件也不能作为可靠的永久数据库。正式启用前应接入持久化数据库，并选用可靠的定时执行方案。不要为广告模块启动第二个 Telegram polling 进程；它应由现有 bot.py 进程调用，或由不使用 getUpdates 的独立任务执行。

本分支尚未接入 bot.py，因此不会影响当前线上机器人。完成代码审查和测试后，再决定是否合并到 main。


## 单管理员命令（已接入开发分支 bot.py）

先在 Render 的 Environment 设置：
- `ADMIN_IDS`: 你的 Telegram 数字用户 ID（不要填写用户名，也不要分享 Bot Token）
- `AD_TIMEZONE=Asia/Manila`

命令：
- `/myid`: 查看自己的 Telegram 数字用户 ID
- `/ad_help`: 查看管理员广告命令
- `/ad_targets`: 查看目标清单和授权状态
- `/ad_target_add <chat_id> <channel|group> <名称>`: 登记目标，默认未授权
- `/ad_check <chat_id>`: 检查机器人在目标中的管理/发图权限
- `/ad_authorize <chat_id> I_CONFIRM_PERMISSION`: 在已获得目标管理者明确许可后记录授权
- `/ad_revoke <chat_id>`: 立即撤销授权并停用该目标

授权流程：
1. 先取得频道/群组管理员明确同意投放广告。
2. 对方把机器人加入频道/群组并授予必要发消息/发图片权限。
3. 管理员登记目标并运行 `/ad_check`。
4. 权限检查通过且确认有明确广告许可后，运行 `/ad_authorize`。

注意：/myid 是普通查询命令；其余广告管理命令只允许 ADMIN_IDS 中的用户。当前版本仍未启用广告自动发布，也没有在 Render 部署。请勿将此开发分支直接视为已上线。
