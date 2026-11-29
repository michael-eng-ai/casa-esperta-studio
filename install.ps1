# Instalador sem Docker (Windows PowerShell). Uso: powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  Write-Host "==> Instalando uv..."
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
  if (Get-Command winget -ErrorAction SilentlyContinue) {
    Write-Host "==> Instalando ffmpeg com winget..."
    winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
    Write-Host "Feche e abra o terminal para o ffmpeg entrar no PATH, depois rode este script de novo."
    exit 0
  } else { throw "Instale o ffmpeg (https://ffmpeg.org/download.html) e rode de novo." }
}
Write-Host "==> uv sync"
uv sync
if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "==> .env criado: coloque suas chaves nele." }
uv run studio --mock check-config
Write-Host "`nPronto. Teste sem chaves: uv run studio --mock demo   |   Painel: uv run studio --mock dashboard"
