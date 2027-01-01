# SAML 2.0 企业单点登录

**简体中文** · [English](en/saml.md) · [文档](README.md)

员工从门户发起 SAML 登录。身份提供商（IdP）验证员工并提交签名响应，平台再通过管理员维护的目录属性找到唯一的员工条目。各目录域独立配置 IdP、服务提供商（SP）标识、签名证书和 LDAP 绑定属性。[多目录域](realms.md)

## 登记 SAML 应用

1. 使用员工访问的 HTTPS 站点作为 `oauth.home_url`。单目录部署的域名为 `default`。以下以 `https://pwd.example.com` 和 `default` 为例。
2. 在 IdP 中登记 SAML 应用。选择该应用独有且长期稳定的 **SP Entity ID**，例如 `urn:example:password-service`，将 **ACS URL** 设为 `https://pwd.example.com/sso/saml/default/acs`。应用启用后，也可从 `https://pwd.example.com/sso/saml/default/metadata` 获取 SP 元数据。
3. IdP 应接受 HTTP-Redirect 绑定的 AuthnRequest，通过 HTTP-POST 返回 SAML 响应，并同时对响应和断言签名。使用 RSA-SHA256 或更强的 RSA/SHA-2 签名。将 NameID 格式设置为 `urn:oasis:names:tc:SAML:2.0:nameid-format:persistent`，并使用对该应用稳定且不可由员工修改的值。同步 IdP 和应用主机的系统时钟。
4. 从受信任的 IdP 管理渠道取得准确的 **IdP Entity ID**、SAML SSO 地址和 PEM 签名证书。证书可以是 IdP 的自签名证书，平台按部署配置中的证书验签。换证期间可同时配置旧证书和新证书，待 IdP 切换后移除旧证书。

平台支持由 SP 发起的员工登录。使用 IdP 门户应用磁贴时，将其指向平台的登录入口。IdP 直接提交的未关联响应会被拒绝。若 IdP 要求对 AuthnRequest 签名，在部署中同时设置 `sp_signing_certificate` 和 `sp_signing_private_key`，并向 IdP 登记 SP 证书。

## 设置 LDAP 绑定

选择专用 LDAP 属性，由目录管理员写入并保证在员工搜索范围内唯一。向服务账号授予读取该属性的权限。每个员工的属性值由 `saml:`、IdP Entity ID 的 SHA-256 十六进制摘要与该员工持久 NameID 的 SHA-256 十六进制摘要组成，后两段用冒号分隔。输入使用原始 UTF-8 值，区分大小写。

在管理员工作站的 Bash 终端运行以下命令，根据 IdP 实际给出的持久 NameID 生成目录属性值。输入 NameID 时，终端不会回显。

```bash
python3 -c '
from getpass import getpass
from hashlib import sha256

issuer = input("IdP Entity ID: ")
name_id = getpass("Persistent NameID: ")
print(f"saml:{sha256(issuer.encode()).hexdigest()}:{sha256(name_id.encode()).hexdigest()}")
'
```

在 LDAP 中为员工登记上述完整值。属性缺失、重复或条目不符合员工准入规则时，登录会被拒绝。启用应用时先只登记验收账号，核对 IdP 的实际 NameID，再扩大登记范围。

## 启用并验收

在部署 YAML 添加以下设置，保留已有认证入口。在多目录部署中，将 `providers` 和 `oauth_providers` 写入对应 `realms.<域名>`。

```yaml
auth:
  providers: [saml]

oauth:
  home_url: https://pwd.example.com

oauth_providers:
  saml:
    idp_entity_id: https://idp.example.com/saml
    idp_sso_url: https://idp.example.com/sso
    sp_entity_id: urn:example:password-service
    idp_signing_certificates:
      - '${SAML_IDP_SIGNING_CERTIFICATE}'
    directory_attribute: employeeNumber
```

在受限部署环境中提供 PEM 证书。也可以在 YAML 中将公有证书写成多行文本。若配置 SP 私钥，将其通过受限部署环境提供。IdP 信任设置通过部署 YAML 管理。

运行部署预检后启动应用。使用获准的员工账号打开 `/auth?provider=saml&next=serviceCenter`。多目录部署再加 `realm=<域名>`。核对 IdP 登录完成后返回原站点，确认员工身份和审计中的目录域。再按需要验收改密、重置和解锁。保留现有独立的管理员登录与验证方式。[部署预检](doctor.md) · [管理控制台](console.md)

认证遇到错误时，从员工门户重新发起，并核对 IdP 配置的 SP Entity ID、ACS、签名选项和系统时钟。多进程或多实例部署使用共享 Redis 保存短时认证状态。SAML 回调需要浏览器允许短时安全 Cookie，平台主会话继续使用原有安全属性。
