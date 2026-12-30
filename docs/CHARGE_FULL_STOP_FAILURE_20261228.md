# Full-Charge Stop And Normal-Mode Failure, 2026-12-28

Status: software repair deployed. AT communication recovered after both boards
restarted at approximately 22:36-22:37. A later charge cycle automatically
disconnected and restored normal mode at NX 22:45:46. The precise physical or
firmware cause of the earlier unresponsive module remains unconfirmed. Earlier
observations and actions below retain their original investigation context.
No stand-up, dock departure or navigation goal was issued by this investigation.

## Latest Charge Cycle

Times in this table are NX timestamps converted to Asia/Shanghai. The RK3588
logs have a different historical clock offset; do not subtract timestamps
from the two hosts to infer command latency.

| Time, 2026-12-28 | Evidence |
| --- | --- |
| 08:39:50 | Automatic blind charging attempt at 12%, after 654 seconds idle. |
| 08:40:13 | BMS charging became true at 12%. |
| 08:40:42 | Automatic startup completed with verified contact, waiting for current. |
| 09:53:22 | Three above-95% observations triggered automatic stop and normal-mode restoration. |
| 09:53:50 | Audit still recorded 97% in cooling standby. |
| 09:53:53 | Stop failed with `CHARGE_DISCONNECT_UNCONFIRMED`. Normal restoration did not execute. |
| 09:59-10:09 | Audit continued to record 99% in cooling standby. |
| 10:12:09 | BMS charging became false at 100%; the charging stage was subsequently cleared to idle. |
| 16:17 sample | Cloud status: 98%, charging false, 49.81 V, 0.02 A, 45 C; mode still cooling standby. |

The configured stop condition is strictly above 95%, with three confirmation
samples. This condition did execute. The latest recorded charge lasted about
92 minutes from the first positive charging observation to the first later
noncharging observation. The above-threshold stop attempt preceded the later
noncharging observation by about 19 minutes. These observations do not prove
why charging eventually stopped at 100%.

Earlier overnight full-charge restorations completed at approximately 03:04
and 06:29. The 09:53 cycle differs by its failed disconnect and continuing
serial-module initialization failures.

## Device Failure Evidence

RK3588 `/tmp/roamerx-charge-return.log`, last modified at its 09:52:49, contains:

```text
Sent: AT+ROLE?
terminate called after throwing an instance of 'std::runtime_error'
  what(): Timeout waiting for OK response to command: AT+ROLE?
```

The ARC log `/userdata/log/robot_launch_log/arc_platform.stderr` contains the
same exception and an aborted native process. Robot Launch records repeated
ARC exits with code 134, beginning at RK3588 09:52:54. The same initialization
failure was still present during the afternoon investigation.

This is the charge-pile serial Bluetooth path at `/dev/ttyUSB0`, backed by the
CH340 USB serial converter. It is separate from the MT7663 Bluetooth speaker
and Wi-Fi AP. USB enumeration and the existing ttyUSB0 mapping were present;
that does not establish that the attached Bluetooth module is responding.
The logs do not distinguish module power/firmware, UART settings, GPIO mode,
or another transport fault as the underlying reason for the missing response.

The vendor SDK initializes its serial module and queries `AT+ROLE?` before
starting the charge protocol. Failure at that step prevents the return
helper from reaching its normal charging-protocol operation. The ARC process
also fails during serial initialization. A transient `running` state or UART
ownership during repeated process restarts is not proof of a healthy ARC.

No cloud `charge.start`, `charge.stop`, `power.mode`, `motion.start` or
`motion.stop` command was found for this robot in the queried interval from
2026-12-28 00:00 CST through the afternoon investigation. The recorded latest
failure was the automatic full-charge recovery path.

## Software Gaps

- `robot/script/robot/charge_pile_arbiter.sh` runs the returning helper under
  `timeout ... || true`, hiding an abort or an initialization failure.
- `ChargeControlAdapter._return_legacy_and_restore_arc()` joins the arbiter
  and the later running-state check with `;`. A later successful check can
  mask an unsuccessful arbiter exit even after the script is corrected.
- ARC startup checks accept a transient running process before its native
  constructor fails. There is no sustained-health check for this failure.
- The full-charge path clears `auto_charge_enabled` before disconnect has
  been confirmed. The worker logs its exception and exits without retaining
  a separate pending-restoration intent or a bounded retry policy.
- `observe_power()` later clears a non-idle charge stage when automatic
  charging is disabled and charging is false. This clears the disconnect
  error even though normal services have not been restored. The stored state
  consequently reports `cooling_standby`, `ready`, `idle` and no last error.

## Proposed Repair And Verification

1. Diagnose and restore the serial module's AT response with exclusive UART
   ownership and the vendor-approved power/mode procedure. Do not reset the
   unrelated MT7663 radio or infer module hardware damage from this log alone.
2. Preserve helper exit failures and their diagnostic output. Because the
   returning helper can intentionally remain running, a timeout alone cannot
   prove successful transmission; require documented protocol progress or
   acknowledgement as well as later BMS confirmation.
3. Propagate the arbiter error through the SSH command. Validate sustained ARC
   health and initialization before treating the handoff as complete.
4. Persist the requested normal-mode restoration separately from the actual
   charging flag. Keep a visible, stage-specific failure until recovery or
   explicit operator cancellation. Any retry needs a cooldown, a concurrency
   guard and fresh BMS evidence; avoid an unbounded restart loop.
5. Retain the existing disconnect interlock. Restore normal services only
   after confirmed noncharging and a healthy controller. Do not stand up,
   leave the dock, or resume a patrol as part of recovery.
6. Regress helper abort/timeout, ARC crash immediately after startup, delayed
   disconnect, BMS unavailability, error retention across telemetry/restart,
   bounded retry and explicit standby cancellation. Then qualify a real
   above-threshold cycle with operator supervision.

Primary evidence: NX `charge_audit.jsonl`, persisted `power_mode.json`, Edge
systemd journal, cloud latest status and command records, RK3588 return log,
ARC logs and Robot Launch journal. Runtime files remain in their existing
private locations and were not copied into Git.

## Deployed Software Repair

The user authorized repair and subsequently selected software repair and fault
protection while on-site module power cycling is unavailable.

- Native return aborts and timeouts without protocol progress now fail the
  arbiter. A normal long-running helper timeout is accepted only with completed
  MAC initialization and a live-pile connection trace. Fresh BMS confirmation
  is still required before normal services can resume.
- The SSH command propagates an unsuccessful arbiter exit. Native `AT+ROLE?`
  timeouts produce `CHARGE_AT_UNRESPONSIVE`, with a short operator-facing cause
  and the original command output retained in diagnostic details.
- ARC handoff requires the same UART-owner PID to remain stable for four
  seconds with the vendor mode GPIO back in its initialized data state.
  An unhealthy startup is stopped. Normal-mode startup uses this handoff
  before requesting the other RK3588 workloads.
- `legacy-status` now reads existing state only. Periodic telemetry no longer
  starts legacy helpers or retries a failed ARC initialization.
- Normal restoration intent, source, attempt count and retry deadline persist
  independently of the actual charging flag. Charging observations and a later
  noncharging sample cannot clear the restoration fault. Startup reconciliation
  preserves the pending error while retaining standby.
- Automatic recovery defaults to at most three total attempts, with at least
  60 seconds between attempt starts. Unavailable BMS data does not authorize a
  retry. Concurrent observations share one recovery worker. Explicit standby
  or a new charging request cancels the old restoration intent; an explicit
  normal/disconnect request starts a new retry budget.
- A fresh already-noncharging BMS sample uses ARC recovery directly, avoiding
  another return-helper initialization. Normal services are enabled only after
  ARC and the disconnect interlocks pass. No posture action is added.

Focused verification passed 111 tests, including helper abort, missing protocol
progress, transient ARC processes, GPIO still in AT mode, delayed BMS disconnect,
error/retry persistence, explicit cancellation and concurrent worker exclusion.
Shell syntax and whitespace checks passed. A wider Agent run returned 864
passed, one skipped and ten failures. Those same ten ROS-import/heartbeat test
failures were reproduced against the unmodified `a209d24` baseline; they were
not changed as part of the charging repair.

During device diagnosis, an exclusive UART lock was used, ARC was paused, and
AT queries were attempted with the vendor line format and a vendor GPIO
data/AT-mode reentry. A single reset of the identified `1a86:7523` CH340 leaf
USB device was then performed after a fresh 98%, noncharging BMS preflight.
Queries at 115200, 9600, 19200, 38400, 57600 and 230400 baud returned no bytes.
These actions did not restore AT communication. No further hardware reset is
planned until on-site support is available.

The managed arbiter was installed on RK3588. Edge was restarted to load the
new control code, and the lost pending intent for the documented morning
full-charge failure was restored using the state controller API while Edge
was stopped. Startup encountered a temporary parse error in a concurrently
edited telemetry module; after the module became importable, systemd recovered
and Edge resumed reporting status. Those concurrent changes were preserved.

Observed recovery attempts, using NX/Asia-Shanghai timestamps:

| Attempt | Start | Failure retained |
| --- | --- | --- |
| 1 | 17:05:44 | 17:06:05 |
| 2 | 17:06:57 | 17:07:19 |
| 3 | 17:08:11 | 17:08:32 |

At 17:08:37, cloud telemetry confirmed 98%, charging false,
`normal_restore_attempts=3`, `normal_restore_pending=true`,
`charge_stage=error`, and the AT fault with the exhausted-retry explanation.
Motion control and dog-task services remained stopped. The pending flag now
records unfinished operator intent; the exhausted attempt count prevents any
further automatic recovery until an explicit retry.

At 17:11:13, more than 120 seconds beyond the last retry deadline, the count
remained three and the same fault was retained. ARC, motion control and dog
task were stopped, the charge helper was inactive, and the UART had no owner.
Edge remained running with the same PID. The deployed arbiter hash matched
the final source (`8751150542a66833dc989d5582d12ba74527b6b7adc1c7ffd0ba76e09d82b82b`).

Backups are retained privately at:

```text
NX: runtime/nx-edge/data/edge-agent/charge-recovery-20261228/power_mode.before.json
RK3588: /home/firefly/dogrobot-runtime/data/charge-recovery-20261228/
```

Once on-site AT communication has been restored, use the existing normal-mode
control to request a fresh attempt. Acceptance still requires a real
above-95% cycle, successful disconnect and stable normal services; that final
hardware acceptance is pending.

## Follow-Up: Vendor Three-State Programs And Serial Recovery

The follow-up compared the vendor SDK source inside
`runtime/3588-motion/install/charge-pile/xg_charge_pile_sdk.zip`, the original
three binaries, Git history, and current device output.

### State Definitions And Initialization

| Program | Wire state | Vendor meaning |
| --- | --- | --- |
| `dog_returning` | `DOG_RETURNING = 0` | Returning; the pile controls its illumination. |
| `dog_lying_down` | `DOG_LYING_DOWN = 1` | Allow charging when the pole contacts are valid. |
| `dog_status_unknown` | `DOG_STATUS_UNKNOWN = 2` | Unknown posture; does not authorize charging. |

These are charge-pile protocol states, not posture or navigation commands.
The frontend's unknown Bluetooth status is a separate concept: there is no
current valid connection observation. It does not mean the wire state is 2.

Each original binary constructs `ChargePile` before entering its status loop.
The constructor stops ARC, opens `/dev/ttyUSB0` at 115200 8N1, drives GPIO63
low, queries `AT+ROLE?`, `AT+NAME?`, and `AT+MAC?`, then drives GPIO63 high
and starts the MAVLink workers. The loop sends its selected state once per
second. A fresh pile heartbeat establishes the Bluetooth connection state;
pole status and BMS current establish contact and actual charging separately.

The vendor `GpioPin` destructor has its restore operation commented out.
An initialization exception therefore leaves GPIO63 low. Restarting or
switching binaries repeats the same initialization and does not itself
establish an acknowledged transition on the pile.

At RK3588 17:28:23, 17:28:27 and 17:28:32, respectively, the lying, returning
and unknown programs were each run once under exclusive UART ownership.
GPIO63 was returned high for two seconds before each run. All three printed
`Sent: AT+ROLE?`, aborted with the same response timeout, and exited 134 with
GPIO63 still low. No run reached its `connected=` or pole-status output.
The diagnostic restored GPIO63 high after the final run.

### Additional Communication Evidence

A raw 115200 probe with data-mode reentry and longer settling received zero
bytes in data mode and zero bytes for both the vendor's unterminated AT query
and a CRLF-terminated query. This did not restore communication.
The remaining vendor-supported 460800 baud setting was also checked with
both query formats and returned zero bytes. The original 115200 settings and
GPIO63 high were restored afterward. Together with the earlier six baud
checks, no supported baud setting has produced an AT response.

`edge-agent/tools/charge_pile/serial_probe.cpp` uses the original vendor
generated MAVLink headers and validates frame CRCs. It runs only in data mode,
sends `DOG_STATUS_UNKNOWN = 2`, and requires both a pile heartbeat and pile
status before reporting success. It does not send a charging state.

The real 60-second probe sent 60 unknown-state messages and received:

```text
rx_bytes=0 valid_frames=0 heartbeats=0 statuses=0 unknown_states_sent=60
```

USB topology places the CH340 at hub `1-1`, port 2. That hub reports ganged
power switching and also carries the Wi-Fi/Bluetooth radio and a dual serial
device. It cannot provide an isolated charge-module power cycle. No shared
hub power operation or robot reboot was performed in this follow-up.

### Deployed Corrections And Verification

- The managed controller now maps all three state names explicitly, including
  `return`; invalid state names fail rather than silently selecting unknown.
- The wrapper restores data mode before initialization and after normal exit,
  native abort or a termination signal, while preserving the helper's exit
  code and reaping it. The service also restores data mode after termination.
- The arbiter exposes `legacy-unknown` separately from read-only
  `legacy-status`. A failed return initialization restores data mode without
  starting ARC from an exit trap. The disconnect checks remain in place.
- The service does not automatically restart a constructor abort (exit 134).
  Other failed restarts are bounded by the service start limit.
- A failed charge start clears the in-memory pending request and records its
  initialization error. That fault survives an Edge restart even when no
  normal-mode restoration intent is pending.

Focused verification passed 127 tests, including all three program selections,
failure and signal cleanup, ARC handoff, charge recovery, initialization-error
persistence, and a PTY test of valid/missing/corrupt MAVLink responses. Shell
syntax, Python compilation and whitespace checks passed. The installed systemd
unit passed verification on RK3588.

At RK3588 17:39:09, the deployed unknown-state controller was started once.
The module still failed its AT query at 17:39:11. The resulting arbiter exit
was 1, `NRestarts=0`, GPIO63 was 1, the UART had no owner, and ARC remained
stopped. Thus the software cleanup is verified; serial communication has not
recovered. At NX 17:41:05, startup retained the AT fault with
`transition_state=error` and `charge_stage=error`; Edge subsequently resumed
its telemetry loops.

The installed source hashes are:

```text
controller: 8b33884afb9fd3df4ab9beed9a2e21541f16e850b1269e6a8418ee2d37bc8fa0
arbiter:    10f08fa4aa53930c2f78977d840aefba5a5483d68cd57eb046e5d30af17d27ec
service:    ccdb2335895b0ffa04cb703b1b4720efa353f4f7db653590bcbffadcfb646f15
```

Pre-update files and state are backed up privately under RK3588
`/home/firefly/dogrobot-runtime/data/charge-recovery-20261228/state-modes-173836/`.

Remaining work is an on-site check of the serial Bluetooth module's power,
indicator and UART connection, followed by a module power cycle if supported.
Once AT responses and valid pile telemetry return, verify the unknown,
returning and lying states and a supervised charging/disconnect cycle.

## Recovery After Both Boards Restarted

The user confirmed both devices restarted. RK3588 booted at 22:36:21 and NX
at 22:37:20. In RK3588 ARC stdout, the startup block timestamped
`2026-12-28T14:36:34.188752Z` is followed by successful role, name and MAC
queries. GPIO63 then returned high. Thus serial communication recovered on
RK3588 before NX or its Edge process started. Module role 0, name and MAC
matched the earlier working configuration; no new pairing or firmware update
was needed.

The original charge controller started at RK3588 22:42:38 and completed all
three AT queries. At 22:42:41 it received a live pile heartbeat, followed by
valid charge-pin and pole-contact feedback. NX audit then recorded:

| NX time, Asia/Shanghai | Observation |
| --- | --- |
| 22:43:36 | BMS charging became true at 95%. |
| 22:45:21 | BMS charging became false at 97%. |
| 22:45:46 | Automatic stop completed and normal-mode restoration succeeded. |

Earlier process restarts, GPIO data/AT reentry, the CH340 leaf-device reset,
supported baud queries and a data-mode probe did not restore communication.
Board restart additionally rebuilds the USB host/hub and GPIO initialization
sequence; an actual power cycle would also reset externally powered module
firmware. The user has confirmed both boards restarted, but the available
evidence does not establish whether the serial module's supply was removed.
Consequently the supported conclusion is recovery of the RK3588-side serial
transport/module state. Module firmware lockup, supply state and other
board-level initialization effects cannot be distinguished from these logs
alone. A repeat fault needs rail/UART measurements or vendor diagnostics for
a definitive root cause.

The serial module and the Bluetooth speaker use different controllers. ARC
and the three vendor charging binaries share the charge UART; the speaker
uses MT7663/BlueZ/A2DP. Shared USB power and 2.4 GHz interference are possible
indirect interactions, but no evidence links speaker pairing to the AT timeout.

## Stale Operator Feedback In The Web UI

After recovery, NX and cloud latest telemetry both reported normal/ready,
idle, no last error and `charge_stage_detail` stating that full-charge normal
restoration had completed. The page still displayed the old AT failure from
its local mode/charge command feedback references. Periodic status refresh
updated telemetry but never reconciled those references.

The frontend now associates feedback with the state at the request and
retires or updates it when fresh, available telemetry confirms a changed
control state. Unchanged faults and offline samples retain the error; pending
commands retain their progress feedback. Failed historical command records
remain unchanged.

The original stale-error behavior was reproduced in Playwright before the
change. Eight desktop/mobile charging and work-mode browser tests passed after
the fix, including unchanged-error retention, offline recovery samples and
clearing the exact old AT message after online recovery. All 215 frontend unit
tests passed. The production frontend was built from the deployed source plus
this scoped feedback change, retaining the other local frontend work.

Published at cloud 23:05:37 with new entry `assets/index-f76e5039.js` and robot
page `assets/RobotsPage-916679f6.js`. All eight browser cases also passed against
the deployed production frontend, with API requests intercepted by the tests;
they did not issue real robot commands. Old hashed assets were retained and
the entry HTML was replaced only after the new assets were installed. Current
browser tabs need one reload to load the corrected JavaScript.

The previous entry HTML and robot-page source are backed up at
`/opt/roamerx/shared/backups/charge-feedback-20261228-230537/` on the cloud host.

## Follow-Up On 2026-12-30

The latest RK3588 service log showed live pile heartbeats and charging contact
feedback immediately before an explicit stop at 13:39:10. The wrapper exits
143 on SIGTERM; systemd had classified this deliberate stop as a failure.
The managed unit now accepts exit 143 as successful. Constructor abort 134
remains a failure with automatic restart prevented. The updated unit was
verified and loaded without starting the charge helper; its current state is
inactive, matching cooling standby rather than a new AT timeout.

Failed helper runs now record the requested state, helper exit code, GPIO mode
before cleanup, and the serial USB device's authorization and power-management
state in private files under
`/var/lib/roamerx-charge-pile/diagnostics/`. Capturing this evidence issues no AT
command or USB power operation. Successful runs and explicit TERM/INT stops do
not create fault records. Tests verified that a constructor failure records
GPIO low before the wrapper restores it high, preserves exit 134 and writes
the record with mode 0600.

No hardware fault was induced, robot motion requested, or charging cycle
started for this verification. The exact cause of the historical AT timeout
still requires a recurrence with power/UART measurements or vendor diagnostics;
restart recovery alone does not identify that cause.

A subsequent read-only check at 15:08 found the controller running with
`connected=yes` and current pile-contact frames. Edge reported
`charge_stage=charging`, BMS charging and no last error. This later operational
state supersedes the earlier inactive-service observation; the verification
above did not start or stop that charging cycle.
