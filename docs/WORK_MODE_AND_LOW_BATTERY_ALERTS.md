# Work Modes And Low-Battery Alerts

## Operator Controls

The robot management work-mode indicator has a separate mode button. The
display name for `cooling_standby` is "省电待机"; the other mode is `normal`.
The existing charging button remains independent of that mode button.

- Entering standby terminates the current patrol and continuous-loop session,
  stops its recording, confirms motion has stopped, and applies standby services.
  Active mapping must be ended first.
- Disconnecting charging leaves the robot in standby. The legacy
  `charge.stop` option `restore_normal` cannot restore normal services.
- Selecting normal work disconnects requested/active charging, confirms that
  charging stopped, then restores normal services. It does not stand up, leave
  the dock, or resume a previous patrol automatically.
- Confirmed charging enters standby. Automatic charging uses a strict battery
  threshold below 20%, subject to the existing idle/contact checks. Automatic
  stopping requires three confirmed samples above 95% and retains standby.
- Restarting Edge preserves the stored work mode. Standby prevents new patrol,
  navigation and motion-start commands from waking normal workloads.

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
