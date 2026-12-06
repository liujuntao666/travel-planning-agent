#requires -Version 5.1
param(
    [string]$BaseUrl = "http://localhost:8080",
    [string]$OpenId = "wx_openid_demo_0001",
    [string]$Nickname = "小旅"
)

$ErrorActionPreference = "Stop"
$ApiBase = "$BaseUrl/api/v1"

function Invoke-Api {
    param(
        [string]$Method,
        [string]$Path,
        $Body
    )
    $params = @{
        Method      = $Method
        Uri         = "$ApiBase$Path"
        ContentType = "application/json; charset=utf-8"
        TimeoutSec  = 30
    }
    if ($null -ne $Body) {
        $json = $Body | ConvertTo-Json -Depth 8 -Compress
        $params["Body"] = [System.Text.Encoding]::UTF8.GetBytes($json)
    }
    Invoke-RestMethod @params
}

Write-Host "1/3 登录演示账号 ..." -ForegroundColor Cyan
try {
    $health = Invoke-RestMethod -Uri "$BaseUrl/health" -TimeoutSec 5
} catch {
    throw "无法访问 $BaseUrl/health，请先启动 deploy 下的 docker compose。"
}
if ($health.status -ne "ok") {
    throw "后端状态异常：$($health.status)，请检查数据库与后端日志。"
}

$user = Invoke-Api -Method "POST" -Path "/users/login" -Body @{
    open_id  = $OpenId
    nickname = $Nickname
    source   = "APP"
}
Write-Host ("    user_id={0}, nickname={1}" -f $user.id, $user.nickname) -ForegroundColor Gray

Write-Host "2/3 创建彩排行程 ..." -ForegroundColor Cyan
$scenarios = @(
    @{
        title      = "彩排-大理4天"
        prompt     = "成都出发去大理玩4天，2个人，预算6000元，节奏轻松"
        start_date = "2026-12-05"
    },
    @{
        title      = "彩排-丽江3天"
        prompt     = "成都出发去丽江玩3天，2个人，预算5000元，住古城附近"
        start_date = "2026-12-12"
    }
)

$created = @()
$existing = Invoke-Api -Method "GET" -Path ("/conversations?user_id={0}" -f $user.id)
foreach ($item in $scenarios) {
    $matched = $existing | Where-Object { $_.title -eq $item.title } | Select-Object -First 1
    if ($null -ne $matched -and $matched.current_trip_id) {
        $created += [pscustomobject]@{
            title           = $item.title
            conversation_id = $matched.id
            trip_id         = $matched.current_trip_id
            trip_title      = $item.title
            day_count       = $null
        }
        Write-Host ("    {0} 已存在，复用 trip_id={1}" -f $item.title, $matched.current_trip_id) -ForegroundColor Gray
        continue
    }
    $conversation = if ($null -ne $matched) {
        $matched
    } else {
        Invoke-Api -Method "POST" -Path "/conversations" -Body @{
            user_id = $user.id
            title   = $item.title
        }
    }
    $reply = Invoke-Api -Method "POST" -Path ("/conversations/{0}/messages" -f $conversation.id) -Body @{
        content    = $item.prompt
        start_date = $item.start_date
    }
    if ($null -eq $reply.trip) {
        Write-Warning ("    {0} 未生成行程：{1}" -f $item.title, $reply.reply)
        continue
    }
    $created += [pscustomobject]@{
        title           = $item.title
        conversation_id = $conversation.id
        trip_id         = $reply.trip.id
        trip_title      = $reply.trip.title
        day_count       = $reply.trip.day_count
    }
    Write-Host ("    {0} -> trip_id={1}, conversation_id={2}" -f $item.title, $reply.trip.id, $conversation.id) -ForegroundColor Gray
}

Write-Host "3/3 汇总现有会话 ..." -ForegroundColor Cyan
$conversations = Invoke-Api -Method "GET" -Path ("/conversations?user_id={0}" -f $user.id)
$conversations | Format-Table id, title, current_trip_id, last_intent -AutoSize

$result = [pscustomobject]@{
    base_url      = $BaseUrl
    open_id       = $OpenId
    user_id       = $user.id
    created_at    = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    created       = $created
    conversations = $conversations
}
$outFile = Join-Path $PSScriptRoot "demo-ids.json"
$result | ConvertTo-Json -Depth 8 | Set-Content -Path $outFile -Encoding UTF8
Write-Host ("已写入 {0}" -f $outFile) -ForegroundColor Green
Write-Host ("下一步：打开 {0}，使用账号 {1} 登录，选择「彩排-」开头的会话演示。" -f $BaseUrl, $OpenId) -ForegroundColor Green
