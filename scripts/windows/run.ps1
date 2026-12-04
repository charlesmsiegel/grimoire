# Existing Grimoire shortcuts invoke this file with Windows PowerShell.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Run scripts\windows\install.ps1 from the Grimoire V2 checkout first."
}

# Keep the server attached to this console. Extra arguments use the normal serve CLI.
& $python -I -m grimoire.app serve --open-browser @args
exit $LASTEXITCODE
