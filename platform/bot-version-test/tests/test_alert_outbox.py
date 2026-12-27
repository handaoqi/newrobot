from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import numpy as np
import pytest

from bike_bot.alert_outbox import VehicleAlertOutbox
from bike_bot.models import BoundingBox, DetectionPayload
from bike_bot.telemetry import TelemetryClient


def test_outbox_survives_restart_retries_same_instance_and_preserves_evidence(tmp_path):
    identifier = str(uuid4())
    client = SimpleNamespace(send=Mock(side_effect=[False, True]))
    path = tmp_path / 'outbox.sqlite3'
    outbox = VehicleAlertOutbox(client, path)
    event = SimpleNamespace(frame=np.zeros((40, 40, 3), np.uint8), detection=DetectionPayload(
        type='vehicle_illegal_parking', label='vehicle', confidence=0.9, risk_level='medium',
        object_class='truck', track_id='truck-one', bbox=BoundingBox(1, 2, 30, 30), alert_instance_id=identifier))
    outbox.enqueue(event)
    outbox.enqueue(event)
    assert outbox.deliver_once(now=10)
    restored = VehicleAlertOutbox(client, path)
    assert not restored.deliver_once(now=10.5)
    assert restored.deliver_once(now=11)
    assert not restored.deliver_once(now=12)
    assert [call.kwargs['detections'][0].alert_instance_id for call in client.send.call_args_list] == [identifier, identifier]
    assert list(tmp_path.glob('vehicle-evidence-*.jpg')) == []


def test_missing_uploaded_evidence_does_not_send_or_acknowledge_vehicle_alert():
    client = object.__new__(TelemetryClient)
    client.build_payload = Mock(return_value=SimpleNamespace(
        sequence_id='one', detections=[SimpleNamespace(local_snapshot_path='/tmp/frame.jpg', snapshot_url=None)]))
    client._upload_detection_media = Mock(return_value=(0, 0, 0))
    client._session = Mock()
    assert client.send(require_media=True) is False
    client._session.assert_not_called()


def test_full_outbox_retains_existing_evidence_and_allows_same_instance_reenqueue(tmp_path):
    client = SimpleNamespace(send=Mock(return_value=False))
    outbox = VehicleAlertOutbox(client, tmp_path / 'bounded.sqlite3', max_pending=1)
    event = SimpleNamespace(frame=np.zeros((20, 20, 3), np.uint8), detection=DetectionPayload(
        type='vehicle_illegal_parking', label='vehicle', confidence=0.9, risk_level='medium',
        object_class='car', alert_instance_id=str(uuid4())))
    outbox.enqueue(event)
    outbox.enqueue(event)
    identifier = event.detection.alert_instance_id
    event.detection.alert_instance_id = str(uuid4())
    with pytest.raises(RuntimeError, match='full'):
        outbox.enqueue(event)
    assert outbox.deliver_once(now=1)
    assert client.send.call_args.kwargs['detections'][0].alert_instance_id == identifier
