# Event Location Evidence

Event center incidents can carry a frozen `navigation_context`. The Edge
captures it at the time of an alert or initial obstacle stop. Low-battery
handling captures it before force-exit clears the route. The status stream
also supplies this evidence for vehicle incidents reported through camera
telemetry; ingestion only correlates samples within three seconds.

During navigation the snapshot contains the execution's map and route names,
fresh map-frame pose, nearest waypoint and distance, and the dispatched
target's A-to-B segment. Segment progress uses projection onto that segment,
so a crossing/return route cannot silently select another overlapping segment.
Stale or invalid localization produces no waypoint or segment estimate.
Repeated obstacle stages and vehicle reports retain the incident's first
location. Viewing an old event never consults the robot's current position.

The event API exposes `location_description`, `satellite_map_url` and
`navigation_context`. Missing evidence returns empty strings/objects. The
event center displays these fields in both the list and detail view. Scene
camera images are separate; missing images have no stock-picture fallback.
Satellite attachments support full-screen preview and polling while pending.

## RTK Satellite Images

Only finite WGS84 coordinates with a valid fix quality and a sample age of at
most three seconds are accepted. Cached RTK arrival timestamps are aged again
at alert time. The cloud checks that the location snapshot matches event time
within five seconds and rejects stale received timestamps too.

The device worker runs an independent satellite thread. Pending jobs are stored
with the event, survive restarts, and never perform network I/O under ingestion
transactions or on the robot's control path. The renderer uses the existing
Esri World Imagery endpoint at zoom 18, saves a 640x384 PNG with a fix marker,
coordinates, event timestamp and imagery attribution. It uses WGS84/Web Mercator
without a GCJ02 offset. Only the trusted provider endpoint is requested.

Images are saved under `MEDIA_ROOT/alert-satellites/<event UUID>.png`. Updates
lock and re-read event JSON after downloading to preserve concurrent obstacle
stages and camera uploads. Failures retry up to three times with delays, then
remain unavailable with an empty public image URL. Historical events without
event-time evidence are left blank. The imagery is a basemap at the event's
saved coordinates, not a live satellite photograph taken at the alert time.

## Verification

- Edge: `PYTHONPATH=edge-agent python3 -m pytest edge-agent/tests/test_alert_location.py edge-agent/tests/test_app_localization_recovery.py edge-agent/tests/test_obstacle_evidence.py -q`.
- Cloud: `python3 manage.py test monitoring.test_event_location monitoring.test_obstacle_evidence monitoring.tests.MonitoringApiTests --noinput`.
- UI: `npx playwright test --config playwright.events.config.js` (1440px/390px).
- Set `EVENT_SATELLITE_TEST_IMAGE` to a generated real satellite PNG for visual
  review; tests otherwise use an embedded image and do not depend on networking.
- A real Esri image was rendered on the cloud in an isolated temporary checkout.
  No synthetic production incident or motion command was created.

Alert registration and cooldown policies are unchanged. This applies to the
existing event-center incidents: vehicles, navigation obstacles and low battery.
No database schema change or historical-location backfill is required.
