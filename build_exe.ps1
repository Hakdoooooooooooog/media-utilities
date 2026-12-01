# Build a portable Windows .exe bundle for Media Utilities using PyInstaller.
# Run from the project root:  .\build_exe.ps1
# Optional: pass -Zip to also create dist\MediaUtilities-win64.zip
param(
    [switch]$Zip
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "Creating virtual environment..." -ForegroundColor Cyan
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv venv
    } else {
        python -m venv .venv
    }
}

Write-Host "Installing dependencies + PyInstaller..." -ForegroundColor Cyan
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install -r requirements.txt pyinstaller
} else {
    & $venvPy -m pip install -r requirements.txt pyinstaller
}

Write-Host "Building dist\MediaUtilities\MediaUtilities.exe ..." -ForegroundColor Cyan
& $venvPy -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name "MediaUtilities" `
    --collect-data customtkinter `
    --collect-all tkinterdnd2 `
    --collect-data rembg `
    --collect-all onnxruntime `
    --collect-all pypdfium2 `
    --collect-submodules pdf2docx `
    --collect-all fitz `
    --recursive-copy-metadata rembg `
    --recursive-copy-metadata pymatting `
    gui.py

$distDir = Join-Path $PSScriptRoot "dist\MediaUtilities"
Write-Host "`nBuild complete: $distDir\MediaUtilities.exe" -ForegroundColor Green

if ($Zip) {
    Start-Sleep -Seconds 2
    $zipOut = Join-Path $PSScriptRoot "dist\MediaUtilities-win64.zip"
    if (Test-Path $zipOut) { Remove-Item $zipOut -Force }
    Compress-Archive -Path "$distDir\*" -DestinationPath $zipOut -CompressionLevel Optimal
    Write-Host "Portable archive created: $zipOut" -ForegroundColor Green
}
