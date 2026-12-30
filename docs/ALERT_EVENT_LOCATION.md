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

Geographic alerts also freeze `geo_location`, `geo_description` and
`geo_location_description`: the country/city/district, reference street and
number, nearby places returned by the address provider, lookup time and
position accuracy. Descriptions must match the position's coordinate grid.
Navigation and geographic text are joined into `location_description`;
coarse cellular addresses remain nearby references. No external lookup runs
in the event transaction. The camera outbox captures the same local Edge
snapshot when queuing evidence, preserving it across offline retries.

On 2026-12-30 the deployed cloud ingestion and serializer were verified using
the robot's actual location snapshot inside a rolled-back transaction. A
duplicate retained the original address; the event and alert-counter changes
were rolled back after verification. No verification alarm remains in the
production event center.

## Default AMap Hybrid Images

Only finite WGS84 coordinates with a valid fix quality and a sample age of at
most three seconds are accepted. Cached RTK arrival timestamps are aged again
at alert time. The cloud checks that the location snapshot matches event time
within five seconds and rejects stale received timestamps too.

The device worker runs an independent satellite thread. Pending jobs are stored
with the event, survive restarts, and never perform network I/O under ingestion
transactions or on the robot's control path. When AMap is configured, the
renderer defaults to AMap satellite imagery with the complete transparent
Chinese road/POI layer. It saves a 640x384 PNG with the saved fix, accuracy ring,
WGS84 coordinates, capture time, reference street address and attribution.
`coord-convert` converts WGS84 to GCJ02 for AMap placement; saved evidence stays
WGS84. Esri remains an explicitly labeled fallback when AMap configuration is
disabled or absent. Only fixed provider endpoints are requested.

AMap images are saved under
`MEDIA_ROOT/alert-satellites/<event UUID>-amap-hybrid-v1.png`. Updates
lock and re-read event JSON after downloading to preserve concurrent obstacle
stages and camera uploads. Failures retry up to three times with delays, then
remain unavailable with an empty public image URL. Historical events without
event-time evidence are left blank. The imagery is a basemap at the event's
saved coordinates, not a live satellite photograph taken at the alert time.

The independent worker resolves frozen coordinates using the existing AMap JS
credentials, the vendor's `rsv3` service and a fixed JSONP callback. Responses
are parsed as JSON without executing JavaScript. Credentials and request URLs
never enter event evidence or error messages. Address results are cached for
one hour at queried coordinates. Attachment metadata stores provider, mode,
address and its derived `location_description`; the serializer prefers this
description once ready. Original captured descriptions, coordinates, camera
images and review state are retained. Polling refreshes the displayed address
without clearing operator notes.

On 2026-12-30 six existing alerts with real event-time coordinates were queued
for AMap attachments. Their original image files remain, previous attachment
metadata is retained, and original contexts were backed up privately at
`/opt/roamerx/shared/backups/event-amap-20261230/event-contexts.before.json`.
Events without saved geographic evidence remain blank. No verification alarm
or physical motion was introduced.

Chinese and Latin labels require Noto Sans CJK. Docker installs
`fonts-noto-cjk`; the legacy cloud uses
`/opt/roamerx/shared/fonts/NotoSansCJK-Regular.ttc`. `ALERT_MAP_FONT` can select an
equivalent font containing both character sets. Python requires
`coord-convert==0.2.1`.

Final production verification confirmed all six AMap attachments are ready,
each PNG is nonblank and 640x384, and every original context field outside the
map attachment is unchanged. Desktop and mobile browsers displayed the actual
AMap address and image, including fullscreen open/close. Camera media remains
separate. The production backup includes `verification-complete.json`.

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
