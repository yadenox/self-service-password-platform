# 品牌与界面

**简体中文** · [English](en/branding.md) · [文档首页](README.md)

员工端默认显示「账号自助服务」。可通过配置中心或部署 YAML 设置标题、标识、颜色、账号显示方式和支持信息。

员工端默认使用 `#2563EB` 主色、`#F8F9FA` 背景、`#18181B` 正文色和 8 像素圆角。品牌表单显示的缺省圆角与员工端一致。管理控制台在未配置圆角时使用 14 像素，显式配置可覆盖两端的默认值。

## 页面加载与提交

员工门户和管理台在站内跳转、提交表单或手动检查连接时，会立即拦截重复点击。等待超过 200 毫秒，页面会显示半透明灰色遮罩、圆环和当前操作提示。系统开启「减少动态效果」后，圆环保持静止。

多个前台请求同时进行时，最后一个结束后才会移除遮罩。后台状态查询、重启进度轮询、同页锚点和文件下载不会触发遮罩。站内跳转等待 30 秒后会解除遮罩。提交后如果没有看到结果，请先核对操作记录或配置应用状态，再决定是否重试。

## 在配置中心调整界面

开启文件写入后，系统管理员可以在配置中心的表单里搜索 `branding`，修改全站或指定目录域的品牌字段。预览差异后确认应用并重启。也可在部署端编辑 YAML 并应用。重启后打开员工门户核对实际样式。[文件配置](file-config.md)

以下步骤适用于保留旧版数据库托管的部署。

1. 以全站 `system` 角色登录控制台，打开「品牌与界面」（`/console/branding/`）。在「站点与品牌」修改全站样式。只需调整某个目录域时，打开该域的品牌组。
2. 从配置中心进入时，选择「站点与品牌预览」或相应目录域的品牌预览。修改开放的品牌字段，在「实时预览」中切换「登录前」和「登录后」。登录后可分别查看「网页」和「办公应用内」的样式。用页面的示例账号核对标题、颜色、账号信息和会话按钮。
3. 保存草稿并发布，再按部署方式重启应用。打开员工入口核对运行中的样式。需要撤销某一项托管覆盖时，回到该字段选择「沿用 YAML」，重新发布并重启，该字段会按部署配置、域内继承或默认值生效。[配置中心](managed-config.md#编辑发布和生效)

## 设置标题、标识和支持信息

在部署 YAML 的 `branding` 中配置。以下示例在标题中使用组织名称，并设置站点标识、主题和员工支持信息。

```yaml
branding:
  title_mode: organization
  organization: '示例组织'
  logo: 'img/company-logo.png'
  favicon: 'img/company-favicon.ico'
  theme:
    primary_color: '#184FA7'
    background_color: '#F3F7FC'
    border_radius: 14
  support:
    name: 'IT 服务台'
    email: 'helpdesk@example.com'
    phone: '+86 10 5555 0100'
  footer:
    copyright: '示例组织'
```

| `branding.title_mode` | 员工端标题 |
| --- | --- |
| `auto` | 登录后依次选用当前域的组织名称、站点组织名称或 AD 域名，与服务名组合，例如「示例组织 · 账号自助服务」。缺少这些信息时仅显示服务名。 |
| `service` | 仅显示服务名。 |
| `domain` | 登录后使用 AD 域名和服务名。没有可用域名时显示服务名。 |
| `organization` | 使用 `branding.organization` 和服务名。未设置组织名称时显示服务名。 |
| `custom` | 将 `branding.name` 用作完整标题。 |

`branding.name` 在 `custom` 模式下填写完整标题，在其他模式下用于替换默认服务名。匿名访问时，`auto` 和 `organization` 可使用站点公开配置的组织名称。内部 AD 域名只会在登录后加入标题。升级已有部署时，如果未设置 `branding.title_mode`，原有的 `branding.name` 或自定义 `app.title` 继续作为标题使用。

将自有标识放在源码的 `static/` 目录下，构建使用这些资源的应用和代理镜像。`logo` 与 `favicon` 使用相对于 `static/` 的路径，也可写为 `/static/` 开头的同源路径。可使用 PNG、JPEG、WebP、GIF、AVIF 和 ICO。示例文件名需替换为部署中实际存在的资源。省略标识时使用项目自带的盾牌。颜色使用带引号的 `#RGB` 或 `#RRGGBB`，圆角支持 0 到 48 像素。

多目录域可在 `realms.<域名>.branding` 逐项覆盖站点设置。域内未填写的字段沿用站点值。可在站点或域内通过 `branding.platforms.<提供商>` 为相应认证入口配置主色、背景色和圆角。管理控制台使用全站及当前目录域的品牌设置，页脚按已配置字段显示组织和支持信息。员工帮助页面上的联系方式与恢复验证码的收件渠道分别配置。[多目录域](realms.md) · [恢复渠道](recovery.md)

## 控制员工账号和会话入口的显示

| 配置项 | 默认值 | 用途 |
| --- | --- | --- |
| `branding.account.display_name` | `true` | 目录提供姓名时，在已登录的员工服务中心显示。 |
| `branding.account.domain_display` | `auto` | 默认在多目录域中展示账号所属组织或目录。`always` 也在单目录域中显示可用名称。`never` 隐藏这项信息。 |
| `branding.account.username_format` | `auto` | `auto` 和 `username` 显示登录名。`domain_username` 在 `ldap.domain` 配置为 AD 短域名时显示 `域\登录名`。`upn` 显示已核对的目录 UPN。缺少所选格式需要的信息时，显示登录名。 |
| `branding.account.show_login_method` | `true` | 显示本次使用的登录方式。 |
| `branding.office_client.show_switch_account` | `false` | 当前会话通过办公平台登录且页面在同一平台客户端中打开时，控制是否显示「切换账号」。 |
| `branding.office_client.show_logout` | `true` | 在上述客户端场景中控制是否显示「退出」。 |

`domain_display` 控制账号摘要中的所属信息。标题和账号格式有各自的显示选项。账号可执行的操作由目录权限和验证策略决定。[员工使用指南](employee.md)
