from types import SimpleNamespace

import numpy as np

from bike_bot.alert_policy import VehicleAlertPolicy
from bike_bot.config import DetectionConfig
from bike_bot.detector import RawDetection, YoloDetector
from bike_bot.motion_compensation import CameraMotionCompensator
from bike_bot.object_classes import DETECTION_CLASSES, VEHICLE_CLASSES
from bike_bot.tracking import IoUTracker


def detector():
    instance = object.__new__(YoloDetector)
    instance.config = SimpleNamespace(detection=DetectionConfig(
        event_type='vehicle_illegal_parking', event_label='vehicle', min_box_area=100,
        camera_motion_compensation_enabled=False))
    instance.target_labels, instance.event_labels = DETECTION_CLASSES, VEHICLE_CLASSES
    instance.emit_events, instance._frame_id = True, 0
    instance.tracker, instance.alert_policy = IoUTracker(), VehicleAlertPolicy()
    instance.camera_motion = CameraMotionCompensator()
    labels = ['bicycle', 'motorcycle', 'car', 'truck', 'person', 'dog']
    instance._predict = lambda frame: [RawDetection(label, (i*100, 20, 60, 80), 0.9) for i, label in enumerate(labels)]
    return instance


def test_all_six_classes_are_tracked_but_only_vehicles_alert_after_three_source_frames():
    instance = detector()
    frame = np.zeros((200, 700, 3), np.uint8)
    for frame_id, at in [(1, 0), (3, 1.5)]:
        assert instance.detect(frame, frame_id=frame_id, observed_at=at).events == []
    result = instance.detect(frame, frame_id=6, observed_at=3)
    assert result.target_count == 6
    assert {event.detection.object_class for event in result.events} == VEHICLE_CLASSES
    assert len({event.detection.alert_instance_id for event in result.events}) == 4
    assert instance.detect(frame, frame_id=6, observed_at=3).events == []
    assert instance.detect(frame, frame_id=7, observed_at=3.5).events == []


def test_repeat_requires_new_window_of_hits_after_five_minutes():
    instance = detector()
    frame = np.zeros((200, 700, 3), np.uint8)
    for i, at in enumerate([0, 0.5, 1]):
        result = instance.detect(frame, frame_id=i, observed_at=at)
    assert len(result.events) == 4
    # Continuous observations preserve identities and the original repeat deadline.
    for i in range(3, 602):
        assert instance.detect(frame, frame_id=i, observed_at=i * 0.5).events == []
    result = instance.detect(frame, frame_id=602, observed_at=301)
    assert len(result.events) == 4
    assert all(event.detection.reminder_sequence == 2 for event in result.events)


def test_overlapping_bicycle_motorcycle_boxes_only_create_one_vehicle_alert():
    instance = detector()
    instance._predict = lambda frame: [RawDetection('bicycle', (10, 20, 60, 80), 0.9),
        RawDetection('motorcycle', (11, 21, 60, 80), 0.8), RawDetection('person', (10, 20, 60, 80), 0.95)]
    frame = np.zeros((200, 700, 3), np.uint8)
    for i in range(3):
        result = instance.detect(frame, frame_id=i, observed_at=i * 0.5)
    assert len(result.events) == 1
    assert result.target_count == 2
