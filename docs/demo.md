# 本地演示

**简体中文** · [English](en/demo.md) · [文档首页](README.md)

本地演示运行实际的 Django 员工门户和管理控制台。Headquarters 和 Research 两个目录域使用内存中的模拟 Active Directory，可以用虚构账号试用登录、改密、忘记密码、解锁和审批。邮件验证码会直接显示在启动演示的终端中。

## 启动

准备源代码和 Python 3.12，在项目根目录的 Python 虚拟环境中运行以下命令。首次体验需要安装项目依赖。依赖安装完成后，运行演示无需联网。

```bash
# 在虚拟环境中安装项目依赖，已安装时可跳过。
python -m pip install -r requirements.txt

# 使用默认地址 127.0.0.1:8765 启动演示。
python -m tests.lab.demo
```

终端第一条 JSON 的 `event` 为 `ready`。打开 `origin` 中的地址，再进入员工登录页。点击页面上的语言菜单可切换简体中文和英文。如果默认端口被占用，可加 `--port 0`，再打开终端显示的实际地址。

| 目录域 | 账号 | 初始状态 |
| --- | --- | --- |
| Headquarters | `alex.morgan` | 可登录 |
| Headquarters | `jamie.lee` | 已锁定，解锁无需审批 |
| Research | `taylor.park` | 已锁定，已有一条待审批的解锁请求 |

三个员工的初始密码均为 `Demo!Employee48`。本地管理账号为 `demo-admin`，密码为 `Demo!Admin2026`。各账号的 `recoveryCode` 是本次启动生成的一次性备用恢复码。

## 员工登录、改密和找回

1. 打开 `/login`，选择 Headquarters，以 `alex.morgan` 登录。进入员工服务中心后选择修改密码，将初始密码改为 `Demo!Changed29`，然后用新密码重新登录。
2. 退出员工账号。在登录页点击「忘记密码」，确认组织为 Headquarters，填写 `alex.morgan` 并选择邮箱验证码。提交后，从终端最新的 `recovery_code` 记录中复制 `code`。`recipient` 应为 `alex.morgan@hq.example.invalid`。
3. 在同一浏览器会话中输入验证码，将密码设为 `Demo!Reset37`。看到重置成功后，用该密码重新登录。同一邮箱两次发送之间至少间隔 60 秒。
4. 退出后，从登录页选择解锁账号，或直接打开 `/recover?operation=unlock&realm=headquarters`。按相同的邮件验证流程解锁 `jamie.lee`，然后以该账号和初始密码登录。

备用恢复码也可用于找回。选择「备用恢复码」并输入 `ready` 记录里对应账号的 `recoveryCode`。要试用验证器动态码，可从已登录账号的安全中心设置验证器，再在找回时选择该方式。

## 用模拟短信重置密码

默认启动时不启用短信。要试用短信重置，从项目根目录另起一个演示进程。

```bash
# 使用空闲的本机端口，开启模拟短信。
python -m tests.lab.demo --port 0 --test-sms
```

1. 打开终端 `ready` 记录里的 `origin`。从员工登录页点击「忘记密码」，选择 Headquarters，输入 `alex.morgan`。
2. 选择「短信验证码」并点击「继续」。终端会出现一条 `sms_recovery_code` 记录。本地模拟传输会接收发往虚构号码的请求，不会对外发送短信。
3. 在原浏览器页面输入记录中的 `code`，点击「验证」，设置新密码。看到重置成功后，返回登录页，用新密码进入员工服务中心。

观看[短信重置密码演示](screenshot/sms-recovery-demo.mp4)。要重录中文和英文视频及配图，请在已安装项目依赖的 Python 虚拟环境中使用 Node.js 和带 `libx264` 的 FFmpeg，再从项目根目录运行下列命令。可用 `SSPP_TEST_PYTHON`、`SSPP_CHROMIUM_BIN` 和 `SSPP_FFMPEG` 指定对应程序的绝对路径。

```bash
# 安装项目锁定的浏览器录制依赖，已有时可跳过。
npm --prefix frontend ci
(cd frontend && npx playwright install chromium)

# 录制两种语言，保存到各自的截图目录。
node tests/lab/capture_sms.mjs

# 单独录制简体中文，写入临时目录。
node tests/lab/capture_sms.mjs zh-hans /tmp/sspp-sms-zh
```

## 管理控制台与审批

1. 打开 `/console/login/`，输入本地管理账号和密码。二次验证时，输入终端 `ready` 记录中的 `admin.recoveryCode`。再次登录或需要重新验证时，可将 `admin.otpSecret` 添加到 TOTP 验证器并输入当前动态码。
2. 从控制台首页打开配置中心，在目录域模块中查看 Headquarters 和 Research 的示例配置。也可打开 `/console/settings/?group=research.ldap` 查看 Research 的目录连接。
3. 在控制台导航中切换到 Research，打开「审批」，批准 `taylor.park` 的待审批解锁请求。
4. 回到员工门户，打开 `/recover?operation=unlock&realm=research`，填写 `taylor.park` 并完成邮件验证。页面显示已批准后，提交解锁，再选择 Research 用初始密码登录。

演示只监听 `127.0.0.1`。进程使用内存 SQLite、内存缓存和合成目录适配器，配置由仓库示例生成。邮件验证码和启用后的模拟短信验证码都留在本机终端。演示不连接外部认证服务或服务重启代理。运行期间的密码、审批记录和配置草稿都会在退出后丢弃。用 `Ctrl+C` 停止，再启动即可恢复初始数据。

## 自动验证

```bash
# 在项目根目录启动一次端到端离线演练。
python -B -m unittest -v tests.test_local_demo
```

测试会在临时回环端口启动演示，验证登录、改密、邮箱找回、短信重置和解锁、审批及使用新密码登录。管理控制台使用本次启动随机生成的 TOTP 密钥，测试会提交错误码、有效码，并在另一次登录中重放有效码。短信使用虚构号码，经 Twilio 适配器构造请求后由本地模拟传输接收。命令只输出测试结果，无需浏览器、外部账号或服务商凭据。
