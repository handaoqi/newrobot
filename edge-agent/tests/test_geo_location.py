from types import SimpleNamespace
from unittest.mock import patch

import pytest

from roamerx_edge.geo_location import LocationTracker, map_position
from roamerx_edge.modem_probe import parse_cells, query

NOW = 1800000000.0
ROBOT = SimpleNamespace(current_map_id="201", current_map_version="v1")


def fix(now=NOW, **changes):
    return {"latitude": 31.2, "longitude": 121.4, "received_at": now, "sample_age_seconds": 0.1,
            "quality": "fixed", "fix_status": 2, **changes}


def test_priorities_source_isolation_and_historical_restart(tmp_path):
    tracker = LocationTracker(tmp_path / "location.json")
    result = tracker.update({"raw_rtk": fix()}, {}, ROBOT, NOW)
    assert result["selected"]["source"] == "rtk"
    assert "latitude" not in result["sources"]["module_gnss"]
    assert "latitude" not in result["sources"]["cellular"]
    expired = tracker.update({}, {}, ROBOT, NOW + 20)["selected"]
    assert expired["status"] == "historical"
    assert expired["sampled_at"] == NOW - 0.1
    with patch("roamerx_edge.geo_location.time.time", return_value=NOW + 20):
        restored = LocationTracker(tmp_path / "location.json").update({}, {}, ROBOT, NOW + 21)
    assert restored["selected"]["latitude"] == 31.2
    assert restored["selected"]["status"] == "historical"


def test_recovery_requires_three_distinct_valid_samples():
    tracker = LocationTracker()
    network = {"cellular_location": {"latitude": 31, "longitude": 121, "sampled_at": NOW,
                                     "coordinate_system": "WGS84", "status": "valid"}}
    assert tracker.update({}, network, ROBOT, NOW)["selected"]["source"] == "cellular"
    for _ in range(5):
        assert tracker.update({"raw_rtk": fix()}, network, ROBOT, NOW)["selected"]["source"] == "cellular"
    assert tracker.update({"raw_rtk": fix(NOW + 1)}, network, ROBOT, NOW + 1)["selected"]["source"] == "cellular"
    assert tracker.update({"raw_rtk": fix(NOW + 2)}, network, ROBOT, NOW + 2)["selected"]["source"] == "rtk"
    assert tracker.update({}, network, ROBOT, NOW + 3)["selected"]["source"] == "cellular"


@pytest.mark.parametrize("change", [{"fix_status": -1}, {"quality": "invalid"}, {"received_at": NOW + 10},
                                   {"latitude": float("nan")}, {"measurement_time_valid": False}, {"sample_age_seconds": 10}])
def test_invalid_rtk_cannot_become_real_time(change):
    result = LocationTracker().update({"raw_rtk": fix(**change)}, {}, ROBOT, NOW)
    assert result["selected"]["status"] == "unavailable"


def test_map_reference_is_bound_to_version_and_does_not_supply_navigation():
    reference = {"available": True, "map_id": "201", "map_version": "v1", "calibration_version": "cal1",
                 "origin_latitude": 31, "origin_longitude": 121, "map_offset_x": 10, "map_offset_y": 20,
                 "enu_to_map_yaw": 0}
    pose = {"x": 10, "y": 20, "localization_status": "normal", "sampled_at": NOW}
    point = map_position(pose, reference, "201", "v1")
    assert (point["latitude"], point["longitude"]) == (31, 121)
    assert point["accuracy_m"] is None
    assert "latitude" not in map_position(pose, reference, "201", "v2")
    assert "latitude" not in map_position({**pose, "localization_status": "lost"}, reference, "201", "v1")


def test_cell_parser_preserves_nr_id_and_nsa_lte_companion():
    raw = ('+QENG: "servingcell","NOCONN"\r\n'
           '+QENG: "LTE","FDD",460,01,1234567,1,1300,3,5,5,1EC2,-98,-8,-62,10,1\r\n'
           '+QENG: "NR5G-NSA",460,01,488,-114,2,-12,633984,78,20\r\n'
           '+QENG: "servingcell","NOCONN","NR5G-SA","TDD",460,01,FFFFFFFFF,488,63011,633984,78,20,-114,-12,2')
    cells = parse_cells(raw)
    assert len(cells) == 3
    assert cells[0]["tac"] == "1EC2"
    assert cells[0]["rsrp"] == "-98"
    assert "cell_id" not in cells[1]
    assert cells[2]["cell_id"] == "FFFFFFFFF"
    assert cells[2]["mnc"] == "01"


def test_owned_port_is_not_opened_or_modified():
    with patch("roamerx_edge.modem_probe.subprocess.run", return_value=SimpleNamespace(returncode=0)), \
            patch("roamerx_edge.modem_probe.os.open") as opened:
        with pytest.raises(RuntimeError):
            query("/dev/ttyUSB2")
        opened.assert_not_called()
