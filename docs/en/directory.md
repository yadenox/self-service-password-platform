# LDAP connections and directory permissions

[简体中文](../directory.md) · **English** · [Documentation](README.md)

Point `ldap.base_dn` at the employee OU or directory subtree that will use self-service. Each directory realm has its own service account, search scope, and certificate settings.

| Operation | Directory identity |
| --- | --- |
| Directory sign-in and password change with the current password | The application looks up the employee account, then binds to the primary directory using the employee's credentials. The employee's directory identity submits the password change. |
| Account lookup, password reset, and unlock | The application uses a delegated service account. Reset and unlock check the directory object's stable identifier and current account status. If standalone recovery uses email or SMS, the service account must also be able to confirm that the corresponding directory attribute is unique within the search scope. [Standalone Recovery](recovery.md) |

## Account unlock support

Unlock availability depends on the directory realm's adapter and account status settings. Active Directory (AD) uses its lock status and `lockoutTime`. OpenLDAP uses the lock detection rules configured for the realm. When a realm explicitly sets `ldap.openldap.account_status.lock_detection: []`, employees can still change and reset passwords, and the employee portal hides the unlock option. A direct request to an unsupported unlock endpoint shows that the operation is unavailable. The application returns this result before starting authentication and keeps any existing operation authorization or approval valid. If a realm supports lock detection but the lock status is temporarily unreadable, the application reports a directory status error. Check the service account's read access and the configuration. [OpenLDAP](#openldap) · [Employee Operations](employee.md#choose-an-account-operation)

## Connections and certificates

Use LDAPS in production. Set `ldap.host` to a server name covered by the directory certificate. The usual port is `636`. Keep `validate: required` and `validate_hostname: true` under `ldap.ad.tls` or `ldap.openldap.tls` as appropriate. Leave `version` unset to use the system TLS defaults.

If you use an internal CA, set `ca_certs_file` to a PEM file the application can read. For a Compose deployment, use `SSPP_LDAP_CA_DIR` to mount a directory at `/run/sspp/ldap-ca` and specify the path inside the container in the configuration. [Deployment Guide](deployment.md)

### Authentication methods

Active Directory defaults to `ntlm` in `ldap.ad.authentication` and also supports `simple`. NTLM uses a domain and account name. For SIMPLE, set `ldap.login_user` to a service account identifier that can bind directly, such as its full DN. OpenLDAP uses `simple` in `ldap.openldap.authentication`. Supply the service account's full bind DN.

### AD NTLM channel binding

Channel binding ties NTLM authentication to the TLS channel that carries the LDAP connection. The application's `ldap.ad.channel_binding` setting controls whether the client sends a channel binding token (CBT). The domain controller validates it according to its own policy. [Microsoft LDAP Channel Binding Documentation](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/ldap-channel-binding)

| `ldap.ad.channel_binding` | Client behavior |
| --- | --- |
| `auto` (default) | Automatically enables CBT when using AD NTLM over LDAPS with both certificate and hostname validation, provided the LDAP library supports CBT. If any requirement is missing, AD NTLM uses the selected authentication method without a CBT. |
| `required` | Requires CBT. Before connecting, the application checks the NTLM, LDAPS, certificate validation, and hostname validation settings, along with client support. Setting `ldap.ad.authentication: simple` fails validation. |
| `disabled` | Turns off CBT on the client for compatibility where the domain controller policy permits it. |

In a multi-realm deployment, set `realms.<realm>.ldap.ad.channel_binding` for each realm. Service account and employee binds use the same channel binding settings. If a bind fails, the application reports the error without retrying via SIMPLE, disabling channel binding, or trying another directory host. OpenLDAP continues to use SIMPLE and its existing TLS settings.

The project pins the release candidate `ldap3==2.10.2rc4`. Before going live, use the planned deployment image and certificates in a staging environment with the target domain controller policy. Check the primary directory connection, service account bind, and employee sign-in. Use a dedicated employee account to verify password change, reset, and unlock. Ask the directory administrator to check whether the domain controller enforces CBT. [ldap3 Release Information](https://pypi.org/project/ldap3/2.10.2rc4/) · [Deployment Preflight](doctor.md#read-only-ldaps-probe)

### Read-only replicas

List fallback hosts in connection order under `ldap.read_hosts` in the current directory realm. Replicas use the same LDAPS port and certificate trust settings as the primary directory. Certificates must cover every address the application connects to. Replicas should copy the realm's directory data and stable identifiers. The service account needs the corresponding search and read permissions.

```yaml
ldap:
  host: dc-primary.example.com
  read_hosts:
    - dc-read-1.example.com
    - dc-read-2.example.com
```

Employee account status lookups and read-only preflight probes try the primary directory first. They try replicas in order only if the initial connection fails at the DNS or TCP level. Certificate validation, bind, and search failures are reported immediately. The status page and preflight report identify the replica in use, whose data may lag behind the primary. Directory sign-in, external identity verification, standalone recovery, reading attributes for additional verification, employee binds, and password writes all use the primary directory.

### Switch LDAP servers in the Configuration Center

In native file mode, edit `ldap`, or `realms.<realm>.ldap` in a multi-realm deployment. Do this on the deployment host or in the Configuration Center form or YAML editor if file writing is enabled. When `ldap.managed_targets` is set, choose an approved primary host, port, and replica combination. Configure credentials for the new directory when the service account's connection target changes. Use `doctor --online` in the candidate environment for a read-only probe. Then apply and restart, and check the running connection and employee search scope. [File configuration](file-config.md) · [Read-only LDAPS probe](doctor.md#read-only-ldaps-probe)

In legacy database-managed mode, edit the same YAML keys in Configuration Center. When `ldap.managed_targets` is unset, you can edit the primary host, port, and read-only replicas directly. Enter a hostname or IP address for the host, and enter the port separately in `port`. When changing the Base DN, review the OUs and groups under `scope`. Deployment protections and scope restrictions still apply.

To restrict available servers, set `ldap.managed_targets` for that directory realm in the deployment YAML. Each entry defines a complete combination of host, port, and ordered list of read-only replicas. Omitting the port uses `636` and omitting the replicas uses an empty list. The original combination from the deployment remains available.

```yaml
ldap:
  managed_targets:
    - host: dc-secondary.example.com
      port: 636
      read_hosts:
        - dc-read-2.example.com
```

Register combinations separately under `realms.<realm>.ldap.managed_targets` in multi-realm deployments. Once the allowlist is set, expand **Available Directory Connection Combinations** (可用目录连接组合). Copy `host`, `port`, and `read_hosts` from the same entry and preserve the replica order. Maintain the allowlist in the deployment configuration.

When changing the directory type, host, port, read-only replicas, domain, service account, bind method, or certificate trust settings, enter the new target's service account password under **Update Credentials** (更新凭据). If you are changing only timeouts, filters, or the employee search base, you can leave the field blank to keep the current password. If the scope of a managed password changes, provide the credential again when prompted.

Choose an installed directory type for `type`. To switch to OpenLDAP, set `openldap.authentication`, `openldap.tls`, and `groups_base_dn` in the same YAML. After you save, the editor shows the settings for the new type. Set the CA path to a certificate file or directory accessible to the container or process. Make the certificate available in the deployment before entering its path. Production still requires LDAPS, certificate and hostname validation, and strict permission checks at startup.

Save the draft, then select **Verify Draft Connection** (验证草稿连接) to run a read-only check against the new primary directory. After publishing and restarting, select **Check Current Connection** (检查当前连接) to verify the running configuration. New hosts and replicas all need matching certificates trusted by the deployment's CA trust settings. Static validation checks the configuration. Verify actual directory permissions and employee eligibility in the target environment. [Configuration Center](managed-config.md#edit-publish-and-apply-configuration)

## Restrict access by employee OU and group

`ldap.base_dn` is the employee search base for the current directory realm. If several employee OUs share a subtree, set their common parent as `base_dn` and use `ldap.scope` to select which employees can use self-service.

```yaml
ldap:
  base_dn: 'DC=example,DC=com'
  scope:
    allowed_ous:
      - 'OU=Headquarters,DC=example,DC=com'
      - 'OU=Branches,DC=example,DC=com'
    excluded_ous:
      - 'OU=ServiceAccounts,OU=Headquarters,DC=example,DC=com'
    allowed_groups:
      - 'CN=Password-Self-Service,OU=Groups,DC=example,DC=com'
```

| Setting | Eligibility rule |
| --- | --- |
| `allowed_ous` | The employee object must be in one of the listed OU subtrees. If omitted or empty, the entire `base_dn` is eligible. |
| `excluded_ous` | An employee object in any excluded subtree is ineligible, even if it also belongs to an allowed OU or group. |
| `allowed_groups` | The employee must be a direct member of one of the listed groups. If omitted or empty, there is no group restriction. Group DNs can be outside the employee search base. |

Use full DNs. Allowed and excluded OUs must be at or below the realm's `base_dn`. In AD, OUs must belong to the same AD domain as `base_dn`. Lists reject duplicate, empty, and wildcard entries. If you configure allowed groups, the service account must be able to read their direct memberships. Delegate LDAP permissions according to the actual eligible subtrees. The directory ACL remains authoritative for access.

The application first looks for a unique account across all allowed OU subtrees. It then checks excluded OUs and allowed groups. An account with the same name in an excluded OU still causes the uniqueness check to fail if that OU lies within the searched subtrees. Directory sign-in, external identity matching, recovery, account lookups, and password operations all use this scope. Before writing to the directory, the application rechecks the scope on the primary directory.

The direct group check uses the group DNs in `memberOf`. Nested memberships and AD `primaryGroupID` are excluded from the eligibility check. If OpenLDAP has no `memberOf`, the application looks up each allowed group by its full DN and checks the group's `member` or `uniqueMember` attributes for the employee's DN. This check can find groups outside `ldap.groups_base_dn`. Groups that use only `memberUid` do not satisfy it.

In a single-realm deployment, use the top-level `ldap.scope`. In a multi-realm deployment, set `realms.<realm>.ldap.scope` on each realm. In the setup wizard, enter one full DN per line in **Allowed Employee OUs** (允许的员工 OU), **Excluded Employee OUs** (排除的员工 OU), and **Allowed Employee Groups** (允许的员工组). Configuration Center displays the current deployment scope. To change it, edit the YAML and restart the application. [Multiple Directory Realms](realms.md) · [Account Diagnostics](console.md#account-diagnostics)

## Active Directory

### Delegate permissions on employee OUs

1. Create a regular directory service account and assign permissions through a dedicated security group. Keep service and administrator accounts outside the employee search scope.
2. In **Active Directory Users and Computers**, select **View → Advanced Features**. In the employee OU's **Security → Advanced** settings, grant the dedicated group the permissions below and apply them to descendant user objects. You can also use the Delegation of Control Wizard to create a custom task limited to user objects and the required permissions. [Microsoft Delegation of Control Wizard](https://learn.microsoft.com/windows-server/identity/ad-ds/manage/delegation-control-wizard)
3. Set `ldap.base_dn` to the full DN of the employee OU. For multiple OUs, delegate to each eligible subtree as needed. If you configure the service account with a regular login name, set `ldap.security.service_account_base_dn` to the OU that contains it. If omitted, the application derives the domain root from the employee search DN to locate the service account and run startup checks.

| Purpose | Required permissions and attributes |
| --- | --- |
| Find employees and verify the target | Search the target OU and read `sAMAccountName` and `objectGUID`. Email mapping also requires `mail`. |
| Check status and protection rules | Read `userAccountControl`, `lockoutTime`, `msDS-User-Account-Control-Computed`, `accountExpires`, `adminCount`, and `objectSid`. Protected or allowed groups also require `memberOf`. |
| Reset passwords | The `Reset Password` extended right on target user objects. |
| Unlock accounts | Read and write `lockoutTime` on target user objects. |
| Read contact details and password expiration | Read `mail`, the configured phone number attribute, and `msDS-UserPasswordExpiryTimeComputed` as required by the enabled features. |

Check the service account's effective permissions under **Advanced Security Settings → Effective Access** for the user object, paying particular attention to inheritance and nested groups. You can also use this read-only command to list the OU's access control entries.

```powershell
# Check the target employee OU ACL from a Windows terminal with the AD management tools installed.
$EmployeeOu = 'OU=Employees,DC=example,DC=com'
dsacls $EmployeeOu
```

## OpenLDAP

Use a dedicated bind DN, such as `uid=svc_pwd_reset,ou=services,dc=example,dc=com`. Grant the service account the required ACL search access in the employee subtree and read access to `entryUUID`, the login name, account status, and contact attributes used by enabled features. Employee-initiated password changes use the Password Modify extended operation. Employees must retain permission to change their own passwords.

The service account writes the configured password attribute for resets and the relevant lock attribute for unlocks. Grant only the write permissions those operations require. Resets and unlocks use the LDAP Assertion Control to verify the target's `entryUUID`. The OpenLDAP server must support this control. [OpenLDAP ACL Guide](https://www.openldap.org/doc/admin26/access-control.html) · [LDAP Assertion Control](https://www.rfc-editor.org/rfc/rfc4528.html)

Set `ldap.openldap.account_status` according to the directory schema. With ppolicy, `pwdAccountLockedTime` typically indicates a lock. Follow the directory's rules to choose between deleting the lock attribute and setting an unlock value. If the presence of an attribute indicates a lock, the service account must be able to read that attribute on locked accounts. If the directory has no lock mechanism, set `lock_detection` to an empty list to keep password change and reset available. [Account Unlock Support](#account-unlock-support)

Under `disable_detection`, configure the attributes the directory uses to indicate expired or disabled accounts. If a disable rule matches, the application refuses directory writes. Before configuring `shadowExpire` or `nsAccountLock`, verify both that the schema defines the attribute and that the directory maintains it for employee status. The setup wizard also requires the service account to read the schema, so it can verify the definitions of the configured attributes. [OpenLDAP Disable Policy in the Setup Wizard](setup.md#choose-the-openldap-account-disablement-policy)

## Account protections and operational checks

`ldap.security.protected_users` accepts usernames or full DNs, and `ldap.security.protected_groups` accepts full group DNs. The application checks direct membership in protected groups. Depending on its configuration, OpenLDAP can read `memberOf` or use a reverse group search. Directory ACLs enforce nested-group permissions and effective access limits.

Keep `ldap.security.validate_permissions_on_startup: true` and `ldap.security.validation_mode: strict` in production. Use the following order to check a new directory realm or a changed directory connection.

1. Run `doctor` against the version you plan to deploy to check the configuration, then run a read-only LDAPS probe. In multi-realm deployments, specify one realm at a time. [Preflight Guide](doctor.md#read-only-ldaps-probe)
2. Check the running directory connection, employee search base, service account groups, and protection rules. When editing YAML, check the candidate deployment before applying and check again after restarting. In legacy database-managed mode, check the draft connection first, then verify the running configuration after publishing and restarting. [File configuration](file-config.md) · [Legacy publishing](managed-config.md#edit-publish-and-apply-configuration)
3. Have a directory administrator check effective LDAP permissions on the target OU or subtree. Then use an authorized test employee account to verify directory sign-in, enabled external sign-in methods, password change, and any enabled reset or unlock operations. Use the directory audit log to confirm that each operation affected the intended object. Read-only probes and service account membership checks cover only connection, search, and group rules.

The application refuses to write if the lookup is ambiguous, the object has been replaced, the account is protected, or it cannot confirm a state required for the operation. If you receive `WRITE_RESULT_UNKNOWN`, check the directory audit log before taking further action. If a password reset succeeds but the unlock fails or has an unknown result, check the current lock status before attempting a separate unlock. [Upgrade and Rollback](upgrade.md)

## Extend directory adapters

Put custom directory adapters under `plugins/directory/<id>/` and ship them in a trusted application build. An adapter declares its capabilities for lookups, password changes, resets, unlocks, and directory role rechecks. Set `ldap.type` for the corresponding realm in `config.yaml`. Run preflight with the target version and verify the declared operations and ACLs in a test realm. Before removing an adapter, remove all realm references or migrate those realms to a compatible implementation. [Plugin development specification](plugins.md#adapters-and-configuration) · [Directory adapter interface](providers.md#directory-adapters)

Configuration examples ship only for installed directory plugins. From the source or Linux installation package root, use `plugins/directory/ad/config.yaml.example` for AD or `plugins/directory/openldap/config.yaml.example` for OpenLDAP.
