"""Opt-in NR/LTE cell lookups with bounded requests and no IP fallback."""

from collections import OrderedDict
from copy import deepcopy
import math
import json
import os
import threading
from pathlib import Path
import time

import requests



PROVIDERS = {
    "opencellid": "https://opencellid.org/cell/get",
    "google": "https://www.googleapis.com/geolocation/v1/geolocate",
}


def cell_identity(cell):
    radio = {"NR5G-SA": "nr", "LTE": "lte"}.get(cell.get("radio"))
    if not radio:
        raise ValueError("radio must provide a full NR or LTE serving-cell identity")
    mcc, mnc = int(cell["mcc"], 10), int(cell["mnc"], 10)
    # Quectel QENG reports the full cell identity and TAC as hexadecimal strings.
    cid, tac = int(cell["cell_id"], 16), int(cell["tac"], 16)
    if not (1 <= mcc <= 999 and 0 <= mnc <= 999):
        raise ValueError("invalid PLMN")
    if not (0 <= cid < (1 << (36 if radio == "nr" else 28))):
        raise ValueError("cell identity out of range for radio")
    if not (0 <= tac < (1 << (24 if radio == "nr" else 16))):
        raise ValueError("TAC out of range for radio")
    return radio, mcc, mnc, tac, cid


def google_request(identity):
    radio, mcc, mnc, tac, cid = identity
    tower = {"mobileCountryCode": mcc, "mobileNetworkCode": mnc, "locationAreaCode": tac,
             "newRadioCellId" if radio == "nr" else "cellId": cid}
    return {"radioType": radio, "considerIp": False, "cellTowers": [tower]}


def provider_position(provider, payload):
    if not isinstance(payload, dict):
        raise ValueError("invalid provider response")
    if provider == "google":
        point = payload.get("location") or {}
        latitude, longitude, accuracy = point.get("lat"), point.get("lng"), payload.get("accuracy")
    else:
        if payload.get("error") or payload.get("code"):
            code = str(payload.get("code"))
            status = {"2": "authentication_required", "7": "quota_exceeded"}.get(code, "lookup_failed")
            if code == "1" and str(payload.get("error", "")).lower() == "cell not found":
                status = "cell_not_found"
            return {"status": status}
        latitude, longitude, accuracy = payload.get("lat"), payload.get("lon"), payload.get("range")
    if any(value is None or isinstance(value, bool) for value in (latitude, longitude)):
        raise ValueError("missing provider coordinates")
    latitude, longitude = float(latitude), float(longitude)
    if not (math.isfinite(latitude) and math.isfinite(longitude)
            and -85.05112878 <= latitude <= 85.05112878 and -180 <= longitude <= 180):
        raise ValueError("invalid provider coordinates")
    try:
        accuracy = float(accuracy) if not isinstance(accuracy, bool) else None
    except (TypeError, ValueError):
        accuracy = None
    return {"status": "valid", "latitude": latitude, "longitude": longitude,
            "accuracy_m": accuracy if accuracy is not None and math.isfinite(accuracy) and accuracy > 0 else None,
            "coordinate_system": "WGS84", "provider": provider, "source": "cellular"}


class CellularLocationResolver:
    def __init__(self, config, session=None, clock=time.monotonic, store=None):
        self.config = config
        self.session = session or requests.Session()
        self.clock = clock
        self.store = store
        self._lock = threading.RLock()
        self.cache = OrderedDict()
        self.next_request = 0.0
        self._credentials = None
        self._identity = None
        self._pending_since = None
        self._last_attempt_at = None
        self.audit = []
        if store is not None:
            saved = store.get_metadata("geo_location.cellular.v2")
            if isinstance(saved, dict):
                self.audit = [row for row in saved.get("audit", [])[-256:] if isinstance(row, dict)]
                self._identity = tuple(saved["identity"]) if isinstance(saved.get("identity"), list) else None
                self._pending_since = saved.get("pending_since")
                self._last_attempt_at = saved.get("last_attempt_at")
                for item in saved.get("cache", [])[-128:]:
                    if isinstance(item, dict) and isinstance(item.get("identity"), list) and isinstance(item.get("result"), dict):
                        self.cache[tuple(item["identity"])] = item["result"]
            else:
                self._restore_legacy_snapshot()

    def _restore_legacy_snapshot(self):
        path = getattr(self.store, "path", None)
        if not path:
            return
        try:
            saved = json.loads((Path(path).parent / "geo-location.json").read_text())
            point = saved["sources"]["cellular"]
            lookup = point["lookup_at"]
            sampled = saved["cells_sampled_at"]
            if (point.get("status") != "valid" or point.get("provider") != self.config.cellular_location_provider
                    or not isinstance(lookup, (int, float)) or not math.isfinite(lookup)
                    or not isinstance(sampled, (int, float)) or not lookup <= sampled <= time.time()
                    or point.get("sampled_at") != sampled):
                return
            identity = self.observe({"cells": saved["cells"]})
            if identity is None:
                return
            checked = provider_position("google", {"location": {"lat": point["latitude"], "lng": point["longitude"]},
                                                    "accuracy": point.get("accuracy_m")})
            self.cache[identity] = {**checked, "provider": point["provider"], "lookup_at": lookup,
                                    "cell_identity": list(identity[1:])}
            self._last_attempt_at = lookup
            self._persist()
        except (OSError, KeyError, TypeError, ValueError):
            return

    def _persist(self):
        if self.store is not None:
            self.store.set_metadata("geo_location.cellular.v2", {
                "identity": list(self._identity) if self._identity else None,
                "pending_since": self._pending_since, "last_attempt_at": self._last_attempt_at,
                "audit": self.audit,
                "cache": [{"identity": list(key), "result": value} for key, value in self.cache.items()],
            })

    def observe(self, network, now=None):
        identities = []
        for cell in network.get("cells") or []:
            try:
                identities.append(cell_identity(cell))
            except (KeyError, TypeError, ValueError):
                continue
        if not identities:
            return None
        identity = (self.config.cellular_location_provider, *next((c for c in identities if c[0] == "nr"), identities[0]))
        with self._lock:
            if self._identity is not None and identity != self._identity and self._pending_since is None:
                self._pending_since = time.time() if now is None else now
            changed = identity != self._identity
            self._identity = identity
            if changed:
                self._persist()
        return identity

    def _key(self):
        value = os.environ.get(self.config.cellular_location_api_key_env, "").strip()
        if value:
            return value
        path = self.config.cellular_location_api_key_file
        if not path:
            return ""
        try:
            return Path(path).read_text().strip()
        except FileNotFoundError:
            return ""

    def resolve(self, network, now=None, motion=None, force=False):
        with self._lock:
            return self._resolve(network, time.time() if now is None else now, force)

    def _resolve(self, network, now, force):
        now = time.time() if now is None else now
        provider = self.config.cellular_location_provider
        state = {"provider": provider, "source": "cellular"}
        if provider == "disabled":
            return {**state, "status": "disabled"}
        if provider not in PROVIDERS:
            return {**state, "status": "configuration_error"}
        try:
            key = self._key()
        except (OSError, UnicodeError):
            return {**state, "status": "credential_unreadable"}
        if not key:
            return {**state, "status": "credentials_required"}
        credentials = (provider, key)
        if self._credentials is not None and credentials != self._credentials:
            self.cache = OrderedDict((k, v) for k, v in self.cache.items() if v.get("status") == "valid")
        self._credentials = credentials
        try:
            sampled_at = float(network.get("sampled_at"))
        except (TypeError, ValueError):
            return {**state, "status": "no_cell_data"}
        if not math.isfinite(sampled_at) or not 0 <= now - sampled_at <= 30:
            return {**state, "status": "stale_cell_data"}
        cache_key = self.observe(network, now)
        if cache_key is None:
            return {**state, "status": "unsupported_cell_data"}
        identity = cache_key[1:]
        monotonic_now = self.clock()
        minimum = max(1, self.config.cellular_location_min_interval_seconds)
        daily = max(minimum, self.config.cellular_location_cache_seconds)
        cached = self.cache.get(cache_key)
        policy = "cell_changed" if self._pending_since is not None else "same_cell_daily"
        interval = minimum if self._pending_since is not None else daily
        earliest = max(now + max(0, self.next_request - monotonic_now),
                       (self._last_attempt_at + minimum) if isinstance(self._last_attempt_at, (int, float)) else now)
        last_lookup = cached.get("lookup_at") if cached else None
        due = now if self._pending_since is not None or force or last_lookup is None else last_lookup + daily
        changed_after_lookup = (self._pending_since is not None and last_lookup is not None
                                and last_lookup < self._pending_since)
        if cached and cached.get("status") != "valid" and not changed_after_lookup:
            retry = daily if cached.get("status") in {"authentication_required", "quota_exceeded", "cell_not_found"} else minimum
            due = last_lookup + retry
            if force:
                due = now
        due = max(due, earliest)
        metadata = {"refresh_interval_seconds": interval, "refresh_policy": "manual" if force else policy,
                    "next_lookup_at": due, "pending_since": self._pending_since, "cell_identity": list(identity)}
        if not force and not changed_after_lookup and cached and now < due:
            self.cache.move_to_end(cache_key)
            return {**deepcopy(cached), **metadata, "sampled_at": sampled_at, "cached": True}
        if now < due:
            return {**state, **metadata, "status": "rate_limited"}
        self.next_request = monotonic_now + minimum
        self._last_attempt_at = now
        attempt = {"lookup_at": now, "provider": provider, "cell_identity": list(identity),
                   "reason": "manual" if force else "cell_changed" if self._pending_since is not None
                   else "initial" if last_lookup is None else "same_cell_daily",
                   "pending_since": self._pending_since, "previous_lookup_at": last_lookup,
                   "previous_status": cached.get("status") if cached else None,
                   "minimum_interval_seconds": minimum, "daily_interval_seconds": daily,
                   "status": "in_flight"}
        self.audit.append(attempt)
        self.audit = self.audit[-256:]
        self._persist()
        try:
            timeout = min(10, max(0.2, self.config.cellular_location_timeout_seconds))
            options = {"timeout": timeout, "allow_redirects": False}
            if self.config.cellular_location_proxy_url:
                options["proxies"] = {"https": self.config.cellular_location_proxy_url}
            if provider == "google":
                response = self.session.post(PROVIDERS[provider], params={"key": key},
                                             json=google_request(identity), **options)
            else:
                radio, mcc, mnc, tac, cid = identity
                response = self.session.get(PROVIDERS[provider], params={
                    "key": key, "mcc": mcc, "mnc": mnc, "lac": tac, "cellid": cid,
                    "radio": "NR" if radio == "nr" else "LTE", "format": "json",
                }, **options)
            if response.status_code in {401, 403}:
                result = {**state, "status": "authentication_required"}
            elif response.status_code == 429:
                result = {**state, "status": "quota_exceeded"}
            elif response.status_code == 404:
                result = {**state, "status": "cell_not_found"}
            elif response.status_code != 200:
                result = {**state, "status": "lookup_failed"}
            else:
                result = {**state, **provider_position(provider, response.json())}
        except requests.exceptions.JSONDecodeError:
            result = {**state, "status": "invalid_response"}
        except requests.RequestException:
            # Exceptions can embed a credential-bearing URL; never publish it.
            result = {**state, "status": "network_error"}
        except (TypeError, ValueError):
            result = {**state, "status": "invalid_response"}
        result["lookup_at"] = now
        result["cell_identity"] = list(identity)
        attempt["status"] = result.get("status")
        attempt["elapsed_seconds"] = round(max(0, self.clock() - monotonic_now), 3)
        self.cache[cache_key] = result
        if result.get("status") == "valid":
            self._pending_since = None
        while len(self.cache) > 128:
            self.cache.popitem(last=False)
        self._persist()
        retry = daily if result.get("status") in {"valid", "authentication_required", "quota_exceeded", "cell_not_found"} else minimum
        return {**deepcopy(result), **metadata, "sampled_at": sampled_at, "cached": False,
                "next_lookup_at": now + retry, "pending_since": self._pending_since}
