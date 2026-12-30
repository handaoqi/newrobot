import gzip
import io
import math
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny

from .models import MapData, MapDisplayGeoreference, Robot, RobotStatusLatest
from .services.geo_location_service import fit_reference, location_for_status
from .services import amap_configuration_service as amap_configuration


class _NoAmapRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_open_amap = build_opener(_NoAmapRedirect()).open


def _amap_security_code():
    return amap_configuration.security_code()


class AmapConfigurationSerializer(serializers.Serializer):
    enabled = serializers.BooleanField()
    key = serializers.RegexField(r"^[a-fA-F0-9]{32}$", allow_blank=True, max_length=32)
    security_code = serializers.RegexField(r"^[a-fA-F0-9]{32}$", allow_blank=True, required=False, write_only=True, max_length=32)


class SceneMapConfigurationView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        response = Response(amap_configuration.public_configuration())
        response["Cache-Control"] = "no-store"
        return response


class AmapConfigurationView(APIView):
    def get(self, request):
        return Response({**amap_configuration.configuration_status(), "can_edit": True})

    def put(self, request):
        serializer = AmapConfigurationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            result = amap_configuration.save_configuration(
                enabled=serializer.validated_data["enabled"], key=serializer.validated_data["key"],
                new_security_code=serializer.validated_data.get("security_code", ""),
            )
        except ValueError as error:
            raise ValidationError({"detail": str(error)})
        except OSError:
            return Response({"detail": "高德配置保存失败，请检查服务端配置目录权限"}, status=503)
        return Response({**result, "can_edit": True})


class RobotGeoLocationView(APIView):
    def get(self, request, robot_id):
        robot = get_object_or_404(Robot, pk=robot_id)
        latest = RobotStatusLatest.objects.filter(robot=robot).first()
        return Response({"robot_id": robot.pk, "connection_status": robot.effective_connection_status(),
                         **location_for_status(latest)})

    def post(self, request, robot_id):
        from .serializers import RemoteCommandSerializer
        from .services.command_service import CommandService
        robot = get_object_or_404(Robot, pk=robot_id)
        action = request.data.get("action")
        if action not in {"align_heading", "reanchor", "reset_imu"}:
            raise ValidationError({"action": "不支持的地理位置操作"})
        payload = {}
        if action == "align_heading":
            heading = request.data.get("heading_deg")
            if isinstance(heading, bool) or not isinstance(heading, (int, float)) or not math.isfinite(heading) or not 0 <= heading < 360:
                raise ValidationError({"heading_deg": "朝向必须为 0 到 360 度之间的有限数值"})
            payload["heading_deg"] = heading
        command = CommandService.create_robot_command(
            robot=robot, command_type="geo_location." + action, payload=payload,
            operator=request.user, expiry_seconds=120,
        )
        return Response({"command": RemoteCommandSerializer(command).data}, status=202)


class AmapSecurityProxyView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, resource):
        return self._forward(request, resource)

    def post(self, request, resource):
        if not re.fullmatch(r"permissions/web_map/(get_tile|get_tile_combo)", resource):
            return Response({"error": "AMAP_PATH_NOT_ALLOWED"}, status=404)
        return self._forward(request, resource)

    def _forward(self, request, resource):
        routes = (
            (r"raster/satellite", "https://webst01.is.autonavi.com/appmaptile", "raster/satellite"),
            (r"raster/roadnet", "https://wprd01.is.autonavi.com/appmaptile", "raster/roadnet"),
            (r"raster/roadnet-labels", "https://wprd01.is.autonavi.com/appmaptile", "raster/roadnet-labels"),
            (r"sdk/(maps|mapsplugin|mapsplugincdn)", "https://webapi.amap.com/", "sdk/"),
            (r"permissions/(web/init|web_map/(get_tile|get_tile_combo))", "https://jsapi.amap.com/", "permissions/"),
            (r"tiles/(combo|tile(?:/[a-zA-Z0-9/_-]+)?)", "https://o1.amap.com/", "tiles/"),
            (r"style/(style|icon|font)(?:/[a-zA-Z0-9/_.-]+)?", "https://o4.amap.com/", "style/"),
            (r"custom-style/web/rendering/vdata/getMergedStyleData", "https://custyle.amap.com/", "custom-style/"),
        )
        matched = next(((host, resource[len(prefix):]) for pattern, host, prefix in routes
                        if re.fullmatch(pattern, resource)), None)
        legacy = re.fullmatch(r"v3/[a-zA-Z0-9/_-]+|v4/map/styles", resource)
        if (not matched and not legacy) or any(part in {".", ".."} for part in resource.split("/")):
            return Response({"error": "AMAP_PATH_NOT_ALLOWED"}, status=404)
        origin = request.headers.get("Origin") or request.headers.get("Referer", "")
        if urlsplit(origin).netloc != request.get_host():
            return Response({"error": "AMAP_ORIGIN_NOT_ALLOWED"}, status=403)
        secret = _amap_security_code()
        if not secret:
            return Response({"error": "AMAP_NOT_CONFIGURED"}, status=503)
        upstream = ("https://webapi.amap.com/" if resource == "v4/map/styles" else
                    "https://fmap01.amap.com/" if resource == "v3/vectormap" else "https://restapi.amap.com/")
        params = request.query_params.copy()
        if resource.startswith("raster/"):
            try:
                x, y, zoom = (int(params[name]) for name in ("x", "y", "z"))
                if not 0 <= zoom <= 20 or not 0 <= x < 2**zoom or not 0 <= y < 2**zoom:
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                return Response({"error": "AMAP_TILE_COORDINATES_INVALID"}, status=400)
            params.clear()
            params.update({"x": x, "y": y, "z": zoom, "lang": "zh_cn", "size": 1, "scl": 1,
                           "style": 6 if resource == "raster/satellite" else 8})
            if resource == "raster/roadnet":
                params["ltype"] = 11
        elif resource.startswith("sdk/"):
            params.pop("jscode", None)
        else:
            params["jscode"] = secret
        host, path = matched if matched else (upstream, resource)
        url = host + path + "?" + params.urlencode()
        headers = {"User-Agent": "RoamerX-AMap-Proxy/1.0", "Referer": origin}
        data = None
        if request.method == "POST":
            if len(request.body) > 1024 * 1024:
                return Response({"error": "AMAP_REQUEST_TOO_LARGE"}, status=413)
            content_type = request.content_type
            if content_type not in {"application/json", "application/x-www-form-urlencoded"}:
                return Response({"error": "AMAP_CONTENT_TYPE_NOT_ALLOWED"}, status=415)
            headers["Content-Type"] = content_type
            data = request.body
        try:
            with _open_amap(Request(url, headers=headers, data=data, method=request.method), timeout=8) as response:
                limit = 5 * 1024 * 1024
                body = response.read(limit + 1)
                if len(body) > limit:
                    return Response({"error": "AMAP_RESPONSE_TOO_LARGE"}, status=502)
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    with gzip.GzipFile(fileobj=io.BytesIO(body)) as compressed:
                        body = compressed.read(limit + 1)
                    if len(body) > limit:
                        return Response({"error": "AMAP_RESPONSE_TOO_LARGE"}, status=502)
                content_type = response.headers.get("Content-Type", "application/json")
                if "json" in content_type or "text" in content_type or "javascript" in content_type:
                    body = body.replace(secret.encode(), b"[REDACTED]")
                callback = request.query_params.get("callback", "")
                if (re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]{0,127}", callback)
                        and body.lstrip().startswith((callback + "(").encode("ascii"))):
                    content_type = "application/javascript; charset=utf-8"
                if resource.startswith("sdk/"):
                    content_type = "application/javascript; charset=utf-8"
                result = HttpResponse(body, content_type=content_type)
                result["Cache-Control"] = (response.headers.get("Cache-Control", "public, max-age=300")
                    if resource.startswith("raster/") else "no-store")
                return result
        except (HTTPError, URLError, TimeoutError, OSError, EOFError):
            return Response({"error": "AMAP_UPSTREAM_UNAVAILABLE"}, status=502)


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
