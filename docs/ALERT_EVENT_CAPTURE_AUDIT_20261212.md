# Alert Events And Scene Capture Audit, 2026-12-12

## Active Operator Alerts

The deployed cloud has five enabled alert skills. They produce three automatic
event families; obstacle stages update one incident instead of creating a new
incident at each stage.

| Trigger | Skill | Event | Scene Image |
| --- | --- | --- | --- |
| Bicycle, car or motorcycle satisfies the vision gates for 3 consecutive frames; 10-second cooldown | `bicycle_alert` | `vehicle_illegal_parking` | Save the detection frame and upload it before reporting the detection; the event receives `snapshot_url`. |
| Navigation detects an obstructed path and stops | `obstacle_detected` | `navigation_obstacle`, `DETECTED_STOP` | Queue one fresh front-camera JPEG, associated with the deterministic obstacle event ID. |
| The same obstacle remains and recovery is attempted, up to 3 attempts | `avoidance` | Same incident, `RECOVERY_ATTEMPT` | Retain the incident's initial stop image. |
| Three recovery attempts fail and the robot requests that the path be cleared | `dissuasion` | Same incident, `DISSUASION` | Retain the incident's initial stop image. |
| Fresh, noncharging battery readings are below 20% for 2 samples | `low_battery_return_charge` | `low_battery_alert` | Stop the task and publish the alert first, then queue one front-camera JPEG with the same low-battery episode/event ID. |

Low-battery episodes rearm at 25%. The legacy `low_battery_return_charge` event
name remains accepted by cloud ingestion; the current edge emits
`low_battery_alert` and does not request automatic docking in this path.

The photo diagnostic tool is an additional, manual event source. A qualifying
uploaded vehicle image creates `vehicle_illegal_parking` with source
`event_center_photo_test`. Its evidence is the supplied original/annotated
image, not a new camera capture. It does not cause robot motion or scene speech.

Person tracking/following is not an additional business alert type. Person
detections can be reported without registering an event-center alert.

## Capture And Attachment

- Camera endpoint: `http://127.0.0.1:9101/v1/snapshot/latest`, provided by the
  deployed `roamerx-bike-bot.service`.
- Low battery and obstacles share `ObstacleEvidenceManager`. The queue is
  deduplicated by event ID; image capture/upload runs outside motion-stop and
  alert publication.
- Captures have camera identity and capture time. The camera endpoint rejects
  missing or expired frames with HTTP 503, rather than returning an old frame.
- Capture makes up to three short attempts. Upload failures retain the JPEG
  and metadata in the runtime evidence spool for retry, including after restart.
- Cloud media upload attaches a snapshot to an existing event. Generic alert
  ingestion now also looks up an already-uploaded image by robot and event ID,
  covering an image arriving before its MQTT alert.
- Event-center thumbnails and detail views already render `snapshot_url`.

Sources:

- [Vision policy](../platform/bot-version-test/src/bike_bot/alert_policy.py),
  [detector](../platform/bot-version-test/src/bike_bot/detector.py), and
  [media upload](../platform/bot-version-test/src/bike_bot/telemetry.py).
- [Obstacle stages](../edge-agent/roamerx_edge/task_executor.py),
  [low-battery handler](../edge-agent/roamerx_edge/app.py), and
  [scene evidence queue](../edge-agent/roamerx_edge/obstacle_evidence.py).
- [Cloud registration and media association](../platform/backend/monitoring/services/alert_service.py).

## Diagnostic Alert Messages

The edge also emits these `alert.event` diagnostics:

- `slam_diverged`: active mapping reports SLAM divergence.
- `localization_lost`: localization loss passes the configured sample gate.
- `ndt_degraded`: NDT consistency degrades without a healthy RTK anchor suppressing it.
- `lio_motion_anomaly`: localization policy reports implausible LIO motion.
- `lio_absolute_disagreement`: LIO disagrees with an absolute reference.
- `imu_cross_check_mismatch`: sustained disagreement between IMU streams.
- `localization_recovery_failed`: configured recovery attempts are exhausted.

These are currently filtered by `should_register_edge_alert`, so they do not
create new event-center incidents and have no scene-capture hookup. Older
database rows for some of these names predate the current registration policy.
This audit does not enable these diagnostic types as new business alarms.

## Verification

- Read the deployed five enabled `AlertSkillBinding` records and inspected all
  automatic/manual event creation paths.
- On 2026-12-12 before deployment, all 21 vehicle alerts had an image; the one
  low-battery alert had no image. The new hookup applies to future events.
  A current photograph was not assigned to that historical alert.
- Live camera capture at 15:53:47 CST returned HTTP 200, `image/jpeg`,
  1280x720, 110849 bytes, camera `front`, frame age 241.5 ms. The image was
  opened and visually checked: `/tmp/roamerx-alert-capture-check.jpg`.
- Edge tests cover stopping/publishing before low-battery evidence scheduling,
  scheduling failure isolation, per-event deduplication, upload retry and
  preserving the episode ID. Existing obstacle tests cover the initial image
  and recovery escalation.
- Cloud tests cover both image/alert arrival orders and duplicate low-battery
  ingestion. Vision tests cover JPEG responses, rejection of unavailable
  frames and the three-frame/cooldown gate.
- No live low-battery episode, obstacle recovery or synthetic production alert
  was triggered during verification.

Capture availability depends on a healthy camera. A camera outage cannot
produce a contemporaneous scene image; the system must report failure rather
than substitute an unrelated or historical picture.
