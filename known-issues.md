# Known Issues

## WSL mount guard fails to start on NixOS (worked around)

WSL generates `wsl-mnt-guard.service` with `ExecStart=/bin/true`, a path NixOS
does not have, so the guard fails with `203/EXEC` and `flakelab update` exits 4.
The WSL target ships a drop-in that points `ExecStart` at the Nix store's
`true`. After an update `systemctl status wsl-mnt-guard.service` shows
`active (exited)`; no WSL shutdown is needed. The workaround is still needed on
WSL 3.0.3.

## WSL interop during provisioning

Windows executables fail with `exec format error` when the `WSLInterop` entry
is gone from the VM's `binfmt_misc` registry. WSL 2.7.10 and 2.7.11 lost it
when a systemd distro was provisioned or stopped; WSL 3.0.3 protects it.

- Recovery: `wsl --shutdown` from Windows. It ends every WSL session.
- Run `flakelab build-distro` and `flakelab test-provision` in a disposable
  session: they create and stop distros.
- A missing handler and a stale `WSL_INTEROP` socket are different failures:
  check both before deciding that Windows integration is down.
- Never replace WSL's handler by hand or disable its protection.

## No user manager: `user@<uid>.service` fails with `Permission denied`

**Symptom.** On some starts no user unit runs: `ssh-add` prints
`Error connecting to agent`, `systemctl --user` cannot connect, and the journal
has `Failed to create /<cgroup>/user.slice/…/init.scope control group:
Permission denied`. `cat /proc/1/cgroup` reads `0::/<cgroup>/init.scope`
instead of `0::/init.scope`.

**Cause.** WSL starts a distro in the cgroup of the process that launches it.
Another program in the VM (seen with an endpoint-security agent) can put that
launcher into a cgroup only root may enter, and the user manager cannot reach
its own cgroup below it. Which distro starts first decides, so the same box
works one day and not the next.

**Fix.** `flakelab-wsl-init-cgroup` moves the distro into a cgroup of its own
before systemd starts; `flakelab doctor` reports it under "systemd cgroup". A
distro from before that fix: `flakelab update`, then `wsl --shutdown` from
Windows.

If `/proc/1/comm` is not `systemd`, WSL started the distro without systemd:
restore `[boot] systemd=true` in `/etc/wsl.conf`, then `wsl --shutdown`.

Starting this distro first, making it the default or changing the other
cgroup's mode does not help.

## `user@<uid>.service` fails on the first switch of a fresh import

The first switch of a freshly imported distro ends with
`warning: the following units failed: user@1000.service` and exit status 4.
Nothing to do: the next boot clears it, and the provisioner restarts the distro
right after that switch. Exit 4 means a unit failed, not that the switch failed
([A switch's result](ARCHITECTURE.md#a-switchs-result)). If the unit is still
failed after a restart, read `systemctl --failed` and
`journalctl -u user@<uid>.service`, and see the entry above.

## Terminal Rendering Corruption (Null Bytes from wsl.exe)

`wsl.exe` writes UTF-16 null bytes. Sent to the terminal they stop it from
showing new output until Enter or Ctrl+C. Rule for scripts that call
`wsl.exe`: send its output to a file, or strip it with `tr -d '\0\r'` before
it reaches the terminal (`wsl_clean` in the lifecycle scripts;
``-replace "`0", ''`` in `setup-wsl-nix.ps1`).

`stty sane`, `< /dev/null` alone and piping through `tee` do not help.

## Non-TTY Hangs (SSH, Prompts, Pipes)

Anything that waits for input hangs forever without a terminal: no error, no
output. Provisioning steps and test re-runs have no terminal and **no SSH
agent with a loaded key**; never write one that assumes either.

| Pattern                                  | Why it hangs                                                     |
| ---------------------------------------- | ---------------------------------------------------------------- |
| `zsh -ilc '…'`                           | the interactive shell's ssh-agent plugin asks for the passphrase |
| `git+ssh://` in an unattended step       | no agent and no terminal for the passphrase                      |
| `\| tee` or `\| Tee-Object` on `wsl.exe` | background processes keep the pipe open                          |
| `read` in an alias, a tool that prompts  | blocks on stdin                                                  |
| `sudo` with arguments outside sudoers    | password prompt                                                  |
| `ssh -T git@host`                        | passphrase prompt                                                |

- Run in-distro checks with `zsh -lc`, never `zsh -ilc`.
- Make steps that reach SSH skip when their result already exists.
- Guard prompts with `[[ -t 0 ]]`.
- Send `wsl.exe` output to a file instead of a pipe.
- `GIT_SSH_COMMAND` with `-i` does not replace the agent: with a
  passphrase-protected key it fails with `Permission denied (publickey)`.
- An activation step that needs SSH and finds no key in the agent is deferred,
  not failed, and the health check shows it as `[DEFER]`. The first
  `flakelab update` after an interactive login completes it.

## The WSL disk image grows until the operator compacts it

The distro lives in a dynamic `ext4.vhdx` with a 1 TB virtual size. The file
grows whenever the VM touches a part of that range it never wrote before and
never shrinks by itself, so it holds the highest usage the VM ever reached, not
today's: builds, Docker layers and scratch files inflate it far past the data
inside. One box's image was 165 GB for 122 GB of files, and its 277 GB host
drive fell from 27 GiB free to 0.4 GiB in a week while `df` inside the VM showed
13 % used. A full host drive fails writes inside every session on the box, so
watch the drive that holds the image.

The image is not sparse, and `wsl --manage <distro> --set-sparse true` is not
the fix: WSL 2.5.6 put it behind `--allow-unsafe` because sparse images
corrupted data ([microsoft/WSL#10609](https://github.com/microsoft/WSL/issues/10609),
still open), WSL 3.0.2 only re-enabled it as experimental without a fix, and a
sparse image on a drive that ran out of space came back unreadable
([microsoft/WSL#41837](https://github.com/microsoft/WSL/issues/41837)).

**Cleanup only helps when it keeps the peak low.** Space freed after the image
has grown stays in the file until the next compaction. WSL mounts `/` with
`discard`, so each freed block is reported as it is freed: no `fstrim` is needed,
and the `fstrim` timer is off on the wsl target (its
`ConditionVirtualization=!container` never passes there). What the box frees by
itself on its daily timers (`docker-prune` and `flakelab-prune` run on
`pruneSchedule`, daily by default):

- `nix-gc` frees the Nix store, and `docker-prune` Docker's unused images,
  stopped containers and build cache older than a week (`until=168h`). Images
  built or pulled in the last week survive it; with no container running,
  `docker image prune -af` takes them too.
- The `flakelab-prune` user timer frees the tool caches: Codex releases other
  than the current one that no session runs, unused uv and pre-commit cache
  entries, `~/.platformio` and
  `~/.cache/huggingface` unwritten for 30 days, and npx's package folders under
  `~/.npm/_npx` unchanged for 7 days and used by no running process.
- **Replaced skills and plugin versions.** Claude Code keeps what it replaces
  under `~/.claude`, where an agent's search finds an outdated or removed skill:
  a claude.ai skill a sync replaced in `skills/.trash`, and a plugin version an
  update replaced in `plugins/cache`, marked `.orphaned_at`. `flakelab-prune`
  deletes a trash entry after a day, and a marked version once no `claude`
  process is older than its marker (only a session started before the update
  can have loaded it); a version `installed_plugins.json` names stays. A
  `temp_git_*` clone left in the cache goes after a day.
- **Build cache.** PlatformIO's build cache in `~/.buildcache` (WLED's
  `platformio.ini` puts it there) is an SCons cache: a hit refreshes an entry's
  mtime, so `flakelab-prune` deletes entries unused for more than 7 days. The
  top level (its config) stays, and a build that wanted a deleted entry only
  misses the cache.
- **`/tmp`.** systemd's stock rule deletes what is older than 10 days, but
  counts access time, so any scan that reads `/tmp` (a backup, an indexer, an
  agent's `grep`) keeps old files there for good. With `tmpCleanupPeriodDays`
  set, the daily `systemd-tmpfiles-clean` ages files by modification and change
  time and directories by modification time instead. Files go one by one, so
  an old file goes even inside a tree still in use: keep nothing in `/tmp`
  that must outlive the period, or hold a BSD lock (`flock`) on its directory
  while it is in use.

A `flakelab-prune` that ends failed says why in `journalctl --user -u flakelab-prune`:
the process that still holds the uv cache (a long-lived `uv run`), the folders in it
that a process running as root left and that need `sudo chown` back, or a build
cache entry or npx folder it could not delete.

The compaction itself is the operator's, from Windows. It stops the distro and
ends every session on it, so run `flakelab sessions --save` first and
`flakelab sessions --open` afterwards:

```powershell
wsl --manage <distro> --compact
```

Check first that `wsl --help` lists `--compact` under `--manage`; a WSL that
does not is updated with `wsl --update`. On one box a compaction after the
cleanup took the image from 164 GB to 101 GB for 72 GB of files and gave the
host drive 64 GB back.

## Lane folders grow until something deletes them

Agent sessions leave lane folders behind (clones, linked worktrees, build
output) that nothing else removes, tens of GiB on a busy box within two weeks.
`laneCleanupRoot` turns on the daily `flakelab-lane-cleanup`, which deletes a
lane once it is old, idle, clean and pushed, and logs every lane it keeps with
the reason (`journalctl --user -u flakelab-lane-cleanup`). A lane kept day
after day needs its owner: commit and push, drop the stash, or delete the
folder by hand. Some reasons are the check's limits, not the lane's:

- A bare clone without remote-tracking refs (`git clone --bare` or `--mirror`)
  has its branches only in `refs/heads`, so they read as unpushed.
- A folder that root or a container wrote reads as foreign-owned; the log line
  names it and the `sudo chown` that gives it back.
- A process of another user (root, a container) is seen by its arguments only,
  and a Docker bind mount not at all: stop such a container before its lane
  ages out.

## Slow session start or dead interop: no memory block for the vsock ring

A WSL session that takes about ten seconds to start, or Windows executables
failing with `exec format error` or `accept4 failed 110` while the `WSLInterop`
handler is registered, can mean the kernel found no free order-7 block for an
hv_sock ring: `dmesg | grep 'page allocation failure'` names the order and
`/proc/buddyinfo` shows the fragmentation. Relief without a restart:
`sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches; echo 1 > /proc/sys/vm/compact_memory'`.
The flake sets `vm.compaction_proactiveness = 60`; on the Windows side,
`autoMemoryReclaim=gradual` with swap configured in `.wslconfig` kept the
failures at zero.

## `/mnt/c` returns `Input/output error`

When the drvfs mounts lose the Windows-side file server, `/mnt/c` and `/mnt/d`
answer `Input/output error`, and `powershell.exe` and `cmd.exe` fail the same
way because they live on `/mnt/c`. `flakelab doctor` does not see it: it checks
that the interop handler is registered, not the mounts. Never unmount the live
mount first, or a failed remount leaves the drive unmounted outright. Test on a
scratch mountpoint, `sudo mount -t drvfs 'C:\' /tmp/ctest -o metadata,uid=1000,gid=100`,
and swap only if that works. `UtilConnectVsock … port 50002 failed 110` means
the file server is gone: only a WSL restart from Windows recovers it, and that
ends every session, so it is the operator's call.

## The terminal loses focus every half minute

When a WSLg distro's compositor has crashed, Windows relaunches its `msrdc.exe`
client about every 30 seconds and each launch takes the keyboard focus from
the terminal. `tail /mnt/wslg/stderr.log` shows the relaunches.

NixOS-WSL's bind mount of `/tmp/.X11-unix/X0` can prevent the restarted
compositor from replacing its socket. On the default `/tmp` layout, flakelab
suppresses that redundant unit and keeps WSL's mount of the containing
directory. A separately mounted `/tmp` keeps upstream's socket mount so X11
remains reachable. This removes a recovery obstacle; it does not fix the
upstream clipboard crash or restart a compositor whose retry limit is exhausted.

An existing mount or exhausted compositor may need the next WSL start to
clear. A WSL restart ends every session and remains the operator's decision.

## A hard crash leaves broken git objects

After a crash of the VM or the host, checkouts can hold zero-length loose
objects and NUL-padded reflogs, and `gitchecker` stops at the first broken
repository. Find them with `git fsck --no-dangling` and
`find .git/objects -type f -empty ! -name '*.promisor'`; move the empty objects
aside, strip the NULs from `.git/logs/**`, point the branch back at its last
intact commit with `git update-ref`, then `git read-tree HEAD`. Compare with a
clone on another machine before recommitting. An empty stray `.git` directory
above the checkouts (`~/git/.git`, left by a tool that used `~/git` as its
session root) shows in `gitchecker` as `skipped: not a git repository`;
remove it once it is confirmed empty.

## A checkout inside a sync client's folder corrupts `.git`

A file-sync client (Synology Drive, OneDrive, Dropbox) that replicates a
checkout including `.git` leaves conflict copies of `config`, `index` or
`packed-refs` (`*_Conflict*` and similar), and git then fails in ways that look
like its own bugs. Run `find . -name '*_Conflict*'` and `git fsck` before
blaming git; keep checkouts outside synced folders or exclude `.git` from the
sync.

## `wsl.exe -d <distro> -- <command>` loses quoting

After `--`, `wsl.exe` hands the words, joined, to the login shell: quotes and
a `$?` inside them are lost, so a multi-word check runs only its first word.
Use `--exec`, which keeps argv but skips the login `PATH`, so name the shell by
its full path: `wsl.exe -d <distro> -u <user> --exec /run/current-system/sw/bin/zsh -c '…'`.
A `Failed to translate '\\wsl.localhost\…'` line on stderr is the working
directory not translating and is harmless.

## A localhost callback in WSL is refused: Windows excluded port ranges

A listener in WSL on 127.0.0.1, such as an OIDC login callback, is reachable
from the Windows browser only while no Windows excluded port range covers its
port. Hyper-V and WinNAT reserve those ranges at runtime, with no reboot or
config change, so a login that worked yesterday ends in "connection refused"
while every server-side step succeeds. Check with
`netsh.exe int ipv4 show excludedportrange protocol=tcp`. Reserved ranges in
the low thousands mean the TCP dynamic port range was moved there
(`MaxUserPort` under `HKLM\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters`):
remove it and restore the default with
`netsh int ipv4 set dynamic tcp start=49152 num=16384` (and `ipv6`), as
administrator. Never run `net stop winnat` from inside WSL: it hangs and cuts
WSL networking until Windows reboots.

## TCP connects, then stalls behind a host VPN tunnel

When Windows routes through a tunnel with a smaller MTU (WireGuard: 1420) and
no ICMP "fragmentation needed" reaches WSL, `eth0` keeps its larger MTU and
segments between the two sizes vanish. Connects succeed; the first large write
(a TLS ClientHello, a provider download, a git pack upload) stalls, mostly
against peers that advertise a large MSS. Compare `ping -M do -s 1392 <dst>`
(1420 bytes) with `-s 1393`: silent loss at 1421 is the black hole, while
"Message too long" means path MTU discovery works and the MTU is not the cause.
The fix is configuration (`net.ipv4.tcp_mtu_probing = 1`, an `eth0` MTU that
matches the tunnel, or an MSS clamp on the tunnel's far end), not a per-session
workaround.

## Containers time out beside another WSL distro's Docker

Every WSL 2 distro shares one network namespace: the bridges, routes and
firewall rules of a Docker in one distro are those of every other. A Docker
gives a new network a subnet that no route holds yet, but it restores a saved
network on the subnet it had. After a WSL restart two Dockers can then hold the
same subnet (`ip -4 route` lists it on two bridges), and the kernel sends the
traffic to the bridge listed first.

The WSL target sets `net.ipv4.conf.all.ignore_routes_with_linkdown`, so the
route of a bridge without a running container (`linkdown`) is skipped. The
setting belongs to the WSL VM: one flakelab distro sets it for every distro,
until WSL stops. With it, a connection to an address in an idle bridge's subnet
leaves by the default route instead of failing in WSL.

It does not help while both bridges have a running container: published ports,
container addresses and the containers' own outbound connections time out for
the bridge listed second. Create one of the two networks again
(`docker compose down`, then `up`, or `docker network rm` and `create`): a new
network takes a free subnet.

## `cc1` segfaults in a Docker build

`gcc: internal compiler error: Segmentation fault … cc1`, even for an empty
`main`, came from a corrupted local image layer: `cc1` truncated to exactly
8 MiB. Compare the size and checksum of `$(gcc -print-prog-name=cc1)` with a
good image instead of chasing package versions or memory. `docker rmi` and a
re-pull reuse the cached layer: `docker builder prune -af`, then
`docker rmi <image>`, then pull.

## `ssh-keygen` without a terminal writes an unencrypted key

Without a TTY and with `DISPLAY` set (WSLg, an agent's shell), `ssh-keygen`
falls back to askpass; with no askpass program installed it prints
`ssh_askpass: exec(): No such file or directory`, takes an empty passphrase and
exits 0. Generate keys in a real terminal, then check with
`ssh-keygen -y -P "" -f <key> >/dev/null`: success means the key has no
passphrase. `nix/home/git-ssh.nix` sets `AddKeysToAgent yes` for every host,
so a key's first use loads it into the agent, which travels wherever
`ForwardAgent` is on; a key that must stay out needs an earlier `Host` block
with `AddKeysToAgent no`, or `-o AddKeysToAgent=no` per call.

## A box without transcripts still holds the ones Syncthing gave it

Under `stateSyncthing`, a box with `stateTranscripts` off ignores the
transcript trees in the state-root folder (`<stateRoot>/.stignore`, written by
syncthing-init). Syncthing 2.1.3 only marks a file it already holds as ignored
and leaves it on disk, so a box that synced the folder before the ignore came in
keeps every transcript it took until then. The `(?d)` on each pattern does not
clean them up: it only lets Syncthing delete an ignored leftover when another
box deleted the folder holding it.

Delete them once by hand, and only after the switch put the patterns in place.
A file deleted while it is not yet ignored counts as a deletion, and Syncthing
sends that deletion to every box. A deleted ignored file sends nothing.

```sh
grep -c '^(?d)/' ~/flakelab-state/.stignore  # must print 6; otherwise stop
du -sh ~/flakelab-state/claude/projects ~/flakelab-state/codex/sessions \
  ~/flakelab-state/agy
find ~/flakelab-state/claude/projects -mindepth 2 -maxdepth 2 \
  \( -name '*.jsonl' -o -name '????????-????-????-????-????????????' \) \
  -exec rm -rf -- {} +
rm -rf ~/flakelab-state/claude/diverged ~/flakelab-state/codex/sessions \
  ~/flakelab-state/codex/diverged ~/flakelab-state/agy
```

Replace `~/flakelab-state` with the box's `stateRoot`. The `find` names exactly
what the first two patterns match; `memory/` and `memory-tombstones/` in the
same folders stay. To confirm that no deletion went out, count
`<stateRoot>/claude/projects/*/*.jsonl` on a box that keeps transcripts before
and after: the number does not drop.

## Synced transcripts lost their assistant model

When a prompt or a tool output set a model ID as a token (`token=<model ID>`),
the secret gate redacted every occurrence of that ID in the transcript's synced
copy, each assistant turn's `message.model` included. The gate now keeps that
field, but a synced copy is rewritten only when its session grows, so copies
made before stay redacted. `files/scripts/transcript-model-repair` restores the
field from the local originals while they exist (Claude deletes them after
`claudeCleanupPeriodDays`). Run it with `nix-backup`'s environment and the copy
deployed beside it, from whichever of the two units the box runs:

```sh
for unit in flakelab-state-sync flakelab-backup; do
  nb="$(systemctl --user show -p ExecStart --value "${unit}.service" \
    | grep -oE '/nix/store/[^ ;]+/bin/nix-backup' | head -n 1)"
  [[ -n "${nb}" ]] && break
done
repair() (
  eval "$(grep '^export ' "${nb}")"
  exec zsh "$(dirname "$(awk '$1 == "exec" { print $3 }' "${nb}")")/transcript-model-repair" "$@"
)
repair --dry-run   # counts per file, writes only its report
repair             # replaces what it can verify, keeps each preimage
repair             # a second run replaces nothing
```

`--original <dir>` reads a preserved copy of `~/.claude/projects` instead;
`--archive <dir>` must be a path without links. A copy without a placeholder in
an assistant `.message.model` has nothing to repair and needs no original. A
file is refused when its copy differs from what the current gate makes of the
original anywhere but an assistant `.message.model`, or when the original
changes while it is read or before the exchange; a running backup or sync stops
the repair. Each run writes a folder under
`~/.local/state/flakelab/transcript-model-repair/`: `report.tsv` (status, path,
lines, fields, reason per file) and, after a live run, the preimages with
`manifest.tsv`. Before it exchanges a file (`mv --exchange`, coreutils 9.5 or
later) the helper writes to disk its preimage, the repaired copy beside it
(`.<name>.flakelab-tmp.*`) and the manifest record naming both, so a run that
is stopped can still be rolled back. Leave such a file in place: after a stop
it may hold the only copy of a write that came in during the exchange, and
`repair --rollback <run folder>` puts that back over the repaired copy. A copy
that changed in the moment of the exchange is swapped back, and the repaired
copy is kept in the run's `rejected/`; when a second write lands before the
swap back, both stay where the manifest names them and the run fails.
`--rollback` puts the preimages back where a copy is still the one that run
wrote, from any directory, and removes the repair's files beside it. Delete
the run folder once the repair is confirmed.

## A tycswap release did not reach `main`

The `tycswap pin` workflow (`.github/workflows/tycswap-pin.yml`) turns a new
tycswap release into a pull request that merges itself. tycswap's Release
workflow starts it right after publishing, with the `tyclab-release` GitHub
App's token; its quarter-hour schedule is a fallback that GitHub runs hours
apart (four runs in the 25 hours to 2026-11-27 04:31 UTC).
Each run's summary says what it decided. Where it can stop:

- **No pull request, and the run fails at its last step with "GitHub Actions is
  not permitted to create or approve pull requests".** The token may not open
  pull requests: turn on "Allow GitHub Actions to create and approve pull
  requests" under Settings, Actions, General, Workflow permissions, first for
  the organization, then for the repository.
- **No runs at all.** Read tycswap's Release run: its last job (`pin`) starts
  this workflow with the App's token. It is skipped while the App's client ID
  variable (`RELEASE_APP_CLIENT_ID`) is unset in tycswap, and fails when the
  App is missing from flakelab, its private-key secret
  (`RELEASE_APP_PRIVATE_KEY`) is unset in tycswap, or the key was revoked
  (generate a new one in the App's settings and set it in both
  repositories). The schedule then pins the release hours later. To pin at
  once, start it under Actions, tycswap pin, Run workflow; a run on any other
  branch than `main` refuses.
- **The pull request is red.** When the pin itself did not build, its body
  says so ("This pin does not build") with the end of nix's log; otherwise
  read its CI run. Fix `main` (for example the Go builder a release needs);
  the next run replaces the pull request on the new `main`. A failed CI run is
  not started again by itself.
- **A CI run on the pull request waits for approval.** Only without the App:
  GitHub holds the `pull_request` run of `ci.yml` for a pull request
  `github-actions[bot]` opened, and the workflow approves it: right after it opens the pull request,
  or on its next run when GitHub had not created the run within two minutes.
  The pull request merges itself once that run's `lint`, `test` and
  `gitleaks` pass.
- **The run fails with "approving CI run … failed".** The workflow could not
  approve the pull request's CI run; GitHub's answer follows on that line.
  Approve the run by hand with "Approve workflows to run" on the pull request,
  and the pull request merges itself once the checks pass. Until then every
  run of the workflow fails the same way. When GitHub refused the approval,
  the workflow's `GITHUB_TOKEN` may not approve the run, and every pin needs
  that by hand until the workflow has a token that may.
- **Held on purpose.** Closing the pin's pull request by hand, or reverting a
  merged pin on `main`, holds that release: the workflow opens no other pin
  for it and pins the next release as usual. Pin by hand only a release it
  holds: to take one after all, reopen its pull request and turn auto-merge on
  again, or pin it by hand.
  Turning off auto-merge on an open pin pull request holds it too once its CI
  run has started; while that run waits for approval, the workflow arms the
  pull request again.
- **Says a branch is the head of a pull request the workflow did not open.**
  The workflow only counts pull requests its own bot opened from this
  repository; one named like its branch is left alone, and the pin waits until
  that pull request is closed or `main` moves on.

Without the App, the merge commit of a pin gets no CI run on `main`, not even
one held for approval (#450's got none): auto-merge merges with the token that
armed it, the workflow's `GITHUB_TOKEN`, and its push starts no workflow. The
pull request's head is the same tree, tested on an up-to-date branch.

## `tycswap` in an old session is an old version

`flakelab sessions` used to put tycswap's store path on the PATH of its windows
and of the tmux server it started, and a running process keeps its PATH. There,
`command -v tycswap` can print a path like
`/nix/store/…-tycswap-<version>/bin/tycswap`, whatever is installed now, and
`flakelab doctor` warns that this shell's tycswap is not the installed one.

`claude` is right at once, and so is `tycswap` in every new zsh that keeps the PATH
`.zshenv` gave it. These stay old:

- A shell from before the change: open a new one, or call
  `~/.local/share/flakelab/tycswap/bin/tycswap`, which is the installed one.
- A shell that is not zsh, in a session from before the change, until the session
  restarts.
- The shell tool of a Claude Code session from before the change: every call sets
  the PATH recorded at the session's start (`~/.claude/shell-snapshots/`) after
  `.zshenv` has run, until the session restarts.
- A tmux server or Codex's shared server from before the change, for what it
  starts without a zsh, until it restarts. Windows that `flakelab sessions --start`
  opens on that tmux server are right.
- A dashboard (`flakelab-web`) from before the change: it reads the accounts and
  switches with the tycswap of its start. Restart it when `flakelab doctor` says
  that it runs a previous generation's code (`remote-sessions.md` says what to
  look at first).

The question helper that tycswap asks a start's question through
(`TYCSWAP_PLACEMENT_BROKER`) was kept in the same way, as a path like
`/nix/store/…-flakelab-questions/bin/flakelab-questions`. `claude` is right at once
here too, and so is `tycswap start` typed directly in every new zsh. These keep the
old helper:

- A shell from before that change, for `tycswap start` typed directly: open a new one.
- A shell that is not zsh, in a session or on a tmux server or Codex's shared server
  from before that change, for the same, until that session or server restarts.
- A Claude Code session that already runs, for a question tycswap asks from inside it,
  until that session restarts.

## A question dialog shows three lines, or nothing

Measured 2026-12-10 with a test server, Claude Code 2.1.341 and agy 1.5.28.

- **Claude Code** shows three lines of an MCP dialog's message, each cut at the
  terminal width, then `… (+N more lines)`, and no key expands it
  (anthropics/claude-code #102766). A field's title and description are cut to
  one line (#115884). So `ask_question` cannot show a decision whole there;
  Claude sessions ask with Claude Code's own dialog, which flakelab's hook
  carries to the phone (`remote-sessions.md`).
- **agy** declares the dialog capability and answers every dialog request of a
  stdio server with `cancel` in the same second, without showing one
  (google-antigravity/antigravity-cli #2191, since 1.5.23; measured again on
  1.5.30). An `ask_question` from agy therefore reaches the phone and the inbox
  only. So an interactive agy asks with its own question tool, which shows a
  decision whole in the terminal (answered there on 1.5.30, also with Remote
  Control on). Nothing can answer that dialog from the inbox: agy's hooks run
  before or after a tool, not beside an open dialog (#2001, #2464); from
  another device it is answered through agy's Remote Control
  (`agy.remoteControl`). When #2191 is fixed, agy goes back to `ask_question`:
  `grep -rn agy-workaround` names the lines.
- **The phone push** carries the first 1,000 bytes of a question (hatyc,
  `flakelab_questions`); the inbox record shows all of it.

## agy's settings.json: the sandbox, merges while it runs, saved answers

Measured 2026-12-10 with agy 1.5.28.

- **Every sandboxed command fails first** with
  `sbox: exec /proc/self/exe: no such file or directory` and agy reruns it
  outside the sandbox, when `permissions.allow` lacks `read_file(/nix)` and
  `read_file(/run/current-system)`: the sandbox re-executes agy, whose loader
  is nix-ld. `agy.enable` adds both. With them, `echo`, `git --version`,
  `nix --version`, `command -v jq` and a listing of
  `/etc/profiles/per-user/*/bin` ran inside the sandbox; the network and
  `~/.config` inside it are untested.
- **`[nix-ld] FATAL … Posix(2)` can still occur** if the sandbox sees the
  store target but lacks the `/run/current-system` symlink. With `agy.enable`,
  shells and lanes launch `agy` with `NIX_LD` pointing directly to the store
  loader. Calling `~/.local/bin/agy` explicitly bypasses this launcher. The
  native binary still updates itself there.
- **A merge made while agy runs takes effect later.** agy re-reads the file
  before each of its own saves and keeps what changed on disk meanwhile, so
  nothing `agy.enable` merged is lost. But a running agy keeps the rules it read
  at start or at its own last save: merged rules apply at its next save
  (`/config`, `/permissions`, a trust answer) or restart.
- **"Always allow … (Persist to settings.json)" is not saved.** agy's log shows
  the grant (`persistGrants=[mcp(...)]`, `scope=PERMISSION_SCOPE_UNSPECIFIED`)
  and no file under `~/.gemini` changes. A rule meant to last belongs in
  `agy.permissions.allow`.
- **Only a real agy session proves the sandbox runs a command.** agy has no
  documented way to run one command in its sandbox without a model turn.
  `flakelab doctor` checks the two rules above and `unshare -U true`, nothing
  more.

## agy's installer takes no profile flags

Read 2026-12-10 (`https://antigravity.google/cli/install.sh`, sha256
`62966c07…`; agy 1.5.28).

- The install guide lists `--skip-aliases` and `--skip-path` for the
  installation scripts, but the script accepts only `-d`/`--dir` and `-h`, and
  any other argument stops it with `[ERROR] Unknown parameter` before anything
  is installed. The two flags are `agy install`'s; the script ends with a bare
  `agy install` (`|| true`), which configures the shell profile. So
  `agy.enable` runs the script without arguments, with `~/.local/bin` on PATH.
- Measured in a throwaway HOME: with `~/.local/bin` on PATH, `agy install`
  appends an `export PATH=…/.local/bin:$PATH` block to `~/.zshrc` through its
  symlink. When the link points into the read-only store, it fails to create
  its temporary file there, prints a non-fatal warning, leaves the link as it
  is and exits 0. Without `~/.local/bin` on PATH it only prints a warning.
- The script exits at once when `~/.local/bin/agy` exists: agy updates itself
  in the background during its runs, as the script says.

## agy conversations in the state root and their cleanup

Measured 2026-12-10 with agy 1.5.28.

- **The state root keeps a cleaned conversation readable, not resumable.**
  With `stateTranscripts`, `flakelab backup` copies each conversation's
  `brain/<uuid>/.system_generated/logs/transcript_full.jsonl` to
  `<stateRoot>/agy/conversations/<uuid>.jsonl`. agy lists and resumes a
  conversation from `conversations/<uuid>.db`, which is not copied, and no
  copy is ever pulled or restored. Not copied either: plans and other
  artifacts in `brain/<uuid>/`, `scratch/`, uploaded media, step outputs,
  `transcript.jsonl` (the same lines, long fields cut to about 4 KB) and the
  split copies under `logs/chunks/`. A subagent is a conversation of its own.
- **`agy conversations clean` leaves `brain/<uuid>/`.** It deletes the
  database with its `-wal` and `-shm` and the conversation's entry in
  `conversation_summaries.db`. `flakelab-agy-cleanup` deletes the folder
  after it.
- **Options go before the ids.** `agy conversations clean <uuid> --yes` reads
  `--yes` as another id, fails with `conversation "--yes" not found` and
  deletes nothing.
- **A conversation open in another agy is skipped with exit 0**
  (`Skipped 1 active conversation(s)`). agy sees it as open by a lock on
  `presence/<uuid>.lock`. A database another process holds open without
  that lock looks idle to agy; the cleanup checks both.
- **A conversation without a transcript is never cleaned.** It has no copy to
  check (1 of 74 databases on the measured box). Delete it with
  `agy conversations clean --yes <uuid>` if it is not wanted.
- **A `--review-secrets` delete scrubs only `transcript_full.jsonl`.** The
  database, `transcript.jsonl`, `logs/chunks/` and step outputs keep the
  secret until the conversation is cleaned.

## agy lanes: what `flakelab sessions` cannot do

Measured 2026-12-10 with agy 1.5.28 (`docs/agents/cli-development.md`).

- **No `--steer`.** agy queues a message typed during a turn, and a dialog
  takes Enter as its answer, so flakelab types into an agy lane only while it
  is idle.
- **No slash command as `--send`.** `/usage` and most other slash commands
  run without a turn, so no hook would report the lane idle again; some open
  a viewer that takes the next keys. `--compact` and `--close` type `/compact`
  and `/exit`; type others in the terminal.
- **`starting` until the first turn.** The hooks name a conversation's state
  from its first turn on. Before that, a lane counts as idle once agy's cursor
  waits in its empty input box above the prompt footer. A lane started without
  a prompt has no conversation id until its first message; its tmux window
  stays marked `agy:`.
- **Dialogs after a turn.** A turn's Stop hook cannot see what agy shows after
  it (the feedback survey, an artifact review). agy's cursor must show in its
  empty input box above the prompt footer before flakelab types, and a
  permission dialog or a viewer hides it.
- **A custom `statusLine`.** Without `stack_with_default`, it replaces the
  footer `? for shortcuts` that a lane needs to read idle: `--wait` then times
  out and `--close` refuses.
- **Resume.** agy keeps no model per conversation: a save line has none, so a
  resume opens on agy's default model. `agy --conversation <id>` with an id
  agy lacks starts a new conversation with a warning only, so flakelab resumes
  only a conversation whose `conversations/<id>.db` exists.
- **No helper list.** agy keeps no record of a conversation's helpers that
  flakelab can read.
- **Linked git worktrees.** In agy's terminal sandbox every `git` command in a
  linked worktree fails with `fatal: not a git repository: (null)`: the
  worktree's `.git` file points into the main clone's git directory, which the
  sandbox does not mount. `--start agy` adds `write_file(<git common dir>)` to
  `permissions.allow` in settings.json: under `read_file` the store is mounted
  read-only and `git add` or `git commit` fails with `index.lock: Read-only
file system` (measured on 1.5.30; with `write_file` alone, and with an
  earlier `read_file` rule left beside it, the store is writable).
  `--settings` cannot do it: its
  `permissions` replace the user's for that session instead of adding to them
  (agy logs `CLI settings initialized: permissions=...`).

## agy: upstream issues flakelab works around

Each workaround carries a comment `agy-workaround <issue>` at the line that
implements it, with what to restore: `grep -rn agy-workaround`. Issues of
google-antigravity/antigravity-cli, read 2026-12-12 on agy 1.5.30:

- **#2191** (open): an MCP server's dialog request is cancelled at once. agy
  asks with its own dialog (`nix/home/default.nix`, `lib/questions.py`).
- **#2001, #2464** (open; #2464 accepted as a feature request): no hook runs
  while an approval prompt or a question waits. `agy.remoteControl` turns on
  Remote Control in every lane (`lib/agy_lane.py`).
- **#2337** (open): `agy --remote-control -i PROMPT` turns Remote Control on
  and drops the prompt; on 1.5.30 in every order of the two flags. A lane
  starts with the flag and gets its brief as its first message
  (`lib/agy_lane.py` `tmux_brief`). Where no brief can be sent (`--here`, a
  prompt among the words after `--`) the prompt wins, the lane starts
  without Remote Control and the start says so (`lib/agy_lane.py`
  `REMOTE_FLAG`).
- **#1792** (open, reported for 1.5.15 to 1.5.20, not checked here): on the
  Remote Control page, a conversation opened from the sidebar of another
  lane's instance is loaded into that lane's process, with its folder,
  sandbox and MCP servers. Answer a lane through its own instance.
- **#1753** (open): the terminal sandbox does not mount its own loader on
  NixOS. `read_file(/nix)` and `read_file(/run/current-system)` stand in
  (`nix/home/tooling.nix`).
- **#2488** (open): the terminal question dialog is reported to hang with
  Remote Control on. Not reproduced on 1.5.30 with no device connected.
- **#2395, #2457** (open): agy's own question dialog hangs when a wildcard
  `PreToolUse` hook returns `{"decision":"ask"}` (1.5.27–1.6.0), and through
  `agy acp` on 1.5.30; bare `toolPermission = always-proceed` without such a
  hook does not trigger the hang (verified on 1.6.0). flakelab writes no
  wildcard `PreToolUse` ask hook and does not set `always-proceed`.

## Herdr left on a box that skipped its last release

A box that switches straight from Herdr to a version without it keeps two things
the last Herdr release's update removed:

- The Windows app copy. Delete what its record lists, then the record:

  ```sh
  rec=~/.local/state/flakelab/herdr-windows.json
  jq -r '.files | keys[]' "$rec" | while IFS= read -r f; do rm -f -- "$f"; done
  jq -r '.directories[]' "$rec" | sort -r | while IFS= read -r d; do rmdir -- "$d" 2>/dev/null; done
  rm -- "$rec"
  ```

  The app's own settings under `%USERPROFILE%\.config\herdr-app` stay.

- A running Herdr core. A tmux server started from a Herdr terminal runs in its
  `hc-hold-*` unit (`systemd-cgls --user-unit 'hc-hold-*'`): end or move those
  sessions first, then `systemctl --user stop 'hc-*'`.

## Known limitations

Not bugs — things the flake does not do yet:

- Sudoers narrowing has no Nix counterpart yet; the provisioned user keeps
  wheel-wide sudo.
- `core.fileMode=false` is not set on a flake clone living on `/mnt/c`.
- This repo's own pre-commit hooks are installed only by `make install-hooks`:
  `activate-hooks` scans `~/git` and never reaches a checkout on the Windows
  mount, so gitleaks does not gate commits here automatically.
- `proxmox-vm`: wheel-wide sudo as on `wsl` — the sudoers-narrowing limitation
  above applies here too. `vzdump` fs-freeze is refused on purpose (the
  qemu-guest-agent unit drops that capability), so a Proxmox backup of this
  target is crash-consistent, not application-consistent.

## Upgrading a box provisioned before the `wslnix` → `flakelab` rename

The rename moved three on-disk names, and none of them migrate automatically.
Each is quiet when it is wrong, so a stale one looks like a healthy box.

- **State directory** — `~/.local/state/wslnix/` became
  `~/.local/state/flakelab/` (`nix/home/default.nix` `stateDir`, read by
  `nix/home/health.nix` and the doctor). Activation `mkdir -p`s the new path,
  so a `skip-healthcheck` marker or an `activation-failures` or
  `activation-deferred` log left in the old one is silently ignored rather than
  reported. Move the directory by hand, or re-`touch` the marker under the new
  path.
- **Distro registration** — a distro registered as `wslnix` (or `NixOS` on the
  oldest generation) keeps that name. A default `provision` re-run would
  import a SECOND distro rather than update it, so pass `-DistroName` with the
  name `wsl -l -v` reports.
- **Option namespace** — `options.wslnix.*` became `options.flakelab.*`. This
  bites only an overlay that sets values through the namespace directly
  (`modules = [ { wslnix.username = …; } ]`); an overlay going through
  `lib.mkSystem` with unprefixed `userData` keys is unaffected.
