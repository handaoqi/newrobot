from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from .models import RemoteCommand, Robot


class CameraRealsenseSettingsTests(APITestCase):
    def setUp(self):
        self.robot = Robot.objects.create(
            code="CAM-TEST-01",
            name="摄像头测试机器人",
            location="测试区",
            area="测试区",
        )
        self.user = get_user_model().objects.create_user(username="camera-operator", password="secret")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_get_returns_empty_defaults(self):
        response = self.client.get(f"/api/robots/{self.robot.id}/camera-settings/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["settings"], {})
        response = self.client.get(f"/api/robots/{self.robot.id}/realsense-settings/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["settings"], {})

    def test_requires_authentication(self):
        response = APIClient().get(f"/api/robots/{self.robot.id}/camera-settings/")
        self.assertEqual(response.status_code, 401)

    def test_post_valid_saves_and_dispatches_when_online(self):
        self.robot.connection_status = "online"
        self.robot.last_seen_at = timezone.now()
        self.robot.save(update_fields=["connection_status", "last_seen_at"])
        response = self.client.post(
            f"/api/robots/{self.robot.id}/realsense-settings/",
            {
                "enabled": True,
                "depth": True,
                "color": True,
                "infra": False,
                "aligned_depth": True,
                "pointcloud": True,
                "fps": 15,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["dispatched"])
        self.robot.refresh_from_db()
        self.assertFalse(self.robot.realsense_settings["infra"])
        self.assertEqual(self.robot.realsense_settings["fps"], 15)
        command = RemoteCommand.objects.filter(
            robot=self.robot, command_type="realsense.config"
        ).first()
        self.assertIsNotNone(command)
        self.assertTrue(command.payload["enabled"])

    def test_post_offline_saves_without_dispatch(self):
        response = self.client.post(
            f"/api/robots/{self.robot.id}/camera-settings/",
            {"enabled": False, "source_rtsp": "rtsp://192.168.234.1:8554/test"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["dispatched"])
        self.robot.refresh_from_db()
        self.assertFalse(self.robot.camera_settings["enabled"])
        self.assertEqual(
            self.robot.camera_settings["source_rtsp"],
            "rtsp://192.168.234.1:8554/test",
        )

    def test_post_rejects_non_boolean_enabled(self):
        response = self.client.post(
            f"/api/robots/{self.robot.id}/camera-settings/",
            {"enabled": "yes"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_query_cache_does_not_dispatch_sensor_configuration(self):
        self.robot.connection_status = "online"
        self.robot.last_seen_at = timezone.now()
        self.robot.save()
        response = self.client.post(f"/api/robots/{self.robot.id}/realsense-settings/", {
            "enabled": True, "persist_only": True,
            "capabilities": {"imu": {"model": "BMI085", "available": False}},
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["dispatched"])
        self.assertFalse(RemoteCommand.objects.exists())

    def test_lidar_parameters_persist_and_create_command(self):
        self.robot.connection_status = "online"
        self.robot.last_seen_at = timezone.now()
        self.robot.save()
        response = self.client.post(f"/api/robots/{self.robot.id}/lidar-settings/", {
            "parameters": {"publish_freq": 20, "imu_queue_size": 200},
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["dispatched"])
        self.assertTrue(response.data["command_id"])
        command = RemoteCommand.objects.get(command_type="lidar.config")
        self.assertEqual(command.payload["parameters"]["publish_freq"], 20)

    def test_invalid_sensor_parameters_do_not_create_commands(self):
        for kind, parameters in [("lidar", {"publish_freq": 800}), ("realsense", {"enable_gyro": 1}), ("realsense", {"gyro_fps": 1.5})]:
            response = self.client.post(f"/api/robots/{self.robot.id}/{kind}-settings/", {"parameters": parameters}, format="json")
            self.assertEqual(response.status_code, 400)
        self.assertFalse(RemoteCommand.objects.exists())

    def test_body_imu_query_cache_is_read_only(self):
        url = f"/api/robots/{self.robot.id}/imu-settings/"
        response = self.client.post(url, {"parameters": {"accel_range_g": 6}}, format="json")
        self.assertEqual(response.status_code, 400)
        capabilities = {"icm42688p": {"model": "ICM-42688-P"}, "bmi088": {"model": "BMI088"}}
        response = self.client.post(url, {"persist_only": True, "capabilities": capabilities}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["dispatched"])
        self.assertEqual(self.client.get(url).data["settings"]["capabilities"], capabilities)
        self.assertFalse(RemoteCommand.objects.exists())
