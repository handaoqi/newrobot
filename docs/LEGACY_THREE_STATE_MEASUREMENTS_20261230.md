# Legacy Three-State Protocol Measurements, 2026-12-30

## Protocol And Commands

The supplied vendor SDK defines these `sendDogStatus()` values. These values
are pile protocol messages; robot posture and navigation use separate commands.

| Value | SDK Name | Pile Behavior | Arbiter Argument |
| --- | --- | --- | --- |
| 0 | DOG_RETURNING | Automatic return illumination control | legacy-return |
| 1 | DOG_LYING_DOWN | Permit charging when the pile contact check passes | legacy-lying |
| 2 | DOG_STATUS_UNKNOWN | Unknown dog status | legacy-unknown |

Commands run on RK3588 through
`sudo /usr/local/sbin/roamerx-charge-pile-arbiter ARGUMENT`.
The installed `legacy-return` command runs the returning helper temporarily
and then restores ARC. Lying and unknown remain under their respective
systemd-managed helpers. An independent work-mode or startup action can
subsequently replace the selected helper under the existing policy.

The returning experiment temporarily set `CHARGE_PILE_RETURN_SECONDS=90`
and a separate log path, without modifying installed control code. After its
normal ARC restoration, the arbiter was reapplied to unknown. No robot
posture, velocity, navigation, or work-mode command was issued by these tests.

## Measured Feedback

Measurements were sequential on ZSL-1A-07. Lying and unknown refer to stable
windows in the first cycle described in
`docs/LEGACY_UNKNOWN_HARDWARE_TEST_20261230.md`. Returning was tested later
with a 90-second helper run starting at NX 16:19:13, Asia/Shanghai.

| Field | Lying (1) | Unknown (2) | Returning (0) |
| --- | --- | --- | --- |
| Complete pile feedback frames analyzed | 11 | 71 | 89 |
| Bluetooth | Connected | Connected | One startup disconnected record, then 89 connected records |
| charge_pin | 1 | 0 | 0 |
| cmin_status, negative contact | 1 | 1 | 1 |
| cplus_status, positive contact | 1 | 0 | 0 |
| Negative ADC, printed value | 3.295972-3.298389 | 3.297583-3.299194 | 3.297583-3.299194 |
| Positive ADC, printed value | 1.701563-1.703174 | 3.295166-3.299194 | 3.295972-3.298389 |
| als, ambient-light value | 12 | 12 | 10-11 |
| led, illumination state | 0 | 0 | 0 |
| tag_id | 65535 | 65535 | 65535 |
| BMS current | +3.260 to +3.340 A, three samples | -1.880 to -1.760 A, fifteen samples | -1.910 A, one direct live probe |
| BMS temperature | 45 C | 45 C | 46 C |
| BMS battery percentage | 87% | 86-87% | 80% |

The tuple `0 / 1 / 0` always means
`charge_pin / cmin_status / cplus_status`, in that order. Under the SDK's
field labels, this is charge pin disconnected, negative contact detected,
and positive contact not detected. It does not independently establish that
the robot physically left the pile. No physical-position measurement was
performed; the protocol switches were not accompanied by posture commands.

ADC numbers above are exactly the helper's printed numeric values. They are
not calibrated measurements of the exposed pile pole voltage. The meaning of
tag ID 65535 as a valid pile identifier was not established. The illumination
feedback remained off; no environmental-light change was applied to test the
automatic illumination threshold or lamp hardware.

## Returning Measurement Method

The first collector attempt encountered non-UTF-8 bytes in the vendor's
initialization output. The next attempt preserved the byte stream but its
timed polling began before the first complete feedback frame. Accordingly,
there is no claim of a successful sixteen-sample paired polling run.

The returning helper itself continued for the full configured timeout and
the arbiter completed successfully. Its preserved 42,162-byte raw stream
contains 90 `Sending DOG_RETURNING` lines, 89 complete feedback lines, and
heartbeats consisting of one initial `connected=no` followed by 89
`connected=yes` records. All 89 complete frames report contact tuple 0/1/0.
The field ranges in the table are calculated from this entire raw stream.

A separate live probe verified PID 359115, executable `dog_returning`, as
the UART owner and read a fresh BMS sample: 47.867 V, -1.910 A, 46 C, 80%.
Thus the returning current entry is one actual sample, not a continuous
current range. The diagnostic collector has been updated to preserve bytes
and wait for a complete initial heartbeat/contact frame before polling.

Artifacts:

- `.cache/legacy-unknown-validation-20261230/samples.jsonl`
- `.cache/legacy-unknown-validation-20261230/lying-journal.jsonl`
- `.cache/legacy-unknown-validation-20261230/unknown-journal.jsonl`
- `.cache/legacy-unknown-validation-20261230/raw-field-ranges.json`
- `.cache/legacy-returning-validation-20261230/retry/returning-raw.log`
- `.cache/legacy-returning-validation-20261230/retry/raw-analysis.json`
- `.cache/legacy-returning-validation-20261230/retry/summary.json`

## Conclusions And Final State

All three protocol values permit receipt of all the listed pile feedback
fields on this robot. Only lying reported the all-normal contact tuple in
these measurements. Waiting for `charge_pin=1`, `cmin_status=1`, and
`cplus_status=1` while remaining in unknown or returning would therefore not
pass the current Legacy dock-confirmation predicate in the tested condition.

Lying-to-unknown was tested twice and reversed BMS current from positive to
negative. Returning was entered from unknown in this experiment; this does
not independently verify an active lying-to-returning charging shutdown.
No exposed pole voltage or pile output current was measured, so a literal
0 V pole-voltage claim is not supported.

At NX 16:21:05, final cleanup verified `dog_status_unknown` as owner, fresh
Bluetooth/contact feedback, BMS current -1.850 A, 47.833 V, 46 C, and 80%
battery. A later ownership check retained that same unknown helper PID
364328 with feedback age 0.066 s. Persisted Edge state remained normal,
ready, auto charging disabled, and charge stage idle. Automatic charging
policy and work-mode coupling were not changed or deployed by this test.
