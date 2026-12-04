# 拼车油表 (`carpool-meter`)

> 面向 Google Antigravity 家庭组 / 熟人拼车的 **零反代、零第三方依赖、跨平台（Windows / Linux / macOS）** 共享额度透明记账、远程 Web 额度分配与自动拦截工具。

---

## 一、项目目的与用途

### 为什么做这个工具？
购买 Google AI Ultra（20x / 5x）或 Pro 家庭组拼车时，官方存在两个痛点：
1. **黑盒共享池，容易伤感情**：家庭组所有成员共用一个额度池，官方既不支持给成员分配独立上限，也不显示每个人用了多少。一旦触发限流，熟人之间很容易互相猜忌，或者有人在不知情的情况下把公共池子刷爆。
2. **第三方反代方案风险极高**：市面上部分“把订阅转成 API 分发”的反代工具违反服务条款，不仅丢掉了 Antigravity 原生客户端的完整体验，还极易触发风控导致 200 刀主号与全车连坐封号。

### `carpool-meter` 怎么解决？
本工具**绝不做代理转发、绝不触碰任何 Google 账号凭证**，所有 AI 请求依然由每位成员的官方 Antigravity 客户端直连 Google。

它完全基于 Antigravity 官方原生插件与生命周期钩子（`SessionStart` / `PreInvocation` / `PostInvocation`）工作，配合你部署在自己 Linux 小服务器上的轻量记账端和远程 Web 管理后台，实现：
- **打破黑盒**：新开对话顶部自动渲染一行**零 Token 消耗**的实时油表，全车关联成员用了多少一目了然；
- **在线分额度**：车主用账号密码远程登录 Web 后台，随时用滑块或一键比例（`1:1:1`、`4:3:3`、`5:2.5:2.5`）给每个成员分配额度，保存即热生效；
- **防无意刷爆**：个人消耗到 80% 自动提醒，达到 100% 在发请求前自动拦截，默认支持切到 `Flash / Lite` 等轻量模型继续使用；
- **原生适配 Ultra 套餐**：内置「5 小时短窗口限制」开关，**默认关闭（Ultra 仅按 7 天周上限控制）**，Pro 等需要 5 小时窗口限制的套餐可在后台一键开启。

### 架构原理

```mermaid
flowchart LR
  subgraph 车队成员本机（Windows / Linux / macOS）
    A["队友 A · Antigravity<br/>(原生直连 Google)"]
    B["队友 B · Antigravity<br/>(原生直连 Google)"]
    C["队友 C · Antigravity<br/>(原生直连 Google)"]
  end

  subgraph 你的 Linux 小服务器
    S["carpool-meter 服务端<br/>(纯 Python3 + SQLite)"]
    W["远程 Web 管理后台<br/>(账号密码登录 / 在线调额)"]
    S --- W
  end

  A -- "Hook 仅上报消耗估算 & 查个人是否超额<br/>(不经过任何 AI 流量)" --> S
  B -- "X-Team-Token" --> S
  C -- "X-Team-Token" --> S
```

---

## 二、核心功能一览

### 1. Linux 服务端 & 远程 Web 管理后台
- **零第三方依赖**：纯 Python 3 标准库（`http.server` + `sqlite3`），无需 `pip install`，无需 Docker，1 核 512M 小机轻松常驻。
- **远程安全登录**：管理员账号密码登录，采用 `PBKDF2-HMAC-SHA256` 密码哈希 + `HttpOnly` 签名 Cookie + 单 IP 登录防爆破限频，支持在网页后台直接修改账号密码。
- **暗黑风实时油表看板**：自适应电脑与手机浏览器（零外部 CDN，国内秒开），顶部双分段彩色堆叠条直观展示全车消耗占比，10 秒自动刷新。
- **可视化热调额度**：拖动滑块或直接输入数字调整每位成员配额，一键套用 `均分 (1:1:1)`、`4:3:3`、`5:2.5:2.5`；支持在线增删成员、修改昵称、一键清零成员计数，保存后立即写盘热生效，**无需重启服务**。
- **Ultra 5 小时限制开关**：支持在「额度分配」或「策略与权重」一键开/关 5 小时限额拦截（默认关闭，仅按 7 天周上限拦截，近 5 小时数据仍作为活跃参考保留）。
- **一键生成队友配置**：每个成员卡片自带「接入配置」按钮，自动拼好服务器地址、团队密钥和成员 ID，一键复制发给队友即可。
- **模型权重与豁免策略**：可在线调整各模型消耗倍率（如 `flash: 1x`、`pro: 4x`、`high: 6x`、`opus: 8x`）以及超额后是否豁免轻量模型。

### 2. Antigravity 客户端插件（Windows / Linux / macOS）
- **零 Token 消耗状态条（`SessionStart`）**：通过 `metadata.user_markdown` 在聊天顶部渲染全车实时用量，仅用户可见，**完全不发给大模型、不浪费一个 Token**。
- **发前校验与拦截（`PreInvocation`）**：80% 温和预警、100% 拦断高耗模型并附上全车关联成员实时账本；支持 `fail_open: true`（默认开启），小服务器临时断网时自动放行，**绝不卡死正常开发**。
- **自动记账上报（`PostInvocation`）**：结合当前所选模型倍率与本地对话记录增量自动计分并上报。
- **对话内一键查账**：捆绑内置查询能力，在 Antigravity 聊天里直接问「查一下我们车队现在的额度使用情况」即可拉取明细。

---

## 三、详细使用方式

### 前置要求
- **服务端**：任意一台 Linux 小服务器，已安装 `Python 3.8+`（几乎所有 Linux 发行版自带）。
- **客户端**：每位车队成员的电脑（Windows / Linux / macOS）已安装 `Antigravity` 与 `Python 3.8+`。
- 服务端与客户端**均不需要安装任何第三方 Python 包**。

---

### 第一步：车主部署 Linux 记账服务端

#### 1. 拉取仓库代码
登录你的 Linux 小服务器，执行：

```bash
git clone https://github.com/HSGhost-stack/carpool-meter.git /opt/carpool-meter
cd /opt/carpool-meter/server
cp server_config.example.json server_config.json
```

#### 2. 修改服务端配置文件
编辑 `server_config.json`：

```bash
nano server_config.json
```

**重点修改下面 4 处**（其余项都可以在网页后台随时热修改）：
- `admin_username`：远程管理后台登录账号（默认 `admin`）；
- `admin_password`：远程管理后台登录密码（**务必修改**！也可用 `python3 server.py --hash-password '你的密码'` 生成哈希填入，或登录后在网页里直接修改）；
- `team_token`：车队插件与服务端通信的共享密钥（随便编一串复杂随机字符，例如 `cm_20x_a9f8e7d6`）；
- `enable_short_window_limit`：Ultra 套餐保持 `false`（仅按 7 天周上限拦截）；如果是 Pro 等有 5 小时硬限制的套餐可设为 `true`。

#### 3. 放行端口并前台试跑
先放行 `18765` 端口（以常见防火墙为例，同时记得在阿里云/腾讯云/AWS 等控制台安全组放行 TCP `18765`）：

```bash
# Ubuntu / Debian (ufw)
sudo ufw allow 18765/tcp

# CentOS / Rocky (firewalld)
sudo firewall-cmd --permanent --add-port=18765/tcp
sudo firewall-cmd --reload
```

前台启动测试：

```bash
python3 server.py -c server_config.json
```

看到 `拼车油表服务端已启动: http://0.0.0.0:18765` 即表示启动成功，按 `Ctrl+C` 可退出前台模式。

#### 4. 配置 systemd 开机自启（后台常驻）
仓库已附带现成的 `carpool-meter.service`（默认路径为 `/opt/carpool-meter/server`）：

```bash
sudo cp /opt/carpool-meter/server/carpool-meter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now carpool-meter
```

常用运维命令：

```bash
# 查看运行状态
sudo systemctl status carpool-meter

# 查看实时运行日志
sudo journalctl -u carpool-meter -f

# 后续拉取仓库新版本并重启
cd /opt/carpool-meter && git pull && sudo systemctl restart carpool-meter
```

#### 5. （可选）配置 Nginx + HTTPS 远程访问
如果你有域名，推荐挂一层 Nginx 反向代理开启 HTTPS（服务端会自动识别 `X-Forwarded-Proto: https` 并启用 `Secure` Cookie）：

```nginx
server {
    listen 443 ssl http2;
    server_name meter.你的域名.com;

    ssl_certificate     /path/to/fullchain.pem;
    ssl_certificate_key /path/to/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:18765;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

---

### 第二步：登录远程 Web 管理后台分配额度

1. 在电脑或手机浏览器打开：`http://你的服务器IP:18765/`（配了域名则打开 `https://meter.你的域名.com/`）。
2. 输入你在 `server_config.json` 里设置的 `admin_username` 和 `admin_password` 登录。
3. **修改默认密码**（如果刚才没改）：点击顶部 **「流水与安全」** → 填写新密码点击更新，系统会自动以 PBKDF2 哈希落盘保存。
4. **分配 3 位成员额度**：
   - 点击 **「额度分配」** 标签页；
   - 确认顶部 **「启用短窗口（5 小时）限额拦截」** 开关状态（Ultra 保持关闭即可，随时可切换）；
   - 修改各位成员的昵称，拖动滑块或直接点击顶部快捷按钮 **「均分 (1:1:1)」/「按 4:3:3」/「按 5:2.5:2.5」**；
   - 点击 **「保存配额分配（热生效）」**，立即生效。
5. **复制队友配置**：
   - 切回 **「实时油表」**，点击每位队友卡片下方的 **「接入配置」**；
   - 弹窗会自动生成该队友专属的 JSON（已自动填好服务器地址、`team_token` 和对应的 `member` ID），点 **「一键复制 JSON」** 发给对应队友即可。

---

### 第三步：车队成员各自安装 Antigravity 插件

每位车队成员（包括车主本人）在自己平时写代码的电脑上执行下面任意一种安装方式。

#### 方式 A：使用一键安装脚本（推荐）

先克隆仓库（或从 GitHub 页面右上角 `Code -> Download ZIP` 下载并解压）：

```bash
git clone https://github.com/HSGhost-stack/carpool-meter.git
cd carpool-meter
```

##### Windows（PowerShell）
在 `carpool-meter` 目录下打开 PowerShell 执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
```

> 脚本会自动探测本机真实可用的 Python 3（自动避开 Windows Store 假桩 `python3.exe`），把 `hooks.json` 适配为 Windows 可执行命令，并引导你输入以下 3 项：
> 1. **Linux 记账服务地址**：例如 `http://1.2.3.4:18765`
> 2. **车队共享密钥 (`team_token`)**：找车主拿
> 3. **你的成员 ID**：例如 `member-a`、`member-b`、`member-c`（必须与后台一致）

##### Linux / macOS
在 `carpool-meter` 目录下打开终端执行：

```bash
bash install_linux.sh
```

按提示依次输入 **服务地址**、**team_token** 和 **你的成员 ID** 即可。

---

#### 方式 B：手动复制安装（不运行脚本）

1. 将仓库中的 `plugin/carpool-meter/` 整个文件夹复制到 Antigravity 全局插件目录：
   - **Linux / macOS**：`~/.gemini/config/plugins/carpool-meter/`
   - **Windows**：`%USERPROFILE%\.gemini\config\plugins\carpool-meter\`
2. 在该目录下新建 `config.json`，直接粘贴车主从 Web 后台点「接入配置」复制给你的 JSON 内容：
   ```json
   {
     "server_url": "http://你的服务器IP:18765",
     "team_token": "车队共享密钥",
     "member": "member-b",
     "fail_open": true,
     "show_banner_on_session_start": true,
     "timeout_seconds": 3
   }
   ```
3. *(仅 Windows 手动安装需注意)* 如果你本机命令行没有 `python3` 命令（只有 `python` 或 `py`），把插件目录下 `hooks.json` 中的 `python3 ` 替换为 `python ` 或 `py -3 `。

---

#### 启用插件 & 验证连通性

1. **在 Antigravity 中启用**：
   插件出厂默认关闭（避免未配置前误报），安装完成后打开 Antigravity → **Plugins / Customizations** 页面 → 找到 **「拼车油表 (`carpool-meter`)」** 打开开关，立即热生效。

2. **命令行自检连通性**：
   - Linux / macOS：
     ```bash
     python3 ~/.gemini/config/plugins/carpool-meter/scripts/quota_hook.py --status
     ```
   - Windows（PowerShell）：
     ```powershell
     py -3 "$env:USERPROFILE\.gemini\config\plugins\carpool-meter\scripts\quota_hook.py" --status
     ```
   如果正常打印出全车 3 位成员的汇总明细，说明客户端已经成功接通服务端！

---

### 第四步：日常使用与校准技巧

1. **新开对话自动看油表（零 Token 消耗）**
   开启插件后，每次新建 Antigravity 对话顶部会自动出现一行只给你看的引用条，例如：
   > **车队近 7 天周额度账本（全车估算已用 42.0%，5h 限制已关）**
   > **车主(我)(你)** 周 `26.0%` (近5h `185分`) ｜ 队友B 周 `42.2%` (近5h `288分`) ｜ 队友C 周 `58.0%` (近5h `352分`)
   > 官方 `/usage` 最近校准（12-04 16:30）：剩余 `58.0%`

2. **随时在聊天里查全车明细**
   在 Antigravity 里直接问：「**查一下我们车队现在的额度使用情况**」，会自动拉取全车 3 人的周/5h 消耗及模型分布。

3. **结合官方 `/usage` 校准权重**
   因为本地钩子按“模型倍率 + 对话增量”估算消耗，建议运行 1~2 天后，某位成员在 Antigravity 里敲一次官方 `/usage` 查看真实剩余百分比：
   - **Web 后台录入**：点右上角「录入 `/usage` 校准」填入剩余百分比；
   - **命令行录入**：
     ```bash
     python3 ~/.gemini/config/plugins/carpool-meter/scripts/quota_hook.py --calibrate 58 --note "刚看了一眼/usage"
     ```
   - 如果发现估算值偏快或偏慢，车主直接去 Web 后台 **「策略与权重」** 调大/调小全车总池（`total_long_pool`）或模型倍率即可，保存立即生效。

4. **超额被拦截后怎么办？**
   - 如果开启了「超额后豁免轻量模型」（默认开启），切到 **Flash / Lite** 轻量模型即可继续完成日常任务；
   - 如果有紧急大活需要临时加额度，直接联系车主在 Web 后台 **「额度分配」** 拖动一下滑块或点「清零本周」即可秒放行。

---

## 四、配置项完整参考

### 服务端 `server/server_config.json`

| 字段 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `host` | string | `"0.0.0.0"` | 监听地址，`0.0.0.0` 表示允许远程访问 |
| `port` | int | `18765` | 监听端口 |
| `admin_username` | string | `"admin"` | 远程 Web 管理后台账号 |
| `admin_password` | string | `"change-me-admin-pass"` | 管理员密码（支持明文或 `pbkdf2$...` 哈希，后台改密自动存哈希） |
| `team_token` | string | — | 客户端插件鉴权密钥（放在 `X-Team-Token` 请求头中） |
| `enable_short_window_limit` | bool | `false` | 是否启用 5 小时短窗口限额拦截（Ultra 推荐 `false`，Pro 推荐 `true`） |
| `window_short_hours` | float | `5` | 短窗口统计时长（小时） |
| `window_long_days` | float | `7` | 长窗口统计时长（天） |
| `total_short_pool` | float | `1000` | 全车短窗口总池参考积分 |
| `total_long_pool` | float | `10000` | 全车周窗口总池参考积分 |
| `allow_light_models_over_quota` | bool | `true` | 超额后是否豁免轻量模型继续使用 |
| `light_model_keywords` | string[] | `["flash","lite","hydrogen"]` | 判定为轻量模型的名称关键词（不区分大小写） |
| `model_weights` | array | 见模板 | 不同模型关键词对应的消耗倍率 |
| `chars_per_point` | float | `4000` | 对话记录每增加多少字节折算 1 基础分 |
| `members` | object | 见模板 | 成员 ID 映射表，包含 `display_name`、`short_limit`、`long_limit` |

### 客户端 `config.json`

| 字段 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `server_url` | string | — | 记账服务端完整地址，例如 `http://1.2.3.4:18765` |
| `team_token` | string | — | 与服务端一致的共享密钥 |
| `member` | string | — | 本机对应的成员 ID（如 `member-a`） |
| `fail_open` | bool | `true` | 服务端连不上时是否放行（推荐 `true`，避免小机维护影响写代码） |
| `show_banner_on_session_start` | bool | `true` | 新开对话顶部是否展示零 Token 全车油表条 |
| `timeout_seconds` | float | `3` | 请求记账服务的超时时间（秒） |

---

## 五、常见问题（FAQ）

**Q1：装这个插件会导致 Google 封号吗？**
> 不会。它完全使用 Antigravity 官方支持的本地 `hooks.json` 机制，不修改客户端二进制、不提取账号 Cookie/OAuth Token、也不做任何流量代理。

**Q2：我的 Linux 小服务器临时重启或断网了，会把大家的 Antigravity 卡死吗？**
> 不会。客户端默认开启 `fail_open: true` 且请求超时为 3 秒，连不上记账服务器时会自动静默放行，不耽误正常工作。

**Q3：为什么 Windows 下用不了 `python3` 命令？**
> Windows 系统默认常把 `python3` 绑定到微软商店跳转桩。使用仓库自带的 `install_windows.ps1` 会自动避开微软商店假桩并绑定本机真实 Python 3 路径；手动安装请将 `hooks.json` 里的 `python3` 改为 `py -3` 或 `python`。

**Q4：积分估算和官方实际消耗有偏差怎么办？**
> 钩子拿不到 Google 后端的精确计费 Token，只能根据“模型倍率 × (1 + 文本增量 / 4000)”做相对估算。建议用 1~2 天后对照 `/usage` 实际消耗，在 Web 后台 **「策略与权重」** 中调整总池子和模型倍率即可越调越准。

**Q5：能防止有人故意卸载插件偷用吗？**
> 本地插件本质上是“防君子、治糊涂、破黑盒”的透明协定工具，无法阻止他人主动关闭插件或去网页端使用。但它具备极强的对账透明度：只要大家平时用 `/usage` 核对一次，如果官方总池骤降而三人账本几乎没涨，一眼就能发现存在未上报消耗。

---

## 六、License

MIT License
