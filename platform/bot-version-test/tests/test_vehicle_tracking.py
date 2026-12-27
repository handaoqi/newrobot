import cv2
import numpy as np

from bike_bot.motion_compensation import CameraMotionCompensator
from bike_bot.tracking import IoUTracker, TrackingDetection


def detection(x=0, label='car', confidence=0.9):
    return TrackingDetection((x, 20, 60, 80), label, confidence)


def test_camera_translation_retains_identity():
    tracker = IoUTracker()
    first = tracker.update([detection()], 0)[0].track_id
    shifted = tracker.update([detection(200)], 0.5, np.array([[1, 0, 200], [0, 1, 0]], float))
    assert shifted[0].track_id == first


def test_class_flicker_does_not_restart_a_vehicle_track():
    tracker = IoUTracker()
    first = tracker.update([detection(label='bicycle')], 0)[0].track_id
    for i, label in enumerate(('motorcycle', 'bicycle', 'motorcycle', 'bicycle'), 1):
        track = tracker.update([detection(label=label)], i * 0.5)[0]
        assert track.track_id == first
    assert track.label == 'bicycle'


def test_person_and_animal_never_reuse_vehicle_identity():
    tracker = IoUTracker()
    car = tracker.update([detection()], 0)[0].track_id
    person = tracker.update([detection(label='person')], 0.5)[0].track_id
    dog = tracker.update([detection(label='dog')], 1)[0].track_id
    assert len({car, person, dog}) == 3


def test_occlusion_keeps_track_until_ttl_and_assignments_are_one_to_one():
    tracker = IoUTracker()
    original = tracker.update([detection(0), detection(100)], 0)
    ids = [track.track_id for track in original]
    tracker.update([], 0.5)
    assert [track.track_id for track in tracker.update([detection(0), detection(100)], 1)] == ids
    assert len(set(track.track_id for track in tracker.update([detection(0), detection(1)], 1.5))) == 2
    assert tracker.update([detection(0)], 33)[0].track_id not in ids


def test_background_flow_estimates_translation_and_rejects_textureless_frames():
    rng = np.random.default_rng(5)
    frame = rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)
    motion = CameraMotionCompensator()
    assert motion.update(frame, [], 0) is None
    shifted = cv2.warpAffine(frame, np.float32([[1, 0, 8], [0, 1, 5]]), (320, 240))
    transform = motion.update(shifted, [], 0.5)
    assert transform is not None
    np.testing.assert_allclose(transform[:, 2], [8, 5], atol=0.8)
    blank = np.zeros_like(frame)
    motion = CameraMotionCompensator()
    assert motion.update(blank, [], 0) is None
    assert motion.update(blank, [], 0.5) is None
