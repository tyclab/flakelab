//! One stdio client, one stateless Streamable HTTP endpoint. Never replay a POST.
use futures_util::{StreamExt, TryStreamExt, future::abortable, stream::FuturesUnordered};
use nix::{
    sys::signal::{Signal, killpg},
    unistd::Pid,
};
use reqwest::{
    Client, Url,
    header::{ACCEPT, AUTHORIZATION, CONTENT_TYPE, HeaderValue},
};
use rmcp::{
    model::{JsonRpcMessage, ProtocolVersion, RequestId},
    transport::common::http_header::*,
};
use serde_json::{Value, json};
use sse_stream::SseStream;
use std::{cell::OnceCell, collections::HashMap, env, fs, io, process::Stdio, time::Duration};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::{Child, Command},
    signal::unix::{SignalKind, signal},
    sync::mpsc,
    time::timeout,
};
use tokio_util::codec::{FramedRead, LinesCodec};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
// Typed tool models discard extension fields. Use the SDK envelope to correlate messages
// and pass the original bytes through, including schemas, numbers and vendor metadata.
type Rpc = JsonRpcMessage<Value, Value, Value>;
const MAX_BYTES: usize = 16 * 1024 * 1024;
const MAX_CALLS: usize = 32;
const CONTROL_SLOTS: usize = 4;
const STARTUP: Duration = Duration::from_secs(10);
const CONTROL_TIMEOUT: Duration = Duration::from_secs(30);
const IDLE_TIMEOUT: Duration = Duration::from_secs(30 * 60);

fn failure(id: &RequestId, code: i32, message: &'static str) -> String {
    json!({"jsonrpc":"2.0","id":id,"error":{"code":code,"message":message}}).to_string()
}

struct Helper(Child);
impl Drop for Helper {
    fn drop(&mut self) {
        // Cancellation or EOF during a shell pipeline must also stop its descendants.
        if let Some(pid) = self.0.id() {
            let _ = killpg(Pid::from_raw(pid as i32), Signal::SIGKILL);
        }
    }
}

async fn authorization(script: &str) -> Result<HeaderValue> {
    let mut helper = Helper(
        Command::new("sh")
            .arg("-s")
            .process_group(0)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()?,
    );
    let child = &mut helper.0;
    child
        .stdin
        .take()
        .unwrap()
        .write_all(script.as_bytes())
        .await?;
    let mut bytes = Vec::new();
    child
        .stdout
        .take()
        .unwrap()
        .take(16385)
        .read_to_end(&mut bytes)
        .await?;
    if bytes.len() > 16384 || !child.wait().await?.success() {
        return Err("helper failed".into());
    }
    let headers: Value = serde_json::from_slice(&bytes)?;
    let value = headers["Authorization"]
        .as_str()
        .ok_or("missing authorization")?;
    if headers.as_object().is_none_or(|h| h.len() != 1)
        || value
            .strip_prefix("Bearer ")
            .is_none_or(|s| s.trim().is_empty())
    {
        return Err("expected only a bearer header".into());
    }
    let mut header = HeaderValue::from_str(value)?;
    header.set_sensitive(true);
    Ok(header)
}

struct Bridge {
    out: mpsc::Sender<String>,
    client: Client,
    url: Url,
    helper: String,
    version: OnceCell<HeaderValue>,
}

impl Bridge {
    fn configured(out: mpsc::Sender<String>) -> Result<Self> {
        let config: Value = serde_json::from_slice(&fs::read(env::var("FLAKELAB_MCP_CONFIG")?)?)?;
        let server = &config["nativeServers"][env::args().nth(1).ok_or("server name")?];
        let url = Url::parse(server["url"].as_str().ok_or("url")?)?;
        if url.scheme() != "https"
            || url.host().is_none()
            || !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
            || url.port() == Some(0)
        {
            return Err("invalid endpoint".into());
        }
        let client = Client::builder()
            .https_only(true)
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .connect_timeout(STARTUP)
            // Idle only. A long-running tool can keep its stream alive with SSE comments.
            .read_timeout(IDLE_TIMEOUT)
            .build()?;
        Ok(Self {
            out,
            client,
            url,
            helper: server["helper"].as_str().ok_or("helper")?.into(),
            version: OnceCell::new(),
        })
    }

    async fn emit(
        &self,
        raw: &str,
        id: &RequestId,
        initialize: bool,
        refused: bool,
    ) -> Result<bool> {
        let message = serde_json::from_str::<Rpc>(raw)?;
        // A policy denial can be an HTTP 400 with a JSON-RPC error. Retain the code only.
        if refused {
            if let Rpc::Error(e) = message
                && e.id.as_ref() == Some(id)
            {
                self.out
                    .send(failure(id, e.error.code.0, "MCP request refused."))
                    .await?;
                return Ok(true);
            }
            return Err("invalid refusal".into());
        }
        let done = match message {
            Rpc::Response(r) if r.id == *id => {
                if initialize {
                    let version = r.result["protocolVersion"].as_str().ok_or("version")?;
                    self.version
                        .set(HeaderValue::from_str(version)?)
                        .map_err(|_| "duplicate init")?;
                }
                true
            }
            Rpc::Error(e) if e.id.as_ref() == Some(id) => true,
            Rpc::Request(_) | Rpc::Notification(_) => false,
            _ => return Err("response id mismatch".into()),
        };
        self.out.send(raw.replace(['\n', '\r'], " ")).await?;
        Ok(done)
    }

    async fn post(&self, line: String, id: Option<&RequestId>, call: Value) -> Result<()> {
        let auth = timeout(STARTUP, authorization(&self.helper)).await??;
        let mut post = self
            .client
            .post(self.url.clone())
            .header(AUTHORIZATION, auth)
            .header(CONTENT_TYPE, JSON_MIME_TYPE)
            .header(ACCEPT, "application/json, text/event-stream");
        let method = call["method"].as_str().unwrap_or_default();
        let initialize = method == "initialize";
        if id.is_none() || initialize || method == "server/discover" {
            post = post.timeout(CONTROL_TIMEOUT);
        }
        // Modern clients start with server/discover and put the version on each request.
        let params = &call["params"];
        if let Some(version) = params["_meta"]["io.modelcontextprotocol/protocolVersion"].as_str() {
            post = post.header(HEADER_MCP_PROTOCOL_VERSION, version);
            if version >= ProtocolVersion::STANDARD_HEADERS.as_str() {
                post = post.header(HEADER_MCP_METHOD, method);
                let name = match method {
                    "tools/call" | "prompts/get" => &params["name"],
                    "resources/read" | "resources/subscribe" | "resources/unsubscribe" => {
                        &params["uri"]
                    }
                    "tasks/get" | "tasks/update" | "tasks/cancel" => &params["taskId"],
                    _ => &Value::Null,
                };
                if let Some(name) = name.as_str() {
                    post = post.header(HEADER_MCP_NAME, name);
                }
            }
        } else if let Some(version) = self.version.get() {
            post = post.header(HEADER_MCP_PROTOCOL_VERSION, version);
        }
        drop(call);
        let response = post.body(line).send().await?;
        let refused = response.status() == reqwest::StatusCode::BAD_REQUEST;
        if !(refused || response.status().is_success())
            || response.headers().contains_key(HEADER_SESSION_ID)
        {
            return Err("expected a successful stateless POST".into());
        }
        let Some(id) = id else { return Ok(()) };
        let mime = response
            .headers()
            .get(CONTENT_TYPE)
            .ok_or("content type")?
            .to_str()?
            .split(';')
            .next()
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase();
        let mut available = MAX_BYTES;
        let mut bytes = response.bytes_stream().map(move |next| -> io::Result<_> {
            let chunk = next.map_err(io::Error::other)?;
            available = available
                .checked_sub(chunk.len())
                .ok_or(io::ErrorKind::InvalidData)?;
            Ok(chunk)
        });
        if mime == JSON_MIME_TYPE {
            let mut body = Vec::new();
            while let Some(chunk) = bytes.try_next().await? {
                body.extend_from_slice(&chunk);
            }
            if self
                .emit(std::str::from_utf8(&body)?, id, initialize, refused)
                .await?
            {
                return Ok(());
            }
        } else if mime == EVENT_STREAM_MIME_TYPE {
            let mut events = SseStream::from_bytes_stream(bytes);
            while let Some(event) = events.try_next().await? {
                if let Some(data) = event.data
                    && !data.trim().is_empty()
                    && self.emit(&data, id, initialize, refused).await?
                {
                    return Ok(());
                }
            }
        }
        Err("no matching response".into())
    }

    async fn run(&self) -> Result<()> {
        let mut input = FramedRead::new(
            tokio::io::stdin(),
            LinesCodec::new_with_max_length(MAX_BYTES),
        );
        let mut stop = signal(SignalKind::terminate())?;
        let mut posts = FuturesUnordered::new();
        let mut pending: HashMap<RequestId, futures_util::future::AbortHandle> = HashMap::new();
        loop {
            let line = tokio::select! {
                biased;
                _ = stop.recv() => return Ok(()),
                result = posts.next(), if !posts.is_empty() => {
                    if let Some(Some(id)) = result {
                        pending.remove(&id);
                    }
                    continue;
                }
                line = input.try_next() => match line? { Some(line) => line, None => return Ok(()) }
            };
            if line.trim().is_empty() {
                continue;
            }
            let (id, call) = match serde_json::from_str::<Rpc>(&line)? {
                Rpc::Request(r) => (Some(r.id), r.request),
                Rpc::Notification(n) => {
                    if n.notification["method"] == "notifications/cancelled"
                        && let Ok(target) = serde_json::from_value::<RequestId>(
                            n.notification["params"]["requestId"].clone(),
                        )
                        && let Some(handle) = pending.get(&target)
                    {
                        handle.abort();
                    }
                    (None, n.notification)
                }
                _ => (None, Value::Null),
            };
            if let Some(key) = &id {
                if pending.len() >= MAX_CALLS {
                    self.out
                        .send(failure(key, -32000, "MCP bridge busy. Request not sent."))
                        .await?;
                    continue;
                }
            } else if posts.len() - pending.len() >= CONTROL_SLOTS {
                // Cancellation of the local wait has already been requested above.
                continue;
            }
            let request_id = id.clone();
            let (post, abort) =
                abortable(async move { self.post(line, request_id.as_ref(), call).await });
            if let Some(key) = id.clone()
                && pending.insert(key, abort).is_some()
            {
                return Err("duplicate request".into());
            }
            posts.push(async move {
                if matches!(post.await, Ok(Err(_)))
                    && let Some(key) = &id
                {
                    let _ = self
                        .out
                        .send(failure(
                            key,
                            -32000,
                            "MCP transport failed. Outcome unknown.",
                        ))
                        .await;
                }
                id
            });
        }
    }
}

// Backpressure must not keep the process alive after stdin EOF.
async fn write_lines(mut lines: mpsc::Receiver<String>) -> Result<()> {
    let mut out = tokio::io::stdout();
    while let Some(mut line) = lines.recv().await {
        line.push('\n');
        out.write_all(line.as_bytes()).await?;
        out.flush().await?;
    }
    Ok(())
}

fn main() -> std::process::ExitCode {
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    let result = runtime.block_on(async {
        let (out, lines) = mpsc::channel(1);
        let bridge = Bridge::configured(out)?;
        tokio::select! { result = bridge.run() => result, result = write_lines(lines) => result }
    });
    // Tokio stdin can still be waiting on a pipe when the client terminates the bridge.
    runtime.shutdown_background();
    if result.is_err() {
        eprintln!("flakelab MCP bridge stopped: invalid configuration or transport failure");
        return std::process::ExitCode::FAILURE;
    }
    std::process::ExitCode::SUCCESS
}
