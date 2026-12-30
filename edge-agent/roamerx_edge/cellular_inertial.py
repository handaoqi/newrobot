"""Display-only dead reckoning from a cellular anchor and independent BMI088 INS."""

from copy import deepcopy
import math
import threading
import time

from .geo_location import EARTH_RADIUS_M, coordinate_key, number, timestamp
from .protocol import ProtocolError


def body_sample(message, publisher_id, status, received_at):
    covariance = list(message.pose.covariance)
    pose, velocity = message.pose.pose, message.twist.twist
    q = pose.orientation
    offset = number(status.get("clock_offset_seconds"))
    sampled = message.header.stamp.sec + message.header.stamp.nanosec / 1e9
    return {
        "x": float(pose.position.x), "y": float(pose.position.y),
        "yaw": math.atan2(2 * (q.w*q.z + q.x*q.y), 1 - 2 * (q.y*q.y + q.z*q.z)),
        "quaternion_norm": math.sqrt(q.x*q.x + q.y*q.y + q.z*q.z + q.w*q.w),
        "xy_variance": max(covariance[0], covariance[7]), "yaw_variance": covariance[35],
        "covariance_valid": all(math.isfinite(v) and v >= 0 for v in (covariance[0], covariance[7], covariance[35])),
        "speed_mps": math.sqrt(velocity.linear.x**2 + velocity.linear.y**2 + velocity.linear.z**2),
        "angular_speed_rps": math.sqrt(velocity.angular.x**2 + velocity.angular.y**2 + velocity.angular.z**2),
        "frame_id": message.header.frame_id,
        "sampled_at": sampled + offset if offset is not None else None,
        "received_at": received_at, "publisher_id": publisher_id,
        "generation": status.get("generation"), "clock_valid": offset is not None,
        "sensor": status.get("sensor"),
    }


def body_health_reason(sample, status, now):
    if not isinstance(sample, dict) or not isinstance(status, dict):
        return "awaiting_samples"
    sampled, received, reported = (timestamp(v) for v in (
        sample.get("sampled_at"), sample.get("received_at"), status.get("received_at")))
    values = [number(sample.get(k)) for k in ("x", "y", "yaw", "xy_variance", "yaw_variance", "quaternion_norm")]
    if any(v is None for v in values) or sampled is None or received is None or reported is None:
        return "invalid_sample"
    generation = sample.get("generation")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        return "invalid_generation"
    if (status.get("source") != "bmi088_ins" or status.get("sensor") != "BMI088"
            or not sample.get("publisher_id") or sample.get("frame_id") != "bmi088_odom"):
        return "source_mismatch"
    if status.get("state") != "ready":
        return "calibrating" if status.get("state") == "calibrating" else "source_unavailable"
    if sample.get("generation") != status.get("generation"):
        return "source_restarted"
    if not sample.get("clock_valid"):
        return "clock_unavailable"
    if not sample.get("covariance_valid") or not .9 <= values[5] <= 1.1:
        return "invalid_sample"
    if not (-.2 <= now-sampled <= .2 and 0 <= now-received <= .2):
        return "stale_odometry"
    if not 0 <= now-reported <= 1.5:
        return "stale_status"
    if not 0 <= values[3] <= .8**2:
        return "position_uncertainty"
    if not 0 <= values[4] <= math.radians(15)**2:
        return "heading_uncertainty"
    return None


def healthy_body(sample, status, now):
    return body_health_reason(sample, status, now) is None


def source_epoch(sample):
    return [sample.get("publisher_id"), sample.get("generation"), sample.get("frame_id")]


def reset_blocked_reason(status, now):
    reported = timestamp(status.get("received_at"))
    if status.get("source") != "bmi088_ins" or status.get("sensor") != "BMI088":
        return "source_mismatch"
    if reported is None or not 0 <= now - reported <= 1.5:
        return "stale_status"
    if status.get("state") != "ready":
        return "calibrating" if status.get("state") == "calibrating" else "source_unavailable"
    if status.get("stationary") is not True:
        return "not_stationary"
    return None


def fixed_rtk_heading(diagnostics, now):
    raw, decision = diagnostics.get("raw_rtk") or {}, diagnostics.get("decision") or {}
    heading = raw.get("heading") or {}
    degrees = number(heading.get("heading_deg"))
    measured, received = timestamp(heading.get("measurement_stamp")), timestamp(raw.get("received_at"))
    age = number(raw.get("sample_age_seconds"))
    if (raw.get("quality") != "fixed" or decision.get("rtk_usable") is not True
            or decision.get("rtk_heading_usable") is not True or heading.get("usable") is not True
            or degrees is None or not 0 <= degrees < 360
            or measured is None or not 0 <= now - measured <= .5
            or received is None or age is None or age < 0 or not 0 <= now - received + age <= 1):
        return None
    return degrees


class CellularInertialTracker:
    def __init__(self, store=None):
        self.store = store
        self._lock = threading.RLock()
        saved = store.get_metadata("geo_location.inertial.v1") if store else None
        saved = saved if isinstance(saved, dict) else {}
        self.anchor = saved.get("anchor") if isinstance(saved.get("anchor"), dict) else None
        self.alignment = saved.get("alignment") if isinstance(saved.get("alignment"), dict) else None
        self.last = saved.get("last") if isinstance(saved.get("last"), dict) else None
        self._previous_sample = saved.get("previous_sample")
        self._discontinuity_at = saved.get("discontinuity_at")
        self._last_saved = 0.0

    def _save(self):
        if self.store:
            self.store.set_metadata("geo_location.inertial.v1", {
                "anchor": self.anchor, "alignment": self.alignment, "last": self.last,
                "previous_sample": self._previous_sample, "discontinuity_at": self._discontinuity_at,
            })

    def observe_anchor(self, point, sample):
        if not isinstance(point, dict) or point.get("status") != "valid" or coordinate_key(point) is None:
            return
        when = number(point.get("lookup_at"))
        if when is None:
            return
        with self._lock:
            if self.anchor and self.anchor.get("point", {}).get("lookup_at") == when:
                return
            paired = sample if (isinstance(sample, dict) and sample.get("publisher_id")
                                and abs((timestamp(sample.get("sampled_at")) or 0) - when) <= .5) else None
            self.anchor = {"point": deepcopy(point), "sample": deepcopy(paired)}
            if paired:
                self._previous_sample = deepcopy(paired)
                self._discontinuity_at = None
            if paired is None or not self.alignment or self.alignment.get("epoch") != source_epoch(paired):
                self.alignment = None
            self._save()

    def _require_stationary(self, evidence):
        sample = evidence.get("sample") or {}
        now = time.time()
        if not healthy_body(sample, evidence.get("status") or {}, now):
            raise ProtocolError("GEO_IMU_UNAVAILABLE", "BMI088 INS is not calibrated, fresh or within quality limits")
        if evidence.get("stationary_seconds", 0) < 1:
            raise ProtocolError("GEO_NOT_STATIONARY", "Keep the robot stationary for at least one second")
        return sample

    def require_stationary(self, evidence):
        with self._lock:
            return self._require_stationary(evidence)

    def require_reset_stationary(self, evidence):
        reason = reset_blocked_reason(evidence.get("status") or {}, time.time())
        if reason:
            raise ProtocolError("GEO_RESET_BLOCKED", "Cannot reset BMI088: " + reason)

    def invalidate_after_reset(self):
        with self._lock:
            if self.anchor:
                self.anchor["sample"] = None
            self.alignment = None
            self._previous_sample = None
            self._discontinuity_at = None
            self._save()

    def require_paired_anchor(self, lookup_at, evidence):
        with self._lock:
            sample = self._require_stationary(evidence)
            baseline = (self.anchor or {}).get("sample")
            if (not baseline or source_epoch(baseline) != source_epoch(sample)
                    or self.anchor["point"].get("lookup_at") != lookup_at):
                raise ProtocolError("GEO_ANCHOR_UNPAIRED", "Google position could not be paired with healthy BMI088 INS data")

    def align_heading(self, heading_deg, evidence):
        if isinstance(heading_deg, bool) or number(heading_deg) is None or not 0 <= float(heading_deg) < 360:
            raise ProtocolError("INVALID_MESSAGE", "heading_deg must be between zero and 360 degrees")
        with self._lock:
            sample = self._require_stationary(evidence)
            baseline = (self.anchor or {}).get("sample")
            if self._discontinuity_at is not None or not baseline or source_epoch(baseline) != source_epoch(sample):
                raise ProtocolError("GEO_ANCHOR_UNPAIRED", "A fresh paired cellular anchor is required before heading alignment")
            offset = number((evidence.get("status") or {}).get("body_heading_offset_rad")) or 0
            self.alignment = {"epoch": source_epoch(sample), "source": "manual", "heading_deg": float(heading_deg),
                              "rotation": math.pi / 2 - math.radians(float(heading_deg)) + offset - sample["yaw"],
                              "aligned_at": time.time()}
            self._save()
            return {"status": "completed", "alignment": deepcopy(self.alignment)}

    def _automatic_alignment(self, sample, diagnostics, reference, robot, now, status):
        heading_offset = number(status.get("body_heading_offset_rad"))
        if heading_offset is None:
            return
        degrees = fixed_rtk_heading(diagnostics, now)
        if degrees is not None:
            yaw, source = math.pi / 2 - math.radians(degrees), "rtk"
        else:
            pose = diagnostics.get("raw_pose") or {}
            sampled = timestamp(pose.get("sampled_at"))
            yaw_map, reference_yaw = number(pose.get("yaw")), number(reference.get("enu_to_map_yaw"))
            if not (reference.get("available") and str(reference.get("map_id")) == str(robot.current_map_id)
                    and reference.get("map_version") == robot.current_map_version
                    and pose.get("localization_status") == "normal" and sampled is not None
                    and 0 <= now - sampled <= .5 and yaw_map is not None and reference_yaw is not None):
                return
            yaw, source = yaw_map - reference_yaw, "map"
        self.alignment = {"epoch": source_epoch(sample), "source": source,
                          "heading_deg": math.degrees(math.pi / 2 - yaw) % 360,
                          "rotation": yaw + heading_offset - sample["yaw"], "aligned_at": now,
                          "map_id": str(robot.current_map_id), "map_version": robot.current_map_version}
        self._save()

    def update(self, evidence, diagnostics, reference, robot, now=None):
        now = time.time() if now is None else now
        with self._lock:
            sample, status = evidence.get("sample") or {}, evidence.get("status") or {}
            ready = healthy_body(sample, status, now)
            previous = self._previous_sample
            if ready and previous and source_epoch(previous) == source_epoch(sample):
                elapsed = sample["sampled_at"] - previous["sampled_at"]
                distance = math.hypot(sample["x"] - previous["x"], sample["y"] - previous["y"])
                turn = abs(math.atan2(math.sin(sample["yaw"] - previous["yaw"]), math.cos(sample["yaw"] - previous["yaw"])))
                # Latch resets that fail to advance the INS generation, including clock jumps.
                if elapsed < -.001 or distance > max(2, 8 * elapsed) or turn > .5 + 6 * max(0, elapsed):
                    self._discontinuity_at = now
                    self.alignment = None
                    self._save()
            if ready:
                self._previous_sample = deepcopy(sample)
            baseline = (self.anchor or {}).get("sample")
            point = (self.anchor or {}).get("point") or {}
            paired = bool(baseline and source_epoch(sample) == source_epoch(baseline) and self._discontinuity_at is None)
            if self.alignment and (self.alignment.get("epoch") != source_epoch(sample)
                    or (self.alignment.get("source") == "map" and (
                        self.alignment.get("map_id") != str(robot.current_map_id)
                        or self.alignment.get("map_version") != robot.current_map_version))):
                self.alignment = None
                self._save()
            if ready and paired and not self.alignment and evidence.get("stationary_seconds", 0) >= 1:
                self._automatic_alignment(sample, diagnostics, reference, robot, now, status)
            reason = ("imu_unavailable" if not ready else "anchor_unpaired" if not paired
                      else "heading_unaligned" if not self.alignment else "ready")
            align_blocked = (body_health_reason(sample, status, now) if not ready else
                             "anchor_unpaired" if not paired else
                             "not_stationary" if evidence.get("stationary_seconds", 0) < 1 else None)
            rtk_heading = fixed_rtk_heading(diagnostics, now)
            mounting_known = number(status.get("body_heading_offset_rad")) is not None
            state = {"status": reason, "sensor": "BMI088", "heading_reference": status.get("heading_reference", "sensor_x"),
                     "detail_reason": body_health_reason(sample, status, now),
                     "position_stddev_m": math.sqrt(max(0, number(sample.get("xy_variance")) or 0)) if number(sample.get("xy_variance")) is not None else None,
                     "heading_stddev_deg": math.degrees(math.sqrt(max(0, number(sample.get("yaw_variance")) or 0))) if number(sample.get("yaw_variance")) is not None else None,
                     "input_hz": number(status.get("input_hz")),
                     "alignment_source": (self.alignment or {}).get("source"),
                     "aligned_heading_deg": (self.alignment or {}).get("heading_deg"),
                     "alignment_at": (self.alignment or {}).get("aligned_at"),
                     "suggested_heading_deg": rtk_heading if mounting_known else None,
                     "automatic_heading_blocked_reason": "mounting_uncalibrated" if not mounting_known else None,
                     "align_blocked_reason": align_blocked,
                     "can_reset": reset_blocked_reason(status, now) is None,
                     "reset_blocked_reason": reset_blocked_reason(status, now),
                     "observed_at": now,
                     "can_align": ready and paired and evidence.get("stationary_seconds", 0) >= 1,
                     "can_reanchor": ready and evidence.get("stationary_seconds", 0) >= 1,
                     "stationary_seconds": round(evidence.get("stationary_seconds", 0), 2),
                     "anchor_lookup_at": point.get("lookup_at"), "generation": sample.get("generation")}
            if reason != "ready":
                result = {**deepcopy(self.last), "status": "historical", "estimate_status": reason} if self.last else {
                    "source": "cellular_imu", "status": reason}
                return result, state
            rotation = self.alignment["rotation"]
            dx, dy = sample["x"] - baseline["x"], sample["y"] - baseline["y"]
            east, north = math.cos(rotation) * dx - math.sin(rotation) * dy, math.sin(rotation) * dx + math.cos(rotation) * dy
            latitude = point["latitude"] + math.degrees(north / EARTH_RADIUS_M)
            longitude = point["longitude"] + math.degrees(east / (EARTH_RADIUS_M * math.cos(math.radians(point["latitude"]))))
            result = {"source": "cellular_imu", "sensor": "BMI088", "provider": point.get("provider"), "status": "valid",
                      "estimated": True, "latitude": latitude, "longitude": (longitude + 180) % 360 - 180,
                      "coordinate_system": "WGS84", "sampled_at": sample["sampled_at"], "accuracy_m": None,
                      "anchor_lookup_at": point["lookup_at"], "anchor_accuracy_m": point.get("accuracy_m"),
                      "anchor_cell_identity": point.get("cell_identity"), "alignment_source": self.alignment["source"],
                      "relative_uncertainty_m": math.sqrt(sample["xy_variance"] + baseline["xy_variance"]
                          + (dx*dx + dy*dy) * (sample["yaw_variance"] + baseline["yaw_variance"])),
                      "relative_distance_m": math.hypot(dx, dy), "generation": sample["generation"]}
            if coordinate_key(result) is None:
                return {"source": "cellular_imu", "status": "unavailable"}, {**state, "status": "unavailable"}
            self.last = deepcopy(result)
            if now - self._last_saved >= 5:
                self._save()
                self._last_saved = now
            return result, state
