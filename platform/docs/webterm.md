# SSH Web Terminal

The remote AI development toolbar opens `/webterm/<robot-id>` in a new tab.
The page uses the existing platform token and an xterm.js terminal. The cloud
service starts OpenSSH in a real PTY, including its normal password prompt;
the platform does not store SSH passwords. Closing or disconnecting a tab
terminates that tab's SSH process.

SSH targets are configured on the cloud host by robot code, never by browser
parameters. The default target for `ZSL-1A-07` is equivalent to:

```bash
ssh -p 9000 dogrobot@127.0.0.1
```

For additional robots, set `WEBTERM_SSH_TARGETS` in `center.env`, for example:

```bash
WEBTERM_SSH_TARGETS='{"ZSL-1A-07":{"host":"127.0.0.1","port":9000,"username":"dogrobot"},"ANOTHER-ROBOT":{"host":"127.0.0.1","port":9001,"username":"dogrobot"}}'
```

Install backend requirements (including `websockets` and `ptyprocess`) and the
host's OpenSSH client. Install `deploy/systemd/roamerx-webterm.service`, then
include `deploy/nginx/roamerx-webterm.conf` inside the platform's HTTP and HTTPS
server blocks. The service must run on the cloud host that owns the reverse SSH
tunnel; `127.0.0.1:9000` inside an unrelated container is a different endpoint.
Build and publish the frontend, validate nginx, and enable the service:

```bash
systemctl daemon-reload
systemctl enable --now roamerx-webterm
nginx -t && systemctl reload nginx
```

The existing systemd cloud deployment can be updated from the development
checkout with `scripts/deploy_cloud_webterm.sh`. It backs up the replaced files
and nginx configurations, installs the terminal service, and publishes the
frontend. It uses the same `ROAMERX_CLOUD_HOST` and `ROAMERX_CLOUD_ROOT` overrides
as `deploy_cloud_platform.sh`.

For local development, run `python manage.py run_webterm` alongside Django and
Vite. Vite proxies `/webterm-ws/` to port 8766. Run a local SSH tunnel or override
`WEBTERM_SSH_TARGETS` to test SSH on the development host.

## SSH sessions and seven-day command history

The header counts authenticated SSH login sessions on the selected robot,
including ordinary SSH and VS Code connections. Subshells do not increase the
count; connections used only for port forwarding are excluded. The session list
and details show the original source IP and client application separately from
the SSH peer visible to the robot. Unknown sources and applications are shown as
unknown. Session details and executed
interactive Bash commands are available for seven days.

Install the collector on each NX from the source checkout:

```bash
sudo bash /home/dogrobot/deploy/nx-edge/install-ssh-activity.sh
systemctl status roamerx-ssh-activity.service
```

The installer copies root-owned collector and hook files into
`/usr/local/lib/roamerx`, backs up `/etc/bash.bashrc` before adding the hook,
and enables the collector. Its SQLite journal lives in
`runtime/nx-edge/data/ssh-activity/`; its local socket lives in
`/run/roamerx-ssh-activity/`. Socket access to snapshots and acknowledgments is
restricted by peer UID to root and `dogrobot`. All local users can report their
own commands; the collector derives the login session from the peer process's
logind cgroup. The Edge Agent continues to run as its existing user.

Deploy the updated Edge code using the normal Edge release procedure. Restart
it only when local tasks permit. Deploy the updated platform backend and
frontend, apply migrations through `0094_ssh_session_source`, and restart the API, device
worker and patrol scheduler. The webterm cloud deployment script includes
these files, migrations and restarts. For Docker, use the normal platform
image build and migration procedure. No change to the robot's SSH daemon is
required. Existing SSH sessions become visible immediately; command collection
starts in newly opened interactive Bash shells after installation.

Activity travels over `robots/<robot-code>/events/ssh` with QoS 1. The cloud
returns `ssh.activity.ack` on `robots/<robot-code>/sync/state` after committing
the batch. MQTT ACLs must allow the platform to read the former and write the
latter, and each device to write/read its own corresponding topics. The
repository ACL includes these permissions. The collector retains unacknowledged
events across service and Edge restarts and expires them after seven days.

The Bash hook records commands at execution, including builtins, independent
of history settings. It preserves existing prompt and DEBUG handlers. It does
not record SSH authentication input, passwords entered into programs, terminal
output, script internals, or commands in unsupported shells. It records command
text as supplied to Bash, which may include secrets placed directly in command
arguments. Hooks can be changed or disabled by the login user; this is an
operations view rather than tamper-resistant security auditing. Shells and
detached VS Code processes outside an active SSH logind session cannot be
attributed and are not recorded. No earlier command history is reconstructed.

The page polls every five seconds and marks collection stale when no newer
observation has been received for 15 seconds, using the cloud receive clock.
Device timestamps determine ordering and durations independently of clock
offset between the robot and cloud. Missing or failed collection shows an unknown count. The existing
patrol scheduler runs hourly seven-day cleanup, which can also be invoked with:

```bash
python manage.py prune_ssh_activity
```

Authenticated read APIs:

- `GET /api/development/robots/<id>/terminal/sessions/?view=online&page=1`
- `GET /api/development/robots/<id>/terminal/sessions/?view=history&page=1`
- `GET /api/development/robots/<id>/terminal/sessions/<uuid>/commands/?page=1`

Lists use 50-item pages. History includes current and ended sessions; commands
are ordered newest first. Session responses contain collection status,
observation and server times, and an online count that is null when unavailable.

## Original source tracking

The cloud gateway keeps the existing SSH entry on `127.0.0.1:9000`. Its upstream
is a reverse tunnel on `127.0.0.1:19000`, forwarded to the NX receiver on
`127.0.0.1:19022`; the receiver strips a PROXY protocol v2 source header and
connects to the existing SSH daemon on port 22. An experimental TLV (`0xE0`)
carries JSON with `source_kind` and `client_program`. SSH authentication,
encrypted payloads, and password prompts are unchanged. Both relays are
installed root-owned and the source receiver binds only to loopback.

Ordinary entry connections retain their peer address. For cloud SSH gateways,
`-L`, `-W`/ProxyJump, and commands launched in a cloud SSH shell, the gateway
matches the exact loopback TCP connection to its process and walks its SSH
ancestry to the outer transport. This uses the cloud's existing port 22 SSH
service. Detached processes or connections with no attributable SSH ancestor
remain unknown rather than being matched by username or timestamp.

Webterm uses a local Unix socket restricted by filesystem permissions and peer
UID. Nginx overwrites `X-Real-IP` and `X-Real-Port`; the WebSocket service trusts
these headers only from loopback and passes the address to its local SSH proxy.
Webterm is explicitly labeled `webterm`. The collector associates each login
with its SSH leader's accepted TCP socket, with `SSH_CONNECTION` as a fallback.
This also works on NX kernels without `/proc/<pid>/task/<pid>/children`.
Explicit SSH identification banners or available `TERM_PROGRAM` values identify
applications such as MobaXterm and VS Code. Generic OpenSSH/PuTTY banners do not
identify a particular terminal application and remain unknown. Clients need no
additional configuration.

Source fields are `source_ip`, `source_port`, `client_program`, and `source_kind`
(`direct`, `jump`, `webterm`, or `unknown`); existing `client_ip/client_port`
continue to describe the robot's immediate SSH peer. Old records keep unknown
sources. Source metadata is retained with the existing seven-day session
history, including after collector restarts and disconnects. This remains an
operations view, not tamper-resistant auditing. The original source is the
client exit address visible to the managed entry, not a private address behind
NAT or an address before an unmanaged third-party jump host.

### Deployment and rollback

Deploy cloud code first with `scripts/deploy_cloud_webterm.sh`; this stages the
gateway without taking port 9000 away from the active old reverse tunnel. On
NX, run the collector installer above to install/start the source receiver.
The updated `/home/dogrobot/bin/revtunnel.sh` and `net_guard.sh` select the new
forward only when `/etc/roamerx/ssh-source-enabled` exists.

Switch using a detached unit so the operation survives its own SSH connection
being interrupted:

```bash
sudo systemd-run --unit=roamerx-ssh-source-switch --collect /bin/bash /home/dogrobot/deploy/nx-edge/switch-ssh-source.sh activate
sudo journalctl -u roamerx-ssh-source-switch -f
```

The switch verifies the receiver and cloud unit, enables the marker, restarts
the tunnel supervisor in a detached `roamerx-revtunnel` unit, waits for port 19000, starts the cloud gateway, then
enables Webterm's source proxy and restarts Webterm. Existing tunnel logins will
disconnect and must reconnect. It leaves the public firewall and bind address
unchanged. The cloud service can be configured in `center.env` with
`ROAMERX_SSH_SOURCE_HOST` (default `127.0.0.1`) and
`ROAMERX_SSH_SOURCE_ROUTES` (default `{"9000":19000}`). Additional robots need
corresponding internal reverse tunnel and entry ports.

Rollback restores the old `9000 -> 22` route and removes Webterm's proxy setting:

```bash
sudo systemd-run --unit=roamerx-ssh-source-switch --collect /bin/bash /home/dogrobot/deploy/nx-edge/switch-ssh-source.sh rollback
```

For local development, `WEBTERM_SOURCE_PROXY` defaults to empty, so ordinary
direct SSH targets still work. To test source tracking, set it to the installed
`ssh_source.py` path, and optionally set `WEBTERM_SOURCE_SOCKET` to a test socket.

## Paste and input

The copy button tooltip describes Shift-selection and Shift-Ctrl-C for copying
selected plain text. The paste tooltip describes Shift-Ctrl-V for pasting plain
text. Ctrl-C sends the normal terminal interrupt, including with a selection.
Mouse selection and keyboard paste use xterm's native behavior; users can hold
Shift to select text when the remote application handles mouse events. There is
no persistent selection hint below the title.

Copy reads the active terminal or browser text selection inside the terminal.
Shift-Ctrl-C also works when the terminal's hidden input is not focused. The
copy button is enabled only with a selection. Pointer clicks on copy and paste
preserve terminal focus, so full-screen applications such as Codex CLI do not
receive toolbar-induced blur/focus reports. Selections in other dialogs keep
their normal clipboard behavior.

The selected text is retained if an application redraw clears xterm's visual
highlight. A new terminal click, keyboard input, paste,
or connection resets this saved selection.

Pointer movement during Shift-selection and while a terminal selection is
highlighted stays local to the browser. Releasing the mouse or Shift does not
forward mouse reports to the CLI or dismiss the highlight; normal terminal
mouse interaction resumes after a new click or keyboard input.

Keepalive messages receive a JSON acknowledgement and never enter the SSH PTY.
The transport sends protocol pings every 20 seconds and allows 120 seconds for
a pong. Connection lifecycle logs in `journalctl -u roamerx-webterm` include a
session ID, duration, WebSocket close details, and SSH exit or signal status;
they omit authentication tokens and terminal content.

Paste reads the browser clipboard and uses xterm's normal paste behavior,
including bracketed paste when requested by the remote application. Clipboard
access requires a secure context and browser permission. If it fails, the page
opens the input dialog for manual pasting.

The input dialog sends raw text without interpreting escape strings or adding
quotes. The optional return checkbox is off by default; when enabled, it adds
one carriage return unless the text already ends in a line break. Existing
newlines are sent unchanged and may submit commands. Cancel and disconnect
preserve the draft; disconnected terminals cannot send. Long input is split
at Unicode character boundaries to fit the terminal WebSocket's frame limit.

## Keep-alive

The header's keep-alive toggle (`保持连接`) is on by default and persists per browser.
While on, the page sends a lightweight heartbeat frame over the terminal WebSocket every
25 seconds and automatically reconnects if the connection drops unexpectedly, retrying a
few times with a short backoff. This keeps an idle session alive and recovers from brief
network blips or reverse-tunnel restarts instead of leaving a dead `已断开` screen. The
backend ignores heartbeat frames, so they never reach the remote shell. Turning the
toggle off stops the heartbeat and disables automatic reconnection; the manual
`断开连接` button always disconnects immediately. Authentication and configuration
errors are not retried automatically.

## Validation

```bash
cd /home/dogrobot/edge-agent
python3 -m pytest tests/test_ssh_activity.py tests/test_ssh_source.py
RUN_SSH_SOURCE_INTEGRATION=1 python3 -m pytest tests/test_ssh_source.py -q
cd /home/dogrobot/platform/backend
python3 manage.py test monitoring.test_ssh_activity monitoring.test_webterm
cd /home/dogrobot/platform/frontend
node --test tests/webtermInput.test.js
npx playwright test --config playwright.webterm.config.js
```

The optional integration test uses passwordless sudo to start an isolated sshd
on a temporary port with throwaway keys. It verifies an actual OpenSSH reverse
tunnel together with local forwarding, ProxyJump forwarding, and an interactive
cloud shell. It does not restart the system SSH daemon or the live reverse tunnel.
