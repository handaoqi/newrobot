"""Small ROS parameter client, isolated from the Edge Agent's ROS executor."""
from __future__ import annotations

import json
import sys


def main() -> None:
    import rclpy
    from rclpy.parameter import Parameter, parameter_value_to_python
    from rcl_interfaces.srv import DescribeParameters, GetParameters, ListParameters, SetParametersAtomically

    payload = json.load(sys.stdin)
    rclpy.init(args=[])
    node = rclpy.create_node("roamerx_sensor_parameters")
    try:
        get_client = node.create_client(GetParameters, payload["node"] + "/get_parameters")
        if not get_client.wait_for_service(timeout_sec=4.0):
            print(json.dumps({"available": False, "parameters": {}, "descriptors": {}}))
            return

        def call(service, suffix, **fields):
            client = get_client if service is GetParameters else node.create_client(service, payload["node"] + "/" + suffix)
            if not client.wait_for_service(timeout_sec=4.0):
                raise RuntimeError("ROS parameter service is unavailable")
            future = client.call_async(service.Request(**fields))
            rclpy.spin_until_future_complete(node, future, timeout_sec=8.0)
            if not future.done() or future.exception():
                raise RuntimeError("ROS parameter request timed out or failed")
            return future.result()

        declared = set(call(ListParameters, "list_parameters", prefixes=[], depth=0).result.names)
        names = [name for name in payload["names"] if name in declared]
        if payload.get("values"):
            missing = set(payload["values"]) - declared
            if missing:
                raise ValueError(f"Driver does not expose {', '.join(sorted(missing))}")
            current = call(GetParameters, "get_parameters", names=list(payload["values"]))
            for name, value in zip(payload["values"], current.values):
                if value.type == 0:
                    raise ValueError(f"Driver does not expose {name}")
            parameters = [Parameter(name, value=value).to_parameter_msg() for name, value in payload["values"].items()]
            result = call(SetParametersAtomically, "set_parameters_atomically", parameters=parameters).result
            if not result.successful:
                raise ValueError(result.reason or "Driver rejected parameter update")
        values = call(GetParameters, "get_parameters", names=names).values
        descriptors = call(DescribeParameters, "describe_parameters", names=names).descriptors
        print(json.dumps({
            "available": True,
            "parameters": {name: parameter_value_to_python(value) for name, value in zip(names, values) if value.type},
            "descriptors": {name: {
                "read_only": descriptor.read_only,
                "description": descriptor.description,
                "constraints": descriptor.additional_constraints,
                "integer_ranges": [{"min": item.from_value, "max": item.to_value, "step": item.step} for item in descriptor.integer_range],
            } for name, descriptor in zip(names, descriptors) if descriptor.type},
        }))
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
