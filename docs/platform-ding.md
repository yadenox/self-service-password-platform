# 接入钉钉

**简体中文** · [English](en/platform-ding.md) · [文档首页](README.md)

将员工访问的 HTTPS 来源设为 `oauth.home_url`。本页以 `https://pwd.example.com` 为例。工作台打开的是钉钉 H5 微应用，员工授权由客户端 SDK 发起。[入口和回调](platform-integration.md#配置入口和回调) · [多目录域](realms.md)

## 配置企业应用

在钉钉开发者后台创建企业内部应用，添加 H5 微应用入口。记录企业 ID（CorpId）、AgentId、AppKey 和 AppSecret。[钉钉开发者后台](https://open.dingtalk.com/)

| 钉钉后台项目 | 要求 |
| --- | --- |
| H5 微应用主页 | 移动端与 PC 首页都填写 `https://pwd.example.com/auth/ding?next=serviceCenter`。多个目录域时，加入 `realm` 参数，例如 `?realm=east&next=serviceCenter`。 |
| JSAPI 安全域名 | 登记对外站点域名，使工作台内的免登 SDK 可以运行。 |
| 应用可见范围、通讯录权限 | 覆盖员工并允许查询成员详情。按实际映射字段配置读取权限。 |
| 服务器出口 IP | 平台要求配置或组织启用白名单时，填写服务端访问钉钉 API 的实际出口 IP。 |
| 发送工作通知 | 用到钉钉通知时再开放对应权限。[通知渠道与预演](notifications.md) |

发布应用后从钉钉客户端工作台打开。H5 SDK 取得组织免登授权码后，浏览器在当前会话转到本项目的回调，这条流程无需登记第三方 OAuth 重定向 URL。用默认路径时，单目录域只开钉钉为 `/resetPassword`，同域并用其他外部入口为 `/resetPassword?entry=default.ding`。工作台始终使用 `/auth/ding` 的主页地址。[登记主页和回调](platform-integration.md#登记可信域名和回调)

## 应用权限和员工映射

应用需要企业 API 基础权限 `qyapi_base` 和成员读取权限 `qyapi_get_member`。配置邮箱映射时开放 `fieldEmail`，需要手机号字段时再开放 `fieldMobile`。[免登授权码获取成员身份](https://help.dingtalk.io/open/development/obtain-the-userid-of-a-user-by-using-the-log-free) · [钉钉查询用户详情](https://s.apifox.cn/apidoc/docs-site/467052/api-139715614)

服务端查询免登用户的通讯录详情，要求 `active` 为 `true`，若平台返回 `disable_status`，也须为 `false`。默认映射 `email`。若企业准备用钉钉组织邮箱匹配，可选 `oauth.user_identifier_mapping.ding.primary: org_email`，先确认应用返回 `orgEmail`，并核对该邮箱和目录中完整的 `mail` 一致。映射字段应由组织维护。[映射规则](platform-integration.md#映射员工账号)

## 配置本项目

```yaml
auth:
  providers: [ding]

oauth_providers:
  ding:
    corp_id: '${DING_CORP_ID}'
    app_id: '${DING_AGENT_ID}'
    app_key: '${DING_APP_KEY}'
    app_secret: '${DING_APP_SECRET}'
```

同一目录域新增钉钉时，将 `ding` 追加到已有 `auth.providers`，保留其他平台的配置。使用[原文件模式](file-config.md)时，将上述凭据的环境变量引用直接填入 `config.yaml`。在旧版数据库托管模式下，从配置中心的主配置找到目标目录域的 `oauth_providers.ding`，填写企业 ID、AgentId 和 AppKey，在「更新凭据」填写 AppSecret。已有凭据且应用未变时可留空。凭据齐全后启用钉钉入口，发布并重启。[配置中心](managed-config.md)

## 验证接入

1. 在控制台「应用集成」选中部署此应用的目录域，核对主页、安全域名和完整回调。系统管理员可以先检查应用凭据能否换取令牌。
2. 用获准的企业测试成员从钉钉工作台打开 H5 微应用，确认进入员工服务中心，且账号属于当前组织。若提示 SDK 不可用，先检查是否在钉钉客户端打开及工作台安全域名。回调成功但匹配失败时，检查该成员的通讯录状态和映射字段。用企业邮箱映射时，还要核对目录中的完整 `mail`。
3. 若要发送钉钉通知，确认该应用可发送工作通知。配置目录收件属性时填写同一企业内的 `userid`。启用到期提醒的办公账号关联时，用同一钉钉应用登录后再核对关联状态。[通知渠道与预演](notifications.md)
