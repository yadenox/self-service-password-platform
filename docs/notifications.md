# 操作通知、密码提醒与 Webhook

**简体中文** · [English](en/notifications.md) · [文档首页](README.md)

改密、重置或解锁成功后，可以向本人发送邮件或办公平台消息。应用按写入时确认的目录对象复核收件人，通知失败不改变目录操作结果。密码到期前与过期后的提醒可以使用邮件、短信或办公平台。各类通知默认关闭。按部署配置启用渠道后，先在对应目录域预演，再用登记的测试账号确认发送，最后安排正式调度。

## 通知语言与应用时区

在应用与通知任务共用的部署环境中设置 `SSPP_NOTIFICATION_LANGUAGE`。默认 `zh-hans`，设为 `en` 后，内置的账号操作、安全方式变更、原备用邮箱变更、到期与过期提醒及管理员试发文案改用英文。页面语言可独立选择。配置过的通知标题和正文、短信服务商模板以及模板变量保留原样，文案中的 `{expires_at}` 继续替换为实际到期时间。

`SSPP_TIME_ZONE` 接受 IANA 时区名称，例如 `Europe/London`，默认 `Asia/Shanghai`。应用使用此时区计算提醒的自然日，并格式化邮件、办公消息和短信模板参数中的到期时间。计划触发时间按 `notifications.expiry.schedule.timezone` 计算，其默认值为 `Asia/Shanghai`。

变量留空时使用默认值，无效值会导致配置校验失败。变更后，Compose 部署须重建应用容器和已启用的调度器容器。使用 Linux 安装包时，更新安装目录中的 `config/.env`，再运行 `sspp restart` 重建容器。直接用 systemd 运行应用时，将变量写入服务读取的环境文件并重启应用，定时任务也须读取同一配置。

## 邮件

`notifications.operations.enabled` 开启操作邮件，`notifications.expiry.enabled` 开启到期邮件。两项默认关闭。收件地址取自目录账号的 `mail` 属性，缺少地址、地址无效或属性含多个值时会跳过邮件。

在 `notifications.email` 中填写 SMTP 的 `host`、`port`、`from_email` 和 `timeout`。如需认证，配置 `host_user` 和 `host_password`。示例配置用 `SMTP_PASSWORD` 环境变量提供密码。连接使用 STARTTLS 时开启 `use_tls`，使用隐式 TLS 时开启 `use_ssl`，两者互斥。

使用 Microsoft 365 邮箱发信时，可在部署环境将 `SSPP_EMAIL_BACKEND` 设为 `graph`。应用共用同一后端发送验证码、操作通知和到期邮件。经管理员授权的应用与实际发件邮箱均须按指南配置。[Microsoft Graph 邮件](graph-mail.md)

## 安全方式变更通知

开启 `notifications.security.enabled` 后，员工绑定或解绑验证器、添加或移除通行密钥、生成备用恢复码以及登记、更新或删除备用联系方式成功时，可收到变更提醒。此功能复用 `notifications.operations.enabled` 或 `notifications.office.operations.enabled` 已启用的渠道。应用在变更事务提交后复核目录身份，向受管收件渠道发送变更类型。通知不含登录或验证凭据，新填写的联系方式也不用于此次安全通知。

## 企业微信、钉钉和飞书

操作消息和到期消息分别由 `notifications.office.operations.enabled` 与 `notifications.office.expiry.enabled` 控制，默认关闭。每个平台的 `recipient_attribute` 填写由目录管理员或受控同步服务维护的专用属性。应用从当前目录域的 `oauth_providers` 读取相应平台的应用凭据。可以为同一目录域配置多个渠道。

```yaml
notifications:
  office:
    operations:
      enabled: true
    expiry:
      enabled: true
    wework:
      recipient_attribute: 'officeWeWorkId'
    ding:
      recipient_attribute: 'officeDingId'
    feishu:
      recipient_attribute: 'officeFeishuOpenId'
```

企业微信属性保存应用可见范围内的成员 `userid`。钉钉属性保存企业内部应用的员工 `userid`。飞书属性保存对应自建应用的 `open_id`，应用还需启用机器人和发送消息权限。[企业微信应用消息](https://developer.work.weixin.qq.com/document/path/90236) · [钉钉工作通知](https://open.dingtalk.com/document/isvapp/asynchronous-sending-of-enterprise-session-messages) · [飞书发送消息](https://open.feishu.cn/document/server-docs/im-v1/message/create)

平台接受提交后，实际送达情况以平台回执为准。钉钉支持按平台侧的任务 ID 查询结果。[钉钉工作通知发送结果](https://open.dingtalk.com/document/orgapp/gets-the-result-of-sending-messages-asynchronously-to-the-enterprise)

多目录域部署将各平台的 `recipient_attribute` 放在 `realms.<域名>.notifications.office` 下，两项渠道开关仍在顶层。操作通知与正式提醒均从主目录核对收件人。

### 独立办公消息渠道

随部署安装的消息适配器可以单独用来投递操作通知、到期提醒或两者。在本域的 `notifications.office.<渠道 ID>` 填写该渠道的专用收件属性和应用凭据。多域时在该路径前加 `realms.<域名>.`。按用途打开顶层的操作或到期开关，清空本域的收件属性即可停用该自定义渠道。配置中心按渠道列出字段，凭据由部署环境提供并在 YAML 中引用。

按组织已采用的平台选择对应渠道。每个渠道都需要实际应用凭据、已获授权的收件人及与目录架构匹配的专用收件属性。[Teams、Slack、Google Chat 与 Lark](global-channels.md) · [LINE WORKS、Mattermost、Webex 与 WhatsApp](regional-messaging.md) · [Teams 应用包](teams-app.md)

员工认证和消息发送分别配置。给某个平台开放员工认证入口后，仍须为用到的通知用途配置消息权限和收件人来源。独立消息渠道使用由目录管理员维护的专用属性。通过员工登录建立的办公账号关联适用于下节列出的三个内置平台。[消息适配器声明](providers.md#独立办公消息) · [接入办公平台](platform-integration.md)

配置公开 HTTPS 地址后，试发和正式提醒共用链接生成规则。办公消息会优先使用本域已启用的同名认证入口。带专用路径的内置提供商继续使用专用入口，自定义提供商使用通用 `/auth?provider=<ID>&realm=<域名>&next=serviceCenter`。渠道没有同名可用认证入口时，消息中的链接指向本域的网页改密或恢复入口。

### 关联办公平台账号

AD 和 OpenLDAP 部署可以在启用并迁移管理数据库后开启 `office_links.enabled`，通过环境变量向 `office_links.fernet_key` 提供独立的 Fernet 密钥。员工通过所在目录域的企业微信、钉钉或飞书应用登录，平台确认成员有效、应用匹配并且目录身份复核成功后，系统可保存与本域稳定目录标识关联的成员身份。飞书关联使用当前应用的 `open_id`，须配置 `oauth_providers.feishu.tenant_key` 与上游租户一致，留空时本应用跳过飞书关联。

到期提醒优先使用管理员专管的 `recipient_attribute`。未配置专用属性或属性为空时，可以尝试相同目录域、租户和应用下的已有可信关联。属性值无效、多值或读取失败时跳过该渠道。采用关联时，发送前还会在应用通讯录中复核成员标识、在职状态和绑定时使用的身份依据。通讯录权限不足或身份依据不匹配时，该渠道会跳过。操作通知仍使用专用属性。

系统管理员可以在本域通知中心查看脱敏的办公身份关联并撤销。目录身份与平台成员发生对应关系冲突时，冲突关联会暂停使用。撤销和冲突都会清除保存的个人资料，并保留关联指纹，防止后续办公平台登录自动恢复。备份管理数据库时应保留 Django 签名密钥和独立的关联加密密钥。[办公平台接入](platform-integration.md)

### 飞书到期通知

1. 在企业自建应用中启用机器人，并授予应用身份的「以应用的身份发消息」权限 `im:message:send_as_bot`。在应用可用范围中包含接收提醒的员工，提交并发布新版本。应用使用租户令牌，按 `open_id` 给员工发送单聊文本消息。此流程无需添加机器人到群聊，也无需订阅消息事件。若已配置飞书登录，可使用同一自建应用。[飞书发送消息](https://open.feishu.cn/document/server-docs/im-v1/message/create) · [接入飞书](platform-feishu.md)
2. 在当前目录域的 `oauth_providers.feishu` 配置发消息的应用 App ID 和 Secret。指定 `notifications.expiry.base_dn`，开启 `notifications.office.expiry.enabled`。这项开关适用于已经配置的办公提醒渠道。
3. 确定本域的飞书收件人来源。用目录专用属性时，在 `notifications.office.feishu.recipient_attribute` 指定属性名，由目录管理员为每名员工填写该应用对应的 `open_id`，可独立启用通知。更换 App ID 时需要重新核对这些标识。用办公身份关联时，在启用飞书登录的域内配置 `oauth_providers.feishu.tenant_key` 并开启关联，由员工登录建立，投递前复核通讯录。两种方式并用时，专用目录属性优先。[关联办公平台账号](#关联办公平台账号)

以下示例适用于单目录域，LDAP 专用属性名称需与实际 schema 一致。将配置并入原有 YAML，现有办公平台条目可继续保留。

```yaml
notifications:
  expiry:
    base_dn: 'OU=Employees,DC=example,DC=com'
    days: [7, 3, 1]
  office:
    expiry:
      enabled: true
    feishu:
      recipient_attribute: 'officeFeishuOpenId'
```

多个目录域时，扫描范围和收件属性分别配置在 `realms.<域名>.notifications.expiry.base_dn` 和 `realms.<域名>.notifications.office.feishu`，办公到期提醒开关仍在顶层。先逐域预演核对候选数量，再按需从通知中心向受控测试账号试发。预演成功只说明能找到候选账号和收件来源。试发失败时，查看记录并核对机器人是否已发布、发送权限与可用范围、所用应用的 `open_id`，以及身份关联所需的租户键和通讯录范围。平台受理后，可在飞书侧确认是否送达。[预演和正式发送](#预演和发送到期提醒) · [通知中心与投递记录](#通知中心与投递记录)

### 到期与过期短信

在 `notifications.expiry.sms` 开启 `enabled`，填写由目录管理员维护的 `mobile_attribute`。`sms.provider` 所选服务商须支持 `expiry`。仅发送密码提醒时可关闭 `sms.enabled` 并省略验证码模板。

使用阿里云、腾讯云或华为云时，分别配置到期提醒模板 `upcoming_template_id`、过期提醒模板 `expired_template_id`（启用过期提醒时）以及控制台试发用的独立 `test_template_id`。测试模板的正文应明确标识测试。采用内置文案的服务商时，系统按用途选用到期、过期或测试文案，收件号使用含国家码的 E.164 格式。[短信提供商](providers.md#短信提供商)

主目录只接受当前员工的唯一受管号码。服务商模板接收一个带时区偏移的到期时间，按应用时区格式化。阿里云变量名为 `expires_at`，腾讯云和华为云取模板参数列表的第一项。[短信服务商配置](providers.md)

### 审批提醒

在 `notifications.approvals` 为目录域配置收件审批员及其 Teams 或 Slack 渠道。卡片中的链接打开管理控制台，审批员凭有效的目录角色和管理台验证完成处理。[Teams 与 Slack 审批卡片](workplace-approvals.md)

## 预演和发送到期提醒

在 `notifications.expiry.base_dn` 配置扫描范围。多目录域部署将范围放在 `realms.<域名>.notifications.expiry.base_dn`。该范围须等于本域的 `ldap.base_dn` 或位于其下，可填入需要接收到期提醒的员工 OU。

命令分页扫描目录，并复核账号的可操作状态、准入范围和稳定身份。AD 到期时间来自域控计算属性。OpenLDAP 根据可读取的 ppolicy 有效期和密码修改时间计算。跳过到期时间未知、永不过期、停用或账号本身已过期的对象。

- `notifications.expiry.days` 默认是 `[7, 3, 1]`，在密码到期前按应用时区的自然日提醒，`0` 表示到期当天且尚未到期。各项须为 0 至 365 的整数。
- `notifications.expiry.expired_days` 默认是 `[]`，填写后单独选择密码到期后的自然日。这里的 `0` 表示密码已到期且仍在同一天。
- `notifications.expiry.strategy: all` 默认尝试所有可用渠道。`priority` 按优先级尝试，只有确认渠道未受理时才转到下一项。等待确认、结果未知、渠道已经受理或送达时停止。启用管理数据库后，若同一提醒窗口的首选渠道已记录为明确失败，后续扫描可继续检查下一渠道。`channel_priority` 默认顺序是 `email`、`sms`、`wework`、`ding`、`feishu`，之后是已声明 `expiry` 的自定义渠道。显式列出的渠道优先，其余按默认顺序追加。

```bash
# 在应用运行环境预演单域配置，核对候选数量和渠道。
python manage.py remind_expiry
```

默认预演，也可显式指定 `--dry-run`。预演只读检查并按账号及渠道汇总，不显示收件地址，也不代替正式发送前的办公平台通讯录复核。若所有到期渠道都关闭，预演按邮件收件条件统计。多目录域部署在预演和发送时都须加 `--realm`。核对候选数量后，启用所需的到期渠道并配置共享 Redis，再加 `--send`。

```bash
# 正式发送已核对的单域提醒。
python manage.py remind_expiry --send
# 多域环境指定已预演的域，示例为 east。
python manage.py remind_expiry --realm east --send
```

正式发送在同一目录域互斥执行。提醒按目录域、目录稳定标识、渠道、到期时间、提醒天数及投递模式去重，区分到期前和过期后窗口。启用 `control.enabled` 时，发送前在管理数据库保存投递记录，记录提交后才会调用渠道。关闭管理数据库功能时，使用共享 Redis 去重，记录保留 48 小时。两种部署都使用共享 Redis 做跨进程互斥。同一部署中的任务应使用同一 Redis 数据库和键前缀。汇总中的扫描和符合条件按账号计数，投递结果按渠道计数。

切换 `control.enabled` 会改变去重存储，同一提醒窗口内切换后再次扫描可能重复投递。先暂停调度和手工正式发送，等正在运行的任务结束并核对投递情况。到下一提醒窗口再切换配置并恢复发送。

## 日常调度

配置共享 Redis，并为计划调度选择明确的本地时间、IANA 时区和目录域。单域部署使用 `default`。调度默认关闭，开启前先逐域预演核对范围。计划的时区用于约定触发时间，提醒天数仍按应用时区计算。

```yaml
notifications:
  expiry:
    schedule:
      enabled: true
      time: '09:00'
      timezone: 'Asia/Shanghai'
      realms: [default]
```

按部署方式启用对应的调度任务。Compose 使用常驻调度器，Linux 服务可用 systemd 定时器。同一目录域只启用一种调度方式。[Linux 安装包](linux-install.md) · [Docker Compose](deployment.md)

```bash
# 在同一部署的应用运行环境读取各域的调度状态。
python manage.py schedule_expiry --status
```

内置日程只在指定分钟触发。同一调度自然日中，每个域最多领取一次计划时段，执行中断或结果待确认也会保留已领取记录。自行用 cron 执行 `schedule_expiry --once --source cron` 时，每分钟检查一次，并按内置日程触发。命令会记录来源。错过的计划不会自动补跑，核对现有记录后可手工对指定域发送当天提醒。

应用 YAML 并重启后，在通知中心「定时任务」核对日程和进程上报。原文件模式的版本标记为「启动 YAML」。使用旧版数据库托管时，在「运行版本」比较进程已加载的版本与发布版本。Web、常驻调度器和外部定时作业分别上报，外部作业在实际运行后才上报。缺少上报、上报过期或版本不一致时，核对相应进程。Web 显示的下次运行时间适用于内置日程，外部 cron 计划在部署系统查看。

「互斥忙，本次跳过」表示同域已有任务占用发送锁，应查看持锁任务的运行和投递记录。「执行中断」表示进程已记录本次执行中止。外部单次任务从发送尝试开始计时，超过 30 分钟仍没有结束记录时，显示「执行结果待确认」。常驻调度器缺少结束记录且原进程心跳过期时，也显示该状态。遇到中断或结果待确认时，先核对部署侧任务和投递记录，再决定是否人工处理。[运行监控](monitoring.md#通知任务运行状态) · [调度回归](../tests/test_expiry_scheduler.py)

## 通知中心与投递记录

配置中心可访问、管理数据库已启用并迁移后，全站系统管理员可以打开 `/console/notifications/`。选定目录域后，可打开「配置与预演」「投递记录」「定时任务」或「办公身份关联」。撤销办公身份关联需近期多因素验证。启用文件写入后，可在配置中心预览并应用 YAML。也可由部署人员在宿主机修改并重启。旧版数据库托管模式继续使用草稿和发布流程。[文件配置](file-config.md) · [旧版配置发布](managed-config.md)

手工测试对象在部署配置 `notifications.testing.accounts` 中登记。多目录域分别用 `realms.<域名>.notifications.testing.accounts`。当前域未登记测试账号时不能试发。每项以安全别名索引，填入受控测试账号的 `username`、`stable_id`、允许测试的 `channels`，可选填 `label`。邮件和办公平台可使用已启用的操作或到期渠道，短信须开启到期短信并登记专用测试模板。管理员完成近期多因素验证后选择对象和渠道，核对脱敏收件人，再确认单次发送。应用在发送前重新复核目录身份和收件渠道，限制测试频率并记录审计。

以下单目录域示例需要替换为目录测试账号的实际登录名和稳定标识。只为该测试账号开放所需渠道。

```yaml
notifications:
  testing:
    accounts:
      support-check:
        label: '通知验收账号'
        username: 'notice-test'
        stable_id: '00000000-0000-0000-0000-000000000000'
        channels: [email]
```

启用管理数据库后，改密、重置和解锁的即时通知也写入按域查询的投递记录。管理库暂时无法记录时，应用仍会尝试发送操作通知。投递记录包含通知种类、投递模式和结果。手工试发是独立的通知种类，使用真实渠道时仍会向登记的测试账号发送消息。

投递模式分为「正式」「模拟」和「历史模式未知」。开启开发或测试环境中的 Mock 短信后，到期短信模拟结果与正式发送分别去重。一次任务可以同时记录模拟短信和正式的其他渠道，使用优先策略时两种模式分别选取渠道。升级时旧记录保留为「历史模式未知」。这些记录继续参与正式提醒的同渠道去重，优先策略仍将其他渠道的历史待确认、已受理、已送达和结果未知记录纳入判断。迁移与升级时应先停下旧版发送进程，避免新旧进程同时投递。[升级与回退](upgrade.md)

投递结果包括等待确认、渠道已受理、已送达、明确失败和结果未知。传输超时、连接异常或不完整响应可能无法判断提醒是否已受理，系统保留去重状态。人工补发要求原提醒仍在窗口内、渠道已明确未受理，并能复核原目录对象、收件人、到期时间和投递模式。使用优先策略时还须检查其他渠道的待确认和已投递记录。历史模式未知的记录不可通过补发命令重发。[投递记录回归](../tests/test_notice_delivery.py) · [到期短信回归](../tests/test_expiry_sms.py)

```bash
# 在应用运行环境补发指定域中的一条合格记录。
python manage.py retry_notice_delivery --realm default --id 00000000-0000-0000-0000-000000000000
# 先查看将清理的记录数量。
python manage.py purge_notice_delivery --realm default
# 核对范围后执行清理。
python manage.py purge_notice_delivery --realm default --execute
```

将补发命令的示例 UUID 替换为投递记录 ID。清理默认预演，沿用审计保留天数，也可用 `--days` 指定。实际清理会记审计，仍在有效提醒窗口内的记录会保留。

## 审计 Webhook

Webhook 订阅默认留空。启用 `control.enabled` 并迁移数据库后，可在 `notifications.webhooks.subscriptions` 配置订阅。多目录域分别在 `realms.<域名>.notifications.webhooks.subscriptions` 配置，各订阅只接收所在目录域的事件。

```yaml
notifications:
  webhooks:
    subscriptions:
      - name: 'audit-sink'
        url: 'https://audit.example.com/events/password-platform'
        secret: '${AUDIT_WEBHOOK_SECRET}'
        events: ['ldap_operation', 'approval', 'mfa']
```

为每个订阅配置至少 32 字节的签名密钥。接收地址须为公网可路由的 HTTPS 地址，并使用有效证书。投递时核对 DNS 结果和目标主机证书。重定向会结束本次投递。修改订阅地址、移除事件或删除订阅后，队列里与新配置不再匹配的条目会标记为停止。

审计事务提交后，事件进入投递队列。请求体仅包含 `event`、`event_id`、`realm` 和 `created_at`。接收端按以下步骤验证和去重。

1. 取 `X-Webhook-Timestamp` 的 ASCII 字节，拼接一个 `.` 和未经重编码的原始请求体。
2. 用订阅密钥计算 HMAC-SHA256，与 `X-Webhook-Signature` 中 `v1=` 后的十六进制值比较。
3. 核对时间戳和目录域，并用 `Idempotency-Key` 去重。重试沿用同一事件 ID。

```bash
python manage.py dispatch_webhooks --realm east --limit 100
```

可按分钟调度。命令每次处理该域内已到投递时间的条目，`--limit` 默认 100，取值为 1 到 1000。网络错误、HTTP 408、429 和 5xx 会退避重试，最多尝试五次。证书校验失败、非公网解析以及其他非 2xx 响应结束该条目。配置定时投递前，建议先在受控接收端核对验签、目录域过滤和去重。

定期清理已结束且超出保留期的队列记录。清理命令默认预演，待发送和待重试的记录继续保留。[Webhook 投递记录保留](audit.md#清理逾期记录)
