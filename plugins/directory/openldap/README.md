# OpenLDAP

Set `ldap.type` to `openldap` in [the configuration example](config.yaml.example). For a named directory realm, merge the `ldap` block into that realm. Set `LDAP_LOGIN_PASSWORD` in the deployment environment.

OpenLDAP uses a simple bind over LDAPS. Use the service account's full distinguished name, set `base_dn` to the employee subtree, and configure TLS trust for your directory. If your directory uses the password policy overlay, `ldap.openldap.ppolicy.enabled` lets the application read policy and password expiry information. Configure `ldap.openldap.account_status` to match the directory's actual lockout and disabled-account attributes before enabling self-service unlock.

See the [directory setup guide](../../../docs/en/directory.md) for certificate, service account, and account-status checks.
