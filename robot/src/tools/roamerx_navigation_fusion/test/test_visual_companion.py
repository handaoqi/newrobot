import json
import numpy as np
import pytest

from roamerx_navigation_fusion.visual_companion import align, calibrate, prepare


def calibration():
    return dict(camera_serial='camera-1', calibration=dict(validated=True, version='c1',
        excitation_valid=True, translation_error_m=.01, rotation_error_deg=.5,
        base_T_camera=np.eye(4).tolist()))


def test_new_visual_map_cannot_reuse_calibration_world_alignment(tmp_path):
    source = tmp_path/'calibration.json'
    source.write_text(json.dumps({**calibration(), 'map_T_visual': np.eye(4).tolist()}))
    visual=prepare(tmp_path/'new-map', 'map-1', 'camera-1', source)
    manifest=json.loads((visual/'manifest.json').read_text())
    assert manifest['alignment']['validated'] is False
    assert 'map_T_visual' not in manifest


def test_alignment_checks_final_map_and_held_out_data(tmp_path):
    visual=tmp_path/'visual'
    visual.mkdir()
    (visual/'manifest.json').write_text(json.dumps({**calibration(), 'map_version':'capture-id',
                                                  'alignment': {'validated':False}}))
    body=np.repeat(np.eye(4)[None,:,:], 30, axis=0)
    body[:,0,3]=np.linspace(0,2,30)
    relative=body.copy()
    relative[:,0,3]-=3.
    samples=dict(map_version='map-1', final_map_verified=True,
                 map_T_body=body.tolist(), visual_T_body=relative.tolist(), time_errors_seconds=[0.]*30)
    result=align(visual, 'map-1', samples)
    assert result['map_T_visual'][0][3] == pytest.approx(3.)
    assert result['alignment']['validated']
    samples['map_version']='map-2'
    with pytest.raises(ValueError):
        align(visual,'map-2',samples)


def test_planar_hand_eye_motion_is_rejected(tmp_path):
    body=np.repeat(np.eye(4)[None,:,:], 30, axis=0)
    body[:,0,3]=np.linspace(0,2,30)
    with pytest.raises(ValueError, match='excitation_degenerate'):
        calibrate(dict(map_T_body=body.tolist(), visual_T_camera=body.tolist(), time_errors_seconds=[0.]*30))
