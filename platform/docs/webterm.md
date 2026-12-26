# SSH Web Terminal

The remote AI development toolbar opens `/webterm/<robot-id>` in a new tab.
The page uses the existing platform token and an xterm.js terminal. The cloud
service starts OpenSSH in a real PTY, including its normal password prompt;
the platform does not store SSH passwords. Each terminal uses a dedicated
remote tmux server/session, bound to the platform login, robot and browser-tab
session ID. Closing or disconnecting a tab terminates its SSH transport but
leaves the remote shell and running command intact. Reconnection and page
reload attach to that same terminal. Run `exit` in the shell to end it.
The robot must have tmux installed. If SSH needs a password, transport recovery
still requires SSH authentication before the retained terminal can reattach.

Webterm hides tmux's status bar and enables mouse scrolling. Its outer xterm
screen stays in the normal buffer so the browser scrollbar can retain output;
tmux also retains 10,000 lines in newly created windows for mouse scrollback
across transport reconnects. Before attaching, Webterm replays retained tmux
history into the browser buffer so the right-hand scrollbar also works after
reconnect and page reload. Full-screen applications receive normal mouse
events and manage their own scrolling. Hold Shift for browser text selection
or browser-local wheel scrolling while an application handles the mouse.
While the browser is showing retained history, Webterm suppresses unpressed
mouse movement reports so agents using all-motion tracking cannot make xterm
jump back to the live screen merely by hovering over the terminal. Mouse
reporting resumes at the bottom; keyboard input retains its normal behavior.

For Codex output to accumulate as terminal history, start it with
`codex --no-alt-screen`. New output grows the native scrollbar up to the
10,000-line limit. The screen follows new output while at the bottom; scrolling
up keeps the historical view fixed until the user returns to the bottom.
The default alternate-screen mode can redraw existing rows without producing
scrollback, so it cannot guarantee a growing browser history. Changing modes
requires restarting the Codex UI; a browser refresh alone does not change a
running application's screen mode.
Webterm also disables tmux's `indn` terminal capability: xterm.js 5.5 discards
lines moved by the corresponding `CSI S` instruction instead of adding them
to scrollback. Tmux uses line feeds instead, allowing batched output to grow
the browser's scrollable range.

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
host's OpenSSH client, and tmux on each target robot. Install `deploy/systemd/roamerx-webterm@.service`, then
include `deploy/nginx/roamerx-webterm.conf` inside the platform's HTTP and HTTPS
server blocks. The service must run on the cloud host that owns the reverse SSH
tunnel; `127.0.0.1:9000` inside an unrelated container is a different endpoint.
Build and publish the frontend, validate nginx, and enable the service:

```bash
systemctl daemon-reload
systemctl enable --now roamerx-webterm@8770.service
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
session ID, duration, WebSocket close details, SSH exit/signal status, last
application-heartbeat age, browser visibility and protocol-ping latency;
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
25 seconds and automatically reconnects if the connection drops unexpectedly,
retrying with exponential backoff capped at 30 seconds without a fixed attempt
limit. The browser's online event also triggers recovery. This keeps an idle session alive and recovers from brief
network blips or reverse-tunnel restarts instead of leaving a dead `已断开` screen. The
backend acknowledges heartbeat frames without forwarding them to the shell. Turning the
toggle off stops the heartbeat and disables automatic reconnection; the manual
`断开连接` button always disconnects immediately. Authentication and configuration
errors are not retried automatically.

## Rolling Recovery Deployment

`deploy/systemd/roamerx-webterm@.service` can start a second listener without
stopping existing terminal transports. The 2026-11-24 recovery deployment introduced
`roamerx-webterm@8767.service` and routed new connections to port 8767.
The old `roamerx-webterm.service` remained on 8766 for its three
existing connections. Nginx was reloaded gracefully, with those connections
and the old service PID verified unchanged. Do not stop the old listener until
those users have finished their sessions. Existing plain-SSH shells cannot be
retroactively made persistent by updating the frontend.

Backups for that deployment are in
`/opt/roamerx/shared/backups/webterm-recovery-20261124-081221`. The frontend
deployment retains old hashed assets so existing pages can continue loading
their resources. Logs for new connections are available with
`journalctl -u roamerx-webterm@8769.service`.

The 2026-11-25 scrolling fix routes new connections to
`roamerx-webterm@8768.service`. Existing listeners and SSH transports are left
running; existing remote tmux servers receive status-bar and mouse option
updates without restarting their shells. Reloading the page reattaches the
same shell using the normal outer screen buffer. The 10,000-line tmux history
limit applies to new windows; tmux cannot resize an existing pane's history
buffer without recreating that pane. Previously discarded output cannot be
recovered. The deployment backup is
`/opt/roamerx/shared/backups/webterm-scroll-20261125-151903`.

The follow-up right-scrollbar fix uses `roamerx-webterm@8769.service`. It
replays retained tmux history before attaching, and the frontend keeps native
scrollbar dragging out of xterm's application mouse reporting. Dragging the
scrollbar does not send input to the remote application; redraws preserve the
browser's scroll position while reading history. Its backup is
`/opt/roamerx/shared/backups/webterm-scrollbar-20261125-153247`.

The 2026-12-12 update keeps history browsing stable with all-motion mouse
tracking and disables `indn` so batched scrolls add browser history. New
connections use `roamerx-webterm@8770.service`; the previous listener remains
running for existing connections. Refresh the terminal page to use the new
transport configuration. Codex still needs `--no-alt-screen` to accumulate
output rather than redraw an alternate screen.

The frontend was published through the independent
`/opt/roamerx/shared/webterm-static/webterm.html` entry, with content-hashed
assets in the existing frontend assets directory. The main platform entry was
preserved. The prior webterm entry, service module and nginx snippet are in
`/opt/roamerx/shared/backups/webterm-frontend-20261212-073951`.

The source build now produces `frontend/dist/webterm.html` alongside the main
platform entry. The nginx webterm snippet serves that independent entry for
`/webterm/<robot-id>`; Vite development and preview servers use the same routing.
Publish the entry together with its content-hashed assets before reloading
nginx. The terminal does not load the platform module catalog, so an unrelated
module configuration change cannot prevent an SSH terminal from opening.

The SSH activity collector counts transport logins, not retained tmux sessions.
After a shell outlives its original SSH login, the existing collector may be
unable to attribute subsequent commands to a new login; it does not silently
assign the detached shell's commands to another active transport.

## Validation

```bash
cd /home/dogrobot/edge-agent
python3 -m pytest tests/test_ssh_activity.py tests/test_ssh_source.py
RUN_SSH_SOURCE_INTEGRATION=1 python3 -m pytest tests/test_ssh_source.py -q
cd /home/dogrobot/platform/backend
python3 manage.py test monitoring.test_ssh_activity monitoring.test_webterm monitoring.test_webterm_scrollback
cd /home/dogrobot/platform/frontend
node --test tests/webtermInput.test.js
npx playwright test --config playwright.webterm.config.js
```

The optional integration test uses passwordless sudo to start an isolated sshd
on a temporary port with throwaway keys. It verifies an actual OpenSSH reverse
tunnel together with local forwarding, ProxyJump forwarding, and an interactive
cloud shell. It does not restart the system SSH daemon or the live reverse tunnel.
