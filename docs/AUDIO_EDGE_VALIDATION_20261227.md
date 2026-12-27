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
