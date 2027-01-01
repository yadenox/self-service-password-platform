# Slack notifications

Merge [the example](config.yaml.example) into the deployment YAML. Set the workspace ID and bot token for the installed Slack app. Map each directory employee to one member ID inside that workspace.
Enable the required notification types under the site's `notifications.office`. A directory administrator or controlled sync service must maintain the recipient attribute.

For approval prompts, add `slack` under `notifications.approvals.channels` and configure the directory logins of up to three reviewers under `notifications.approvals.reviewers`. Reviewers must have the approver role for the realm.

[Set up and test delivery](../../../docs/en/global-channels.md)

## 中文

将[配置示例](config.yaml.example)合入部署 YAML。设置已安装 Slack 应用的工作区 ID 和机器人令牌。为该工作区中的每名员工登记对应的成员 ID。
在站点的 `notifications.office` 下启用所需的通知类型。目录收件属性由管理员或受控同步服务维护。

如需审批提醒，在 `notifications.approvals.channels` 中加入 `slack`，并在 `notifications.approvals.reviewers` 中填写最多三名审批员的目录登录名。所选人员须拥有该目录域的审批员角色。

[配置和验证投递](../../../docs/global-channels.md)
