# Plugin Development Specification v1.0

[简体中文](../plugins.md) · **English** · [Documentation](README.md)

Built-in and third-party plugins use the same layout and manifest. Plugins ship with a trusted application build and run inside the application process. Review their code and dependencies before placing them in the source tree's `plugins/` directory. Rebuild the application image or update the native application directory. The service discovers plugins at startup, and operators configure the site and its directory realms through `config.yaml`. [Provider interfaces](providers.md) · [Native file configuration](file-config.md)

## Layout and manifest

Organize plugins by kind and stable ID. The Twilio SMS plugin uses these main files.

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

`manifest.json` declares the plugin API version, ID, kind, version, and capabilities. For example, the Twilio manifest uses these values.

```json
{
  "apiVersion": 1,
  "id": "twilio",
  "kind": "sms",
  "version": "1.0.0",
  "capabilities": ["verification", "recovery", "expiry", "contact_notice"]
}
```

Use the same identifier for the directory, the manifest `id`, and adapter registration. Start it with a lowercase ASCII letter and use up to 63 lowercase ASCII letters, digits, underscores, or hyphens. The parent directory matches `kind`. Use the integer `1` for `apiVersion` and a semantic version for `version`. List distinct capability IDs that the plugin kind accepts. Provider plugins require `provider.py` and a JSON object in `schema.json`. The loader finds the one concrete adapter class defined in the entry module. Keep the example configuration, module documentation, and tests with the plugin.

Update `version` when releasing a plugin upgrade. Configuration paths, account mappings, and callback URLs can reference an existing ID. Migrate those references before changing it.

## Build a plugin

1. Choose a kind, a stable ID, and the capabilities you need. For an SMS adapter, create `plugins/sms/example/`, set `id: example` in `manifest.json`, and list the uses supported by the provider.
2. Implement `provider.py` using the interface below. Put public settings, required values, credentials, and their binding targets in the plugin's `schema.json`. If the plugin needs a configuration form, describe the module and fields in the same file, and supply Chinese and English labels, help, and choices.
3. Include `config.yaml.example` and local tests. The example should fit into an existing `config.yaml` and use environment references for secrets. Test success and failure with doubles. For delivery adapters, also test an unknown result after a timeout.
4. Run the plugin checks, then install and start the plugin in an isolated application. Merge the example, select the plugin for the intended realms, and run deployment preflight. Exercise the live entry point with a controlled account, then check Configuration Center and Plugin management.

See [Register an SMS provider from JSON Schema](providers.md#register-an-sms-provider-from-json-schema) for the SMS interface and declarations. The repository's `tests/fixtures/plugins/sms/sequoia_relay/` is a runnable synthetic example for reviewing the layout and tests.

## Adapters and configuration

| Kind | Implementation | Configuration |
| --- | --- | --- |
| `sms` | Define one concrete `BaseSMSProvider` subclass in `provider.py`. Its `provider_type` matches the plugin ID. | Set provider options under `sms.<id>` and select the adapter with `sms.provider`. |
| `authentication` | Define one concrete `BaseOAuthProvider` subclass in `provider.py`. Use the `login` capability and declare the employee entry point with `OAuthLogin`. | Use `auth.providers` and `oauth_providers.<id>` for one directory. Use `realms.<realm>.providers` and `realms.<realm>.oauth_providers.<id>` for multiple directories. |
| `locales` | Provide a compiled Django catalog and optional JSON translations as described below. | The application registers languages at startup. Employees and administrators select a language from the menu. |
| `notifications` | Implement `OfficeMessageAdapter` in `provider.py`. List the supported capabilities from `operation`, `expiry`, and `approval` in the manifest. | Use `notifications.office.<id>` or `realms.<realm>.notifications.office.<id>`. Have a directory administrator maintain recipient attributes. |
| `directory` | Implement `LDAPAdapter` in `provider.py`. Use the `directory` capability in the manifest and declare directory operations on `LDAPAdapter.capabilities`. | Set `ldap.type` for the directory realm. Use `ldap.<id>` or `realms.<realm>.ldap.<id>` for adapter settings. |
| `mfa` | Implement `utils.mfa_otp.BaseOTPProvider` in `provider.py`. Use the `otp` capability in the manifest. | Set `mfa.radius.provider` in the deployment configuration and put third-party settings under `mfa.radius.providers.<id>`. |

The SMS factory builds the configuration declaration from the plugin's `schema.json`. Declare `sms.<id>` and match `provider.capabilities` to `manifest.json`. To add validation, map relative paths to field validators in the adapter class's `field_validators`, or provide a synchronous `validate_values(path, values, *, capability=None)` for cross-field rules. The adapter receives a delivery purpose and target determined by the application and reports the actual delivery outcome.

Authentication plugins use the existing employee sign-in session and directory realm for account mapping. Register each realm's actual callback URL before enabling an adapter. In an isolated environment, verify success, rejection, and ambiguous directory matches. OAuth continues to use `oauth_providers`. Platform policy governs console permissions and account recovery. [OAuth providers](providers.md#oauth-providers) · [Directory realms and callbacks](realms.md)

Migrated authentication providers can preserve numeric IDs, deployment variable names, and credential targets. Configure the built-in SAML provider's keys and trust settings in deployment YAML. Its schema declares `provider.deploymentOnly: true` and uses an empty `uiSchema.fields`. [SAML deployment](saml.md)

An authentication plugin can include `console.py` with `integration = ConsoleIntegration(...)` to show setup instructions, permissions, or optional checks in Application Integrations. Find the declaration in `apps.control.integration_plugins` and a built-in example in `plugins/authentication/oidc/console.py`. Use public information in display text and links. The console uses a generic integration card when the file is absent.

The setup wizard can generate supported fields from the registered schema. It defaults to `OAuthField.environment`. To declare a variable name in `schema.json`, set `environment` for the relative field path under `provider.setup`. For a new plugin field with no existing variable name, the wizard looks up `SSPP_AUTH_<PLUGIN_ID>_<RELATIVE_FIELD_PATH>`. Use deployment YAML for plugins that require complex configuration values. [Wizard variables for authentication plugins](setup.md#deployment-variables-for-custom-authentication-plugins)

Notification plugins declare `notifications.office.<id>` and its fields in `schema.json`, including the public text setting `recipient_attribute`. Mark independent credentials `writeOnly` and use full paths to bind them to the same public targets within the section. Supply fresh credentials when those targets change. A channel without its own credentials can use `provider.identity_fields` for public fields in its section that identify the sender. Add field checks with `OfficeMessageExtension(field_validators={...})`. Python handles recipient formats and delivery.

Existing WeCom, DingTalk, and Feishu adapters use `OAuthOfficeMessageAdapter` and `provider.oauth_credentials` to reuse application credentials in the same realm for operation and expiry notices. They can declare additional public notification settings in the notification schema. Maintain their shared fields and credentials in the authentication settings.

A notification plugin that sends approval alerts declares `approval` and implements synchronous `deliver_approval(self, recipient, message, label, url)`. It can declare approval as its only capability. Delivery uses dedicated notification credentials and a unique recipient identifier maintained by directory administrators. Approval actions use the platform's own approval endpoint and permission checks. Select eligible channels per realm in `notifications.approvals.channels`. [Workplace approval notifications](workplace-approvals.md)

Expiry reminders follow `notifications.expiry.channel_priority` first. Office channels omitted from that setting are ordered by ascending `OfficeMessageExtension.default_priority`. The range is `0` to `100`, the default is `100`, and ties are resolved by plugin ID.

The directory factory reads the plugin's `schema.json`. Use the document ID `ldap.<id>` and declare adapter fields under `dataSchema.properties.ldap.properties.<id>`. Bind authentication and TLS use the platform's shared fields at `ldap.<id>.authentication` and `ldap.<id>.tls`. For multiple directories, set them under the corresponding `realms.<realm>` section. [Directory permissions and preflight](directory.md)

External OTP plugins verify codes for employees who signed in through an external provider. Implement the synchronous `validate_config(section)` and `verify_otp(settings, *, realm, username, otp, has_realms)` methods. Verification returns a strict boolean. The application manages account binding, attempt limits, and operation authorization. Use `mfa.radius.enabled` to enable this factor. Omitting `mfa.radius.provider` uses the existing RADIUS settings.

Declare the third-party OTP settings as an object at `dataSchema.properties.mfa.properties.radius.properties.providers.properties.<id>` in `schema.json`. List public boolean, integer, number, or string fields in `properties` and set `additionalProperties: false`. Use `properties: {}` if the provider has no public fields. Read credentials from the restricted deployment environment. Keep `$ref`, `writeOnly`, and UI fields marked `secret: true` out of this declaration. Operators maintain provider selection and third-party settings on the deployment side. [RADIUS OTP after external sign-in](radius.md)

## Fields, examples, and translations

Declare new plugin fields in `schema.json`. Use Draft 7 `dataSchema` to model objects, types, required fields, accepted values, and defaults in `config.yaml`. In `uiSchema.fields`, use full configuration paths for labels, help, choices, and controls. The `provider` object holds capabilities, credential bindings, or setup metadata for kinds that use them. Verify the configuration with the target application version. The Python adapter handles business checks beyond the schema and calls the external service.

SMS, OAuth, office notification, and directory plugins can provide a `manifest` object inside `schema.json` to register a Configuration Center module. See the Twilio `id`, `category`, `topic`, `order`, `matches`, and `labelKey` entries. Match `id` to the schema document ID. Keep `matches` and `uiSchema.fields` within the plugin paths supported by its kind. Authentication plugins can also declare their own `oauth.user_identifier_mapping.<id>`. The `manifest` object describes the form module, and the separate `manifest.json` declares the plugin API and capabilities. Maintain deployment-only fields through the configuration entry points for the plugin kind.

Keep the data type, UI field, and control consistent. For a string choice, use `enum` with `kind: choice` and make each displayed choice pass the data constraints. Use `multiSelect` or `checkboxes` for `choices` arrays with unique items, and `tags` for open-ended string lists. Use password controls with `writeOnly: true` fields. Any UI `secret` or `read_only` flags must agree with the data schema.

The Twilio module uses the ID `sms.twilio`. Mark credentials `writeOnly: true` in the data schema and omit their defaults. SMS `provider.credential_targets` uses paths relative to the module for default public binding targets. To bind an individual credential, use full paths inside the same module in the field's UI declaration. Each binding must resolve to public fields and be free of cycles. Supply secret values in the restricted deployment environment and keep their variable references in `config.yaml`. Use placeholder values and full YAML paths in `config.yaml.example`.

Configuration examples ship only for installed plugins. If Twilio is included in your source checkout or Linux installation package, open `plugins/sms/twilio/config.yaml.example` from its root.

For a plugin that declares a form module, provide `locales/en.json` and `locales/zh-hans.json` with matching keys that cover the module heading and declared field text. Default field keys include `field.<YAML path>.label`, `.help`, `.group`, and `.choice.<value>`. Use `labelKey`, `helpKey`, `groupKey`, or `choiceKeys` to select other keys. Module translations ship with the plugin. Language packs register choices in the application's language menu. [Configuration field and plugin translations](internationalization.md#maintain-configuration-field-and-plugin-translations)

## Language packs

Put a language plugin in `plugins/locales/<id>/`. Use `kind: locales` and `capabilities: [translations]` in the manifest and set `label` to the name shown in the language menu. A Japanese pack uses `plugins/locales/ja/`.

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

Compile `django.po` to `django.mo` under `locale/<Django locale>/LC_MESSAGES/`. Ship the compiled catalog and optionally include the `.po` source. Use names such as `pt_BR` for Django directories and `pt-br` for plugin IDs. Each pack carries its own Django locale directory. The optional `frontend.json` uses the configuration form's stable message keys. The optional `javascript.json` maps older page scripts' Simplified Chinese source strings to translated text. Use `schemas/<module ID>.json` to translate configuration module titles, fields, and choices for this language using their stable keys. The application loads the pack at startup. Open the employee portal, management console, and setup wizard in the new language to check translations and fallback. [Add an interface language](internationalization.md#add-an-interface-language)

## Install, verify, and remove

1. Put the reviewed plugin in `plugins/<kind>/<id>/` in the source tree and install its application dependencies. With Compose, use an image containing the directory or bind-mount an individual plugin directory read-only. Native deployments read `plugins/` from the application source directory. [Mount one plugin](deployment.md#mount-one-plugin)
2. Run deployment preflight with the target version in an isolated environment. Check that the plugin is discovered and that the YAML fields, credential references, directory realms, and capabilities pass validation. Use the plugin example to prepare settings for the site's `config.yaml`. [Deployment preflight](doctor.md)
3. Edit the YAML and restart the services that read it. As a system administrator, open **Platform settings → Plugin management** to check loading and selection. The page offers **Plugin fields** and **Selection settings** links when configuration and permissions allow. Open the real form or employee entry point and use controlled test accounts and doubles for notifications, SMS, authentication, directory writes, and external verification. [Plugin status and configuration links](console.md#plugin-status-and-configuration-links)
4. Before disabling or replacing a plugin, remove references from global and directory realm settings. Keep the pre-upgrade YAML, environment, and image or application directory. Run preflight again and restart to verify the intended result. [Upgrade and rollback](upgrade.md)

### Check a plugin package

Run `check_plugins` from the repository root with the project dependencies installed. The command checks local plugin packages without a site configuration, credentials, or live services. Put the package in its expected directory before running the single-plugin check.

```bash
# Check all plugins in the application's plugin directory.
python -B manage.py check_plugins
# Check the bundled HTTP SMS plugin from the source tree.
python -B manage.py check_plugins --kind sms --id http
# Check the plugin you created in plugins/sms/example/.
python -B manage.py check_plugins --kind sms --id example
```

Use `--kind sms` by itself to report on one kind. Pass `--kind` whenever you specify `--id`. The check uses the runtime registries, which can read other declarations of the same kind when reporting on one plugin. Exit code `0` means the selected checks passed, `1` reports a package issue, and `2` reports invalid arguments. The command checks manifests, adapter registration, schemas, translations, and any YAML examples. For language packs, it checks the compiled catalog and translation resources.

When scanning every plugin or a whole kind with `--kind`, a directory that contains `manifest.json` but violates the ID syntax produces exit code `1`. For SMS, the fixed diagnostic is `sms/<invalid-directory>  invalid_directory_name`. The actual directory name is omitted. An `--id` argument that violates the syntax exits with code `2`.

Issue rows contain the kind, ID, and a fixed code. For example, `sms/example  invalid_schema_locale` points to missing or inconsistent translation keys. For `invalid_schema`, check the data, UI, and module declarations. For `provider_not_registered`, verify the adapter's dependencies, entry point, and interface. `invalid_example` reports an invalid YAML mapping or a new reference in an SMS example's `sms` section that fails Configuration Center's file write rules.

The SMS example check starts with an empty configuration, so every reference in that section counts as new. Use the exact `SSPP_SMS_<ID>_<FIELD_PATH>` name for a supported field. Uppercase the plugin ID and relative field path, replacing hyphens in both and dots in the field path with underscores. Use `${VARIABLE}` or `${VARIABLE:default}` as the entire YAML string and nest the keys as in the actual configuration. For example, an installed `sequoia-relay` plugin that supports an environment reference for `access_token` can use the following mapping.

```yaml
sms:
  sequoia-relay:
    access_token: '${SSPP_SMS_SEQUOIA_RELAY_ACCESS_TOKEN}'
```

Configuration Center in native file mode allows an existing deployment reference to remain at the same field path. A new reference or one moved to another field must pass the destination field's rules. Maintain custom variable names on the deployment side. Project CI and application image smoke tests run the plugin checker without reading actual environment values. During deployment, use `doctor` and the live entry point to verify site settings, directory realms, credentials, and external services.

Run the translation and IDE schema checks from the source root. When changing schemas supplied with the application, omit `--check` from the export command to update `conf/config.schema.json`.

```bash
# Check built-in manifest and field translations.
python -B -c 'from utils.config.schema_i18n import check_locale_coverage; check_locale_coverage()'
# Check the bundled IDE schema.
python -B -m tests.lab.export_schema --check
```

For source tests, see `plugins/sms/twilio/tests/test_plugin.py` and `tests/test_locale_plugins.py`. The `tests/fixtures/plugins/` directory contains a synthetic SMS adapter at `sms/sequoia_relay/` and a Japanese language pack at `locales/ja/`. On Linux or WSL, run `python -B -m unittest -v tests.test_dropin_plugin` to check, install, configure, and remove the fixture SMS plugin in a temporary application copy.

## Existing extensions

Keep effective configuration keys, directory realms, and employee entry points during an upgrade. Existing code installations can keep their supported layouts for SMS, OAuth, directory, and workplace messaging adapters. Use this specification for new plugins. General-purpose `CONFIG_EXTENSION` modules keep their own interface. Install one implementation per kind and ID. [Migrate an existing adapter](providers.md#migrate-an-existing-adapter)
