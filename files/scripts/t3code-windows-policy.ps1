param(
    [Parameter(Mandatory=$true)][string]$Target,
    [string]$Source = '',
    [switch]$Elevated
)
# flakelab t3code-windows: T3 Code's managed policy lives under Program Files, which only an
# administrator writes. Started plainly, this asks Windows for the rights once (UAC) and runs
# itself again elevated; that run copies $Source to $Target, or without $Source removes
# $Target and its folder once empty. The caller reads the file again: the result counts.
$ErrorActionPreference = 'Stop'
if (-not $Elevated) {
    # Start-Process joins the arguments with spaces, so each path goes in quotes.
    $arguments = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"",
        '-Elevated', '-Target', "`"$Target`"")
    if ($Source) { $arguments += @('-Source', "`"$Source`"") }
    $process = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList $arguments `
        -Verb RunAs -WindowStyle Hidden -Wait -PassThru
    exit $process.ExitCode
}
$folder = Split-Path -Parent $Target
if ($Source) {
    $null = New-Item -ItemType Directory -Force -Path $folder
    # Byte for byte: T3 Code refuses a policy it cannot parse, a byte order mark included.
    Copy-Item -LiteralPath $Source -Destination $Target -Force
} else {
    if (Test-Path -LiteralPath $Target) { Remove-Item -LiteralPath $Target -Force }
    if ((Test-Path -LiteralPath $folder) -and -not (Get-ChildItem -LiteralPath $folder -Force)) {
        Remove-Item -LiteralPath $folder -Force
    }
}
