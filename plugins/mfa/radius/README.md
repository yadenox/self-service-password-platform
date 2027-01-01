# RADIUS

## 简体中文

员工经外部认证登录后，RADIUS 可为密码重置和账号解锁追加企业令牌验证。启用后，员工也需完成其他已配置的验证方式。

将[配置示例](config.yaml.example)中的 `radius` 段合并到部署 YAML 的 `mfa` 下。在应用的部署环境中，将 `SSPP_RADIUS_HOST` 设为固定的私网或回环 IPv4 地址，将 `SSPP_RADIUS_SECRET` 设为专用客户端的共享密钥。完成服务端配置后，设置 `mfa.radius.enabled: true` 并重启应用。现有部署省略 `mfa.radius.provider` 时仍默认使用 RADIUS。

服务端配置、账号映射和验收步骤见 [RADIUS 企业一次性验证码](../../../docs/radius.md)。

## English

RADIUS can require a corporate token code for employee password resets and account unlocks after external sign-in. When enabled, it runs alongside any other configured verification methods.

Merge the `radius` block from the [configuration example](config.yaml.example) into `mfa` in the deployment YAML. In the application's deployment environment, set `SSPP_RADIUS_HOST` to a fixed private or loopback IPv4 address and `SSPP_RADIUS_SECRET` to the dedicated client's shared secret. After configuring the RADIUS server, set `mfa.radius.enabled: true` and restart the application. Existing deployments continue to default to RADIUS when `mfa.radius.provider` is omitted.

For server setup, account mapping, and verification steps, see [RADIUS One-Time Codes](../../../docs/en/radius.md).
