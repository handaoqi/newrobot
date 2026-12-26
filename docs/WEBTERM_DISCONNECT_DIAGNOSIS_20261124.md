# Webterm Disconnect Diagnosis, 2026-11-24

## Historical Evidence

The operator reported an idle disconnect around 02:00 China time. NX SSH
logs and cloud `SshSession` records identify two webterm transports ending:

| SSH login | SSH close | Cloud observation |
| --- | --- | --- |
| 01:30:37 | 02:22:53 | 02:22:58 |
| 01:05:32 | 02:39:25 | 02:39:26 |

The first was followed by a password-authenticated reconnect at 02:22:57.
No matching nginx restart, reverse-tunnel restart or websocket upstream-timeout
record was found in the corresponding window. The reverse-tunnel SSH process
has remained running since the previous evening. A recorded 19:20-19:21
reverse-tunnel outage was on the previous day and is not evidence for the
02:00 incident.

The cloud webterm process (PID 1997041) started on 2026-11-23 at 16:23, but
the updated handler and management-command files were written at 01:09 on
2026-11-24. The old cached startup code specifies `ping_interval=20` without
`ping_timeout`; websockets 12 defaults the latter to 20 seconds. The on-disk
120-second setting and lifecycle logging were therefore not activated by
merely uploading those files. The old heartbeat handler also did not send
the acknowledgement present in the newer source.

Nginx's actual installed timeout was still 3600 seconds. This is an idle
read/write timeout, not a fixed one-hour connection lifetime: ongoing protocol
pings reset it. There is no evidence that nginx's timeout caused either
historical disconnect.

The old worker did not record websocket close codes or ping/pong failures.
The retained evidence cannot distinguish a browser/device sleep, a transient
network break, and a pong deadline for the historical incident. A definite
network-layer attribution would exceed the evidence.

## Confirmed Session-Loss Mechanism

The handler closes its SSH PTY whenever the websocket ends. A reconnect
creates a new SSH shell. The frontend additionally gives up after three failed
connection attempts. These mechanisms explain lost shell state and failure
to recover from a longer interruption, independently of its trigger.

## Repair And Validation

New terminals attach to a per-session remote tmux server. The server name is
derived with a keyed digest of the platform login token, robot and validated
UUID; another login or robot cannot select that shell using the UUID alone.
The browser retains the UUID in session storage. Reconnect and reload resume
the shell. Explicit shell exit ends it; password-based SSH still requires
authentication after a lost transport. Reconnect uses an exponential backoff
capped at 30 seconds without a fixed retry count, and handles browser online
events and SSH transport exit 255. Authentication/configuration errors stop
automatic retries. Browser timer suspension is not itself treated as a
reason to close an otherwise healthy websocket.

The active recovery listener uses protocol ping interval 20 seconds, pong
timeout 120 seconds, and a 24-hour nginx idle timeout. Closure logs include
the websocket close handshake, SSH exit/signal, application-heartbeat age,
last browser visibility and ping latency, without credentials or terminal
content.

Backend transport tests include a real tmux shell preserving variables and
working directory across disconnect/reconnect. All 18 backend tests passed;
the 26-test browser suite and the final four reconnect checks passed. The
production frontend build succeeded.

Deployment uses a parallel `roamerx-webterm@8767.service` listener and graceful
nginx reload. The old worker PID and all three existing 8766 connections were
verified unchanged, preserving current users' plain-SSH sessions. New terminal
connections use the recovery behavior; already-running plain-SSH shells
cannot be retroactively migrated by a page refresh.
