# 审计查询、导出和保留

**简体中文** · [English](en/audit.md) · [文档首页](README.md)

默认日志配置通过标准错误流输出结构化审计。启用 `control.enabled` 并迁移数据库后，审计事件还会保存到管理数据库。可用同一个事件 ID 核对日志与控制台中的外部认证、目录登录、目录变更、审批、多因素验证和管理事件。[启用管理控制台](console.md#启用和迁移)

## 查看和导出

登录控制台，在有 `auditor` 权限的目录域打开「审计」。可按事件、结果、日期或摘要筛选。时间列按 UTC 显示，日期范围也按 UTC 计算，包含起始和结束日期。列表标签随界面语言切换。与日志和 CSV 核对时，请使用原始值。

点击「导出 CSV」下载当前筛选结果。导出沿用原始列名和事件值，需要有效的控制台会话和 CSRF 校验。应用先在当前目录域记录导出事件，审计写入失败时会停止导出。CSV 含脱敏摘要，仍应按组织的访问控制和保留策略管理。

账号和目录目标以目录域和应用密钥计算摘要。可在同一目录域内用摘要关联事件。更换应用密钥后，新记录采用新的摘要。审计保留受控的操作、结果及原因代码，省略密码、验证码、会话标识、上游授权码和联系方式。

员工登录后的 `/history` 按当前域和本人目录对象的稳定标识筛选，显示近期事件的时间、操作和结果。[员工服务中心](employee.md#查看操作记录)

## 清理逾期记录

`control.audit_retention_days` 控制保留天数，默认 90 天。每次清理须指定配置中存在的一个目录域。无命名目录域的部署填写 `default`。命令默认预演，核对条数后，再加 `--execute` 执行。

| 命令 | 清理条件 |
| --- | --- |
| `purge_audit` | 审计事件创建时间超过保留期。 |
| `purge_approvals` | 审批已过有效期，且已有的创建、过期、处理和使用时间都超过保留期。 |
| `purge_webhooks` | 已送达、最终失败或已丢弃的 Webhook 投递记录，结束时间超过保留期。待投递和待重试的记录继续保留。 |
| `purge_notice_delivery` | 超过保留期且已离开提醒窗口的通知投递记录及符合清理条件的运行汇总。[通知中心与投递记录](notifications.md#通知中心与投递记录) |

```bash
python manage.py purge_audit --realm default
python manage.py purge_audit --realm default --execute
python manage.py purge_approvals --realm default
python manage.py purge_approvals --realm default --execute
python manage.py purge_webhooks --realm default
python manage.py purge_webhooks --realm default --execute
python manage.py purge_notice_delivery --realm default
python manage.py purge_notice_delivery --realm default --execute
```

单次运行可加 `--days 180` 指定保留天数，取值为 1 到 3650。预演只统计条数。正式执行时，删除和清理审计在同一事务内完成，审计写入失败会回滚删除。

升级时先停止旧 Webhook 投递进程，完成迁移后再启动新进程。已有的终态投递记录从迁移时刻起算保留期，新记录从实际结束时间起算。标准错误流和已导出的 CSV 由日志收集或归档系统另行管理保留周期。
