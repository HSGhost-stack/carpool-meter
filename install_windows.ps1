# Windows (PowerShell) 一键安装「拼车油表 (Carpool Meter)」Antigravity 插件
# 用法：在 PowerShell 中执行  powershell -ExecutionPolicy Bypass -File .\install_windows.ps1

$ErrorActionPreference = "Stop"

function Resolve-Python3 {
    # 优先检测 py -3，再检测 python，自动避开 Windows Store 假桩
    $candidates = @(
        @{ Exe = "py"; Args = @("-3", "--version"); Prefix = "py -3" },
        @{ Exe = "python"; Args = @("--version"); Prefix = "python" },
        @{ Exe = "python3"; Args = @("--version"); Prefix = "python3" }
    )
    foreach ($c in $candidates) {
        try {
            $cmd = Get-Command $c.Exe -ErrorAction SilentlyContinue
            if (-not $cmd) { continue }
            if ($cmd.Source -like "*WindowsApps*") { continue }
            $out = & $c.Exe @($c.Args) 2>&1
            if ($LASTEXITCODE -eq 0 -and ($out -match "Python 3")) {
                if ($c.Exe -eq "py") {
                    return "py -3"
                }
                return '"' + $cmd.Source + '"'
            }
        } catch {
            continue
        }
    }
    throw "未找到可用的 Python 3，请先从 https://www.python.org/downloads/ 安装 Python 3 并勾选 Add to PATH。"
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SrcDir = Join-Path $ScriptDir "plugin\carpool-meter"
$TargetDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\carpool-meter"

$PyPrefix = Resolve-Python3
Write-Host "检测到可用的 Python 3 命令: $PyPrefix" -ForegroundColor Green

$ParentDir = Split-Path -Parent $TargetDir
if (-not (Test-Path $ParentDir)) {
    New-Item -ItemType Directory -Path $ParentDir -Force | Out-Null
}
if (Test-Path $TargetDir) {
    Remove-Item -Path $TargetDir -Recurse -Force
}
Copy-Item -Path $SrcDir -Destination $TargetDir -Recurse -Force

# 自动改写 hooks.json 为当前 Windows 可直接运行的 Python 命令
$HooksPath = Join-Path $TargetDir "hooks.json"
$HooksJson = Get-Content -Path $HooksPath -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($prop in $HooksJson.PSObject.Properties) {
    foreach ($evt in @("SessionStart", "PreInvocation", "PostInvocation")) {
        $arr = $prop.Value.$evt
        if ($arr) {
            foreach ($item in $arr) {
                if ($item.command -like "python3 *") {
                    $rest = $item.command.Substring(8)
                    $item.command = "$PyPrefix $rest"
                }
            }
        }
    }
}
$HooksJson | ConvertTo-Json -Depth 10 | Set-Content -Path $HooksPath -Encoding UTF8

Write-Host ""
Write-Host "=== 配置车队记账服务端信息（直接回车可稍后手动编辑 config.json）===" -ForegroundColor Cyan
$ServerUrl = Read-Host "Linux 记账服务地址 (例如 http://1.2.3.4:18765)"
$TeamToken = Read-Host "车队共享密钥 (team_token)"
$MemberId  = Read-Host "你的成员 ID (例如 member-a / member-b / member-c)"

$ConfigPath = Join-Path $TargetDir "config.json"
if ($ServerUrl -and $MemberId) {
    $CfgObj = @{
        server_url = $ServerUrl.Trim().TrimEnd("/")
        team_token = $TeamToken.Trim()
        member = $MemberId.Trim()
        fail_open = $true
        show_banner_on_session_start = $true
        timeout_seconds = 3
    }
    $CfgObj | ConvertTo-Json -Depth 5 | Set-Content -Path $ConfigPath -Encoding UTF8
    Write-Host "已生成配置文件: $ConfigPath" -ForegroundColor Green
} else {
    Copy-Item -Path (Join-Path $TargetDir "config.example.json") -Destination $ConfigPath -Force
    Write-Host "已复制模板配置，请稍后编辑: $ConfigPath" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "安装完成！插件目录: $TargetDir" -ForegroundColor Green
Write-Host "下一步：在 Antigravity 的 Plugins / Customizations 页面启用「拼车油表 (Carpool Meter) (carpool-meter)」。"
Write-Host "测试连通性：$PyPrefix `"$TargetDir\scripts\quota_hook.py`" --status"
