<#
.SYNOPSIS
  启动 novel-studio v0.1 后端（本地单用户，仅标准库）。

.EXAMPLE
  .\run_backend.ps1 -Port 8765
  .\run_backend.ps1 -Port 8765 -DataDir .\data -Python "C:\Users\lenovo\py312\python.exe"
#>
param(
    [int]$Port = 8765,
    [string]$DataDir = "",
    [string]$Python = "",
    [switch]$NoSeed
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not $Python) {
    $Python = $env:NOVEL_STUDIO_PYTHON
}
if (-not $Python) {
    # PATH 上的 python 可能是 WindowsApps 占位符，先探测能否真正运行。
    $candidate = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($candidate) {
        try {
            & $candidate -c "import sys" 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) { $Python = $candidate }
        } catch {
            # 忽略，走报错提示。
        }
    }
}
if (-not $Python) {
    throw "未找到可用的 Python 3.11+。请用 -Python 指定解释器，例如 -Python 'C:\Users\lenovo\py312\python.exe'。"
}

$arguments = @((Join-Path $Root "run_backend.py"), "--port", "$Port")
if ($DataDir) { $arguments += @("--data-dir", $DataDir) }
if ($NoSeed) { $arguments += "--no-seed" }

Push-Location $Root
try {
    & $Python @arguments
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
