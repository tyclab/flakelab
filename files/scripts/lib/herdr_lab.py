"""Run the experimental session tools in their own Herdr core and desktop."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import tomlkit

from claude_lane import IDENTITY_KEYS, provider_key
from herdr_core import Core, Refusal
from herdr_host import binding, name_tab

CORE_IDENTITY = IDENTITY_KEYS | {
    "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_TOOL_CALL_ID",
    "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_REMOTE_SESSION_ID",
    "CLAUDE_CODE_EXECPATH", "CLAUDE_CODE_RESUME_INTERRUPTED_TURN",
    "CLAUDE_CODE_RESUME_INTERRUPTED_TURN_MAX_AGE_MS", "CLAUDE_CODE_RESUME_PROMPT",
    "CLAUDE_CODE_RESUME_REASON", "CLAUDE_CODE_RESUME_SHOWS_CUT_OFF_CALLS",
    "CLAUDE_CODE_RESUME_SOURCE_ALIVE", "CLAUDE_CODE_RESUME_FROM_SESSION",
    "CLAUDE_CODE_WORKER_EPOCH", "CLAUDE_CODE_SESSION_KIND",
    "CLAUDE_BG_POST_CLEAR_RESPAWN", "CLAUDE_BG_CARRIED_PROMPTS_SHA256",
    "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
    "TYCSWAP_START_HOLD", "TYCSWAP_START_FAMILY", "FLAKELAB_CLAUDE_PROMPT_PID",
}


def write_changed(path, text):
    if path.exists() and path.read_text() == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(text)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def settings(root):
    name = "herdr-lab-" + hashlib.sha256(os.fsencode(root)).hexdigest()[:12]
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return {
        "root": root,
        "name": name,
        "socket": runtime / "herdr-core" / (name + ".sock"),
        "app": root / "desktop",
        "config": root / "config",
        "state": root / "state",
        "shell": root / "shell",
        "bin": root / "bin",
    }


def user_zdotdir(config):
    original = Path(os.environ.get("HERDR_LAB_USER_ZDOTDIR", os.environ.get("ZDOTDIR", str(Path.home()))))
    return Path.home() if original == config["shell"] else original


def prepare(config, workspace, runner):
    root = config["root"]
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    workspace = workspace / "share/herdr-app"
    for kind in ("layouts", "mods"):
        destination = config["app"] / kind
        destination.mkdir(parents=True, exist_ok=True)
        for source in (workspace / kind).iterdir():
            target = destination / source.name
            if target.is_symlink() and target.resolve() == source.resolve():
                continue
            if target.exists() and not target.is_symlink():
                raise Refusal(f"Lab asset was edited locally: {target}")
            temporary = target.with_name("." + target.name + "." + uuid.uuid4().hex)
            try:
                temporary.symlink_to(source)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
    shared = config["app"] / "shared.json"
    if not shared.exists():
        write_changed(shared, (workspace / "shared.json").read_text())
    command = [str(runner), "--root", str(root)]
    core_path = config["config"] / "herdr-core/config.toml"
    core_settings = tomlkit.parse(core_path.read_text() if core_path.exists() else "")
    core_settings.update(socket=str(config["socket"]), notes=False, shell=[*command, "_recover"])
    write_changed(core_path, tomlkit.dumps(core_settings))
    programs_path = config["app"] / "programs.json"
    program_settings = json.loads(programs_path.read_text()) if programs_path.exists() else {}
    programs = program_settings.setdefault("programs", {})
    for tool in ("claude", "codex"):
        programs.setdefault(tool, {})["run"] = [*command, "sessions", "--here", tool]
    write_changed(programs_path, json.dumps(program_settings, indent=2) + "\n")

    # Each lab shell sources the person's ordinary shell setup, then selects the
    # lab's session entrypoints for interactive commands in that shell only.
    original = shlex.quote(str(user_zdotdir(config)))
    shell = shlex.quote(str(config["shell"]))
    for filename in (".zshenv", ".zprofile", ".zshrc", ".zlogin", ".zlogout"):
        # A user's .zshenv may relocate the remaining files, and those files may
        # source helpers relative to ZDOTDIR. Keep their setting between stages,
        # while zsh itself continues through the Lab startup wrappers.
        content = f'''[[ -n "${{HERDR_LAB_USER_ZDOTDIR+x}}" ]] || HERDR_LAB_USER_ZDOTDIR={original}
ZDOTDIR="$HERDR_LAB_USER_ZDOTDIR"
[[ ! -r "$ZDOTDIR/{filename}" ]] || source "$ZDOTDIR/{filename}"
export HERDR_LAB_USER_ZDOTDIR="${{ZDOTDIR-$HOME}}"
export ZDOTDIR={shell}
'''
        if filename == ".zshrc":
            content += "path=(" + shlex.quote(str(config["bin"])) + " $path)\n"
            codex_classifier = shlex.join([sys.executable, str(Path(__file__).with_name("tycsnap-codex.py")), "--tui"])
            claude_classifier = shlex.join([sys.executable, str(Path(__file__).with_name("claude_lane.py")), "tui"])
            content += '''_herdr_lab_agent() {
  local tool="$1" interactive=true
  shift
  [[ -t 0 && -t 1 ]] || interactive=false
  if [[ "$tool" == codex ]]; then
'''
            content += f'    {codex_classifier} "$@" || interactive=false\n'
            content += f'  else\n    {claude_classifier} "$@" || interactive=false\n'
            content += '''  fi
  if $interactive && [[ -n "${HC_TERMINAL_ID:-}" && "${HC_TERMINAL_SOCKET:-}" == "${HC_SOCKET:-}" ]]; then
    exec flakelab sessions --here "$tool" -- "$@"
  fi
  command flakelab sessions --tab-state "$tool" "$@"
}
unalias codex claude 2>/dev/null
codex() { _herdr_lab_agent codex "$@"; }
claude() { _herdr_lab_agent claude "$@"; }
'''
        write_changed(config["shell"] / filename, content)
    wrapper = config["bin"] / "flakelab"
    write_changed(wrapper, "#!/usr/bin/env sh\nexec " + shlex.join([*command, "_flakelab"]) + ' "$@"\n')
    wrapper.chmod(0o700)


def environment(config):
    env = dict(os.environ)
    for key in ("FLAKELAB_DISPATCH_DIR", "FLAKELAB_HERDR_STATE", "FLAKELAB_HERDR_RECORD"):
        env.pop(key, None)
    env.update({
        "HERDR_LAB_ROOT": str(config["root"]),
        "HC_SESSION": config["name"],
        "HC_SOCKET": str(config["socket"]),
        "HERDR_APP_HOME": str(config["app"]),
        "HERDR_APP_ID": config["name"],
        "FLAKELAB_SESSIONS_BACKEND": "herdr",
        "FLAKELAB_SESSION_SCOPE": "host",
        "FLAKELAB_STATE_ROOT": str(config["root"] / "sessions"),
        "FLAKELAB_CLAUDE_SELECTION_DIR": str(config["root"] / "selection"),
        "HERDR_LAB_USER_ZDOTDIR": str(user_zdotdir(config)),
        "ZDOTDIR": str(config["shell"]),
        "PATH": str(config["bin"]) + os.pathsep + env.get("PATH", ""),
    })
    return env


def start_core(config, env):
    core_env = {key: value for key, value in env.items()
                if key not in CORE_IDENTITY and not provider_key(key)
                and not key.startswith("HC_TERMINAL_") and key not in ("HC_SCOPE", "WT_SESSION", "WT_PROFILE_ID", "TMUX", "TMUX_PANE")}
    core_env.update(XDG_CONFIG_HOME=str(config["config"]), XDG_STATE_HOME=str(config["state"]))
    # The recovery launcher restores the user's XDG paths before launching agents.
    for key in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        core_env["HERDR_LAB_USER_" + key] = env.get(key, "")
    subprocess.run(["hc", "server", "start"], env=core_env, check=True, stdout=subprocess.DEVNULL)


def agent_environment(env):
    for key in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        saved = env.pop("HERDR_LAB_USER_" + key, None)
        if saved is not None:
            if saved:
                env[key] = saved
            else:
                env.pop(key, None)
    return env


def target_terminal(config, target):
    with Core(config["socket"]) as core:
        terminals = core.call("terminal.list", {})["terminals"]
    matches = [item for item in terminals if item.get("state") == "live"
               and target in (item["address"], item.get("name"), binding(item)[1],
                              (item.get("labels") or {}).get("flakelab.name"))]
    if len(matches) != 1:
        raise Refusal(f"Expected one lab terminal for {target}, found {len(matches)}")
    return matches[0]["address"]


def open_desktop(config, env, target=None):
    if target is None:
        with Core(config["socket"]) as core:
            if not any(item.get("state") == "live" for item in core.call("terminal.list", {})["terminals"]):
                result = core.call("terminal.run", {
                    "argv": [env["HERDR_LAB_RUNNER"], "--root", str(config["root"]), "shell"],
                    "cwd": str(Path.cwd()), "keep": True, "no_parent": True, "no_notify": True,
                    "labels": {"herdr.space": "flakelab-agents", "herdr.tab": "lab-shell"},
                })
                address = result.get("address") or result["terminal"]["address"]
                name_tab(core, "lab-shell", "Shell", address)
    probe = subprocess.run(["herdr-app", "status"], env=env, capture_output=True)
    if probe.returncode:
        log = config["root"] / "desktop.log"
        with log.open("ab") as output:
            process = subprocess.Popen(["herdr-app"], env=env, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=output, start_new_session=True)
        deadline = time.monotonic() + 15
        while subprocess.run(["herdr-app", "status"], env=env, capture_output=True).returncode:
            if process.poll() is not None or time.monotonic() >= deadline:
                raise Refusal(f"The lab desktop did not become ready; see {log}")
            time.sleep(0.1)
    else:
        # Herdr forwards a second launch to its existing window and exits.
        subprocess.run(["herdr-app"], env=env, check=True, timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if target:
        address = target_terminal(config, target)
        subprocess.run(["herdr-app", "do", "agent.focus", "--terminal", address], env=env, check=True)
    current = subprocess.run(["herdr-app", "status"], env=env, capture_output=True, text=True, check=True)
    if json.loads(current.stdout).get("layout") == "herdr-lab":
        subprocess.run(["herdr-app", "do", "agent-helpers.show"], env=env, check=True, stdout=subprocess.DEVNULL)
    print(f"Herdr Lab desktop uses {config['root']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(os.environ.get("HERDR_LAB_ROOT", Path.home() / ".local/state/herdr-lab")))
    parser.add_argument("--root-base64", help=argparse.SUPPRESS)
    parser.add_argument("action", nargs="?", default="open", choices=("open", "shell", "terminal", "sessions", "status", "_recover", "_flakelab"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.root_base64:
        args.root = Path(os.fsdecode(base64.urlsafe_b64decode(args.root_base64)))
    config = settings(args.root.expanduser().resolve())
    runner = Path(os.environ["HERDR_LAB_RUNNER"])
    scripts = Path(os.environ["HERDR_LAB_SCRIPTS"])
    prepare(config, Path(os.environ["HERDR_LAB_WORKSPACE"]), runner)
    env = agent_environment(environment(config))
    if args.action == "_flakelab":
        if not args.arguments or args.arguments[0] not in ("sessions", "tycsnap"):
            parser.error("The lab flakelab entrypoint supports sessions and tycsnap")
        os.execvpe("zsh", ["zsh", str(scripts / "flakelab"), *args.arguments], env)
    if args.action == "_recover":
        os.execvpe("zsh", ["zsh", str(scripts / "claude-sessions"), "--herdr-recover"], env)
    if args.action == "status":
        with Core(config["socket"]) as core:
            result = core.call("terminal.list", {})
        terminals = []
        for item in result["terminals"]:
            tool, session = binding(item)
            terminals.append({**{key: item.get(key) for key in ("address", "name", "state", "parent", "title")},
                              "tool": tool, "session": session})
        print(json.dumps({"root": str(config["root"]), "socket": str(config["socket"]), "terminals": terminals}, indent=2))
        return
    start_core(config, env)
    if args.action == "sessions":
        os.execvpe("zsh", ["zsh", str(scripts / "claude-sessions"), *args.arguments], env)
    if args.action == "shell":
        os.execvpe("zsh", ["zsh", "-il", *args.arguments], env)
    if args.action == "terminal":
        if len(args.arguments) != 1:
            parser.error("terminal needs a lab session ID or terminal name")
        target = target_terminal(config, args.arguments[0])
        if os.isatty(0) and os.isatty(1):
            os.execvpe("hc", ["hc", "attach", target], env)
        windows_terminal = shutil.which("wt.exe")
        if not windows_terminal or not os.environ.get("WSL_DISTRO_NAME"):
            raise Refusal("Opening a new terminal needs Windows Terminal in WSL; run this command in a terminal to attach")
        command = [windows_terminal, "-w", "0", "new-tab", "--title", "Herdr Lab", "wsl.exe", "-d",
                   os.environ["WSL_DISTRO_NAME"], "--shell-type", "login", "--", str(runner),
                   "--root-base64", base64.urlsafe_b64encode(os.fsencode(config["root"])).decode("ascii"),
                   "sessions", "--attach", target]
        subprocess.run(command, env=env, check=True)
        return
    if len(args.arguments) > 1:
        parser.error("open accepts at most one lab session ID or terminal name")
    open_desktop(config, env, args.arguments[0] if args.arguments else None)


if __name__ == "__main__":
    try:
        main()
    except (Refusal, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Herdr Lab: {error}", file=sys.stderr)
        sys.exit(1)
