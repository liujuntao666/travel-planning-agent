<#
日志技术演示 · 半自动化脚本
--------------------------------
每条命令都真实执行，结果从 app.log 里读出来，避免台上手敲出错。

用法：
  powershell -ExecutionPolicy Bypass -File .\scripts\demo-logs.ps1          菜单式，逐步确认
  powershell -ExecutionPolicy Bypass -File .\scripts\demo-logs.ps1 -All     连续执行第 1-7 步
  powershell -ExecutionPolicy Bypass -File .\scripts\demo-logs.ps1 -Step 2  只执行第 2 步
  powershell -ExecutionPolicy Bypass -File .\scripts\demo-logs.ps1 -BaseUrl http://127.0.0.1:8001
#>
param(
    [int]$Step = 0,
    [switch]$All,
    [string]$BaseUrl = "http://127.0.0.1:8001",
    [int]$PauseMs = 1500
)

$ErrorActionPreference = 'Stop'

# 脚本放在 scripts 目录下，项目根目录取上一级
$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $Root 'backend'))) { $Root = (Get-Location).Path }
$LogPath = Join-Path $Root 'backend\var\logs\app.log'
$LogDir = Split-Path -Parent $LogPath

function Write-Title($n, $t) {
    Write-Host ""
    Write-Host ("=" * 68) -ForegroundColor DarkCyan
    Write-Host ("  第 $n 步  $t") -ForegroundColor Cyan
    Write-Host ("=" * 68) -ForegroundColor DarkCyan
}

function Write-Cmd($c) {
    Write-Host ""
    Write-Host "  PS> $c" -ForegroundColor Yellow
}

function Write-Note($t) { Write-Host "  $t" -ForegroundColor DarkGray }
function Write-Ok($t) { Write-Host "  √ $t" -ForegroundColor Green }
function Write-Warn($t) { Write-Host "  ! $t" -ForegroundColor DarkYellow }
function Write-LogLine($t) { Write-Host "  $t" -ForegroundColor DarkCyan }

function Get-LineCount {
    if (-not (Test-Path $LogPath)) { return 0 }
    return (Get-Content $LogPath -Encoding UTF8 | Measure-Object -Line).Lines
}

function Get-Tail($n) {
    if (-not (Test-Path $LogPath)) { return @() }
    return Get-Content $LogPath -Encoding UTF8 -Tail $n
}

function Assert-Backend {
    if (-not (Test-Path $LogPath)) {
        Write-Warn "找不到日志文件：$LogPath"
        Write-Note "确认是从项目根目录下的 scripts 目录调用本脚本"
        return $false
    }
    try {
        $r = Invoke-WebRequest -Uri "$BaseUrl/health" -TimeoutSec 5 -UseBasicParsing
    }
    catch {
        Write-Warn "后端未响应：$BaseUrl/health"
        Write-Note "先启动后端：VS Code 按 F5 选「后端 FastAPI (:8001)」"
        Write-Note "或命令行：cd backend; .\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8001"
        return $false
    }
    Write-Ok "后端在线 HTTP $($r.StatusCode)（$BaseUrl）"
    return $true
}

function Step-1 {
    Write-Title 1 "双通道输出（控制台 + 文件）"
    Write-Note "同一个 logger 挂了 StreamHandler 和 RotatingFileHandler，两处内容一致"
    $before = Get-LineCount
    Write-Cmd 'Invoke-WebRequest http://127.0.0.1:8001/health -UseBasicParsing | Select-Object StatusCode'
    $r = Invoke-WebRequest -Uri "$BaseUrl/health" -UseBasicParsing
    Write-Ok "HTTP $($r.StatusCode)，body.status=$((ConvertFrom-Json $r.Content).status)"
    Start-Sleep -Milliseconds 400
    $added = (Get-LineCount) - $before
    Write-Ok "app.log 同步新增 $added 行，最新一行："
    Get-Tail 1 | ForEach-Object { Write-LogLine $_ }
    Write-Note "要现场直播写入过程：另开一个终端执行 Get-Content backend\var\logs\app.log -Tail 3 -Wait"
}

function Step-2 {
    Write-Title 2 "trace_id 全链路串联"
    Write-Cmd '$r = Invoke-WebRequest http://127.0.0.1:8001/health -UseBasicParsing; $r.Headers["X-Trace-Id"]'
    $r = Invoke-WebRequest -Uri "$BaseUrl/health" -UseBasicParsing
    $tid = $r.Headers['X-Trace-Id']
    if (-not $tid) {
        Write-Warn "响应头里没有 X-Trace-Id，检查 RequestLogMiddleware 是否注册"
        return
    }
    Write-Ok "响应头 X-Trace-Id = $tid"
    Start-Sleep -Milliseconds 400
    Write-Cmd "在 app.log 中检索 $tid"
    $hits = Get-Tail 300 | Select-String -Pattern $tid -SimpleMatch
    if ($hits) {
        $hits | ForEach-Object { Write-LogLine $_.Line }
    }
    else {
        Start-Sleep -Milliseconds 800
        Get-Tail 300 | Select-String -Pattern $tid -SimpleMatch | ForEach-Object { Write-LogLine $_.Line }
    }
    Write-Note "线上排障：用户报一个 trace_id，就能把这条请求的所有日志捞出来"
}

function Step-3 {
    Write-Title 3 "访问日志字段与采集范围"
    $before = Get-LineCount
    Write-Cmd 'Invoke-WebRequest http://127.0.0.1:8001/docs -UseBasicParsing | Out-Null'
    Invoke-WebRequest -Uri "$BaseUrl/docs" -UseBasicParsing | Out-Null
    Invoke-WebRequest -Uri "$BaseUrl/openapi.json" -UseBasicParsing | Out-Null
    Start-Sleep -Milliseconds 400
    $afterDocs = Get-LineCount
    Write-Ok "/docs 与 /openapi.json 新增访问日志 $($afterDocs - $before) 行（预期 0，被 _EXCLUDED_PATHS 排除）"
    Write-Cmd 'Invoke-WebRequest http://127.0.0.1:8001/health -UseBasicParsing | Out-Null'
    Invoke-WebRequest -Uri "$BaseUrl/health" -UseBasicParsing | Out-Null
    Start-Sleep -Milliseconds 400
    Write-Ok "对照请求 /health 新增 $((Get-LineCount) - $afterDocs) 行（预期 1）"
    Get-Tail 1 | ForEach-Object { Write-LogLine $_ }
    Write-Note "字段：method / path / status_code / duration_ms / user_id / trace_id"
    Write-Note "duration_ms 用 time.perf_counter() 计算，不受系统时钟回拨影响"
}

function Step-4 {
    Write-Title 4 "业务日志与 user_id"
    if (-not $All -and $Step -eq 0) {
        Write-Note "浏览器打开 http://localhost:5173，用 admin / 123456 登录，随便点两下后回来"
        [void](Read-Host "  登录完成后按回车继续")
    }
    else {
        Write-Note "先在前端 http://localhost:5173 用 admin / 123456 登录，日志里 user_id 才会从 - 变成数字"
    }
    $userLines = Get-Tail 400 | Select-String -Pattern 'user_id=(?!-)' | Select-Object -Last 4
    if ($userLines) {
        Write-Cmd "Get-Content backend\var\logs\app.log -Tail 20 | Select-String 'user_id='"
        $userLines | ForEach-Object { Write-LogLine $_.Line }
    }
    else {
        Write-Warn "最近 400 行还没有带 user_id 的请求，去前端登录一次即可"
    }
    $biz = Get-Tail 400 | Select-String -Pattern 'advisor reply|search_index_refreshed|password_reset_code_issued' | Select-Object -Last 3
    if ($biz) {
        Write-Ok "业务日志（logger 名就是模块名，便于定位代码）："
        $biz | ForEach-Object { Write-LogLine $_.Line }
    }
}

function Step-5 {
    Write-Title 5 "WARNING 降级日志"
    Write-Note "外部依赖不可用时只降级、不抛异常，主流程继续"
    $hits = Get-Tail 500 | Select-String -Pattern 'WARNING|ERROR' | Select-Object -Last 6
    if ($hits) {
        $hits | ForEach-Object { Write-LogLine $_.Line }
    }
    else {
        Write-Warn "最近 500 行没有 WARNING，可先看 Step 4 或重启后端触发 redis 降级日志"
    }
    Write-Note "典型样本：redis_unavailable_fallback_memory（Redis 超时 → 进程内内存兜底）"
    Write-Note "故障注入：deploy\.env 设 TOOL_OFFLINE=true 后重启后端，会出现 tool xxx failed"
    Write-Note "LLM 未配置 key 时回落规则引擎，同样只记 WARNING，接口不报错"
}

function Step-6 {
    Write-Title 6 "ERROR 堆栈（log.exception）"
    if (-not (Test-Path $LogPath)) { Write-Warn "日志文件不存在"; return }
    $all = Get-Content $LogPath -Encoding UTF8
    $hit = $all | Select-String -Pattern 'Traceback \(most recent call last\)' | Select-Object -Last 1
    if ($hit) {
        $start = [Math]::Max(0, $hit.LineNumber - 1)
        $end = [Math]::Min($all.Count - 1, $start + 8)
        Write-Cmd "Select-String -Path backend\var\logs\app.log -Pattern 'Traceback' -Context 0,8"
        $all[$start..$end] | ForEach-Object { Write-LogLine $_ }
        Write-Note "堆栈落盘，同时写入数据库审计表 / 工具调用日志，事后可查"
    }
    else {
        Write-Warn "日志里暂无 Traceback"
        Write-Note "触发方式：导出接口内部异常，或人为让依赖失败，再重试导出"
        Write-Note "对应代码：app\export\service.py 的 log.exception('export failed')"
    }
}

function Step-7 {
    Write-Title 7 "滚动文件与容量兜底"
    Write-Cmd "Get-ChildItem backend\var\logs | Select-Object Name,Length,LastWriteTime"
    Get-ChildItem $LogDir | Sort-Object LastWriteTime | ForEach-Object {
        $mb = [Math]::Round($_.Length / 1MB, 2)
        Write-Host ("  {0,-14} {1,8} MB   {2}" -f $_.Name, $mb, $_.LastWriteTime) -ForegroundColor DarkCyan
    }
    Write-Note "策略：单文件 5MB，保留 5 份备份，写满后轮转为 app.log.1 … app.log.5"
    Write-Note "避免日志无限增长把磁盘写满；备份份数上限决定最多追查多久的历史"
}

# ---------- 主流程 ----------
if (-not (Assert-Backend)) { exit 1 }

if ($Step -gt 0) {
    if ($Step -lt 1 -or $Step -gt 7) { Write-Warn "步骤范围 1-7"; exit 1 }
    & "Step-$Step"
    exit 0
}

if ($All) {
    foreach ($i in 1..7) {
        & "Step-$i"
        Start-Sleep -Milliseconds $PauseMs
    }
    Write-Host ""
    Write-Ok "1-7 步已全部执行完毕"
    exit 0
}

while ($true) {
    Write-Host ""
    Write-Host "日志技术演示 · 步骤菜单" -ForegroundColor Cyan
    @(
        '1  双通道输出（控制台 + 文件）'
        '2  trace_id 全链路串联'
        '3  访问日志字段与采集范围'
        '4  业务日志与 user_id（需前端登录）'
        '5  WARNING 降级日志'
        '6  ERROR 堆栈'
        '7  滚动文件与容量'
    ) | ForEach-Object { Write-Host "  $_" -ForegroundColor Gray }
    Write-Host ""
    $ans = Read-Host "输入步骤编号执行 / a 全部 / q 退出"
    if ($ans -match '^(q|Q)$') { break }
    if ($ans -match '^(a|A)$') {
        foreach ($i in 1..7) { & "Step-$i"; Start-Sleep -Milliseconds $PauseMs }
        continue
    }
    if ($ans -match '^[1-7]$') { & "Step-$ans"; continue }
    Write-Warn "输入无效，请输入 1-7、a 或 q"
}
