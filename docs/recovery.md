# 独立账号恢复

忘记密码时，员工可以从 `/forgotPassword` 发起密码重置。账号被锁定时，从 `/recover?operation=unlock` 发起解锁。两种操作各自配置验证要求。员工无需先登录目录或外部认证平台，但必须完成当前目录域为这项操作配置的验证。

## 配置恢复策略

`recovery.reset` 和 `recovery.unlock` 默认是 `[]`，对应的独立恢复关闭。扁平列表要求完成其中全部验证方式。二维列表提供多组可选组合，员工须完成其中一组的全部验证方式。单目录部署配置在顶层 `recovery`。多目录域可以通过 `realms.<域名>.recovery` 配置自己的策略。域内配置独立覆盖顶层 `recovery`。[多目录域](realms.md)

```yaml
recovery:
  reset: [email, totp]
  unlock:
    - [email, totp]
    - [email, recovery_code]
  allow_personal_contacts: false
  directory:
    email_attribute: mail
    sms_attribute: mobile
```

在此示例中，重置要求邮件验证码和动态口令。解锁需要邮件验证码，再用动态口令或个人恢复码完成验证。启用前准备所选渠道，并安排员工在仍能登录时完成所需的登记。

| 验证方式 | 配置与前置条件 |
| --- | --- |
| `email` | 配置 `notifications.email` 的 SMTP。目录邮箱来自 `recovery.directory.email_attribute`，服务账号须能读取该员工唯一有效的地址。[SMTP 配置](notifications.md#邮件) |
| `sms` | 配置真实的 `sms.provider` 及签名、模板和凭据。目录号码来自 `recovery.directory.sms_attribute`，支持中国大陆 11 位手机号，可带 `+86` 或 `86` 前缀。[短信提供商](providers.md#短信提供商) |
| `totp` | 启用管理数据库，配置 `mfa.totp.fernet_key`，员工需要预先绑定验证器。[动态口令](factors.md#启用动态口令) |
| `recovery_code` | 启用管理数据库并完成迁移，员工在安全中心预先生成并妥善保存个人恢复码。[个人恢复码](factors.md#个人恢复码) |
| `passkey` | 启用管理数据库并完成迁移，配置使用域名的 HTTPS 公开来源。员工需预先在受支持的浏览器或设备中登记 Passkey。[Passkey](factors.md#passkey) |

恢复邮件和短信使用站点的 SMTP 或短信服务配置。`mfa.email.enabled` 和 `sms.enabled` 控制原有外部认证流程的追加验证，独立恢复按 `recovery` 中的组合执行。恢复验证码为 6 位数字，有效期最多 5 分钟且受当前挑战到期时间限制。每枚验证码最多校验 5 次，同一目录域的同一收件地址发送间隔 60 秒，每日最多发送 10 次。

邮件和短信优先使用组织管理、员工无法自行修改的目录属性。属性必须单值，并在当前目录搜索范围内唯一。目录返回多值、重复或目标变化时会拒绝该次验证。AD 域的属性未配置或为空时，可以在 `recovery.allow_personal_contacts` 已开启的情况下使用员工预先验证的个人联系方式，前提是已配置管理数据库和加密密钥。OpenLDAP 的独立邮件或短信恢复使用管理员维护的目录属性。[个人联系方式](factors.md#个人联系方式)

## 员工操作与审批

1. 选择操作、目录域并输入目录账号。页面不公开账号是否存在，也不显示验证码的收件地址。若该域还有办公平台入口，员工也可使用对应的外部认证流程。
2. 选择可用的验证方式，完成配置要求。恢复挑战与当前浏览器、目录域、目录对象和操作关联。挑战失效后重新开始。
3. 验证成功后进入对应的重置或解锁页面。启用了该操作审批时，还需获得批准。独立恢复按本次策略验证，提交时无需再做原有外部认证的追加验证。[审批](approvals.md)
4. 重置后使用新密码。通过独立恢复完成重置时，若账号仍锁定，另行发起解锁。解锁本身不会修改密码。

无法完成验证时，使用 `/help` 获取支持。若页面报告结果未知，请管理员先核对目录状态及审计，再处理后续操作。[异常操作处置](../SECURITY.md#处理异常操作)
