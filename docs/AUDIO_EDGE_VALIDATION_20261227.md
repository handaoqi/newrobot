# Audio And Edge Validation, 2026-12-27

## Bluetooth Playback

The final configuration requests a one-second PulseAudio PCM queue (192000
bytes at 48 kHz, stereo S16_LE), retains three seconds of low-level nonzero
priming on the same stream, and drains a 300 ms tail. PulseAudio runs with
nice -11 and its Bluetooth I/O thread uses SCHED_RR priority 5 through RTKit.
The selected TG-117 volume is 65%; saved volume is restored once for a new
PulseAudio/sink instance. Speech narration bypasses alert gain/hard clipping.

Larger application buffers alone did not eliminate the reported interrupted
words. Earlier PulseAudio logs recorded skipped audio and a falling SBC
bitpool. The user confirmed that nonzero priming restored the first word,
and later reported that system scheduling resolved playback interruptions.
Radio loss remains separate from application buffering; these observations
do not establish a single cause for every previous interruption.

Production command 3340 requested all configured outputs with fallback
enabled. The original park narration was repeated three times as six
sentences, totaling 67.752 seconds of PCM. It finished successfully using
RK3588 USB and TG-117. NX USB hardware was absent and was correctly reported
as unavailable; playback_mode was dual and degraded was true. No substitute
NX output was selected. Cursor-scoped PulseAudio logs contained zero
`Skipping` events. The user confirmed that both outputs sounded synchronized
and clear, including the first word and the middle of the speech. No
microphone recording was made.

Both available outputs received the same target TAI timestamp. PulseAudio
reported 1007.176 ms latency compensation. Compensated software start times
differed by 23.30933 ms. This estimate does not measure speaker codec delay
or sound travel; physical three-speaker synchronization remains untested
until the NX USB speaker is connected.

The coordinator now returns per-output start/target/compensation metrics.
Before mixing NX and RK3588 outputs, it checks Chrony offsets and rejects
an incompatible TAI clock domain using a bounded remote timestamp sample.
The sample detects clock-domain errors, not sub-millisecond precision.

Earlier production commands 3326/3327 verified alert preemption and
sentence-level narration resume. Command 3337 completed 203.256 seconds of
narration with automatic alert interruptions and zero logged PulseAudio
skips; that earlier test used a two-second queue. Command 3340 is the final
one-second, two-output test.

## Edge Recovery

Shutdown ordering alone still reproduced native SIGABRT/SIGSEGV with the old
ROS runtime. The final deployment combines bounded shutdown with an isolated
overlay of matching rclpy, rmw_zenoh_cpp and zenoh_cpp_vendor packages. See
[Edge lifecycle and recovery](EDGE_LIFECYCLE_AND_RECOVERY.md) for pinned
versions, installation and rollback. The exact original native fault site
has not been established.

Five complete manual stop/start cycles finished with exit status zero.
The first manual stop remained stopped for 30 seconds. Injected SIGSEGV
recovered cloud presence in 13.678 seconds and ROS readiness in 141.069
seconds. Injected SIGSTOP caused watchdog replacement in 179.454 seconds,
cloud presence recovery in 189.439 seconds, and full ROS readiness in
311.029 seconds. Cloud presence during initialization explicitly reports
not-ready status; it does not imply that navigation is available.

The board boot ID remained unchanged. The regression did not reboot either
board. Systemd restarts abnormal exits and hangs; explicit service stops
remain stopped. Recovery does not issue patrol or posture commands.

## Automated Checks And Artifacts

The final focused suite passed 207 tests covering audio fallback, scheduling,
narration, standby playback, Bluetooth control, ROS lifecycle and power-mode
integration. Backend audio command tests previously passed 25 tests. The
added cases check large Bluetooth queue deadlines, missing-NX dual fallback,
timing reports and mismatched TAI clock domains.

Local diagnostic artifacts are retained under
`runtime/nx-edge/data/edge-agent/diagnostics/audio-edge-20261227/`, including
`two-output.jsonl`, `two-output-summary.json`, `two-output-pulse.log`,
`production-long.jsonl`, `preemption.jsonl` and `edge-recovery.jsonl`.
The recovery log also includes earlier failed harness attempts; the final
completed run is the basis for the results above.

## Follow-up: Playback Regression And Profile Restoration

The user subsequently reported that USB started before Bluetooth and that
Bluetooth again lost words mid-speech. At this point RR priority 5 and the
one-second application queue were still active. The Bluetooth output had
changed to SBC XQ 512 kbps at 48 kHz. Prior successful playback logs showed
a 44.1 kHz Bluetooth sink, with PulseAudio resampling the 48 kHz speech.

Park narration command 3347 reproduced 699 PulseAudio skip events, totaling
10804.206 ms of skipped PCM. Its test interval also contained alert
preemption and an attempted live codec change. Standard SBC alone did not
immediately remove skips on that existing transport. Consequently the
evidence does not isolate codec choice as the sole cause. Command completion
alone must not be treated as proof of intact speech.

The speaker was moved to an unobstructed 0.5-1 metre position. The selected
TG-117 connection was then disconnected and reconnected, standard SBC at
44.1 kHz was restored, and volume returned to the previously accepted 65%.
Neither board nor networking services were restarted. A temporary link-policy
experiment was reset to the original RSWITCH/SNIFF policy by reconnection.
The application queue remained one second and realtime scheduling, nonzero
priming and tail drain were retained.

Post-restoration tests:

- Direct Bluetooth playback of repeated original park PCM completed 67.392
  seconds with zero PulseAudio skip events.
- Production command 3349 completed 67.752 seconds on RK3588 USB and TG-117,
  with zero skip events and correct missing-NX fallback. Compensated software
  start skew was 2.473591 ms. This is not an acoustic timing measurement.
- Production command 3350 completed 203.256 seconds of Bluetooth-only park
  narration, using 18 sentence segments with no preemption in this run.
  Cursor-scoped PulseAudio logs reported zero skip events and zero skipped
  milliseconds throughout the test.
- Command 3351 used the original park audio through the alert-mode dual
  playback path, including the gain filter and fallback settings used by
  monitoring previews. It finished with zero skip events and a compensated
  software start skew of 0.02347 ms. This was a diagnostic command through
  the production poll/player chain; no alert template binding was changed.

The helper now restores standard SBC when connecting or when background
reconnection finds an idle SBC XQ output. It does not renegotiate a running
stream or change other codec families. Status includes negotiated codec,
sample specification and sink state. The focused audio/Bluetooth/network
regression passed 87 tests. Hardware link-quality readings remained low even
during zero-skip playback and were not treated as a dependable signal metric.

Follow-up artifacts share the original diagnostic directory and use the
prefixes `park-bluetooth-1s-recheck`, `park-sbc-restored`,
`park-sbc-dual-restored` and `park-sbc-long-restored`.
