"""Render saved RTK fixes with the same Esri imagery used by the scene map."""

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
from PIL import Image, ImageDraw

from ..models import InspectionEvent
from .event_location_service import valid_rtk
from .geo_location_service import finite, valid_position
from .sqlite_retry import with_sqlite_lock_retry

LOGGER = logging.getLogger(__name__)
TILE_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
ZOOM = 18
WIDTH, HEIGHT = 640, 384


def _fetch_tile(x, y, zoom):
    request = Request(TILE_URL.format(x=x, y=y, z=zoom), headers={"User-Agent": "RoamerX/1.0"})
    with urlopen(request, timeout=4) as response:
        data = response.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("satellite tile exceeds size limit")
    with Image.open(BytesIO(data)) as tile:
        if tile.size != (256, 256):
            raise ValueError("unexpected satellite tile dimensions")
        return tile.convert("RGB")


def satellite_zoom(location):
    accuracy = finite(location.get("accuracy_m"))
    if accuracy and accuracy > 0:
        required = accuracy * 2.5 / min(WIDTH, HEIGHT - 46)
        return max(3, min(ZOOM, math.floor(math.log2(156543.03392 * math.cos(math.radians(float(location["latitude"]))) / required))))
    return 12 if location.get("source") == "cellular" else ZOOM


def render_satellite(rtk, captured_at):
    if not valid_rtk(rtk) and not (valid_position(rtk) and rtk.get("status") in {"valid", "historical"}):
        raise ValueError("invalid location snapshot")
    latitude, longitude = float(rtk["latitude"]), float(rtk["longitude"])
    zoom = satellite_zoom(rtk)
    size = 256 * 2**zoom
    center_x = (longitude + 180) / 360 * size
    lat_rad = math.radians(latitude)
    center_y = (1 - math.asinh(math.tan(lat_rad)) / math.pi) / 2 * size
    left, top = math.floor(center_x - WIDTH / 2), math.floor(center_y - HEIGHT / 2)
    canvas = Image.new("RGB", (WIDTH, HEIGHT))
    for tile_y in range(top // 256, (top + HEIGHT - 1) // 256 + 1):
        for tile_x in range(left // 256, (left + WIDTH - 1) // 256 + 1):
            if not 0 <= tile_y < 2**zoom:
                raise ValueError("satellite viewport exceeds Mercator bounds")
            tile = _fetch_tile(tile_x % 2**zoom, tile_y, zoom)
            canvas.paste(tile, (tile_x * 256 - left, tile_y * 256 - top))
    draw = ImageDraw.Draw(canvas)
    px, py = round(center_x - left), round(center_y - top)
    accuracy = finite(rtk.get("accuracy_m"))
    if accuracy and accuracy > 0:
        radius = min(10000, accuracy / (156543.03392 * math.cos(lat_rad) / 2**zoom))
        draw.ellipse((px - radius, py - radius, px + radius, py + radius), outline="#27b2b0", width=3)
    draw.ellipse((px - 12, py - 12, px + 12, py + 12), fill="white", outline="#202020", width=2)
    draw.ellipse((px - 8, py - 8, px + 8, py + 8), fill="#e02c36")
    draw.line((px - 19, py, px + 19, py), fill="white", width=2)
    draw.line((px, py - 19, px, py + 19), fill="white", width=2)
    draw.rectangle((0, HEIGHT - 46, WIDTH, HEIGHT), fill="#161d22")
    label = rtk.get("source") or rtk.get("quality", "unknown")
    if rtk.get("status") == "historical":
        label += " (historical)"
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
        relative = f"alert-satellites/{event.event_id}.png"
        target = Path(settings.MEDIA_ROOT) / relative
        result = {"status": "unavailable", "url": "", "attempts": attempts}
        try:
            if not target.exists():
                image = render_satellite(context.get("geo_location") or context.get("rtk") or {}, context.get("captured_at", ""))
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_suffix(".tmp")
                image.save(temporary, format="PNG")
                os.replace(temporary, target)
            result.update(status="ready", url=f"/{settings.MEDIA_URL.strip('/')}/{relative}",
                          provider="Esri World Imagery", zoom=satellite_zoom(context.get("geo_location") or context.get("rtk") or {}),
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
