# Configuration extensions, authentication, directories, and messaging

[简体中文](../providers.md) · **English** · [Documentation](README.md)

Extensions ship with trusted source code and deployment images. The application discovers them at startup. Verify their declarations and capabilities in an isolated environment before configuring and enabling them in the deployment YAML. Configuration Center generates forms from field declarations and can open the full file in the YAML editor. The procedures for drafts, publishing, and database versions apply to deployments that retain legacy database overrides. [Native file mode](file-config.md) · [Office platform integration](platform-integration.md) · [OIDC integration](oidc.md) · [SMS configuration template](../../conf/config.en.yaml.example)

| Extension type | Where to enable it | Compatibility with existing configurations |
| --- | --- | --- |
| General configuration module | Deployment YAML and site-wide or per-realm fields in Configuration Center. Each module's application code uses its own fields. | Existing `CONFIG_EXTENSION` declarations still work. `MODULE_METADATA` is optional. |
| OAuth | `auth.providers` or per-realm `providers` allows employees to authenticate in that realm. | The legacy `auth.provider` and the four built-in dedicated entry points remain supported. Check for callback changes when adding an entry point. |
| LDAP | `ldap.type` in the directory realm selects an adapter and exposes operations based on its capabilities. | `ad` and `openldap` retain their original types and configuration paths. |
| SMS | `sms.provider` selects an adapter. Each feature validates the capabilities it needs. | The Chinese providers use provider-side templates. The built-in E.164 adapters use application messages. See [SMS providers](#sms-providers) for development compatibility with legacy adapters. |
| Standalone office messaging | Top-level settings enable each use, and per-realm settings specify the recipient attribute for each channel. | WeCom, DingTalk, and Feishu can reuse application credentials from the same realm. The other built-in channels use their own credentials. See [Standalone office messaging](#standalone-office-messaging). |

## Integrate a new vendor

Start by deciding which capabilities to support. You can implement and enable employee sign-in and message delivery from the same vendor independently. Ship new adapters with the application as plugins and configure them in `config.yaml`. Platform policy governs employee sign-in and management console permissions separately. [Plugin layout, manifests, and installation](plugins.md)

| Purpose | Code location | Factory or discovery entry point | Configuration declaration |
| --- | --- | --- | --- |
| SMS | `plugins/sms/<id>/` | `SMSFactory` | `schema.json` and adapter capabilities |
| Enterprise application sign-in | `plugins/authentication/<id>/` | `OAuthFactory` | `login` and `schema.json` |
| Office messaging | `plugins/notifications/<id>/` | `office_message_adapters()` | `schema.json` and delivery interface |
| General configuration | `utils/config/modules/<id>.py` | `module_extensions()` | `CONFIG_EXTENSION` |

1. Choose a stable ID such as `example_sms`. Put `manifest.json` in `plugins/<kind>/<id>/` and define one concrete adapter class in `provider.py`. You can change the display name. Keep the registration ID and configuration paths stable. Existing adapters continue to load from their supported layouts.
2. Declare the fields and capabilities alongside the adapter. Follow the examples below to mark credentials and their targets. Existing `ManagedField` declarations provide data constraints and form metadata. Use `kind='json'` and a Python validator for complex lists or nested mappings. Maintain those values as YAML.
3. Build the module and dependencies into the image. After restarting, check its form group and the YAML editor's **Add Configuration Section** (添加配置段). Set the required values, then supply credentials through the deployment environment and reference them in YAML.
4. Use mock interfaces in an isolated environment to check both successful and failed requests. Verify the login callback and user mapping, SMS capabilities, or office messaging recipient attributes. Preview the diff, save and apply the configuration, and check the live entry points after restarting.

### Field declarations and JSON Schema

Configuration Center builds fields from the plugin's `schema.json` and the configuration interface supported by its kind. Put data types and constraints in `dataSchema` and labels, help, controls, and groups in `uiSchema.fields`. Existing Python configuration extensions can keep their `ManagedField` declarations and validators. Bind credentials to public targets with `credential_targets` or `scope_fields`, depending on the plugin kind. Supply secret values through the restricted deployment environment. Keep Python validators for cross-field conditions and business rules.

The built-in JSON declarations contain an `id`, a Draft 7 `dataSchema`, and a `uiSchema`. Model the YAML object structure in the data schema and address presentation metadata by full path, such as `uiSchema.fields["branding.name"]`. JSON Schema checks structure. The application still runs registered validators. After updating a built-in declaration, run `python -B -m tests.lab.export_schema` from the repository root to regenerate the bundled IDE schema. Run again with `--check` to verify the result. [Edit YAML in an IDE](file-config.md#edit-yaml-in-an-ide)

Platform configuration declarations live under `conf/schemas/`. Its `manifest.json` registers categories and platform modules. Categories have stable IDs, order, icons, and translation keys. A platform module's `schema` entry points to one or more declaration files. Plugin fields ship in the plugin's own `schema.json`. Choose an existing category that fits the module's purpose. YAML paths are independent of menu labels and module file locations. [Plugin field declarations](plugins.md#fields-examples-and-translations)

### Register an SMS provider from JSON Schema

Add the `example` plugin under `plugins/sms/example/`. Ship the whole directory in a trusted application build so the factory reads its declaration after restart. [Plugin manifests](plugins.md#layout-and-manifest)

```text
plugins/sms/example/
  manifest.json
  provider.py
  schema.json
  locales/
    zh-hans.json
    en.json
```

1. Implement a `NetworkSMSProvider` subclass in `provider.py`. Set its display name with `provider_name` and its `provider_type` to `example`. Set `id` to `sms.example` in `schema.json`.
2. Use a self-contained Draft 7 `dataSchema` for the nested `sms.example` mapping. Give it a `title`, `properties`, and `required`, and write rules inline. Mark credentials `writeOnly: true` and omit `default`. In `uiSchema.fields`, use full paths such as `sms.example.<field>` to set `label` and `kind`. Set the top-level `provider.capabilities` to match the manifest. If the provider uses credentials, list the public binding targets in `credential_targets` using paths relative to `sms.example`. Set `e164_numbers`, `builtin_notice_templates`, and `verification_template_field` as applicable. To collect supported deployment settings in the wizard, declare `setup_fields` or `optional_setup_fields`.
3. The factory builds `config_extension` from the sibling `schema.json`. Use the adapter's `field_validators` or `validate_values(path, values, *, capability=None)` for business rules. Implement `NetworkSMSProvider._submit(number, text, values, *, authentication)` to return the message ID on acceptance. Use `utils.sms.providers._network.RequestFailure` with `"failed"` for confirmed rejection or `"unknown"` when acceptance is uncertain.
4. Run `python -B manage.py check_plugins --kind sms --id example` from the repository root and fix any reported issues. Restart and check the form, preflight, and delivery path. The deployment file can leave credentials empty while the provider is inactive. When you enable a capability, its required values must pass validation. Use a test double to check acceptance, rejection, and unknown outcomes. See `plugins/sms/twilio/` for a built-in implementation and `tests/fixtures/plugins/sms/sequoia_relay/` for a synthetic example. [Check a plugin package](plugins.md#check-a-plugin-package)

An existing `example_provider.py` can still load a sibling `example_provider.schema.json` with `Path(__file__).with_suffix(".schema.json")`. In that layout, store translations in `example_provider.locales/`. Without language files, the application uses the declaration's text. [Configuration field and plugin translations](internationalization.md#maintain-configuration-field-and-plugin-translations)

### Provide an optional YAML example for a module

To provide an example with a plugin, use `config.yaml.example` in the plugin's directory. The source checkout and Linux installation package include examples. With the older layout, `example_provider.py` uses `example_provider.yaml.example` and a general configuration module `example.py` uses `example.yaml.example`. Write examples using the full key path for a single-directory deployment. Use fictional data and include only public fields.

```yaml
sms:
  example:
    template_id: 'demo-001'  # Approved verification code template ID. Quote numeric IDs as well.
```

Configuration Center can read module examples available on the application's filesystem and add the current directory realm prefix. If the example is unavailable in the application image, the editor generates a section from public field declarations. Operators can also read the examples in the installation package and copy the settings they need to `config.yaml`.

Write one brief inline comment for a simple field. For a complex field, put the comments immediately above the key at the same indentation, with one option per line. Use a line containing only `#` when you need a blank line inside the comment block. Keep the final comment adjacent to the key. Give units and valid ranges for numbers, enumerate allowed identifiers, and show a valid list alongside the meaning of an empty list. Specify time formats and time zones, and give the prerequisites for switches. Use “default” only for the value the application actually uses when the field is omitted. Mark sensitive fields in the module declaration and keep real credentials out of examples and help text.

When adding or changing a built-in field, update the comments in `conf/config.en.yaml.example` and `conf/config.yaml.example` together. Keep the YAML keys and values identical. A module can use `choices` to list dynamic options. The module should validate actual values even when it supplies an example. Test that inserted sections parse as YAML and that inserting twice preserves existing values and comments without duplicating fields.

### Callbacks and validation

Configuration validation, login callbacks, SMS delivery, and office messaging run synchronously. Use ordinary functions that directly return the results required by the interface. These interfaces reject `async def` and callbacks that use `yield`. The [synchronous callback tests](../../tests/test_sync_extensions.py) show examples of registration checks.

The SMS provider list and the `sms.provider` check for deployment change files both use available registered declarations. If a plugin has an import, interface, or declaration issue, check its ID and diagnosis in Plugin management and run `check_plugins` to locate the problem. To expose a public field in the restricted deployment change file, declare `deployment_editable=True`. The field must meet the deployment editor's type and value constraints. Configuration tools redact fields marked as secrets. [Plugin status and configuration links](console.md#plugin-status-and-configuration-links)

[Extension discovery tests](../../tests/test_config_extensions.py) · [SMS capability tests](../../tests/test_sms_extensions.py) · [Login callback tests](../../tests/test_oauth_extensions.py) · [Office messaging tests](../../tests/test_control_notices.py)

### Migrate an existing adapter

1. Record the provider ID, configuration paths, dependencies, credential targets, and where each realm selects it. Carry forward callback URLs, deployment variable names, and existing YAML types. Plan a compatible release when changing an ID or field type.
2. Move the adapter to `plugins/<kind>/<id>/provider.py` and add `manifest.json`. Move types, allowed values, defaults, credential markers, and presentation metadata into `schema.json`. Use the validation interface for the plugin kind to keep existing business rules. SMS packages take their fields from the schema. Existing adapters in the old layout can still use their `config_extension`.
3. In isolation, check the manifest and schema, then run preflight with the existing YAML and environment variable names. Use test doubles to cover valid and invalid configurations, credential target changes, compatibility with existing settings, and isolation between realms.
4. Back up the application version, configuration, and deployment environment before switching. Restart the relevant processes after updating the plugin and check Plugin management. If verification fails, restore the application and configuration together. [Upgrade and rollback](upgrade.md)

## Configuration extension modules

Put general configuration modules in `utils/config/modules/`. The file or package name is the stable ID. Configuration Center uses `CONFIG_EXTENSION` to generate site-wide and per-realm fields and optional `MODULE_METADATA` to record the declaration version, dependencies, and conflicting modules. Application code reads these fields from the effective configuration and decides how to use them.

For example, declare the following in `utils/config/modules/example_tools.py`.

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

`fields` uses keys relative to `extensions.<module ID>`. In a single-realm deployment, write `realm_fields` values there too. In a multi-realm deployment, use `realms.<realm>.extensions.<module ID>` for each realm. Call `get_config().get_extension("example_tools", "timeout", realm="east")` to read the effective value for a specific realm. Omit `realm` to use the current realm. If the field is omitted from the configuration, the call returns the declared default of `5`. In a multi-realm deployment, the value is resolved separately for each realm.

Set field types, ranges, and defaults in `ManagedField`. Explicit defaults must pass type, range, and custom validation. `None` means no default is declared. Forms and managed YAML use the same rules for text. Set `preserve_whitespace=True` to keep leading and trailing whitespace. Multiline fields still normalize CRLF to LF. To validate multiple fields together, pass `validate(config, section_path, *, capability=None)` to `ConfigExtension` and raise `ConfigurationError` with the full field path. Imports and static validation only load declarations and read configuration. Create application clients at runtime as needed. Use field paths in error messages and keep actual values out of them.

Declare sensitive fields as text with `secret=True`. For editable credentials, list the relative keys of the associated non-secret targets in `credential_targets`, for example `("endpoint", "client_id")`. Enter credentials in the dedicated password fields in Configuration Center. Managed YAML omits these values. When changing a target, provide credentials for the new target.

Set `MODULE_METADATA.requires` and `conflicts` to tuples of module IDs. Check extension status for missing dependencies, dependency cycles, and conflicting modules within the configuration scope. Import or declaration errors for unreferenced modules appear as warnings. Missing or broken modules referenced by the configuration prevent validation. Older modules can keep their original `CONFIG_EXTENSION`, with undeclared versions shown as blank. Modules that declare `validate` without managed fields can use it to validate deployment-only configuration. [Module discovery and scope tests](../../tests/test_module_registry.py) · [Field and credential tests](../../tests/test_config_extensions.py)

To give an extension multiple menu groups, set a stable `module` and its corresponding `group` for each group. For example, declare a connection field as `ManagedField("host", "服务地址", module="connection", group="连接设置")`. Use the same `module` and `group` for fields in the same group. Changing only `group` changes the display text. The menu still combines fields by `module`.

Custom field validators should check the value's type and return a boolean. A field with no configured value or default appears as unconfigured. If a validator returns `False` or raises an exception on submission, the save is blocked. The page shows the affected group and field while omitting the original exception. The following example validates a nested mapping.

```python
def valid_delivery(value):
    return isinstance(value, dict) and value.get("region") in ("east", "west")


delivery = ManagedField("delivery", "投递设置", kind="json", validator=valid_delivery)
```

### Validate and retire a module

1. Install the module and its dependencies in an isolated environment. Open View Extension Status (查看扩展状态) in Configuration Center and verify the ID, version, and dependencies. Check the fields, defaults, and redacted diff for the main configuration YAML. After publishing and restarting, verify the values the application code reads in single-realm and multi-realm deployments.
2. To retire a module, first disable its features in a version that still includes its declaration, then review dependent modules and the deployment YAML. For general configuration modules, run the commands below. Replace `7` with the `published_version` returned by the preflight. Resolve dependencies and drafts reported in the retirement dry run, then publish the cleanup with the same version number and `--apply`. The command clears current managed overrides only. Use its report to update deployment files separately.
3. Run `doctor` with the target application and candidate YAML. Then run `managed_config_preflight --expected-version` with the version published after retirement. Remove the module code once both checks pass. When renaming a module or path or changing a field type, migrate through a compatible version first. Withdraw and recreate old drafts. Before rolling back, check the code and credential targets that the historical configuration depends on. Disable or switch dedicated entry points such as OAuth, SMS, and directory adapters as their use requires, and run the same target-version preflight. [Deployment preflight](doctor.md#published-configuration-preflight) · [Retirement procedure](managed-config.md#retire-extension-modules) · [Upgrade and rollback](upgrade.md)

```bash
# Read the published version in the old environment and review current and historical configurations.
python manage.py managed_config_preflight --json
# Run a retirement dry run in the same environment to review dependencies, overrides, and affected versions.
python manage.py managed_config_retire example_tools --expected-version 7
```

## OAuth providers

For single-tenant employee sign-in in Microsoft Entra public cloud, set the app and dedicated directory attribute under `oauth_providers.entra` and add `entra` to the realm's `providers` list. The adapter matches employees using `tid` and `oid` from the verified ID token. The general `oidc` provider uses verified email matching for its own entry point. [Microsoft Entra ID](oidc.md#microsoft-entra-id)

Lark International uses the `larksuite` provider ID and the general OAuth sign-in flow in a browser. Set the app ID, tenant key, and app secret under `oauth_providers.larksuite`. Verify a one-to-one match between Lark Contacts `user_id` values and directory login names before setting `trust_user_id_mapping` and enabling sign-in in the target realm. Feishu Workplace sign-in and Feishu notifications use `feishu`. [Set up Lark International](platform-feishu.md#set-up-lark-international)

Slack and LINE WORKS employee sign-in use `slack` and `lineworks`. Configure each app in the corresponding organization and have a directory administrator maintain its dedicated sign-in binding. SAML 2.0 uses the `saml` entry point and a realm-specific assertion consumer service (ACS) URL. [Slack and LINE WORKS sign-in](workplace-signin.md) · [SAML 2.0](saml.md)

The sign-in page generates buttons from registered `OAuthLogin` declarations that the current organization has enabled. Buttons are sorted by ascending `priority` by default. OIDC uses 10, enterprise accounts use 100, and other external authentication defaults to 200. The supported `icon` values are `identity`, `account`, and `shield`. For a client-specific extension, declare client identifiers in the `client_markers` tuple. For a standard web entry point, leave the tuple empty. These identifiers only control which buttons are shown. The server still handles authentication. Administrators can [set sign-in methods](console.md#configure-sign-in-methods).

Define one concrete subclass of `BaseOAuthProvider` in `plugins/authentication/<id>/provider.py`. Set `login = OAuthLogin(...)` on the class to declare the fields, authorization method, and member status checks required for employee sign-in. The factory uses the self-contained `schema.json` for the form declaration and configuration validation. Once enabled, the sign-in entry point and Application Integrations (应用集成) use the declaration. The general URL is `/auth?provider=<provider>&next=serviceCenter`. In a multi-realm deployment, include `realm`. Existing implementations under `utils/oauth/providers/` keep their discovery rules. [Sign-in declarations](../../utils/oauth/login.py) · [OAuth factory](../../utils/oauth/factory.py)

Choose a provider ID other than the reserved IDs `auto`, `directory`, `local`, `recovery`, and `unavailable`. `priority` must be an integer. Use a tuple of non-empty strings for client identifiers, such as `('ExampleApp',)`. Identifiers can contain English letters, digits, periods, underscores, and hyphens. Matching is case-insensitive. Choose a unique identifier for each client and avoid the built-in identifiers `wxwork`, `dingtalk`, `feishu`, and `lark`.

Button matching considers only extensions that are enabled for the current organization. The system checks sign-in options, callbacks, fields, and configuration declarations during registration. If a module cannot be imported or contains an invalid declaration, system administrators can see the unloaded module and the reason in Configuration Center. Fix and redeploy the module before enabling it. If a module already in use is missing or fails registration, configuration validation fails. Restore a compatible version first. Before enabling multiple platforms, the system also checks for conflicting client identifiers within the same organization.

Use synchronous functions for sign-in callbacks. During registration, the factory checks positional parameters against the way it will call each function, without running the callback. Optional callbacks must follow the same calling conventions.

| Callback | Positional arguments |
|---|---|
| `authorize` | `adapter, home_url, redirect_uri, state, exchange` |
| `exchange` | `adapter, code, redirect_uri, exchange, issuer` |
| `identifier` | `oauth_id, user_info, exchange` |
| `map_username` | `identifier, exchange` |
| `active`, `prepare`, `accepts_exchange`, `validate` | `user_info`, `adapter`, `exchange`, and `config`, respectively. Each callback takes one argument. |

After signature checks pass, use mock authorization to verify redirects, callbacks, and account mapping. Add `exchange` as the fifth parameter to older `authorize` functions, even if the module does not use it yet.

### Declare application credentials for Configuration Center

Authentication packages declare public fields and `writeOnly` credentials in their `oauth_providers.<id>` section of `schema.json`. Use full paths in `uiSchema.fields` for the fields to project. List public names relative to the plugin section in `provider.credential_targets`, including each application identifier marked `OAuthField(application_id=True)`. Configuration Center shows a password field for each writable credential. Existing providers in the older layout can keep their `config_extension` and `ManagedField(..., secret=True)` declarations.

In this example from the older layout, the application secret and access token belong to the same application and tenant, so they share `credential_targets`.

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

You can rotate one credential at a time when its target stays the same. If the application or tenant changes, replace the credentials bound to the original target together. Target paths and their order are checked when validating versions. Run deployment preflight with the target version before changing these declarations in a published module.

WeCom, Feishu, DingTalk, and OIDC keep their application identifiers in `OAuthLogin.required`. Standard packages project the remaining configuration fields from their schemas. Existing providers in the older layout can keep `login.application_credentials("app_secret", targets=("app_id",))` or their own `ConfigExtension`. The existing `OAuthField.validator` and synchronous `validate_managed(baseline, config, prefix)` hooks can still validate individual identifiers and realm configuration. Check application identifiers and credential targets for each realm before switching layouts.

### Example of integrating a fifth platform

These class attributes come from `fifth`, a test provider in the older layout. Use it to review the callback, status, and deployment variable contract. New plugins put field definitions in `schema.json` and keep business hooks on `OAuthLogin`. [Regression example for the older layout](../../tests/test_oauth_extensions.py)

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

| Interface | Purpose |
| --- | --- |
| `provider_name`, `provider_type`, `corp_id`, `app_id`, `agent_id` | Adapter name, type, and public application identifiers. Provide `agent_id` if the platform requires it. |
| `authorize(adapter, home_url, redirect_uri, state, exchange)` | Generate public authorization parameters using the callback and state supplied by the application. For a standard web flow, return `authorization_url`. DingTalk keeps its built-in SDK flow. |
| `get_user_detail(code, redirect_uri)` | Default server-side authorization code exchange. Return `(True, user_id, user_info)` on success. On failure, you can return `(False, None, None)`. |
| `get_user_id_by_code(code)`, `get_user_detail_by_user_id(user_id)` | Implement the platform's authorization code and user detail lookups according to the base class contract. |
| `active(user_info)` | Return a boolean based on trusted membership information from the platform. Allow sign-in only for members explicitly confirmed as active. |

When the protocol needs additional context, handle it with hooks such as `OAuthLogin.prepare` and `exchange`. For example, OIDC stores and checks PKCE, `nonce`, and the issuer during this flow. The core application checks state, session, directory realm, and application identity before binding the platform identity to a single directory object in the realm. It uses the configured account mapping by default. When mapping by email, it also checks the full `mail` attribute on the directory object.

Keep application secrets on the server. If you reuse application tokens, partition the cache by directory realm and client configuration. You can use `token_cache_namespace` for this. End authorization with a failure result if a network, identity, or state check fails. Log only the request stage and redacted result. See `plugins/authentication/oidc/provider.py` for the built-in OIDC implementation. [Authentication entry points](../../apps/password_manager/views.py)

Enter the application identifiers for the target directory realm. Supply secrets through the deployment environment and reference them in YAML. Enable the provider in `auth.providers` or the realm's `providers`. In Application Integrations (应用集成), check the new entry point and any callback changes for other enabled entry points. Register the candidate URLs with the platform before applying the configuration and restarting. Legacy database-managed deployments can review callbacks in the draft preview and maintain editable secrets under Update Credentials (更新凭据). In two test realms, complete sign-in through the new entry point and verify that the same username binds to different directory objects. After disabling the provider in one realm, verify that earlier callbacks for that realm are rejected. Check that sign-in still works in other realms. [Register and verify callback URLs](platform-integration.md#register-trusted-domains-and-callbacks)

## Directory adapters

Define a concrete `LDAPAdapter` subclass in `plugins/directory/<id>/provider.py`. Select it through `ldap.type` in the directory realm. The class should expose `label`, supported bind methods in `authentication_methods`, and its `capabilities`. Its constructor must accept `read_only` and `config`. Implement connection, user bind, stable identity, account status, access eligibility checks, and declared operations. For operations the base class requires but the directory cannot perform, return an explicit unsupported-operation error. Use `supports(operation, config)` to check capabilities that depend on configuration. [LDAP base class](../../utils/ldap/adapter.py) · [Mock directory adapter and regression tests](../../tests/test_directory_extensions.py)

| Directory type | Bind methods | Capabilities |
| --- | --- | --- |
| Active Directory | `simple`, `ntlm` | Lookup, lockout status, password change, password reset, unlock, and directory role rechecks. The stable identifier comes from `objectGUID`. |
| OpenLDAP | `simple` | Lookup, password change, and password reset. Configuring the lockout mechanism also enables lockout status checks, unlock, and directory role rechecks. The stable identifier comes from `entryUUID` by default. |
| Regression fixture `fixture` | `simple` | Declares `frozenset({"query", "change"})` for lookup and password changes. The fixture uses a test double to check per-realm selection and verify that unlock is rejected. |

In an isolated environment, configure both an existing directory type and the new type. Check the setup wizard options, `doctor`, and startup validation. Verify that the employee interface and API expose only the declared operations. Use accounts with the same username to verify the binding between the realm and the stable identifier. For acceptance testing against the target directory, also verify LDAPS and the relevant query or write permissions with a controlled account. [Directory configuration and diagnostics](directory.md) · [Built-in directory operation tests](../../tests/test_directory.py)

## SMS providers

After enabling SMS verification, select a provider in `sms.provider` and configure its `sms.<name>` section. If you run the Python application in your own deployment environment, install the required dependencies with `python -m pip install -r requirements.txt`.

| Provider | Delivery configuration |
| --- | --- |
| Alibaba Cloud `aliyun` | Use an approved signature and template. The template receives the verification code in `code`. [Alibaba Cloud send API](https://help.aliyun.com/zh/sms/developer-reference/api-dysmsapi-2017-05-25-sendsms) |
| Tencent Cloud `tencent` | Use an approved signature and template. The verification code is the first positional template parameter. [Tencent Cloud send API](https://cloud.tencent.com/document/product/382/55981) |
| Huawei Cloud `huawei` | Use the application's HTTPS endpoint in `api_url` and X-WSSE authentication. The adapter appends the send path. [Huawei Cloud send API](https://support.huaweicloud.com/api-msgsms/sms_05_0001.html) |
| Twilio `twilio` | Configure the Account SID, API key, and Messaging Service SID under `sms.twilio`. [Configure Twilio](recovery.md#send-sms-verification-codes-with-twilio) |
| AWS `aws`, Azure `azure` | Configure an AWS End User Messaging SMS origination identity, or an Azure Communication Services resource and sender number. [AWS and Azure SMS](cloud-sms.md) |
| Vonage `vonage`, Infobip `infobip`, Sinch `sinch`, Bird `bird` | Configure the sender and application credentials on your chosen platform. Enable sending in the account and regions where you need it. [International SMS services](sms-networks.md) |
| HTTP SMS gateway `http` | Configure the trusted HTTPS gateway and its credentials. [HTTP SMS gateway](http-sms.md) |

Twilio, AWS, Azure, Vonage, Infobip, Sinch, Bird, and HTTP SMS use E.164 numbers for additional verification, standalone recovery, expiry reminders, and alerts sent to a previous backup number. Verification codes use the current request language. Notices use the deployment's notification language. [Notification language and application time zone](notifications.md#notification-language-and-application-time-zone)

An SMS plugin uses the ID declared by its manifest and directory. For example, the `fixture_sms` adapter declares `provider_type = "fixture_sms"`, with `sms.provider: fixture_sms` in the configuration. The older layout uses the file name prefix. The factory checks a string declaration at registration. For legacy adapters that use `@property`, it checks the returned value when it creates an instance and stops delivery if the IDs differ.

Constructors, configuration validation, verification code delivery, and expiration reminders use synchronous interfaces. The factory rejects asynchronous methods. Use a test double to verify each declared capability before choosing the provider in the setup wizard or Configuration Center. [SMS adapter tests](../../tests/test_sms_extensions.py)

The names `provider`, `enabled`, `code`, `mobile_mapping`, and `rate_limiting` are reserved under `sms`. If a module name is duplicated, an import fails, or a field declaration is invalid, the system skips the module. Configuration Center shows its name and troubleshooting information. Fix the file name, ID, and corresponding configuration, then redeploy and confirm the module is available before enabling the intended capabilities. If the running configuration already references a module that cannot load, restore a compatible version and run preflight again.

Implement a concrete `BaseSMSProvider` subclass in `plugins/sms/<id>/provider.py`. The plugin's fields and capabilities come from `schema.json`, with matching capabilities in `manifest.json`. Set `sms.provider` to a registered adapter that supports the intended use. Existing adapters in the old layout can keep a Python `config_extension`. [SMS base class](../../utils/sms/base_provider.py) · [SMS factory](../../utils/sms/factory.py) · [Production configuration validation](../../utils/config/django_runtime.py)

| Capability | Implementation requirements |
| --- | --- |
| `verification` | Implement `send_verification_code(mobile, code)` to support an additional SMS verification step in external authorization. Use `verification_template_field` to declare the relative key for the verification code template if needed. |
| `recovery` | Standalone account recovery codes also use `send_verification_code(mobile, code)`. Declare `recovery` separately. |
| `expiry` | Implement `send_expiry_notice(mobile, *, template_id, expires_at)` and use the reminder template supplied by the caller. If the constructor requires a verification code template by default, accept `require_verification_template=False` to support reminders on their own. |
| `contact_notice` | For changes to backup contact details, implement `send_contact_notice(mobile, *, template_id, operation)` when using `builtin_notice_templates`. For provider templates, let `send_verification_code` accept the caller's `template_id`. Standalone construction must also allow the verification code template to be omitted. |

In `validate(config, section_path, *, capability=None)`, check the required fields for the current use. Use `None` for general configuration validation. Validate the instance configuration with `validate_config` and implement `query_send_status`. The available provider list is based on declarations and the calling signatures of the corresponding methods. The setup wizard can use `setup_fields` and `optional_setup_fields` on `SMSConfigExtension` to specify deployment parameters for standalone recovery. The wizard uses `SSPP_SMS_<provider>_<field>` environment variables, converting hyphens and dots in field paths to underscores. Public integer and boolean fields are written as the corresponding YAML values. Text, credentials, and deployment parameters without a declared type remain environment variable references. Maintain nested mappings and lists in YAML. When declaring `setup_fields`, list only the scalar fields the wizard needs. [Setup wizard](setup.md)

Read a standard plugin's settings with `utils.config.sms_provider_contracts.sms_provider_values(config, name, capability=...)`. Passing a capability also checks cross-field rules and any required verification template for that use. To validate against the general contract explicitly, use `validate_sms_provider(config, provider_name=name)`. Startup checks the uses enabled by the deployment configuration.

This is the test declaration for `fixture_sms` in the older layout. The deployment YAML supplies `gateway`, and `token` is a managed credential bound to that target. Verification codes and expiry reminders use separate templates. [Complete adapter and regression tests](../../tests/test_sms_extensions.py)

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

In an isolated environment, instantiate the adapter separately for each declared capability. Use a local test double to verify templates, arguments, and return values for explicit failures and unknown outcomes. Call `SMSFactory.validate_provider_config("fixture_sms", capability="expiry")` to check the expiration capability by itself. To validate the selected provider for every use enabled in the configuration, omit `capability`. For an expiration-only configuration, omit the verification code template and check preflight, test sends, and actual delivery. Selecting an adapter that lacks the required capability should fail before enablement. To run the project's regression suite, run `python -B -m tests.offline` from the repository root. [Operational checks for expiration SMS](notifications.md#sms-before-and-after-expiry)

Only under `APP_ENV=dev`, a registered legacy adapter that has never declared `config_extension` can still deliver the original additional SMS verification step when selected by `sms.provider` in deployment YAML. Production, standalone recovery, expiration reminders, and Configuration Center validate declarations and their corresponding capabilities. If an adapter has a declaration, even the original additional SMS verification step in development requires `verification`.

A successful send means the provider accepted the request. Use its receipt to confirm actual delivery. For expiration reminders, return `sent` for accepted requests and `failed` for requests known to have been rejected. If the send times out and acceptance cannot be verified, return `unknown`. Keep verification codes, full phone numbers, and provider keys out of logs and exceptions.

## Standalone office messaging

These built-in channels deliver account operation notices and password expiry reminders. Set up each channel's credentials and dedicated directory recipient attribute. Before enabling a channel, verify delivery with a controlled account in the target organization. [Teams, Slack, Google Chat, and Lark](global-channels.md) · [LINE WORKS, Mattermost, Webex, and WhatsApp](regional-messaging.md)

| Channel | Configuration section |
| --- | --- |
| Microsoft Teams, Slack | `notifications.office.teams`, `notifications.office.slack` |
| Google Chat, Lark International | `notifications.office.googlechat`, `notifications.office.larksuite` |
| LINE WORKS, Mattermost, Webex, WhatsApp | `notifications.office.lineworks`, `notifications.office.mattermost`, `notifications.office.webex`, `notifications.office.whatsapp` |

Define one concrete `OfficeMessageAdapter` subclass in `plugins/notifications/<id>/provider.py`. Declare the recipient attribute and credential fields in `schema.json`, and list the supported capabilities from `operation`, `expiry`, and `approval` in the manifest. Bind independent credentials to public application or tenant identifiers in the same section using each UI field's `credential_targets`. Use the class's `message_extension` for recipient formats and business checks. Existing adapters under `apps/password_manager/office_message_providers/` can keep their `ManagedField` and `scope_fields` declarations. [Notification plugin interface](plugins.md#adapters-and-configuration)

Changing or removing a target while keeping the original deployment credentials bound to it is prohibited. Managed drafts and deployment change files both validate targets against `scope_fields`. To switch an application or tenant, update the editable targets and their credentials in the same managed draft, or have deployment operators update them together in the full configuration and run preflight.

After restarting, look for Workplace messages · Channel Name (Channel ID) under Notifications in Configuration Center. Each channel has its own group. In a multi-directory deployment, also check the directory realm. Field paths use `notifications.office.<channel ID>`. Renaming the display label leaves the configuration path intact. New channels are added to the menu from their declarations.

The following declaration comes from `fixture_message`, which only enables expiration reminders. The regression example uses a mock directory and delivery adapter to check per-realm settings, redacted dry runs, and MFA-protected test sends. It also checks that an authentication-only OIDC provider is excluded from message channels. [Standalone messaging regression tests](../../tests/test_control_notices.py)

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

In `deliver(self, recipient, message)`, read the current realm's delivery credentials from `self.credentials`. Return `(outcome, code)`, where `outcome` can be `accepted`, `delivered`, `failed`, or `unknown`. Use an empty reason code for success if appropriate. For failures, use a fixed code supported by delivery records and omit the provider's raw response. Return `unknown` when acceptance cannot be verified so the system skips automatic fallback. [Messaging interface](../../apps/password_manager/office_notifications.py) · [Delivery result codes](../../apps/control/notice_delivery.py)

Set `notifications.office.<channel ID>.recipient_attribute` and the declared credential fields in the realm, then enable the intended uses at the top level. Set expiration channel order in `notifications.expiry.channel_priority`. Run a dry run to check candidate accounts and channels, then test delivery with a registered controlled account. Clear the recipient attribute to disable the custom channel. Before removing the adapter, remove references to its ID from the priority list, test-recipient list, managed overrides, and deployment YAML, then run preflight with the target version. If office messaging is enabled and a channel that is no longer installed still has a nonempty recipient attribute, configuration validation reports that the channel is not installed. [Notification configuration and verification](notifications.md#standalone-office-messaging-channels)
