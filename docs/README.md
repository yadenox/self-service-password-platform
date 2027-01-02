# 文档首页

**简体中文** · [English](en/README.md)

[![最新版本][badge-release]][project-release]
[![测试][badge-test]][project-test]

账号自助服务平台接入 Active Directory（AD）或 OpenLDAP，员工可按目录域策略自助改密、找回密码和解锁。[部署与升级](#部署与升级) · [目录与员工入口](#目录与员工入口) · [控制台与日常运维](#控制台与日常运维)

[项目官网][project-website] · [本地试用（需要检出源码）](demo.md) · [集成指南](#集成指南) · [界面语言](internationalization.md)

## 系统架构

![平台架构图。蓝色实线表示请求与数据访问，紫色虚线表示原文件模式下的配置变更和加载过程。](architecture.svg)

Nginx 提供静态资源，将动态请求转给 Gunicorn。员工门户和管理控制台在同一个 Django 应用内运行，图中的适配器也是应用内的模块。缓存保存会话、验证状态和限流计数。启用管理功能后，管理数据库保存角色、审批和审计记录。企业目录负责验证员工的目录密码并执行账号变更。

### 一次密码重置如何完成

以员工从飞书工作台进入平台、申请重置 AD 密码为例。

1. **定位账号。** 平台根据入口确定[目录域](realms.md)，处理[飞书授权回调](platform-feishu.md)，再按该域的身份映射在允许的员工范围内查找账号。无法唯一匹配时，流程停止。
2. **确认重置权限。** 平台检查该域是否允许重置，并按策略要求员工完成[追加验证](factors.md)。若启用了[审批](approvals.md)，员工先提交申请，获批后再填写新密码。审批员无需接触新密码。
3. **写入目录。** 提交时，平台核对本次重置授权、适用的审批记录和密码策略。目录适配器向 AD 提交修改，页面按目录返回的结果提示员工。启用[审计](audit.md)和[通知](notifications.md)后，可以查询操作记录并按配置通知员工。

员工也可以通过[独立账号恢复](recovery.md)发起重置。此时平台使用当前域的 `recovery.reset` 验证组合。解锁账号有独立的 `recovery.unlock` 策略。

### 新模块如何接入

以增加短信厂商为例。开发者在 `plugins/sms/<id>/` 声明支持的用途和配置字段，实现短信适配器，并把目录随受信任的应用构建一起交付。应用启动时识别插件。管理员在 `config.yaml` 中设置 `sms.provider`，可以通过配置中心编辑已声明、允许写入的字段。[插件开发规范](plugins.md) · [提供商接口](providers.md)

图中紫色虚线对应[原文件模式](file-config.md)。管理员确认差异后，应用通过本机套接字请求受限代理备份并替换配置文件。服务重启后重新加载配置。若健康检查失败，代理会尝试恢复备份并再次重启。已有数据库托管版本的部署请先查看[迁移说明](file-config.md#从数据库覆盖模式切换)。

## 部署与升级

| 场景 | 文档 |
| --- | --- |
| 单台 Linux 主机，使用预构建包或离线包 | [Linux 安装包](linux-install.md) |
| 使用 Docker Compose 从源码部署 | [Docker Compose 部署](deployment.md) |
| 首次用浏览器填写部署配置 | [首次安装向导](setup.md) |
| 检查配置、证书、目录连接和发布版本兼容性 | [部署预检](doctor.md) |
| 备份、版本切换和回退 | [升级与回退](upgrade.md) · [安全说明](../SECURITY.md) |

## 目录与员工入口

- [LDAP 连接与目录权限](directory.md) · [账号解锁能力](directory.md#账号解锁能力) · [多目录域](realms.md) · [映射员工账号](platform-integration.md#映射员工账号)
- [办公平台入口和回调](platform-integration.md) · [企业微信](platform-wework.md) · [钉钉](platform-ding.md) · [飞书](platform-feishu.md) · [Lark 国际版](platform-feishu.md#接入-lark-国际版) · [OIDC 与 Dex](oidc.md) · [Microsoft Entra ID](oidc.md#microsoft-entra-id)
- [员工使用说明](employee.md) · [独立账号恢复](recovery.md) · [Twilio 短信验证](recovery.md#使用-twilio-发送短信验证码) · [二次验证与个人安全方式](factors.md) · [品牌配置](branding.md)

## 集成指南

| 场景 | 文档 |
| --- | --- |
| 员工单点登录 | [SAML 2.0](saml.md) · [Slack 与 LINE WORKS 员工登录](workplace-signin.md) |
| 外部登录后的附加验证 | [RADIUS OTP](radius.md) |
| 短信验证码与提醒 | [AWS End User Messaging SMS 与 Azure Communication Services](cloud-sms.md) · [Vonage、Infobip、Sinch 与 Bird](sms-networks.md) · [HTTP 短信网关](http-sms.md) |
| 邮件验证与通知 | [SMTP](notifications.md#邮件) · [Microsoft Graph 邮件](graph-mail.md) |
| 办公平台个人通知 | [Teams、Slack、Google Chat 与 Lark](global-channels.md) · [LINE WORKS、Mattermost、Webex 与 WhatsApp](regional-messaging.md) · [Teams 应用包](teams-app.md) |
| 在办公平台接收审批提醒 | [Teams 与 Slack 审批卡片](workplace-approvals.md) |
| 开发插件或安装语言包 | [插件开发规范](plugins.md) · [国际化维护](internationalization.md) |

## 控制台与日常运维

- [用表单或 YAML 编辑配置、预览差异与回档](file-config.md) · [配置示例](../conf/config.yaml.example) · [配置项维护清单](configuration-fields.md)
- [管理控制台、权限和管理员登录](console.md) · [旧版数据库配置](managed-config.md) · [迁移已发布的覆盖项](file-config.md#从数据库覆盖模式切换)
- [审批](approvals.md) · [审计](audit.md) · [账号锁定分析](lockout.md)
- [操作通知、密码到期提醒和 Webhook](notifications.md) · [监控](monitoring.md) · [提供商扩展](providers.md)

[badge-release]: https://img.shields.io/github/v/release/yadenox/self-service-password-platform
[project-release]: https://github.com/yadenox/self-service-password-platform/releases/latest
[badge-test]: https://github.com/yadenox/self-service-password-platform/actions/workflows/test.yaml/badge.svg?branch=master&event=push
[project-test]: https://github.com/yadenox/self-service-password-platform/actions/workflows/test.yaml
[project-website]: https://yadenox.github.io/self-service-password-platform/?lang=zh-CN
