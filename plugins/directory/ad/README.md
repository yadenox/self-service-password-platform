# Active Directory

Set `ldap.type` to `ad` in [the configuration example](config.yaml.example). For a named directory realm, merge the `ldap` block into that realm. Set `LDAP_LOGIN_PASSWORD` in the deployment environment.

Use a domain controller whose certificate is trusted by the application and matches the configured host. Set `base_dn` to the employee subtree covered by the service account's delegation. Active Directory uses NTLM by default. `ldap.ad.channel_binding: auto` enables channel binding when the installed LDAP client supports it and the connection uses verified LDAPS. Set it to `required` if the domain requires channel binding.

See the [directory setup guide](../../../docs/en/directory.md) for certificate and delegation checks.
