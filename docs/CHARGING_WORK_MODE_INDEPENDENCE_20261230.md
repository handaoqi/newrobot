# Independent Charging And Work Modes, 2026-12-30

This supersedes the earlier behavior that enabled charging on standby entry
and restored normal work whenever charging stopped.

## State Contract

| Selected Work Mode | Charging Intent | Required UART Owner |
| --- | --- | --- |
| Normal | Disabled | ARC |
| Normal | Enabled | Legacy / lying |
| Cooling standby | Disabled | Legacy / unknown |
| Cooling standby | Enabled | Legacy / lying |

Work-mode commands retain charging intent. Starting or stopping charging,
including full-charge shutdown, retains the selected work mode. Startup
restores the same combination instead of converting every charging session
to standby. An outstanding disconnect recovery retains unknown until BMS
shutdown has been confirmed, including on a normal-mode restart.

Normal charging retains normal sensing and application services. Motion
control and dog-task processes remain stopped while charging is requested;
service expectations account for that exception. Stopping charge in normal
mode restores those processes without sending a posture or movement command.

The arbiter exclusively owns `/dev/ttyUSB0` handoffs and now requires the
specific requested helper to pass its stable-owner check. Healthy same-state
commands retain the existing helper process.

## Automatic Policy

The configured production thresholds remain below 20% to start and above
95% to stop. Each requires three qualifying, distinct BMS samples. Existing
idle accumulation above the starting threshold remains intact.

ARC contact states 1 and 2 with fresh, error-free feedback permit the
existing confirmed-contact start path. ARC contact state 1 alone is no
longer presented as a charging request. ARC state 2 and BMS charging remain
separate observations.

Unknown reports 0/1/0 in the tested setup, so standby cannot wait for all
three fields to become 1 before authorizing a probe. A ready, idle standby
robot below the starting threshold may perform a bounded lying probe when
its current unknown helper has fresh Bluetooth and complete contact-field
feedback. The probe uses the pile's hardware contact check, then validates
fresh contact feedback and BMS charging current. It sends no posture command.

Contact probing is bounded by `dock_probe_timeout_seconds=20`. Waiting for
BMS charging current is bounded by `dock_current_wait_timeout_seconds=30`.
Failed attempts return to the appropriate noncharging controller while
retaining the selected work mode. Existing normal-mode blind-attempt idle
and posture settings remain independently configurable.

Disconnect first selects unknown and requires two nonpositive-current BMS
confirmations from distinct samples. Standby stays in unknown. Normal mode
then restores ARC and requires two further noncharging BMS confirmations.
Confirmation errors retain pending recovery and its bounded retry policy;
charge errors no longer change the work-mode transition state.

Manual disconnect pauses automatic starting for 300 seconds. Its deadline
is persisted across Edge restarts. Severe low-battery alert tiers retain
their existing independent behavior. Charge polling reads BMS/dock feedback;
the more expensive full service scan remains in periodic telemetry.

## Display Contract

The robot page now separates actual BMS charging, pile communication,
contact confirmation, charging authorization, actual controller, and expected
controller. The summary combines the selected work mode and actual BMS
state, covering all four combinations without coupling their controls.

Actual controller names come from the verified live UART owner. A difference
from the target controller is highlighted. Changing work mode uses a
segmented control; charging remains a separate explicit command.

ARC supplies aggregate DockState feedback. It does not expose independent
Bluetooth, charge-pin, positive-contact, or negative-contact fields through
that interface; these display as unavailable. Its standby/passive states
are shown as contact unconfirmed, not proof of physical undocking.

Legacy's live Bluetooth can remain online while its contact tuple is
0/1/0. Zero contact values display as unconfirmed, not as a verified physical
departure or an electrical fault. Missing/stale feedback remains unknown.
Positive BMS current no longer invents missing contact feedback.

## Verification And Deployment

The broad Edge suite passed 1080 checks with one skip. After the final
startup/recovery and fast-poll refinements, 158 focused checks passed.
Frontend unit checks passed 232 cases. Eight desktop/mobile browser cases
passed against the canonical development build, the cloud compatibility
build, and the published site. Final charging screenshots cover all four
states at 1440 px and 390 px, with overflow checks. Browser API calls were
intercepted, so browser tests did not issue device commands.

The cloud build was prepared from the current deployed frontend source,
replacing only the charging utility and robot page. Existing map/location
changes were retained. Assets were installed before atomically replacing
the HTML entrypoint. Previous source and entrypoint are backed up under
`/opt/roamerx/shared/backups/charge-four-state-20261230/`.

NX runs the canonical Edge source. RK3588 received the tested arbiter.
Its previous copy is retained under
`/home/firefly/dogrobot-runtime/data/charge-four-state-20261230/`.

## Hardware Evidence

Times below are NX/China local time. Commands used the cloud CommandService
and device-worker/MQTT path. No navigation goal, lie-down, or stand-up
command was sent by the acceptance tests.

| Observation | Result |
| --- | --- |
| 17:10:16, actual 96% full-charge shutdown | Standby retained; unknown selected; BMS current negative |
| 17:11:48, normal without charging | ARC owner; -1.79 A; normal retained |
| 17:13:43, normal charging | Legacy / lying; +3.30 A; normal retained |
| 17:14:53, normal charging to standby charging | Legacy / lying; +3.01 A; standby retained |
| 17:15:53, next real full-charge shutdown | Standby retained; unknown selected; charging stopped |
| 17:20:24, isolated low-battery acceptance | Three simulated 19% inputs triggered unknown to lying; real BMS +3.54/+3.42 A; real battery 93% |
| 17:22:07, standby charging to normal charging | Normal retained; +3.05 A; same lying helper PID 503570 |
| 17:22:40-17:23:38, actual 96% shutdown in normal | Unknown confirmed first; ARC restored; normal retained |
| 17:24:35, manual disconnect overlapping automatic shutdown | Command succeeded; normal retained; ARC; -1.85 A |
| 17:25:17, normal noncharging to standby noncharging | Unknown; -1.66 A; standby retained; all reported services matched |
| 17:29:33, final-code restart verification | Standby noncharging retained; unknown; -1.68 A; 92%; all reported services matched |
| 17:30:06, manual standby charging | Lying selected; positive BMS current; standby retained |
| 17:31:03-17:31:28, manual standby disconnect | Started at +3.40 A; finished at -1.70 A; unknown; standby retained; all reported services matched |

The low-battery acceptance changed the input of an isolated policy instance,
not the physical battery or published telemetry. Production thresholds and
the displayed battery percentage were not changed. Actual Bluetooth,
contact fields, UART handoff, and BMS current were used to verify the result.
The test instance did not publish battery alerts or send posture commands.

The manual normal disconnect arrived after automatic full-charge shutdown
had started. This verifies serialization and an idempotent manual request;
it is not presented as a separate positive-to-negative manual current test.
The later standby manual disconnect did begin with actual positive current
and confirmed its reversal using real BMS samples.

The final Edge process started at 17:26:38 with the final tested source.
Fresh post-restart cloud telemetry confirmed standby, unknown, Bluetooth
connected, charge stage idle, no pending recovery, and no charge/work-mode
error. The real cloud packet was also passed through the frontend resolver:
it produced `Legacy / unknown`, communication online, contact unconfirmed,
and the combined standby/noncharging summary. Manual-disconnect inhibition
was persisted for another 300 seconds after the final command.

Artifacts are retained under
`.cache/charge-four-state-release-20261230/`, including cloud command IDs,
hardware observations, isolated low-battery inputs, tested source, build
artifacts, and final restart state. Browser screenshots are under
`.cache/charge-four-state-live-browser/`.

Normal-mode sensor startup restored the sensor processes, but Nav2 startup
waited for localization status 3 and did not become ready in the stationary
test. No navigation or physical undocking test is claimed. Exposed pile
pole voltage was not measured; noncharging claims refer to actual BMS
current and confirmed controller handoff.
