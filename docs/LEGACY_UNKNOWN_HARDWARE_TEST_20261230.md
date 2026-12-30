# Legacy Unknown Hardware Test, 2026-12-30

## Result

On ZSL-1A-07, switching from `legacy-lying` to `legacy-unknown` stopped
battery charging and preserved fresh Bluetooth and contact-field feedback.
However, the reported contact tuple `(charge_pin, negative_contact,
positive_contact)` changed from `(1, 1, 1)` to `(0, 1, 0)`. A second cycle
reproduced both the current reversal and the contact-field change.

Consequently, waiting for all three contact fields to become `1` while
remaining in `unknown` is not a validated charging-start policy. It would
block charging in the configuration tested here. The feedback remains live,
but it does not independently establish full physical contact in this state.

## Method And Evidence

All timestamps below are NX local time, Asia/Shanghai. RK3588 wall time was
approximately 34 seconds behind NX; freshness was evaluated using RK3588
monotonic journal timestamps, not cross-host wall-clock subtraction.

Only the charging-protocol arbiter was commanded. No posture, velocity,
navigation, or work-mode command was issued. Persisted Edge work mode was
`normal`, with `auto_charge_enabled=false` and no pending restoration. Edge
was independently restarted at 16:11:07-16:11:09, during the repeat cycle;
this measurement script did not restart it. Battery level was 85-87%, above
the automatic charging threshold. Physical position was not independently
measured. Every recorded unknown sample verified the actual helper owner.

Each observation paired the read-only charging-status helper with a new
`ecal_mon_cli --proto power_mcu/bms_info -c 1` invocation. The status helper
verified the exclusive UART owner, data-mode GPIO, active service invocation,
owner PID, and fresh heartbeat/contact journal records. Distinct sample IDs
establish that `unknown` readings were not inherited from `lying` logs.

| Measurement | First Cycle | Repeat Cycle |
| --- | --- | --- |
| Lying baseline samples | 3 | 3 |
| Lying battery current | +3.260 to +3.340 A | +3.260 to +3.280 A |
| Lying contact tuple | 1 / 1 / 1 throughout | 1 / 1 / 1 throughout |
| Unknown sample window | 16:09:04-16:10:14 | 16:11:40-16:11:55 |
| Unknown observation span | 70.153 s | 15.139 s |
| Unknown samples / distinct feedback IDs | 15 / 15 | 4 / 4 |
| Unknown feedback maximum age | 0.425 s | 0.992 s |
| Unknown Bluetooth connected | 15 / 15 | 4 / 4 |
| Unknown contact tuple | 0 / 1 / 0 throughout | 0 / 1 / 0 throughout |
| Unknown battery current | -1.880 to -1.760 A | -1.820 to -1.790 A |
| Unknown helper owner PID | 328264 | 339117 |
| ARC reported active during unknown samples | No | No |

The final sample at 16:12:05 reported `dog_status_unknown` as the UART owner,
Bluetooth connected, feedback age 0.707 s, battery current -1.790 A, battery
level 85%, and Edge charge stage `idle`. Reapplying the same unknown command
preserved the owner PID in each cycle.

A later post-test check found ARC had taken ownership, with its process
started at RK3588 wall time 16:12:30 (approximately NX 16:13:04). The old
normal-mode startup path selects ARC; the Edge restart and subsequent
ownership change are recorded here rather than treating unknown as a
persisted policy. The arbiter was explicitly reapplied to unknown. At NX
16:15:04, fresh feedback again identified `dog_status_unknown`, PID 345751,
Bluetooth connected, feedback age 0.152 s, and contact tuple 0 / 1 / 0.
The paired BMS sample reported -1.850 A, 48.329 V, and battery level 84%.

Raw local artifacts:

- `.cache/legacy-unknown-validation-20261230/measure.py`
- `.cache/legacy-unknown-validation-20261230/samples.jsonl`
- `.cache/legacy-unknown-validation-20261230/summary.json`
- `.cache/legacy-unknown-validation-20261230/repeat/samples.jsonl`
- `.cache/legacy-unknown-validation-20261230/repeat/summary.json`

Several BMS CLI invocations returned exit code 124 after printing a valid
sample. Measurements used the parsed output and retained the raw text and
exit code, rather than discarding those samples on exit status alone.

## Interpretation And Limits

The positive-to-negative BMS current change confirms that the battery stopped
charging and began supplying the robot load in both cycles. The test did not
measure exposed pole voltage or charger output current. It therefore does
not establish that pole voltage is exactly 0 V or exclude every residual
power path from the pile.

All contact fields were present and fresh in `unknown`, but they did not
retain the all-normal values seen in `lying`. No conclusion is drawn about
whether a field depends on enabled power, a detection circuit, or another
firmware condition. Do not interpret the zero values alone as proof that the
robot physically left the pile.

## Existing Automatic Policy

This experiment did not change or deploy the automatic policy. The current
code in `charge_control_adapter.py` uses:

- Battery below 20%, valid noncharging telemetry, an idle robot, three
  qualifying samples, no manual-disconnect pause, and no pending start.
- Confirmed dock feedback permits a charging attempt directly. Without dock
  confirmation, normal mode permits a blind attempt after 600 idle seconds,
  including a posture command and 12-second settling delay. Blind attempts
  are disabled in cooling standby. None of these posture paths ran here.
- `start()` selects `legacy-lying` before checking fresh detailed feedback.
  The pile can already start charging in lying when its own contact check
  passes. Edge subsequently verifies contact and tracks BMS charging current.
- Battery above 95% for three distinct valid BMS samples triggers the stop
  path. The current stop path sends `legacy-return`, restores ARC, confirms
  BMS is no longer charging, and restores normal work services.
- Contact waiting is bounded by the configured 300-second timeout. Failed
  attempts use the existing rollback path. Manual disconnect pauses automatic
  charging attempts for 300 seconds.

The current `power_mode_controller.py` still selects `legacy-lying` when
entering cooling standby. Work-mode and charging-state separation has not
been implemented. An Edge restart or later work-mode change can therefore
replace the final unknown state according to the existing policy.

## Protocol Values And Dock Confirmation

The vendor header `xg_charge_pile_sdk/charge_pile.hpp` in the supplied SDK
defines `DOG_RETURNING=0`, `DOG_LYING_DOWN=1`, and `DOG_STATUS_UNKNOWN=2`.
Returning asks the pile to automatically control its illumination during
return; it does not execute robot navigation. Lying authorizes charging when
the pile's contact check succeeds. Unknown is a separate protocol status;
the shutdown behavior above is measured, not inferred from its name.

The software command `legacy-return` is broader than protocol value 0: the
arbiter runs the returning helper briefly, checks protocol progress, and
then starts ARC. Returning illumination itself was not tested here.

Current `_charger_ready()` requires available battery telemetry, an active
charging controller, valid dock feedback no older than ten seconds, and
`dock_contact_confirmed=true`. ARC additionally requires active ARC,
DockState 1 (contact) or 2 (charging), zero error code, and no error message.
Legacy additionally requires live Bluetooth and all three contact fields
equal to 1. That Legacy predicate was false for every unknown sample in this
experiment.
