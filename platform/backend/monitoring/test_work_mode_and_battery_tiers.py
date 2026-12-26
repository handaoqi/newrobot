import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from .message_handlers import _dispatch
from .models import InspectionEvent, MapData, PatrolLoopSession, PatrolRoute, PatrolTask, RemoteCommand, Robot, RobotCommand, RobotStatusLatest
from .protocol import build_command_message, parse_message
from .services.command_service import CommandService


class WorkModeAndBatteryTierTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("mode-operator")
        self.robot = Robot.objects.create(code="mode-test", name="mode-test", location="test", area="test",
                                          connection_status="online", last_seen_at=timezone.now(), battery_level=80)
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = f"/api/robots/{self.robot.pk}/commands/"

    def test_power_mode_uses_the_mqtt_command_contract(self):
        response = self.client.post(self.url, {"action": "power_mode", "payload": {"mode": "normal"}}, format="json")
        self.assertEqual(response.status_code, 202)
        command = RemoteCommand.objects.get(pk=response.data["id"])
        self.assertEqual(command.command_type, "power.mode")
        envelope = parse_message(build_command_message(command))
        self.assertEqual(envelope.payload["command"], {"mode": "normal"})
        self.assertFalse(RobotCommand.objects.exists())

    def test_invalid_mode_values_do_not_create_commands(self):
        for mode in (None, "standby", [], {}):
            with self.subTest(mode=mode):
                response = self.client.post(self.url, {"action": "power_mode", "payload": {"mode": mode}}, format="json")
                self.assertEqual(response.status_code, 400)
        self.assertFalse(RemoteCommand.objects.exists())

    def test_standby_terminates_the_loop_before_sending_power_command(self):
        map_data = MapData.objects.create(name="map", robot=self.robot)
        route = PatrolRoute.objects.create(name="route", map_data=map_data, robot=self.robot, waypoints=[[0, 0], [1, 1]])
        now = timezone.now()
        task = PatrolTask.objects.create(name="task", robot=self.robot, route=route, route_name=route.name,
                                         scheduled_start=now, scheduled_end=now + timezone.timedelta(hours=1))
        loop = PatrolLoopSession.objects.create(robot=self.robot, task=task, state="running", duration_seconds=600,
                                                ends_at=now + timezone.timedelta(minutes=10))
        response = self.client.post(self.url, {"action": "power_mode", "payload": {"mode": "cooling_standby"}}, format="json")
        self.assertEqual(response.status_code, 202)
        loop.refresh_from_db()
        self.assertEqual(loop.state, "cancelled")
        with self.assertRaises(PermissionDenied):
            CommandService.ensure_task_start_allowed(self.robot)

    def test_standby_status_blocks_new_tasks_even_when_battery_is_full(self):
        RobotStatusLatest.objects.create(robot=self.robot, sampled_at=timezone.now(), power_available=True,
                                         battery_percent=99, raw_payload={"power_mode": {"mode": "cooling_standby"}})
        with self.assertRaises(PermissionDenied):
            CommandService.ensure_task_start_allowed(self.robot, allow_docking=True)

    @patch("monitoring.message_handlers.tts_service.synthesize_speech", return_value=("tts-audio/tier.mp3", True))
    def test_each_tier_registers_an_event_and_one_speech_per_episode(self, tts):
        episode = str(uuid.uuid4())
        for threshold in (20, 10, 6):
            event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"test:{episode}:{threshold}"))
            payload = {
                "event_id": event_id, "event_type": "low_battery_alert", "severity": "high", "occurred_at": timezone.now(),
                "source": {"component": "charge_control_adapter", "code": "LOW_BATTERY_ALERT"},
                "detection": {"label": f"Battery below {threshold}%", "class": "low_battery", "confidence": 1},
                "attributes": {"low_battery_episode_id": episode, "threshold_percent": threshold, "battery_percent": threshold - 1},
            }
            envelope = SimpleNamespace(message_type="alert.event", payload=payload)
            self.assertTrue(_dispatch(envelope, self.robot, None)["created"])
            self.assertFalse(_dispatch(envelope, self.robot, None)["created"])
        self.assertEqual(InspectionEvent.objects.filter(robot=self.robot).count(), 3)
        commands = list(RobotCommand.objects.order_by("id"))
        self.assertEqual([command.payload["threshold_percent"] for command in commands], [20, 10, 6])
        self.assertEqual([command.payload["alert_skill"] for command in commands], ["low_battery_return_charge", "low_battery_10", "low_battery_6"])
        self.assertEqual(tts.call_count, 3)
        self.assertTrue(all(command.payload["allow_single_fallback"] for command in commands))
