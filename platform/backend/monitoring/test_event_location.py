from copy import deepcopy
import tempfile
import uuid
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIRequestFactory

from .models import InspectionEvent, PatrolTask, Robot, RobotStatusLatest, TaskExecution
from .serializers import EventSerializer
from .services.alert_service import AlertService
from .services.alert_satellite_service import capture_pending_satellites, render_satellite
from .services.event_location_service import freeze_location, telemetry_event_location


class EventLocationTests(TestCase):
    def setUp(self):
        provider = patch('monitoring.services.alert_satellite_service.preferred_provider', return_value='esri')
        provider.start()
        self.addCleanup(provider.stop)
        self.robot = Robot.objects.create(code="LOCATION-01", name="Location")
        self.when = timezone.now()
        self.location = {
            "captured_at": self.when.isoformat(), "navigating": True, "map_name": "东区",
            "route_name": "巡检线", "location_description": "东区；距A 4.1 米；A至B航段，沿线已行 4.0 米 / 10.0 米",
            "rtk": {"latitude": 31.2, "longitude": 121.4, "quality": "fixed", "coordinate_system": "WGS84",
                    "sample_age_seconds": 0.2, "received_at": self.when.timestamp() - 0.1},
        }
        self.payload = {
            "event_id": str(uuid.uuid4()), "event_type": "low_battery_alert", "severity": "high",
            "occurred_at": self.when, "navigation_context": self.location,
            "source": {"code": "LOW_BATTERY_ALERT"}, "attributes": {"battery_percent": 19},
        }

    def test_ingestion_keeps_first_location_on_retry_and_serializes_empty_map(self):
        event, created = AlertService.ingest_edge_alert(self.robot, self.payload)
        self.assertTrue(created)
        self.assertEqual(event.raw_detection["attributes"], {"battery_percent": 19})
        self.location["location_description"] = "different location"
        duplicate, created = AlertService.ingest_edge_alert(self.robot, self.payload)
        self.assertFalse(created)
        data = EventSerializer(duplicate).data
        self.assertIn("A至B", data["location_description"])
        self.assertEqual(data["satellite_map_url"], "")

    def test_geographic_address_and_buildings_are_frozen_and_never_follow_later_robot_position(self):
        self.location.update({"geo_location": {"source": "cellular", "status": "valid", "latitude": 31.2, "longitude": 121.4,
            "coordinate_system": "WGS84", "sampled_at": self.when.timestamp(), "accuracy_m": 104.5},
            "navigation_description": "东区；巡检线", "geo_location_description": "附近参考地址：示例路10号；周边参考地点：示例研究院；基站参考精度104.5米",
            "geo_description": {"status": "valid", "coordinate_key": "31.200,121.400", "provider": "google", "formatted_address": "示例路10号",
                "road": "示例路", "street_number": "10号", "units": [{"name": "示例研究院", "address": "示例路12号", "distance_m": 169}], "api_key": "must-not-be-stored"}})
        event, _ = AlertService.ingest_edge_alert(self.robot, self.payload)
        self.location["geo_description"]["formatted_address"] = "later address"
        self.location["geo_location_description"] = "later location"
        duplicate, _ = AlertService.ingest_edge_alert(self.robot, self.payload)
        saved = EventSerializer(duplicate).data
        self.assertIn("示例路10号", saved["location_description"])
        self.assertEqual(saved["navigation_context"]["geo_description"]["units"][0]["name"], "示例研究院")
        self.assertNotIn("api_key", saved["navigation_context"]["geo_description"])
        self.location["geo_description"]["coordinate_key"] = "40.000,116.000"
        rejected = freeze_location(self.location, self.when)
        self.assertNotIn("geo_description", rejected)
        self.assertEqual(rejected["location_description"], "东区；巡检线")

    def test_historical_event_with_no_evidence_has_blank_fields(self):
        event = InspectionEvent.objects.create(robot=self.robot, title="old", location="robot current area", detected_at=self.when)
        data = EventSerializer(event).data
        self.assertEqual(data["location_description"], "")
        self.assertEqual(data["satellite_map_url"], "")
        self.assertEqual(data["navigation_context"], {})
        request = APIRequestFactory().get("/api/events/")
        self.assertEqual(EventSerializer(event, context={"request": request}).data["annotated_snapshot_url"], "")

    def test_obstacle_stages_retain_initial_location_and_satellite_state(self):
        task = PatrolTask.objects.create(robot=self.robot, name="test", route_name="route",
            scheduled_start=self.when, scheduled_end=self.when + timezone.timedelta(hours=1))
        execution = TaskExecution.objects.create(task=task, robot=self.robot)
        payload = {"obstacle_episode_id": "one", "stage": "DETECTED_STOP", "navigation_context": self.location}
        event, _ = AlertService.ingest_obstacle_stage(self.robot, execution, payload, occurred_at=self.when)
        initial = deepcopy(event.raw_detection["navigation_context"])
        payload.update(stage="RECOVERY_ATTEMPT", recovery_attempt=1)
        payload["navigation_context"] = {**self.location, "location_description": "later location"}
        updated, created = AlertService.ingest_obstacle_stage(self.robot, execution, payload, occurred_at=self.when)
        self.assertFalse(created)
        self.assertEqual(updated.raw_detection["navigation_context"], initial)
        self.assertEqual(len(updated.raw_detection["stages"]), 2)

    def test_vehicle_cooldown_merge_keeps_original_location(self):
        RobotStatusLatest.objects.create(robot=self.robot, sampled_at=self.when, raw_payload={"alert_location": self.location})
        args = dict(location="area", reported_at=self.when, camera_id="front", stream_id="front", frame_width=640, frame_height=480)
        event, _ = AlertService.ingest_telemetry_bicycle_detection(self.robot, {"type": "vehicle_illegal_parking"}, **args)
        first = deepcopy(event.raw_detection["navigation_context"])
        merged, created = AlertService.ingest_telemetry_bicycle_detection(self.robot,
            {"type": "vehicle_illegal_parking", "navigation_context": {"location_description": "later location"}}, **args)
        self.assertFalse(created)
        self.assertEqual(merged.raw_detection["navigation_context"], first)

    def test_stale_rtk_preserves_description_but_does_not_schedule_map(self):
        self.location["rtk"]["received_at"] -= 20
        frozen = freeze_location(self.location, self.when)
        self.assertIn("A至B", frozen["location_description"])
        self.assertNotIn("rtk", frozen)
        self.assertNotIn("satellite_map", frozen)
        self.assertEqual(freeze_location(self.location, self.when + timezone.timedelta(minutes=10)), {})

    def test_telemetry_correlation_is_frozen_at_ingestion_and_rejects_stale_samples(self):
        latest = RobotStatusLatest.objects.create(robot=self.robot, sampled_at=self.when,
            raw_payload={"alert_location": self.location})
        snapshot = telemetry_event_location(self.robot, self.when)
        self.assertEqual(snapshot["map_name"], "东区")
        self.assertEqual(telemetry_event_location(self.robot, self.when + timezone.timedelta(minutes=1)), {})
        latest.raw_payload = {"alert_location": {"map_name": "elsewhere"}}
        latest.save()
        self.assertEqual(snapshot["map_name"], "东区")

    @patch("monitoring.services.alert_satellite_service._fetch_tile")
    def test_satellite_attachment_preserves_concurrent_camera_and_event_updates(self, fetch):
        event, _ = AlertService.ingest_edge_alert(self.robot, self.payload)
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        changed = False

        def tile(*args):
            nonlocal changed
            if not changed:
                changed = True
                current = InspectionEvent.objects.get(pk=event.pk)
                current.raw_detection["stages"] = ["RECOVERY_ATTEMPT"]
                current.snapshot_url = "/media/camera.jpg"
                current.save()
            return Image.new("RGB", (256, 256), "#458b51")

        fetch.side_effect = tile
        with override_settings(MEDIA_ROOT=media.name, PUBLIC_BASE_URL="https://example.test"):
            self.assertEqual(capture_pending_satellites(), 1)
            event.refresh_from_db()
            self.assertEqual(event.snapshot_url, "/media/camera.jpg")
            self.assertEqual(event.raw_detection["stages"], ["RECOVERY_ATTEMPT"])
            self.assertTrue(EventSerializer(event).data["satellite_map_url"].startswith("https://example.test/media/alert-satellites/"))
            with Image.open(f"{media.name}/alert-satellites/{event.event_id}.png") as image:
                self.assertEqual(image.size, (640, 384))
                self.assertEqual(image.getpixel((325, 197)), (224, 44, 54))
            self.assertEqual(capture_pending_satellites(), 0)

    @patch("monitoring.services.alert_satellite_service._fetch_tile", side_effect=TimeoutError("offline"))
    def test_failed_imagery_retries_and_leaves_map_blank(self, fetch):
        event, _ = AlertService.ingest_edge_alert(self.robot, self.payload)
        for attempt in range(3):
            capture_pending_satellites()
            event.refresh_from_db()
            state = event.raw_detection["navigation_context"]["satellite_map"]
            self.assertEqual(state["attempts"], attempt + 1)
            self.assertEqual(EventSerializer(event).data["satellite_map_url"], "")
            state["retry_after"] = 0
            event.save(update_fields=["raw_detection"])
        self.assertEqual(state["status"], "unavailable")

    @patch("monitoring.services.alert_satellite_service._fetch_tile")
    def test_tile_coordinates_wrap_at_dateline_and_marker_is_centered(self, fetch):
        fetch.return_value = Image.new("RGB", (256, 256), "green")
        rtk = deepcopy(self.location["rtk"])
        rtk["longitude"] = 180
        image = render_satellite(rtk, self.location["captured_at"])
        self.assertTrue(all(0 <= call.args[0] < 2**18 for call in fetch.call_args_list))
        self.assertNotEqual(image.getpixel((325, 197)), image.getpixel((5, 5)))
