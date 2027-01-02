# 官网维护说明

[English](README.md) · **简体中文**

在源码目录中打开[官网](index.html)，页面默认显示简体中文。可在页面内切换语言，也可直接打开[英文版](index.html?lang=en)。演示入口指向本地隔离环境的运行指南。

在 [index.html](index.html) 中编辑中文文案，在对应的 `data-en` 属性中填写英文。英文链接用 `data-en-href`，截图和录屏路径用 `data-en-src`，视频封面用 `data-en-poster`。图片替代文本用 `data-en-alt`，无障碍标签用 `data-en-aria-label`。中文截图和录屏放在 `docs/screenshot/`，英文素材放在 `docs/en/screenshot/`。更新素材后，在本地打开两个语言版本，检查独立恢复和办公应用恢复录屏。

## 重录演示

在项目根目录执行以下命令。使用已安装项目 Python 依赖的环境，准备 Node.js、Playwright 的 Chromium，以及支持 `libx264` 的 FFmpeg。示例使用 `frontend/node_modules` 中的 Playwright。脚本启动本地隔离演示，使用模拟工作台、手机通知和示例账号。

```bash
# 使用前端目录中已安装的 Playwright。
export SSPP_PLAYWRIGHT_MODULE="$PWD/frontend/node_modules/playwright"

# 重录企业微信和飞书流程，生成两种语言的步骤截图、封面和视频。
node tests/lab/capture_workplace.mjs

# 录制 Teams、Entra ID 和 Slack 英文演示及手机截图。此步骤使用 OpenSSL 生成本地临时证书。
node tests/lab/capture_workplace.mjs global

# 重录短信找回，生成两种语言的步骤截图和视频。
node tests/lab/capture_sms.mjs

# 重录邮件找回视频。
node tests/lab/capture_demo.mjs --video-only zh-hans
node tests/lab/capture_demo.mjs --video-only en

# 重录动态口令、个人恢复码和 Passkey，生成两种语言的截图和视频。
node tests/lab/capture_factors.mjs
```

脚本默认把中文素材写入 `docs/screenshot/`，把英文素材写入 `docs/en/screenshot/`，会替换对应演示文件。邮件演示的 `--video-only` 命令只替换 `recovery-demo.mp4`。如果只更新动态口令、个人恢复码和 Passkey 截图，运行 `node tests/lab/capture_factors.mjs --stills-only`。需要指定可执行文件时，可以设置 `SSPP_TEST_PYTHON`、`SSPP_CHROMIUM_BIN` 或 `SSPP_FFMPEG`。

## 构建官网

在项目根目录运行 `python3 website/build.py --output <空目录>`。本地验证时，可以先创建一个空的临时目录再执行构建。

```bash
# 从项目根目录构建官网，输出到空目录。
website_output=$(mktemp -d)
python3 website/build.py --output "$website_output"
```

构建产物包含页面、样式、脚本和页面引用的媒体。构建默认将文档链接转换为 `https://github.com/yadenox/self-service-password-platform/blob/HEAD/` 下的 GitHub 链接。可以传入 `--repository owner/repo --ref commit`，将链接改到指定仓库并固定到某次提交。发布前打开输出目录的 `index.html`，检查中英文页面。

## 发布到 GitHub Pages

首次发布时，打开仓库的 **Settings → Pages**，在 **Build and deployment** 的 **Source** 中选择 **GitHub Actions**。然后在 **Actions** 打开官网工作流（`.github/workflows/website.yaml`），选择默认分支并点击 **Run workflow**。工作流完成后，从运行结果查看 Pages 网址。

## GitHub About 草稿

> 面向 Active Directory 和 OpenLDAP 的自托管账号自助服务。员工可重置密码、解锁账号，各目录域支持独立的身份验证策略、审批和审计记录。

可选的 GitHub Topics 包括 `active-directory`、`openldap`、`ldap`、`password-reset`、`password-self-service`、`account-recovery`、`oidc`、`self-hosted` 和 `docker-compose`。

## 发布简介草稿

### Active Directory 和 OpenLDAP 的自托管员工账号恢复服务

员工忘记工作账号密码或遇到账号锁定时，通常需要 IT 服务台核验身份，再到目录中重置密码或解锁。账号自助服务平台让员工在目录策略允许的范围内自行完成这些操作。

平台部署在组织自己的基础设施上，可接入 Active Directory 或 OpenLDAP。各目录域可以分别设置员工范围、登录方式和恢复规则。员工可使用目录登录，也可通过 OpenID Connect 登录。需要人工复核时，可为重置或解锁设置审批，并通过审计记录核对结果。

可观看账号恢复短片，也可以在本地用源码和隔离的模拟目录试用。仓库提供 Docker Compose 和 Linux 安装指南，安全说明涵盖目录权限和管理员访问。[GitHub 仓库](https://github.com/yadenox/self-service-password-platform)

## 分享建议

从 IT 服务台处理密码重置的实际工作讲起，展示员工怎样验证身份并完成密码重置。附上本地演示和安全说明，便于运维人员评估。可在欢迎项目分享的 Active Directory、LDAP 和自托管社区介绍项目，重点收集目录配置、恢复策略和仍需人工介入的环节这几方面的反馈。

## 首月安排建议

- **第 1 周**按发布版本核对双语 README、截图和本地演示，准备仓库简介与 Topics。
- **第 2 周**向 IT 运维人员分享恢复流程，附上演示和安全说明。
- **第 3 周**收集目录配置、恢复策略及仍需服务台介入环节的反馈。
- **第 4 周**修正可复现的问题，更新指南并重新验证演示。
