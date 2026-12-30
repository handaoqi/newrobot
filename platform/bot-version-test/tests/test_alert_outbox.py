from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
import json
import time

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


def test_delayed_outbox_keeps_location_captured_before_delivery(tmp_path, monkeypatch):
    location_path = tmp_path / "geo-location.json"
    monkeypatch.setenv("ROAMERX_GEO_LOCATION_PATH", str(location_path))
    now = time.time()
    position = {"source": "slam", "status": "valid", "latitude": 31.2, "longitude": 121.4,
                "sampled_at": now, "coordinate_system": "WGS84", "calibration_version": "cal1"}
    address = {"status": "valid", "coordinate_key": "31.200,121.400", "formatted_address": "示例路10号",
               "units": [{"name": "示例研究院", "distance_m": 169}]}
    location_path.write_text(json.dumps({"sampled_at": now, "selected": position, "map_id": "201", "map_version": "v1",
        "description": address, "location_description": "附近参考地址：示例路10号；周边参考地点：示例研究院（约169米）"}))
    client = SimpleNamespace(send=Mock(return_value=True))
    outbox = VehicleAlertOutbox(client, tmp_path / "outbox.sqlite3")
    event = SimpleNamespace(frame=np.zeros((20, 20, 3), np.uint8), detection=DetectionPayload(
        type="vehicle_illegal_parking", label="vehicle", confidence=.9, risk_level="medium", alert_instance_id=str(uuid4())))
    outbox.enqueue(event)
    location_path.write_text(json.dumps({"sampled_at": now + 10, "selected": {**position, "latitude": 50}}))
    assert outbox.deliver_once(now=now + 1000)
    frozen = client.send.call_args.kwargs["detections"][0].navigation_context
    assert frozen["geo_location"]["latitude"] == 31.2
    assert frozen["geo_location"]["calibration_version"] == "cal1"
    assert frozen["geo_description"]["formatted_address"] == "示例路10号"
    assert "示例研究院" in frozen["location_description"]


def test_missing_or_stale_local_location_does_not_invent_cloud_correlation(tmp_path, monkeypatch):
    location_path = tmp_path / "geo-location.json"
    monkeypatch.setenv("ROAMERX_GEO_LOCATION_PATH", str(location_path))
    assert VehicleAlertOutbox._capture_location() == {}
    location_path.write_text(json.dumps({"sampled_at": time.time() - 60, "selected": {"latitude": 31}}))
    assert VehicleAlertOutbox._capture_location() == {}
