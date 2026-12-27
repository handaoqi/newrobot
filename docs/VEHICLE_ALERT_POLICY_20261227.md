# Vehicle Detection And Alert Policy

## Detection And Confirmation

Normal patrol remains 2 Hz. The existing person-following mode may use its
separate 5 Hz setting. One model inference recognizes bicycle, motorcycle,
car, truck, person, and the COCO animal species; animal labels remain intact
and are grouped as animals for display. Only the four vehicle classes alert.

A target alerts as soon as three distinct source frames identify that same
track within an inclusive rolling three-second window. Hits need not be
consecutive. Neither a missed frame nor another vehicle contributes to that
track's count. No stationary dwell gate is imposed: a detected vehicle is
not by itself proof of illegal parking. New event titles say detection alert.

Detection continues after alerts. Each vehicle has its own 300-second repeat
deadline. After it expires, a current three-hit window is required before a
new event, fresh snapshot and voice command are emitted. Missing targets do
not generate periodic alerts. Classes may stabilize by confidence voting
without changing identity or restarting the repeat deadline.

## Tracking

Background optical flow and RANSAC estimate camera translation, rotation and
scale, excluding detected objects. Valid estimates transform the track
predictions before Kalman prediction and global one-to-one assignment.
Geometric and color-appearance gates reject incompatible matches. People
and animals cannot take a vehicle identity. Invalid/textureless/large-motion
estimates are rejected; only gated geometric/appearance association remains.

Tracks are retained for up to 30 seconds after disappearance. This covers
short occlusion, not cross-patrol reidentification or license-plate identity.
A new service session or a long absence creates new track IDs. No navigation,
stop, posture, camera calibration or map control action is introduced.

## Delivery And Compatibility

`DetectionPayload` adds optional `alert_instance_id` (UUID), `confirmed_frames`,
`confirmation_window_seconds`, and `reminder_sequence`. New pending alerts
and JPEG evidence are stored atomically in a SQLite outbox next to the
telemetry log. A separate worker uploads and retries with the same instance
ID. Missing uploaded evidence is a failed delivery, retaining the local JPEG.
The outbox is bounded at 500 pending entries; full/storage failures reject
new enqueues, report degraded health and allow a later confirmed observation
to retry. Already-persisted alerts are not discarded.

The server derives the existing unique event UUID from robot ID and instance
UUID. Retries return the same event. Independent targets and later reminder
instances bypass the legacy robot-wide 10-second merge. A new instance gets
one audio command, deduplicated by event UUID; failed synthesis is retried by
the outbox instead of acknowledging an event without its enabled voice alert.
Legacy payloads retain their existing merge path and speech template name.
The existing `bicycle_alert` skill switch and synchronized audio player remain
compatible. Explicit person/animal/unknown classes never fall back to bicycle.

The existing realtime detection endpoint retains labels and adds category
grouping. Monitoring overlays display all six groups with their confidence
and short track IDs. Person following continues to accept only person labels.

## Validation And Deployment

Automated coverage includes source-frame deduplication, nonconsecutive hits,
the three-second boundary, independent vehicles, the 300-second repeat
boundary, occlusion, class flicker, camera motion, outbox restart/retry and
snapshot retention, backend instance/voice idempotency, and six-category
desktop/mobile overlays. Temporal boundaries use deterministic timestamps;
they are not claims of a five-minute physical parking observation.

Deploy the compatible backend first, then the board and frontend. Retain
the existing 0.6 confidence, 1600 minimum box area and 2 Hz production config.
The camera model still determines recognition accuracy: night glare, distant
objects and heavy occlusion need field qualification. Use local replay
artifacts under `runtime/nx-edge/data/edge-agent/diagnostics/vehicle-policy-20261227/`
to distinguish model evidence from policy tests.

On 2026-12-27 the local full vision suite passed 107 tests, the backend audio/
monitoring/diagnostics selection passed 47 tests, and the new HTTP synthesis
failure/retry scenario passed with the six policy tests. Frontend logic passed
213 tests and six-category screenshots passed at 1440 and 390 pixels. The
isolated production frontend build excludes unrelated uncommitted page edits.
Five additional Edge alert/battery compatibility tests passed. Six-category
screenshots also passed against the deployed production address.

TensorRT replay of an existing nighttime snapshot identified a car at 0.734
confidence. Replaying observations at 0, 1 and 2 seconds with missed frames
between retained the same track ID and emitted exactly one three-hit alert.
This validates the policy/model integration for that sample, not field accuracy
for every class or a physical five-minute observation.

At deployment the robot was charging in cooling standby. Its inactive vision
service was deliberately left inactive; the updated code/configuration is
loaded when normal work resumes. Cloud backend and frontend were updated
without changing work mode, charging, motion or the audio player. Production
modules.json was preserved. Backend source and frontend entrypoint backups
are under `/opt/roamerx/shared/backups/vehicle-policy-20261227-1930/`.
