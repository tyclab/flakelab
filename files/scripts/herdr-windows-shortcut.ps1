param(
    [Parameter(Mandatory=$true)][string]$Shortcut,
    [Parameter(Mandatory=$true, ParameterSetName='Create')][string]$Exe,
    [Parameter(Mandatory=$true, ParameterSetName='Inspect')][switch]$Inspect
)
$ErrorActionPreference = 'Stop'
if ($Inspect) {
    try {
        $file = Get-Item -LiteralPath $Shortcut -Force
        if (($file.Attributes -bor $file.Directory.Attributes) -band [IO.FileAttributes]::ReparsePoint) { return }
        $root = Get-ItemPropertyValue -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Lxss\Msi' -Name InstallLocation
        $link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        @{
            launcher = Join-Path $root 'wslg.exe'
            target = $link.TargetPath
            arguments = $link.Arguments
            description = $link.Description
        } | ConvertTo-Json -Compress
    } catch {
        # An inaccessible link or an unknown WSL installation stays untouched.
        return
    }
    return
}
$null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Shortcut)
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
$link.TargetPath = $Exe
$link.WorkingDirectory = Split-Path -Parent $Exe
$link.IconLocation = "$Exe,0"
$link.Save()
