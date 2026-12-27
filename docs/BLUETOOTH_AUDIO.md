# Robot Bluetooth Audio

The robot management page controls three independent audio outputs:
NX USB (`speaker_nx`), RK3588 USB (`speaker_3588`), and the selected RK3588
Bluetooth A2DP speaker (`speaker_3588_bluetooth`). The charge-pile serial
Bluetooth module is unrelated to these controls.

## Installation

Install the RK3588 MediaTek driver using
`runtime/3588-motion/install/bluetooth/README.md`. Deploy the audio assets:

```sh
deploy/3588-motion/deploy.sh
ssh 3588 'sudo bash /home/firefly/dogrobot-runtime/scripts/install-bluetooth-audio.sh'
```

The installer requires PulseAudio, its Bluetooth module, python3-dbus,
python3-gi and rtkit. RealtimeKit grants PulseAudio's Bluetooth I/O thread
its requested realtime priority 5, including after reconnects. It enables
the firefly user manager at boot, keeps PulseAudio
alive while idle, and enables the user reconnect timer. It restarts PulseAudio
when its managed configuration changes. No motion service is involved.

## Selection And Reconnection

The Edge command `audio.bluetooth` supports `status`, `scan`, `connect`
and `disconnect`. Connect/disconnect require a Bluetooth MAC address.
The web API uses action `audio_bluetooth` with the same payload. Scanning
lasts six seconds; connection may require pairing. PIN-only speakers need
local pairing first. The 90-second command deadline includes pairing time.

Successful connection saves the selection under
`/home/firefly/dogrobot-runtime/data/bluetooth/speaker.json`. Independent
volume writes also save the volume. The
`roamerx-bluetooth-audio-reconnect.timer` user timer starts five seconds
after boot and checks again eight seconds after each attempt finishes.
A speaker powered on later is connected on a subsequent attempt. Failed
attempts continue automatically. No discovery scan runs while connected.

Manual disconnect saves `auto_connect=false`. Connecting from the UI resumes
automatic reconnection. Only the selected speaker receives alert playback;
other paired devices are not chosen automatically when it is unavailable.

The speech profile restores standard SBC when a newly connected or idle
output reports SBC XQ. It never switches codecs on a running stream. This
retains the tested TG-117 profile after reconnects; it is independent of the
one-second application buffer. Status includes `codec`,
`sample_specification`, and `sink_state` so a reconnect cannot silently hide
a negotiated-profile change. Existing non-XQ codecs are preserved.

```sh
ssh 3588 'systemctl --user status roamerx-bluetooth-audio-reconnect.timer'
ssh 3588 '/home/firefly/dogrobot-runtime/bin/bluetooth-audio --action status'
```

## Synchronized Alerts

With `audio_playback.bluetooth_enabled=true`, existing alerts requesting
`dual_output` use all three available outputs. Each output is probed
independently. Missing USB hardware does not block Bluetooth. The result
reports `active_outputs`, `unavailable_outputs`, and `degraded`. Strict
`allow_single_fallback=false` requires every configured output to be ready.

The coordinator converts speech once, prepares ALSA and Pulse players,
and sends a common CLOCK_TAI deadline after readiness. Chrony offsets are
checked before mixing NX and RK3588 outputs. A bounded remote CLOCK_TAI
sample also rejects clock-domain mismatches; SSH timing does not establish
sub-millisecond acoustic precision. A failed clock check keeps
the NX output when fallback is allowed. Bluetooth starts early by
`bluetooth_latency_compensation_ms` (default 150 ms), or its measured Pulse
latency when greater, capped at 3000 ms. Speaker codec buffering varies;
perceptual synchronization needs calibration with all physical speakers.
If `sync_enabled=false`, each host schedules using its own clock.

Playback responses retain per-output `start_tai_ns`, the applied
`latency_compensation_ms`, `target_tai_ns`, and estimated audible start under
`synchronization.outputs`. `estimated_skew_ms` compares compensated starts
only when every successful output reports timing in a shared clock domain.
These are software estimates, not microphone measurements or proof that
speaker-side codec delays are identical. Missing NX hardware still permits
both RK3588 outputs, reporting dual playback with NX listed as unavailable.

Bluetooth requests a one-second PCM queue. A three-second, very low-level
nonzero pre-roll wakes speaker-side silence gates before speech; the same
stream stays open while awaiting the deadline. A 300 ms tail and a final
drain preserve the last word. Playback deadlines use the actual PCM duration
plus 30 seconds, with a separate 15-second progress timeout for resumable
speech. Application buffering cannot repair radio loss after PulseAudio.

Alerts are spoken audio from the authorized cloud library. Player processes
and temporary files belong to a unique playback session. Alerts play FIFO
and preempt narration. Narration resumes from the beginning of the last
confirmed sentence after the alert queue drains; a new narration replaces
the old narration. Existing blocking patrol speech retains FIFO order.

TTS commands retain the full `audio_url` for compatibility and add `segments`
(text and audio_url), `resume_policy=sentence`, and optional `output_targets`
using `nx`, `3588` and `3588_bluetooth`. A dedicated Bluetooth request never
silently selects another speaker. Paused narration remains `running` with
`response_payload.phase=paused_for_alert`, sentence index and confirmed
playback position. Text narration bypasses the aggressive alert gain/hard
clipping filter. Bluetooth-only narration waits up to 30 seconds for an
unavailable output, preserving the sentence position rather than reporting
a false successful playback.

## Wi-Fi AP Coexistence

The MT7663 USB device shares Wi-Fi and Bluetooth hardware. For Bluetooth
playback, the deployed AP uses non-DFS 5 GHz channel 36 at 20 MHz, retaining
the existing SSID, credentials and Ethernet bridge. A 2.4-GHz-only client
cannot use this profile. The independent wired NX-to-3588 link is retained.

The vendor AP monitor restores its own template and may choose a random
2.4 GHz channel at startup. The managed hostapd `ExecStartPre` hook reapplies
`/home/firefly/dogrobot-runtime/conf/radio-coexistence.json` when present.
Installing the hook alone does not select a band or restart the hotspot.

```sh
ssh 3588 'sudo bash /home/firefly/dogrobot-runtime/scripts/install-radio-coexistence.sh'
ssh 3588 'sudo python3 /home/firefly/dogrobot-runtime/scripts/configure-radio-coexistence.py --country CN --channel 36'
```

The second command previews only nonsecret radio parameters. To apply over
the wired management link, run the job independently of the SSH session:

```sh
ssh 3588 'sudo systemd-run --unit=roamerx-radio-coexistence-apply --collect --property=Type=oneshot --property=TimeoutStartSec=180 /usr/bin/python3 /home/firefly/dogrobot-runtime/scripts/configure-radio-coexistence.py --apply --country CN --channel 36 --rejoin-timeout 60'
ssh 3588 'sudo journalctl -u roamerx-radio-coexistence-apply.service --no-pager -n 30'
```

Set the actual operating country, rather than copying `CN` for a different
location. The change backs up hostapd credentials in a root-only runtime
directory. It temporarily pauses only the vendor AP watchdog so a planned
restart does not trigger its shared-chip GPIO reset. If the AP fails or a
previously occupied hotspot has no client return within the deadline, the
previous hostapd configuration/profile is restored. The watchdog resumes on
normal completion, exceptions and handled termination signals.

Speaker discovery uses Classic Bluetooth and is rejected while an audio
transport is active. Background connection failures back off by 8, 16, 32,
then at most 60 seconds. Connected output checks do not start discovery or
reconnect the device; explicit user selection resets the retry state.

Measured results and recovery notes are in
[the 2026-12-27 coexistence report](BLUETOOTH_WIFI_AP_COEXISTENCE_20261227.md).
