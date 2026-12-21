"""The released Herdr JSON-RPC API, without implicit core startup."""

import json
import os
from pathlib import Path
import socket
import subprocess
import tomllib

# Refusal lives in session_common so the tmux host needs no Herdr module; the Herdr modules import it here.
from session_common import Refusal


class RpcError(Refusal):
    def __init__(self, error):
        self.kind = error.get("data", {}).get("kind")
        super().__init__(error.get("message", "Herdr request failed"))


def socket_path():
    if os.environ.get("HC_SOCKET"):
        return Path(os.environ["HC_SOCKET"])
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "herdr-core/config.toml"
    try:
        configured = tomllib.loads(config.read_text()).get("socket")
        if configured:
            return Path(configured)
    except (OSError, ValueError):
        pass
    session = os.environ.get("HC_SESSION", "").strip() or "default"
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if runtime.is_dir():
        return runtime / "herdr-core" / (session + ".sock")
    state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state")
    return state / "herdr-core" / session / (session + ".sock")


class Core:
    def __init__(self, path=None, expected=None):
        self.socket = os.fspath(path or socket_path())
        self.sequence = 0
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(40)
        try:
            self.sock.connect(self.socket)
        except OSError as error:
            self.sock.close()
            raise Refusal(f"Herdr is not reachable at {self.socket}: {error}; no core was started") from None
        self.stream = self.sock.makefile("rwb")
        try:
            self.hello = self.call("hello", {})
            self.id = self.hello["core"]["id"]
            if expected and self.id != expected:
                raise Refusal("Herdr core identity changed; refusing the saved terminal address")
        except Exception:
            self.close()
            raise

    def call(self, method, params=None):
        self.sequence += 1
        request = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params or {}}
        try:
            self.stream.write(json.dumps(request).encode() + b"\n")
            self.stream.flush()
            while True:
                line = self.stream.readline()
                if not line:
                    raise Refusal(f"Herdr disconnected during {method}; outcome unknown, not retried")
                response = json.loads(line)
                if response.get("id") == self.sequence:
                    if "error" in response:
                        raise RpcError(response["error"])
                    return response["result"]
        except (OSError, ValueError, KeyError) as error:
            raise Refusal(f"Herdr {method}: {error}; outcome unknown, not retried") from None

    def cli(self, *args):
        # The open connection proves which socket was selected. Pin it for hc.
        self.call("hello", {})
        result = subprocess.run(["hc", *args], env={**os.environ, "HC_SOCKET": self.socket},
                                text=True, capture_output=True, timeout=40)
        if result.returncode:
            raise Refusal(result.stderr.strip() or "Herdr command failed")
        return json.loads(result.stdout)

    def close(self):
        self.stream.close()
        self.sock.close()

    def event(self):
        line = self.stream.readline()
        if not line:
            raise Refusal("Herdr event stream disconnected")
        return json.loads(line)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
