# Work Modes And Low-Battery Alerts

The current charging/work-mode contract and deployment evidence are recorded
in [Independent Charging And Work Modes](CHARGING_WORK_MODE_INDEPENDENCE_20261230.md).
It supersedes the earlier standby-controller coupling described in deployment
history below.

## Operator Controls

The robot management work-mode indicator has a separate mode button. The
display name for `cooling_standby` is "省电待机"; the other mode is `normal`.
The existing charging button remains independent of that mode button.

- Entering standby terminates the current patrol and continuous-loop session,
  stops its recording, confirms motion has stopped, and applies standby services.
  Active mapping must be ended first.
- Manual charging disconnect and full-charge automatic stopping both confirm
  that BMS charging has stopped while retaining the selected work mode. Normal
  mode then restores ARC; standby retains Legacy / unknown monitoring. They
  do not stand up, leave the dock, or resume a previous patrol. Missing BMS
  confirmation or a failed controller handoff reports a disconnect error.
- Internal cancellation of a failed contact attempt retains the work mode through
  `stop(manual=False, restore_normal=False)`.
- Selecting normal work disconnects requested/active charging, confirms that
  charging stopped, then restores normal services. It does not stand up, leave
  the dock, or resume a previous patrol automatically.
- Confirmed charging enters standby. Automatic charging uses a strict battery
  threshold below 20%. Ready standby (`cooling_standby`, `transition_state=ready`)
  skips the task/navigation idle check because navigation is stopped in standby.
  Standby transitions and errors cannot use that bypass. Normal work retains
  the existing idle check.
- Automatic charging requires three distinct available BMS samples below 20%
  and current dock feedback. Normal mode accepts ARC `CONTACT=1` or
  `CHARGING=2` with zero error; standby uses legacy Bluetooth and all three
  pole/contact flags. Without confirmed contacts in normal mode, the existing
  600-second idle wait, optional blind attempt and 300-second contact timeout
  remain in effect. Standby waits for contact without requesting a posture
  change from stopped motion services. Idle time is accumulated above the battery threshold as
  well, so crossing below 20% does not start a new 600-second wait. Motion,
  an active task or a failed idle check resets that time. Ready standby uses
  the same accumulated timer without querying stopped navigation services.
  Manual disconnect pauses automatic charging for 300
  seconds; attempts retain the 120-second retry cooldown and concurrency guards.
  BMS current confirms actual charging; starting the controller alone does not.
- Charging startup hands the UART from ARC to `legacy-lying` before refreshing
  dock contacts. A prior ARC/legacy snapshot cannot confirm this new handoff.
  Ordinary standby now also keeps `dog_lying_down` running and ARC stopped;
  `lying` authorizes charging when physical contacts are valid. Fresh BMS
  charging observations adopt that session into full-charge management even
  when standby was selected independently of the charging button. Repeated
  handoffs validate the current owner without restarting a healthy helper.
  Startup retains this behavior, except for stored faults, pending disconnect
  recovery or explicitly cancelled attempts. Those paths retain their retry
  limits and do not restart the charge helper.
- Automatic stopping requires three confirmed samples above 95% and restores
  normal work after disconnect confirmation. Charge audit attempts and skips record `mode`,
  `transition_state` and `idle_source` to distinguish standby from navigation
  idle decisions. Threshold and unavailable-power skips also record the current
  idle decision, so the audit shows how the idle window was accumulated.
- Failed post-charge restoration retains a separate persistent intent and
  error. The default recovery budget is three total attempts with a 60-second
  cooldown; unavailable BMS data cannot authorize a retry. Exhausting the
  budget keeps the fault visible without further automatic attempts. Explicit
  standby/new charging cancels the intent; explicit normal/disconnect starts
  a new budget. Status reads do not launch charge helpers. See the
  [2026-12-28 repair and device verification](CHARGE_FULL_STOP_FAILURE_20261228.md).
- Restarting Edge preserves the stored work mode. Standby prevents new patrol,
  navigation and motion-start commands from waking normal workloads.

## Dock Feedback Freshness

Install `robot/script/robot/charge_pile_status.py` as the executable
`/usr/local/sbin/roamerx-charge-pile-status` on RK3588 before updating Edge.
It only reads the current UART owner, GPIO data mode, systemd invocation,
current-process journal records and `/arc/dock_state`. It never opens the
UART or starts a controller. ARC exposes combined contact only; legacy
exposes Bluetooth, charge pin, negative and positive contacts separately.

Legacy records must match the boot, service invocation and UART-owner PID,
with heartbeat/pole feedback at most ten seconds old. ARC messages must
carry a recent device-local timestamp and a valid state/error pair. Device
clock offsets are handled on RK3588; NX advances the supplied feedback age
using its own monotonic clock rather than refreshing old records with each
status message. No owner reports `none`; failed collection reports `unknown`.
Controller mode is never inferred solely from saved `lying`/`return` files.

BMS/dock polling runs independently from slow network/audio/service probes.
The BMS integer percentage is passed explicitly as percent; a reading of
`1` remains 1%, rather than being treated as a normalized 100% reading.
The UI shows the actual mode and feedback age, and hides expired or missing
contact values. Actual charging continues to use BMS current independently
of dock diagnostics. The 20%, 95%, manual-pause and retry policies remain
in effect, and repeated observations of one BMS sample cannot meet the
consecutive-sample requirements.

## Deployment Verification, 2026-12-30

The read-only status probe and idempotent arbiter were installed on RK3588;
their deployed hashes matched canonical source. A live ARC probe received a
fresh `STATE_STANDBY=0`, zero-error message and correctly left contact
unconfirmed. The subsequent legacy handoff received current-instance
Bluetooth and all three contact flags. Repeating `legacy-lying` kept the
same controller PID. No navigation or posture command was issued for these
backend checks. Positive ARC contact states and low-battery triggering were
verified in regression tests rather than by moving or discharging the robot.

Edge was restarted at NX 14:59:53 and retained the running legacy helper.
At NX 15:04:25, cloud telemetry reported 60%, +3.32 A, fresh confirmed legacy
contact, normal Bluetooth and pole flags, standby/ready, enabled automatic
charge management and no error. This confirms adoption of the independently
started standby charge session into full-charge management.

The frontend was published at cloud 15:03:21 with entry
`assets/index-5258043d.js`. The compatibility build retained the latest cloud
source, including its concurrent map changes; source hashes were checked
again before publishing. Earlier assets were retained and the HTML entry was
replaced after uploading its dependencies. Backups are under cloud
`/opt/roamerx/shared/backups/charge-feedback-20261230/` and RK3588
`/home/firefly/dogrobot-runtime/data/charge-feedback-20261230/`.

Verification passed 1060 Edge tests with one skip, 225 frontend unit tests,
and four desktop/mobile browser cases across local and published builds.
Browser API requests were intercepted and did not issue device commands.

## Command Contract

`POST /api/robots/{id}/commands/` accepts:

```json
{"action": "power_mode", "payload": {"mode": "cooling_standby"}}
```

The other accepted value is `normal`. The cloud creates a `power.mode` MQTT
command using the existing `payload.command` envelope. Commands remain
traceable through the existing command detail endpoint and telemetry
`power_mode.mode`, `transition_state`, `last_error` and `services` fields.

## Battery Tiers

Below 20%, below 10%, and below 6% are separate alert tiers. Each requires two
consecutive available, noncharging samples and fires once per discharge
episode. Recovery to at least 25% rearms the episode. Restarting Edge and MQTT
redelivery do not reissue completed tiers. Failed publication remains pending
for retry with a stable event ID.

A first reading of 5%, or a jump directly below 6%, announces only the most
severe newly crossed tier and consumes the weaker tiers. The 10% and 6% tiers
are not suppressed by the 20% latch or manual charging-disconnect pause.

Events retain the `low_battery_alert` family and include
`attributes.low_battery_episode_id`, `threshold_percent` and `battery_percent`.
The speech bindings `low_battery_10` and `low_battery_6` have independent
templates. Migration 0099 seeds them without replacing existing settings.

## Standby Audio

Install `platform/bot-version-test/systemd/roamerx-standby-audio.service` and
reload systemd before deploying the updated Edge controller. The service runs
only the existing audio command client, not the vision/model pipeline.
Power-mode transitions start it after stopping vision and stop it before
starting vision. Its systemd conflict with `roamerx-bike-bot.service` prevents
two consumers. Do not enable the standby unit independently at boot; Edge
starts the correct consumer for the persisted mode.

Speaker synchronization, clock checks, single-speaker fallback and the cloud
audio completion reports use the existing playback implementation. A missing
camera in standby does not require restarting vision to publish an alert.

## Deployment Verification, 2026-12-26

The cloud checkout contains mapping and offline-grid changes not present in
the canonical local checkout. Deployment applied the work-mode/backend changes
to a copy of that deployed source, preserving its existing mapping code. The
frontend compatibility build also retained the deployed views and supplied
their missing shared dependencies from canonical source before building.

The prepared source and artifacts are retained under
`/home/dogrobot/.cache/work-mode-release-20261226/`. The previous cloud code,
frontend source and HTML entrypoint are backed up at
`/opt/roamerx/shared/backups/work-mode-20261226-1955-before.tar.gz`.

Verification included 808 passing Agent checks with one skip, 40 focused
mode/battery checks after the final refinements, 37 canonical backend checks,
35 backend checks against the cloud compatibility source, 209 frontend unit
checks, 35 audio checks, and desktop/mobile browser checks against both the
canonical and deployed frontend. Browser control requests used isolated
mocked telemetry; no real threshold, posture, or navigation test was initiated.

The live charging robot reported `cooling_standby`, transition `ready`, no
mode error, and the `power.mode` capability after deployment. The independent
standby audio worker was active while the vision worker was inactive.
Both NX and 3588 reported no USB ALSA speaker at the final hardware probe.
Actual audible playback remains unverified until a speaker is powered and
recognized; the audio command client reports missing outputs as failures.

## Offline Investigation, 2026-12-27

Times below use Asia/Shanghai. Cloud presence recorded a graceful Edge
disconnect at 10:10:12, matching the service restart used to load the standby
charging fix. RK3588 then rebooted at 10:11:13, and NX also rebooted around
10:12. NX reports `SYS_RESET_N`; no orderly shutdown or retained kernel panic
was found, so the source of the external reset remains unconfirmed. Cloud
presence returned online at 10:14:49 after startup.

RK3588 hostapd also recorded repeated client disassociations before the update,
including 09:31-09:33 and 10:07-10:08. Those hotspot drops are separate evidence
from the cloud presence interruption; Bluetooth/Wi-Fi coexistence has not yet
been established as their cause.
