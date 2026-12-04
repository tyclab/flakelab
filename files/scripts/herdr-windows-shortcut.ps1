param([Parameter(Mandatory=$true)][string]$Shortcut, [Parameter(Mandatory=$true)][string]$Exe)
$ErrorActionPreference = 'Stop'
$null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Shortcut)
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
$link.TargetPath = $Exe
$link.WorkingDirectory = Split-Path -Parent $Exe
$link.Arguments = ''
$link.IconLocation = "$Exe,0"
$link.Save()
