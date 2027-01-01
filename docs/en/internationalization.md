# Interface languages and time zones

[简体中文](../internationalization.md) · **English** · [Documentation](README.md)

## Select an interface language

The employee portal, management console, and setup wizard include Simplified Chinese and English. Language packs can add more choices. On your first visit, the application checks your browser's language preferences and uses Simplified Chinese when no supported language matches. Open the header menu with the globe icon and current language name, then select a language. A check mark identifies the current language. The browser saves your choice. The setup wizard saves its own preference. [Install a language pack](plugins.md#language-packs)

Use Enter or Space to open the menu, Tab to move between options, and Esc to close it and return focus to the control. You can open the menu and submit a choice with JavaScript disabled. The application returns to the current page when it can safely reload it. With JavaScript enabled, a configuration form can also return to the selected module. Review any unapplied edits before leaving the form.

The language setting affects the interface and built-in messages. Deployment policies still govern directory scope, permissions, approvals, and recovery verification. The selector is hidden on pages that start external authorization or contain authorization codes, state, or tokens in the URL. Choose a language on the regular sign-in page before starting external sign-in or recovery. The platform displays organization-supplied branding, support information, and custom text as entered. Configuration keys, commands, and result codes use the same identifiers in both languages.

## Set the notification language and application time zone

Set these variables in the deployment environment. In a container deployment, recreate the application container and the reminder scheduler if it is enabled. In a native deployment, restart the application or scheduler services that load the environment and make sure scheduled commands use the same values. [Docker Compose](deployment.md) · [Linux installation package](linux-install.md)

| Environment variable | What it controls |
| --- | --- |
| `SSPP_NOTIFICATION_LANGUAGE` | Use `zh-hans` (default) or `en` for built-in email and workplace notifications, including password operations, security method changes, and password expiry reminders. |
| `SSPP_TIME_ZONE` | Use a valid IANA time zone such as `Asia/Shanghai` (default), `Europe/London`, or `UTC`. The application uses this zone for displayed times and the calendar days used to calculate password expiry reminders. |

Blank variables use their defaults. Invalid values fail configuration validation. When employees request a verification code, built-in verification emails use the language of the current request. Configured notification subjects, message bodies, and SMS provider templates are sent as written. Set `notifications.expiry.schedule.timezone` separately to control when the built-in reminder schedule runs. [Notifications and reminder scheduling](notifications.md#daily-scheduling)

## Configure sign-in and notification channels

For the general `oidc` provider, register the full callback URL for each directory realm and verify that a confirmed company email address maps to exactly one directory account within the tenant restrictions. The dedicated `entra` provider for Microsoft Entra ID uses app assignment and a directory attribute containing the tenant and object IDs. Configure separate recovery policies for password reset and account unlock based on directory capabilities and the verification methods employees can use. [General OIDC](oidc.md) · [Microsoft Entra ID](oidc.md#microsoft-entra-id) · [Standalone account recovery](recovery.md)

Microsoft Teams and Slack can deliver password operation notices and expiry reminders directly to employees. Teams requires a single-tenant Azure Bot in Microsoft's public cloud and a Teams app installed for employees in personal scope. Slack requires a bot installed in the target workspace, and recipients must be members of that workspace. Have a directory administrator maintain each employee's recipient identifier in a dedicated LDAP attribute, then verify delivery with a controlled account. [Personal notifications in Teams and Slack](global-channels.md)

## Maintain translations

Pages and server-side messages use Django gettext. `BUILTIN_LANGUAGES` in `utils/i18n/__init__.py` declares the languages that ship with the app. The application also registers installed language packs. `SOURCE_LANGUAGE` identifies the Simplified Chinese source messages. English translations live at `utils/i18n/<catalog>/en/LC_MESSAGES/django.po`. Update the relevant `.po` file and preserve interpolation placeholders, plural forms, and translation contexts.

Simplified Chinese source messages live in application code. After updating built-in translations, run the following from the repository root and include the generated `.mo` files with their `.po` sources. The compiler also processes `.po` sources in discovered language packs.

```bash
# Install the catalog compiler in the development environment.
python -m pip install polib==1.2.0
# Compile message catalogs for the registered languages.
python -m utils.i18n.compile_catalogs
# Verify shared translations and compiled catalogs.
python -m utils.i18n.compile_catalogs --check
```

`polib` is a development dependency for compiling the catalogs. `--check` verifies that all registered language catalogs exist, that shared messages agree within each language, and that each `.mo` matches its `.po` source.

### Add an interface language

To add Brazilian Portuguese, prepare a language pack in `plugins/locales/pt-br/`. Include the complete pack in a trusted application build and restart the application and any running standalone setup wizard. The app supplies translations for the active language on each page. A compiled pack works with the existing frontend bundle.

1. Create `manifest.json` with ID `pt-br` and the menu label `Português (Brasil)`. Put Django translations in `locale/pt_BR/LC_MESSAGES/django.po` and compile `django.mo` as described above. [Language pack manifest and layout](plugins.md#language-packs)
2. Use the existing form message keys and placeholders from `frontend/src/locales/` in `frontend.json`. For older page scripts, use Simplified Chinese source strings as keys in `javascript.json`. To translate configuration module titles, fields, and choices, use `schemas/<module ID>.json` with the stable keys documented below. Provide these files as needed.
3. Select the new language in the employee portal, management console, and setup wizard after deployment. Check the pages, configuration fields, and interaction messages. Missing Django and script translations fall back to Simplified Chinese source text. Configuration fields use the fallback order described below.

To translate one provider plugin, put `zh-hans.json` and `en.json` in the plugin's own language directory as described below.

### Maintain configuration field and plugin translations

Platform configuration fields use `conf/schemas/locales/zh-hans/` and `conf/schemas/locales/en/`. Each module has an `<module ID>.json` file. Shared category and module labels live in `common.json`. Plugins ship their own module translations. Each file is a flat JSON mapping from stable keys to text. Category and module names use `category.<id>` and `module.<id>`. Field messages can use `field.<YAML path>.label`, `.help`, `.group`, and `.choice.<value>`. To use explicit message keys, declare `labelKey`, `helpKey`, `groupKey`, or `choiceKeys` under `uiSchema.fields`. Realm fields use paths from the declaration. The English Twilio catalog can contain an entry like this.

```json
{
  "field.sms.twilio.messaging_service_sid.label": "Twilio Messaging Service SID"
}
```

For built-in fields, the application checks the requested locale and its base language, such as `en` for `en-US`. If a key is missing, it tries English, then Simplified Chinese, and finally uses the declaration's text. When changing built-in display text, update both locale files and run the coverage check from the repository root.

```bash
# Check built-in translations for the manifest and configuration fields.
python -B -c 'from utils.config.schema_i18n import check_locale_coverage; check_locale_coverage()'
```

Provider plugins ship their JSON translations in `locales/zh-hans.json` and `locales/en.json`. These can include module labels, field labels, help, and choices. Existing single-file adapters can keep a matching `.locales/` directory. Existing `ManagedField` extensions can use `utils.config.provider_locale.localize_extension`. It checks the requested locale and its base language, then English, and finally uses the declaration's text. [Plugin locations and declarations](plugins.md#fields-examples-and-translations)

### Maintain configuration form messages

Maintain messages for form interactions in `frontend/src/i18n.js` and `frontend/src/locales/`. Keep the keys in both current language files aligned. The build includes the messages in the bundled frontend script. Run the checks and build from the repository root with the `frontend` dependencies installed.

```bash
# Test frontend behavior and locale consistency.
npm --prefix frontend test
# Build the form's static script.
npm --prefix frontend run build
# Check that the bundle matches its source.
npm --prefix frontend run check
```

Review the affected pages in both interface languages after these checks pass.
