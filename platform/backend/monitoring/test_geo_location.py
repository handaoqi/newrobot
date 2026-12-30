import math
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import MapData, MapDisplayGeoreference, Robot, RobotStatusLatest
from .services.alert_service import AlertService
from .services.alert_satellite_service import render_satellite, satellite_zoom
from .services.event_location_service import freeze_location
from .services.geo_location_service import EARTH_RADIUS_M, fit_reference, location_for_status, reference_for_robot


class GeoLocationTests(TestCase):
    def setUp(self):
        self.robot = Robot.objects.create(code="GEO-01", name="Geo")
        self.map = MapData.objects.create(name="indoor", robot=self.robot, coordinate_mode="local_only")
        self.version = f"legacy-mapdata-{self.map.pk}"
        self.when = timezone.now()
        self.point = {"latitude": 31.2, "longitude": 121.4, "sampled_at": self.when.timestamp(),
                      "coordinate_system": "WGS84", "source": "slam", "status": "valid", "accuracy_m": None,
                      "map_version": self.version, "calibration_version": "cal-one"}
        self.anchors = [{"x": x, "y": y, "latitude": 31 + math.degrees(y/EARTH_RADIUS_M),
                         "longitude": 121 + math.degrees(x/(EARTH_RADIUS_M*math.cos(math.radians(31))))}
                        for x, y in [(0, 0), (20, 0), (0, 20), (20, 20)]]

    def test_calibration_preserves_navigation_and_is_version_bound(self):
        reference = fit_reference(self.anchors, self.map.pk, self.version)
        self.assertLess(reference["max_residual_m"], .01)
        self.assertIsNone(reference["accuracy_m"])
        MapDisplayGeoreference.objects.create(map_data=self.map, map_version=self.version, reference=reference)
        self.robot.current_map_id, self.robot.current_map_version = str(self.map.pk), self.version
        self.assertTrue(reference_for_robot(self.robot)["available"])
        self.robot.current_map_version = "next-version"
        self.assertFalse(reference_for_robot(self.robot)["available"])
        self.map.refresh_from_db()
        self.assertEqual(self.map.coordinate_mode, "local_only")
        self.assertEqual(self.map.origin, [])
        self.assertEqual(self.map.description, "")

    def test_calibration_rejects_bad_geometry_residual_and_coordinate_data(self):
        for anchors in [self.anchors[:2], [self.anchors[0]]*3,
                        [{**a, "y": 0} for a in self.anchors[:3]],
                        [{**a, "x": a["x"]*10} for a in self.anchors],
                        [{**self.anchors[0], "latitude": float("nan")}, *self.anchors[1:]]]:
            with self.subTest(anchors=anchors), self.assertRaises(ValueError):
                fit_reference(anchors, self.map.pk, self.version)

    def test_only_rtk_maps_reuse_a_locked_wgs84_navigation_origin(self):
        import json
        self.map.description = json.dumps({"gnss_origin_yaml": "alignment_locked: true\norigin_latitude: 31\norigin_longitude: 121\n"})
        self.map.save()
        self.robot.current_map_id, self.robot.current_map_version = str(self.map.pk), self.version
        self.assertFalse(reference_for_robot(self.robot)["available"])
        self.map.coordinate_mode = "rtk_fixed"
        self.map.save()
        self.assertTrue(reference_for_robot(self.robot)["available"])
        MapDisplayGeoreference.objects.create(map_data=self.map, map_version=self.version, enabled=False)
        self.assertFalse(reference_for_robot(self.robot)["available"])

    def test_rotated_translated_calibration_inverts_back_to_control_coordinates(self):
        angle = math.pi / 3
        anchors = [{**point, "x": math.cos(angle)*point["x"] - math.sin(angle)*point["y"] + 30,
                    "y": math.sin(angle)*point["x"] + math.cos(angle)*point["y"] - 12} for point in self.anchors]
        reference = fit_reference(anchors, self.map.pk, self.version)
        c, s = math.cos(reference["enu_to_map_yaw"]), math.sin(reference["enu_to_map_yaw"])
        for point in anchors:
            dx, dy = point["x"] - reference["map_offset_x"], point["y"] - reference["map_offset_y"]
            east, north = c*dx + s*dy, -s*dx + c*dy
            lat = reference["origin_latitude"] + math.degrees(north/EARTH_RADIUS_M)
            lon = reference["origin_longitude"] + math.degrees(east/(EARTH_RADIUS_M*math.cos(math.radians(reference["origin_latitude"]))))
            self.assertAlmostEqual(lat, point["latitude"], places=7)
            self.assertAlmostEqual(lon, point["longitude"], places=7)

    def test_status_expires_without_fabricating_module_or_cell_coordinates(self):
        latest = RobotStatusLatest.objects.create(robot=self.robot, sampled_at=self.when,
            raw_payload={"geo_location": {"selected": self.point}})
        self.assertEqual(location_for_status(latest)["selected"]["status"], "valid")
        with patch("monitoring.services.geo_location_service.timezone.now", return_value=self.when + timezone.timedelta(seconds=40)):
            geo = location_for_status(latest)
        self.assertEqual(geo["selected"]["status"], "historical")
        for source in ["cellular", "module_gnss"]:
            self.assertNotIn("latitude", geo["sources"][source])

    def test_delayed_vehicle_keeps_onboard_snapshot_and_never_uses_latest_cloud_pose(self):
        occurred = self.when - timezone.timedelta(hours=2)
        point = {**self.point, "sampled_at": occurred.timestamp()}
        context = {"captured_at": occurred.isoformat(), "geo_location": point}
        RobotStatusLatest.objects.create(robot=self.robot, sampled_at=self.when,
            raw_payload={"alert_location": {"captured_at": self.when.isoformat(), "geo_location": {**self.point, "latitude": 40}}})
        args = dict(location="park", reported_at=self.when, camera_id="front", stream_id="front", frame_width=640, frame_height=480)
        detection = {"type": "vehicle_illegal_parking", "event_time": occurred.isoformat(),
                     "alert_instance_id": str(uuid.uuid4()), "navigation_context": context}
        event, _ = AlertService.ingest_telemetry_bicycle_detection(self.robot, detection, **args)
        self.assertEqual(event.raw_detection["navigation_context"]["geo_location"]["latitude"], 31.2)
        self.assertEqual(event.raw_detection["navigation_context"]["satellite_map"]["status"], "pending")
        detection["navigation_context"]["geo_location"]["latitude"] = 50
        retried, created = AlertService.ingest_telemetry_bicycle_detection(self.robot, detection, **args)
        self.assertFalse(created)
        self.assertEqual(retried.raw_detection["navigation_context"]["geo_location"]["latitude"], 31.2)

    def test_historical_evidence_retains_time_and_invalid_coordinates_do_not_schedule_imagery(self):
        old = {**self.point, "sampled_at": self.when.timestamp() - 200}
        frozen = freeze_location({"captured_at": self.when.isoformat(), "geo_location": old}, self.when)
        self.assertEqual(frozen["geo_location"]["status"], "historical")
        self.assertEqual(frozen["geo_location"]["sampled_at"], old["sampled_at"])
        old["latitude"] = float("nan")
        self.assertNotIn("satellite_map", freeze_location({"captured_at": self.when.isoformat(), "geo_location": old}, self.when))

    def test_coarse_position_uses_wider_imagery(self):
        coarse = {**self.point, "source": "cellular", "accuracy_m": 3000}
        self.assertLess(satellite_zoom(coarse), 15)
        from PIL import Image
        with patch("monitoring.services.alert_satellite_service._fetch_tile", return_value=Image.new("RGB", (256, 256), "green")) as fetch:
            self.assertEqual(render_satellite(coarse, self.when.isoformat()).size, (640, 384))
            self.assertTrue(all(call.args[2] == satellite_zoom(coarse) for call in fetch.call_args_list))

    def test_authenticated_api_save_read_disable_and_unconfigured_results(self):
        client = APIClient()
        url = f"/api/maps/{self.map.pk}/display-georeference/"
        self.assertIn(client.get(url).status_code, (401, 403))
        client.force_authenticate(get_user_model().objects.create_user(username="geo"))
        response = client.put(url, {"anchors": self.anchors, "map_version": self.version}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(client.get(url).data["available"])
        self.assertEqual(client.delete(url).status_code, 200)
        self.assertFalse(client.get(url).data["available"])
        with patch("urllib.request.urlopen") as external:
            response = client.get(f"/api/robots/{self.robot.pk}/geo-location/")
            self.assertEqual(response.data["sources"]["cellular"]["status"], "no_free_resolver")
            external.assert_not_called()

    def test_device_modem_and_provider_failures_survive_the_api_without_coordinates(self):
        client = APIClient()
        client.force_authenticate(get_user_model().objects.create_user(username="modem-geo"))
        RobotStatusLatest.objects.create(robot=self.robot, sampled_at=self.when, raw_payload={
            "geo_location": {"sources": {
                "module_gnss": {"source": "module_gnss", "status": "no_coordinates"},
                "cellular": {"source": "cellular", "status": "credentials_required", "provider": "opencellid"},
            }, "selected": {"status": "unavailable", "source": None}},
        })
        response = client.get(f"/api/robots/{self.robot.pk}/geo-location/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["sources"]["module_gnss"]["status"], "no_coordinates")
        self.assertEqual(response.data["sources"]["cellular"]["provider"], "opencellid")
        self.assertNotIn("latitude", response.data["selected"])

    def test_country_city_and_refresh_evidence_survive_status_normalization(self):
        client = APIClient()
        client.force_authenticate(get_user_model().objects.create_user(username="place-geo"))
        description = {"status": "valid", "coordinate_key": "31.200,121.400", "country": "China",
                       "city": "Shanghai", "district": "Pudong", "provider": "google"}
        point = {**self.point, "source": "cellular", "lookup_at": self.when.timestamp() - 1800,
                 "refresh_interval_seconds": 3600, "refresh_policy": "stationary"}
        RobotStatusLatest.objects.create(robot=self.robot, sampled_at=self.when,
            raw_payload={"geo_location": {"description": description, "selected": point,
                                          "sources": {"cellular": point}}})
        response = client.get(f"/api/robots/{self.robot.pk}/geo-location/")
        self.assertEqual(response.data["description"], description)
        self.assertEqual(response.data["selected"]["status"], "valid")
        self.assertEqual(response.data["selected"]["refresh_interval_seconds"], 3600)
        self.assertEqual(response.data["selected"]["lookup_at"], point["lookup_at"])
