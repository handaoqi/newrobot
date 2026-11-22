from datetime import timedelta
import ipaddress
import uuid

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from monitoring.models import SshCollectionState, SshCommand, SshSession
from monitoring.protocol import ProtocolError, normalize_timestamp


RETENTION = timedelta(days=7)


def recent_sessions(robot):
    return SshSession.objects.select_related("robot__ssh_collection").filter(robot=robot).filter(
        Q(ended_at__isnull=True) | Q(ended_at__gte=timezone.now() - RETENTION)
    )


def collection_status(robot):
    state = SshCollectionState.objects.filter(robot=robot).first()
    now = timezone.now()
    status = state.status if state else "not_installed"
    if state and now - state.received_at > timedelta(seconds=15):
        status = "stale"
    return {
        "status": status,
        "observed_at": state.received_at if state else None,
        "server_time": now,
        "online_count": recent_sessions(robot).filter(ended_at__isnull=True).count()
        if status == "available" else None,
    }


def serialize_session(session):
    now = timezone.now()
    state = getattr(session.robot, "ssh_collection", None)
    end = session.ended_at or (state.observed_at + (now - state.received_at) if state else now)
    return {
        "id": str(session.pk), "username": session.username,
        "client_ip": session.client_ip, "client_port": session.client_port,
        "source_ip": session.source_ip, "source_port": session.source_port,
        "client_program": session.client_program, "source_kind": session.source_kind,
        "tty": session.tty, "started_at": session.started_at,
        "ended_at": session.ended_at, "last_seen_at": session.last_seen_at,
        "duration_seconds": max(0, int((end - session.started_at).total_seconds())),
        "sampled_at": now,
        "command_capture": session.command_capture,
    }


def page_number(request):
    try:
        page = int(request.query_params.get("page", 1))
        if page < 1:
            raise ValueError
        return page
    except (ValueError, TypeError):
        raise ValidationError({"page": "页码必须是正整数"})


def paginated(queryset, page, serialize, size=50):
    count = queryset.count()
    start = (page - 1) * size
    return {
        "count": count, "page": page,
        "has_next": start + size < count,
        "results": [serialize(item) for item in queryset[start:start + size]],
    }


@transaction.atomic
def ingest_activity(robot, payload):
    observed = normalize_timestamp(payload.get("observed_at"))
    active = payload.get("sessions", [])
    events = payload.get("events", [])
    if not isinstance(active, list) or not isinstance(events, list) or len(events) > 100:
        raise ProtocolError("INVALID_MESSAGE", "Invalid SSH activity batch")
    cutoff = timezone.now() - RETENTION
    boot_id = str(payload.get("boot_id", ""))[:64]

    def upsert(raw):
        sid = uuid.UUID(str(raw["id"]))
        started = normalize_timestamp(raw["started_at"])
        ended = normalize_timestamp(raw["ended_at"]) if raw.get("ended_at") else None
        if ended and ended < cutoff:
            return None
        if ended and ended < started:
            raise ValueError("Invalid SSH duration")
        seen = normalize_timestamp(raw["last_seen_at"])
        previous = SshSession.objects.filter(pk=sid).first()
        if previous and previous.robot_id != robot.pk:
            raise ValueError("SSH session belongs to another robot")
        # Old retries may contain pre-disconnect versions of the same session.
        if previous and previous.last_seen_at > seen:
            return previous
        source = {}
        # Omitted fields from an older collector must not erase known origins.
        if "source_ip" in raw:
            source["source_ip"] = str(ipaddress.ip_address(raw["source_ip"])) if raw["source_ip"] else None
        if "source_port" in raw:
            port = raw["source_port"]
            if port is not None and (type(port) is not int or not 1 <= port <= 65535):
                raise ValueError("Invalid SSH source port")
            source["source_port"] = port
        for field, limit in (("client_program", 80), ("source_kind", 16)):
            if field in raw:
                if not isinstance(raw[field], str):
                    raise ValueError("Invalid SSH source metadata")
                source[field] = raw[field][:limit]
        session, _ = SshSession.objects.update_or_create(pk=sid, defaults={
            "robot": robot, "boot_id": str(raw["boot_id"])[:64],
            "login_id": str(raw["login_id"])[:64],
            "username": str(raw["username"])[:150],
            "client_ip": str(raw.get("client_ip", ""))[:255],
            "client_port": raw.get("client_port"), "tty": str(raw.get("tty", ""))[:128],
            "started_at": started, "ended_at": ended, "last_seen_at": seen,
            "command_capture": str(raw.get("command_capture", "not_enabled"))[:24],
            **source,
        })
        return session

    try:
        for event in events:
            if event["type"] == "session":
                upsert(event["session"])
            elif event["type"] == "command":
                if not isinstance(event["text"], str):
                    raise ValueError("Invalid SSH command text")
                occurred = normalize_timestamp(event["occurred_at"])
                if occurred < cutoff:
                    continue
                session = upsert(event["session"])
                if session:
                    command, _ = SshCommand.objects.get_or_create(
                        pk=uuid.UUID(str(event["id"])),
                        defaults={"session": session, "occurred_at": occurred, "text": event["text"]},
                    )
                    if command.session_id != session.pk:
                        raise ValueError("SSH command belongs to another session")
            else:
                raise ValueError("Invalid SSH event type")
        state = SshCollectionState.objects.filter(robot=robot).first()
        if not state or observed > state.observed_at:
            status = payload.get("status", "unavailable")
            if status not in {"available", "unavailable", "not_installed"}:
                raise ValueError("Invalid SSH collector status")
            if status == "available":
                ids = [upsert(raw).pk for raw in active]
                SshSession.objects.filter(robot=robot, ended_at__isnull=True).exclude(pk__in=ids).filter(
                    last_seen_at__lte=observed,
                ).update(ended_at=observed, last_seen_at=observed)
            SshCollectionState.objects.update_or_create(robot=robot, defaults={
                "observed_at": observed, "received_at": timezone.now(), "status": status, "boot_id": boot_id,
            })
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ProtocolError("INVALID_MESSAGE", "Invalid SSH activity data") from exc
    return {"boot_id": boot_id, "cursor": payload.get("cursor", 0), "spool_id": payload.get("spool_id", "")}


def prune_activity():
    cutoff = timezone.now() - RETENTION
    commands, _ = SshCommand.objects.filter(occurred_at__lt=cutoff).delete()
    sessions, _ = SshSession.objects.filter(ended_at__lt=cutoff).delete()
    return {"commands": commands, "sessions": sessions}
