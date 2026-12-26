"""Grid quality analysis and connected-component denoising for map packages.

Mirrors the offline recipe validated on the track map 178:
8-connected occupied cells, keep components with enough cells and per-cell
observations, filter map.pcd through a slightly dilated keep mask.
"""

from __future__ import annotations

import base64
import io
import json
import math
import zipfile
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

OCCUPIED_MAX_VALUE = 60
CROSS_KERNEL = np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=np.uint8)


def _description(map_data) -> dict:
    try:
        value = json.loads(map_data.description or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def read_pgm_bytes(content: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(content)) as image:
        return np.array(image.convert("L"))


def read_map_pgm(map_data) -> np.ndarray:
    if not map_data.pgm_file:
        raise ValueError("地图缺少 PGM 文件")
    with Image.open(map_data.pgm_file.path) as image:
        return np.array(image.convert("L"))


def write_pgm(array: np.ndarray) -> bytes:
    height, width = array.shape
    header = f"P5\n{width} {height}\n255\n".encode("ascii")
    return header + np.ascontiguousarray(array, dtype=np.uint8).tobytes(order="C")


def component_stats(mask: np.ndarray) -> dict:
    total = int(mask.size)
    occupied = int(mask.sum())
    if occupied == 0:
        return {
            "width": int(mask.shape[1]),
            "height": int(mask.shape[0]),
            "occupied_cells": 0,
            "occupied_ratio": 0.0,
            "components": 0,
            "cells_by_tier": {"hidden": 0, "low": 0, "mid": 0, "high": 0},
            "components_by_tier": {"hidden": 0, "low": 0, "mid": 0, "high": 0},
            "noise_ratio": 0.0,
            "largest_component_cells": 0,
        }
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(
        mask.astype(np.uint8), connectivity=8
    )
    sizes = stats[1:, cv2.CC_STAT_AREA].astype(np.int64) if count > 1 else np.array([], dtype=np.int64)
    tiers = {
        "hidden": (sizes < 4),
        "low": (sizes >= 4) & (sizes < 20),
        "mid": (sizes >= 20) & (sizes < 100),
        "high": (sizes >= 100),
    }
    cells_by_tier = {key: int(sizes[flag].sum()) if sizes.size else 0 for key, flag in tiers.items()}
    components_by_tier = {key: int(flag.sum()) if sizes.size else 0 for key, flag in tiers.items()}
    hidden = cells_by_tier["hidden"]
    return {
        "width": int(mask.shape[1]),
        "height": int(mask.shape[0]),
        "occupied_cells": occupied,
        "occupied_ratio": round(occupied / max(1, total), 6),
        "components": int(len(sizes)),
        "cells_by_tier": cells_by_tier,
        "components_by_tier": components_by_tier,
        "noise_ratio": round(hidden / max(1, occupied), 6),
        "largest_component_cells": int(sizes.max()) if sizes.size else 0,
    }


def _pcd_dtype(header: dict[str, str]):
    fields = header.get("FIELDS", "").split()
    sizes = [int(item) for item in header.get("SIZE", "").split()]
    types = header.get("TYPE", "").split()
    counts = [int(item) for item in header.get("COUNT", "").split()] or [1] * len(fields)
    if not fields or not (len(fields) == len(sizes) == len(types) == len(counts)):
        raise ValueError("PCD 头字段不完整")
    mapping = {"F": "f", "I": "i", "U": "u"}
    dtype_fields = []
    for name, size, kind, count in zip(fields, sizes, types, counts):
        if kind not in mapping or size not in (1, 2, 4, 8):
            raise ValueError("PCD 字段类型不受支持")
        base = f"{mapping[kind]}{size}"
        dtype_fields.append((name, base) if count == 1 else (name, base, (count,)))
    return np.dtype(dtype_fields)


def parse_pcd_bytes(content: bytes):
    """Return (header_lines, header, data_offset, arr, raw_rows) for binary/ascii PCD."""
    marker = content.find(b"DATA")
    if marker < 0:
        raise ValueError("PCD 缺少 DATA 段")
    line_end = content.find(b"\n", marker)
    if line_end < 0:
        raise ValueError("PCD DATA 行不完整")
    header = {}
    for line in content[:line_end].decode("ascii", errors="ignore").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        key, _, value = text.partition(" ")
        header[key.upper()] = value.strip()
    data_kind = header.get("DATA", "").lower()
    header_lines = content[:line_end + 1].splitlines(keepends=True)
    payload = content[line_end + 1:]
    points = int(header.get("POINTS") or header.get("WIDTH") or 0)
    if data_kind == "binary":
        dtype = _pcd_dtype(header)
        step = dtype.itemsize
        if points <= 0 or len(payload) < points * step:
            raise ValueError("PCD 点数与数据长度不一致")
        arr = np.frombuffer(payload[: points * step], dtype=dtype)
        return header_lines, header, line_end + 1, arr, None, "binary"
    if data_kind == "ascii":
        rows = [line for line in payload.decode("ascii", errors="ignore").splitlines() if line.strip()]
        if points and len(rows) > points:
            rows = rows[:points]
        values = np.array([[float(item) for item in row.split()] for row in rows], dtype=np.float64)
        if values.ndim != 2 or values.shape[1] < 3:
            raise ValueError("PCD ASCII 数据列不足")
        return header_lines, header, line_end + 1, values, rows, "ascii"
    raise ValueError(f"PCD 数据格式 {data_kind or '未知'} 不受支持，请使用 binary 或 ascii")


def _rewrite_pcd_header(header_lines: list[bytes], point_count: int) -> bytes:
    output = []
    for raw in header_lines:
        text = raw.decode("ascii", errors="ignore")
        key = text.strip().split(" ", 1)[0].upper() if text.strip() else ""
        if key in {"WIDTH", "POINTS"}:
            output.append(f"{key} {point_count}\n".encode("ascii"))
        elif key == "HEIGHT":
            output.append(b"HEIGHT 1\n")
        else:
            output.append(raw)
    return b"".join(output)


def _pcd_xy(header: dict, arr) -> np.ndarray:
    if arr.dtype.names and {"x", "y"}.issubset(set(arr.dtype.names)):
        return np.stack([arr["x"].astype(np.float64), arr["y"].astype(np.float64)], axis=1)
    if arr.ndim == 2 and arr.shape[1] >= 2:
        return arr[:, :2].astype(np.float64)
    raise ValueError("PCD 缺少 x/y 字段")


def _filter_pcd(content: bytes, keep_mask: np.ndarray, origin_x: float, origin_y: float, resolution: float):
    header_lines, header, _offset, arr, rows, kind = parse_pcd_bytes(content)
    height, width = keep_mask.shape
    xy = _pcd_xy(header, arr)
    col = np.floor((xy[:, 0] - origin_x) / resolution).astype(np.int64)
    row = np.floor(height - (xy[:, 1] - origin_y) / resolution).astype(np.int64)
    inside = (col >= 0) & (col < width) & (row >= 0) & (row < height)
    selected = np.zeros(len(xy), dtype=bool)
    selected[inside] = keep_mask[row[inside], col[inside]]
    point_count = int(selected.sum())
    new_header = _rewrite_pcd_header(header_lines, point_count)
    if kind == "binary":
        payload = arr[selected].tobytes(order="C")
    else:
        payload = ("\n".join(row_text for row_text, keep in zip(rows, selected) if keep) + "\n").encode("ascii")
    return new_header + payload, int(len(xy)), point_count


def grid_quality(map_data) -> dict:
    mask = read_map_pgm(map_data) <= OCCUPIED_MAX_VALUE
    stats = component_stats(mask)
    description = _description(map_data)
    manifest = description.get("map_manifest") if isinstance(description.get("map_manifest"), dict) else {}
    metrics = map_data.mapping_metrics if isinstance(map_data.mapping_metrics, dict) else {}
    cleaning = manifest.get("cleaning") if isinstance(manifest.get("cleaning"), dict) else {}
    if not cleaning:
        cleaning = description.get("cleaning") if isinstance(description.get("cleaning"), dict) else {}
    if not cleaning:
        keys = (
            "cells_before", "cells_after", "points_before", "points_after",
            "min_component_cells", "min_points_per_cell", "pcd_dilation_cells", "method",
        )
        cleaning = {key: metrics[key] for key in keys if key in metrics}

    parent = None
    delta = None
    if map_data.parent_map_id:
        parent_map = map_data.parent_map
        if parent_map and parent_map.pgm_file:
            try:
                parent_mask = read_map_pgm(parent_map) <= OCCUPIED_MAX_VALUE
            except (OSError, ValueError):
                parent_mask = None
            if parent_mask is not None and parent_mask.shape == mask.shape:
                parent_stats = component_stats(parent_mask)
                parent = {
                    "id": parent_map.id,
                    "name": parent_map.name,
                    "occupied_cells": parent_stats["occupied_cells"],
                    "components": parent_stats["components"],
                    "cells_by_tier": parent_stats["cells_by_tier"],
                }
                delta = {
                    "cells_before": parent_stats["occupied_cells"],
                    "cells_after": stats["occupied_cells"],
                    "cells_removed": parent_stats["occupied_cells"] - stats["occupied_cells"],
                    "cells_removed_ratio": round(
                        (parent_stats["occupied_cells"] - stats["occupied_cells"])
                        / max(1, parent_stats["occupied_cells"]),
                        6,
                    ),
                }
    if metrics.get("cells_before") is not None and metrics.get("cells_after") is not None:
        delta = delta or {}
        delta["cells_before"] = int(metrics["cells_before"])
        delta["cells_after"] = int(metrics["cells_after"])
        delta["cells_removed"] = int(metrics["cells_before"]) - int(metrics["cells_after"])
        delta["cells_removed_ratio"] = round(
            delta["cells_removed"] / max(1, int(metrics["cells_before"])), 6
        )
    if metrics.get("points_before") is not None and metrics.get("points_after") is not None:
        delta = delta or {}
        delta["points_before"] = int(metrics["points_before"])
        delta["points_after"] = int(metrics["points_after"])
        delta["points_removed"] = int(metrics["points_before"]) - int(metrics["points_after"])
        delta["points_removed_ratio"] = round(
            delta["points_removed"] / max(1, int(metrics["points_before"])), 6
        )

    return {
        "map_id": map_data.id,
        "stats": stats,
        "cleaning": cleaning,
        "derived": bool(map_data.parent_map_id) or bool(cleaning) or (
            isinstance(map_data.edit_metadata, dict) and map_data.edit_metadata.get("mode") == "grid_denoise"
        ),
        "parent": parent,
        "delta": delta,
    }


def _validate_params(raw: dict) -> dict:
    def number(key: str, default: int, minimum: int, maximum: int) -> int:
        value = raw.get(key, default)
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} 必须是整数") from exc
        if not minimum <= parsed <= maximum:
            raise ValueError(f"{key} 必须在 {minimum} 到 {maximum} 之间")
        return parsed

    return {
        "min_component_cells": number("min_component_cells", 20, 1, 500),
        "min_points_per_cell": number("min_points_per_cell", 2, 1, 50),
        "dilate_cells": number("dilate_cells", 1, 0, 5),
    }


def denoise_package(map_data, raw_params: dict) -> dict:
    if not map_data.package_file:
        raise ValueError("地图没有完整地图包（含 map.pcd），无法降噪")
    params = _validate_params(raw_params or {})
    with zipfile.ZipFile(map_data.package_file.path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    if "map.pgm" not in members or "map.pcd" not in members:
        raise ValueError("地图包缺少 map.pgm 或 map.pcd")

    pgm = read_pgm_bytes(members["map.pgm"])
    height, width = pgm.shape
    resolution = float(map_data.resolution or 0.05)
    origin = map_data.origin if isinstance(map_data.origin, list) and len(map_data.origin) >= 2 else [0.0, 0.0]
    origin_x, origin_y = float(origin[0]), float(origin[1])
    if resolution <= 0:
        raise ValueError("地图分辨率无效")

    occupied = pgm <= OCCUPIED_MAX_VALUE
    count, labels, stats, _centroids = cv2.connectedComponentsWithStats(
        occupied.astype(np.uint8), connectivity=8
    )
    sizes = np.zeros(count, dtype=np.int64)
    if count > 1:
        sizes[1:] = stats[1:, cv2.CC_STAT_AREA]
    comp_size = sizes[labels]
    keep = occupied & (comp_size >= params["min_component_cells"])

    _header_lines, header, _offset, arr, _rows, _kind = parse_pcd_bytes(members["map.pcd"])
    xy = _pcd_xy(header, arr)
    col = np.floor((xy[:, 0] - origin_x) / resolution).astype(np.int64)
    row = np.floor(height - (xy[:, 1] - origin_y) / resolution).astype(np.int64)
    inside = (col >= 0) & (col < width) & (row >= 0) & (row < height)
    counts = np.zeros((height, width), dtype=np.int32)
    if inside.any():
        np.add.at(counts, (row[inside], col[inside]), 1)
    keep &= counts >= params["min_points_per_cell"]

    pcd_mask = keep.astype(np.uint8)
    if params["dilate_cells"] > 0:
        pcd_mask = cv2.dilate(pcd_mask, CROSS_KERNEL, iterations=params["dilate_cells"])
    pcd_mask = pcd_mask.astype(bool)

    cleaned_pgm = np.where(keep, 0, 255).astype(np.uint8)
    preview = Image.fromarray(cleaned_pgm)
    preview_buffer = io.BytesIO()
    preview.save(preview_buffer, format="PNG", optimize=True)

    filtered_pcd, points_before, points_after = _filter_pcd(
        members["map.pcd"], pcd_mask, origin_x, origin_y, resolution
    )

    manifest = {}
    if "map_manifest.json" in members:
        try:
            manifest = json.loads(members["map_manifest.json"].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            manifest = {}
    if not isinstance(manifest, dict):
        manifest = {}
    cleaning = {
        "method": "connected-component + hit-count filter",
        "min_component_cells": params["min_component_cells"],
        "min_points_per_cell": params["min_points_per_cell"],
        "pcd_dilation_cells": params["dilate_cells"],
        "source_map_id": map_data.id,
        "source_map_name": map_data.name,
        "cells_before": int(occupied.sum()),
        "cells_after": int(keep.sum()),
        "points_before": points_before,
        "points_after": points_after,
    }
    manifest["cleaning"] = cleaning
    members["map.pgm"] = write_pgm(cleaned_pgm)
    members["map.pcd"] = filtered_pcd
    members["map_preview.png"] = preview_buffer.getvalue()
    members["map_manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    package_buffer = io.BytesIO()
    with zipfile.ZipFile(package_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in members:
            archive.writestr(name, members[name])

    return {
        "params": params,
        "pgm": members["map.pgm"],
        "pcd": members["map.pcd"],
        "preview": members["map_preview.png"],
        "manifest": manifest,
        "member_names": sorted(members),
        "package": package_buffer.getvalue(),
        "stats": {
            "cells_before": cleaning["cells_before"],
            "cells_after": cleaning["cells_after"],
            "points_before": cleaning["points_before"],
            "points_after": cleaning["points_after"],
            "components_after": int(len(np.unique(labels[keep]))),
        },
    }


def preview_payload(result: dict) -> dict:
    return {
        "params": result["params"],
        "stats": result["stats"],
        "preview_png": "data:image/png;base64," + base64.b64encode(result["preview"]).decode("ascii"),
    }
