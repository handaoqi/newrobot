"""Render event-time location evidence with the configured geographic basemap."""

from __future__ import annotations

from io import BytesIO
import logging
import math
import os
from pathlib import Path
import time
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import Q
from PIL import Image, ImageDraw, ImageFont

from ..models import InspectionEvent
from .event_location_service import valid_rtk
from .geo_location_service import finite, valid_position
from .sqlite_retry import with_sqlite_lock_retry
from .amap_event_location_service import display_coordinates, event_address_description, preferred_provider, resolve_event_address

LOGGER = logging.getLogger(__name__)
TILE_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
AMAP_IMAGERY_URL = "https://webst01.is.autonavi.com/appmaptile?x={x}&y={y}&z={z}&style=6&lang=zh_cn&size=1&scl=1"
AMAP_ROAD_URL = "https://wprd01.is.autonavi.com/appmaptile?x={x}&y={y}&z={z}&style=8&lang=zh_cn&size=1&scl=1"
ZOOM = 18
WIDTH, HEIGHT = 640, 384


def _download_tile(url):
    request = Request(url, headers={"User-Agent": "RoamerX/1.0"})
    with urlopen(request, timeout=4) as response:
        data = response.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("satellite tile exceeds size limit")
    with Image.open(BytesIO(data)) as tile:
        if tile.size != (256, 256):
            raise ValueError("unexpected satellite tile dimensions")
        return tile.convert("RGBA")


def _fetch_tile(x, y, zoom, provider="esri"):
    if provider == "amap":
        imagery = _download_tile(AMAP_IMAGERY_URL.format(x=x, y=y, z=zoom))
        roads = _download_tile(AMAP_ROAD_URL.format(x=x, y=y, z=zoom))
        return Image.alpha_composite(imagery, roads).convert("RGB")
    return _download_tile(TILE_URL.format(x=x, y=y, z=zoom)).convert("RGB")


def satellite_zoom(location, provider="esri"):
    accuracy = finite(location.get("accuracy_m")) or finite(location.get("anchor_accuracy_m"))
    if accuracy and accuracy > 0:
        required = accuracy * 2.5 / min(WIDTH, HEIGHT - (96 if provider == "amap" else 46))
        return max(3, min(ZOOM, math.floor(math.log2(156543.03392 * math.cos(math.radians(float(location["latitude"]))) / required))))
    return 12 if location.get("source") == "cellular" else ZOOM


def _chinese_font(size):
    paths = [os.environ.get("ALERT_MAP_FONT", ""), "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
             "/opt/roamerx/shared/fonts/NotoSansCJK-Regular.ttc",
             "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"]
    for path in paths:
        if path and Path(path).is_file():
            return ImageFont.truetype(path, size)
    raise ValueError("Chinese map font is unavailable")


def _address_lines(draw, text, font):
    lines, line = [], ""
    for char in text:
        if draw.textlength(line + char, font=font) > WIDTH - 20:
            lines.append(line)
            line = char
        else:
            line += char
    if line:
        lines.append(line)
    return lines[:2]


def render_satellite(rtk, captured_at, *, provider=None, address=None):
    if not valid_rtk(rtk) and not (valid_position(rtk) and rtk.get("status") in {"valid", "historical"}):
        raise ValueError("invalid location snapshot")
    latitude, longitude = float(rtk["latitude"]), float(rtk["longitude"])
    provider = provider or preferred_provider()
    display_lon, display_lat = display_coordinates(rtk, provider)
    footer = 96 if provider == "amap" else 46
    map_height = HEIGHT - footer if provider == "amap" else HEIGHT
    zoom = satellite_zoom(rtk, provider)
    size = 256 * 2**zoom
    center_x = (display_lon + 180) / 360 * size
    lat_rad = math.radians(latitude)
    center_y = (1 - math.asinh(math.tan(math.radians(display_lat))) / math.pi) / 2 * size
    left, top = math.floor(center_x - WIDTH / 2), math.floor(center_y - map_height / 2)
    canvas = Image.new("RGB", (WIDTH, HEIGHT))
    for tile_y in range(top // 256, (top + map_height - 1) // 256 + 1):
        for tile_x in range(left // 256, (left + WIDTH - 1) // 256 + 1):
            if not 0 <= tile_y < 2**zoom:
                raise ValueError("satellite viewport exceeds Mercator bounds")
            tile = _fetch_tile(tile_x % 2**zoom, tile_y, zoom, provider)
            canvas.paste(tile, (tile_x * 256 - left, tile_y * 256 - top))
    draw = ImageDraw.Draw(canvas)
    px, py = round(center_x - left), round(center_y - top)
    accuracy = finite(rtk.get("accuracy_m")) or finite(rtk.get("anchor_accuracy_m"))
    if accuracy and accuracy > 0:
        radius = min(10000, accuracy / (156543.03392 * math.cos(lat_rad) / 2**zoom))
        draw.ellipse((px - radius, py - radius, px + radius, py + radius), outline="#27b2b0", width=3)
    draw.ellipse((px - 12, py - 12, px + 12, py + 12), fill="white", outline="#202020", width=2)
    draw.ellipse((px - 8, py - 8, px + 8, py + 8), fill="#e02c36")
    draw.line((px - 19, py, px + 19, py), fill="white", width=2)
    draw.line((px, py - 19, px, py + 19), fill="white", width=2)
    draw.rectangle((0, HEIGHT - footer, WIDTH, HEIGHT), fill="#161d22")
    label = rtk.get("source") or rtk.get("quality", "unknown")
    if rtk.get("status") == "historical":
        label += " (historical)"
    if accuracy and accuracy > 0:
        label += f" +/-{accuracy:g}m"
    if provider == "amap":
        font = _chinese_font(13)
        draw.text((10, HEIGHT - footer + 5), f"WGS84 {latitude:.7f}, {longitude:.7f} | {label}", fill="white", font=font)
        text = (address or {}).get("formatted_address") or "详细街道地址暂不可用"
        street = " ".join(filter(None, ((address or {}).get("road"), (address or {}).get("street_number"))))
        if street and street not in text:
            text += " · " + street
        for index, line in enumerate(_address_lines(draw, "附近参考地址：" + text, font)):
            draw.text((10, HEIGHT - footer + 25 + index*18), line, fill="white", font=font)
        draw.text((10, HEIGHT - 20), str(captured_at), fill="white", font=font)
        draw.text((WIDTH - 195, HEIGHT - 20), "高德卫星＋路网 | © AMap", fill="white", font=font)
    else:
        draw.text((10, HEIGHT - 39), f"WGS84 {latitude:.7f}, {longitude:.7f} | {label}", fill="white")
        draw.text((10, HEIGHT - 20), str(captured_at), fill="white")
        draw.text((WIDTH - 100, HEIGHT - 20), "Imagery (c) Esri", fill="white")
    return canvas


def _save_result(event_pk, snapshot, result):
    @transaction.atomic
    def update():
        event = InspectionEvent.objects.select_for_update().get(pk=event_pk)
        raw = dict(event.raw_detection or {})
        context = dict(raw.get("navigation_context") or {})
        # Read after network I/O so concurrent camera/stage updates survive.
        if any(context.get(key) != snapshot.get(key) for key in ("captured_at", "rtk", "geo_location")):
            return
        context["satellite_map"] = result
        raw["navigation_context"] = context
        event.raw_detection = raw
        event.save(update_fields=["raw_detection", "updated_at"])
    with_sqlite_lock_retry(update, label="alert satellite attachment")


def capture_pending_satellites(*, limit=4):
    pending = InspectionEvent.objects.filter(
        raw_detection__navigation_context__satellite_map__status="pending",
    ).filter(
        Q(raw_detection__navigation_context__satellite_map__retry_after__isnull=True)
        | Q(raw_detection__navigation_context__satellite_map__retry_after__lte=time.time()),
    ).order_by("created_at")[:limit]
    processed = 0
    for event in list(pending):
        context = dict((event.raw_detection or {}).get("navigation_context") or {})
        state = dict(context.get("satellite_map") or {})
        if float(state.get("retry_after") or 0) > time.time():
            continue
        attempts = int(state.get("attempts") or 0) + 1
        provider = preferred_provider()
        suffix = "-amap-hybrid-v1" if provider == "amap" else ""
        relative = f"alert-satellites/{event.event_id}{suffix}.png"
        target = Path(settings.MEDIA_ROOT) / relative
        position = context.get("geo_location") or context.get("rtk") or {}
        result = {"status": "unavailable", "url": "", "attempts": attempts,
                  "provider": "amap" if provider == "amap" else "Esri World Imagery",
                  "mode": "hybrid" if provider == "amap" else "satellite"}
        if isinstance(state.get("previous_attachment"), dict):
            result["previous_attachment"] = state["previous_attachment"]
        try:
            address = (state.get("address") if state.get("address", {}).get("status") == "valid"
                       else resolve_event_address(position)) if provider == "amap" else {}
            if address:
                result["address"] = address
                result["location_description"] = event_address_description(context, position, address)
            if not target.exists():
                image = render_satellite(position, context.get("captured_at", ""), provider=provider, address=address)
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_suffix(".tmp")
                image.save(temporary, format="PNG")
                os.replace(temporary, target)
            result.update(status="ready", url=f"/{settings.MEDIA_URL.strip('/')}/{relative}",
                          zoom=satellite_zoom(position, provider), map_coordinate_system="GCJ02" if provider == "amap" else "WGS84",
                          captured_at=context.get("captured_at"))
        except Exception:
            LOGGER.warning("satellite capture failed event=%s attempt=%s", event.event_id, attempts, exc_info=True)
            result["error_code"] = "imagery_unavailable"
            if attempts < 3:
                result.update(status="pending", retry_after=time.time() + 60 * attempts)
        _save_result(event.pk, context, result)
        processed += 1
    return processed


def run_satellite_worker(stop_event):
    while not stop_event.is_set():
        try:
            close_old_connections()
            capture_pending_satellites()
        except Exception:
            LOGGER.exception("alert satellite worker failed")
        finally:
            close_old_connections()
        stop_event.wait(5)
