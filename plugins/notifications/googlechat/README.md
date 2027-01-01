# Google Chat notifications

Merge [the example](config.yaml.example) into the deployment YAML. Use the Chat app's service account and the Google Workspace domain ID. Each recipient needs an existing direct message with the app.
Enable the required notification types under the site's `notifications.office`. A directory administrator or controlled sync service must maintain the recipient attribute.

[Set up and test delivery](../../../docs/en/global-channels.md)

## 中文

将[配置示例](config.yaml.example)合入部署 YAML。配置 Chat 应用的服务账号和 Google Workspace 域标识。每名收件人需要与应用已有私聊。
在站点的 `notifications.office` 下启用所需的通知类型。目录收件属性由管理员或受控同步服务维护。

[配置和验证投递](../../../docs/global-channels.md)
