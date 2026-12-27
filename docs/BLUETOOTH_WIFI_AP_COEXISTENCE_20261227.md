# Bluetooth Playback And AP Coexistence, 2026-12-27

## Observed Topology

- RK3588 uses USB MediaTek `0e8d:7663`: Bluetooth interfaces 0/1 and Wi-Fi
  interface 2. Drivers are the managed `btusb` and vendor
  `wlan_mt7663_usb`, on kernel `5.10.160-rt78-preempt`.
- The AP was `ap0`, channel 6 / 2437 MHz / 20 MHz, bridged to `eth0` by
  `br0=192.168.234.1/24`. NX management reaches this bridge over Ethernet.
- The selected TG-117 speaker uses A2DP/SBC. The serial charge-pile Bluetooth
  module is separate and was not changed.
- Client `192.168.234.61` advertised 5 GHz operating classes and rejoined the
  5 GHz AP during validation. Other 2.4-GHz-only clients need another AP;
  this single-AP profile does not provide simultaneous dual-band coverage.

## Evidence And Cause Boundaries

Hostapd recorded client disassociations at 13:10, 13:20, 13:33, 13:40 and
13:42. Bluetooth separately recorded failed connection attempts roughly
every 15 seconds at 13:15-13:17. Their times do not establish that every
AP interruption was caused by a Bluetooth reconnect.

Confirmed concurrent risks were shared 2.4 GHz radio airtime, no application
guard against discovery during playback, and repeated failed speaker
connection attempts without exponential backoff.

USB device power control was already `on`, and btusb autosuspend was `N`.
The Wi-Fi firmware configuration contained `CoexModeCtrl=1` and
`CoexIsoCtrl=35`; these opaque vendor settings were left unchanged. No
USB/HCI reset was found in the inspected post-boot incident window.
Vendor station statistics returned zero counters and placeholder -110 dBm;
those values were not treated as evidence of actual received signal quality.

The vendor `/usr/local/bin/robot_ap_run.sh` restores a backup configuration
and randomly selects 1/6/11 at startup if STA has no channel. It also resets
GPIO 35 when the AP interface looks unhealthy; that reset can affect both
radios. A one-time edit of hostapd.conf would not survive this startup path.

## Applied Changes

1. Moved the existing AP to channel 36 / 5180 MHz / 20 MHz, with country
   configured as CN for the actual operating location. SSID, WPA settings,
   credentials, bridge address and wired management routing were preserved.
2. Installed a managed hostapd startup hook that reapplies the saved radio
   profile after the vendor template step. The hook is inert without a
   deliberately created profile.
3. Added a guarded migration utility: root-only backups, exclusive operation
   lock, wired-carrier preflight, temporary vendor-watchdog suspension,
   AP/client rejoin checks and rollback on failure. SIGINT/SIGTERM enter
   normal rollback/cleanup handling.
4. Bluetooth discovery now uses BR/EDR only and rejects scans while an audio
   transport is active. Failed automatic reconnection uses persistent
   8/16/32/60-second backoff, capped at 60 seconds. Explicit selection and
   successful connection clear retry state.

Only hostapd was restarted for the radio migration. PulseAudio, the robot's
motion stack and the existing audio playback scheduler were not restarted.
The change was run as a transient systemd job so an AP client disconnect
could not terminate the migration job.

The AP restart began at 14:18:06 CST. The prior client associated and
completed authentication at 14:18:29; the job returned success, and the
vendor watchdog resumed. The Bluetooth speaker remained connected.

Configuration/profile backup:

```text
/home/firefly/dogrobot-runtime/data/radio-coexistence/backups/20261227T061806-1798352286871796802/
```

Do not publish that directory: hostapd backups contain the original Wi-Fi
credential. No credential was added to the repository or diagnostic output.

## Validation

The test used the same AP client, ICMP payload of 1200 bytes at 0.2-second
intervals, and a 25-second 48 kHz stereo silent PCM stream sent to the real
A2DP sink. Silence exercised the playback transport without a speech or
music broadcast. Tests were sequential, not a randomized RF benchmark;
client sleep state and the ambient radio environment were not controlled.

| AP / audio condition | Packets | Loss | Mean RTT | Max RTT | Duplicates |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2.4 GHz / A2DP active | 100 | 1% | 339.235 ms | 2676.317 ms | 1 |
| 2.4 GHz / idle | 100 | 0% | 269.155 ms | 2035.968 ms | 4 |
| 5 GHz / A2DP active | 100 | 0% | 87.484 ms | 410.897 ms | 0 |
| 5 GHz / extended A2DP active | 300 | 0% | 119.936 ms | 1650.760 ms | 0 |

Both A2DP test players completed with exit code 0. During 5 GHz playback,
an actual helper scan request was rejected before discovery;
`org.bluez.Adapter1.Discovering` remained false, while the AP remained
enabled with the client associated. Hostapd/Bluetooth logs had no new
disconnect entries after the migration in this short observation window.

The extended check began at 14:21:37 CST and used a 65-second silent stream;
300 probes ran over 61.620 seconds. The player also completed successfully.
At 14:24:11 the AP still reported 5180 MHz, one associated client, and an
online A2DP speaker; the AP watchdog was running and no new AP/Bluetooth
disconnect logs had appeared since 14:18:30. The 1.65-second RTT outlier
shows that zero packet loss does not establish a bounded-latency link.

Tests cover credential-preserving rendering, country/channel input validation,
duplicate/multi-BSS rejection, occupied-AP rejoin gating, rollback with and
without an older profile, idempotent startup reapplication, watchdog cleanup,
reconnection backoff and scan/playback exclusion.
The final focused run passed 39 tests. Shell syntax and `git diff --check`
also passed.

The vendor driver still reported country `00` through both `iw reg get`
and `/proc/net/wlan/country` after hostapd's CN request and a standard
`iw reg set CN`. Actual AP frequency and HT20 operation were verified;
vendor regulatory-domain readback was not fixed by this work.

## Recovery And Remaining Checks

An unsuccessful apply automatically restores both the prior profile state
and original hostapd file, restarts hostapd, and resumes the watchdog.
The backup directory retains the exact pre-migration configuration for
operator recovery. Before a manual radio recovery, retain wired access and
coordinate with the AP watchdog; restarting/resetting the shared USB device
would interrupt both Bluetooth and Wi-Fi.

The results demonstrate a working mitigation for this concurrency case,
not proof that every historical disconnect shared one cause. The previous
whole-machine reset/cloud-presence outage is a separate investigation.
Long-duration playback, high-rate application traffic, distance and wall
penetration need on-site qualification. Silent-stream tests do not establish
subjective speaker sound quality or multi-speaker acoustic synchronization.

## Follow-up: 1.65-second RTT Spike

The measured outlier is an ICMP round-trip time to the AP client, not a
measurement of Bluetooth codec or application audio-buffer delay.

Additional read-only checks found:

- DHCP identifies this client as Android (`android-dhcp-11`). The AP cannot
  inspect or change the client's battery/Wi-Fi sleep policy remotely.
- The wired NX-to-3588 reference returned 30/30 probes: mean 0.278 ms,
  maximum 0.659 ms. This narrows the affected path to the Wi-Fi/client leg.
- During a separate sample, RK3588 CPU idle was 72-80%, with no I/O wait.
  This sample does not exclude an earlier transient scheduling stall.
- Six-second captures on AP egress and Ethernet found no UDP multicast in
  that window. Cumulative driver counters alone do not demonstrate an
  ongoing multicast flood. The vendor radio counters are not sufficient
  to distinguish per-frame retries from client wake latency.
- The deployed kernel has `CONFIG_NET_SCHED` disabled. FQ-CoDel/CAKE `tc`
  commands cannot supply queue management on this kernel as deployed.

Recommended resolution sequence:

1. Repeat real application RTT/p99 and command-age measurements with the
   Android display on/off, application foreground/background, and battery
   saver disabled. Give the operator application unrestricted battery
   access where supported. A repeatable state-dependent spike implicates
   client policy; it must not be inferred from one large ping alone.
2. A native Android controller can evaluate a platform-supported low-latency
   Wi-Fi lock with a foreground service, subject to Android foreground and
   screen requirements. A browser wake lock does not grant this Wi-Fi lock
   or guarantee radio scheduling. Keepalive traffic may help diagnosis but
   is not a latency bound.
3. If spikes persist with an awake client, measure channel occupancy,
   retry counters with a supported driver/monitor radio, and application
   offered load. Validate another permitted non-DFS 5 GHz channel. An
   optional `dtim_period=1` versus the existing 2 is an A/B experiment for
   wake/broadcast latency, not a validated fix for a 1.65-second outlier.
4. If delay follows load, bound video/map uploads and isolate the operator
   AP from unnecessary backbone flooding. Apply a multicast filter only
   after confirming the relevant flows and preserving required joins.
   Queue management requires a supported kernel or a separate AP/router;
   changing an opaque vendor queue parameter is not equivalent to SQM.
5. For control that requires bounded latency, use the existing wired link
   or qualify a separate Wi-Fi radio/AP. Command-age deadlines, rejection
   of expired commands and the existing safe-stop path must remain the
   authority; average ping improvements cannot justify executing late
   movement commands.

These client-state and channel/load experiments were not performed by
remotely changing the Android device. The outlier is therefore still a
qualification item, rather than a confirmed and repaired client-sleep fault.
