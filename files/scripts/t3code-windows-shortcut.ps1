param(
    [Parameter(Mandatory=$true)][string]$Shortcut,
    [Parameter(Mandatory=$true)][string]$Launcher,
    [Parameter(Mandatory=$true)][string]$Exe
)
# The Start menu entry of flakelab t3code-windows: the launcher sets T3 Code's
# settings for this start only, and conhost --headless keeps its console off the screen.
$ErrorActionPreference = 'Stop'
$null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Shortcut)
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
$link.TargetPath = Join-Path $env:SystemRoot 'System32\conhost.exe'
$link.Arguments = "--headless `"$Launcher`""
$link.WorkingDirectory = Split-Path -Parent $Exe
$link.IconLocation = "$Exe,0"
$link.Description = 'T3 Code (flakelab)'
$link.Save()
