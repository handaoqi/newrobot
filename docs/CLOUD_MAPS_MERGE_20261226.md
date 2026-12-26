# Cloud Maps Merge, 2026-12-26

## Source Versions

Cloud frontend source and the legacy running release have diverged. The newer
map management page is under `/opt/roamerx/source/platform/frontend`, updated
on 2026-12-22. Its default mapping mode is `rosbag_only` and it includes offline
map uploads, artifact inspection, grid denoising, and recording controls.

The frontend source under `/opt/roamerx/current/frontend` contains an older
map management page. Use the canonical source directory when comparing or
merging the newer map workflow.

Commit `2f80a0a` incorporated the newer cloud frontend and the deployed backend
additions while retaining local work modes and robot controls. The canonical
local `MapsPage.vue` and `services/api.js` match the newer cloud source exactly.

`MapsPage.vue` SHA-256:

```text
4cd53e07d10a843fdb8dc5cd72bd13269b6acde4502eebf7548b7eb56de7049f
```

## Recording Contract

The default page action posts to `/api/robots/{id}/mapping/rosbag/start/` with
`map_name` and `label`. Stopping posts `reason: operator_stop` to
`/api/robots/{id}/mapping/rosbag/stop/`.

The backend creates `mapping.rosbag_start` and `mapping.rosbag_stop` commands.
Edge dispatches them to `MappingAdapter.rosbag_start` and `rosbag_stop`.
Recording uses the existing recorder independently from the SLAM workflow.
The status endpoint retains the confirmed final duration after stopping.

The follow-up verification commit preserves the existing web terminal helper
exports that were dropped by the cloud source import, and adds API and browser
regressions for recording without starting SLAM. Migration 0100 records the
new command choices so the model and migration history remain consistent.

## Verification

- Frontend production build completed successfully.
- All 209 frontend unit checks passed.
- All 31 map and work-mode backend checks passed.
- All 72 selected Edge mapping and recording checks passed.
- Browser recording start/stop checks passed at 1440px and 390px.
- Migration generation checks reported no pending changes.

Browser requests and backend tests used isolated fixtures. No physical
recording, mapping, posture change, or navigation command was sent to the robot.
