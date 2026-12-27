$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$venv = Join-Path $PSScriptRoot ".filedrop-build-venv"
py -3.12 -m venv $venv
if ($LASTEXITCODE -ne 0) { throw "Cannot create build environment" }
$python = Join-Path $venv "Scripts\python.exe"
& $python -m pip install -r requirements-build.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
& $python -m unittest discover -v
if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
& $python -m PyInstaller --noconfirm --clean FileDrop.spec
if ($LASTEXITCODE -ne 0 -or -not (Test-Path "dist\FileDrop.exe")) { throw "Build failed" }
$size = (Get-Item "dist\FileDrop.exe").Length
Write-Host ("Created dist\FileDrop.exe ({0:N0} bytes)" -f $size)
