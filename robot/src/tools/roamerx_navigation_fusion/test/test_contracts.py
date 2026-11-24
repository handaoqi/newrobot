import copy
import math
from types import SimpleNamespace

import pytest

from roamerx_navigation_fusion.contracts import (
    ClockMapping, RtkMapTransform, qualify_rtk, validate_visual_manifest,
)


def origin():
    return dict(origin_latitude=31., origin_longitude=121., origin_altitude=10.,
                map_offset_x=1., map_offset_y=2., map_offset_z=3., enu_to_map_yaw=0.,
                heading_offset_deg=0., alignment_locked=True)


def test_rtk_projection_has_no_lio_or_fused_inputs():
    metadata = origin()
    transform = RtkMapTransform.from_metadata(metadata)
    reference = transform.project(31., 121., 10.)
    metadata.update(lio_pose=[999, 999, 3.14], fused_pose=[-999, 0, 0])
    assert RtkMapTransform.from_metadata(metadata).project(31., 121., 10.) == reference == [1., 2., 3.]
    assert transform.heading(90.) == pytest.approx(0)
    assert transform.heading(0.) == pytest.approx(math.pi/2)
    assert transform.project(31.001,121.,10.)[1]-2. == pytest.approx(6378137.*math.radians(.001))


def test_rtk_rejects_unlocked_or_incomplete_map():
    metadata = origin()
    metadata['alignment_locked'] = False
    with pytest.raises(ValueError):
        RtkMapTransform.from_metadata(metadata)
    del metadata['map_offset_x']
    metadata['alignment_locked'] = True
    with pytest.raises(KeyError):
        RtkMapTransform.from_metadata(metadata)


def test_rtk_missing_heading_keeps_position_only():
    nav = SimpleNamespace(p_sol_status=0, pos_type=50, diff_age_s=.2, lat_std=.03, lon_std=.02)
    heading = SimpleNamespace(sol_status=1, heading_type=50, base_line=.5, heading_deg=0., heading_std=.5)
    assert qualify_rtk(nav, heading) == (True, False)
    nav.pos_type = 34
    assert qualify_rtk(nav, heading) == (False, False)


def test_clock_mapping_preserves_sample_spacing_and_expires():
    clock = ClockMapping(-2.24, .001, 100.)
    assert clock.convert(102.241, 100.1)-clock.convert(102.24, 100.1) == pytest.approx(.001)
    with pytest.raises(ValueError):
        clock.convert(107.24, 106.)
    with pytest.raises(ValueError):
        ClockMapping(0, .006, 100.).convert(100., 100.)


def test_visual_identity_and_calibration_are_required():
    identity = [[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]
    manifest = dict(map_version='m1', camera_serial='d435', map_T_visual=identity,
        alignment=dict(validated=True, map_version='m1', translation_error_m=.01, rotation_error_deg=.5),
        calibration=dict(validated=True, version='c1', excitation_valid=True,
                         translation_error_m=.01, rotation_error_deg=.5, base_T_camera=identity))
    validate_visual_manifest(manifest, 'm1', 'd435')
    with pytest.raises(ValueError):
        validate_visual_manifest(manifest, 'm2', 'd435')
    broken = copy.deepcopy(manifest)
    broken['calibration']['validated'] = False
    with pytest.raises(ValueError):
        validate_visual_manifest(broken, 'm1', 'd435')
