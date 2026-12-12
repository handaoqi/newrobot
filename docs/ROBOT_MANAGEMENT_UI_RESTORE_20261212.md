# Robot Management UI Recovery, 2026-12-12

## Version Findings

The live server uses `/opt/roamerx/current/frontend/dist`, currently under
release directory `20260912_scene_code_mvp`. The directory name does not
identify the deployed frontend version: its entry was rebuilt on December 12.
The module configuration still calls the release `v1.0.0`.

Before recovery, `index-d78467b6.js` loaded `RobotsPage-30cc0e56.js`
(29,759 bytes). That page lacked the IMU row, camera/RealSense settings and
preview links, and the entry had no RealSense route. November's bundles
remained on disk but were no longer selected. The active build source at
`/opt/roamerx/source/platform/frontend` also lacked those additions.

The backend retained camera/RealSense settings and capability endpoints,
persisted settings, and the `imu_cross_check` status field. Authenticated,
read-only requests to the running API confirmed HTTP 200 for robot detail,
status, camera settings and RealSense settings.

Relevant canonical history:

- `3478b02`: camera/RealSense settings, command integration and five views.
- `227b980`: expose IMU cross-check through robot status serialization.
- `32f2461`: synchronized infrared views and native fullscreen.
- `c28279b`, `c492361`: query and persist device model/profile information.

## Recovery Scope

Use a local snapshot of the current cloud build source as the base. Restore
the canonical robot-management page and its camera/RealSense dependencies;
add the settings API functions, preview routes, enabled module IDs and
five-view layout build plugin. Install the matching Lucide dependency in the
build manifest. Allow setting action buttons to wrap on narrow screens.
Keep switch tracks at 40x22 pixels while respecting the tablet's larger
button hit area.

Preserve the current cloud map, route-planning and remote-development pages,
including December's map-denoising API functions. Do not publish the older
local frontend wholesale. Do not change backend code, database content,
sensor service state or nginx configuration for this recovery.

Pre-recovery source and live entry backups:
`/opt/roamerx/shared/backups/robot-management-ui-20261212T135445/`.
The backup includes checksums of the three preserved page sources.
The map page changed concurrently during recovery; its latest source was
incorporated before rebuilding. The `*-pre-publish.*` backups and checksum
list capture the immediately preceding production state, including that map
update. All three preserved page sources matched at publication.

Local staging: `.cache/robots-ui-restore-20261212/platform/frontend`.
Regression coverage: `platform/frontend/tests/camera/robot-management.spec.js`.

## Published Version And Verification

Published entry: `index-aaa5a84d.js`; robot page: `RobotsPage-b4e84d67.js`.
Live index SHA-256:
`99478f9b247aba8922a6560f2aea6f5afc17bb17a04b2bc23123c08ececa91e9`.
HTTP :8088 and HTTPS :443 serve the same entry. Both preview modules are
enabled, and the five-view layout endpoint contains depth, color, stereo
infrared, aligned depth and point-cloud panels.

The affected source files, dependency manifest/lockfile and layout were also
updated under `/opt/roamerx/source`, so rebuilding that source retains the
restored functionality. Existing content-hashed assets and the renderer
bundle were preserved. Backend services and nginx were not restarted.

- Production frontend build passed.
- Four module-catalog and four stereo-infrared tests passed.
- Four browser scenarios passed against both the local production build and
  the public deployment, covering 1440px/390px layouts, IMU status display,
  explicit settings save, profile persistence and preview navigation.
- Desktop/mobile screenshots were inspected for switch shape and overflow.
- Running backend endpoints were checked with authenticated GET requests.

Browser control tests intercept API requests with fixtures; they do not send
configuration commands to hardware. Preview navigation and layout delivery
were verified, but live camera imagery was not qualified during this recovery.
Sensor service state and IMU calibration were left unchanged.
