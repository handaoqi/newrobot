from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Robot, RobotStatusLatest


class RobotStatusApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user(username="status-viewer"))
        self.robot = Robot.objects.create(code="status-dog", name="Status Dog")
        self.url = f"/api/robots/{self.robot.pk}/status/"

    def status(self, payload):
        now = timezone.now()
        return RobotStatusLatest.objects.create(
            robot=self.robot, state_version=1, sampled_at=now, received_at=now, raw_payload=payload,
        )

    def test_status_returns_imu_cross_check_from_telemetry(self):
        cross_check = {"available": True, "sample_age_seconds": 0.2}
        self.status({"localization": {"imu_cross_check": cross_check}})

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"]["imu_cross_check"], cross_check)
        self.assertEqual(response.data["robot_id"], self.robot.pk)

    def test_status_without_imu_cross_check_returns_an_empty_object(self):
        self.status({})

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"]["imu_cross_check"], {})

    def test_robot_without_telemetry_returns_null_status(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["status"])
