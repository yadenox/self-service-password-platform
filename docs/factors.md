# 二次验证与个人安全方式

**简体中文** · [English](en/factors.md) · [文档首页](README.md)

邮件验证码、短信和基于时间的一次性口令（TOTP）可以为外部认证后的重置或解锁追加验证。该流程需完成部署启用的全部追加验证，结果只用于本次授权。独立账号恢复使用 `recovery.reset` 或 `recovery.unlock` 中指定的验证组合。[独立恢复策略](recovery.md)

## 启用邮件验证码

先在 `conf/config.yaml` 的 `notifications.email` 中配置 SMTP，再启用 `mfa.email.enabled`。验证码发送到员工目录对象的 `mail` 属性，该属性须包含唯一有效的地址。[SMTP 配置](notifications.md#邮件)

```yaml
mfa:
  email:
    enabled: true
    code:
      length: 6
      expire_seconds: 300
    rate_limiting:
      same_email_interval: 60
      same_email_daily_limit: 10
      verify_max_attempts: 5
```

验证码由 6 至 12 位数字组成，有效期不会超过当前认证授权的剩余时间。重新发送后使用最新一封邮件中的验证码。发送请求会占用冷却时间和当日配额，即使邮件服务返回失败。启用邮件验证码后，员工可在重置或解锁表单中发送和验证邮件验证码。

## 启用动态口令

先启用管理控制台数据库并完成迁移。多实例部署使用共享 Redis 和 PostgreSQL，各实例使用同一个 Fernet 密钥。此密钥要与 Django 应用密钥分别保管。[启用管理控制台](console.md#启用和迁移)

```bash
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

用受控方式将生成的值写入部署环境的 `SSPP_TOTP_FERNET_KEY`，再配置以下字段。已配置邮件验证码的部署将 `totp` 添加到同一个 `mfa` 配置块。

```yaml
control:
  enabled: true
mfa:
  totp:
    enabled: true
    fernet_key: '${SSPP_TOTP_FERNET_KEY}'
    issuer: 'Self-Service Password'
    verify_max_attempts: 5
    rate_limit_seconds: 300
    enrollment_expire_seconds: 300
```

仅在独立恢复中使用 `totp` 时，将它放入恢复策略并保留 `mfa.totp.fernet_key`，按需启用 `mfa.totp.enabled` 来决定外部认证是否也要追加 TOTP。[恢复渠道](recovery.md)

数据库保存加密后的设置密钥。备份和恢复管理数据库时，要同时妥善保管对应的 Fernet 密钥。直接更换密钥后，已有绑定需要恢复或重新开通。

### 绑定验证器

1. 正常登录后打开 `/security` 的「验证器」，输入当前目录密码，选择「生成设置密钥」。
2. 用验证器扫描本站生成的二维码。使用同一台设备时，可选择「在验证器中打开」，也可手动输入设置密钥，类型选「基于时间」。二维码、链接和设置密钥只在本次设置时显示，请勿分享。
3. 在本次设置有效期内，输入验证器显示的六位动态码，选择「完成绑定」。如果刷新或关闭页面，已添加的验证器仍可用于提交当期动态码。尚未添加时，等本次设置过期后重新生成。

动态码每 30 秒更新一次，同一周期内只能成功验证一次。连续失败时，核对设备和服务器时间，并按页面提示等待。

### 解绑和恢复

| 情况 | 操作 |
| --- | --- |
| 仍可使用原验证器 | 在「解绑验证器」输入当前目录密码和原验证器的动态码。 |
| 无法使用原验证器，但事先保存了个人恢复码 | 如果当前目录域已开放个人恢复码功能，在「无法使用验证器？」中输入当前目录密码和一枚未使用的个人恢复码。选择「使用恢复码解绑」，成功后该码失效。 |
| 动态码和个人恢复码均不可用 | 通过企业内部支持渠道联系管理员，由管理员核实身份后恢复绑定。页面配置了支持邮箱或电话时，也可使用显示的联系方式。 |

解绑成功后，在同一页面绑定新验证器。可用的个人恢复码及生成条件见[个人恢复码](#个人恢复码)。

设备丢失时，由有权限管理应用的人员核验员工身份和目录对象稳定标识，在使用同一管理数据库和 Django 应用密钥的运行环境中签发恢复码。未配置命名目录域时填写 `default`。

```bash
python manage.py recover_totp --realm default --stable-id '目录对象稳定标识' --confirm
```

命令会撤销原绑定，使旧验证器及其已完成的验证失效，然后输出有效期为 10 分钟的一次性恢复码。请通过受控渠道交给员工本人。员工重新认证后，用恢复码开始设置，再完成新验证器绑定。

管理员签发的验证器恢复码只用于启动一次绑定。员工用当前密码完成绑定也会使旧恢复码失效。签发新恢复码时会清理该目录域已有的逾期记录。同一目录账号尚有未到期记录时，须等其过期后才能再次签发。

## 个人联系方式

个人联系方式适用于 AD。组织允许员工预先登记恢复邮箱或手机号时，启用管理数据库及 `recovery.allow_personal_contacts`，并让当前域的恢复策略包含 `email` 或 `sms`。通过受控环境变量提供单独的 Fernet 密钥，生成方式与上面的 TOTP 示例相同。

启用个人手机号时，选择支持旧号码变更通知的短信服务。阿里云、腾讯云和华为云使用 `recovery.personal_contact_sms_notice_template` 指定经审核的模板，模板接收一个操作参数。Twilio 使用内置通知文案，员工登记时需填写带国家码的 E.164 号码。切换至 Twilio 前，已登记国内格式备用号码的员工应通过原服务删除绑定，切换后再登记 E.164 号码。[短信用途与配置](providers.md#短信提供商) · [Twilio 配置](recovery.md#使用-twilio-发送短信验证码)

```yaml
recovery:
  allow_personal_contacts: true
  personal_contact_fernet_key: '${SSPP_PERSONAL_CONTACT_FERNET_KEY}'
```

员工正常登录后，从 `/security` 打开 `/security/contacts`。登记需要验证当前目录密码，并校验发送到新联系方式的验证码。变更或删除已有联系方式还需要校验旧渠道收到的验证码，操作完成后向旧渠道发送通知。访问不到旧渠道时，请使用支持入口联系管理员。备份管理数据库时，应同时保管个人联系方式的加密密钥。[独立恢复](recovery.md)

## 个人恢复码

启用管理数据库并完成迁移。当前目录域的 `recovery.reset` 或 `recovery.unlock` 包含 `recovery_code` 时，员工可在 `/security/recovery-codes` 生成个人恢复码。生成时需要当前目录密码。已经绑定验证器的员工，首次生成或重新生成时还要输入一枚未使用的当前动态码。每次生成显示 8 枚，仅在生成时提供原文。保存到受控位置，重新生成会使旧组失效。轮换 Django 签名密钥后，需要重新生成个人恢复码。

每枚个人恢复码只能成功验证一次，可用于含 `recovery_code` 的独立恢复组合，也可配合当前目录密码解绑丢失的验证器。管理员通过 `recover_totp` 签发的验证器恢复码用于启动一次新的绑定。[独立恢复](recovery.md)

## Passkey

启用管理数据库并完成迁移，在对应目录域的恢复组合中加入 `passkey`。配置员工实际访问的域名 HTTPS 来源，应用使用该域名作为 Passkey 的 RP ID。浏览器和设备需支持创建可发现凭据并进行本机用户验证。

正常登录后，从 `/security` 进入 `/security/passkeys/`。添加或移除时需要重新验证当前目录密码。登记后可在启用 Passkey 的恢复组合中使用它。应用保存公钥及校验所需数据，设备保管私钥。迁移到其他域名时，安排员工为新域名重新登记。[独立恢复](recovery.md)
