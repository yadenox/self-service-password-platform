# Website maintenance

**English** · [简体中文](README.zh-CN.md)

Open the [website](index.html) from a source checkout. It defaults to Simplified Chinese. Use the language selector or open the [English view](index.html?lang=en) directly. The demo link opens the setup guide for an isolated local environment.

Edit the Chinese text in [index.html](index.html) and the English text in the corresponding `data-en` attributes. Use `data-en-href` for English links, `data-en-src` for images and video, and `data-en-poster` for video posters. Use `data-en-alt` and `data-en-aria-label` for accessible labels. Keep the Chinese screenshots and recordings under `docs/screenshot/` and the English assets under `docs/en/screenshot/`. After updating assets, open both language versions locally and check the standalone recovery and workplace app recordings.

## Build the website

From the repository root, run `python3 website/build.py --output <empty-directory>`. For a local build in a fresh temporary directory, run the following.

```bash
# Build from the repository root into an empty directory.
website_output=$(mktemp -d)
python3 website/build.py --output "$website_output"
```

The output contains the page, stylesheet, script, and media referenced by the page. The build turns documentation links into GitHub links under `https://github.com/yadenox/self-service-password-platform/blob/HEAD/` by default. Pass `--repository owner/repo --ref commit` to link to a different repository and pin the documentation to a commit. Open the output's `index.html` and check both language views before publishing.

## Publish to GitHub Pages

On the first publication, open the repository's **Settings → Pages** and choose **GitHub Actions** as the source under **Build and deployment**. Open the website workflow (`.github/workflows/website.yaml`) in **Actions**, then select **Run workflow** on the default branch. Check the Pages URL in the completed workflow.

## GitHub About draft

> Self-hosted employee password resets and account unlocks for Active Directory and OpenLDAP, with per-realm verification, approvals, and audit records.

Suggested topics include `active-directory`, `openldap`, `ldap`, `password-reset`, `password-self-service`, `account-recovery`, `oidc`, `self-hosted`, and `docker-compose`.

## English release introduction draft

### Self-hosted employee password recovery for Active Directory and OpenLDAP

When someone forgets their work password or gets locked out, the help desk often has to verify their identity and make the directory change. Self-Service Password Platform lets employees handle those routine requests themselves when directory policy permits.

The platform runs on your own infrastructure and works with Active Directory or OpenLDAP. Configure employee scope, sign-in methods, and recovery rules separately for each directory realm. Use directory sign-in or add OpenID Connect. Where your process requires review, route resets or unlocks through an approver and review the results in the audit trail.

Watch the short recovery demo, or run it locally from the source checkout with an isolated test directory. The repository includes Docker Compose and Linux installation guides and a security guide on directory permissions and administrator access. [GitHub repository](https://github.com/yadenox/self-service-password-platform)

## Sharing the release

Lead with the help-desk task the project addresses. Show how an employee verifies their identity and completes a password reset, with a link to the demo and security guide for IT administrators who want to evaluate the project. Share the introduction with Active Directory, LDAP, and self-hosting communities where project announcements are welcome. Ask for feedback on directory setup, recovery policy, and the steps that still require help-desk intervention.

## Suggested first-month plan

- **Week 1.** Check the bilingual README, screenshots, and local demo against the release. Draft the repository description and topics.
- **Week 2.** Share the recovery walkthrough with IT administrators alongside the demo and security guide.
- **Week 3.** Collect feedback on directory setup, recovery policy, and steps that still need help-desk intervention.
- **Week 4.** Fix reproducible issues, clarify the guides, and verify the demo again.
