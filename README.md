# 拼车油表 (`carpool-meter`)

面向 Antigravity 家庭组/熟人拼车的**零反代、零第三方依赖、跨平台（Windows / Linux / macOS）**共享额度透明记账与自动拦截插件。

通过 Antigravity 原生生命周期钩子（`SessionStart` / `PreInvocation` / `PostInvocation`）与自托管轻量记账服务端配合，解决“家庭组共享池不显示各人用量、无法分配个人上限”的痛点，既不碰违规反代、不承担封号风险，又让车队全员对消耗一目了然。

---

## 核心功能

- **零 Token 消耗的实时油表（`SessionStart`）**：新开会话顶部渲染全车关联成员近 5 小时 / 近 7 天用量占比，仅展示给用户、不发给模型、不消耗任何 Token。
- **80% 预警 + 100% 超额拦截（`PreInvocation`）**：达到个人配额上限时在发请求前自动拦截，并附上全车关联成员当前实时用量。
- **超额后轻量模型自动豁免**：高配模型用超后，默认切回 `Flash / Lite` 等轻量模型仍可继续使用（可在服务端配置开关）。
- **模型倍率 + 文本增量记账（`PostInvocation`）**：按模型权重与本地对话增量估算积分，SQLite 持久化存储，自动清理 30 天前历史。
- **Web 实时看板 & 对话内一键查询**：服务端自带浏览器可视化看板（电脑/手机直看），客户端支持在对话里直接询问车队实时用量。
- **官方 `/usage` 校准记录**：任意成员查看官方 `/usage` 剩余百分比后可一键记录校准，方便对齐权重。

---

## 目录结构

```text
carpool-meter/
├── server/                       # Linux 小服务器记账端（纯 Python 3 标准库 + SQLite）
│   ├── server.py
│   ├── server_config.example.json
│   └── carpool-meter.service     # systemd 常驻服务模板
├── plugin/
│   └── carpool-meter/            # Antigravity 原生插件包
│       ├── plugin.json
│       ├── hooks.json
│       ├── config.example.json
│       ├── scripts/quota_hook.py
│       └── skills/check-carpool-quota/SKILL.md
├── install_linux.sh              # Linux / macOS 一键安装脚本
└── install_windows.ps1           # Windows (PowerShell) 一键安装脚本
```

---

## 快速开始

### 1. 部署 Linux 小服务器记账端

```bash
git clone https://github.com/HSGhost-stack/carpool-meter.git /opt/carpool-meter
cd /opt/carpool-meter/server
cp server_config.example.json server_config.json
# 修改 team_token 以及成员名称/配额（支持 1:1:1 或 4:3:3 等自定义比例）
nano server_config.json

# 前台测试启动
python3 server.py -c server_config.json
```

**配置 systemd 开机自启**：

```bash
sudo cp /opt/carpool-meter/server/carpool-meter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now carpool-meter
sudo systemctl status carpool-meter
```

放行端口 `18765`（推荐用 Nginx 反代加 HTTPS），浏览器访问以下地址即可看到全车实时看板：

```text
http://你的服务器IP:18765/?token=你的team_token
```

---

### 2. 车队成员各自安装 Antigravity 插件

克隆本仓库（或直接下载 ZIP 解压）：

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

安装脚本会自动探测本机 Python 3、生成适配系统的 `hooks.json` 与 `config.json`，并将插件安装到 Antigravity 全局插件目录：
- Linux / macOS：`~/.gemini/config/plugins/carpool-meter/`
- Windows：`%USERPROFILE%\.gemini\config\plugins\carpool-meter\`

最后打开 Antigravity 的 **Plugins / Customizations** 页面，启用 **「拼车油表 (`carpool-meter`)」** 即可生效（默认关闭，防止未填配置前误触发）。

---

## 常用命令

```bash
# 查看全车关联成员实时汇总
python3 ~/.gemini/config/plugins/carpool-meter/scripts/quota_hook.py --status

# 记录一次官方 /usage 看到的剩余百分比（例如 62%）
python3 ~/.gemini/config/plugins/carpool-meter/scripts/quota_hook.py --calibrate 62 --note "刚看了一眼/usage"
```

---

## 声明

- 本工具完全基于 Antigravity 官方本地 Hooks / Plugins 机制实现，不触碰账号凭证，不进行任何代理或接口逆向。
- 额度统计基于调用模型权重与对话文本增量估算，属于熟人拼车的透明记账与自觉软拦截工具，建议结合官方 `/usage` 定期微调 `server_config.json` 中的权重与限额。
