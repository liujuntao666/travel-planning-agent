# 一键构建并导出镜像：生成可离线分发的 deploy-images.tar
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File .\save-images.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

Write-Host "[1/3] 构建镜像..."
docker compose build

Write-Host "[2/3] 读取 compose 镜像列表..."
$images = docker compose config --images | Sort-Object -Unique
if (-not $images) { throw "未读取到镜像，请确认 docker compose 配置" }
$images | ForEach-Object { Write-Host "  - $_" }

Write-Host "[3/3] 导出 deploy-images.tar ..."
docker save -o deploy-images.tar $images

Write-Host "完成：$root\deploy-images.tar"
