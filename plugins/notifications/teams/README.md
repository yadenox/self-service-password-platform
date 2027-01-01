# Microsoft Teams notifications

Merge [the example](config.yaml.example) into the deployment YAML. Use the tenant ID, app ID, and client secret for the Teams bot. Install the app in personal scope and map each employee to their Entra object ID.
Enable the required notification types under the site's `notifications.office`. A directory administrator or controlled sync service must maintain the recipient attribute.

For approval prompts, add `teams` under `notifications.approvals.channels` and configure the directory logins of up to three reviewers under `notifications.approvals.reviewers`. Reviewers must have the approver role for the realm.

[Set up and test delivery](../../../docs/en/global-channels.md)

## 中文

将[配置示例](config.yaml.example)合入部署 YAML。使用 Teams 机器人的租户 ID、应用 ID 和客户端密钥。为收件人安装个人范围应用，并将员工映射到各自的 Entra 对象 ID。
在站点的 `notifications.office` 下启用所需的通知类型。目录收件属性由管理员或受控同步服务维护。

如需审批提醒，在 `notifications.approvals.channels` 中加入 `teams`，并在 `notifications.approvals.reviewers` 中填写最多三名审批员的目录登录名。所选人员须拥有该目录域的审批员角色。

[配置和验证投递](../../../docs/global-channels.md)
