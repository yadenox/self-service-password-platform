# Configuration field inventory

[简体中文](../configuration-fields.md) · **English** · [Documentation](README.md)

New deployments load `config.yaml`. In [native file mode](file-config.md), use Configuration Center forms for supported fields or the YAML editor for the full file. Supply secrets through the deployment environment and reference them in YAML. For field syntax and IDE hints, see the [bundled example](../../conf/config.en.yaml.example).

The inventory combines fields set in the [bundled example](../../conf/config.en.yaml.example) with fields that Configuration Center exposes for that example. Each field counts as one entry. Commented examples, fields repeated across directory realms, and uninstalled extensions are excluded. The table omits configuration values.

## Legacy maintenance options

The maintenance options and group labels in the tables describe deployments that retain [database-managed configuration](managed-config.md).

| Preferred maintenance option | Fields | Action |
| --- | ---: | --- |
| Main configuration YAML | 253 | Save a draft in Configuration Center, review the diff, and publish. |
| Credential input | 33 | Replace the credential in its module under **Update Credentials** (更新凭据). Leave the input blank to keep the current value. |
| Deployment change file | 6 | Open the Deployment Change Tool under Advanced Tools and load the current deployment. Download the change file for the deployment operator to merge, preflight, and apply. |
| Deployment environment | 106 | Check the original deployment files, environment variables, and mounted files. This category includes protected fields and example placeholders that the tool cannot export as editable fields. |

Main configuration YAML shows explicitly configured fields. Open **Add Configuration Section** (添加配置段) to find fields that are missing. Directory connection targets must match the configured allowlist. Extensions can expose fields for editing by registering them. Before changing LDAP hosts, read [Switch LDAP servers](directory.md#switch-ldap-servers-in-the-configuration-center). See [Configuration Center](managed-config.md) for publishing and deployment.

| Field | Preferred maintenance option | Configuration Center group |
| --- | --- | --- |
| `app.auto_redirect_in_mobile` | Main configuration YAML | Site and branding |
| `app.auto_redirect_in_office_clients` | Main configuration YAML | Site and branding |
| `app.debug` | Deployment change file | — |
| `app.landing_page` | Main configuration YAML | Site and branding |
| `app.secret_key` | Deployment environment | — |
| `app.title` | Main configuration YAML | Site and branding |
| `app.trust_proxy_headers` | Deployment environment | — |
| `approvals.enabled` | Main configuration YAML | Approvals |
| `approvals.operations` | Main configuration YAML | Approvals |
| `approvals.realms` | Main configuration YAML | Approvals |
| `approvals.ttl_seconds` | Main configuration YAML | Approvals |
| `auth.directory_login` | Main configuration YAML | Default directory · Authentication options |
| `auth.providers` | Main configuration YAML | Default directory · Authentication options |
| `auth.session_expire_at_browser_close` | Main configuration YAML | Sessions and rate limiting |
| `auth.session_timeout` | Main configuration YAML | Sessions and rate limiting |
| `branding.account.display_name` | Main configuration YAML | Site and branding |
| `branding.account.domain_display` | Main configuration YAML | Site and branding |
| `branding.account.show_login_method` | Main configuration YAML | Site and branding |
| `branding.account.username_format` | Main configuration YAML | Site and branding |
| `branding.favicon` | Main configuration YAML | Site and branding |
| `branding.footer.copyright` | Main configuration YAML | Site and branding |
| `branding.logo` | Main configuration YAML | Site and branding |
| `branding.name` | Main configuration YAML | Site and branding |
| `branding.office_client.show_logout` | Main configuration YAML | Site and branding |
| `branding.office_client.show_switch_account` | Main configuration YAML | Site and branding |
| `branding.organization` | Main configuration YAML | Site and branding |
| `branding.support.email` | Main configuration YAML | Site and branding |
| `branding.support.name` | Main configuration YAML | Site and branding |
| `branding.support.phone` | Main configuration YAML | Site and branding |
| `branding.theme.background_color` | Main configuration YAML | Site and branding |
| `branding.theme.border_radius` | Main configuration YAML | Site and branding |
| `branding.theme.primary_color` | Main configuration YAML | Site and branding |
| `branding.title_mode` | Main configuration YAML | Site and branding |
| `cache.backend` | Deployment change file | — |
| `cache.database.path` | Deployment environment | — |
| `cache.database.table_name` | Deployment environment | — |
| `cache.file.cull_frequency` | Deployment environment | — |
| `cache.file.location` | Deployment environment | — |
| `cache.file.max_entries` | Deployment environment | — |
| `cache.key_prefix` | Deployment environment | — |
| `cache.memory.cull_frequency` | Deployment environment | — |
| `cache.memory.location` | Deployment environment | — |
| `cache.memory.max_entries` | Deployment environment | — |
| `cache.redis.url` | Deployment environment | — |
| `control.audit_retention_days` | Deployment environment | — |
| `control.database.engine` | Deployment environment | — |
| `control.database.name` | Deployment environment | — |
| `control.enabled` | Deployment change file | — |
| `control.file_config` | Deployment environment | — |
| `control.managed_config` | Deployment change file | — |
| `ldap.ad.account_status.disabled` | Deployment environment | — |
| `ldap.ad.account_status.enabled` | Deployment environment | — |
| `ldap.ad.account_status.locked` | Deployment environment | — |
| `ldap.ad.account_status.password_expired` | Deployment environment | — |
| `ldap.ad.attributes.account_control` | Deployment environment | — |
| `ldap.ad.attributes.lockout_time` | Deployment environment | — |
| `ldap.ad.attributes.member_of` | Deployment environment | — |
| `ldap.ad.attributes.object_class` | Deployment environment | — |
| `ldap.ad.attributes.password` | Deployment environment | — |
| `ldap.ad.attributes.username` | Deployment environment | — |
| `ldap.ad.authentication` | Main configuration YAML | Default directory · Connection settings |
| `ldap.ad.channel_binding` | Main configuration YAML | Default directory · Connection settings |
| `ldap.ad.tls.ca_certs_file` | Main configuration YAML | Default directory · Connection settings |
| `ldap.ad.tls.ca_certs_path` | Main configuration YAML | Default directory · Connection settings |
| `ldap.ad.tls.ciphers` | Deployment environment | — |
| `ldap.ad.tls.local_certificate_file` | Deployment environment | — |
| `ldap.ad.tls.local_private_key_file` | Deployment environment | — |
| `ldap.ad.tls.local_private_key_password` | Deployment environment | — |
| `ldap.ad.tls.validate` | Main configuration YAML | Default directory · Connection settings |
| `ldap.ad.tls.validate_hostname` | Main configuration YAML | Default directory · Connection settings |
| `ldap.ad.tls.version` | Main configuration YAML | Default directory · Connection settings |
| `ldap.base_dn` | Main configuration YAML | Default directory · Connection settings |
| `ldap.connection_timeout` | Main configuration YAML | Default directory · Connection settings |
| `ldap.domain` | Main configuration YAML | Default directory · Connection settings |
| `ldap.groups_base_dn` | Main configuration YAML | Default directory · Connection settings |
| `ldap.host` | Main configuration YAML | Default directory · Connection settings |
| `ldap.login_password` | Credential input | Default directory · Connection settings |
| `ldap.login_user` | Main configuration YAML | Default directory · Connection settings |
| `ldap.openldap.account_status.auto_detect_mechanism` | Deployment environment | — |
| `ldap.openldap.account_status.disable_detection` | Deployment environment | — |
| `ldap.openldap.account_status.disabled` | Deployment environment | — |
| `ldap.openldap.account_status.disabled_attribute` | Deployment environment | — |
| `ldap.openldap.account_status.enabled` | Deployment environment | — |
| `ldap.openldap.account_status.lock_detection` | Deployment environment | — |
| `ldap.openldap.account_status.locked` | Deployment environment | — |
| `ldap.openldap.account_status.locked_attribute` | Deployment environment | — |
| `ldap.openldap.account_status.password_expired` | Deployment environment | — |
| `ldap.openldap.attributes.account_control` | Deployment environment | — |
| `ldap.openldap.attributes.lockout_time` | Deployment environment | — |
| `ldap.openldap.attributes.member_of` | Deployment environment | — |
| `ldap.openldap.attributes.object_class` | Deployment environment | — |
| `ldap.openldap.attributes.password` | Deployment environment | — |
| `ldap.openldap.attributes.username` | Deployment environment | — |
| `ldap.openldap.authentication` | Main configuration YAML | Default directory · Connection settings |
| `ldap.openldap.memberof_overlay` | Deployment change file | — |
| `ldap.openldap.password_hash` | Deployment environment | — |
| `ldap.openldap.ppolicy.detect_user_policy` | Deployment environment | — |
| `ldap.openldap.ppolicy.enabled` | Deployment environment | — |
| `ldap.openldap.ppolicy.policy_dn` | Deployment environment | — |
| `ldap.openldap.tls.ca_certs_file` | Main configuration YAML | Default directory · Connection settings |
| `ldap.openldap.tls.ca_certs_path` | Main configuration YAML | Default directory · Connection settings |
| `ldap.openldap.tls.ciphers` | Deployment environment | — |
| `ldap.openldap.tls.local_certificate_file` | Deployment environment | — |
| `ldap.openldap.tls.local_private_key_file` | Deployment environment | — |
| `ldap.openldap.tls.local_private_key_password` | Deployment environment | — |
| `ldap.openldap.tls.validate` | Main configuration YAML | Default directory · Connection settings |
| `ldap.openldap.tls.validate_hostname` | Main configuration YAML | Default directory · Connection settings |
| `ldap.openldap.tls.version` | Main configuration YAML | Default directory · Connection settings |
| `ldap.port` | Main configuration YAML | Default directory · Connection settings |
| `ldap.read_hosts` | Main configuration YAML | Default directory · Connection settings |
| `ldap.response_timeout` | Main configuration YAML | Default directory · Connection settings |
| `ldap.scope.allowed_groups` | Main configuration YAML | Default directory · Connection settings |
| `ldap.scope.allowed_ous` | Main configuration YAML | Default directory · Connection settings |
| `ldap.scope.excluded_ous` | Main configuration YAML | Default directory · Connection settings |
| `ldap.search_attributes` | Deployment environment | — |
| `ldap.search_filter` | Main configuration YAML | Default directory · Connection settings |
| `ldap.security.dangerous_groups` | Deployment environment | — |
| `ldap.security.protected_groups` | Main configuration YAML | Default directory · Connection settings |
| `ldap.security.protected_users` | Main configuration YAML | Default directory · Connection settings |
| `ldap.security.recommended_groups` | Deployment environment | — |
| `ldap.security.require_recommended_group` | Deployment environment | — |
| `ldap.security.service_account_base_dn` | Main configuration YAML | Default directory · Connection settings |
| `ldap.security.system_admins.exact_matches` | Deployment environment | — |
| `ldap.security.system_admins.patterns` | Deployment environment | — |
| `ldap.security.validate_permissions_on_startup` | Main configuration YAML | Default directory · Connection settings |
| `ldap.security.validation_mode` | Main configuration YAML | Default directory · Connection settings |
| `ldap.type` | Main configuration YAML | Default directory · Connection settings |
| `ldap.use_ssl` | Main configuration YAML | Default directory · Connection settings |
| `ldap.user_dn_template` | Main configuration YAML | Default directory · Connection settings |
| `login.labels.ding` | Main configuration YAML | Sign-in methods |
| `login.labels.directory` | Main configuration YAML | Sign-in methods |
| `login.labels.entra` | Main configuration YAML | Sign-in methods |
| `login.labels.feishu` | Main configuration YAML | Sign-in methods |
| `login.labels.larksuite` | Main configuration YAML | Sign-in methods |
| `login.labels.lineworks` | Main configuration YAML | Sign-in methods |
| `login.labels.oidc` | Main configuration YAML | Sign-in methods |
| `login.labels.saml` | Main configuration YAML | Sign-in methods |
| `login.labels.slack` | Main configuration YAML | Sign-in methods |
| `login.labels.wework` | Main configuration YAML | Sign-in methods |
| `login.order` | Main configuration YAML | Sign-in methods |
| `login.primary` | Main configuration YAML | Sign-in methods |
| `login.show_local_admin` | Main configuration YAML | Sign-in methods |
| `mfa.radius.enabled` | Deployment environment | — |
| `mfa.radius.host` | Deployment environment | — |
| `mfa.radius.nas_identifier` | Deployment environment | — |
| `mfa.radius.port` | Deployment environment | — |
| `mfa.radius.secret` | Deployment environment | — |
| `mfa.radius.timeout_seconds` | Deployment environment | — |
| `mock.email.delay_seconds` | Deployment environment | — |
| `mock.email.enabled` | Deployment environment | — |
| `mock.email.failure_rate` | Deployment environment | — |
| `mock.enabled` | Deployment environment | — |
| `mock.inbox.enabled` | Deployment environment | — |
| `mock.inbox.retention_minutes` | Deployment environment | — |
| `mock.scope.allowed_groups` | Deployment environment | — |
| `mock.scope.allowed_realms` | Deployment environment | — |
| `mock.sms.delay_seconds` | Deployment environment | — |
| `mock.sms.enabled` | Deployment environment | — |
| `mock.sms.failure_rate` | Deployment environment | — |
| `monitoring.metrics.enabled` | Deployment environment | — |
| `monitoring.metrics.token` | Deployment environment | — |
| `network.proxy.enabled` | Deployment change file | — |
| `network.proxy.http_proxy` | Deployment environment | — |
| `network.proxy.https_proxy` | Deployment environment | — |
| `network.proxy.no_proxy` | Deployment environment | — |
| `network.proxy.proxy_password` | Deployment environment | — |
| `network.proxy.proxy_username` | Deployment environment | — |
| `notifications.approvals.channels` | Main configuration YAML | Approval notifications |
| `notifications.approvals.reviewers` | Main configuration YAML | Approval notifications |
| `notifications.email.from_email` | Main configuration YAML | Email and SMTP |
| `notifications.email.host` | Main configuration YAML | Email and SMTP |
| `notifications.email.host_password` | Credential input | Email and SMTP |
| `notifications.email.host_user` | Main configuration YAML | Email and SMTP |
| `notifications.email.port` | Main configuration YAML | Email and SMTP |
| `notifications.email.timeout` | Main configuration YAML | Email and SMTP |
| `notifications.email.use_ssl` | Main configuration YAML | Email and SMTP |
| `notifications.email.use_tls` | Main configuration YAML | Email and SMTP |
| `notifications.expiry.base_dn` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.channel_priority` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.days` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.enabled` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.expired_days` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.schedule.enabled` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.schedule.realms` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.schedule.time` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.schedule.timezone` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.sms.enabled` | Main configuration YAML | Notification settings and reminders |
| `notifications.expiry.sms.expired_template_id` | Main configuration YAML | SMS service |
| `notifications.expiry.sms.mobile_attribute` | Deployment environment | — |
| `notifications.expiry.sms.test_template_id` | Main configuration YAML | SMS service |
| `notifications.expiry.sms.upcoming_template_id` | Main configuration YAML | SMS service |
| `notifications.expiry.strategy` | Main configuration YAML | Notification settings and reminders |
| `notifications.office.expiry.enabled` | Main configuration YAML | Notification settings and reminders |
| `notifications.office.googlechat.recipient_attribute` | Main configuration YAML | Workplace messages · Google Chat (googlechat) |
| `notifications.office.googlechat.service_account_email` | Main configuration YAML | Workplace messages · Google Chat (googlechat) |
| `notifications.office.googlechat.service_account_key` | Credential input | Workplace messages · Google Chat (googlechat) |
| `notifications.office.googlechat.workspace_domain_id` | Main configuration YAML | Workplace messages · Google Chat (googlechat) |
| `notifications.office.larksuite.app_id` | Main configuration YAML | Workplace messages · Lark (larksuite) |
| `notifications.office.larksuite.app_secret` | Credential input | Workplace messages · Lark (larksuite) |
| `notifications.office.larksuite.recipient_attribute` | Main configuration YAML | Workplace messages · Lark (larksuite) |
| `notifications.office.larksuite.tenant_key` | Main configuration YAML | Workplace messages · Lark (larksuite) |
| `notifications.office.lineworks.bot_id` | Main configuration YAML | Workplace messages · LINE WORKS (lineworks) |
| `notifications.office.lineworks.client_id` | Main configuration YAML | Workplace messages · LINE WORKS (lineworks) |
| `notifications.office.lineworks.client_secret` | Credential input | Workplace messages · LINE WORKS (lineworks) |
| `notifications.office.lineworks.domain_id` | Main configuration YAML | Workplace messages · LINE WORKS (lineworks) |
| `notifications.office.lineworks.private_key_b64` | Credential input | Workplace messages · LINE WORKS (lineworks) |
| `notifications.office.lineworks.recipient_attribute` | Main configuration YAML | Workplace messages · LINE WORKS (lineworks) |
| `notifications.office.lineworks.service_account` | Main configuration YAML | Workplace messages · LINE WORKS (lineworks) |
| `notifications.office.mattermost.bot_token` | Credential input | Workplace messages · Mattermost (mattermost) |
| `notifications.office.mattermost.bot_user_id` | Main configuration YAML | Workplace messages · Mattermost (mattermost) |
| `notifications.office.mattermost.recipient_attribute` | Main configuration YAML | Workplace messages · Mattermost (mattermost) |
| `notifications.office.mattermost.server_url` | Main configuration YAML | Workplace messages · Mattermost (mattermost) |
| `notifications.office.mattermost.team_id` | Main configuration YAML | Workplace messages · Mattermost (mattermost) |
| `notifications.office.operations.enabled` | Main configuration YAML | Notification settings and reminders |
| `notifications.office.slack.bot_token` | Credential input | Workplace messages · Slack (slack) |
| `notifications.office.slack.recipient_attribute` | Main configuration YAML | Workplace messages · Slack (slack) |
| `notifications.office.slack.workspace_id` | Main configuration YAML | Workplace messages · Slack (slack) |
| `notifications.office.teams.app_id` | Main configuration YAML | Workplace messages · Microsoft Teams (teams) |
| `notifications.office.teams.client_secret` | Credential input | Workplace messages · Microsoft Teams (teams) |
| `notifications.office.teams.recipient_attribute` | Main configuration YAML | Workplace messages · Microsoft Teams (teams) |
| `notifications.office.teams.tenant_id` | Main configuration YAML | Workplace messages · Microsoft Teams (teams) |
| `notifications.office.webex.bot_person_id` | Main configuration YAML | Workplace messages · Webex (webex) |
| `notifications.office.webex.bot_token` | Credential input | Workplace messages · Webex (webex) |
| `notifications.office.webex.org_id` | Main configuration YAML | Workplace messages · Webex (webex) |
| `notifications.office.webex.recipient_attribute` | Main configuration YAML | Workplace messages · Webex (webex) |
| `notifications.office.whatsapp.access_token` | Credential input | Workplace messages · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.api_version` | Main configuration YAML | Workplace messages · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.phone_number_id` | Main configuration YAML | Workplace messages · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.recipient_attribute` | Main configuration YAML | Workplace messages · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.templates` | Main configuration YAML | Workplace messages · WhatsApp Business (whatsapp) |
| `notifications.office.whatsapp.waba_id` | Main configuration YAML | Workplace messages · WhatsApp Business (whatsapp) |
| `notifications.operations.enabled` | Main configuration YAML | Notification settings and reminders |
| `notifications.security.enabled` | Main configuration YAML | Notification settings and reminders |
| `notifications.templates.change.body` | Main configuration YAML | Notification templates |
| `notifications.templates.change.subject` | Main configuration YAML | Notification templates |
| `notifications.templates.expired.body` | Main configuration YAML | Notification templates |
| `notifications.templates.expired.subject` | Main configuration YAML | Notification templates |
| `notifications.templates.expiry.body` | Main configuration YAML | Notification templates |
| `notifications.templates.expiry.subject` | Main configuration YAML | Notification templates |
| `notifications.templates.reset.body` | Main configuration YAML | Notification templates |
| `notifications.templates.reset.subject` | Main configuration YAML | Notification templates |
| `notifications.templates.unlock.body` | Main configuration YAML | Notification templates |
| `notifications.templates.unlock.subject` | Main configuration YAML | Notification templates |
| `oauth.home_url` | Main configuration YAML | Site URLs and callbacks |
| `oauth.redirect_url_prefix` | Main configuration YAML | Site URLs and callbacks |
| `oauth.user_identifier_mapping.ding.fallback` | Main configuration YAML | Default directory · DingTalk |
| `oauth.user_identifier_mapping.ding.primary` | Main configuration YAML | Default directory · DingTalk |
| `oauth.user_identifier_mapping.feishu.fallback` | Main configuration YAML | Default directory · Feishu |
| `oauth.user_identifier_mapping.feishu.primary` | Main configuration YAML | Default directory · Feishu |
| `oauth.user_identifier_mapping.wework.fallback` | Main configuration YAML | Default directory · WeCom |
| `oauth.user_identifier_mapping.wework.primary` | Main configuration YAML | Default directory · WeCom |
| `oauth_providers.ding.app_id` | Main configuration YAML | Default directory · DingTalk |
| `oauth_providers.ding.app_key` | Main configuration YAML | Default directory · DingTalk |
| `oauth_providers.ding.app_secret` | Credential input | Default directory · DingTalk |
| `oauth_providers.ding.corp_id` | Main configuration YAML | Default directory · DingTalk |
| `oauth_providers.ding.provider_name` | Deployment environment | — |
| `oauth_providers.entra.client_id` | Main configuration YAML | Default directory · Microsoft Entra ID |
| `oauth_providers.entra.client_secret` | Credential input | Default directory · Microsoft Entra ID |
| `oauth_providers.entra.directory_attribute` | Main configuration YAML | Default directory · Microsoft Entra ID |
| `oauth_providers.entra.tenant_id` | Main configuration YAML | Default directory · Microsoft Entra ID |
| `oauth_providers.feishu.app_id` | Main configuration YAML | Default directory · Feishu |
| `oauth_providers.feishu.app_secret` | Credential input | Default directory · Feishu |
| `oauth_providers.feishu.provider_name` | Deployment environment | — |
| `oauth_providers.feishu.tenant_key` | Main configuration YAML | Default directory · Feishu |
| `oauth_providers.feishu.user_identifier_mapping` | Deployment environment | — |
| `oauth_providers.larksuite.app_id` | Main configuration YAML | Default directory · Lark |
| `oauth_providers.larksuite.app_secret` | Credential input | Default directory · Lark |
| `oauth_providers.larksuite.tenant_key` | Main configuration YAML | Default directory · Lark |
| `oauth_providers.larksuite.trust_user_id_mapping` | Main configuration YAML | Default directory · Lark |
| `oauth_providers.lineworks.client_id` | Main configuration YAML | Default directory · LINE WORKS |
| `oauth_providers.lineworks.client_secret` | Credential input | Default directory · LINE WORKS |
| `oauth_providers.lineworks.directory_attribute` | Main configuration YAML | Default directory · LINE WORKS |
| `oauth_providers.lineworks.tenant_id` | Main configuration YAML | Default directory · LINE WORKS |
| `oauth_providers.oidc.allowed_email_domains` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.oidc.backchannel_origin` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.oidc.ca_certs_file` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.oidc.client_id` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.oidc.client_secret` | Credential input | Default directory · OIDC |
| `oauth_providers.oidc.console_login` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.oidc.issuer` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.oidc.tenant_claim` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.oidc.tenant_value` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.oidc.token_endpoint_auth_method` | Main configuration YAML | Default directory · OIDC |
| `oauth_providers.slack.client_id` | Main configuration YAML | Default directory · Slack |
| `oauth_providers.slack.client_secret` | Credential input | Default directory · Slack |
| `oauth_providers.slack.directory_attribute` | Main configuration YAML | Default directory · Slack |
| `oauth_providers.slack.workspace_id` | Main configuration YAML | Default directory · Slack |
| `oauth_providers.wework.agent_id` | Main configuration YAML | Default directory · WeCom |
| `oauth_providers.wework.agent_secret` | Credential input | Default directory · WeCom |
| `oauth_providers.wework.corp_id` | Main configuration YAML | Default directory · WeCom |
| `oauth_providers.wework.provider_name` | Deployment environment | — |
| `oauth_providers.wework.scope` | Main configuration YAML | Default directory · WeCom |
| `oauth_providers.wework.trust_userid_mapping` | Main configuration YAML | Default directory · WeCom |
| `office_links.enabled` | Deployment environment | — |
| `office_links.fernet_key` | Deployment environment | — |
| `password_policy.forbidden_password_file` | Deployment environment | — |
| `password_policy.forbidden_patterns` | Main configuration YAML | Password policy |
| `password_policy.forbidden_regex` | Deployment environment | — |
| `password_policy.max_length` | Main configuration YAML | Password policy |
| `password_policy.min_length` | Main configuration YAML | Password policy |
| `password_policy.require_digits` | Main configuration YAML | Password policy |
| `password_policy.require_lowercase` | Main configuration YAML | Password policy |
| `password_policy.require_special_chars` | Main configuration YAML | Password policy |
| `password_policy.require_uppercase` | Main configuration YAML | Password policy |
| `recovery.allow_personal_contacts` | Main configuration YAML | Default directory · Account recovery |
| `recovery.directory.email_attribute` | Main configuration YAML | Default directory · Account recovery |
| `recovery.directory.sms_attribute` | Main configuration YAML | Default directory · Account recovery |
| `recovery.personal_contact_sms_notice_template` | Main configuration YAML | SMS service |
| `recovery.reset` | Main configuration YAML | Default directory · Account recovery |
| `recovery.unlock` | Main configuration YAML | Default directory · Account recovery |
| `security.oauth_code.code_ttl` | Main configuration YAML | Sessions and rate limiting |
| `security.rate_limiting.default_max_attempts` | Main configuration YAML | Sessions and rate limiting |
| `security.rate_limiting.default_window_seconds` | Main configuration YAML | Sessions and rate limiting |
| `security.rate_limiting.enabled` | Main configuration YAML | Sessions and rate limiting |
| `security.rate_limiting.ip.max_attempts` | Main configuration YAML | Sessions and rate limiting |
| `security.rate_limiting.ip.window_seconds` | Main configuration YAML | Sessions and rate limiting |
| `security.rate_limiting.oauth.max_attempts` | Deployment environment | — |
| `security.rate_limiting.oauth.window_seconds` | Deployment environment | — |
| `security.rate_limiting.user.max_attempts` | Main configuration YAML | Sessions and rate limiting |
| `security.rate_limiting.user.window_seconds` | Main configuration YAML | Sessions and rate limiting |
| `security.session.absolute_timeout` | Main configuration YAML | Sessions and rate limiting |
| `security.session.check_user_agent` | Deployment environment | — |
| `security.session.max_lifetime` | Main configuration YAML | Sessions and rate limiting |
| `security.session.strict_ip_check` | Deployment environment | — |
| `sms.aliyun.access_key_id` | Credential input | SMS service · Alibaba Cloud |
| `sms.aliyun.access_key_secret` | Credential input | SMS service · Alibaba Cloud |
| `sms.aliyun.region_id` | Main configuration YAML | SMS service · Alibaba Cloud |
| `sms.aliyun.sign_name` | Main configuration YAML | SMS service · Alibaba Cloud |
| `sms.aliyun.template_code` | Main configuration YAML | SMS service · Alibaba Cloud |
| `sms.aws.access_key_id` | Main configuration YAML | AWS End User Messaging SMS (sms.aws) |
| `sms.aws.origination_identity` | Main configuration YAML | AWS End User Messaging SMS (sms.aws) |
| `sms.aws.region` | Main configuration YAML | AWS End User Messaging SMS (sms.aws) |
| `sms.aws.secret_access_key` | Credential input | AWS End User Messaging SMS (sms.aws) |
| `sms.aws.session_token` | Credential input | AWS End User Messaging SMS (sms.aws) |
| `sms.azure.access_key` | Credential input | Azure Communication Services SMS (sms.azure) |
| `sms.azure.resource_name` | Main configuration YAML | Azure Communication Services SMS (sms.azure) |
| `sms.azure.sender` | Main configuration YAML | Azure Communication Services SMS (sms.azure) |
| `sms.bird.api_key` | Credential input | Bird (sms.bird) |
| `sms.bird.region` | Main configuration YAML | Bird (sms.bird) |
| `sms.bird.sender` | Main configuration YAML | Bird (sms.bird) |
| `sms.code.code_type` | Main configuration YAML | SMS verification settings |
| `sms.code.expire_seconds` | Main configuration YAML | SMS verification settings |
| `sms.code.length` | Main configuration YAML | SMS verification settings |
| `sms.enabled` | Main configuration YAML | SMS service |
| `sms.http.allow_private` | Deployment environment | HTTP SMS (sms.http) |
| `sms.http.auth_endpoint` | Deployment environment | HTTP SMS (sms.http) |
| `sms.http.auth_mode` | Deployment environment | HTTP SMS (sms.http) |
| `sms.http.auth_secret` | Deployment environment | HTTP SMS (sms.http) |
| `sms.http.auth_username` | Deployment environment | HTTP SMS (sms.http) |
| `sms.http.code_field` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.endpoint` | Deployment environment | HTTP SMS (sms.http) |
| `sms.http.expires_at_field` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.format` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.kind_field` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.message_field` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.operation_field` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.recipient_field` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.static_fields` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.success_field` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.success_status` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.http.success_value` | Main configuration YAML | HTTP SMS (sms.http) |
| `sms.huawei.api_url` | Main configuration YAML | SMS service · Huawei Cloud |
| `sms.huawei.app_key` | Credential input | SMS service · Huawei Cloud |
| `sms.huawei.app_secret` | Credential input | SMS service · Huawei Cloud |
| `sms.huawei.sender` | Main configuration YAML | SMS service · Huawei Cloud |
| `sms.huawei.signature` | Main configuration YAML | SMS service · Huawei Cloud |
| `sms.huawei.template_id` | Main configuration YAML | SMS service · Huawei Cloud |
| `sms.infobip.api_host` | Main configuration YAML | Infobip (sms.infobip) |
| `sms.infobip.api_key` | Credential input | Infobip (sms.infobip) |
| `sms.infobip.sender` | Main configuration YAML | Infobip (sms.infobip) |
| `sms.mobile_mapping.sources` | Deployment environment | — |
| `sms.mock.auto_pass` | Deployment environment | — |
| `sms.mock.fail_rate` | Deployment environment | — |
| `sms.mock.simulate_delay` | Deployment environment | — |
| `sms.provider` | Main configuration YAML | SMS service |
| `sms.rate_limiting.same_mobile_daily_limit` | Main configuration YAML | SMS verification settings |
| `sms.rate_limiting.same_mobile_interval` | Main configuration YAML | SMS verification settings |
| `sms.rate_limiting.verify_max_attempts` | Main configuration YAML | SMS verification settings |
| `sms.sinch.app_id` | Main configuration YAML | Sinch (sms.sinch) |
| `sms.sinch.key_id` | Main configuration YAML | Sinch (sms.sinch) |
| `sms.sinch.key_secret` | Credential input | Sinch (sms.sinch) |
| `sms.sinch.project_id` | Main configuration YAML | Sinch (sms.sinch) |
| `sms.sinch.region` | Main configuration YAML | Sinch (sms.sinch) |
| `sms.sinch.sender` | Main configuration YAML | Sinch (sms.sinch) |
| `sms.tencent.region` | Main configuration YAML | SMS service · Tencent Cloud |
| `sms.tencent.sdk_app_id` | Main configuration YAML | SMS service · Tencent Cloud |
| `sms.tencent.secret_id` | Credential input | SMS service · Tencent Cloud |
| `sms.tencent.secret_key` | Credential input | SMS service · Tencent Cloud |
| `sms.tencent.sign_name` | Main configuration YAML | SMS service · Tencent Cloud |
| `sms.tencent.template_id` | Main configuration YAML | SMS service · Tencent Cloud |
| `sms.twilio.account_sid` | Main configuration YAML | Twilio (sms.twilio) |
| `sms.twilio.api_key_secret` | Credential input | Twilio (sms.twilio) |
| `sms.twilio.api_key_sid` | Main configuration YAML | Twilio (sms.twilio) |
| `sms.twilio.messaging_service_sid` | Main configuration YAML | Twilio (sms.twilio) |
| `sms.vonage.api_key` | Main configuration YAML | Vonage (sms.vonage) |
| `sms.vonage.api_secret` | Credential input | Vonage (sms.vonage) |
| `sms.vonage.region` | Main configuration YAML | Vonage (sms.vonage) |
| `sms.vonage.sender` | Main configuration YAML | Vonage (sms.vonage) |

From the project root, run this command in an environment with the test dependencies installed.

```bash
# Regenerate this page from the bundled example and registered modules using the test settings.
python -m tests.lab.config_inventory --lang en > docs/en/configuration-fields.md
```
