"""Independent modem position sampling; all native queries are read-only."""

from datetime import datetime, timezone
import math
import re
import time

import pynmea2

from .cellular_location import CellularLocationResolver
from .modem_probe import query_responses
from .location_description import GoogleLocationDescriptionResolver
from .cellular_inertial import CellularInertialTracker, healthy_body, source_epoch
from .protocol import ProtocolError


def native_position(reply, now):
    if not reply.get("complete"):
        return {"status": "query_timeout"}
    if not reply.get("ok"):
        return {"status": "query_rejected"}
    raw = reply.get("response", "")
    sentences = re.findall(r"\$[A-Z]{2}RMC,[^\r\n]*", raw)
    for sentence in sentences:
        try:
            message = pynmea2.parse(sentence, check=True)
            if message.status != "A" or not message.datestamp or not message.timestamp:
                continue
            measured = datetime.combine(message.datestamp, message.timestamp, tzinfo=timezone.utc).timestamp()
            latitude, longitude = message.latitude, message.longitude
            if (not message.lat or not message.lon or not math.isfinite(latitude) or not math.isfinite(longitude)
                    or not -85.05112878 <= latitude <= 85.05112878 or not -180 <= longitude <= 180
                    or not -1 <= now - measured <= 3):
                continue
            return {"status": "valid", "source": "module_gnss", "latitude": latitude,
                    "longitude": longitude, "coordinate_system": "WGS84",
                    "sampled_at": measured, "received_at": now, "accuracy_m": None}
        except (ValueError, TypeError, pynmea2.ParseError):
            continue
    # An OK or an undocumented numeric reply is not a WGS84 fix.
    return {"status": "no_coordinates" if not sentences else "no_fix"}


class ModemLocationProbe:
    def __init__(self, config, telemetry, query=query_responses, resolver=None, store=None, reset_imu=None):
        self.config = config
        self.telemetry = telemetry
        self.query = query
        self.resolver = resolver or CellularLocationResolver(config, store=store)
        self.capability_checked = False
        self.description_resolver = GoogleLocationDescriptionResolver(config, store=store)
        self.inertial = CellularInertialTracker(store)
        self.reset_imu_service = reset_imu

    def poll_native(self):
        if not self.config.modem_location_enabled:
            self.telemetry.on_location_sources(module_gnss={"status": "disabled"})
            return
        commands = ["AT$MYGPSPOS?"] if self.capability_checked else ["AT$MYGPSPOS=?", "AT$MYGPSPOS?"]
        try:
            replies = self.query(self.config.modem_at_device, commands, 0.5)
        except (OSError, RuntimeError) as error:
            status = "port_busy" if isinstance(error, BlockingIOError) or "busy" in str(error) else "query_unavailable"
            previous = self.telemetry.latest_network().get("module_gnss") or {}
            update = {"module_query": {"status": status, "queried_at": time.time()}}
            if "latitude" not in previous:
                update["module_gnss"] = {"status": status}
            self.telemetry.on_location_sources(**update)
            return
        self.capability_checked = True
        now = time.time()
        reply = next((value for value in replies if value["command"] == "AT$MYGPSPOS?"), {})
        point = native_position(reply, now)
        self.telemetry.on_location_sources(
            module_gnss=point,
            module_query={"status": point["status"], "command": "AT$MYGPSPOS?", "queried_at": now,
                          "complete": bool(reply.get("complete")), "responding": bool(reply.get("ok"))},
            module_capabilities={"gnss": "verified" if point["status"] == "valid" else "not_verified",
                                 "native_position_query": "responding" if reply.get("ok") else "unconfirmed",
                                 "external_lbs": self.config.cellular_location_provider},
        )

    def poll_cellular(self):
        network = self.telemetry.latest_network()
        result = self.resolver.resolve(network)
        self._accept_cellular(result)

    def _accept_cellular(self, result):
        current = self.resolver.observe(self.telemetry.latest_network())
        if current and result.get("cell_identity") and list(current[1:]) != result["cell_identity"]:
            result = {**result, "status": "rate_limited"}
            result.pop("latitude", None)
            result.pop("longitude", None)
        if result.get("status") == "valid" and result.get("lookup_at") is not None:
            self.inertial.observe_anchor(result, self.telemetry.body_inertial_at(result["lookup_at"]))
        self.telemetry.on_location_sources(cellular_location=result)
        return result

    def poll_inertial(self):
        if not self.config.cellular_inertial_enabled:
            self.telemetry.on_location_sources(cellular_imu={"status": "disabled", "source": "cellular_imu"})
            return
        snapshot = self.telemetry.geo_tracker.snapshot()
        point, state = self.inertial.update(
            self.telemetry.body_inertial_evidence(), self.telemetry.localization_diagnostics(),
            snapshot.get("display_georeference") or {}, self.telemetry.robot,
        )
        self.telemetry.on_location_sources(cellular_imu=point, inertial_location_state=state)

    def align_heading(self, payload):
        if not self.config.cellular_inertial_enabled:
            raise ProtocolError("GEO_IMU_DISABLED", "Geographic IMU estimates are disabled")
        return self.inertial.align_heading(payload.get("heading_deg"), self.telemetry.body_inertial_evidence())

    def reanchor(self, payload):
        if not self.config.cellular_inertial_enabled:
            raise ProtocolError("GEO_IMU_DISABLED", "Geographic IMU estimates are disabled")
        self.inertial.require_stationary(self.telemetry.body_inertial_evidence())
        result = self.resolver.resolve(self.telemetry.latest_network(), force=True)
        if result.get("status") != "valid":
            raise ProtocolError("GEO_REANCHOR_FAILED", result.get("status", "lookup_failed"),
                                details={"next_lookup_at": result.get("next_lookup_at")})
        result = self._accept_cellular(result)
        if result.get("status") != "valid":
            raise ProtocolError("GEO_REANCHOR_FAILED", "Serving cell changed during the Google lookup")
        self.inertial.require_paired_anchor(result["lookup_at"], self.telemetry.body_inertial_evidence())
        self.poll_inertial()
        return {"status": "completed", "anchor_lookup_at": result["lookup_at"]}

    def reset_imu(self, payload):
        if not self.config.cellular_inertial_enabled:
            raise ProtocolError("GEO_IMU_DISABLED", "Geographic IMU estimates are disabled")
        if self.reset_imu_service is None:
            raise ProtocolError("GEO_RESET_UNAVAILABLE", "BMI088 reset service is unavailable")
        before = self.telemetry.body_inertial_evidence()
        self.inertial.require_reset_stationary(before)
        self.reset_imu_service()
        self.inertial.invalidate_after_reset()
        self.poll_inertial()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            current = self.telemetry.body_inertial_evidence()
            sample, status = current.get("sample") or {}, current.get("status") or {}
            if (healthy_body(sample, status, time.time())
                    and source_epoch(sample) != source_epoch(before.get("sample") or {})
                    and status.get("generation") != (before.get("status") or {}).get("generation")):
                self.poll_inertial()
                return {"status": "completed", "generation": sample["generation"],
                        "requires_reanchor": True, "requires_heading_alignment": True}
            time.sleep(.05)
        raise ProtocolError("GEO_RESET_TIMEOUT", "BMI088 reset accepted; stationary recalibration did not finish within 20 seconds")

    def poll_description(self):
        snapshot = self.telemetry.geo_tracker.snapshot()
        description = self.description_resolver.resolve(snapshot.get("selected"), self.resolver._key)
        self.telemetry.geo_tracker.set_description(description)


if __name__ == "__main__":
    import argparse
    import json
    from types import SimpleNamespace

    from .config import TelemetryConfig
    from .modem_probe import parse_cells, query
    from .safety_policy import RuntimeSafetyState
    from .telemetry_collector import TelemetryCollector

    parser = argparse.ArgumentParser(description="Read modem position and optionally look up its serving cell")
    parser.add_argument("--device", default="/dev/ttyUSB2")
    parser.add_argument("--provider", choices=["disabled", "opencellid", "google"], default="disabled")
    parser.add_argument("--key-file", default=TelemetryConfig().cellular_location_api_key_file)
    args = parser.parse_args()
    config = TelemetryConfig(modem_at_device=args.device, modem_location_enabled=True,
                             cellular_location_provider=args.provider,
                             cellular_location_api_key_file=args.key_file)
    collector = TelemetryCollector(SimpleNamespace(current_map_id="", current_map_version=""), RuntimeSafetyState())
    raw = query(args.device, identity=True)
    collector.on_network("", None, cells=parse_cells(raw), source=args.device)
    probe = ModemLocationProbe(config, collector)
    probe.poll_native()
    probe.poll_cellular()
    print(json.dumps(collector.update_geo_location(), ensure_ascii=False, indent=2))
