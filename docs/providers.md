# 扩展配置、认证、目录与消息渠道

> 启用 [原文件模式](file-config.md) 时，直接编辑 config.yaml，凭据与其他字段一起填写。下文涉及独立凭据、草稿、发布和数据库版本的操作仅用于旧模式。

扩展随受信源码和部署镜像交付，由应用在启动时发现。先在隔离环境确认声明和业务能力，再由管理员配置、启用和发布。已有平台可直接按接入手册配置。[接入办公平台](platform-integration.md) · [OIDC 接入](oidc.md) · [短信配置模板](../conf/config.yaml.example)

| 扩展类型 | 启用入口 | 现有配置的兼容行为 |
| --- | --- | --- |
| 普通配置模块 | 部署 YAML 和配置中心的全站或按域字段，由各模块的业务代码使用 | 已有 `CONFIG_EXTENSION` 可继续使用，`MODULE_METADATA` 可选。 |
| OAuth | `auth.providers` 或域内 `providers`，允许员工从该域认证 | 旧式 `auth.provider` 及四个内置专用入口继续支持。新增入口时核对回调变化。 |
| LDAP | 对应目录域的 `ldap.type`，按能力开放目录操作 | `ad` 和 `openldap` 保留原类型和配置路径。 |
| 短信 | `sms.provider` 选择适配器，各业务按用途校验 | 阿里云、腾讯云、华为云声明四项短信能力。开发环境中旧适配器的原有验证码兼容条件见下文。 |
| 独立办公消息 | 顶层用途开关及各域的渠道收件属性 | 企业微信、钉钉、飞书沿用原有消息配置，仍可复用同域的应用凭据。 |

## 接入一个新厂商

先确定要接入的用途。同一家厂商的员工登录和消息发送可以分别实现、分别启用。新登录模块不会自动获得管理台权限。应用只加载部署包中的代码，配置中心不能上传或执行 Python 文件。

| 用途 | 代码位置 | 工厂或发现入口 | 配置声明 |
| --- | --- | --- | --- |
| 短信 | `utils/sms/providers/<id>_provider.py` | `SMSFactory` | `config_extension` 及支持的短信用途 |
| 企业应用登录 | `utils/oauth/providers/<id>_provider.py` | `OAuthFactory` | `login` 和 `config_extension` |
| 办公消息 | `apps/password_manager/office_message_providers/<id>_provider.py` | `office_message_adapters()` | `message_extension` |
| 通用配置 | `utils/config/modules/<id>.py` | `module_extensions()` | `CONFIG_EXTENSION` |

1. 选一个稳定的 ID，如 `example_sms`。以小写字母开头，建议只用小写字母、数字和下划线。一个厂商文件只定义一个具体适配器类。名称用于展示，ID 用于配置路径、工厂查找和历史版本，发布后请保持不变。
2. 在适配器旁声明字段和能力。按下文示例标记凭据及其绑定目标。复杂列表或嵌套映射可用 `kind='json'` 并提供 Python 校验函数，在后台仍按原生 YAML 编辑。沿用已有字段声明即可，无需单独的 JSON Schema 或专用页面。
3. 将模块和依赖打入镜像。重启后在「添加配置段」中选中模块，检查示例并补入缺少的字段。原文件模式会给凭据字段补空值，请填写实际凭据或环境变量引用。示例只包含已声明的字段，主文件仍可直接编辑。
4. 在隔离环境用模拟接口验证成功和失败分支。核对登录回调和用户映射、短信用途或办公消息的收件属性。预览差异，保存并应用，重启后再验证实际入口。

### 为模块提供可选的 YAML 示例

可在适配器源码旁放置同名的 `.yaml.example` 文件。例如 `example_provider.py` 对应 `example_provider.yaml.example`，普通配置模块 `example.py` 对应 `example.yaml.example`。示例按单目录的完整键路径编写，管理台会补上当前目录域前缀。只写公开字段，使用虚构数据。

```yaml
sms:
  example:
    template_id: 'demo-001'  # 已审核的验证码模板 ID，数字标识也要加引号。
```

示例文件和模块一起打包。页面优先读取模块示例，找不到可用配置段时根据公开字段声明生成示例。示例文件只为编辑器提供写法，启动时不会扫描或合并它们。示例不会启用服务，也不会把字段加入已发布配置。

简单字段在行尾写一句说明。复杂字段的说明放在键的正上方，与键使用相同缩进，选项每行一项。注释段内需要空行时使用单独的 `#`，说明和键之间不要留空行。数字说明单位和有效范围，枚举列出可选标识，列表给出一个有效示例及空列表的含义。涉及时间时写清格式和时区，开关写明依赖。只有省略该项时实际采用的值才能称为默认值。敏感字段通过模块声明标记，示例文件和帮助文字中均不要写真实凭据。

新增内置字段时同步更新 \`conf/config.yaml.example\` 的字段说明。模块的 \`choices\` 可列出动态选项。无论是否提供示例，都应由模块校验实际参数。测试时核对插入结果能通过 YAML 解析，连续补入两次不会重复添加，也不会覆盖已有值和注释。

### 回调与校验

配置校验、登录回调、短信发送和办公消息发送都在同步流程中执行。请用普通函数直接返回接口要求的结果。声明为 `async def` 或使用 `yield` 的回调不能用于这些同步接口。可在[同步回调测试](../tests/test_sync_extensions.py)中查看注册校验示例。

短信服务商候选与部署变更文件的 `sms.provider` 校验都读取已注册的可用声明。办公消息模块若无法导入、接口不匹配或声明无效，配置中心会显示模块 ID 和原因。需要在受限部署变更文件中出现的公开字段，可显式声明 `deployment_editable=True`，还须符合部署编辑器支持的类型和值限制。标记为秘密的字段始终不会输出明文。

[扩展发现测试](../tests/test_config_extensions.py) · [短信业务测试](../tests/test_sms_extensions.py) · [登录回调测试](../tests/test_oauth_extensions.py) · [办公消息测试](../tests/test_control_notices.py)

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

登录页从已注册且当前组织启用的 `OAuthLogin` 声明生成跳转按钮。默认按 `priority` 从小到大排列，OIDC 为 10，企业账号为 100，其他外部认证默认为 200。`icon` 可选 `identity`、`account` 或 `shield`。客户端专用扩展可通过 `client_markers` 元组声明客户端标识。普通网页入口保留空元组。标识只影响按钮展示，认证仍由服务端处理。管理员可以调整[登录方式](console.md#设置登录方式)。

在 `utils/oauth/providers/` 下新增 `<提供商>_provider.py`，在模块内定义一个具体的 `BaseOAuthProvider` 子类。工厂用文件名前缀注册 ID。类上的 `login = OAuthLogin(...)` 声明员工登录所需的字段、授权方式和成员状态检查。类上的 `config_extension` 声明配置中心的字段。启用后，入口和「应用集成」从声明读取，通用地址为 `/auth?provider=<提供商>&next=serviceCenter`。多域需加 `realm`。[登录声明](../utils/oauth/login.py) · [OAuth 工厂](../utils/oauth/factory.py)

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

在 Provider 类中用 `config_extension` 声明公开参数和凭据。需要更新的密钥、令牌各声明一个 `ManagedField(..., secret=True)`。配置中心会为每个可写凭据生成一个密码框。只有部署 YAML 新增了字段，模块没有声明时，页面不会自动识别该字段。

同一声明中的凭据共用 `credential_targets`。例如应用密钥和访问令牌都属于同一个应用和租户，可以这样写。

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

目标不变时可以单独轮换一个凭据。应用或租户变化时，应同时替换绑定到原目标的凭据。目标路径和顺序参与版本校验，已发布的模块改动这些声明前，请用目标版本运行部署预检。短信适配器使用同样的声明方式，字段放在 `fields` 中，示例见下文。

企业微信、飞书、钉钉和 OIDC 根据 `OAuthLogin.required` 生成应用标识字段。每个目录域都可独立配置，部署文件中无需预先添加平台配置段。新增平台可以在类中声明 `config_extension = login.application_credentials("app_secret", targets=("app_id",))`。多个凭据按顺序传入字段名，`targets` 必须包含所有标为 `application_id=True` 的字段。可用 `fields=(ManagedField("tenant_key", "租户标识", default=""),)` 增加公开字段。用 `OAuthField.validator` 校验单个标识，用同步函数 `validate_managed(baseline, config, prefix)` 检查本域的平台配置和映射关系。需要完全自定义字段时可直接使用上面的 `ConfigExtension`。两种写法选一种即可。

### 第五家平台接入示例

下面的类属性取自模拟第五家平台 `fifth`。示例用应用 ID 和租户标识绑定本次回调与凭据目标。字段上的 `environment` 供安装向导和部署环境引用。[第五家平台的完整回归样例](../tests/test_oauth_extensions.py)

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

应用密钥留在服务端。复用应用令牌时按目录域与客户端配置划分缓存，可使用 `token_cache_namespace`。网络、身份或状态检查失败时，以失败结果结束本次授权。日志只保留请求阶段和脱敏结果。[认证入口](../apps/password_manager/views.py) · [OIDC 提供商](../utils/oauth/providers/oidc_provider.py)

在主配置中定位目标目录域，填写应用标识，在「更新凭据」填写密钥，使用 `auth.providers` 或域内 `providers` 启用。打开「应用集成」和配置草稿预览，核对新增入口与其他已启用入口的回调变化。先在平台登记候选地址，再发布重启。用两个测试域走完选择入口、回调和进入服务中心，核对相同用户名在各域绑定不同目录对象。停用某一域后，从该域发起的旧回调也应被拒绝。记录其他域和原有入口是否仍可用。[回调登记与验收](platform-integration.md#登记可信域名和回调)

## 目录适配器

在 `utils/ldap/adapters/<目录类型>_adapter.py` 定义一个具体的 `LDAPAdapter` 子类，通过该域的 `ldap.type` 选择。类应公开名称 `label`、支持的绑定方式 `authentication_methods` 和业务 `capabilities`，并接受 `read_only`、`config` 两个构造参数。实现连接、用户绑定、稳定标识、账号状态、准入复核和已声明的操作。对于基类要求实现但本目录不具备的操作，返回明确的不支持错误。按配置决定是否具备某项能力时，由 `supports(operation, config)` 统一判断。[LDAP 基类](../utils/ldap/adapter.py) · [合成目录适配器与回归](../tests/test_directory_extensions.py)

| 实现 | 绑定方式 | 目录业务能力 |
| --- | --- | --- |
| Active Directory | `simple`、`ntlm` | 查询、锁定状态、改密、重置、解锁、目录角色复核。稳定标识来自 `objectGUID`。 |
| OpenLDAP | `simple` | 查询、改密和重置。配置锁定机制后可检查锁定状态、解锁和执行目录角色复核。稳定标识默认来自 `entryUUID`。 |
| 回归样例 `fixture` | `simple` | 声明 `frozenset({"query", "change"})`，支持查询和改密。样例用替身验证按域选择及解锁入口拒绝。 |

在隔离环境同时配置现有目录和新类型，检查向导选项、`doctor`、启动校验，以及员工端和 API 是否只开放所声明的操作。用同名账号验证域和稳定标识的绑定。为目标目录做实际验收时，另需在受控账号上确认 LDAPS 与对应的查询或写入权限。[目录配置与诊断](directory.md) · [内置目录操作回归](../tests/test_directory.py)

## 短信提供商

启用短信验证后，在 `sms.provider` 选择服务商，并配置对应的 `sms.<名称>` 小节。使用自有部署环境运行 Python 应用时，以 `python -m pip install -r requirements.txt` 安装项目要求的依赖。

| 服务商 | 签名和模板 |
| --- | --- |
| 阿里云 `aliyun` | 使用已审核的签名和模板，模板以 `code` 接收验证码。[阿里云发送接口](https://help.aliyun.com/zh/sms/developer-reference/api-dysmsapi-2017-05-25-sendsms) |
| 腾讯云 `tencent` | 使用已审核的签名和模板，验证码为模板的首个位置参数。[腾讯云发送接口](https://cloud.tencent.com/document/product/382/55981) |
| 华为云 `huawei` | 使用应用的 HTTPS 接入地址 `api_url` 和 X-WSSE 认证，适配器负责拼接发送路径。[华为云发送接口](https://support.huaweicloud.com/api-msgsms/sms_05_0001.html) |

文件名前缀是短信工厂的注册 ID。例如 `fixture_sms_provider.py` 的适配器应声明 `provider_type = "fixture_sms"`，配置中填写 `sms.provider: fixture_sms`。复制已有适配器时请一并更新这三个位置。工厂注册时核对字符串声明。沿用 `@property` 的适配器会在创建实例时核对返回值，标识不一致时停止发送。

构造函数、配置校验、验证码发送和到期提醒都使用同步接口。工厂会拒绝异步方法。接入前先用测试替身验证各项已声明的用途，再在安装向导或配置中心选择服务商。[短信适配器测试](../tests/test_sms_extensions.py)

短信模块标识不能使用 `provider`、`enabled`、`code`、`mobile_mapping` 或 `rate_limiting`。这些名称在 `sms` 下已有用途。若模块重名、导入失败或字段声明无效，系统会跳过该模块，配置中心会显示名称和排查提示。修正模块文件名、标识及对应配置后重新部署，确认模块可选，再启用相应用途。若运行配置已引用无法加载的模块，请先恢复兼容版本并重新预检。

新增适配器时，在 `utils/sms/providers/` 下加入 `<名称>_provider.py` 并在模块内实现一个具体的 `BaseSMSProvider` 子类。工厂使用模块名前缀注册类型。在适配器类声明 `config_extension`，描述 `sms.<名称>` 下的字段。用 `capabilities=frozenset({...})` 明确该适配器支持的用途。配置 `sms.provider` 选择已注册且支持相应用途的适配器。[短信基类](../utils/sms/base_provider.py) · [短信工厂](../utils/sms/factory.py) · [生产配置校验](../utils/config/django_runtime.py)

| 能力 | 实现要求 |
| --- | --- |
| `verification` | 支持外部授权流程追加的短信验证，实现 `send_verification_code(mobile, code)`。可用 `verification_template_field` 声明验证码模板相对键。 |
| `recovery` | 独立账号找回验证码，同样调用 `send_verification_code(mobile, code)`，须单独声明 `recovery`。 |
| `expiry` | 实现 `send_expiry_notice(mobile, *, template_id, expires_at)`。使用调用方提供的提醒模板。若构造函数默认要求验证码模板，提供 `require_verification_template=False` 以支持独立提醒。 |
| `contact_notice` | 备用联系方式变更通知。让 `send_verification_code` 接受调用方提供的 `template_id`，按对应模板发送。独立构造同样要允许省略验证码模板。 |

在 `validate(config, section_path, *, capability=None)` 检查当前用途中必须配置的字段，通用配置校验使用 `None`。用 `validate_config` 检查实例配置，并实现 `query_send_status`。服务商按声明及对应方法的调用签名进入可用清单。安装向导可用 `SMSConfigExtension` 的 `setup_fields` 和 `optional_setup_fields` 指定独立找回的部署参数。向导使用 `SSPP_SMS_<提供商>_<字段>` 环境变量，连字符及字段路径中的点转换为下划线。公开的整数、布尔字段会写入对应的 YAML 值。文本、凭据和未声明类型的部署参数保留环境变量引用。嵌套映射或列表请通过 YAML 维护，声明 `setup_fields` 时只列出向导需要的标量字段。[安装向导](setup.md)

下面的声明摘自通过替身发送的 `fixture_sms` 适配器。示例中 `gateway` 由部署 YAML 提供，`token` 是绑定到该目标的托管凭据，验证码和到期提醒使用独立模板。[完整适配器与回归](../tests/test_sms_extensions.py)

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

在 `apps/password_manager/office_message_providers/<渠道 ID>_provider.py` 定义一个具体的 `OfficeMessageAdapter` 子类。类上的 `message_extension` 声明名称、`operation` 和 `expiry` 能力、收件人格式以及凭据字段。以 `scope_fields` 中的应用或租户标识绑定秘密凭据和投递对象，填写非秘密字段的名称。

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
