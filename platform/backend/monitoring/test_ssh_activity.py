from copy import deepcopy
from datetime import timedelta
import uuid
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .message_handlers import handle_mqtt_message
from .models import InboundMessage, Robot, SshCollectionState, SshCommand, SshSession
from .protocol import ProtocolError
from .services.ssh_activity_service import collection_status, ingest_activity, prune_activity, serialize_session


class SshActivityTests(TestCase):
    def setUp(self):
        self.robot = Robot.objects.create(code="ssh-a", name="A")
        self.other = Robot.objects.create(code="ssh-b", name="B")
        self.client = APIClient()
        self.user = get_user_model().objects.create_user(username="ssh-viewer")
        self.now = timezone.now()
        self.boot_id = str(uuid.uuid4())
        self.session = {
            "id": str(uuid.uuid4()), "boot_id": self.boot_id, "login_id": "42",
            "username": "dogrobot", "client_ip": "127.0.0.1", "client_port": 54321,
            "tty": "pts/2", "started_at": (self.now - timedelta(minutes=10)).isoformat(),
            "last_seen_at": self.now.isoformat(), "ended_at": None, "command_capture": "enabled",
        }
        self.command = {
            "type": "command", "id": str(uuid.uuid4()), "session": self.session,
            "occurred_at": self.now.isoformat(), "text": "cd /tmp; printf '中文\\n'",
        }
        self.payload = {
            "status": "available", "boot_id": self.boot_id, "observed_at": self.now.isoformat(),
            "sessions": [self.session], "events": [self.command], "cursor": 2,
            "spool_id": str(uuid.uuid4()),
        }
        self.url = f"/api/development/robots/{self.robot.pk}/terminal/sessions/"

    def test_authentication_status_and_robot_isolation(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.client.force_authenticate(self.user)
        self.assertIsNone(self.client.get(self.url).data["online_count"])
        ingest_activity(self.robot, self.payload)
        result = self.client.get(self.url)
        self.assertEqual(result.data["online_count"], 1)
        self.assertEqual(result.data["results"][0]["client_port"], 54321)
        commands_url = f"{self.url}{self.session['id']}/commands/"
        self.assertEqual(self.client.get(commands_url).data["results"][0]["text"], self.command["text"])
        other_url = commands_url.replace(f"robots/{self.robot.pk}", f"robots/{self.other.pk}")
        self.assertEqual(self.client.get(other_url).status_code, 404)

    def test_duplicate_events_and_old_snapshots_cannot_reopen_session(self):
        ingest_activity(self.robot, self.payload)
        ingest_activity(self.robot, self.payload)
        self.assertEqual(SshCommand.objects.count(), 1)
        ended = deepcopy(self.payload)
        ended.update(observed_at=(self.now + timedelta(seconds=2)).isoformat(), sessions=[], events=[])
        ingest_activity(self.robot, ended)
        ingest_activity(self.robot, self.payload)
        self.assertIsNotNone(SshSession.objects.get().ended_at)
        self.assertEqual(collection_status(self.robot)["online_count"], 0)

    def test_source_metadata_survives_list_detail_history_and_older_collector(self):
        self.session.update(source_ip="2001:db8::42", source_port=12345,
                            client_program="webterm", source_kind="webterm")
        ingest_activity(self.robot, self.payload)
        self.client.force_authenticate(self.user)
        result = self.client.get(self.url).data["results"][0]
        self.assertEqual(result["source_ip"], "2001:db8::42")
        self.assertEqual(result["client_ip"], "127.0.0.1")
        details = self.client.get(f"{self.url}{self.session['id']}/commands/").data["session"]
        self.assertEqual(details["client_program"], "webterm")
        older = deepcopy(self.payload)
        older["events"] = []
        for field in ("source_ip", "source_port", "source_kind", "client_program"):
            older["sessions"][0].pop(field)
        older["observed_at"] = older["sessions"][0]["last_seen_at"] = (self.now + timedelta(seconds=1)).isoformat()
        ingest_activity(self.robot, older)
        older.update(sessions=[], observed_at=(self.now + timedelta(seconds=2)).isoformat())
        ingest_activity(self.robot, older)
        history = self.client.get(self.url + "?view=history").data["results"][0]
        self.assertEqual(history["source_ip"], "2001:db8::42")
        self.assertEqual(history["client_program"], "webterm")
        self.assertIsNotNone(history["ended_at"])

    def test_old_sessions_have_unknown_source_and_invalid_source_rolls_back(self):
        ingest_activity(self.robot, self.payload)
        result = serialize_session(SshSession.objects.get())
        self.assertIsNone(result["source_ip"])
        self.assertEqual(result["client_program"], "")
        for changes in ({"source_ip": "not-an-ip"}, {"source_port": 65536}, {"source_port": True}):
            invalid = deepcopy(self.payload)
            invalid["sessions"][0].update(changes)
            with self.assertRaises(ProtocolError):
                ingest_activity(self.robot, invalid)
        self.assertEqual(SshSession.objects.count(), 1)

    def test_unavailable_and_stale_data_never_report_zero(self):
        ingest_activity(self.robot, self.payload)
        unavailable = deepcopy(self.payload)
        unavailable.update(status="unavailable", observed_at=(self.now + timedelta(seconds=1)).isoformat(), sessions=[], events=[])
        ingest_activity(self.robot, unavailable)
        self.assertIsNone(collection_status(self.robot)["online_count"])
        self.assertIsNone(SshSession.objects.get().ended_at)
        SshCollectionState.objects.update(received_at=self.now - timedelta(seconds=20))
        self.assertEqual(collection_status(self.robot)["status"], "stale")

    def test_retention_keeps_online_session_and_removes_expired_commands(self):
        ingest_activity(self.robot, self.payload)
        old = self.now - timedelta(days=8)
        SshCommand.objects.update(occurred_at=old)
        prune_activity()
        self.assertEqual(SshCommand.objects.count(), 0)
        self.assertEqual(SshSession.objects.count(), 1)
        SshSession.objects.update(ended_at=old)
        prune_activity()
        self.assertEqual(SshSession.objects.count(), 0)

    def test_old_replayed_commands_are_not_restored(self):
        old = deepcopy(self.payload)
        old["events"][0]["occurred_at"] = (self.now - timedelta(days=8)).isoformat()
        ingest_activity(self.robot, old)
        self.assertEqual(SshCommand.objects.count(), 0)

    def test_mqtt_ack_after_commit_without_command_archive(self):
        envelope = {
            "protocol_version": "1.0", "message_id": str(uuid.uuid4()), "message_type": "ssh.activity",
            "robot_id": self.robot.code, "session_id": str(uuid.uuid4()), "trace_id": str(uuid.uuid4()),
            "sent_at": self.now.isoformat(), "payload": self.payload,
        }
        publish = Mock()
        handle_mqtt_message(f"robots/{self.robot.code}/events/ssh", envelope, publish)
        self.assertEqual(publish.call_args.args[1]["payload"]["cursor"], 2)
        self.assertEqual(InboundMessage.objects.count(), 0)
        self.assertEqual(SshCommand.objects.count(), 1)

    def test_invalid_batch_rolls_back_and_does_not_ack(self):
        invalid = deepcopy(self.payload)
        invalid["events"].append({"type": "invalid"})
        with self.assertRaises(ProtocolError):
            ingest_activity(self.robot, invalid)
        self.assertEqual(SshCommand.objects.count(), 0)

    def test_pagination_and_invalid_page(self):
        ingest_activity(self.robot, self.payload)
        session = SshSession.objects.get()
        SshCommand.objects.bulk_create([
            SshCommand(id=uuid.uuid4(), session=session, occurred_at=self.now, text=f"echo {i}")
            for i in range(52)
        ])
        self.client.force_authenticate(self.user)
        url = f"{self.url}{session.pk}/commands/"
        result = self.client.get(url).data
        self.assertEqual(len(result["results"]), 50)
        self.assertTrue(result["has_next"])
        self.assertEqual(len(self.client.get(url + "?page=2").data["results"]), 3)
        self.assertEqual(self.client.get(url + "?page=-1").status_code, 400)

    def test_cross_robot_session_id_is_rejected(self):
        ingest_activity(self.robot, self.payload)
        with self.assertRaises(ProtocolError):
            ingest_activity(self.other, self.payload)

    def test_device_clock_offset_does_not_reject_activity_or_distort_duration(self):
        payload = deepcopy(self.payload)
        device_now = self.now + timedelta(seconds=40)
        payload["observed_at"] = device_now.isoformat()
        payload["sessions"][0]["last_seen_at"] = device_now.isoformat()
        payload["sessions"][0]["started_at"] = (device_now - timedelta(minutes=10)).isoformat()
        ingest_activity(self.robot, payload)
        self.assertEqual(collection_status(self.robot)["status"], "available")
        self.assertAlmostEqual(serialize_session(SshSession.objects.get())["duration_seconds"], 600, delta=1)
        SshCollectionState.objects.update(received_at=self.now - timedelta(seconds=20))
        ingest_activity(self.robot, payload)
        self.assertEqual(collection_status(self.robot)["status"], "stale")
