# 扩展配置、认证、目录与消息渠道

**简体中文** · [English](en/providers.md) · [文档首页](README.md)

扩展随受信源码和部署镜像交付，由应用在启动时发现。先在隔离环境确认声明和业务能力，再在部署 YAML 中配置并启用。配置中心从字段声明生成可用的表单，原文件编辑器仍可维护完整配置。本文涉及草稿、发布和数据库版本的步骤适用于保留旧版数据库覆盖的部署。[原文件模式](file-config.md) · [接入办公平台](platform-integration.md) · [OIDC 接入](oidc.md) · [短信配置模板](../conf/config.yaml.example)

| 扩展类型 | 启用入口 | 现有配置的兼容行为 |
| --- | --- | --- |
| 普通配置模块 | 部署 YAML 和配置中心的全站或按域字段，由各模块的业务代码使用 | 已有 `CONFIG_EXTENSION` 可继续使用，`MODULE_METADATA` 可选。 |
| OAuth | `auth.providers` 或域内 `providers`，允许员工从该域认证 | 旧式 `auth.provider` 及四个内置专用入口继续支持。新增入口时核对回调变化。 |
| LDAP | 对应目录域的 `ldap.type`，按能力开放目录操作 | `ad` 和 `openldap` 保留原类型和配置路径。 |
| 短信 | `sms.provider` 选择适配器，各业务按用途校验 | 国内服务商使用各自的短信模板。支持 E.164 的内置适配器使用应用文案。开发环境下旧适配器的兼容条件见[短信提供商](#短信提供商)。 |
| 独立办公消息 | 顶层用途开关及各域的渠道收件属性 | 企业微信、钉钉、飞书可复用同域的应用凭据。其他内置渠道使用各自的应用凭据，见[独立办公消息](#独立办公消息)。 |

## 接入一个新厂商

先确定要接入的用途。同一家厂商的员工登录和消息发送可以分别实现、分别启用。新适配器按插件规范随应用交付，通过 `config.yaml` 配置。员工登录与管理控制台权限分别由平台策略控制。[插件目录、清单与安装](plugins.md)

| 用途 | 代码位置 | 工厂或发现入口 | 配置声明 |
| --- | --- | --- | --- |
| 短信 | `plugins/sms/<id>/` | `SMSFactory` | `schema.json` 和适配器能力 |
| 企业应用登录 | `plugins/authentication/<id>/` | `OAuthFactory` | `login` 和 `schema.json` |
| 办公消息 | `plugins/notifications/<id>/` | `office_message_adapters()` | `schema.json` 和投递接口 |
| 通用配置 | `utils/config/modules/<id>.py` | `module_extensions()` | `CONFIG_EXTENSION` |

1. 选一个稳定的 ID，如 `example_sms`。在相应的 `plugins/<kind>/<id>/` 放入 `manifest.json`，并在 `provider.py` 定义一个具体适配器类。显示名称可以调整，配置和注册使用固定 ID。已有适配器仍可按原布局加载。
2. 在适配器旁声明字段和能力。按下文示例标记凭据及其绑定目标。已有 `ManagedField` 声明可以直接生成数据约束和表单信息。复杂列表或嵌套映射可用 `kind='json'` 并提供 Python 校验函数，按 YAML 维护。
3. 将模块和依赖打入镜像。重启后检查配置中心的表单分组和 YAML 编辑器的「添加配置段」。补入所需参数，在部署环境提供凭据，并在 YAML 中使用环境变量引用。
4. 在隔离环境用模拟接口验证成功和失败分支。核对登录回调和用户映射、短信用途或办公消息的收件属性。预览差异，保存并应用，重启后再验证实际入口。

### 字段声明与 JSON Schema

配置中心依据插件的 `schema.json` 及该类型支持的配置接口生成字段。数据约束和类型写在 `dataSchema`，界面标签、帮助、控件与分组写在 `uiSchema.fields`。已有 Python 配置扩展可以继续用 `ManagedField` 声明字段和校验。根据插件类型用 `credential_targets` 或 `scope_fields` 关联公开目标，部署时用受限环境提供密钥。适配器的 Python 校验仍用于判断跨字段条件和业务能力。

内置模块的 JSON 声明包含 `id`、Draft 7 `dataSchema` 和 `uiSchema`。数据约束按 YAML 的对象层级填写，界面字段用完整路径索引，例如 `uiSchema.fields["branding.name"]`。JSON Schema 负责字段结构，应用运行时仍通过注册校验器检查配置。更新内置声明后，从项目根目录运行 `python -B -m tests.lab.export_schema` 重新生成随包的 IDE Schema，再加 `--check` 核对结果。[在 IDE 中编辑 YAML](file-config.md#在-ide-中编辑-yaml)

平台通用字段放在 `conf/schemas/`。其中 `manifest.json` 登记分类和平台模块，列出稳定 ID、顺序、图标与译名键，并用 `schema` 指定模块所用的文件。插件字段随各自的 `schema.json` 交付。根据用途选择已有分类。配置使用的 YAML 路径独立于菜单名称和模块文件位置。[插件字段声明](plugins.md#声明字段示例与译文)

### 从 JSON Schema 注册短信提供商

在 `plugins/sms/example/` 新增短信插件。将整个目录随受信任的应用构建交付，工厂重启后会读取插件自己的声明。[插件清单](plugins.md#目录与清单)

```text
plugins/sms/example/
  manifest.json
  provider.py
  schema.json
  locales/
    zh-hans.json
    en.json
```

1. 在 `provider.py` 中实现 `NetworkSMSProvider` 子类，填写显示名 `provider_name`，将 `provider_type` 设为 `example`。在 `schema.json` 中将 `id` 设为 `sms.example`。
2. 用自包含的 Draft 7 `dataSchema` 描述嵌套的 `sms.example` 映射。写明 `title`、`properties` 和 `required`，直接写入规则。凭据字段使用 `writeOnly: true` 并省略 `default`。在 `uiSchema.fields` 中用 `sms.example.<字段>` 指定 `label` 和 `kind`。在顶层 `provider` 声明随清单一同校验的 `capabilities`。如有凭据，用相对于 `sms.example` 的公开字段路径填写 `credential_targets`。按实际能力配置 `e164_numbers`、`builtin_notice_templates` 和 `verification_template_field`。需要在安装向导采集部署参数时，声明 `setup_fields` 或 `optional_setup_fields`。
3. 工厂从同目录的 `schema.json` 生成 `config_extension`。可以用类上的 `field_validators` 或 `validate_values(path, values, *, capability=None)` 补充业务校验。实现 `NetworkSMSProvider._submit(number, text, values, *, authentication)`，受理后返回消息 ID。用 `utils.sms.providers._network.RequestFailure` 报告明确拒绝 `"failed"` 或无法确认受理 `"unknown"`。
4. 在源码根目录运行 `python -B manage.py check_plugins --kind sms --id example`，修复报告的问题。重启后核对表单、预检和调用路径。未启用的模块可先在部署文件中留空凭据，启用对应短信用途后须通过必填和取值校验。用模拟接口覆盖已受理、明确失败和结果未知。内置实现见 `plugins/sms/twilio/`，合成测试包见 `tests/fixtures/plugins/sms/sequoia_relay/`。[检查插件包](plugins.md#检查插件包)

旧式 `example_provider.py` 可继续使用同目录的 `example_provider.schema.json`，并通过 `Path(__file__).with_suffix(".schema.json")` 读取。该布局的翻译放在 `example_provider.locales/`。未单独提供语言文件时，应用沿用声明中的文字。[配置字段与插件译文](internationalization.md#维护配置字段与插件译文)

### 为模块提供可选的 YAML 示例

插件可在自身目录中提供 `config.yaml.example`。源码及 Linux 安装包含示例。在旧布局中，`example_provider.py` 对应 `example_provider.yaml.example`，普通配置模块 `example.py` 对应 `example.yaml.example`。示例按单目录的完整键路径编写。只写公开字段，使用虚构数据。

```yaml
sms:
  example:
    template_id: 'demo-001'  # 已审核的验证码模板 ID，数字标识也要加引号。
```

配置中心可读取应用文件系统中的模块示例，并按需补上当前目录域前缀。应用镜像内没有安装包的示例文件时，编辑器根据公开字段声明生成可补入的配置段。运维人员也可以在安装包中查看示例，按需写入 `config.yaml`。

简单字段在行尾写一句说明。复杂字段的说明放在键的正上方，与键使用相同缩进，选项每行一项。注释段内需要空行时使用单独的 `#`，说明和键之间不要留空行。数字说明单位和有效范围，枚举列出可选标识，列表给出一个有效示例及空列表的含义。涉及时间时写清格式和时区，开关写明依赖。只有省略该项时实际采用的值才能称为默认值。敏感字段通过模块声明标记，示例文件和帮助文字中均不要写真实凭据。

新增或修改内置字段时，同步维护 `conf/config.yaml.example` 与 `conf/config.en.yaml.example` 中的字段注释。两份示例使用相同的 YAML 键和值。模块的 `choices` 可列出动态选项。无论是否提供示例，都应由模块校验实际参数。测试时核对插入结果能通过 YAML 解析，连续补入两次不会重复添加，也不会覆盖已有值和注释。

### 回调与校验

配置校验、登录回调、短信发送和办公消息发送都在同步流程中执行。请用普通函数直接返回接口要求的结果。声明为 `async def` 或使用 `yield` 的回调不能用于这些同步接口。可在[同步回调测试](../tests/test_sync_extensions.py)中查看注册校验示例。

短信服务商候选与部署变更文件的 `sms.provider` 校验都读取已注册的可用声明。插件导入、接口或声明出现问题时，在「插件管理」核对 ID 与诊断，并运行 `check_plugins` 定位问题。需要在受限部署变更文件中出现的公开字段，可显式声明 `deployment_editable=True`，还须符合部署编辑器支持的类型和值限制。配置工具对标记为秘密的字段提供脱敏视图。[插件状态与配置入口](console.md#插件状态与配置入口)

[扩展发现测试](../tests/test_config_extensions.py) · [短信业务测试](../tests/test_sms_extensions.py) · [登录回调测试](../tests/test_oauth_extensions.py) · [办公消息测试](../tests/test_control_notices.py)

### 从旧适配器迁移

1. 记下现有提供商 ID、配置路径、依赖、绑定目标和各目录域的选用方式。沿用回调地址、部署变量名和 YAML 的现有类型。改名或改类型时，先为现有配置设计兼容版本。
2. 将适配器放到相应的 `plugins/<kind>/<id>/provider.py`，添加 `manifest.json`，并把字段类型、有效值、默认值、凭据标记和界面说明移入 `schema.json`。用插件类型支持的 Python 接口保留原有业务规则。短信包直接从 Schema 建立字段声明，老入口中的 `config_extension` 可继续用于未迁移的适配器。
3. 在隔离环境检查清单与 Schema，并用现有 YAML、原环境变量名和模拟服务跑一次验证。覆盖正常与无效配置、凭据目标变更、原配置的兼容性和其他目录域的独立性。
4. 切换前备份应用版本、配置与环境变量。更新插件后重启相应进程，从「插件管理」核对加载结果。验证失败时一并恢复原应用与配置。[升级与回退](upgrade.md)

## 配置扩展模块

把普通配置模块放在 `utils/config/modules/`，以文件名或包名作为稳定 ID。配置中心用 `CONFIG_EXTENSION` 生成全站和按域的字段，用可选的 `MODULE_METADATA` 记录声明版本、依赖及互斥模块。业务代码从有效配置读取字段，并自行决定如何使用它们。

例如，在 `utils/config/modules/example_tools.py` 中声明以下配置。

```python
from utils.config.extensions import ConfigExtension, ModuleMetadata
from utils.config.managed import ManagedField


MODULE_METADATA = ModuleMetadata(version="1.0.0")
CONFIG_EXTENSION = ConfigExtension(
    "示例工具",
    fields=(ManagedField("remote.host", "服务地址", read_only=True),),
    realm_fields=(
        ManagedField("timeout", "超时秒数", "integer", default=5, min_value=1, max_value=30),
    ),
)
```

```yaml
extensions:
  example_tools:
    remote:
      host: 'tools.example.invalid'
    timeout: 12
```

`fields` 使用 `extensions.<模块 ID>` 下的相对键。`realm_fields` 的单域值同样写在这里，多域值分别写入 `realms.<域名>.extensions.<模块 ID>`。用 `get_config().get_extension("example_tools", "timeout", realm="east")` 读取指定域的有效值。省略 `realm` 时使用当前域。未填写该字段时返回声明的默认值 `5`，多域字段按各域取值。

字段类型、范围和默认值写在 `ManagedField`。显式默认值须通过字段的类型、取值范围和自定义校验，`None` 表示未声明默认值。表单和托管 YAML 共用文本处理规则。需要保留字段首尾空白时，声明 `preserve_whitespace=True`。多行字段仍会把 CRLF 换行转换为 LF。多个字段需要一起校验时，在 `ConfigExtension` 传入 `validate(config, section_path, *, capability=None)`，按完整字段路径抛出 `ConfigurationError`。导入和静态校验阶段只装载声明、读取配置，业务客户端在运行时按需创建。错误信息用字段路径定位，避免包含实际值。

敏感字段使用文本类型并标记 `secret=True`。可编辑凭据须在 `credential_targets` 中列出相关的非秘密目标相对键，例如 `("endpoint", "client_id")`。在配置中心的专用密码字段录入凭据，托管 YAML 省略这些内容。变更目标时提供新目标的凭据。

`MODULE_METADATA.requires` 和 `conflicts` 填写模块 ID 元组。缺少依赖、依赖成环或配置范围内存在互斥模块时，查看扩展状态中的原因。未被引用的导入或声明错误保留为告警，已有配置中的缺失或损坏模块会阻止校验。旧模块可沿用原来的 `CONFIG_EXTENSION`，未声明的版本显示为空。没有托管字段但有 `validate` 的模块可借此校验部署专用配置。[模块发现与作用域回归](../tests/test_module_registry.py) · [字段和凭据回归](../tests/test_config_extensions.py)

同一扩展需要多个菜单分组时，为每组指定稳定的 `module` 和对应的 `group`。例如，将连接字段声明为 `ManagedField("host", "服务地址", module="connection", group="连接设置")`。同组字段使用相同的 `module` 和 `group`。仅修改 `group` 会改变显示文字，菜单仍按 `module` 合并。

自定义字段校验函数应检查值的类型，并返回布尔值。未配置且没有默认值的字段在页面上显示为未配置。提交时，校验函数返回 `False` 或抛出异常都会阻止保存，页面提示对应分组和字段，隐藏异常原文。嵌套映射可以这样检查。

```python
def valid_delivery(value):
    return isinstance(value, dict) and value.get("region") in ("east", "west")


delivery = ManagedField("delivery", "投递设置", kind="json", validator=valid_delivery)
```

### 验证与退役

1. 将模块和依赖装入隔离环境。在配置中心打开「查看扩展状态」，核对 ID、版本和依赖，再在主配置 YAML 中验证字段、默认值和脱敏差异。发布并重启后，在单域和多域分别验证业务代码读到的值。
2. 准备退役时，先在仍包含模块声明的版本停用相关业务，检查依赖模块与部署 YAML。对普通配置模块运行下列命令。将 `7` 替换为预检返回的 `published_version`。按退役预演处理依赖和草稿，再使用同一发布号加 `--apply` 发布清理版本。命令只清当前托管覆盖，部署文件按报告另行更新。
3. 用目标程序和候选 YAML 运行 `doctor`，再用退役后的发布号运行 `managed_config_preflight --expected-version`。通过后才移除模块代码。重命名模块或路径、改变字段类型时，先用兼容版本迁移。旧草稿应撤回并重新编辑，回滚前核对历史配置依赖的代码及凭据目标。OAuth、短信和目录等专用入口按各自的用途停用或切换，并使用同样的目标版本预检。[部署预检](doctor.md#已发布配置预检) · [退役操作](managed-config.md#退役扩展模块) · [升级与回退](upgrade.md)

```bash
# 在旧环境中读取发布号，核对当前配置和历史版本。
python manage.py managed_config_preflight --json
# 在同一环境预演清理，核对依赖、覆盖及受影响的版本。
python manage.py managed_config_retire example_tools --expected-version 7
```

## OAuth 提供商

使用微软公有云单租户员工登录时，在 `oauth_providers.entra` 配置 Entra 应用和专用目录属性，并将 `entra` 加入该域的 `providers`。应用使用已验证 ID Token 中的 `tid` 和 `oid` 匹配员工。通用 `oidc` 按已验证邮箱匹配的规则适用于其自己的入口。[Microsoft Entra ID](oidc.md#microsoft-entra-id)

国际版 Lark 使用提供商 ID `larksuite`，从普通浏览器的通用 OAuth 入口发起登录。在 `oauth_providers.larksuite` 配置应用 ID、租户标识和密钥，核对 Lark 通讯录的 `user_id` 与目录登录名一一对应后，再开启 `trust_user_id_mapping` 并在目标目录域启用入口。飞书工作台入口和飞书通知使用 `feishu`。[接入 Lark 国际版](platform-feishu.md#接入-lark-国际版)

Slack 和 LINE WORKS 员工登录分别使用 `slack` 和 `lineworks`。启用前须在各自的组织中配置应用，并由管理员在本域目录维护专用登录绑定。SAML 2.0 使用 `saml` 入口及按目录域区分的 ACS 地址。[Slack 与 LINE WORKS 登录](workplace-signin.md) · [SAML 2.0 登录](saml.md)

登录页从已注册且当前组织启用的 `OAuthLogin` 声明生成跳转按钮。默认按 `priority` 从小到大排列，OIDC 为 10，企业账号为 100，其他外部认证默认为 200。`icon` 可选 `identity`、`account` 或 `shield`。客户端专用扩展可通过 `client_markers` 元组声明客户端标识。普通网页入口保留空元组。标识只影响按钮展示，认证仍由服务端处理。管理员可以调整[登录方式](console.md#设置登录方式)。

在 `plugins/authentication/<id>/provider.py` 定义一个具体的 `BaseOAuthProvider` 子类。类上的 `login = OAuthLogin(...)` 声明员工登录所需的字段、授权方式和成员状态检查。工厂用自包含的 `schema.json` 生成表单声明及配置校验。启用后，入口和「应用集成」从声明读取，通用地址为 `/auth?provider=<提供商>&next=serviceCenter`。多域需加 `realm`。`utils/oauth/providers/` 中的原有实现沿用原发现规则。[登录声明](../utils/oauth/login.py) · [OAuth 工厂](../utils/oauth/factory.py)

提供商 ID 请避开 `auto`、`directory`、`local`、`recovery` 和 `unavailable`。`priority` 必须为整数。客户端标识使用非空字符串组成的元组，例如 `('ExampleApp',)`，可包含英文字母、数字、点、下划线和连字符。匹配忽略大小写。请为每个客户端选择独有的标识，避开内置的 `wxwork`、`dingtalk`、`feishu`、`lark`。

只有当前组织启用的扩展才参与登录按钮匹配。注册时系统检查登录选项、回调、字段和配置声明。模块导入失败或声明错误时，系统管理员可在配置中心查看未加载的模块及原因。修正并重新部署后再启用。正在使用的模块若缺失或无法注册，配置校验会失败，请先恢复兼容版本。启用多个平台前还会检查同一组织内的客户端标识冲突。

登录回调使用同步函数。注册时工厂按实际调用方式检查位置参数，不会执行回调。为可选回调提供实现时，也要满足下表的调用方式。

| 回调 | 传入的位置参数 |
|---|---|
| `authorize` | `adapter, home_url, redirect_uri, state, exchange` |
| `exchange` | `adapter, code, redirect_uri, exchange, issuer` |
| `identifier` | `oauth_id, user_info, exchange` |
| `map_username` | `identifier, exchange` |
| `active`、`prepare`、`accepts_exchange`、`validate` | 依次为 `user_info`、`adapter`、`exchange`、`config`，每个回调接收一个参数 |

签名通过后还要用模拟授权检查跳转、回调和账号映射。缺少第五个参数的旧版 `authorize` 需要补上 `exchange`，即使模块暂时用不到它。

### 让配置中心识别应用凭据

标准认证包在 `schema.json` 的 `oauth_providers.<id>` 下声明公开字段和 `writeOnly` 凭据，并在 `uiSchema.fields` 中用完整路径登记需要投影的字段。`provider.credential_targets` 使用相对于插件配置段的公开字段名，包含 `OAuthField(application_id=True)` 声明的全部应用标识。配置中心会为可写凭据生成密码框。旧布局仍可在 Provider 类中用 `config_extension` 和 `ManagedField(..., secret=True)` 声明同样的凭据边界。

下面是旧布局的声明示例。应用密钥和访问令牌属于同一个应用和租户，因此共用 `credential_targets`。

```python
config_extension = ConfigExtension(
    "合作平台",
    realm_fields=(
        ManagedField("app_id", "应用 ID"),
        ManagedField("tenant_id", "租户 ID"),
        ManagedField("app_secret", "应用密钥", secret=True),
        ManagedField("access_token", "访问令牌", secret=True),
    ),
    credential_targets=("app_id", "tenant_id"),
)
```

目标不变时可以单独轮换一个凭据。应用或租户变化时，应同时替换绑定到原目标的凭据。目标路径和顺序参与版本校验，已发布的模块改动这些声明前，请用目标版本运行部署预检。

企业微信、飞书、钉钉和 OIDC 的 `OAuthLogin.required` 继续提供已登记的应用标识。标准包从同目录的 Schema 投影其他配置字段。旧布局可通过 `login.application_credentials("app_secret", targets=("app_id",))` 构建 Python 声明，或保留自己的 `ConfigExtension`。旧声明里的 `OAuthField.validator` 和同步 `validate_managed(baseline, config, prefix)` 可继续校验单个标识及本域配置。按目录域验证现有应用标识和凭据目标，再切换布局。

### 第五家平台接入示例

下面的类属性取自旧布局的模拟平台 `fifth`。可参考其中的回调、状态和部署变量契约。新插件将字段定义放在 `schema.json`，保留 `OAuthLogin` 的业务钩子。[旧布局回归样例](../tests/test_oauth_extensions.py)

```python
login = OAuthLogin(
    label="合成认证平台",
    required=(
        OAuthField("app_id", "应用 ID", "FIFTH_APP_ID", application_id=True),
        OAuthField("tenant", "租户 ID", "FIFTH_TENANT", application_id=True),
        OAuthField("secret", "应用密钥", "FIFTH_SECRET"),
    ),
    authorize=authorize,
    active=lambda user: user.get("state") == "active",
    validate=validate,
)
config_extension = ConfigExtension(
    "合成认证平台",
    realm_fields=(
        ManagedField("app_id", "应用 ID", read_only=True),
        ManagedField("tenant", "租户 ID", read_only=True),
        ManagedField("secret", "替换应用密钥", secret=True),
    ),
    credential_targets=("app_id", "tenant"),
)
```

| 接口 | 用途 |
| --- | --- |
| `provider_name`、`provider_type`、`corp_id`、`app_id`、`agent_id` | 适配器名称、类型和公开的应用标识，`agent_id` 按平台需要提供。 |
| `authorize(adapter, home_url, redirect_uri, state, exchange)` | 使用应用提供的回调和状态生成公开授权参数。普通网页返回 `authorization_url`，钉钉沿用内置 SDK 流程。 |
| `get_user_detail(code, redirect_uri)` | 默认的服务端授权码交换入口。成功返回 `(True, user_id, user_info)`，失败可返回 `(False, None, None)`。 |
| `get_user_id_by_code(code)`、`get_user_detail_by_user_id(user_id)` | 按基类约定实现平台的授权码和用户详情查询。 |
| `active(user_info)` | 根据平台可信成员信息返回布尔值，只有明确有效的成员可继续。 |

有额外协议上下文时，用 `OAuthLogin.prepare`、`exchange` 等挂钩处理。例如，OIDC 在这一流程中保存并核对 PKCE、`nonce` 和发行者。核心核验状态、会话、目录域和应用身份，再把平台身份绑定到本域唯一目录对象。默认用配置的账号映射，映射使用邮箱时同时核对目录对象的完整 `mail`。

应用密钥留在服务端。复用应用令牌时按目录域与客户端配置划分缓存，可使用 `token_cache_namespace`。网络、身份或状态检查失败时，以失败结果结束本次授权。日志只保留请求阶段和脱敏结果。内置 OIDC 实现见 `plugins/authentication/oidc/provider.py`。[认证入口](../apps/password_manager/views.py)

在主配置中定位目标目录域，填写应用标识，在部署环境提供密钥并在 YAML 中引用。使用 `auth.providers` 或域内 `providers` 启用。查看「应用集成」中的回调地址，核对新增入口与其他已启用入口的变化。先在平台登记候选地址，再应用配置和重启。旧版数据库覆盖部署可在草稿预览核对回调，并在「更新凭据」维护可编辑凭据。用两个测试域走完选择入口、回调和进入服务中心，核对相同用户名在各域绑定不同目录对象。停用某一域后，验证该域发起的旧回调会被拒绝，并检查其他域的入口。[回调登记与验收](platform-integration.md#登记可信域名和回调)

## 目录适配器

在 `plugins/directory/<id>/provider.py` 定义一个具体的 `LDAPAdapter` 子类，通过该域的 `ldap.type` 选择。类应公开名称 `label`、支持的绑定方式 `authentication_methods` 和业务 `capabilities`，并接受 `read_only`、`config` 两个构造参数。实现连接、用户绑定、稳定标识、账号状态、准入复核和已声明的操作。对于基类要求实现但本目录不具备的操作，返回明确的不支持错误。按配置决定是否具备某项能力时，由 `supports(operation, config)` 统一判断。[LDAP 基类](../utils/ldap/adapter.py) · [合成目录适配器与回归](../tests/test_directory_extensions.py)

| 实现 | 绑定方式 | 目录业务能力 |
| --- | --- | --- |
| Active Directory | `simple`、`ntlm` | 查询、锁定状态、改密、重置、解锁、目录角色复核。稳定标识来自 `objectGUID`。 |
| OpenLDAP | `simple` | 查询、改密和重置。配置锁定机制后可检查锁定状态、解锁和执行目录角色复核。稳定标识默认来自 `entryUUID`。 |
| 回归样例 `fixture` | `simple` | 声明 `frozenset({"query", "change"})`，支持查询和改密。样例用替身验证按域选择及解锁入口拒绝。 |

在隔离环境同时配置现有目录和新类型，检查向导选项、`doctor`、启动校验，以及员工端和 API 是否只开放所声明的操作。用同名账号验证域和稳定标识的绑定。为目标目录做实际验收时，另需在受控账号上确认 LDAPS 与对应的查询或写入权限。[目录配置与诊断](directory.md) · [内置目录操作回归](../tests/test_directory.py)

## 短信提供商

启用短信验证后，在 `sms.provider` 选择服务商，并配置对应的 `sms.<名称>` 小节。使用自有部署环境运行 Python 应用时，以 `python -m pip install -r requirements.txt` 安装项目要求的依赖。

| 服务商 | 发送配置 |
| --- | --- |
| 阿里云 `aliyun` | 使用已审核的签名和模板，模板以 `code` 接收验证码。[阿里云发送接口](https://help.aliyun.com/zh/sms/developer-reference/api-dysmsapi-2017-05-25-sendsms) |
| 腾讯云 `tencent` | 使用已审核的签名和模板，验证码为模板的首个位置参数。[腾讯云发送接口](https://cloud.tencent.com/document/product/382/55981) |
| 华为云 `huawei` | 使用应用的 HTTPS 接入地址 `api_url` 和 X-WSSE 认证，适配器负责拼接发送路径。[华为云发送接口](https://support.huaweicloud.com/api-msgsms/sms_05_0001.html) |
| Twilio `twilio` | 在 `sms.twilio` 配置账户 SID、API Key 和 Messaging Service SID。[配置 Twilio](recovery.md#使用-twilio-发送短信验证码) |
| AWS `aws`、Azure `azure` | 配置 AWS End User Messaging SMS 的发送身份，或 Azure Communication Services 的资源和发件号码。[AWS 与 Azure 短信](cloud-sms.md) |
| Vonage `vonage`、Infobip `infobip`、Sinch `sinch`、Bird `bird` | 配置目标平台的发送方和应用凭据，按账号和发送地区要求开通相应服务。[海外短信服务](sms-networks.md) |
| HTTP 短信网关 `http` | 配置受信任的 HTTPS 网关及其认证信息。[HTTP 短信网关](http-sms.md) |

Twilio、AWS、Azure、Vonage、Infobip、Sinch、Bird 和 HTTP 短信网关使用 E.164 号码，支持追加验证、独立找回、到期提醒和旧备用号码变更通知。验证码使用当前请求语言，主动通知使用部署通知语言。[通知语言与应用时区](notifications.md#通知语言与应用时区)

短信插件使用清单和目录所声明的 ID。例如 `fixture_sms` 的适配器声明 `provider_type = "fixture_sms"`，配置填写 `sms.provider: fixture_sms`。旧布局使用文件名前缀。工厂注册时核对字符串声明，沿用 `@property` 的适配器会在创建实例时核对返回值，标识不一致时停止发送。

构造函数、配置校验、验证码发送和到期提醒都使用同步接口。工厂会拒绝异步方法。接入前先用测试替身验证各项已声明的用途，再在安装向导或配置中心选择服务商。[短信适配器测试](../tests/test_sms_extensions.py)

短信模块标识不能使用 `provider`、`enabled`、`code`、`mobile_mapping` 或 `rate_limiting`。这些名称在 `sms` 下已有用途。若模块重名、导入失败或字段声明无效，系统会跳过该模块，配置中心会显示名称和排查提示。修正模块文件名、标识及对应配置后重新部署，确认模块可选，再启用相应用途。若运行配置已引用无法加载的模块，请先恢复兼容版本并重新预检。

在 `plugins/sms/<id>/provider.py` 实现一个具体的 `BaseSMSProvider` 子类。插件的字段和能力来自 `schema.json`，能力须与 `manifest.json` 一致。`sms.provider` 选择已注册且支持相应用途的适配器。未迁移的旧布局可继续使用 Python `config_extension`。[短信基类](../utils/sms/base_provider.py) · [短信工厂](../utils/sms/factory.py) · [生产配置校验](../utils/config/django_runtime.py)

| 能力 | 实现要求 |
| --- | --- |
| `verification` | 支持外部授权流程追加的短信验证，实现 `send_verification_code(mobile, code)`。可用 `verification_template_field` 声明验证码模板相对键。 |
| `recovery` | 独立账号找回验证码，同样调用 `send_verification_code(mobile, code)`，须单独声明 `recovery`。 |
| `expiry` | 实现 `send_expiry_notice(mobile, *, template_id, expires_at)`。使用调用方提供的提醒模板。若构造函数默认要求验证码模板，提供 `require_verification_template=False` 以支持独立提醒。 |
| `contact_notice` | 备用联系方式变更通知。使用 `builtin_notice_templates` 时实现 `send_contact_notice(mobile, *, template_id, operation)`。使用服务商模板时，令 `send_verification_code` 接受调用方提供的 `template_id`。独立构造同样要允许省略验证码模板。 |

在 `validate(config, section_path, *, capability=None)` 检查当前用途中必须配置的字段，通用配置校验使用 `None`。用 `validate_config` 检查实例配置，并实现 `query_send_status`。服务商按声明及对应方法的调用签名进入可用清单。安装向导可用 `SMSConfigExtension` 的 `setup_fields` 和 `optional_setup_fields` 指定独立找回的部署参数。向导使用 `SSPP_SMS_<提供商>_<字段>` 环境变量，连字符及字段路径中的点转换为下划线。公开的整数、布尔字段会写入对应的 YAML 值。文本、凭据和未声明类型的部署参数保留环境变量引用。嵌套映射或列表请通过 YAML 维护，声明 `setup_fields` 时只列出向导需要的标量字段。[安装向导](setup.md)

通过 `utils.config.sms_provider_contracts.sms_provider_values(config, name, capability=...)` 读取标准插件的设置。带用途调用会一并校验跨字段规则及该用途要求的验证码模板。需要按通用契约主动校验时，可调用 `validate_sms_provider(config, provider_name=name)`，此时要求通用字段及业务规则。应用启动时按配置实际启用的用途校验。

下面是旧布局 `fixture_sms` 的测试声明。`gateway` 由部署 YAML 提供，`token` 是绑定到该目标的托管凭据，验证码和到期提醒使用独立模板。[完整适配器与回归](../tests/test_sms_extensions.py)

```python
config_extension = ConfigExtension(
    "Fixture SMS",
    fields=(ManagedField("token", "Token", secret=True), ManagedField("otp_template", "OTP template")),
    credential_targets=("gateway",),
    validate=_validate,
    capabilities=frozenset({"verification", "recovery", "expiry"}),
    verification_template_field="otp_template",
)
```

在隔离环境为每项声明的用途单独构造适配器，用本地替身核对模板、参数及明确失败和结果未知的返回。可用 `SMSFactory.validate_provider_config("fixture_sms", capability="expiry")` 单独检查到期能力。检查已选服务商时，省略 `capability` 会检查配置已启用的用途。为只启用到期的配置省略验证码模板，核对预检、试发和实际投递路径。选用没有声明相应用途的适配器时应在启用前报错。需要检查本项目回归时，在项目根目录运行 `python -B -m tests.offline`。[到期短信的运营验收](notifications.md#到期与过期短信)

仅在 `APP_ENV=dev` 下，已注册且从未声明 `config_extension` 的旧适配器可通过部署 YAML 中的 `sms.provider` 继续用于原有的短信追加验证。生产环境、独立找回、到期提醒和配置中心按正式声明及相应能力校验。适配器已有声明时，即使在开发环境，原有短信追加验证也要求声明 `verification`。

发送接口成功表示服务商接受了请求，实际送达以服务商回执为准。到期发送用 `sent` 表示已受理，`failed` 表示明确未受理，发送超时且无法确认受理时返回 `unknown`。日志和异常信息避免包含验证码、完整号码和服务商密钥。

## 独立办公消息

以下内置渠道用于发送账号操作通知和密码到期提醒。分别配置各自的应用凭据和专用目录收件属性，在启用前用目标组织的受控账号验证投递。[Teams、Slack、Google Chat 与 Lark](global-channels.md) · [LINE WORKS、Mattermost、Webex 与 WhatsApp](regional-messaging.md)

| 渠道 | 配置节 |
| --- | --- |
| Microsoft Teams、Slack | `notifications.office.teams`、`notifications.office.slack` |
| Google Chat、Lark 国际版 | `notifications.office.googlechat`、`notifications.office.larksuite` |
| LINE WORKS、Mattermost、Webex、WhatsApp | `notifications.office.lineworks`、`notifications.office.mattermost`、`notifications.office.webex`、`notifications.office.whatsapp` |

在 `plugins/notifications/<id>/provider.py` 定义一个具体的 `OfficeMessageAdapter` 子类。`schema.json` 定义收件属性和凭据字段，清单声明支持的 `operation`、`expiry` 或 `approval`。独立凭据通过界面字段的 `credential_targets` 绑定同段内公开的应用或租户标识。类上的 `message_extension` 可声明收件人格式和业务校验。现有 `apps/password_manager/office_message_providers/` 布局继续支持原 `ManagedField` 和 `scope_fields` 声明。[通知插件接口](plugins.md#适配器与配置入口)

只要保留了原部署凭据，就不能单独更改或删除凭据所绑定的目标。托管草稿与部署变更文件都按 `scope_fields` 核对目标。更换应用或租户时，请在同一份托管草稿中更新可编辑的目标及其凭据，或由部署人员在完整配置中一起更新并预检。

应用重启后，在配置中心的通知分类下查找「办公消息 · 渠道名称 (渠道 ID)」。各渠道单独成组，多目录部署还要核对所属目录域。字段路径使用 `notifications.office.<渠道 ID>`，修改显示名称不会改变配置路径。新增渠道无需修改菜单模板。

以下声明取自渠道 `fixture_message`，只启用到期提醒。回归样例用目录和投递替身核对按域配置、脱敏预演、MFA 试发，以及仅用于认证的 OIDC 不会成为消息渠道。[独立消息回归](../tests/test_control_notices.py)

```python
message_extension = OfficeMessageExtension(
    label="合成办公消息",
    capabilities=frozenset({"expiry"}),
    recipient_pattern=re.compile(r"office-[0-9]+"),
    credential_fields=(
        ManagedField("app_id", "应用标识"),
        ManagedField("token", "令牌", secret=True),
    ),
    scope_fields=("app_id",),
)
```

`deliver(self, recipient, message)` 从 `self.credentials` 读取当前域的投递凭据。返回 `(outcome, code)`，结果可以是 `accepted`、`delivered`、`failed` 或 `unknown`。成功时可用空字符串作为原因码，失败时使用投递记录支持的固定代码，省略服务商返回的原始响应。请求是否已受理无法核实时使用 `unknown`，避免进入自动回退路径。[消息接口](../apps/password_manager/office_notifications.py) · [投递结果代码](../apps/control/notice_delivery.py)

在本域配置 `notifications.office.<渠道 ID>.recipient_attribute` 和声明的凭据字段，在顶层开启相应用途。可在 `notifications.expiry.channel_priority` 为到期渠道设置顺序。先预演核对候选账号及渠道，再用登记的受控账号验证发送。清空收件属性可停用该自定义渠道。移除适配器前，清理优先列表、试发账号名单、托管覆盖和部署 YAML 中引用该 ID 的条目，再用目标版本预检。已启用办公消息的部署保留未安装渠道的非空收件属性时，配置会报「未安装该办公消息渠道」。[通知配置与验收](notifications.md#独立办公消息渠道)
