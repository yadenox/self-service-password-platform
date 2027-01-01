# Branding and appearance

[简体中文](../branding.md) · **English** · [Documentation](README.md)

The employee portal displays **Account Self-Service** by default. Use Configuration Center or the deployment YAML to set the title, icons, colors, account display options, and support information.

The employee portal defaults to `#2563EB` for the primary color, `#F8F9FA` for the background, `#18181B` for body text, and an 8-pixel corner radius. The branding form shows the same default radius as the employee portal. The management console defaults to a 14-pixel radius. Setting a radius explicitly overrides the defaults in both interfaces.

## Page loading and form submission

The employee portal and management console immediately block repeated clicks during internal navigation, form submission, or manual connection checks. After 200 milliseconds, the page shows a translucent gray overlay, a spinner, and a status message for the current operation. When the operating system's reduced motion setting is enabled, the spinner stays still.

When several foreground requests overlap, the overlay stays visible until the last one finishes. Background status checks, restart polling, same-page anchor links, and downloads do not trigger the overlay. For internal navigation, the overlay clears after 30 seconds. If you submit a form and see no result, check the activity history or configuration apply status before retrying.

## Customize the interface in Configuration Center

With file writing enabled, system administrators can search for `branding` in the form and change settings for the site or a directory realm. Preview the diff, then apply and restart. You can also edit and apply YAML from the deployment host. After the restart, open the employee portal to check the live styles. [File configuration](file-config.md)

Use the following procedure on deployments that retain legacy database-managed configuration.

1. Sign in to the management console with the site-wide `system` role and open **Branding and Appearance** (品牌与界面) at `/console/branding/`. Change site-wide styles in **Site and Branding** (站点与品牌). To style a single directory realm, open that realm's branding section.
2. From Configuration Center, select **Site and Branding Preview** (站点与品牌预览) or the preview for a directory realm. Edit the available branding fields and use **Live Preview** (实时预览) to switch between **Before Sign-in** (登录前) and **After Sign-in** (登录后). In the signed-in view, you can preview the **Web** (网页) and **Workplace App** (办公应用内) styles separately. Use the sample account on the page to check the title, colors, account details, and session buttons.
3. Save the draft, publish it, and restart the application according to your deployment method. Open the employee portal and verify the live styles. To remove a managed override, select **Use YAML** (沿用 YAML) for that field, publish again, and restart. The field then uses its deployment value, inherited value for the realm, or default. [Configuration Center](managed-config.md#edit-publish-and-apply-configuration)

## Set the title, icons, and support information

Set these options under `branding` in the deployment YAML. This example uses the organization name in the title and sets site icons, theme, and employee support information.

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

| `branding.title_mode` | Employee portal title |
| --- | --- |
| `auto` | After sign-in, combines the service name with the first available value in this order: the current realm's organization name, the site's organization name, and the AD domain name. For example, **Example Organization · Account Self-Service**. If none is available, shows the service name alone. |
| `service` | Shows only the service name. |
| `domain` | After sign-in, shows the AD domain name and service name. If no domain name is available, shows the service name alone. |
| `organization` | Shows `branding.organization` and the service name. If no organization name is set, shows the service name alone. |
| `custom` | Uses `branding.name` as the full title. |

In `custom` mode, set `branding.name` to the full title. In other modes, it replaces the default service name. Before sign-in, `auto` and `organization` can use the publicly configured site organization name. Internal AD domain names appear in the title only after sign-in. When you upgrade an existing deployment with no `branding.title_mode`, its existing `branding.name` or custom `app.title` remains the title.

Put your icons in the source tree's `static/` directory and build the application and proxy images with those assets. Set `logo` and `favicon` to paths relative to `static/` or same-origin paths starting with `/static/`. Supported formats include PNG, JPEG, WebP, GIF, AVIF, and ICO. Replace the example names with files that exist in your deployment. If you omit the icons, the application uses the bundled shield. Quote colors in `#RGB` or `#RRGGBB` format. The corner radius accepts values from 0 to 48 pixels.

In a multi-realm deployment, `realms.<realm>.branding` can override individual site settings. Omitted realm fields inherit the site value. Set the primary color, background color, and corner radius for a sign-in provider under `branding.platforms.<provider>` at the site or realm level. The management console uses the site and current directory realm's branding. Its footer shows configured organization and support information. Configure the contact details on the employee help page separately from the channels that receive recovery codes. [Multiple Directory Realms](realms.md) · [Recovery Channels](recovery.md)

## Control account details and session actions

| Setting | Default | Effect |
| --- | --- | --- |
| `branding.account.display_name` | `true` | Shows the employee's name in the signed-in service center if the directory provides it. |
| `branding.account.domain_display` | `auto` | Shows the account's organization or directory in multi-realm deployments. `always` also shows an available name in single-realm deployments. `never` hides it. |
| `branding.account.username_format` | `auto` | `auto` and `username` show the login name. `domain_username` shows `DOMAIN\username` when `ldap.domain` is an AD short domain name. `upn` shows the verified directory UPN. If the data for the selected format is missing, the interface shows the login name. |
| `branding.account.show_login_method` | `true` | Shows the sign-in method for the current session. |
| `branding.office_client.show_switch_account` | `false` | Controls whether **Switch Account** appears when the employee signs in through a workplace platform and opens the page in the same platform's client. |
| `branding.office_client.show_logout` | `true` | Controls whether **Sign Out** appears in that client scenario. |

`domain_display` controls the organization or directory shown in the account summary. The title and account format have their own display settings. Directory permissions and verification policies determine which operations the employee can perform. [Employee Guide](employee.md)
