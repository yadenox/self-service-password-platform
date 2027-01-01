# 界面语言与时区

**简体中文** · [English](en/internationalization.md) · [文档首页](README.md)

## 切换界面语言

员工门户、管理控制台和首次安装向导内置简体中文和英语，也可以安装其他界面语言包。第一次访问时，应用根据浏览器的语言偏好选择界面，无匹配语言时使用简体中文。打开页头带地球图标和当前语言的菜单，选择所需语言。当前语言旁带有勾选标记。浏览器会保存这一选择，安装向导单独保存自己的语言偏好。[安装语言包](plugins.md#语言包)

用键盘时，可按 Enter 或空格打开菜单，按 Tab 选择语言，按 Esc 收起并回到菜单按钮。即使禁用 JavaScript，也可打开菜单提交语言选择。切换后应用返回当前可安全重读的页面。配置表单启用 JavaScript 时，也可返回当前模块。离开表单前，请先处理未应用的更改。

切换语言只影响界面和应用提供的提示。目录域、管理权限、审批和恢复验证仍按部署策略执行。发起外部授权的页面，以及地址中含授权码、状态或令牌的页面，会隐藏语言切换入口。在普通登录页选好语言，再开始外部登录或恢复流程。组织录入的站点名称、支持信息和自定义文案按原文显示，配置键、命令和结果代码沿用相同标识。

## 设置通知语言与应用时区

在部署环境中设置以下变量。容器部署修改后重新创建应用容器和已启用的提醒调度容器。原生部署重启读取相同环境变量的应用或调度服务，并让定时命令使用该环境。[Docker Compose 部署](deployment.md) · [Linux 安装包](linux-install.md)

| 环境变量 | 作用 |
| --- | --- |
| `SSPP_NOTIFICATION_LANGUAGE` | 使用 `zh-hans`（默认）或 `en`，设置内置邮件和办公消息的通知语言，包括密码操作、安全方式变更和到期提醒。 |
| `SSPP_TIME_ZONE` | 使用有效的 IANA 时区，例如 `Asia/Shanghai`（默认）、`Europe/London` 或 `UTC`。应用按此时区显示时间，并计算密码到期提醒的自然日。 |

变量留空时使用默认值，填写无效值会导致配置校验失败。员工在页面发起验证时，内置邮箱验证码使用当前请求语言。已配置的通知主题、正文和短信供应商模板按原文发送。内置提醒计划在 `notifications.expiry.schedule.timezone` 指定的时区触发，触发时区和应用时区分别配置。[通知与提醒调度](notifications.md#日常调度)

## 配置认证入口与通知渠道

使用通用 `oidc` 提供商时，在实际身份提供方创建 OIDC 客户端，登记当前目录域的完整回调地址，验证企业邮箱能否唯一匹配员工目录账号，并核对租户限制。Microsoft Entra ID 的专用 `entra` 入口由管理员分配应用，并按租户 ID 和对象 ID 配置专用目录属性。忘记密码和账号解锁各有独立的恢复策略，根据目录能力和员工可用的验证方式配置。[通用 OIDC](oidc.md) · [Microsoft Entra ID](oidc.md#microsoft-entra-id) · [独立账号恢复](recovery.md)

Microsoft Teams 和 Slack 可向员工发送密码操作通知和到期提醒。Teams 需要 Microsoft 公共云中的单租户 Azure Bot，并为员工安装个人范围的 Teams 应用。Slack 需要在目标工作区安装机器人，收件员工须属于该工作区。由目录管理员在专用 LDAP 属性中维护员工的收件标识，再用受控账号试发。[Teams 与 Slack 个人通知](global-channels.md)

## 维护翻译目录

普通页面和服务端提示使用 Django gettext。`utils/i18n/__init__.py` 的 `BUILTIN_LANGUAGES` 声明内置语言。应用注册界面语言时也会读取已安装的语言包。`SOURCE_LANGUAGE` 对应简体中文原文。英文译文在 `utils/i18n/<目录>/en/LC_MESSAGES/django.po`。更新文案时修改相应目录的 `.po`，保留插值变量、复数规则和翻译上下文。

简体中文原文随代码保存。修改应用内置译文后，在源码根目录运行下列命令，随 `.po` 一起提交生成的 `.mo`。编译工具也能处理发现的语言插件中可编译的 `.po`。

```bash
# 为开发环境安装目录编译器。
python -m pip install polib==1.2.0
# 编译已登记语言的消息目录。
python -m utils.i18n.compile_catalogs
# 核对同一语言的共享译文和编译结果。
python -m utils.i18n.compile_catalogs --check
```

`polib` 是编译目录的开发依赖。`--check` 会检查已登记语言的目录是否齐备、同一语言的共享译文是否一致，以及 `.mo` 是否与 `.po` 匹配。

### 新增整套界面语言

以巴西葡萄牙语为例，在 `plugins/locales/pt-br/` 准备语言包。已有编译产物时，可将整个目录纳入受信任的应用构建，重启应用和运行中的独立安装向导后即可选择。页面会读取活动语言的翻译，无需重新构建前端脚本。

1. 在包内创建 `manifest.json`，写入 ID `pt-br` 和菜单名称 `Português (Brasil)`。将 Django 译文置于 `locale/pt_BR/LC_MESSAGES/django.po`，按上文编译得到 `django.mo`。[语言包清单与结构](plugins.md#语言包)
2. 在 `frontend.json` 使用 `frontend/src/locales/` 中已有的表单消息键和占位符。用 `javascript.json` 为旧页面脚本添加译文，键使用对应的简体中文源文。在 `schemas/<模块 ID>.json` 使用下文所述的字段译文键，为配置模块补充标题、字段和选项译文。这三类文件按需提供。
3. 部署后，在员工门户、管理控制台和安装向导中分别选择新语言，检查页面、配置字段和交互提示。Django 和脚本的缺失条目会按简体中文原文显示，配置字段沿用下文的语言回退顺序。

给单个业务插件添加翻译时，在插件自己的语言目录提供 `zh-hans.json` 和 `en.json`。布局见下文。

### 维护配置字段与插件译文

平台通用配置字段的译文在 `conf/schemas/locales/zh-hans/` 和 `conf/schemas/locales/en/`。每个模块使用 `<模块 ID>.json`，分类和模块公共标签在 `common.json`。来自插件的模块随其自身目录交付译文。这些文件都是从稳定键到文字的 JSON 映射。分类和模块名称使用 `category.<id>` 和 `module.<id>`。字段可使用 `field.<YAML 路径>.label`、`.help`、`.group` 与 `.choice.<选项值>`，也可在 `uiSchema.fields` 使用 `labelKey`、`helpKey`、`groupKey` 和 `choiceKeys` 指定译名键。域内字段沿用声明中的路径。例如，Twilio 的英文目录中可有以下条目。

```json
{
  "field.sms.twilio.messaging_service_sid.label": "Twilio Messaging Service SID"
}
```

内置字段先查请求语言及其基础语言，例如 `en-US` 使用 `en`。若缺少该键，依次查英文和简体中文，最后沿用原字段声明的文字。修改内置模块的展示文案时，请同步维护两套目录，并在源码根目录运行覆盖检查。

```bash
# 核对清单和配置字段的内置译文。
python -B -c 'from utils.config.schema_i18n import check_locale_coverage; check_locale_coverage()'
```

业务插件在自身的 `locales/` 下提供 `zh-hans.json` 与 `en.json`。可以包含模块标签、字段标签、帮助与选项。使用旧式单文件布局的适配器可在同名 `.locales/` 目录保存翻译。原有 `ManagedField` 扩展可以调用 `utils.config.provider_locale.localize_extension`，先查请求语言及其基础语言，再查英文，最后使用原声明。[插件位置与声明](plugins.md#声明字段示例与译文)

### 维护配置表单的前端提示

配置表单的交互提示在 `frontend/src/i18n.js` 和 `frontend/src/locales/` 维护。保持两份现有语言文件的键一致。译文会编入随包的前端脚本。在已安装 `frontend` 依赖的源码根目录验证并构建。

```bash
# 校验前端行为和语言文件。
npm --prefix frontend test
# 构建表单的静态脚本。
npm --prefix frontend run build
# 核对产物与源文件一致。
npm --prefix frontend run check
```

检查通过后，在两种界面语言下复核受影响的页面。
