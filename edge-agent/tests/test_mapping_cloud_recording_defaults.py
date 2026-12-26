import ast
from pathlib import Path
from types import SimpleNamespace

import pytest


VIEWS = Path(__file__).resolve().parents[2] / "platform/backend/monitoring/views.py"


@pytest.fixture(scope="module")
def build_payloads():
    """Exercise actual payload methods without Django startup or cloud commands."""
    wanted = {"RobotMappingStartView", "RobotMappingOriginStartView", "RobotMappingSlamStartView"}
    methods = {}
    for node in ast.parse(VIEWS.read_text()).body:
        if isinstance(node, ast.ClassDef) and node.name in wanted:
            method = next(item for item in node.body if isinstance(item, ast.FunctionDef)
                          and item.name == "build_payload")
            namespace = {"Robot": object, "ValidationError": ValueError}
            exec(compile(ast.Module(body=[method], type_ignores=[]), str(VIEWS), "exec"), namespace)
            methods[node.name] = namespace["build_payload"]
    assert set(methods) == wanted
    return methods


@pytest.mark.parametrize("view", ["RobotMappingStartView", "RobotMappingOriginStartView", "RobotMappingSlamStartView"])
@pytest.mark.parametrize("data, expected", [({}, True), ({"record_rosbag": True}, True), ({"record_rosbag": False}, False)])
def test_cloud_mapping_defaults_match_edge_and_preserve_opt_out(build_payloads, view, data, expected):
    payload = build_payloads[view](None, SimpleNamespace(data=data), SimpleNamespace(name="test"))
    assert payload["record_rosbag"] is expected
