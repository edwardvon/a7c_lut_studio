$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (-not (Test-Path 'static/index.html')) {
    Write-Host '未找到前端构建产物，开始构建 frontend/ ...'
    Push-Location frontend
    npm ci --no-fund --no-audit
    npm run build
    Pop-Location
}

python backend/server.py --host 0.0.0.0 --port 8765
