# SAML 2.0 Enterprise Single Sign-On

[简体中文](../saml.md) · **English** · [Documentation](README.md)

Employees start SAML sign-in from the portal. The identity provider (IdP) authenticates the employee and posts a signed response. The platform then uses an administrator-maintained LDAP attribute to find the employee's unique directory entry. Configure the IdP, service provider (SP) identifier, signing certificates, and LDAP binding separately for each directory realm. [Multiple Directory Realms](realms.md)

## Register the SAML Application

1. Set `oauth.home_url` to the HTTPS origin employees use. The realm name for a single-directory deployment is `default`. The examples below use `https://pwd.example.com` and `default`.
2. Register a SAML application with the IdP. Choose a stable, unique **SP Entity ID**, such as `urn:example:password-service`. Set the **ACS URL** to `https://pwd.example.com/sso/saml/default/acs`. Once SAML is enabled, you can also download SP metadata from `https://pwd.example.com/sso/saml/default/metadata`.
3. Configure the IdP to accept an AuthnRequest through HTTP-Redirect and return the SAML response through HTTP-POST. Sign both the response and the assertion with RSA-SHA256 or a stronger RSA/SHA-2 algorithm. Set the NameID format to `urn:oasis:names:tc:SAML:2.0:nameid-format:persistent` and have the IdP send a value that is stable for this application and cannot be edited by the employee. Synchronize the IdP and application clocks.
4. Obtain the exact **IdP Entity ID**, SAML SSO URL, and PEM signing certificate from a trusted IdP administration channel. The certificate can be self-signed because the platform verifies signatures against the certificate configured for deployment. During rotation, configure both certificates, then remove the old one after the IdP switches.

The platform supports SP-initiated employee sign-in. An IdP application tile can link to the employee sign-in URL. The platform rejects responses that do not match a pending request. If the IdP requires signed authentication requests, set both `sp_signing_certificate` and `sp_signing_private_key` in the deployment and register the SP certificate with the IdP.

## Set Up the LDAP Binding

Choose a dedicated LDAP attribute that directory administrators maintain and guarantee is unique within the employee search scope. Grant the directory service account read permission for the attribute. Each employee's attribute value contains the prefix `saml:`, the SHA-256 hexadecimal digest of the IdP Entity ID, a colon, and the SHA-256 hexadecimal digest of the employee's persistent NameID. Hash the original UTF-8 values with their exact case.

Run the following command in a Bash terminal on an administrator workstation. Use the persistent NameID the IdP sends for this user and application. The terminal hides the NameID as you type.

```bash
python3 -c '
from getpass import getpass
from hashlib import sha256

issuer = input("IdP Entity ID: ")
name_id = getpass("Persistent NameID: ")
print(f"saml:{sha256(issuer.encode()).hexdigest()}:{sha256(name_id.encode()).hexdigest()}")
'
```

Set the employee's LDAP attribute to the complete result. Sign-in fails if the attribute is missing, matches multiple employees, or matches an entry outside the configured employee access rules. Register a test account first and verify the actual NameID before enrolling more employees.

## Enable and Check Sign-In

Add the following settings to the deployment YAML and retain any existing sign-in methods. In a multi-directory deployment, place `providers` and `oauth_providers` under the relevant `realms.<realm>`.

```yaml
auth:
  providers: [saml]

oauth:
  home_url: https://pwd.example.com

oauth_providers:
  saml:
    idp_entity_id: https://idp.example.com/saml
    idp_sso_url: https://idp.example.com/sso
    sp_entity_id: urn:example:password-service
    idp_signing_certificates:
      - '${SAML_IDP_SIGNING_CERTIFICATE}'
    directory_attribute: employeeNumber
```

Provide the PEM certificate through the restricted deployment environment. You can also include the public certificate as multiline YAML. If you configure an SP private key, supply it through the restricted deployment environment. Manage IdP trust settings in the deployment YAML.

Run the deployment preflight and start the application. Open `/auth?provider=saml&next=serviceCenter` with an approved employee account. In a multi-directory deployment, add `realm=<realm>`. Verify that sign-in returns to the platform and that the employee identity and directory realm match the audit records. Then test password change, reset, and unlock as applicable. Keep the existing administrator sign-in and verification methods in place. [Deployment Preflight Checks](doctor.md) · [Management Console](console.md)

If sign-in fails, restart it from the employee portal and check the SP Entity ID, ACS URL, signature settings, and system clocks. Deployments with multiple processes or instances use shared Redis for short-lived authentication state. The browser must accept the short-lived secure SAML cookie. The platform's primary session keeps its existing cookie settings.
