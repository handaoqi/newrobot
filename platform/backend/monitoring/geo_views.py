from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import MapData, MapDisplayGeoreference, Robot, RobotStatusLatest
from .services.geo_location_service import fit_reference, location_for_status


class RobotGeoLocationView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        latest = RobotStatusLatest.objects.filter(robot=robot).first()
        return Response({"robot_id": robot.pk, "connection_status": robot.effective_connection_status(),
                         **location_for_status(latest)})


class MapDisplayGeoreferenceView(APIView):
    def get(self, request, map_id):
        map_data = get_object_or_404(MapData, pk=map_id)
        version = request.query_params.get("map_version") or f"legacy-mapdata-{map_data.pk}"
        saved = map_data.display_georeferences.filter(map_version=version).first()
        return Response({"map_id": str(map_id), "map_version": version, "available": bool(saved and saved.enabled),
                         "reference": saved.reference if saved else None})

    @transaction.atomic
    def put(self, request, map_id):
        map_data = get_object_or_404(MapData.objects.select_for_update(), pk=map_id)
        version = request.data.get("map_version") or f"legacy-mapdata-{map_data.pk}"
        if not isinstance(version, str) or not version.strip() or len(version) > 128:
            raise ValidationError({"map_version": "地图版本无效"})
        try:
            reference = fit_reference(request.data.get("anchors"), map_data.pk, version)
        except ValueError as exc:
            raise ValidationError({"anchors": str(exc)})
        MapDisplayGeoreference.objects.update_or_create(map_data=map_data, map_version=version,
            defaults={"enabled": True, "reference": reference})
        return Response({"available": True, "reference": reference})

    def delete(self, request, map_id):
        map_data = get_object_or_404(MapData, pk=map_id)
        version = request.query_params.get("map_version") or f"legacy-mapdata-{map_data.pk}"
        map_data.display_georeferences.filter(map_version=version).update(enabled=False)
        return Response({"available": False})
