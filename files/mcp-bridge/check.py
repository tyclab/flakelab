"""One disposable HTTPS upstream. No vendor client, network account, or user files."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
import select
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading

requests = queue.Queue()
release = threading.Event()
protocol = "2025-06-18"


class Server(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        requests.put((message, self.headers))
        method = message["method"]
        if "id" not in message:
            self.send_response(202)
            self.end_headers()
            return
        if method in ("redirect", "denied"):
            self.send_response(307 if method == "redirect" else 401)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            self.wfile.write(b"fixture-private")
            return
        if method in ("refusal", "mismatch"):
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            ident = message["id"] if method == "refusal" else "wrong-id"
            self.wfile.write(json.dumps({"jsonrpc": "2.0", "id": ident, "error": {
                "code": -32602, "message": "fixture-private", "data": "fixture-private"}}).encode())
            return
        self.send_response(200)
        stream = method in ("wait", "tools/call")
        self.send_header("Content-Type", "text/event-stream; charset=utf-8" if stream else "application/json")
        self.end_headers()
        if stream:
            self.wfile.write(b': ping\r\n\r\ndata: {"jsonrpc":"2.0",\r\ndata: "method":"notifications/progress"}\r\n\r\n')
            if method == "wait":
                release.wait(60)
                return
        result = {"extension": [1.2345678901234567]}
        if method == "initialize":
            result = {"protocolVersion": protocol, "serverInfo": {"name": "fixture", "version": "1"}, "capabilities": {}}
        elif method == "server/discover":
            result = {"supportedVersions": ["2026-07-28"], "capabilities": {}}
        body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
        self.wfile.write(b"data: " + body + b"\n\n" if stream else body)


def send(method, ident=None, **params):
    msg = {"jsonrpc": "2.0", "method": method}
    if ident is not None:
        msg["id"] = ident
    if params:
        msg["params"] = params
    proc.stdin.write(json.dumps(msg).encode() + b"\n")
    body, headers = requests.get(timeout=5)
    assert body == msg and headers["Authorization"] == "Bearer " + marker
    requested = params.get("_meta", {}).get("io.modelcontextprotocol/protocolVersion")
    assert headers["MCP-Protocol-Version"] == (requested or (None if method == "initialize" else protocol))
    assert headers["Mcp-Method"] == (method if requested else None)
    assert headers["Mcp-Name"] == (params.get("name") if requested else None)


def receive():
    assert select.select([proc.stdout], [], [], 5)[0]
    line = proc.stdout.readline()
    assert b"fixture-private" not in line
    return json.loads(line)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    cert = str(root / "cert.pem")
    key = str(root / "key.pem")
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", cert], check=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"https://127.0.0.1:{server.server_port}/mcp"
    config = root / "mcp.json"
    helper = 'echo fixture-private >&2; cat "$HOME/headers"'
    config.write_text(json.dumps({"nativeServers": {"fixture": {"url": url, "helper": helper}}}))
    # No sh or cat on the inherited PATH. The installed bridge must supply both.
    for tool in ("agy", "claude", "codex", "xdg-open", "wslview"):
        (root / tool).symlink_to(shutil.which("false"))
    env = dict(PATH=tmp, HOME=tmp, SSL_CERT_FILE=cert, FLAKELAB_MCP_CONFIG=str(config))
    proc = subprocess.Popen([sys.argv[1], "fixture"], env=env, bufsize=0, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    marker = "fixture-private"
    (root / "headers").write_text(json.dumps({"Authorization": "Bearer " + marker}))
    proc.stdin.write(b"\n   \t\r\n")
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
    send("server/discover", "probe", _meta=meta)
    assert receive()["result"]["supportedVersions"] == ["2026-07-28"]
    send("tools/call", "modern", _meta=meta, name="fixture")
    assert receive()["method"] == "notifications/progress"
    assert receive()["id"] == "modern"
    send("initialize", 1, protocolVersion=protocol, capabilities={}, clientInfo={"name": "check", "version": "1"})
    assert receive()["result"]["protocolVersion"] == protocol
    marker = "fixture-rotated"
    (root / "headers").write_text(json.dumps({"Authorization": "Bearer " + marker}))
    send("notifications/initialized")
    proc.stdin.write(b"  \n")
    send("wait", "pending")
    assert receive()["method"] == "notifications/progress"
    send("tools/call", "other", name="fixture", arguments={"extension": [1234567890123456789]})
    assert receive()["method"] == "notifications/progress"
    assert receive() == {"jsonrpc": "2.0", "id": "other", "result": {"extension": [1.2345678901234567]}}
    send("notifications/cancelled", requestId="pending")
    send("refusal", "refused")
    assert receive() == {"jsonrpc": "2.0", "id": "refused",
                         "error": {"code": -32602, "message": "MCP request refused."}}
    for method in ("redirect", "denied", "mismatch"):
        send(method, method)
        assert receive()["error"]["code"] == -32000
    for n in range(32):
        send("wait", 100 + n)
        assert receive()["method"] == "notifications/progress"
    proc.stdin.write(b'{"jsonrpc":"2.0","id":400,"method":"ping"}\n')
    overflow = receive()
    assert overflow["id"] == 400 and "not sent" in overflow["error"]["message"]
    send("notifications/cancelled", requestId=100)
    send("ping", 401)
    assert receive()["id"] == 401
    (root / "headers").write_text("fixture-private")
    proc.stdin.write(b'{"jsonrpc":"2.0","id":4,"method":"ping"}\n')
    assert receive()["error"]["code"] == -32000
    proc.stdin.close()
    assert proc.wait(timeout=3) == 0
    assert requests.empty() and not proc.stderr.read()
    release.set()
