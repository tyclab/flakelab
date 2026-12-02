"""Apply a CLI context override to a thread on Codex's own local daemon."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

from codex_context_args import classify
from codex_context_select import select_resume
from codex_threads import Refusal, Server, control_socket, daemon_autostarts, decision, loaded_ids, local_socket, projects_of, trust_keys


def open_shared(executable, launch):
    """Use the verified native socket, starting the managed daemon on eligible homes."""
    if not launch.explicit_remote and not daemon_autostarts(launch.cwd, executable):
        return None
    alias = control_socket()
    endpoint = local_socket(alias)
    if endpoint:
        try:
            return Server(socket_path=endpoint)
        except Refusal:
            # The managed link and socket can outlive a crashed daemon.
            pass
    if os.path.lexists(alias) and not local_socket(alias, allow_missing=True):
        raise Refusal(f"{alias} does not identify Codex's local daemon")
    # Native daemon startup excludes WSL's 9p/DrvFS. On these homes the CLI
    # retains its own startup policy (including any explicit transport).
    home = alias.parent.parent
    while not home.exists() and home != home.parent:
        home = home.parent
    fs = subprocess.run(["stat", "-f", "-c", "%t", str(home)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if fs.returncode or fs.stdout.strip() == b"1021997":
        return None
    started = subprocess.run([executable, "app-server", "daemon", "start"], cwd=launch.cwd, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL)
    endpoint = local_socket(alias)
    if not endpoint:
        raise Refusal(f"Codex could not start its local daemon (daemon start exited {started.returncode})")
    # A concurrent native startup may already have won the daemon lock.
    return Server(socket_path=endpoint)


def require_trust(cwd, projects):
    if not os.path.isdir(cwd):
        raise Refusal(f"No such working directory: {cwd!r}")
    for key in trust_keys(cwd):
        level = decision(projects, key)
        if level == "trusted":
            return
        if level == "untrusted":
            raise Refusal(f"Codex marks {key!r} as untrusted. Review the directory in native Codex before applying a context override.")
    raise Refusal(f"Open {cwd!r} once in native Codex to answer its project trust prompt, then retry the context override.")


def resume_cwd(launch, saved, config):
    if launch.explicit_cwd or os.path.realpath(saved) == os.path.realpath(launch.cwd):
        return launch.cwd
    setting = (config.get("tui") or {}).get("resume_cwd")
    if setting == "current":
        return launch.cwd
    if setting == "session":
        return saved
    print(f"Resume in which directory?\n  1. Session directory {saved!r}\n  2. Current directory {launch.cwd!r}", file=sys.stderr)
    while True:
        print("Choose 1 or 2, or q to cancel: ", end="", file=sys.stderr, flush=True)
        answer = sys.stdin.readline()
        if not answer or answer.strip().lower() == "q":
            return None
        if answer.strip() in {"1", "2"}:
            return saved if answer.strip() == "1" else launch.cwd


def resume_when_unloaded(server, tid, params):
    # Hold the directory lock only over the check and resume. Other flakelab
    # launches may pick or wait on different threads while this one is open.
    # No flag or persisted record needs to survive a killed launcher.
    lock = os.open(control_socket().parent, os.O_RDONLY | os.O_DIRECTORY)
    waiting = False
    try:
        while True:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if tid not in loaded_ids(server):
                    if waiting:
                        _, projects = projects_of(server, params["cwd"])
                        require_trust(params["cwd"], projects)
                    return server.call("thread/resume", {"threadId": tid, "excludeTurns": True, **params})
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            if not waiting:
                print(f"Waiting for Codex to unload {tid}. Close its other clients to apply the new context window. Ctrl+C cancels.",
                      file=sys.stderr, flush=True)
                waiting = True
            time.sleep(1)
    finally:
        os.close(lock)


def prepare(server, launch):
    """Return (native arguments, thread to hold), or None when a picker is canceled."""
    config, projects = projects_of(server, launch.cwd)
    if not launch.resume and config.get("model_context_window") == launch.window:
        return launch.argv, None
    params = {"cwd": launch.cwd, "config": {"model_context_window": launch.window}}
    if launch.model:
        params["model"] = launch.model
    if launch.resume:
        selected = select_resume(server, cwd=launch.cwd, selector=launch.selector, last=launch.last,
                                 all_threads=launch.all_sessions, include_non_interactive=launch.include_non_interactive)
        if selected is None:
            return None
        tid, saved = selected
        cwd = resume_cwd(launch, saved, config)
        if cwd is None:
            return None
        params["cwd"] = cwd
        if cwd != launch.cwd:
            _, projects = projects_of(server, cwd)
        require_trust(cwd, projects)
        method = "thread/resume"
        result = resume_when_unloaded(server, tid, params)
    else:
        require_trust(launch.cwd, projects)
        method = "thread/start"
        result = server.call(method, params)
        tid = None
    thread = server.need(result, "thread", method, dict)
    returned = server.need(thread, "id", method, str)
    try:
        canonical = str(UUID(returned))
    except ValueError:
        raise Refusal(f"{method} returned an invalid session ID") from None
    if tid and canonical != tid:
        raise Refusal("Codex resumed a different session from the one selected")
    if tid is None:
        # A fresh idle thread has no rollout for native resume. Naming it
        # materializes the empty rollout without submitting a turn.
        folder = "".join(c for c in Path(launch.cwd).name if c.isprintable())
        name = f"New chat in {folder}" if folder else "New chat"
        server.call("thread/name/set", {"threadId": canonical, "name": name})
    args = launch.attach_argv(canonical)
    if launch.resume and not launch.explicit_cwd and os.path.realpath(saved) != os.path.realpath(launch.cwd):
        args = ["--cd", params["cwd"], *args]
    return args, canonical


def watch_first_turn(server, tid, process_fd):
    """Release our subscription on this thread's first real turn or on terminal exit."""
    try:
        while True:
            message = json.loads(server.ws.recv_text(None, stop_fd=process_fd))
            params = message.get("params") if isinstance(message, dict) else None
            if isinstance(params, dict) and message.get("method") == "turn/started" and params.get("threadId") == tid:
                return
    except (OSError, ValueError, Refusal):
        pass
    finally:
        server.close()


def handoff(server, tid):
    # The original PID execs the native client, retaining its terminal, process
    # group and signals. Its pidfd stays valid through exec and cannot be reused.
    process_fd = os.pidfd_open(os.getpid())
    try:
        intermediary = os.fork()
        if intermediary == 0:
            try:
                os.setsid()
                if os.fork() == 0:
                    keep = {process_fd, server.ws.sock.fileno()}
                    for entry in os.listdir("/proc/self/fd"):
                        fd = int(entry)
                        if fd not in keep:
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                    watch_first_turn(server, tid, process_fd)
            except BaseException:
                os._exit(1)
            os._exit(0)
        _, status = os.waitpid(intermediary, 0)
        if os.waitstatus_to_exitcode(status):
            raise Refusal("Could not keep the Codex thread subscribed while the terminal attaches")
    finally:
        os.close(process_fd)
    # The detached child alone may send the WebSocket close frame.
    server.ws.sock.close()


def main(argv):
    executable, *args = argv
    launch = classify(args) if os.isatty(0) and os.isatty(1) else None
    server = open_shared(executable, launch) if launch else None
    if server is not None:
        try:
            prepared = prepare(server, launch)
            if prepared is None:
                return 0
            args, tid = prepared
            if not local_socket(control_socket()):
                raise Refusal("Codex's local daemon changed before the terminal could attach")
            if tid:
                handoff(server, tid)
                server = None
            args = ["--remote", "unix://", *args]
        finally:
            if server is not None:
                server.close()
    os.execv(executable, [executable, *args])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, Refusal) as error:
        print(f"codex: {error}", file=sys.stderr)
        sys.exit(1)
