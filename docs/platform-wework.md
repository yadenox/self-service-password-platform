# 接入企业微信

**简体中文** · [English](en/platform-wework.md) · [文档首页](README.md)

将员工访问的 HTTPS 来源设为 `oauth.home_url`。本页以 `https://pwd.example.com` 为例。企业微信自建应用可按当前目录账号映射选择私密授权或静默授权。[入口和回调](platform-integration.md#配置入口和回调) · [多目录域](realms.md)

## 配置企业应用

在企业微信管理后台创建自建应用，记录企业 ID、AgentId 和应用 Secret。[企业微信管理后台](https://work.weixin.qq.com/wework_admin/frame)

| 企业微信后台项目 | 要求 |
| --- | --- |
| 工作台主页 | 填写 `https://pwd.example.com/auth/wework?next=serviceCenter`。多个目录域时，加入 `realm` 参数，例如 `?realm=east&next=serviceCenter`。 |
| 网页授权及 JS-SDK → 可信域名 | 登记本项目回调的公开域名。后台要求验证归属时，按下文提供原始验证文件。[验证企业微信可信域名归属](#验证企业微信可信域名归属) |
| 应用可见范围与成员读取 | 覆盖目标员工，允许读取其通讯录成员状态。私密授权时还须能从网页授权取得成员详情。 |
| 企业可信 IP | 后台要求时，填写应用服务端访问企业微信接口的实际出口 IP。 |
| 应用发送消息 | 使用企业微信通知时再配置应用消息权限和收件范围。[通知渠道与预演](notifications.md) |

默认路径下，单目录域只开企业微信时应用回调为 `/resetPassword`，同域并用其他外部入口时为 `/resetPassword?entry=default.wework`。工作台仍登记专用主页，可信域名填写回调 URL 对应的站点域名。[登记主页和回调](platform-integration.md#登记可信域名和回调)

## 配置本项目

```yaml
auth:
  providers: [wework]

oauth_providers:
  wework:
    corp_id: '${WEWORK_CORP_ID}'
    agent_id: '${WEWORK_AGENT_ID}'
    agent_secret: '${WEWORK_AGENT_SECRET}'
    scope: snsapi_privateinfo
```

同一目录域新增企业微信时，将 `wework` 追加到当前的 `auth.providers`，保留其他平台。使用[原文件模式](file-config.md)时，将上述凭据的环境变量引用直接填入 `config.yaml`。在旧版数据库托管模式下，从配置中心的主配置找到目标目录域的 `oauth_providers.wework`，填写企业 ID 和 AgentId，在「更新凭据」填写应用 Secret。已有凭据且应用未变时可留空。凭据齐全后启用企业微信入口，发布并重启应用。[配置中心](managed-config.md)

### 选择企业微信授权范围

`oauth_providers.wework.scope` 默认是 `snsapi_privateinfo`，适用于需要员工授权读取详情或按邮箱映射的部署。应用要求授权返回可用于获取详情的凭据，并核对详情与通讯录的成员标识一致。默认用 `email` 匹配目录登录名并复核同一对象的完整 `mail`。如果改用企业邮箱等字段，确保字段由组织管理且能唯一定位员工。[映射规则](platform-integration.md#映射员工账号)

企业微信工作台需要静默授权时，可设为 `snsapi_base`。先确认企业微信的 `userid` 是组织管理的标识，且能在当前目录域内作为完整登录名唯一匹配员工。应用接受 1 至 64 位英文字母、数字、点、下划线和连字符。将以下字段合并到已有应用配置，保留企业 ID、AgentId 和 Secret。

```yaml
oauth_providers:
  wework:
    scope: snsapi_base

oauth:
  user_identifier_mapping:
    wework:
      primary: userid
      fallback: []
```

静默模式用授权码获取企业内部成员的 `userid`，再由应用查询通讯录中的同一成员。应用要求 `status` 为整数 `1`，并使用完整 `userid` 核对目录。外部联系人和仅返回 OpenID 的授权无法使用此模式。邮箱或手机号不参与匹配。登录成功后仍按部署要求完成密码操作的验证或审批。启用了短信验证时，按配置准备可信目录手机号。[短信配置](providers.md#短信提供商) · [密码操作审批](approvals.md)

多目录域分别在 `realms.<域名>.oauth_providers.wework` 设置授权范围。用域内映射时，在 `realms.<域名>.oauth.user_identifier_mapping` 保留该域仍需的其他提供商映射。[多目录域](realms.md)

在主配置中查找对应目录域的 `wework`。切换为静默授权前，先核对企业微信 UserID 与目录登录名是否一一对应。确认后在 `oauth_providers.wework` 设置 `trust_userid_mapping: true`、`scope: snsapi_base`，同时在 `oauth.user_identifier_mapping.wework` 设置 `primary: userid` 和 `fallback: []`。应用配置并重启后，从工作台重新发起授权。[配置中心](managed-config.md)

### 验证企业微信可信域名归属

保留企业微信管理后台下载的原文件名和内容。在对外 HTTPS 入口的 Nginx 上，只为后台指定的 URL 路径添加精确匹配。下面以 `WW_verify_EXAMPLE.txt` 为示例名称。按实际文件名替换两处，将原文件放入代理可读的专用目录。容器部署时可把该文件只读挂载给外层 Nginx。

```nginx
location = /WW_verify_EXAMPLE.txt {
    alias /var/www/wework-verification/WW_verify_EXAMPLE.txt;
    default_type text/plain;
    limit_except GET {
        deny all;
    }
}
```

将这段配置加到承接可信域名的 HTTPS `server` 块中。该路径须允许匿名读取并直接返回原文件，其余请求继续走现有代理配置。检查 Nginx 配置并重新加载后，从能访问对外域名的环境验证。在保存了原文件的目录中执行，替换示例域名和文件名。

```bash
response_file=$(mktemp)
trap 'rm -f -- "$response_file"' EXIT
status=$(curl --silent --show-error --output "$response_file" --write-out '%{http_code}' \
  'https://pwd.example.com/WW_verify_EXAMPLE.txt') || exit 1
test "$status" = 200 && cmp --silent ./WW_verify_EXAMPLE.txt "$response_file"
```

命令成功表示直接返回 HTTP `200`，且正文与原文件逐字节一致。确认后回到企业微信管理后台提交域名验证。

## 验证接入

1. 在控制台「应用集成」选中对应目录域，核对工作台主页、可信域名和完整回调。系统管理员可以检查应用凭据能否获取企业微信令牌。
2. 用可见范围内的企业测试成员从企业微信工作台进入。确认访问服务中心时账号正确。静默模式若仍弹出授权页面，核对已加载的授权范围和工作台地址。静默授权后匹配失败时，核对应用能否读取该成员的状态和完整 `userid`。
3. 若要发送企业微信通知，将消息发送权限和应用可见范围一起核对。目录收件属性使用该应用可见的 `userid`。依赖可信关联的到期提醒还会在投递前复核通讯录身份。[通知渠道与预演](notifications.md)
