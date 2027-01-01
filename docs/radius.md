# RADIUS 企业一次性验证码

**简体中文** · [English](en/radius.md) · [文档目录](README.md)

员工通过已配置的外部认证入口登录后，RADIUS 可为密码重置和账号解锁追加一次企业令牌验证。此项默认关闭，启用后需与已开启的短信、邮件、动态口令等验证一起完成。目录登录、当前密码改密、独立找回及管理控制台继续使用各自的验证流程。

## 准备 RADIUS 服务

1. 为应用登记独立的 RADIUS 客户端与共享密钥。后端仅允许应用的部署来源，使用专用策略校验一次性验证码，核对账号映射并拒绝重复使用。策略只接受 OTP，最终以 `Access-Accept` 或 `Access-Reject` 应答。
2. 在后端要求 `Access-Request` 携带 `Message-Authenticator`，并在应答中始终包含该属性。应用依赖 `pyrad` 校验应答的认证信息。未通过完整校验的应答不会授予操作许可。 [pyrad 文档](https://pyradius-pyrad.readthedocs.io/en/latest/) · [FreeRADIUS 客户端配置](https://www.freeradius.org/documentation/freeradius-server/4.0.0/reference/raddb/clients.conf.html)
3. 使用固定的 RFC 1918 私网 IPv4 或 IPv4 回环地址。将 UDP 认证流量限制在受控网络内。跨不可信网络时，使用受管理的 IPsec 隧道，或在同一网络命名空间内使用回环地址连接受管理的 RadSec 代理。共享密钥和 `Message-Authenticator` 用于 RADIUS 认证校验，网络传输的保密性由部署网络或隧道提供。 [FreeRADIUS 安全说明](https://www.freeradius.org/security/fuzzer-2017.html)

应用从已确认的目录身份取用户名。未配置 `realms` 时，输入后端的是目录用户名，例如 `alice`。配置了 `realms` 时，应用加上配置中的目录域名，例如 `alice@staff`。后端应按完整用户名校验，并为重名员工保留各自的令牌映射。应用拒绝含 `@`、ASCII 空格或控制字符的目录用户名。

## 启用与核对

在部署环境中设置独立的 `SSPP_RADIUS_SECRET`。共享密钥为 32 到 128 个不含空白的可打印 ASCII 字符。将同一密钥写入 RADIUS 服务的专用客户端配置。

在部署 YAML 中配置 `mfa.radius`。把示例地址替换为实际端点。若已有其他 MFA 配置，将 `radius` 加到同一 `mfa` 段。

```yaml
mfa:
  radius:
    enabled: true
    host: '10.20.30.40'
    port: 1812
    secret: '${SSPP_RADIUS_SECRET}'
    nas_identifier: 'sspp'
    timeout_seconds: 3
```

`port` 默认是 `1812`，`nas_identifier` 默认是 `sspp`。超时默认 3 秒，可设为 1 到 5 秒。启用后的字段会在启动时检查。保存部署配置并重启应用后，用已登记企业令牌的测试员工，通过外部认证进入重置或解锁页。核对表单出现「RADIUS 一次性验证码」，并确认正确和错误验证码分别得到预期结果。

员工输入企业令牌生成的 6 到 12 位数字验证码。应用将此验证码作为 RADIUS PAP 的 `User-Password` 字段发送给配置的服务。每次提交只发一次请求。应用不会把目录密码交给 RADIUS，且不会处理 `Access-Challenge`、交互式推送或后端返回的提示内容。每个目录账号 5 分钟内最多向后端提交 5 次验证。成功证明仅绑定当前操作授权，授权失效后需重新验证。

服务超时、不可达或应答校验失败时，操作会停在验证码步骤。检查部署路径、后端客户端配置和审计记录。应用审计记录验证结果与目录身份，验证码和共享密钥均不写入审计。[二次验证与个人安全方式](factors.md)
