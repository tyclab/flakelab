# Shared MCP accounts and the headless browser

`mcpShared.servers` registers OAuth MCP accounts in Claude and Codex under the
same names; both clients use one authorization per account.

```nix
mcpShared = {
  gateway = null; # on the credential host; "user@credential-host" everywhere else
  servers = {
    mail-private = { url = "https://mail.example/mcp"; callbackPort = 18872; };
    mail-work = { url = "https://mail.example/mcp"; callbackPort = 18873; };
  };
};
```

## How it works

- Each server entry runs `flakelab mcp connect <account>`. On the credential
  host that starts the adapter against the account's credential directory.
  Every other box reaches the credential host over SSH and speaks MCP over that
  connection, so SSH to it must work without a prompt. No MCP port is opened.
- Credentials live only on the credential host, one directory per account:
  `~/.local/state/flakelab/mcp-auth/<account>/`. **Keep that directory out of
  any synced folder**: two copies of a rotating refresh token invalidate each
  other. The generated configuration holds addresses and ports, never a token.

## Jobs

| Job                                              | Command                                |
| ------------------------------------------------ | -------------------------------------- |
| See which accounts have stored credentials       | `flakelab mcp status`                  |
| Sign in (on a box with a desktop browser)        | `flakelab mcp login [account…]`        |
| Sign in again after the provider revoked a grant | `flakelab mcp login --fresh <account>` |

## Moving existing Codex grants

Once, on the credential host, instead of one login per account:

1. Stop every Codex process on that host that uses those servers.
2. Switch the host to the configuration that declares `mcpShared.servers`.
3. Run `flakelab mcp import-codex`.
4. Start the clients again.

The import leaves a rollback copy of Codex's file beside it
(`.credentials.json.before-shared-mcp`). **Never restore that copy while the
shared adapter is in use**: the refresh token has one owner. Grants Codex keeps
only in the OS keyring cannot be moved; those accounts need a login.

## Native HTTPS servers

`flakelab mcp doctor` does not check the shared accounts. It checks the native
HTTPS servers in `codexSettings.mcp_servers` that authenticate with
`bearer_token_env_var` or `http_headers_helper`: that the secrets source holds
the token or the helper yields one, and their entries in the Claude and Codex
client files. It checks a fresh invocation. Clients that already run keep the
credentials they started with: restart them before retiring an old key, and
check their real connections. After provisioning or rotating a key, `--live`
also initializes each of those endpoints and lists its tools without calling
any; it refuses redirects, so a bearer token cannot be forwarded to another
endpoint.

For a client without native `headersHelper` / `http_headers_helper` support
(such as `agy`), `flakelab mcp connect <name>` also launches any enabled
`http_headers_helper` server in `codexSettings.mcp_servers` locally over stdio
through the pinned `mcp-remote` (`--transport http-only --no-oauth --header-command`),
re-running the helper on HTTP 401 without copying the bearer token into that
client's config file.

For a stateless Streamable HTTP endpoint using `initialize` or `server/discover`,
`agy.rustMcpServers = [ "hub" ];` opts the named helper server into a
Nix-built stdio bridge. Each process runs the shell helper before every HTTPS
POST. It must return only the `Authorization` bearer header. The bridge
accepts JSON and SSE replies, refuses redirects and session IDs, and never
replays a failed POST. It limits each message and response to 16 MiB and
supports up to 32 simultaneous calls with four extra slots for control messages.
Helper and connection setup each get 10 seconds. Initialization, discovery and
notification POSTs get 30 seconds. Tool calls time out after 30 minutes without
response data. An SSE heartbeat restarts the idle timer.
Closing stdin cancels local waits.
Removing the name restores `mcp-remote` for new connections. The default
list is empty. Shared OAuth accounts keep their existing adapter.

flakelab writes no entry into agy's own `~/.gemini/config/mcp_config.json`;
its servers reach agy only through the plugin `flakelab`
(`flakelab_questions`). With `agy.enable`, `flakelab mcp doctor` reads both
files and changes neither. An entry for a helper server is optional; when
present it must run `flakelab mcp connect <name>` (else
`agy-client-config-mismatch`), not be `disabled` (`agy-server-disabled`) and
name an executable, looked up on `PATH` when bare (`agy-command-missing`), and
that server's row says `"agy": "present"` or `"absent"`. Every other entry
that runs `flakelab mcp connect`, and each plugin server, gets an agy row:
`configured`, `agy-server-disabled`, `agy-command-missing`,
`agy-server-not-served` (connect refuses that name) or
`agy-plugin-server-missing`. A plugin server is `agy-server-disabled` too when
`agy mcp disable` turned it off: agy records that in its own file, under the
server's full name. A file agy cannot read makes the row of each helper server
with `agyEnabled` `agy-client-config-invalid`, or is one such row when there is
none.

## Headless browser

`mcpBrowsers.headless = true` registers `playwright-headless` in Claude and
Codex. When flakelab’s agy plugin is enabled, it registers the same server as
`flakelab_headless`. Each process gets a fresh in-memory profile, so parallel sessions
share no cookies. Server and browser come from one nixpkgs package and move
together. The Windows Chrome bridge is separate and unchanged. Snapshots and
screenshots land in `.playwright-mcp/` under the session's working directory.
