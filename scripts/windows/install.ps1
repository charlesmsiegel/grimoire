param([switch]$NoShortcuts)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$venv = Join-Path $root '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
$versionCheck = 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'

# The root environment belongs to V2. V1 uses backend\.venv in the same checkout.
if ((Test-Path -LiteralPath $venv) -and -not (Test-Path -LiteralPath (Join-Path $venv 'pyvenv.cfg') -PathType Leaf)) {
    throw "Cannot set up Grimoire in the existing directory $venv. Choose a checkout with a free .venv path."
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $bootstrap = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $options = @('-3')
    if (-not $bootstrap) {
        $bootstrap = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        $options = @()
    }
    if (-not $bootstrap) { throw 'Install Python 3.11 or newer and run this installer again.' }
    & $bootstrap.Source @options -I -c $versionCheck
    if ($LASTEXITCODE -ne 0) { throw 'Grimoire V2 requires Python 3.11 or newer.' }
    & $bootstrap.Source @options -I -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create $venv." }
}

& $python -I -c $versionCheck
if ($LASTEXITCODE -ne 0) { throw "The interpreter in $venv must be Python 3.11 or newer." }
# Python 3.13+ creates this itself. Older environments should stay ignored on V1 as well.
$venvIgnore = Join-Path $venv '.gitignore'
if (-not (Test-Path -LiteralPath $venvIgnore)) {
    Set-Content -LiteralPath $venvIgnore -Value '*' -Encoding Ascii
}
& $python -I -m pip install --editable (Join-Path $root 'backend')
if ($LASTEXITCODE -ne 0) { throw 'V2 installation failed. Check the pip output above and rerun the installer.' }

if (-not $NoShortcuts) {
    $icon = Join-Path $root 'backend\src\grimoire\app\static\shell\favicon.ico'
    if (-not (Test-Path -LiteralPath $icon -PathType Leaf)) { throw "Cannot create Grimoire shortcuts: missing $icon." }
    $shell = New-Object -ComObject WScript.Shell
    $run = Join-Path $PSScriptRoot 'run.ps1'
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    foreach ($folder in 'DesktopDirectory', 'Programs') {
        $directory = [Environment]::GetFolderPath($folder)
        if (-not $directory) { throw "Windows could not locate the $folder shortcut folder." }
        $shortcut = $shell.CreateShortcut((Join-Path $directory 'Grimoire.lnk'))
        $shortcut.TargetPath = $powershell
        $shortcut.Arguments = '-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $run
        $shortcut.WorkingDirectory = $root
        $shortcut.Description = 'Grimoire V2'
        $shortcut.IconLocation = "$icon,0"
        $shortcut.WindowStyle = 1
        $shortcut.Save()
    }
}
Write-Host "Grimoire V2 is ready. Launch it with scripts\windows\run.ps1."
