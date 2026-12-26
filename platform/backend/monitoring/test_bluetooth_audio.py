from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import RemoteCommand, Robot, RobotCommand
from .protocol import build_command_message, parse_message


class BluetoothAudioCommandTests(TestCase):
    def setUp(self):
        self.robot = Robot.objects.create(
            code="bluetooth-test", name="Bluetooth Test", location="test", area="test",
            connection_status="online", last_seen_at=timezone.now(),
        )
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user("bluetooth-operator"))
        self.url = f"/api/robots/{self.robot.id}/commands/"

    def test_connect_creates_an_edge_command_with_a_normalized_address(self):
        response = self.client.post(self.url, {
            "action": "audio_bluetooth",
            "payload": {"operation": "connect", "address": "4b:5c:9b:45:47:b0"},
        }, format="json")
        self.assertEqual(response.status_code, 202)
        command = RemoteCommand.objects.get(pk=response.data["id"])
        self.assertEqual(command.command_type, "audio.bluetooth")
        envelope = parse_message(build_command_message(command))
        self.assertEqual(envelope.payload["command"], {"operation": "connect", "address": "4B:5C:9B:45:47:B0"})
        self.assertFalse(RobotCommand.objects.exists())

    def test_invalid_bluetooth_requests_do_not_create_commands(self):
        for payload in ({"operation": "reset"}, {"operation": "connect"},
                        {"operation": "disconnect", "address": "invalid"}):
            with self.subTest(payload=payload):
                response = self.client.post(self.url, {"action": "audio_bluetooth", "payload": payload}, format="json")
                self.assertEqual(response.status_code, 400)
        self.assertFalse(RemoteCommand.objects.exists())

    def test_bluetooth_volume_is_distinct_from_usb_volume(self):
        response = self.client.post(self.url, {
            "action": "audio_volume", "payload": {"target": "speaker_3588_bluetooth", "volume": 65},
        }, format="json")
        self.assertEqual(response.status_code, 202)
        command = RemoteCommand.objects.get(pk=response.data["id"])
        self.assertEqual(command.command_type, "audio.volume")
        self.assertEqual(command.payload, {"target": "speaker_3588_bluetooth", "volume": 65})
