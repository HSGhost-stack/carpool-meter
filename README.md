# 拼车油表 (`carpool-meter`)

面向 Antigravity 家庭组/熟人拼车的**零反代、零第三方依赖、跨平台（Windows / Linux / macOS）**共享额度透明记账、在线额度分配与自动拦截工具。

通过 Antigravity 原生生命周期钩子（`SessionStart` / `PreInvocation` / `PostInvocation`）与自托管轻量记账服务端 + 远程 Web 管理后台配合，解决“家庭组共享池不显示各人用量、无法分配个人上限”的痛点，既不碰违规反代、不承担封号风险，又让车队全员对消耗一目了然。

---

## 核心功能

### 1. 远程 Web 管理后台（账号密码登录）
- **安全远程访问**：支持管理员账号密码登录（PBKDF2-HMAC-SHA256 哈希存储 + HttpOnly 签名 Cookie + 单 IP 登录防爆破限流），支持后台在线改密。
- **高颜值实时油表**：暗黑仪表盘风格（自适应电脑与手机浏览器），顶部展示全车近 5 小时 & 近 7 天分段堆叠总油表，清晰对比各成员占比。
- **在线可视化分配额度（热生效）**：通过滑块与数字输入框实时调整每位成员的 5h / 7d 上限，内置 **均分 (1:1:1)**、**4:3:3**、**5:2.5:2.5** 一键配比，支持**一键开关 5 小时短窗口限制（Ultra 套餐默认关闭，仅按 7 天周上限拦截）**、在线增删成员、修改昵称、清零记录，保存即自动持久化并生效，无需重启服务。
- **策略与权重热更新**：在线修改全车总池、滚动窗口、各模型倍率（Flash / Pro / High / Opus）、轻量模型超额豁免开关以及插件密钥 `team_token`。
- **一键生成队友配置**：每个成员卡片支持一键弹出并复制专属 `config.json`，发给队友直接粘贴就能接入。

### 2. Antigravity 原生插件（Windows / Linux / macOS）
- **零 Token 消耗的实时油表（`SessionStart`）**：新开会话顶部渲染全车关联成员近 5h / 7d 用量占比，仅展示给用户、不发给模型、不花任何 Token。
- **80% 预警 + 100% 自动拦截（`PreInvocation`）**：超过个人配额上限时在调用模型前自动拦住，并附带全车关联成员实时用量；默认支持**超额后切换 `Flash / Lite` 轻量模型豁免放行**。
- **模型倍率 + 文本增量记账（`PostInvocation`）**：自动记录调用次数、模型分布与文本增量，SQLite 持久化存储。
- **官方 `/usage` 校准**：支持在后台或命令行记录官方剩余百分比，用于对齐权重与防漏记。

---

## 目录结构

```text
carpool-meter/
├── server/                         # Linux 小服务器记账端 + Web 管理后台（纯 Python 3 标准库）
│   ├── server.py
│   ├── server_config.example.json
│   ├── carpool-meter.service       # systemd 常驻服务模板
│   └── web/
│       └── index.html              # 现代化暗黑风 Web 管理控制台（零外部 CDN 依赖）
├── plugin/
│   └── carpool-meter/              # Antigravity 原生插件包
│       ├── plugin.json
│       ├── hooks.json
│       ├── config.example.json
│       ├── scripts/quota_hook.py
│       └── skills/check-carpool-quota/SKILL.md
├── install_linux.sh                # Linux / macOS 一键安装脚本
└── install_windows.ps1             # Windows (PowerShell) 一键安装脚本
```

---

## 快速开始

### 1. 部署 Linux 小服务器与远程管理后台

```bash
git clone https://github.com/HSGhost-stack/carpool-meter.git /opt/carpool-meter
cd /opt/carpool-meter/server
cp server_config.example.json server_config.json

# 生成强密码哈希（可选，也可先改明文后在网页后台直接修改）
python3 server.py --hash-password '你的强密码'

# 编辑配置：修改 admin_username / admin_password / team_token
nano server_config.json

# 前台试跑
python3 server.py -c server_config.json
```

**配置 systemd 开机自启**：

```bash
sudo cp /opt/carpool-meter/server/carpool-meter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now carpool-meter
sudo systemctl status carpool-meter
```

放行端口 `18765` 后，电脑或手机浏览器直接访问：

```text
http://你的服务器IP:18765/
```

使用配置的管理员账号密码登录，即可在线管理全车额度、查看实时油表、一键复制各队友的接入配置。

> **远程外网访问建议（可选）**：如果你有域名，推荐套一层 Nginx HTTPS 反代（自动启用 `Secure` Cookie）：
> ```nginx
> location / {
>     proxy_pass http://127.0.0.1:18765;
>     proxy_set_header Host $host;
>     proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
>     proxy_set_header X-Forwarded-Proto $scheme;
> }
> ```

---

### 2. 车队成员各自安装 Antigravity 插件

克隆本仓库（或下载 ZIP 解压）：

```bash
git clone https://github.com/HSGhost-stack/carpool-meter.git
cd carpool-meter
```

#### Linux / macOS
```bash
bash install_linux.sh
```

#### Windows（PowerShell）
```powershell
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
```

安装脚本会自动探测本机 Python 3、适配 `hooks.json` 与 `config.json`，并将插件安装到 Antigravity 全局插件目录：
- Linux / macOS：`~/.gemini/config/plugins/carpool-meter/`
- Windows：`%USERPROFILE%\.gemini\config\plugins\carpool-meter\`

最后打开 Antigravity 的 **Plugins / Customizations** 页面，启用 **「拼车油表 (`carpool-meter`)」** 即可生效（默认关闭，防止未填配置前误触发）。

---

## 常用命令行

```bash
# 查看全车关联成员实时汇总
python3 ~/.gemini/config/plugins/carpool-meter/scripts/quota_hook.py --status

# 记录一次官方 /usage 看到的剩余百分比（例如 62%）
python3 ~/.gemini/config/plugins/carpool-meter/scripts/quota_hook.py --calibrate 62 --note "刚看了一眼/usage"
```

---

## 声明

- 本工具完全基于 Antigravity 官方本地 Hooks / Plugins 机制实现，不触碰账号凭证，不进行任何代理或接口逆向。
- 额度统计基于调用模型权重与对话文本增量估算，属于熟人拼车的透明记账与自觉软拦截工具，建议结合官方 `/usage` 在后台微调权重与各成员限额。
