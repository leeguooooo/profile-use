<p align="center">
  <img src="assets/hero.png" alt="一张画得很烂的在留卡" width="640">
</p>

# profile-use

**中文** | [English](README.md)

用一份本地档案填写注册、结账和入职表单。先用虚构资料试填，再检查目标网站和即将提交的字段。

它属于 `*-use` 家族（`iphone-use`、浏览器自动化、computer use）：那些 skill 负责操作设备，**profile-use 负责提供往表单里填的数据**。

个人资料、填表规则、住房和办事准备归 profile-use；机器配置、操作经验归 memory-use；密码、卡号、证件号和私钥归 Bitwarden。个人资料仍从 profile-use 读取，敏感字段按引用去保险库取值。备份保留历史数据，不作为另一份日常编辑来源。具体分工见 [数据归属和同步](references/sync-model.md)。

<p align="center">
  <a href="#安装">安装</a> · <a href="#创建私有档案">创建私有档案</a> · <a href="#常用命令">常用命令</a> · <a href="#证件原图">证件原图</a>
</p>

提交表单后，目标网站会收到所填内容。示例、问题反馈和截图请用虚构资料。

## "我的数据会泄露吗？"

<p align="center">
  <img src="assets/privacy.png" alt="一把心力交瘁的挂锁，叉掉了 git、聊天气泡和长眼睛的云" width="360">
</p>

这是用户最关心的问题，所以把整个模型摆在最前面：

| 你的数据 | 在哪里 | 不在哪里 |
| --- | --- | --- |
| 档案 JSON（姓名、地址、电话、银行、证件号） | 你自己的 iCloud Drive 或 `~/.config`，文件权限 600 | 不在本仓库，不在我们的云服务（根本没有），不在模型训练数据里 |
| 证件原图（在留卡、银行卡……） | 和档案放在一起，权限 600 | 不进 Git，不在 `/tmp` 里残留——skill 用完会自己清理 |
| 聊天 / 回复里展示的值 | 默认脱敏（`t***@example.com`、`********2590`） | 明文只在你明确要求时才出现在对话里 |

写死在 `SKILL.md` 里的硬规则：

1. **绝不编造数据。** 缺字段 → 问你，或留空。
2. **默认脱敏。** Agent 平时只看打码的值；明文只在敲进表单的那一刻读取。
3. **高敏字段闸门。** 支付卡、银行账户、政府证件、税号、生日：每次填写或展示前都单独向你确认。
4. **绝不自动提交。** 表单只在你看过脱敏摘要、明确批准后才提交。
5. **原件上传逐次确认。** 即使文字自动填写已经获批。
6. **域名校验。** 浏览器自动化填写前核实真实域名，遇到仿冒域名直接停。

这个公开仓库只包含代码、schema 和占位模板。`.gitignore` 挡住了 `*.profile.json`；明文个人数据永远不属于 Git——我们的不行，你的也不行。

### 那大模型本身呢？中转站呢？

诚实的回答——数据有三条通道，安全程度完全不同：

| 通道 | 它能看到什么 | 结论 |
| --- | --- | --- |
| 辅助脚本（`scripts/profile_use.py`） | 读取本地资料；显式保险库读取和 `sync` 调用 bitwarden-use。 | 同步会把本机加密后的数据发到你配置的 Bitwarden/Vaultwarden 服务器。 |
| 模型服务商（Claude / OpenAI / ……） | Agent 读取的值**确实**会进入对话上下文，随 API 请求通过 TLS 发给模型。这是所有 LLM 驱动的自动填表都绕不开的。 | 安全性取决于服务商的 API 数据政策（主流厂商默认不用 API 流量训练）。默认脱敏让会话大部分时间只有打码值；明文按字段、只在填写瞬间读取。 |
| **第三方 API 中转站 / 代理 / 二道贩子** | 每个请求的**完整明文**，包括 agent 读到的任何原始值。 | **别用。** 如果你的 agent 走的中转站是你不敢把身份证递过去的人开的，这个 skill 保护不了你。用官方端点、你自己控制的企业网关，或者本地模型。 |

实用守则：

- 走官方服务商端点：内置的脱敏 + 按字段取明文 + 高敏闸门就是为这个场景设计的。
- 走任何中转站或来路不明的代理：让 agent 填低敏字段，卡号 / 证件号 / 银行信息自己手敲。
- 完全本地的模型（Ollama、llama.cpp 等）：数据根本不出机器——最强配置。
- skill 永远不会把高敏字段批量倒进上下文：`values` 默认排除它们，除非你点名某个字段。一次填表暴露的只有那张表单真正需要的字段。

## 它是做什么的

<p align="center">
  <img src="assets/how-it-works.png" alt="iCloud 文件、一个呆机器人和一个注册表单，用歪歪扭扭的箭头连着" width="640">
</p>

你维护一份 `personal.profile.json`（还可以有 `work`、`family`、`jp` 等多份档案）。任何表单需要你的信息时，agent 把表单字段映射到档案的点路径，填上正确的值：

- **文字字段** —— 姓名、假名、生日、地址（支持 `address.jp.*` 这类国家变体）、电话、邮箱、邮编、银行、税号、发票抬头、偏好设置。
- **证件原图** —— 在留卡照片、个人番号卡、银行卡：作为附件和档案存在一起，KYC 表单要上传照片时按路径取用。
- **越用越全** —— 每次真实注册中遇到的新字段都会回存进档案，下一张表单更快。

## 配合你的自动化栈

<p align="center">
  <img src="assets/automation.png" alt="一台电脑、一部手机和一台笔记本，可怜兮兮地从同一份档案里取数据填表" width="640">
</p>

profile-use 是**数据层**。屏幕交给谁开都行：

| 驱动器 | 场景 |
| --- | --- |
| 浏览器自动化（Claude in Chrome、agent-browser、computer use） | 网站自动注册、结账、KYC 照片上传 |
| `iphone-use` | iOS 原生 App 内的注册引导流程 |
| 桌面自动化（computer use、cua-driver） | 桌面应用注册 |

流程永远一样：驱动器读表单 → profile-use 出值（明文只在填写瞬间出现）→ 高敏字段和最终提交等你确认。

## 安装

```bash
npx skills add leeguooooo/profile-use
```

或者用 GitHub URL：

```bash
npx skills add https://github.com/leeguooooo/profile-use
```

或者用安装脚本：它把仓库克隆到 `~/.agents/use-family/profile-use`，给 Claude Code / Codex 链接 skill，并开启 leak-scan pre-commit hook。重新运行即可更新：

```bash
curl -fsSL https://raw.githubusercontent.com/leeguooooo/profile-use/main/install.sh | sh
```

## 创建私有档案

```bash
python3 scripts/profile_use.py init --profile personal
python3 scripts/profile_use.py path --profile personal
python3 scripts/profile_use.py doctor --profile personal
```

默认优先使用 iCloud Drive（可用时）：

```text
~/Library/Mobile Documents/com~apple~CloudDocs/Agent Profiles/profile-use
```

脚本检查 iCloud Drive 根目录，首次写入时自动创建 `Agent Profiles/profile-use`。iCloud 不可用时回退到 `~/.config/profile-use`。

自定义位置：

```bash
export PROFILE_USE_DIR="/private/path/to/profile-use"
```

## 常用命令

```bash
python3 scripts/profile_use.py show --profile personal
python3 scripts/profile_use.py values --profile personal
python3 scripts/profile_use.py values --profile personal contact.email address.postal_code
python3 scripts/profile_use.py get --profile personal contact.email address.postal_code
python3 scripts/profile_use.py get --profile personal --reveal contact.email
python3 scripts/profile_use.py set --profile personal contact.email "me@example.com"
python3 scripts/profile_use.py set --profile personal preferences.marketing_opt_in false --json
python3 scripts/profile_use.py unset --profile personal preferences.marketing_opt_in
python3 scripts/profile_use.py list-fields --profile personal --filled
python3 scripts/profile_use.py check --profile personal
```

两种输出模式：

- **`values`** —— 明文值，用于往表单里填。不带字段时输出所有已填低/中敏字段的 `{点路径: 值}` 平铺映射（高敏字段除非点名或加 `--include-sensitive`，否则不出现）。
- **`show` / `get`** —— 默认脱敏，用于确认结构或向用户汇报。加 `--reveal` 看明文。

绝不要把脱敏值（`t***@example.com`）填进表单——填表一律用 `values`。

## 证件原图

给需要上传照片的表单用（KYC、工资、身份验证）：

```bash
python3 scripts/profile_use.py attach ~/Downloads/card.jpg --doc residence_card_front --label "在留カード 表面" --move
python3 scripts/profile_use.py attachments --profile personal
python3 scripts/profile_use.py attachment-path --doc residence_card_front
python3 scripts/profile_use.py detach --doc residence_card_front
```

附件存在档案旁边（`<档案目录>/attachments/<profile>/`，权限 600），随档案一起同步、永不进 Git；元数据（标签、来源、收录日期、sha256）记录在档案 JSON 的 `documents.<doc>` 下。

## 随时间补充信息

档案就该在真实注册中越用越全。遇到缺的可复用字段，用点路径补上：

```bash
python3 scripts/profile_use.py set --profile personal identity.name_kana "..."
python3 scripts/profile_use.py set --profile personal address.jp.prefecture "..."
python3 scripts/profile_use.py set --profile personal invoice.receipt_name "..."
```

国家特有或站点特有的字段用灵活的嵌套路径。不要保存一次性验证码、CAPTCHA 文本、临时链接、密码或会话令牌。

## 登录

agent 遇到登录页会自己登录。密码从 Bitwarden / Vaultwarden 密码库里取（[bitwarden-use](https://github.com/leeguooooo/bitwarden-use)），二次验证看网站发到哪：TOTP 从密码库条目里取，短信验证码用 [message-use](https://github.com/leeguooooo/message-use) 读，邮件验证码和登录链接用 [mail-use](https://github.com/leeguooooo/mail-use) 读。主密码只在第一次设置时输一次，之后密码库锁了会自动解锁（先用 macOS 钥匙串，不行再弹 bitwarden-use 的密码框）。

```bash
python3 scripts/profile_use.py vault-status                    # 密码库和验证码来源状态，不含任何密钥
python3 scripts/profile_use.py code --wait 120s --from GitHub  # 等从现在起收到的最新短信/邮件验证码
```

验证码只用一次，不会存下来。

## 同步建议

日常档案用 iCloud Drive。银行卡、账户、密码、恢复码、政府证件交给密码管理器。GitHub 只放 skill 代码、schema、占位示例或加密备份。

永远不要提交明文档案数据。

## 从 personal-autofill 迁移

本项目原名 `personal-autofill`。老安装继续可用——GitHub 自动重定向仓库地址，脚本仍认旧环境变量 `PERSONAL_AUTOFILL_DIR`，新数据目录不存在时自动回退到旧的 `personal-autofill` 目录。想收敛到新名字：

```bash
# 1. 用新名字重装 skill
npx skills remove personal-autofill -g
npx skills add leeguooooo/profile-use -g

# 2. 重命名数据目录（可选——回退机制永久有效）
mv "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Agent Profiles/personal-autofill" \
   "$HOME/Library/Mobile Documents/com~apple~CloudDocs/Agent Profiles/profile-use"

# 3. 如果导出过旧环境变量，换个名字
export PROFILE_USE_DIR="..."   # 原 PERSONAL_AUTOFILL_DIR
```

## 插图为什么长这样

它们就是按这个项目处理你数据的方式画出来的：本地、糙、但完全透明。

<!-- use-family -->
## `*-use` 家族

一组小而互相独立的 CLI，各自把 agent 的手伸到一个真实的东西上。装法都一样：
`curl … install.sh | sh` 装命令，`npx skills add leeguooooo/<name>` 教会 agent，输出都是 JSON。

| 仓库 | 给 agent 的能力 |
|---|---|
| [chrome-use](https://github.com/leeguooooo/chrome-use) | 一个真浏览器：带登录态操作、填表、抓数据、截图 |
| [mail-use](https://github.com/leeguooooo/mail-use) | 邮箱：读、搜、发、清理，Gmail / QQ / 163 / 任意 IMAP |
| [iphone-use](https://github.com/leeguooooo/iphone-use) | 一台真 iPhone：点按、输入、截屏、导出手机上的数据 |
| [wechat-use](https://github.com/leeguooooo/wechat-use) | macOS 微信：发消息、查联系人和聊天记录 |
| [discord-use](https://github.com/leeguooooo/discord-use) | Discord：消息、频道、论坛、webhook（纯 REST，Rust） |
| [cookie-use](https://github.com/leeguooooo/cookie-use) | 同一站点的多个登录态：抓取、切换、注入 |
| [bitwarden-use](https://github.com/leeguooooo/bitwarden-use) | Bitwarden / Vaultwarden：无头 passkey（FIDO2）登录 |
| [chatgpt-use](https://github.com/leeguooooo/chatgpt-use) | 把 ChatGPT 订阅当成编码 agent 的后端，不用 API key |
| [computer-use](https://github.com/leeguooooo/computer-use) | macOS 桌面本身 |
| [pixcake-use](https://github.com/leeguooooo/pixcake-use) | 只读探查 PixCake：快照 / diff / SQLite 检查 |
