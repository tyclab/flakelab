# Does the Windows host's OpenSSH Server still take passwords? Read from WSL, changes nothing on Windows: nix-doctor
# reports it, nix-update repeats it at its end. Sourced, not executed. files/config/windows/enable-openssh-host.ps1
# before 2026-12-07 wrote PasswordAuthentication no after the stock file's `Match Group administrators`, so it bound
# administrators only; the fix is to run that script again, elevated, and an update never does that itself.
#
# winsshd_check sets WINSSHD_STATE: absent (no sshd_config: OpenSSH Server is not set up, nothing to say), pass,
# fail, or unread; WINSSHD_SAY, the finding; WINSSHD_HINTS, the lines under it. The suites' hooks:
# FLAKELAB_CMD_EXE, FLAKELAB_POWERSHELL_EXE, and FLAKELAB_OPENSSH_HOST_PS1, which the wrappers set to the store copy.
typeset -g WINSSHD_STATE="" WINSSHD_SAY=""
typeset -ga WINSSHD_HINTS=()
typeset -g _WINSSHD_LIB="${${(%):-%x}:A:h}"

# wslpath is /bin/wslpath, which a NixOS PATH does not hold.
_winsshd_wslpath() {
  local w
  w="$(command -v wslpath 2> /dev/null || print -r -- /bin/wslpath)"
  "${w}" "$@" 2> /dev/null
}

# winsshd_config_path: %ProgramData%\ssh\sshd_config as a WSL path, ProgramData as Windows names it (the way
# nix-herdr-windows resolves %USERPROFILE%). Returns 1 when Windows gives no answer within 10 s.
winsshd_config_path() {
  local cmd win dir
  cmd="${FLAKELAB_CMD_EXE:-$(command -v cmd.exe 2> /dev/null || print -r -- /mnt/c/Windows/System32/cmd.exe)}"
  [[ -x "${cmd}" ]] || return 1
  # /d skips cmd's AutoRun; from a Linux cwd it warns that UNC paths are not supported.
  win="$(cd /mnt/c 2> /dev/null; timeout 10 "${cmd}" /d /c echo %ProgramData% < /dev/null 2> /dev/null)" || return 1
  win="${win%%$'\r'*}"
  [[ -n "${win}" && "${win}" != *%* ]] || return 1
  dir="$(_winsshd_wslpath -u "${win}")" && [[ -n "${dir}" ]] || return 1
  print -r -- "${dir}/ssh/sshd_config"
}

# winsshd_password < sshd_config: two words, the PasswordAuthentication value sshd takes for every connection,
# lowercased ("-" when the global part sets none), then "below" when a PasswordAuthentication no stands under a
# Match line, else "-". sshd keeps a keyword's first value and the global part ends at the first Match line;
# keywords are case-insensitive, a blank or one '=' follows the keyword, and a word starting with '#' ends a line.
winsshd_password() {
  setopt localoptions extendedglob
  local line kw rest val="" below=- matched=false
  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    line="${line##[[:space:]]#}"
    [[ -z "${line}" || "${line}" == '#'* ]] && continue
    kw="${line%%[[:space:]=]*}"
    rest="${line#"${kw}"}"
    rest="${rest##[[:space:]]#}"
    rest="${rest#=}"
    rest="${rest##[[:space:]]#}"
    case "${(L)kw}" in
      match) matched=true ;;
      passwordauthentication)
        rest="${rest%%[[:space:]]*}"
        [[ "${rest}" == '#'* ]] && rest=""
        rest="${(L)${${rest#\"}%\"}}"
        if ${matched}; then
          [[ "${rest}" == no ]] && below=below
        elif [[ -z "${val}" ]]; then
          val="${rest:-?}"
        fi
        ;;
    esac
  done
  print -r -- "${val:--} ${below}"
}

# _winsshd_remedy: one line for a WSL shell that runs the setup script again, elevated. An elevated PowerShell may
# not reach \\wsl.localhost, so the unelevated one copies the script into the user's %TEMP% and starts the elevated
# one on the copy; $f is expanded before the elevation, which keeps the path when UAC asks for another account.
_winsshd_remedy() {
  local ps1="${FLAKELAB_OPENSSH_HOST_PS1:-${_WINSSHD_LIB:h:h}/config/windows/enable-openssh-host.ps1}" win ps
  if [[ ! -f "${ps1}" ]] || ! win="$(_winsshd_wslpath -w "${ps1}")" || [[ -z "${win}" ]]; then
    print -r -- "in an elevated PowerShell, run flakelab's files/config/windows/enable-openssh-host.ps1 again"
    return 0
  fi
  ps="${FLAKELAB_POWERSHELL_EXE:-$(command -v powershell.exe 2> /dev/null || print -r -- /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe)}"
  print -r -- "${(q-)ps} -NoProfile -Command '\$f = \"\$env:TEMP\\flakelab-enable-openssh-host.ps1\"; Copy-Item -Force -LiteralPath \"${win}\" -Destination \$f; Start-Process powershell.exe -Verb RunAs -ArgumentList \"-NoProfile -NoExit -ExecutionPolicy Bypass -File \`\"\$f\`\"\"'"
}

# winsshd_check: 0 absent or pass, 1 fail, 2 unread.
winsshd_check() {
  local file text val below
  WINSSHD_STATE="" WINSSHD_SAY="" WINSSHD_HINTS=()
  if ! file="$(winsshd_config_path)"; then
    WINSSHD_STATE=unread
    WINSSHD_SAY="Windows did not say where ProgramData is (cmd.exe over WSL interop), so its OpenSSH Server's sshd_config is unchecked"
    return 2
  fi
  if [[ ! -e "${file}" ]]; then
    WINSSHD_STATE=absent
    return 0
  fi
  if ! text="$(cat -- "${file}" 2> /dev/null)"; then
    WINSSHD_STATE=unread
    WINSSHD_SAY="cannot read ${file}, so whether the Windows host's OpenSSH Server takes passwords is unchecked"
    WINSSHD_HINTS=("WSL reads it as your Windows account, unelevated; who may read it, in a Windows terminal: icacls %ProgramData%\\ssh\\sshd_config")
    return 2
  fi
  read -r val below <<< "$(winsshd_password <<< "${text}")"
  if [[ "${val}" == no ]]; then
    WINSSHD_STATE=pass
    WINSSHD_SAY="the Windows host's OpenSSH Server takes keys only: PasswordAuthentication no above the first Match line (${file})"
    return 0
  fi
  WINSSHD_STATE=fail
  if [[ "${below}" == below ]]; then
    WINSSHD_SAY="the Windows host's OpenSSH Server accepts passwords from accounts outside the administrators group"
  else
    WINSSHD_SAY="the Windows host's OpenSSH Server accepts passwords from every account"
  fi
  if [[ "${val}" == - ]]; then
    WINSSHD_HINTS=("${file} sets no PasswordAuthentication above its first Match line, so sshd's default (yes) holds; a line below a Match line binds that block only")
  else
    WINSSHD_HINTS=("${file} sets PasswordAuthentication ${val} above its first Match line, and sshd keeps a keyword's first value")
  fi
  WINSSHD_HINTS+=("run the setup script again, which asks Windows for elevation, then: flakelab doctor" "$(_winsshd_remedy)")
  return 1
}
