#Requires -Version 5.1
$ErrorActionPreference = 'Stop'

# Load just the task-start function. The installer operates on the user's real task.
$scriptPath = Join-Path (Split-Path $PSScriptRoot) 'tycswap-tray.ps1'
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$null, [ref]$errors)
if ($errors) { throw $errors[0] }
$start = $ast.Find({
  param($node)
  $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Start-TrayTask'
}, $false)
if (-not $start) { throw 'Start-TrayTask is missing' }
. ([scriptblock]::Create($start.Extent.Text))

class FakeScheduler {
  [bool]$connected
  [int]$startedIn = -1

  [void] Connect() { $this.connected = $true }
  [FakeScheduler] GetFolder([string]$path) {
    if (-not $this.connected -or $path -ne '\') { throw "Unexpected task folder: $path" }
    return $this
  }
  [FakeScheduler] GetTask([string]$name) {
    if ($name -ne 'fixture-tray') { throw "Unexpected task name: $name" }
    return $this
  }
  [void] RunEx([object]$parameters, [int]$flags, [int]$sessionId, [object]$user) {
    if ($flags -ne 4 -or $null -ne $parameters -or $null -ne $user) { throw 'Unexpected RunEx arguments' }
    $this.startedIn = $sessionId
  }
}

$scheduler = [FakeScheduler]::new()
Start-TrayTask $scheduler 'fixture-tray'
$expected = (Get-Process -Id $PID).SessionId
if ($scheduler.startedIn -ne $expected) { throw "Task started in session $($scheduler.startedIn), expected $expected" }
