# Remote access via OpenSSH on the Windows host, WireGuard only: NixOS-WSL forces the distro firewall off.
# -WgSubnet is the WireGuard network the host is on, as CIDR. The first run needs it for the firewall rule; a later
# run keeps the rule it finds.
param([string]$WgSubnet)
$Rule = Get-NetFirewallRule -Name 'flakelab-sshd-wireguard' -ErrorAction SilentlyContinue
if (-not $Rule -and -not $WgSubnet) {
  throw 'Pass -WgSubnet <CIDR>, the WireGuard network this host is on: port 22 opens for it alone.'
}

# 1. The server, started at boot.
if ((Get-WindowsCapability -Online -Name 'OpenSSH.Server*').State -ne 'Installed') {
  Add-WindowsCapability -Online -Name 'OpenSSH.Server~~~~0.0.1.0'
}
Set-Service -Name sshd -StartupType Automatic
Start-Service sshd

# 2. Port 22 from the tunnel only; the capability's own rule allows every network.
Get-NetFirewallRule -DisplayName 'OpenSSH SSH Server (sshd)' -ErrorAction SilentlyContinue | Disable-NetFirewallRule
if (-not $Rule) {
  New-NetFirewallRule -Name 'flakelab-sshd-wireguard' -DisplayName 'OpenSSH Server (WireGuard only)' `
    -Direction Inbound -Protocol TCP -LocalPort 22 -RemoteAddress $WgSubnet -Action Allow -Profile Any
}

# 3. Keys only. An administrator's keys live in the machine-wide file, not ~/.ssh/authorized_keys.
$AuthKeys = "$env:ProgramData\ssh\administrators_authorized_keys"
if (-not (Test-Path $AuthKeys)) { New-Item -ItemType File -Path $AuthKeys | Out-Null }
# Paste the phone's / laptop's public key into $AuthKeys, then:
icacls $AuthKeys /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F" | Out-Null
$Cfg = "$env:ProgramData\ssh\sshd_config"
# Above the first Match block: the stock file ends in `Match Group administrators`, and a line after it binds only them.
$Text = Get-Content $Cfg -Raw
$Global = ($Text -split '(?m)^[ \t]*Match[ \t]', 2)[0]
$Lines = @('PasswordAuthentication no', 'PubkeyAuthentication yes') | Where-Object { $Global -notmatch "(?m)^$_\s*$" }
if ($Lines) { Set-Content $Cfg (($Lines -join "`r`n") + "`r`n" + $Text) -NoNewline }
Restart-Service sshd
