#requires -Version 5.1
param(
    [string]$BaseUrl = "http://localhost:8080",
    [int]$TripId = 0
)

$ErrorActionPreference = "Stop"
$script:failed = 0

function Write-Check {
    param(
        [string]$Name,
        [scriptblock]$Action
    )
    try {
        & $Action
        Write-Host ("[PASS] " + $Name) -ForegroundColor Green
    } catch {
        $script:failed++
        Write-Host ("[FAIL] " + $Name + " -> " + $_.Exception.Message) -ForegroundColor Red
    }
}

Write-Host ("检查目标：{0}" -f $BaseUrl) -ForegroundColor Cyan
Write-Host "前提：deploy 目录已执行 docker compose up -d --build" -ForegroundColor Gray
Write-Host ""

Write-Check "nginx 与后端连通 /health" {
    $health = Invoke-RestMethod -Uri "$BaseUrl/health" -TimeoutSec 5
    if ($health.status -ne "ok") {
        throw "status=$($health.status)，请检查数据库与后端日志"
    }
    if ($health.cache.entries -lt 1) {
        throw "缓存未预热，cache.entries=$($health.cache.entries)"
    }
    Write-Host ("       db={0}, llm={1}, cache.entries={2}, hit_rate={3}" -f $health.db, $health.llm, $health.cache.entries, $health.cache.hit_rate) -ForegroundColor Gray
}

Write-Check "动态接口反向代理 /api/v1" {
    $cities = Invoke-RestMethod -Uri "$BaseUrl/api/v1/resources/cities" -TimeoutSec 10
    if ($null -eq $cities -or $cities.Count -lt 1) {
        throw "城市列表为空，请确认数据库已执行 init 脚本"
    }
    Write-Host ("       cities=" + ($cities -join ", ")) -ForegroundColor Gray
}

Write-Check "资源缓存命中率上升" {
    $before = (Invoke-RestMethod -Uri "$BaseUrl/health" -TimeoutSec 5).cache
    $null = Invoke-RestMethod -Uri "$BaseUrl/api/v1/resources/cities" -TimeoutSec 5
    $null = Invoke-RestMethod -Uri "$BaseUrl/api/v1/resources/cities" -TimeoutSec 5
    $after = (Invoke-RestMethod -Uri "$BaseUrl/health" -TimeoutSec 5).cache
    if ($after.hits -le $before.hits) {
        throw "hits 未增加：before=$($before.hits), after=$($after.hits)"
    }
    Write-Host ("       hits {0} -> {1}, hit_rate={2}" -f $before.hits, $after.hits, $after.hit_rate) -ForegroundColor Gray
}

Write-Check "入口 html 不缓存" {
    $resp = Invoke-WebRequest -Uri $BaseUrl -UseBasicParsing -TimeoutSec 5
    if ($resp.StatusCode -ne 200) {
        throw "status=$($resp.StatusCode)"
    }
    $cacheControl = [string]$resp.Headers["Cache-Control"]
    if ($cacheControl -notmatch "no-cache") {
        throw "Cache-Control=$cacheControl"
    }
    Write-Host ("       Cache-Control=" + $cacheControl) -ForegroundColor Gray
}

Write-Check "静态资源长缓存" {
    $html = (Invoke-WebRequest -Uri $BaseUrl -UseBasicParsing -TimeoutSec 5).Content
    if ($html -notmatch 'src="(/assets/[^"]+\.js)"') {
        throw "未找到 /assets/*.js，请确认使用构建后的前端页面"
    }
    $assetPath = $matches[1]
    $resp = Invoke-WebRequest -Uri ($BaseUrl + $assetPath) -UseBasicParsing -TimeoutSec 10
    $cacheControl = [string]$resp.Headers["Cache-Control"]
    if ($cacheControl -notmatch "immutable") {
        throw "$assetPath Cache-Control=$cacheControl"
    }
    Write-Host ("       $assetPath -> $cacheControl") -ForegroundColor Gray
}

if ($TripId -gt 0) {
    Write-Check "异步导出任务可创建并完成" {
        $body = @{ format = "PDF" } | ConvertTo-Json -Compress
        $created = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/v1/trips/$TripId/exports" -ContentType "application/json" -Body $body -TimeoutSec 10
        if ($created.status -ne 1) {
            throw "创建后 status=$($created.status)，预期为 1"
        }
        $record = $created
        for ($i = 0; $i -lt 20; $i++) {
            Start-Sleep -Milliseconds 500
            $record = Invoke-RestMethod -Uri "$BaseUrl/api/v1/trips/$TripId/exports/$($created.id)" -TimeoutSec 10
            if ($record.status -ne 1) {
                break
            }
        }
        if ($record.status -ne 2) {
            throw "导出未成功：status=$($record.status), reason=$($record.fail_reason)"
        }
        $fileResp = Invoke-WebRequest -Uri ($BaseUrl + $record.file_url) -UseBasicParsing -TimeoutSec 30
        if ($fileResp.StatusCode -ne 200) {
            throw "导出文件下载失败：status=$($fileResp.StatusCode)"
        }
        Write-Host ("       export_id={0}, size={1}, url={2}" -f $record.id, $record.file_size, $record.file_url) -ForegroundColor Gray
    }
} else {
    Write-Host "[SKIP] 异步导出任务：未提供 -TripId" -ForegroundColor Yellow
}

Write-Host ""
if ($script:failed -gt 0) {
    Write-Host ("检查结束：{0} 项失败，请先修复再彩排" -f $script:failed) -ForegroundColor Red
    exit 1
}
Write-Host "检查结束：全部通过，可以开始彩排" -ForegroundColor Green
