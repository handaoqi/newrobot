"""Atomic private credentials and a public, runtime map configuration."""

import fcntl
import json
import os
from pathlib import Path
import tempfile

from django.conf import settings
from django.utils import timezone


def _configuration_path():
    return Path(os.environ.get("AMAP_CONFIGURATION_FILE", "/opt/roamerx/shared/amap-configuration.json"))


def _load(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _base_configuration():
    path = Path(os.environ.get("SCENE_MAP_CONFIG_FILE", str(Path(settings.BASE_DIR).parent / "frontend/public/scene-map-config.json")))
    return _load(path)


def security_code():
    private = _load(_configuration_path())
    if "security_code" in private:
        return str(private["security_code"] or "").strip()
    value = os.environ.get("AMAP_SECURITY_JS_CODE", "").strip()
    if value:
        return value
    try:
        return Path(os.environ.get("AMAP_SECURITY_JS_CODE_FILE", "/opt/roamerx/shared/amap-security.key")).read_text().strip()
    except (OSError, UnicodeError):
        return ""


def public_configuration():
    value = _base_configuration()
    private = _load(_configuration_path())
    amap = value.get("amap") if isinstance(value.get("amap"), dict) else {}
    value["amap"] = {"enabled": private.get("enabled", amap.get("enabled", False)) is True,
                     "key": str(private.get("key", amap.get("key", "")) or ""),
                     "serviceHost": "/api/amap-service", "version": "2.0"}
    return value


def configuration_status():
    public = public_configuration()["amap"]
    return {"enabled": public["enabled"], "key": public["key"], "security_code_configured": bool(security_code()),
            "service_host": "/api/amap-service", "updated_at": _load(_configuration_path()).get("updated_at")}


def save_configuration(*, enabled, key, new_security_code=""):
    path = _configuration_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    temporary = None
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        secret = new_security_code or security_code()
        if enabled and (not key or not secret):
            raise ValueError("启用高德需要 JS Key 和安全密钥")
        value = {"enabled": enabled, "key": key, "security_code": secret, "updated_at": timezone.now().isoformat()}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".amap-configuration-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        temporary.replace(path)
        return configuration_status()
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
        os.close(lock_fd)
