# 一键导入并启动镜像：用于干净环境/离线答辩机
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File .\load-images.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

if (-not (Test-Path "deploy-images.tar")) {
    throw "未找到 deploy-images.tar，请先在打包机执行 save-images.ps1"
}

Write-Host "[1/2] 导入镜像..."
docker load -i deploy-images.tar

Write-Host "[2/2] 启动服务..."
docker compose up -d

Write-Host "完成。前端：http://localhost:8080，接口文档：http://localhost:8001/docs"
