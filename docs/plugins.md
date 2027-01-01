# 插件开发规范 v1.0

**简体中文** · [English](en/plugins.md) · [文档首页](README.md)

内置插件和第三方插件使用同一套目录与清单。插件随受信任的应用构建交付，在应用进程中运行。部署者审核代码和依赖后，将插件放入源码树的 `plugins/`，重新构建应用镜像或更新原生应用目录。服务在启动时发现插件，部署者仍通过 `config.yaml` 配置站点和目录域。[提供商接口](providers.md) · [文件配置](file-config.md)

## 目录与清单

按能力类型和稳定 ID 存放插件。以下是 Twilio 短信插件的主要文件。

```text
plugins/sms/twilio/
  manifest.json
  provider.py
  schema.json
  config.yaml.example
  README.md
  locales/
    en.json
    zh-hans.json
  tests/
```

`manifest.json` 声明加载器使用的接口版本、ID、类型、插件版本和能力。Twilio 的清单示例如下。

```json
{
  "apiVersion": 1,
  "id": "twilio",
  "kind": "sms",
  "version": "1.0.0",
  "capabilities": ["verification", "recovery", "expiry", "contact_notice"]
}
```

目录名、清单 `id` 和适配器的注册 ID 使用同一个标识。ID 以小写英文字母开头，可包含小写英文字母、数字、`_` 和 `-`，长度至多 63 个字符。`kind` 与上一级目录同名。`apiVersion` 使用整数 `1`，`version` 使用语义化版本。`capabilities` 是互不重复的能力标识，具体取值由各类型校验。业务插件必须有 `provider.py` 和 JSON 对象形式的 `schema.json`，加载器从入口模块中识别唯一在该模块定义的具体适配器类。`config.yaml.example`、模块说明和测试随插件一起维护。

升级插件时更新 `version`。配置路径、身份映射和回调地址会引用旧 ID。若需要改变 ID，先迁移各目录域的引用。

## 从头开发一个插件

1. 选定类型、稳定 ID 和最低所需能力。例如，为短信适配器创建 `plugins/sms/example/`，在 `manifest.json` 使用 `id: example`，按提供商实际支持的用途声明能力。
2. 按下表实现 `provider.py`。将公开配置、必填值、凭据和绑定目标写入插件自己的 `schema.json`。需要提供配置表单时，在同一文件声明模块和字段的界面信息，再补齐中英文短标签、帮助和选项。
3. 随插件提供 `config.yaml.example` 和本地测试。示例应能合并到已有 `config.yaml`，密钥使用环境变量引用。用替身覆盖成功和失败，涉及投递时也测试超时导致的未知结果。
4. 先运行插件合规检查，再在与正式环境隔离的应用中安装和启动。合并示例并按目录域选用插件，运行部署预检。用受控账号走一遍实际业务入口，最后核对配置中心和插件管理的状态。

短信专用的接口和声明示例见[从 JSON Schema 注册短信提供商](providers.md#从-json-schema-注册短信提供商)。仓库中的 `tests/fixtures/plugins/sms/sequoia_relay/` 是可运行的合成示例，适合对照目录结构和测试方式。

## 适配器与配置入口

| 类型 | 实现入口 | 配置入口 |
| --- | --- | --- |
| `sms` | `provider.py` 定义一个具体的 `BaseSMSProvider` 子类。`provider_type` 与插件 ID 一致。 | `sms.<id>` 保存配置，`sms.provider` 选择发送适配器。 |
| `authentication` | `provider.py` 定义一个具体的 `BaseOAuthProvider` 子类，使用 `login` 能力，类上的 `OAuthLogin` 声明员工入口。 | 单目录使用 `auth.providers` 和 `oauth_providers.<id>`。多目录使用 `realms.<realm>.providers` 和 `realms.<realm>.oauth_providers.<id>`。 |
| `locales` | 编译后的 Django 消息目录与可选 JSON 翻译，详见下文。 | 由应用启动时注册，员工或管理员在语言菜单中选择。 |
| `notifications` | `provider.py` 实现 `OfficeMessageAdapter`。在清单中声明实际支持的 `operation`、`expiry`、`approval`。 | 使用 `notifications.office.<id>` 或 `realms.<realm>.notifications.office.<id>`，由目录管理员维护收件人属性。 |
| `directory` | `provider.py` 实现 `LDAPAdapter`。清单使用 `directory` 能力，具体目录操作由 `LDAPAdapter.capabilities` 声明。 | 用对应目录域的 `ldap.type` 选择适配器。适配器字段使用 `ldap.<id>` 或 `realms.<realm>.ldap.<id>`。 |
| `mfa` | `provider.py` 实现 `utils.mfa_otp.BaseOTPProvider`，清单能力为 `otp`。 | 由部署端通过 `mfa.radius.provider` 选择，第三方参数位于 `mfa.radius.providers.<id>`。 |

短信工厂从同目录的 `schema.json` 生成配置声明。声明 `sms.<id>`，并使 `provider.capabilities` 与 `manifest.json` 一致。需要额外校验时，在适配器类的 `field_validators` 中用相对字段路径登记单字段校验器，或提供同步的 `validate_values(path, values, *, capability=None)` 做跨字段校验。短信适配器接收应用已确定的发送目的与目标，返回与实际发送结果相符的状态。

认证插件必须通过现有员工登录会话和目录域完成身份映射。启用前登记该域的实际回调地址，并在测试环境验证成功、拒绝和账号无法唯一匹配的情况。OAuth 配置沿用 `oauth_providers`。管理员权限和员工账号恢复仍按平台策略授予。[OAuth 提供商](providers.md#oauth-提供商) · [目录域与回调](realms.md)

已有认证插件可保留原配置的数字 ID、环境变量和凭据目标。内置 SAML 的签名密钥与信任配置通过部署 YAML 管理，其 `provider.deploymentOnly: true` 声明和空的 `uiSchema.fields` 与此一致。[SAML 部署](saml.md)

认证插件可在同一目录放入 `console.py`，用 `integration = ConsoleIntegration(...)` 为「应用集成」提供接入说明、所需权限或受控检查。声明接口位于 `apps.control.integration_plugins`，内置实现见 `plugins/authentication/oidc/console.py`。显示文字和链接只使用公开信息。没有该文件时，控制台显示通用集成卡。

向导可从已注册的 Schema 生成受支持的字段。字段默认沿用 `OAuthField.environment`，也可在 `schema.json` 的 `provider.setup` 中为相对字段路径声明 `environment`。没有现有变量名时，向导按 `SSPP_AUTH_<插件 ID>_<相对字段路径>` 查找新插件的字段。需要复杂必填参数的插件通过部署 YAML 配置。[向导的认证插件变量](setup.md#自定义认证插件的部署变量)

通知插件在 `schema.json` 声明 `notifications.office.<id>` 及同一段的字段，必须包含公开文本 `recipient_attribute`。独立凭据使用 `writeOnly`，各字段以完整路径绑定到同一段内相同的公开目标。目标变更时需提供新凭据。没有独立凭据的渠道可在 `provider.identity_fields` 中声明本段用于发送方识别的公开字段。`OfficeMessageExtension(field_validators={...})` 可补充字段校验，收件人格式和投递由 Python 处理。

已有企业微信、钉钉与飞书的操作和到期通知使用 `OAuthOfficeMessageAdapter` 及 `provider.oauth_credentials`，复用同域既有的应用凭据。它们可以在通知 Schema 中公开其他业务配置，借用的应用字段和凭据通过原认证配置维护。

投递审批提醒的通知插件须声明 `approval` 并同步实现 `deliver_approval(self, recipient, message, label, url)`。可只声明这一项能力。审批使用通知渠道的独立凭据和目录管理员维护的唯一收件标识，沿用平台自己的审批入口与权限校验。按目录域在 `notifications.approvals.channels` 中选用可投递的渠道。[办公平台审批通知](workplace-approvals.md)

到期提醒优先按 `notifications.expiry.channel_priority` 投递。未列入该配置的办公消息渠道按 `OfficeMessageExtension.default_priority` 从小到大排列。取值为 `0` 至 `100`，默认 `100`，同值按插件 ID 排序。

目录工厂读取插件同目录的 `schema.json`。文档 ID 使用 `ldap.<id>`，插件字段在 `dataSchema.properties.ldap.properties.<id>` 中声明。所选适配器的认证方式和 TLS 沿用平台共用的 `ldap.<id>.authentication` 与 `ldap.<id>.tls` 字段。多目录部署在相应的 `realms.<realm>` 下配置。[目录权限与预检](directory.md)

外部 OTP 插件只参与员工外部登录后的验证码核验。同步实现 `validate_config(section)` 和 `verify_otp(settings, *, realm, username, otp, has_realms)`，后者返回严格的布尔值。应用负责账号绑定、尝试次数和操作授权。通过 `mfa.radius.enabled` 启用核验，省略 `mfa.radius.provider` 时使用原有 RADIUS 配置。

第三方外部 OTP 插件在 `schema.json` 的 `dataSchema.properties.mfa.properties.radius.properties.providers.properties.<id>` 声明对象。`properties` 只填公开的布尔、整数、数字或字符串字段，并设置 `additionalProperties: false`。没有公开字段时用 `properties: {}`。凭据由插件从受控部署环境取得。Schema 不应包含 `$ref`、`writeOnly` 或标记 `secret: true` 的界面字段。服务商选择和第三方参数由部署端维护。[外部登录后的 RADIUS OTP](radius.md)

## 声明字段、示例与译文

`schema.json` 是新插件字段的声明入口。`dataSchema` 按 `config.yaml` 的对象层级描述类型、必填项、取值范围及默认值，使用 Draft 7。`uiSchema.fields` 以完整字段路径记录标签、帮助、选项和界面控件。`provider` 装载各插件类型所需的能力、凭据绑定或向导配置。发布前用目标应用版本验证配置，Python 适配器负责 Schema 之外的业务校验和外部调用。

短信、OAuth、办公通知和目录插件可在 `schema.json` 中提供 `manifest` 对象，登记配置中心的模块元数据。参考 Twilio 的 `id`、`category`、`topic`、`order`、`matches` 和 `labelKey`。`id` 与 Schema 文档 ID 一致，`matches` 和 `uiSchema.fields` 只使用该类型允许的插件路径。认证插件还可声明自己的 `oauth.user_identifier_mapping.<id>`。`manifest` 描述表单模块，目录中的 `manifest.json` 声明插件 API 和能力。部署专用字段按各类型的配置入口维护。

数据类型、界面字段和控件须相互匹配。字符串选项用 `enum` 与 `kind: choice`，界面给出的选项值须通过数据校验。`multiSelect` 和 `checkboxes` 用于支持唯一选项的 `choices` 数组，`tags` 用于可自由输入的字符串列表。密码控件使用 `writeOnly: true` 字段。界面中的 `secret` 或 `read_only` 也须与数据 Schema 一致。

例如，短信模块使用 `id: sms.twilio`。在数据 Schema 中将凭据声明为 `writeOnly: true`，并省略默认值。短信 `provider.credential_targets` 用相对于模块的公开字段路径声明默认绑定目标。需要为某个凭据单独绑定时，可在该字段的界面声明中使用同一模块下的完整路径。绑定必须能追溯到公开字段，且不能形成循环。部署时在受限环境提供凭据，`config.yaml` 中保留变量引用。插件的 `config.yaml.example` 使用虚构值和完整 YAML 路径。

配置示例仅随已安装的插件提供。例如，包含 Twilio 的源码树或 Linux 安装包中，从根目录打开 `plugins/sms/twilio/config.yaml.example`。

有表单模块声明的插件应同时交付 `locales/en.json` 和 `locales/zh-hans.json`，两份文件使用相同的键，覆盖模块标题和声明的字段文案。默认字段键形如 `field.<YAML 路径>.label`、`.help`、`.group` 和 `.choice.<值>`。需要指定其他键时，可用 `labelKey`、`helpKey`、`groupKey` 和 `choiceKeys`。这些模块译文随插件交付，应用语言菜单由语言包注册。[配置字段与插件译文](internationalization.md#维护配置字段与插件译文)

## 语言包

语言插件位于 `plugins/locales/<id>/`，清单使用 `kind: locales` 和 `capabilities: [translations]`，并提供语言菜单显示名 `label`。例如，日语包的目录为 `plugins/locales/ja/`。

```text
plugins/locales/ja/
  manifest.json
  locale/ja/LC_MESSAGES/django.po
  locale/ja/LC_MESSAGES/django.mo
  frontend.json
  javascript.json
  schemas/
    sms.twilio.json
```

在 `locale/<Django locale>/LC_MESSAGES/` 中编译 Django 的 `django.po` 得到 `django.mo`。发布包须包含编译产物，可同时分发 `.po`。Django 的区域化目录名使用 `pt_BR` 这类格式，插件 ID 写作 `pt-br`。每个包只提供自身语言的目录。可选的 `frontend.json` 使用配置表单的稳定消息键，`javascript.json` 使用旧页面脚本中的简中源文作为键。`schemas/<模块 ID>.json` 可为该语言提供配置模块标题、字段和选项译文，沿用相同的稳定键。语言包随应用启动加载。用该语言打开员工门户、管理控制台和安装向导，核对翻译与回退。[新增整套界面语言](internationalization.md#新增整套界面语言)

## 安装、验收与卸载

1. 在源码树对应的 `plugins/<kind>/<id>/` 放好经审核的插件，安装应用所需的依赖。Compose 部署优先使用包含该目录的应用镜像，也可显式只读挂载单个插件目录。原生部署由对应应用源码目录读取 `plugins/`。[挂载单个插件](deployment.md#挂载单个插件)
2. 在隔离环境使用目标版本运行部署预检。确认插件成功发现，且当前 YAML 的字段、凭据引用、目录域和能力组合通过校验。插件示例可以辅助填写，实际配置写入站点 `config.yaml`。[部署预检](doctor.md)
3. 修改 YAML 并重启读取该配置的服务。由系统管理员在「平台设置 → 插件管理」中核对加载及选用结果。页面按配置和权限提供「插件字段」和「选用设置」入口。打开实际表单或员工入口，在隔离环境用测试账号及受控替身验证通知、短信、认证、目录写入和外部核验。[插件状态与配置入口](console.md#插件状态与配置入口)
4. 停用或替换插件前，清理所有目录域和全局配置中的引用。保留升级前的 YAML、环境变量和应用镜像或应用目录。重新预检并重启，确认已停用的功能或替代提供商符合预期。[升级与回退](upgrade.md)

### 检查插件包

在已安装项目依赖的源码根目录运行 `check_plugins`。该命令检查本地插件包，无需准备站点配置、凭据或真实服务。运行单插件命令前，先将待检查的包放入对应目录。

```bash
# 检查当前应用插件目录中的所有插件。
python -B manage.py check_plugins
# 在源码树中检查随应用提供的 HTTP 短信插件。
python -B manage.py check_plugins --kind sms --id http
# 检查刚开发的 plugins/sms/example/。
python -B manage.py check_plugins --kind sms --id example
```

`--kind sms` 可单独使用，限制报告的类型。指定 `--id` 时同时指定 `--kind`。检查复用运行时注册逻辑，单插件报告仍可能读取同类插件的声明。退出码 `0` 表示所选检查通过，`1` 表示发现合规问题，`2` 表示参数错误。检查覆盖清单、适配器注册、Schema、译文以及存在时的 YAML 示例。语言包检查编译目录和翻译资源。

全量扫描或只指定 `--kind` 时，如果含 `manifest.json` 的插件目录名不符合 ID 规则，命令返回 `1`，并用固定诊断 `sms/<invalid-directory>  invalid_directory_name` 报告短信类中的这类问题。诊断不包含原目录名。`--id` 参数本身不符合语法时，命令返回 `2`。

问题行由类型、ID 和固定代码组成。例如 `sms/example  invalid_schema_locale` 指向缺失或不一致的双语键。`invalid_schema` 需要核对数据、界面和模块声明。`provider_not_registered` 需要核对适配器依赖、入口和类型接口。`invalid_example` 表示 YAML 示例无法通过映射检查，或短信示例中的 `sms` 段含有不符合文件配置中心写入规则的新环境变量引用。

检查以空配置为基线，示例 `sms` 段内的引用都按新引用校验。给受支持的字段使用其对应的 `SSPP_SMS_<ID>_<字段路径>`，将插件 ID 和相对字段路径转成大写，把连字符与字段路径内的点换成下划线。整个 YAML 字符串应为 `${变量}` 或 `${变量:默认值}`，键按实际层级嵌套。例如，注册的 `sequoia-relay` 插件若支持从环境注入 `access_token`，可这样写。

```yaml
sms:
  sequoia-relay:
    access_token: '${SSPP_SMS_SEQUOIA_RELAY_ACCESS_TOKEN}'
```

文件配置中心允许在同一字段路径保留已部署的相同引用。新增引用或将引用移到其他字段时，仍按目标字段的规则校验。需要使用自定义变量名的部署由部署端维护。项目 CI 和应用镜像冒烟会运行插件检查。部署者应另用 `doctor` 和实际入口验证站点配置、目录域、凭据与外部服务，插件检查无需读取真实环境值。

在源码根目录校验 Schema 译文和 IDE Schema。变更已随应用提供的 Schema 时，用同一个导出命令去掉 `--check` 更新 `conf/config.schema.json`。

```bash
# 核对模块清单与字段的内置译文。
python -B -c 'from utils.config.schema_i18n import check_locale_coverage; check_locale_coverage()'
# 核对随包的 IDE Schema。
python -B -m tests.lab.export_schema --check
```

源码测试示例见 `plugins/sms/twilio/tests/test_plugin.py` 和 `tests/test_locale_plugins.py`。`tests/fixtures/plugins/` 下的 `sms/sequoia_relay/` 与 `locales/ja/` 分别是合成短信适配器和日语语言包。在 Linux 或 WSL 用 `python -B -m unittest -v tests.test_dropin_plugin` 可在临时副本中验证短信插件的检查、安装、配置和移除流程。

## 既有扩展兼容

升级时保留生效的配置键、目录域和已有入口。现有代码安装可继续使用原版本支持的短信、OAuth、目录和办公消息适配器布局，新插件使用本规范。已有通用 `CONFIG_EXTENSION` 模块继续按其接口维护。相同类型和 ID 只应安装一份实现。[从旧适配器迁移](providers.md#从旧适配器迁移)
