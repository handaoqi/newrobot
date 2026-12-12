from django.shortcuts import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Robot
from .sensor_settings import validate_sensor_parameters
from .views import _dispatch_capabilities_command, _dispatch_settings_command


class RobotLidarSettingsView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        return Response({"robot_id": robot.id, "settings": robot.lidar_settings or {}})

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        try:
            settings = {"parameters": validate_sensor_parameters(request.data.get("parameters", {}), "lidar")}
            if isinstance(request.data.get("capabilities"), dict):
                settings["capabilities"] = request.data["capabilities"]
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        robot.lidar_settings = settings
        robot.save(update_fields=["lidar_settings", "updated_at"])
        command = _dispatch_settings_command(robot, "lidar.config", settings, request)
        return Response({"robot_id": robot.id, "settings": settings, "dispatched": bool(command),
                         "command_id": str(command.id) if command else None})


class RobotLidarCapabilitiesView(APIView):
    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        command = _dispatch_capabilities_command(robot, "lidar.capabilities", request)
        if command is None:
            return Response({"detail": "机器狗 Edge Agent 当前离线，无法查询设备"}, status=409)
        return Response({"robot_id": robot.id, "command_id": str(command.id)}, status=202)


class RobotImuSettingsView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        return Response({"robot_id": robot.id, "settings": robot.imu_settings or {}})

    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        capabilities = request.data.get("capabilities")
        if request.data.get("persist_only") is not True or not isinstance(capabilities, dict):
            return Response({"detail": "本体 IMU 参数当前只读，仅接受查询结果缓存"}, status=400)
        robot.imu_settings = {"capabilities": capabilities}
        robot.save(update_fields=["imu_settings", "updated_at"])
        return Response({"robot_id": robot.id, "settings": robot.imu_settings, "dispatched": False})


class RobotImuCapabilitiesView(APIView):
    def post(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        command = _dispatch_capabilities_command(robot, "imu.capabilities", request)
        if command is None:
            return Response({"detail": "机器狗 Edge Agent 当前离线，无法查询 IMU"}, status=409)
        return Response({"robot_id": robot.id, "command_id": str(command.id)}, status=202)
