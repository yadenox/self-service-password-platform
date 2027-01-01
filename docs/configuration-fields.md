# 配置项维护清单

**简体中文** · [English](en/configuration-fields.md) · [文档首页](README.md)

新部署从 `config.yaml` 加载配置。使用[原文件模式](file-config.md)时，支持的字段可通过表单维护，也可在 YAML 编辑器中维护完整文件。凭据由部署环境提供，在 YAML 中填写引用。字段写法和 IDE 提示见[随包示例](../conf/config.yaml.example)。

本表合并[配置样例](../conf/config.yaml.example)中实际填写的配置项和该样例可生成的管理字段。列表按整项统计，注释示例、多组织的重复字段和未安装的扩展不计入。表中不含配置值。

## 旧版维护入口

表中的维护入口和分组适用于保留[数据库托管配置](managed-config.md)的部署。

| 首选维护入口 | 项数 | 操作 |
| --- | ---: | --- |
| 主配置 YAML | 253 | 在配置中心保存草稿、检查差异并发布。 |
| 凭据输入框 | 33 | 在对应模块单独替换，留空保留原值。 |
| 部署变更单 | 6 | 在高级工具的部署变更工具中载入当前部署。下载变更单，由部署人员合并、预检并应用。 |
| 部署环境 | 106 | 核对原始部署文件、环境变量和挂载文件。受保护项及样例中无法直接导出的占位值也计入此类。 |

主配置 YAML 显示已明确填写的配置，在「添加配置段」中查阅缺少的参数。目录连接目标须符合显式设置的白名单，扩展按已注册的字段声明开放编辑。处理 LDAP 主机切换请先看[目录目标](directory.md#允许从配置中心切换目录服务器)。发布和部署步骤见[配置中心](managed-config.md)。

| 参数 | 首选维护入口 | 配置中心分组 |
| --- | --- | --- |
| `app.auto_redirect_in_mobile` | 主配置 YAML | 站点与品牌 |
| `app.auto_redirect_in_office_clients` | 主配置 YAML | 站点与品牌 |
| `app.debug` | 部署变更单 | — |
| `app.landing_page` | 主配置 YAML | 站点与品牌 |
| `app.secret_key` | 部署环境 | — |
| `app.title` | 主配置 YAML | 站点与品牌 |
| `app.trust_proxy_headers` | 部署环境 | — |
| `approvals.enabled` | 主配置 YAML | 审批 |
| `approvals.operations` | 主配置 YAML | 审批 |
| `approvals.realms` | 主配置 YAML | 审批 |
| `approvals.ttl_seconds` | 主配置 YAML | 审批 |
| `auth.directory_login` | 主配置 YAML | 默认目录 · 认证入口 |
| `auth.providers` | 主配置 YAML | 默认目录 · 认证入口 |
| `auth.session_expire_at_browser_close` | 主配置 YAML | 会话与限流 |
| `auth.session_timeout` | 主配置 YAML | 会话与限流 |
| `branding.account.display_name` | 主配置 YAML | 站点与品牌 |
| `branding.account.domain_display` | 主配置 YAML | 站点与品牌 |
| `branding.account.show_login_method` | 主配置 YAML | 站点与品牌 |
| `branding.account.username_format` | 主配置 YAML | 站点与品牌 |
| `branding.favicon` | 主配置 YAML | 站点与品牌 |
| `branding.footer.copyright` | 主配置 YAML | 站点与品牌 |
| `branding.logo` | 主配置 YAML | 站点与品牌 |
| `branding.name` | 主配置 YAML | 站点与品牌 |
| `branding.office_client.show_logout` | 主配置 YAML | 站点与品牌 |
| `branding.office_client.show_switch_account` | 主配置 YAML | 站点与品牌 |
| `branding.organization` | 主配置 YAML | 站点与品牌 |
| `branding.support.email` | 主配置 YAML | 站点与品牌 |
| `branding.support.name` | 主配置 YAML | 站点与品牌 |
| `branding.support.phone` | 主配置 YAML | 站点与品牌 |
| `branding.theme.background_color` | 主配置 YAML | 站点与品牌 |
| `branding.theme.border_radius` | 主配置 YAML | 站点与品牌 |
| `branding.theme.primary_color` | 主配置 YAML | 站点与品牌 |
| `branding.title_mode` | 主配置 YAML | 站点与品牌 |
| `cache.backend` | 部署变更单 | — |
| `cache.database.path` | 部署环境 | — |
| `cache.database.table_name` | 部署环境 | — |
| `cache.file.cull_frequency` | 部署环境 | — |
| `cache.file.location` | 部署环境 | — |
| `cache.file.max_entries` | 部署环境 | — |
| `cache.key_prefix` | 部署环境 | — |
| `cache.memory.cull_frequency` | 部署环境 | — |
| `cache.memory.location` | 部署环境 | — |
| `cache.memory.max_entries` | 部署环境 | — |
| `cache.redis.url` | 部署环境 | — |
| `control.audit_retention_days` | 部署环境 | — |
| `control.database.engine` | 部署环境 | — |
| `control.database.name` | 部署环境 | — |
| `control.enabled` | 部署变更单 | — |
| `control.file_config` | 部署环境 | — |
| `control.managed_config` | 部署变更单 | — |
| `ldap.ad.account_status.disabled` | 部署环境 | — |
| `ldap.ad.account_status.enabled` | 部署环境 | — |
| `ldap.ad.account_status.locked` | 部署环境 | — |
| `ldap.ad.account_status.password_expired` | 部署环境 | — |
| `ldap.ad.attributes.account_control` | 部署环境 | — |
| `ldap.ad.attributes.lockout_time` | 部署环境 | — |
| `ldap.ad.attributes.member_of` | 部署环境 | — |
| `ldap.ad.attributes.object_class` | 部署环境 | — |
| `ldap.ad.attributes.password` | 部署环境 | — |
| `ldap.ad.attributes.username` | 部署环境 | — |
| `ldap.ad.authentication` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.ad.channel_binding` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.ad.tls.ca_certs_file` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.ad.tls.ca_certs_path` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.ad.tls.ciphers` | 部署环境 | — |
| `ldap.ad.tls.local_certificate_file` | 部署环境 | — |
| `ldap.ad.tls.local_private_key_file` | 部署环境 | — |
| `ldap.ad.tls.local_private_key_password` | 部署环境 | — |
| `ldap.ad.tls.validate` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.ad.tls.validate_hostname` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.ad.tls.version` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.base_dn` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.connection_timeout` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.domain` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.groups_base_dn` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.host` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.login_password` | 凭据输入框 | 默认目录 · 连接设置 |
| `ldap.login_user` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.openldap.account_status.auto_detect_mechanism` | 部署环境 | — |
| `ldap.openldap.account_status.disable_detection` | 部署环境 | — |
| `ldap.openldap.account_status.disabled` | 部署环境 | — |
| `ldap.openldap.account_status.disabled_attribute` | 部署环境 | — |
| `ldap.openldap.account_status.enabled` | 部署环境 | — |
| `ldap.openldap.account_status.lock_detection` | 部署环境 | — |
| `ldap.openldap.account_status.locked` | 部署环境 | — |
| `ldap.openldap.account_status.locked_attribute` | 部署环境 | — |
| `ldap.openldap.account_status.password_expired` | 部署环境 | — |
| `ldap.openldap.attributes.account_control` | 部署环境 | — |
| `ldap.openldap.attributes.lockout_time` | 部署环境 | — |
| `ldap.openldap.attributes.member_of` | 部署环境 | — |
| `ldap.openldap.attributes.object_class` | 部署环境 | — |
| `ldap.openldap.attributes.password` | 部署环境 | — |
| `ldap.openldap.attributes.username` | 部署环境 | — |
| `ldap.openldap.authentication` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.openldap.memberof_overlay` | 部署变更单 | — |
| `ldap.openldap.password_hash` | 部署环境 | — |
| `ldap.openldap.ppolicy.detect_user_policy` | 部署环境 | — |
| `ldap.openldap.ppolicy.enabled` | 部署环境 | — |
| `ldap.openldap.ppolicy.policy_dn` | 部署环境 | — |
| `ldap.openldap.tls.ca_certs_file` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.openldap.tls.ca_certs_path` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.openldap.tls.ciphers` | 部署环境 | — |
| `ldap.openldap.tls.local_certificate_file` | 部署环境 | — |
| `ldap.openldap.tls.local_private_key_file` | 部署环境 | — |
| `ldap.openldap.tls.local_private_key_password` | 部署环境 | — |
| `ldap.openldap.tls.validate` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.openldap.tls.validate_hostname` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.openldap.tls.version` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.port` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.read_hosts` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.response_timeout` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.scope.allowed_groups` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.scope.allowed_ous` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.scope.excluded_ous` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.search_attributes` | 部署环境 | — |
| `ldap.search_filter` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.security.dangerous_groups` | 部署环境 | — |
| `ldap.security.protected_groups` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.security.protected_users` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.security.recommended_groups` | 部署环境 | — |
| `ldap.security.require_recommended_group` | 部署环境 | — |
| `ldap.security.service_account_base_dn` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.security.system_admins.exact_matches` | 部署环境 | — |
| `ldap.security.system_admins.patterns` | 部署环境 | — |
| `ldap.security.validate_permissions_on_startup` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.security.validation_mode` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.type` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.use_ssl` | 主配置 YAML | 默认目录 · 连接设置 |
| `ldap.user_dn_template` | 主配置 YAML | 默认目录 · 连接设置 |
| `login.labels.ding` | 主配置 YAML | 登录方式 |
| `login.labels.directory` | 主配置 YAML | 登录方式 |
| `login.labels.entra` | 主配置 YAML | 登录方式 |
| `login.labels.feishu` | 主配置 YAML | 登录方式 |
| `login.labels.larksuite` | 主配置 YAML | 登录方式 |
| `login.labels.lineworks` | 主配置 YAML | 登录方式 |
| `login.labels.oidc` | 主配置 YAML | 登录方式 |
| `login.labels.saml` | 主配置 YAML | 登录方式 |
| `login.labels.slack` | 主配置 YAML | 登录方式 |
| `login.labels.wework` | 主配置 YAML | 登录方式 |
| `login.order` | 主配置 YAML | 登录方式 |
| `login.primary` | 主配置 YAML | 登录方式 |
| `login.show_local_admin` | 主配置 YAML | 登录方式 |
| `mfa.radius.enabled` | 部署环境 | — |
| `mfa.radius.host` | 部署环境 | — |
| `mfa.radius.nas_identifier` | 部署环境 | — |
| `mfa.radius.port` | 部署环境 | — |
| `mfa.radius.secret` | 部署环境 | — |
| `mfa.radius.timeout_seconds` | 部署环境 | — |
| `mock.email.delay_seconds` | 部署环境 | — |
| `mock.email.enabled` | 部署环境 | — |
| `mock.email.failure_rate` | 部署环境 | — |
| `mock.enabled` | 部署环境 | — |
| `mock.inbox.enabled` | 部署环境 | — |
| `mock.inbox.retention_minutes` | 部署环境 | — |
| `mock.scope.allowed_groups` | 部署环境 | — |
| `mock.scope.allowed_realms` | 部署环境 | — |
| `mock.sms.delay_seconds` | 部署环境 | — |
| `mock.sms.enabled` | 部署环境 | — |
| `mock.sms.failure_rate` | 部署环境 | — |
| `monitoring.metrics.enabled` | 部署环境 | — |
| `monitoring.metrics.token` | 部署环境 | — |
| `network.proxy.enabled` | 部署变更单 | — |
| `network.proxy.http_proxy` | 部署环境 | — |
| `network.proxy.https_proxy` | 部署环境 | — |
| `network.proxy.no_proxy` | 部署环境 | — |
| `network.proxy.proxy_password` | 部署环境 | — |
| `network.proxy.proxy_username` | 部署环境 | — |
| `notifications.approvals.channels` | 主配置 YAML | 审批通知 |
| `notifications.approvals.reviewers` | 主配置 YAML | 审批通知 |
| `notifications.email.from_email` | 主配置 YAML | 邮件与 SMTP |
| `notifications.email.host` | 主配置 YAML | 邮件与 SMTP |
| `notifications.email.host_password` | 凭据输入框 | 邮件与 SMTP |
| `notifications.email.host_user` | 主配置 YAML | 邮件与 SMTP |
| `notifications.email.port` | 主配置 YAML | 邮件与 SMTP |
| `notifications.email.timeout` | 主配置 YAML | 邮件与 SMTP |
| `notifications.email.use_ssl` | 主配置 YAML | 邮件与 SMTP |
| `notifications.email.use_tls` | 主配置 YAML | 邮件与 SMTP |
| `notifications.expiry.base_dn` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.channel_priority` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.days` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.enabled` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.expired_days` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.schedule.enabled` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.schedule.realms` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.schedule.time` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.schedule.timezone` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.sms.enabled` | 主配置 YAML | 通知开关与提醒 |
| `notifications.expiry.sms.expired_template_id` | 主配置 YAML | 短信服务 |
| `notifications.expiry.sms.mobile_attribute` | 部署环境 | — |
| `notifications.expiry.sms.test_template_id` | 主配置 YAML | 短信服务 |
| `notifications.expiry.sms.upcoming_template_id` | 主配置 YAML | 短信服务 |
| `notifications.expiry.strategy` | 主配置 YAML | 通知开关与提醒 |
| `notifications.office.expiry.enabled` | 主配置 YAML | 通知开关与提醒 |
| `notifications.office.googlechat.recipient_attribute` | 主配置 YAML | 办公消息 · Google Chat (googlechat) |
| `notifications.office.googlechat.service_account_email` | 主配置 YAML | 办公消息 · Google Chat (googlechat) |
| `notifications.office.googlechat.service_account_key` | 凭据输入框 | 办公消息 · Google Chat (googlechat) |
| `notifications.office.googlechat.workspace_domain_id` | 主配置 YAML | 办公消息 · Google Chat (googlechat) |
| `notifications.office.larksuite.app_id` | 主配置 YAML | 办公消息 · Lark (larksuite) |
| `notifications.office.larksuite.app_secret` | 凭据输入框 | 办公消息 · Lark (larksuite) |
| `notifications.office.larksuite.recipient_attribute` | 主配置 YAML | 办公消息 · Lark (larksuite) |
| `notifications.office.larksuite.tenant_key` | 主配置 YAML | 办公消息 · Lark (larksuite) |
| `notifications.office.lineworks.bot_id` | 主配置 YAML | 办公消息 · LINE WORKS (lineworks) |
| `notifications.office.lineworks.client_id` | 主配置 YAML | 办公消息 · LINE WORKS (lineworks) |
| `notifications.office.lineworks.client_secret` | 凭据输入框 | 办公消息 · LINE WORKS (lineworks) |
| `notifications.office.lineworks.domain_id` | 主配置 YAML | 办公消息 · LINE WORKS (lineworks) |
| `notifications.office.lineworks.private_key_b64` | 凭据输入框 | 办公消息 · LINE WORKS (lineworks) |
| `notifications.office.lineworks.recipient_attribute` | 主配置 YAML | 办公消息 · LINE WORKS (lineworks) |
| `notifications.office.lineworks.service_account` | 主配置 YAML | 办公消息 · LINE WORKS (lineworks) |
| `notifications.office.mattermost.bot_token` | 凭据输入框 | 办公消息 · Mattermost (mattermost) |
| `notifications.office.mattermost.bot_user_id` | 主配置 YAML | 办公消息 · Mattermost (mattermost) |
| `notifications.office.mattermost.recipient_attribute` | 主配置 YAML | 办公消息 · Mattermost (mattermost) |
| `notifications.office.mattermost.server_url` | 主配置 YAML | 办公消息 · Mattermost (mattermost) |
| `notifications.office.mattermost.team_id` | 主配置 YAML | 办公消息 · Mattermost (mattermost) |
| `notifications.office.operations.enabled` | 主配置 YAML | 通知开关与提醒 |
| `notifications.office.slack.bot_token` | 凭据输入框 | 办公消息 · Slack (slack) |
| `notifications.office.slack.recipient_attribute` | 主配置 YAML | 办公消息 · Slack (slack) |
| `notifications.office.slack.workspace_id` | 主配置 YAML | 办公消息 · Slack (slack) |
| `notifications.office.teams.app_id` | 主配置 YAML | 办公消息 · Microsoft Teams (teams) |
| `notifications.office.teams.client_secret` | 凭据输入框 | 办公消息 · Microsoft Teams (teams) |
| `notifications.office.teams.recipient_attribute` | 主配置 YAML | 办公消息 · Microsoft Teams (teams) |
| `notifications.office.teams.tenant_id` | 主配置 YAML | 办公消息 · Microsoft Teams (teams) |
| `notifications.office.webex.bot_person_id` | 主配置 YAML | 办公消息 · Webex (webex) |
| `notifications.office.webex.bot_token` | 凭据输入框 | 办公消息 · Webex (webex) |
| `notifications.office.webex.org_id` | 主配置 YAML | 办公消息 · Webex (webex) |
| `notifications.office.webex.recipient_attribute` | 主配置 YAML | 办公消息 · Webex (webex) |
| `notifications.office.whatsapp.access_token` | 凭据输入框 | 办公消息 · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.api_version` | 主配置 YAML | 办公消息 · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.phone_number_id` | 主配置 YAML | 办公消息 · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.recipient_attribute` | 主配置 YAML | 办公消息 · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.templates` | 主配置 YAML | 办公消息 · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.waba_id` | 主配置 YAML | 办公消息 · WhatsApp Business (whatsapp) |
| `notifications.operations.enabled` | 主配置 YAML | 通知开关与提醒 |
| `notifications.security.enabled` | 主配置 YAML | 通知开关与提醒 |
| `notifications.templates.change.body` | 主配置 YAML | 通知文案 |
| `notifications.templates.change.subject` | 主配置 YAML | 通知文案 |
| `notifications.templates.expired.body` | 主配置 YAML | 通知文案 |
| `notifications.templates.expired.subject` | 主配置 YAML | 通知文案 |
| `notifications.templates.expiry.body` | 主配置 YAML | 通知文案 |
| `notifications.templates.expiry.subject` | 主配置 YAML | 通知文案 |
| `notifications.templates.reset.body` | 主配置 YAML | 通知文案 |
| `notifications.templates.reset.subject` | 主配置 YAML | 通知文案 |
| `notifications.templates.unlock.body` | 主配置 YAML | 通知文案 |
| `notifications.templates.unlock.subject` | 主配置 YAML | 通知文案 |
| `oauth.home_url` | 主配置 YAML | 站点地址与回调 |
| `oauth.redirect_url_prefix` | 主配置 YAML | 站点地址与回调 |
| `oauth.user_identifier_mapping.ding.fallback` | 主配置 YAML | 默认目录 · 钉钉 |
| `oauth.user_identifier_mapping.ding.primary` | 主配置 YAML | 默认目录 · 钉钉 |
| `oauth.user_identifier_mapping.feishu.fallback` | 主配置 YAML | 默认目录 · 飞书 |
| `oauth.user_identifier_mapping.feishu.primary` | 主配置 YAML | 默认目录 · 飞书 |
| `oauth.user_identifier_mapping.wework.fallback` | 主配置 YAML | 默认目录 · 企业微信 |
| `oauth.user_identifier_mapping.wework.primary` | 主配置 YAML | 默认目录 · 企业微信 |
| `oauth_providers.ding.app_id` | 主配置 YAML | 默认目录 · 钉钉 |
| `oauth_providers.ding.app_key` | 主配置 YAML | 默认目录 · 钉钉 |
| `oauth_providers.ding.app_secret` | 凭据输入框 | 默认目录 · 钉钉 |
| `oauth_providers.ding.corp_id` | 主配置 YAML | 默认目录 · 钉钉 |
| `oauth_providers.ding.provider_name` | 部署环境 | — |
| `oauth_providers.entra.client_id` | 主配置 YAML | 默认目录 · Microsoft Entra ID |
| `oauth_providers.entra.client_secret` | 凭据输入框 | 默认目录 · Microsoft Entra ID |
| `oauth_providers.entra.directory_attribute` | 主配置 YAML | 默认目录 · Microsoft Entra ID |
| `oauth_providers.entra.tenant_id` | 主配置 YAML | 默认目录 · Microsoft Entra ID |
| `oauth_providers.feishu.app_id` | 主配置 YAML | 默认目录 · 飞书 |
| `oauth_providers.feishu.app_secret` | 凭据输入框 | 默认目录 · 飞书 |
| `oauth_providers.feishu.provider_name` | 部署环境 | — |
| `oauth_providers.feishu.tenant_key` | 主配置 YAML | 默认目录 · 飞书 |
| `oauth_providers.feishu.user_identifier_mapping` | 部署环境 | — |
| `oauth_providers.larksuite.app_id` | 主配置 YAML | 默认目录 · Lark |
| `oauth_providers.larksuite.app_secret` | 凭据输入框 | 默认目录 · Lark |
| `oauth_providers.larksuite.tenant_key` | 主配置 YAML | 默认目录 · Lark |
| `oauth_providers.larksuite.trust_user_id_mapping` | 主配置 YAML | 默认目录 · Lark |
| `oauth_providers.lineworks.client_id` | 主配置 YAML | 默认目录 · LINE WORKS |
| `oauth_providers.lineworks.client_secret` | 凭据输入框 | 默认目录 · LINE WORKS |
| `oauth_providers.lineworks.directory_attribute` | 主配置 YAML | 默认目录 · LINE WORKS |
| `oauth_providers.lineworks.tenant_id` | 主配置 YAML | 默认目录 · LINE WORKS |
| `oauth_providers.oidc.allowed_email_domains` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.oidc.backchannel_origin` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.oidc.ca_certs_file` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.oidc.client_id` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.oidc.client_secret` | 凭据输入框 | 默认目录 · OIDC |
| `oauth_providers.oidc.console_login` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.oidc.issuer` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.oidc.tenant_claim` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.oidc.tenant_value` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.oidc.token_endpoint_auth_method` | 主配置 YAML | 默认目录 · OIDC |
| `oauth_providers.slack.client_id` | 主配置 YAML | 默认目录 · Slack |
| `oauth_providers.slack.client_secret` | 凭据输入框 | 默认目录 · Slack |
| `oauth_providers.slack.directory_attribute` | 主配置 YAML | 默认目录 · Slack |
| `oauth_providers.slack.workspace_id` | 主配置 YAML | 默认目录 · Slack |
| `oauth_providers.wework.agent_id` | 主配置 YAML | 默认目录 · 企业微信 |
| `oauth_providers.wework.agent_secret` | 凭据输入框 | 默认目录 · 企业微信 |
| `oauth_providers.wework.corp_id` | 主配置 YAML | 默认目录 · 企业微信 |
| `oauth_providers.wework.provider_name` | 部署环境 | — |
| `oauth_providers.wework.scope` | 主配置 YAML | 默认目录 · 企业微信 |
| `oauth_providers.wework.trust_userid_mapping` | 主配置 YAML | 默认目录 · 企业微信 |
| `office_links.enabled` | 部署环境 | — |
| `office_links.fernet_key` | 部署环境 | — |
| `password_policy.forbidden_password_file` | 部署环境 | — |
| `password_policy.forbidden_patterns` | 主配置 YAML | 密码策略 |
| `password_policy.forbidden_regex` | 部署环境 | — |
| `password_policy.max_length` | 主配置 YAML | 密码策略 |
| `password_policy.min_length` | 主配置 YAML | 密码策略 |
| `password_policy.require_digits` | 主配置 YAML | 密码策略 |
| `password_policy.require_lowercase` | 主配置 YAML | 密码策略 |
| `password_policy.require_special_chars` | 主配置 YAML | 密码策略 |
| `password_policy.require_uppercase` | 主配置 YAML | 密码策略 |
| `recovery.allow_personal_contacts` | 主配置 YAML | 默认目录 · 账号找回 |
| `recovery.directory.email_attribute` | 主配置 YAML | 默认目录 · 账号找回 |
| `recovery.directory.sms_attribute` | 主配置 YAML | 默认目录 · 账号找回 |
| `recovery.personal_contact_sms_notice_template` | 主配置 YAML | 短信服务 |
| `recovery.reset` | 主配置 YAML | 默认目录 · 账号找回 |
| `recovery.unlock` | 主配置 YAML | 默认目录 · 账号找回 |
| `security.oauth_code.code_ttl` | 主配置 YAML | 会话与限流 |
| `security.rate_limiting.default_max_attempts` | 主配置 YAML | 会话与限流 |
| `security.rate_limiting.default_window_seconds` | 主配置 YAML | 会话与限流 |
| `security.rate_limiting.enabled` | 主配置 YAML | 会话与限流 |
| `security.rate_limiting.ip.max_attempts` | 主配置 YAML | 会话与限流 |
| `security.rate_limiting.ip.window_seconds` | 主配置 YAML | 会话与限流 |
| `security.rate_limiting.oauth.max_attempts` | 部署环境 | — |
| `security.rate_limiting.oauth.window_seconds` | 部署环境 | — |
| `security.rate_limiting.user.max_attempts` | 主配置 YAML | 会话与限流 |
| `security.rate_limiting.user.window_seconds` | 主配置 YAML | 会话与限流 |
| `security.session.absolute_timeout` | 主配置 YAML | 会话与限流 |
| `security.session.check_user_agent` | 部署环境 | — |
| `security.session.max_lifetime` | 主配置 YAML | 会话与限流 |
| `security.session.strict_ip_check` | 部署环境 | — |
| `sms.aliyun.access_key_id` | 凭据输入框 | 短信服务 · 阿里云 |
| `sms.aliyun.access_key_secret` | 凭据输入框 | 短信服务 · 阿里云 |
| `sms.aliyun.region_id` | 主配置 YAML | 短信服务 · 阿里云 |
| `sms.aliyun.sign_name` | 主配置 YAML | 短信服务 · 阿里云 |
| `sms.aliyun.template_code` | 主配置 YAML | 短信服务 · 阿里云 |
| `sms.aws.access_key_id` | 主配置 YAML | AWS End User Messaging SMS (sms.aws) |
| `sms.aws.origination_identity` | 主配置 YAML | AWS End User Messaging SMS (sms.aws) |
| `sms.aws.region` | 主配置 YAML | AWS End User Messaging SMS (sms.aws) |
| `sms.aws.secret_access_key` | 凭据输入框 | AWS End User Messaging SMS (sms.aws) |
| `sms.aws.session_token` | 凭据输入框 | AWS End User Messaging SMS (sms.aws) |
| `sms.azure.access_key` | 凭据输入框 | Azure Communication Services SMS (sms.azure) |
| `sms.azure.resource_name` | 主配置 YAML | Azure Communication Services SMS (sms.azure) |
| `sms.azure.sender` | 主配置 YAML | Azure Communication Services SMS (sms.azure) |
| `sms.bird.api_key` | 凭据输入框 | Bird (sms.bird) |
| `sms.bird.region` | 主配置 YAML | Bird (sms.bird) |
| `sms.bird.sender` | 主配置 YAML | Bird (sms.bird) |
| `sms.code.code_type` | 主配置 YAML | 短信验证参数 |
| `sms.code.expire_seconds` | 主配置 YAML | 短信验证参数 |
| `sms.code.length` | 主配置 YAML | 短信验证参数 |
| `sms.enabled` | 主配置 YAML | 短信服务 |
| `sms.http.allow_private` | 部署环境 | HTTP SMS (sms.http) |
| `sms.http.auth_endpoint` | 部署环境 | HTTP SMS (sms.http) |
| `sms.http.auth_mode` | 部署环境 | HTTP SMS (sms.http) |
| `sms.http.auth_secret` | 部署环境 | HTTP SMS (sms.http) |
| `sms.http.auth_username` | 部署环境 | HTTP SMS (sms.http) |
| `sms.http.code_field` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.endpoint` | 部署环境 | HTTP SMS (sms.http) |
| `sms.http.expires_at_field` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.format` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.kind_field` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.message_field` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.operation_field` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.recipient_field` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.static_fields` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.success_field` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.success_status` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.http.success_value` | 主配置 YAML | HTTP SMS (sms.http) |
| `sms.huawei.api_url` | 主配置 YAML | 短信服务 · 华为云 |
| `sms.huawei.app_key` | 凭据输入框 | 短信服务 · 华为云 |
| `sms.huawei.app_secret` | 凭据输入框 | 短信服务 · 华为云 |
| `sms.huawei.sender` | 主配置 YAML | 短信服务 · 华为云 |
| `sms.huawei.signature` | 主配置 YAML | 短信服务 · 华为云 |
| `sms.huawei.template_id` | 主配置 YAML | 短信服务 · 华为云 |
| `sms.infobip.api_host` | 主配置 YAML | Infobip (sms.infobip) |
| `sms.infobip.api_key` | 凭据输入框 | Infobip (sms.infobip) |
| `sms.infobip.sender` | 主配置 YAML | Infobip (sms.infobip) |
| `sms.mobile_mapping.sources` | 部署环境 | — |
| `sms.mock.auto_pass` | 部署环境 | — |
| `sms.mock.fail_rate` | 部署环境 | — |
| `sms.mock.simulate_delay` | 部署环境 | — |
| `sms.provider` | 主配置 YAML | 短信服务 |
| `sms.rate_limiting.same_mobile_daily_limit` | 主配置 YAML | 短信验证参数 |
| `sms.rate_limiting.same_mobile_interval` | 主配置 YAML | 短信验证参数 |
| `sms.rate_limiting.verify_max_attempts` | 主配置 YAML | 短信验证参数 |
| `sms.sinch.app_id` | 主配置 YAML | Sinch (sms.sinch) |
| `sms.sinch.key_id` | 主配置 YAML | Sinch (sms.sinch) |
| `sms.sinch.key_secret` | 凭据输入框 | Sinch (sms.sinch) |
| `sms.sinch.project_id` | 主配置 YAML | Sinch (sms.sinch) |
| `sms.sinch.region` | 主配置 YAML | Sinch (sms.sinch) |
| `sms.sinch.sender` | 主配置 YAML | Sinch (sms.sinch) |
| `sms.tencent.region` | 主配置 YAML | 短信服务 · 腾讯云 |
| `sms.tencent.sdk_app_id` | 主配置 YAML | 短信服务 · 腾讯云 |
| `sms.tencent.secret_id` | 凭据输入框 | 短信服务 · 腾讯云 |
| `sms.tencent.secret_key` | 凭据输入框 | 短信服务 · 腾讯云 |
| `sms.tencent.sign_name` | 主配置 YAML | 短信服务 · 腾讯云 |
| `sms.tencent.template_id` | 主配置 YAML | 短信服务 · 腾讯云 |
| `sms.twilio.account_sid` | 主配置 YAML | Twilio (sms.twilio) |
| `sms.twilio.api_key_secret` | 凭据输入框 | Twilio (sms.twilio) |
| `sms.twilio.api_key_sid` | 主配置 YAML | Twilio (sms.twilio) |
| `sms.twilio.messaging_service_sid` | 主配置 YAML | Twilio (sms.twilio) |
| `sms.vonage.api_key` | 主配置 YAML | Vonage (sms.vonage) |
| `sms.vonage.api_secret` | 凭据输入框 | Vonage (sms.vonage) |
| `sms.vonage.region` | 主配置 YAML | Vonage (sms.vonage) |
| `sms.vonage.sender` | 主配置 YAML | Vonage (sms.vonage) |

在项目根目录和已安装测试依赖的环境中运行下列命令更新清单。

```bash
# 使用内置测试设置读取样例和已注册模块，重新生成本页。
python -m tests.lab.config_inventory > docs/configuration-fields.md
```
