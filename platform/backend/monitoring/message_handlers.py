from __future__ import annotations

import logging
import uuid
from collections.abc import Callable

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import (
    CommandEvent,
    InboundMessage,
    RemoteCommand,
    Robot,
    RobotCommand,
    RobotSession,
    TaskExecution,
    TaskExecutionEvent,
    SpeechTemplate,
    TrajectoryBatchReceipt,
    TrajectoryPoint,
    DebugLogSession,
    MapNavigationBoundary,
    PatrolLoopSession,
)
from .protocol import MessageEnvelope, ProtocolError, parse_message
from .realtime_gateway import realtime_publisher
from .serializers import EventSerializer, TaskExecutionSerializer
from .services.alert_service import AlertService
from .services.task_service import TaskExecutionService, TaskStateError
from .services.patrol_loop_service import PatrolLoopService
from .services.telemetry_service import TelemetryService
from .services.system_log_service import emit_center_log, ingest_batch
from .services.trajectory_distance_service import update_patrol_loop_distance
from .services.sqlite_retry import is_sqlite_lock_error, with_sqlite_lock_retry
from .services import tts_service
from .services.alert_skill_service import resolve_alert_template


ResponsePublisher = Callable[[str, dict, int, bool], None]
LOGGER = logging.getLogger(__name__)

_TELEMETRY_AUDIT_FIELDS = (
    "sampled_at",
    "state_version",
    "pose",
    "power",
    "network",
    "audio",
    "storage",
    "runtime",
    "current_map",
    "map_set",
)
_LOCALIZATION_AUDIT_FIELDS = (
    "sampled_at",
    "fresh",
    "sample_age_seconds",
    "status",
    "source_status",
    "coord_type",
    "quality",
    "decision",
    "recovery",
    "imu_cross_check",
    "time_diagnostics",
)
_MAPPING_AUDIT_FIELDS = (
    "state",
    "process_alive",
    "save_progress",
    "rtk_alignment",
    "readiness",
    "ready_for_motion",
    "ready_for_save",
    "optimization",
    "origin",
    "global_enu",
    "origin_status",
    "mapping_type",
    "slam_process_alive",
    "slam_warmup",
    "mapping_capture_enabled",
    "imu_initialized",
    "slam_pose_ready",
    "ready_for_mapping",
    "odometry",
)
_POWER_MODE_AUDIT_FIELDS = (
    "mode",
    "transition_state",
    "auto_charge_enabled",
    "last_error",
    "updated_at",
    "last_warning",
    "reboot_required",
    "leg_power_state",
    "charge_stage",
    "charge_stage_detail",
)

_LOCALIZATION_PROGRESS_COMMAND_TYPES = {
    "nav.initial_pose",
    "nav.relocalize",
    "task.start",
}


def _localization_list_identity(item: dict, kind: str):
    if kind == "stages":
        stage = str(item.get("stage") or "")
        return ("stage", stage) if stage else None
    number = item.get("candidate_number", item.get("index"))
    if number is None:
        return None
    return (
        "attempt",
        str(item.get("stage") or item.get("source") or ""),
        str(number),
    )


def _merge_localization_list(previous, incoming, kind: str) -> list:
    previous = previous if isinstance(previous, list) else []
    incoming = incoming if isinstance(incoming, list) else []
    merged = [dict(item) if isinstance(item, dict) else item for item in previous]
    positions = {
        identity: index
        for index, item in enumerate(merged)
        if isinstance(item, dict)
        for identity in [_localization_list_identity(item, kind)]
        if identity is not None
    }
    for raw_item in incoming:
        if not isinstance(raw_item, dict):
            if raw_item not in merged:
                merged.append(raw_item)
            continue
        item = dict(raw_item)
        identity = _localization_list_identity(item, kind)
        if identity is None or identity not in positions:
            if identity is not None:
                positions[identity] = len(merged)
            merged.append(item)
            continue
        index = positions[identity]
        merged[index] = _deep_merge_localization_mapping(merged[index], item)
    return merged


def _deep_merge_localization_mapping(previous, incoming) -> dict:
    previous = previous if isinstance(previous, dict) else {}
    incoming = incoming if isinstance(incoming, dict) else {}
    merged = dict(previous)
    for key, value in incoming.items():
        old_value = merged.get(key)
        if isinstance(value, dict) and isinstance(old_value, dict):
            merged[key] = _deep_merge_localization_mapping(old_value, value)
        elif key in {"attempts", "stages"} and isinstance(value, list):
            merged[key] = _merge_localization_list(old_value, value, key)
        else:
            merged[key] = value
    return merged


def _merge_localization_command_result(previous, incoming) -> dict:
    """Retain complete progress evidence when a later packet is partial."""
    return _deep_merge_localization_mapping(previous, incoming)


def _public_media_url(saved_path: str) -> str:
    base_url = str(getattr(settings, "PUBLIC_BASE_URL", "") or "").rstrip("/")
    media_url = str(settings.MEDIA_URL).strip("/")
    return f"{base_url}/{media_url}/{saved_path.lstrip('/')}"


def _queue_waypoint_speech(
    execution: TaskExecution,
    robot: Robot,
    waypoint_index: int | None = None,
    waypoint_id: str = "",
):
    waypoints = (execution.route_snapshot or {}).get("waypoints") or []
    if waypoint_id:
        waypoint_index = next(
            (
                index
                for index, waypoint in enumerate(waypoints)
                if str(waypoint.get("waypoint_id") or "") == str(waypoint_id)
            ),
            None,
        )
    if waypoint_index is None:
        return None
    if waypoint_index < 0 or waypoint_index >= len(waypoints):
        return None
    waypoint = waypoints[waypoint_index]
    if str(waypoint.get("speech_mode") or "").strip().lower() == "disabled":
        return None
    template_id = waypoint.get("speech_template_id")
    if not template_id:
        return None
    duplicate_filter = {
        "robot": robot,
        "action": "play_audio",
        "payload__source": "patrol_waypoint_speech",
        "payload__task_execution_id": str(execution.id),
        "payload__waypoint_index": waypoint_index,
    }
    if RobotCommand.objects.filter(**duplicate_filter).exists():
        return None
    template = SpeechTemplate.objects.filter(
        id=template_id,
        category__name=settings.INSPECTION_SPEECH_CATEGORY_NAME,
    ).first()
    if not template:
        LOGGER.warning("waypoint speech template unavailable execution=%s waypoint=%s", execution.id, waypoint_index)
        return None
    try:
        saved_path, cache_hit = tts_service.synthesize_speech(template.text)
    except Exception:
        LOGGER.exception("waypoint speech synthesis failed execution=%s waypoint=%s", execution.id, waypoint_index)
        return None
    return RobotCommand.objects.create(
        robot=robot,
        action="play_audio",
        payload={
            "audio_url": _public_media_url(saved_path),
            "audio_name": template.name,
            "text": template.text,
            "source": "patrol_waypoint_speech",
            "content_type": "audio/mpeg",
            "tts_cache_hit": cache_hit,
            "task_execution_id": str(execution.id),
            "waypoint_index": waypoint_index,
            "waypoint_id": waypoint.get("waypoint_id", ""),
            "blocking_fifo": True,
        },
    )


MAPPING_DIVERGED_SPEECH = "建图定位已发散，请立即停止移动。请到地图页停止并生成救援地图。"


def _queue_mapping_divergence_speech(robot: Robot, payload: dict):
    session_id = str((payload.get("attributes") or {}).get("mapping_session_id") or "")
    duplicate_filter = {
        "robot": robot,
        "action": "play_audio",
        "payload__source": "mapping_divergence_speech",
    }
    if session_id:
        duplicate_filter["payload__mapping_session_id"] = session_id
    if RobotCommand.objects.filter(**duplicate_filter).exists():
        return None
    try:
        saved_path, cache_hit = tts_service.synthesize_speech(MAPPING_DIVERGED_SPEECH)
    except Exception:
        LOGGER.exception("mapping divergence speech synthesis failed robot=%s", robot.code)
        return None
    return RobotCommand.objects.create(
        robot=robot,
        action="play_audio",
        payload={
            "audio_url": _public_media_url(saved_path),
            "audio_name": "建图定位已发散",
            "text": MAPPING_DIVERGED_SPEECH,
            "source": "mapping_divergence_speech",
            "dual_output": True,
            "allow_single_fallback": True,
            "content_type": "audio/mpeg",
            "tts_cache_hit": cache_hit,
            "mapping_session_id": session_id,
            "alert_event_id": payload.get("event_id", ""),
        },
    )


def _queue_low_battery_alert_speech(robot: Robot, payload: dict):
    attributes = payload.get("attributes") or {}
    episode_id = str(attributes.get("low_battery_episode_id") or payload.get("event_id") or "")
    threshold = int(attributes.get("threshold_percent") or 20)
    skill_key, template_name = {
        10: ("low_battery_10", "低电量告警（低于10%）"),
        6: ("low_battery_6", "低电量告警（低于6%）"),
    }.get(threshold, ("low_battery_return_charge", "低电量停车告警"))
    duplicate_filter = {
        "robot": robot,
        "action": "play_audio",
        "payload__source": "low_battery_alert_speech",
        "payload__low_battery_episode_id": episode_id,
        "payload__alert_skill": skill_key,
    }
    if RobotCommand.objects.filter(**duplicate_filter).exists():
        return None
    template = resolve_alert_template(skill_key, template_name)
    if not template:
        LOGGER.warning("low-battery alert speech skill is disabled or has no template robot=%s", robot.code)
        return None
    try:
        saved_path, cache_hit = tts_service.synthesize_speech(template.text)
    except Exception:
        LOGGER.exception("low-battery return speech synthesis failed robot=%s", robot.code)
        return None
    RobotCommand.objects.filter(
        robot=robot,
        action="play_audio",
        status="queued",
        payload__source="patrol_waypoint_speech",
    ).update(
        status="superseded",
        error_message="低电量停车告警已中止巡检点位播报",
        updated_at=timezone.now(),
    )
    return RobotCommand.objects.create(
        robot=robot,
        action="play_audio",
        payload={
            "audio_url": _public_media_url(saved_path),
            "audio_name": template.name,
            "text": template.text,
            "source": "low_battery_alert_speech",
            "alert_skill": skill_key,
            "dual_output": True,
            "allow_single_fallback": True,
            "priority": "critical",
            "content_type": "audio/mpeg",
            "tts_cache_hit": cache_hit,
            "low_battery_episode_id": episode_id,
            "threshold_percent": threshold,
            "alert_event_id": payload.get("event_id", ""),
        },
    )


def _queue_obstacle_speech(execution: TaskExecution, robot: Robot, payload: dict):
    """Queue the fixed recovery announcement selected by the robot-side stage."""
    stage_skills = {
        "obstacle_detected": ("obstacle_detected", "发现障碍物"),
        "recovery_attempt": ("avoidance", "后退尝试避障"),
        "leave_route": ("dissuasion", "劝阻离开线路"),
    }
    stage = str(payload.get("speech_stage") or "")
    skill = stage_skills.get(stage)
    if not skill:
        LOGGER.warning("unsupported obstacle speech stage execution=%s stage=%s", execution.id, stage)
        return None
    skill_key, title = skill
    attempt = int(payload.get("recovery_attempt") or 0)
    episode_id = str(payload.get("obstacle_episode_id") or "")
    duplicate_filter = {
        "robot": robot,
        "action": "play_audio",
        "payload__source": "patrol_obstacle_speech",
        "payload__task_execution_id": str(execution.id),
        "payload__speech_stage": stage,
        "payload__recovery_attempt": attempt,
    }
    if episode_id:
        duplicate_filter["payload__obstacle_episode_id"] = episode_id
    if RobotCommand.objects.filter(**duplicate_filter).exists():
        return None
    template = resolve_alert_template(skill_key, title)
    if not template:
        LOGGER.warning("obstacle speech template missing execution=%s title=%s", execution.id, title)
        return None
    try:
        saved_path, cache_hit = tts_service.synthesize_speech(template.text)
    except Exception:
        LOGGER.exception("obstacle speech synthesis failed execution=%s title=%s", execution.id, title)
        return None
    return RobotCommand.objects.create(
        robot=robot,
        action="play_audio",
        payload={
            "audio_url": _public_media_url(saved_path),
            "audio_name": template.name,
            "text": template.text,
            "source": "patrol_obstacle_speech",
            "alert_skill": skill_key,
            "dual_output": True,
            "allow_single_fallback": True,
            "content_type": "audio/mpeg",
            "tts_cache_hit": cache_hit,
            "task_execution_id": str(execution.id),
            "obstacle_episode_id": episode_id,
            "speech_stage": stage,
            "recovery_attempt": attempt,
            "front_obstacle_distance_m": payload.get("front_obstacle_distance_m"),
        },
    )


def _event_time(payload: dict, *keys: str):
    from .protocol import normalize_timestamp

    for key in keys:
        if payload.get(key):
            return normalize_timestamp(payload[key])
    return timezone.now()


def _selected_fields(value, fields: tuple[str, ...]) -> dict:
    value = value if isinstance(value, dict) else {}
    return {field: value[field] for field in fields if field in value}


def _telemetry_audit_payload(envelope: MessageEnvelope, *, preserve_full: bool = False) -> dict:
    """Keep status audit rows useful without duplicating every large snapshot."""

    if envelope.message_type != "telemetry.status" or preserve_full:
        return envelope.raw
    sample_every = int(getattr(settings, "INBOUND_TELEMETRY_FULL_PAYLOAD_SAMPLE_EVERY", 150))
    keep_full_sample = sample_every > 0 and envelope.message_id.int % sample_every == 0
    raw = dict(envelope.raw)
    if keep_full_sample:
        raw["_archive"] = {"payload_mode": "full_sample", "sample_every": sample_every}
        return raw

    payload = envelope.payload
    compact_payload = _selected_fields(payload, _TELEMETRY_AUDIT_FIELDS)
    compact_payload["localization"] = _selected_fields(payload.get("localization"), _LOCALIZATION_AUDIT_FIELDS)
    compact_payload["mapping"] = _selected_fields(payload.get("mapping"), _MAPPING_AUDIT_FIELDS)
    navigation = dict(payload.get("navigation") or {})
    navigation.pop("global_plan", None)
    compact_payload["navigation"] = navigation
    compact_payload["sensors"] = dict(payload.get("sensors") or {})
    compact_payload["power_mode"] = _selected_fields(payload.get("power_mode"), _POWER_MODE_AUDIT_FIELDS)
    raw["payload"] = compact_payload
    raw["_archive"] = {"payload_mode": "compact", "sample_every": sample_every}
    return raw


def _inbound_defaults(
    topic: str,
    envelope: MessageEnvelope,
    robot: Robot,
    *,
    preserve_full: bool = False,
) -> dict:
    return {
        "robot": robot,
        "session_id": uuid.UUID(envelope.session_id),
        "message_type": envelope.message_type,
        "sequence": envelope.sequence,
        "topic": topic,
        "raw_payload": _telemetry_audit_payload(envelope, preserve_full=preserve_full),
    }


def _record_inbound(topic: str, envelope: MessageEnvelope, robot: Robot) -> tuple[InboundMessage, bool]:
    try:
        return InboundMessage.objects.get_or_create(
            message_id=envelope.message_id,
            defaults=_inbound_defaults(topic, envelope, robot),
        )
    except IntegrityError:
        return InboundMessage.objects.get(message_id=envelope.message_id), False


def _persist_inbound_failure(
    topic: str,
    envelope: MessageEnvelope,
    robot: Robot,
    exc: BaseException,
) -> None:
    """Commit a failed audit row after the processing transaction rolled back."""

    try:
        with transaction.atomic():
            InboundMessage.objects.update_or_create(
                message_id=envelope.message_id,
                defaults={
                    **_inbound_defaults(topic, envelope, robot, preserve_full=True),
                    "process_status": "failed",
                    "error_message": str(exc),
                    "processed_at": timezone.now(),
                },
            )
    except Exception:
        LOGGER.exception("failed to persist inbound failure message_id=%s", envelope.message_id)


def _handle_mqtt_message_once(
    topic: str,
    raw_payload: bytes | str | dict,
    publish_response: ResponsePublisher | None = None,
) -> dict:
    envelope = parse_message(raw_payload)
    robot = Robot.objects.filter(code=envelope.robot_id).first()
    if robot is None:
        raise ProtocolError("UNKNOWN_ROBOT", f"unknown robot: {envelope.robot_id}")

    if envelope.message_type == "ssh.activity":
        from .services.ssh_activity_service import ingest_activity

        if topic != f"robots/{robot.code}/events/ssh":
            raise ProtocolError("INVALID_MESSAGE", "SSH topic does not match robot")
        receipt = ingest_activity(robot, envelope.payload)
        if publish_response:
            publish_response(f"robots/{robot.code}/sync/state", {
                "message_type": "ssh.activity.ack", "robot_id": robot.code, "payload": receipt,
            }, qos=1)
        return {"accepted": True}

    # Trajectory batches already have TrajectoryBatchReceipt for idempotency.
    # Writing the full point list into InboundMessage first holds the SQLite
    # writer lock and is the usual reason points never land.
    if envelope.message_type == "trajectory.batch":
        return _handle_trajectory(envelope, robot, publish_response)

    try:
        with transaction.atomic():
            inbound, created = _record_inbound(topic, envelope, robot)
            if not created and inbound.process_status == "processed":
                return {"duplicate": True, "message_id": str(envelope.message_id)}
            result = _dispatch(envelope, robot, publish_response)
            inbound.process_status = "processed"
            inbound.processed_at = timezone.now()
            inbound.error_message = ""
            inbound.save(update_fields=["process_status", "processed_at", "error_message"])
            return result
    except Exception as exc:
        if not is_sqlite_lock_error(exc):
            _persist_inbound_failure(topic, envelope, robot, exc)
        raise


def handle_mqtt_message(
    topic: str,
    raw_payload: bytes | str | dict,
    publish_response: ResponsePublisher | None = None,
) -> dict:
    return with_sqlite_lock_retry(
        lambda: _handle_mqtt_message_once(topic, raw_payload, publish_response),
        label=f"MQTT {topic}",
    )


def _dispatch(
    envelope: MessageEnvelope,
    robot: Robot,
    publish_response: ResponsePublisher | None,
) -> dict:
    message_type = envelope.message_type
    payload = envelope.payload
    if message_type.startswith("presence."):
        return _handle_presence(envelope, robot)
    if message_type == "telemetry.status":
        status, changed = TelemetryService.apply_status(robot, payload)
        realtime_publisher.publish_robot_status(robot.id, payload)
        return {"changed": changed, "state_version": status.state_version}
    if message_type == "telemetry.pose":
        robot.last_seen_at = timezone.now()
        robot.save(update_fields=["last_seen_at", "updated_at"])
        realtime_publisher.publish_robot_status(robot.id, payload)
        return {"accepted": True}
    if message_type == "command.ack":
        return _handle_command_ack(envelope, robot)
    if message_type == "command.progress":
        return _handle_command_progress(envelope, robot)
    if message_type == "command.result":
        return _handle_command_result(envelope, robot)
    if message_type.startswith("task.") or message_type == "navigation.obstacle_recovery":
        return _handle_task_event(envelope, robot)
    if message_type == "trajectory.batch":
        return _handle_trajectory(envelope, robot, publish_response)
    if message_type == "alert.event":
        event, created = AlertService.ingest_edge_alert(robot, payload)
        if created and event is not None:
            realtime_publisher.publish_alert(
                {
                    "event": EventSerializer(event).data,
                    "robot": {"id": robot.id, "code": robot.code, "name": robot.name},
                }
            )
        source_code = str((payload.get("source") or {}).get("code") or "")
        if payload.get("event_type") == "slam_diverged" or source_code == "SLAM_DIVERGED":
            _queue_mapping_divergence_speech(robot, payload)
        if payload.get("event_type") in {
            "low_battery_alert",
            "low_battery_return_charge",
        } or source_code in {"LOW_BATTERY_ALERT", "LOW_BATTERY_RETURN_CHARGE"}:
            # Low battery is both an operator-facing safety event and an
            # alert-only stop: it must never dispatch docking or switch maps.
            if created:
                _queue_low_battery_alert_speech(robot, payload)
            attributes = payload.get("attributes") or {}
            PatrolLoopService.terminate_low_battery(
                robot=robot,
                episode_key=str(
                    attributes.get("low_battery_episode_id")
                    or payload.get("event_id")
                ),
                battery_percent=int(
                    attributes.get("battery_percent")
                    if attributes.get("battery_percent") is not None
                    else robot.battery_level
                ),
                source="edge_alert",
                task_execution_id=payload.get("task_execution_id"),
            )
            return {
                "created": created,
                "registered": event is not None,
                "event_id": str(event.event_id) if event else str(payload["event_id"]),
                "automatic_docking": False,
            }
        return {
            "created": created,
            "registered": event is not None,
            "event_id": str(event.event_id) if event else str(payload["event_id"]),
        }
    if message_type == "system.log.batch":
        return ingest_batch(robot, payload, envelope_trace_id=envelope.trace_id)
    if message_type == "sync.request":
        return _handle_sync(envelope, robot, publish_response)
    return {"ignored": True}


def _handle_presence(envelope: MessageEnvelope, robot: Robot) -> dict:
    payload = envelope.payload
    now = timezone.now()
    session_uuid = uuid.UUID(envelope.session_id)
    if envelope.message_type == "presence.online":
        session, _ = RobotSession.objects.update_or_create(
            session_id=session_uuid,
            defaults={
                "robot": robot,
                "transport": "mqtt",
                "connected_at": envelope.sent_at,
                "last_heartbeat_at": now,
                "disconnected_at": None,
                "disconnect_reason": "",
                "agent_version": payload.get("agent_version", ""),
                "boot_id": payload.get("boot_id", ""),
                "capabilities": payload.get("capabilities") or [],
                "metadata": payload,
            },
        )
        robot.connection_status = "online"
        robot.status = "online"
        robot.agent_version = session.agent_version
        robot.capabilities = session.capabilities
        current_map = payload.get("current_map") or {}
        robot.current_map_id = current_map.get("map_id", "")
        robot.current_map_version = current_map.get("map_version", "")
    elif envelope.message_type == "presence.heartbeat":
        RobotSession.objects.filter(session_id=session_uuid, robot=robot).update(last_heartbeat_at=now)
        robot.connection_status = "online"
        robot.status = "online"
    else:
        RobotSession.objects.filter(session_id=session_uuid, robot=robot).update(
            disconnected_at=now,
            disconnect_reason=payload.get("reason", "unexpected_disconnect"),
        )
        robot.connection_status = "offline"
        robot.status = "offline"
    robot.last_heartbeat_at = now
    robot.last_seen_at = now
    robot.save()
    realtime_publisher.publish_robot_status(robot.id, {"connection_status": robot.connection_status})
    return {"connection_status": robot.connection_status}


def _get_command(payload: dict, robot: Robot) -> RemoteCommand:
    try:
        return RemoteCommand.objects.select_for_update().get(pk=payload["command_id"], robot=robot)
    except RemoteCommand.DoesNotExist as exc:
        raise ProtocolError("UNKNOWN_COMMAND", "command not found") from exc


def _command_log_module(command_type: str) -> str:
    if command_type == "nav.relocalize":
        return "relocalization"
    if command_type == "nav.single_goal":
        return "planner"
    if command_type.startswith("nav."):
        return "navigation"
    if command_type == "map.boundary_apply":
        return "boundary"
    return "system"


def _handle_command_ack(envelope: MessageEnvelope, robot: Robot) -> dict:
    payload = envelope.payload
    command = _get_command(payload, robot)
    if command.status in {"accepted", "rejected", "executing", "succeeded", "failed", "cancelled"}:
        return {"duplicate": True, "status": command.status}
    accepted = payload["ack"] == "accepted"
    command.status = "accepted" if accepted else "rejected"
    command.acknowledged_at = _event_time(payload, "acknowledged_at", "accepted_at")
    command.ack_reason_code = payload.get("reason_code") or ""
    command.ack_reason_message = payload.get("reason_message") or ""
    command.save()
    CommandEvent.objects.create(
        command=command,
        event_type="ack",
        source="edge",
        message_id=envelope.message_id,
        payload=payload,
    )
    emit_center_log(
        robot=robot,
        level="INFO" if accepted else "WARNING",
        module=_command_log_module(command.command_type),
        event_code=f"{command.command_type}.{'accepted' if accepted else 'rejected'}",
        message=f"{command.get_command_type_display()}{'已接受' if accepted else '被拒绝'}",
        data={"reason_code": command.ack_reason_code, "reason_message": command.ack_reason_message},
        command=command,
        task_execution=command.task_execution,
        dedupe_seconds=2,
    )
    execution = command.task_execution
    if execution and command.command_type == "task.start":
        target = "accepted" if accepted else "rejected"
        try:
            edge_version = int(payload.get("edge_state_version") or execution.state_version + 1)
        except (TypeError, ValueError):
            edge_version = execution.state_version + 1
        if (
            accepted
            and execution.state in {"timed_out", "interrupted"}
            and execution.failure_code == "COMMAND_TIMED_OUT"
        ):
            execution = TaskExecutionService.reconcile_edge_active_after_center_timeout(
                execution,
                "accepted",
                edge_state_version=edge_version,
                reason_code=command.ack_reason_code or "EDGE_SYNC_ACTIVE",
                reason_message=command.ack_reason_message or "云边状态对账：设备端已接受启动指令",
                payload=payload,
            )
        else:
            TaskExecutionService.transition(
                execution,
                target,
                event_type="command.ack",
                state_version=edge_version,
                occurred_at=command.acknowledged_at,
                reason_code=command.ack_reason_code,
                reason_message=command.ack_reason_message,
                payload=payload,
            )
    realtime_publisher.publish_task_event(str(execution.id), payload) if execution else None
    return {"status": command.status}



def _command_progress_log_message(command: RemoteCommand, incoming: dict) -> str:
    if command.command_type != "task.start":
        return f"{command.get_command_type_display()}执行中"
    startup = incoming.get("startup_progress")
    startup = startup if isinstance(startup, dict) else {}
    action = str(startup.get("current_action") or startup.get("phase_label") or "准备导航任务")
    return f"启动任务：{action}"


def _navigation_progress_log_message(payload: dict) -> str:
    navigation = payload.get("navigation_progress")
    navigation = navigation if isinstance(navigation, dict) else {}
    waypoint = navigation.get("waypoint")
    waypoint = waypoint if isinstance(waypoint, dict) else {}
    point_number = waypoint.get("map_point_number")
    if point_number in {None, ""}:
        point = payload.get("waypoint")
        point = point if isinstance(point, dict) else {}
        point_number = point.get("map_point_number")
    target = f"{point_number}号点" if point_number not in {None, ""} else "当前航点"
    phase = str(navigation.get("phase_label") or "路径跟踪")
    return f"导航至{target}：{phase}"


def _handle_command_progress(envelope: MessageEnvelope, robot: Robot) -> dict:
    payload = envelope.payload
    command = _get_command(payload, robot)
    terminal = {"succeeded", "failed", "cancelled", "rejected", "timed_out", "expired"}
    center_start_timeout = (
        command.command_type == "task.start"
        and command.status == "timed_out"
        and command.error_code == "COMMAND_TIMED_OUT"
    )
    if command.status in terminal and not center_start_timeout:
        return {"ignored": True, "status": command.status}
    if command.status in {"created", "published", "accepted"} or center_start_timeout:
        command.status = "executing"
        if command.started_at is None:
            command.started_at = _event_time(payload, "started_at") or timezone.now()
    incoming = payload.get("result") or {}
    if not isinstance(incoming, dict):
        incoming = {}
    if command.command_type in _LOCALIZATION_PROGRESS_COMMAND_TYPES:
        merged = _merge_localization_command_result(command.result_payload, incoming)
    else:
        merged = dict(command.result_payload or {})
        merged.update(incoming)
    command.result_payload = merged
    command.save(update_fields=["status", "started_at", "result_payload", "updated_at"])
    CommandEvent.objects.get_or_create(
        message_id=envelope.message_id,
        defaults={
            "command": command,
            "event_type": "progress",
            "source": "edge",
            "payload": payload,
        },
    )
    emit_center_log(
        robot=robot,
        level="INFO",
        module=_command_log_module(command.command_type),
        event_code=f"{command.command_type}.progress",
        message=_command_progress_log_message(command, incoming),
        data=incoming,
        command=command,
        task_execution=command.task_execution,
        dedupe_key=(
            f"{command.command_type}:"
            f"{((incoming.get('startup_progress') or {}).get('phase') if isinstance(incoming.get('startup_progress'), dict) else 'progress')}:"
            f"{((incoming.get('startup_progress') or {}).get('status') if isinstance(incoming.get('startup_progress'), dict) else 'running')}"
        ),
        dedupe_seconds=2,
    )
    execution = command.task_execution
    if center_start_timeout and execution is not None:
        try:
            edge_version = int(payload.get("edge_state_version") or execution.state_version)
        except (TypeError, ValueError):
            edge_version = execution.state_version
        if (
            execution.state in {"timed_out", "interrupted"}
            and execution.failure_code == "COMMAND_TIMED_OUT"
        ):
            execution = TaskExecutionService.reconcile_edge_active_after_center_timeout(
                execution,
                "accepted",
                edge_state_version=edge_version,
                reason_code="EDGE_SYNC_ACTIVE",
                reason_message="云边状态对账：设备端正在执行启动初始化",
                payload=payload,
            )
            realtime_publisher.publish_task_event(str(execution.id), payload)
    return {"status": command.status}


def _handle_command_result(envelope: MessageEnvelope, robot: Robot) -> dict:
    payload = envelope.payload
    command = _get_command(payload, robot)
    terminal_status = payload["status"]
    command.status = terminal_status
    command.started_at = _event_time(payload, "started_at")
    command.finished_at = _event_time(payload, "finished_at")
    command.error_code = payload.get("error_code") or ""
    command.error_message = payload.get("error_message") or ""
    incoming_result = payload.get("result") or {}
    if not isinstance(incoming_result, dict):
        incoming_result = {}
    previous_result = dict(command.result_payload or {})
    if command.command_type in _LOCALIZATION_PROGRESS_COMMAND_TYPES:
        # Terminal packets may contain only the deepest fallback result. Merge
        # by stage/candidate identity so successful and failed commands retain
        # the full RTK, NDT, timestamp, and handoff evidence seen in progress.
        command.result_payload = _merge_localization_command_result(
            previous_result,
            incoming_result,
        )
    else:
        command.result_payload = incoming_result
    command.save()
    if command.command_type == "map.activate" and terminal_status == "succeeded":
        current_map = command.result_payload.get("current_map") or command.result_payload
        robot.current_map_id = str(current_map.get("map_id") or "")
        robot.current_map_version = str(current_map.get("map_version") or "")
        robot.last_seen_at = timezone.now()
        robot.last_heartbeat_at = timezone.now()
        robot.save(update_fields=[
            "current_map_id",
            "current_map_version",
            "last_seen_at",
            "last_heartbeat_at",
            "updated_at",
        ])
    CommandEvent.objects.get_or_create(
        message_id=envelope.message_id,
        defaults={
            "command": command,
            "event_type": "result",
            "source": "edge",
            "payload": payload,
        },
    )
    success = terminal_status == "succeeded"
    emit_center_log(
        robot=robot,
        level="INFO" if success else "ERROR",
        module=_command_log_module(command.command_type),
        event_code=f"{command.command_type}.{'succeeded' if success else 'failed'}",
        message=f"{command.get_command_type_display()}{'完成' if success else '失败'}",
        data={
            "result": command.result_payload,
            "error_code": command.error_code,
            "error_message": command.error_message,
        },
        command=command,
        task_execution=command.task_execution,
    )
    if command.command_type == "diagnostics.log_config":
        session_id = command.payload.get("session_id")
        session = DebugLogSession.objects.filter(pk=session_id, robot=robot).first()
        if session:
            if success:
                session.status = "active" if command.payload.get("enabled") else "stopped"
                if not command.payload.get("enabled"):
                    session.stopped_at = command.finished_at or timezone.now()
            else:
                session.status = "failed"
            session.save(update_fields=["status", "stopped_at", "updated_at"])
    if command.command_type == "map.boundary_apply":
        boundary_data = command.payload.get("boundary") or {}
        boundary = MapNavigationBoundary.objects.filter(
            map_data_id=command.payload.get("map_id"),
            apply_command=command,
        ).first()
        if boundary:
            if success:
                boundary.active_revision = int(boundary_data.get("revision") or boundary.revision)
                boundary.active_payload = boundary_data
                boundary.apply_status = "active" if boundary.active_revision == boundary.revision else "draft"
                boundary.apply_error = ""
            else:
                boundary.apply_status = "failed"
                boundary.apply_error = command.error_message or command.error_code
            boundary.save(update_fields=["active_revision", "active_payload", "apply_status", "apply_error", "updated_at"])
    execution = command.task_execution
    if execution:
        result_payload = command.result_payload or {}
        final_state = result_payload.get("final_task_state")
        if not final_state and terminal_status in {"failed", "timed_out", "expired"}:
            if command.command_type == "task.pause":
                # A late pause failure must never overwrite a newer resume.
                # If pause is still the latest intent, restore running state.
                if execution.state == "pausing":
                    execution = TaskExecutionService.transition(
                        execution,
                        "running",
                        event_type="task.pause.failed",
                        reason_code=command.error_code,
                        reason_message=command.error_message,
                        payload=payload,
                    )
                final_state = None
            elif command.command_type == "task.resume":
                # Symmetric handling: keep a newer pause, otherwise restore
                # the last confirmed paused state.
                if execution.state == "resuming":
                    execution = TaskExecutionService.transition(
                        execution,
                        "paused",
                        event_type="task.resume.failed",
                        reason_code=command.error_code,
                        reason_message=command.error_message,
                        payload=payload,
                    )
                final_state = None
            elif command.command_type == "task.recover.v1":
                # A failed recovery attempt is not a terminal task result.
                # The loop deliberately returns to its observation window and
                # may retry after the stop/localization interlock is healthy.
                # Treating this command result as ``task.failed`` destroys
                # the persisted waypoint context, so the Continue action can
                # no longer recover the active loop.
                #
                # A real terminal state is still honored above when Edge
                # explicitly provides ``final_task_state``.  task.force_exit
                # is intentionally outside this exception and remains the
                # only command that ends a task unconditionally.
                final_state = None
            else:
                final_state = "timed_out" if command.error_code in {"COMMAND_EXPIRED", "COMMAND_TIMED_OUT"} else "failed"
        if final_state and final_state != execution.state:
            reason_code = command.error_code or result_payload.get("reason_code") or ""
            reason_message = command.error_message or result_payload.get("reason_message") or ""
            execution = TaskExecutionService.transition(
                execution,
                final_state,
                event_type="command.result",
                state_version=max(
                    int(result_payload.get("state_version") or 0),
                    execution.state_version + 1,
                ),
                occurred_at=command.finished_at,
                reason_code=reason_code,
                reason_message=reason_message,
                payload=payload,
            )
        progress_fields = []
        if "completed_waypoints" in result_payload:
            execution.completed_waypoints = int(result_payload["completed_waypoints"])
            progress_fields.append("completed_waypoints")
        if "total_waypoints" in result_payload:
            execution.total_waypoints = int(result_payload["total_waypoints"])
            progress_fields.append("total_waypoints")
        if "current_waypoint_index" in result_payload:
            execution.current_waypoint_index = result_payload["current_waypoint_index"]
            progress_fields.append("current_waypoint_index")
        if progress_fields:
            execution.save(update_fields=progress_fields + ["updated_at"])
        realtime_publisher.publish_task_event(str(execution.id), payload)
    return {"status": command.status}


def _handle_task_event(envelope: MessageEnvelope, robot: Robot) -> dict:
    payload = envelope.payload
    try:
        execution = TaskExecution.objects.select_for_update().get(
            pk=payload["task_execution_id"],
            robot=robot,
        )
    except TaskExecution.DoesNotExist as exc:
        raise ProtocolError("UNKNOWN_TASK_EXECUTION", "task execution not found") from exc
    if envelope.message_type == "task.obstacle_stage":
        occurred_at = _event_time(payload, "reported_at", "occurred_at")
        episode_id = str(payload.get("obstacle_episode_id") or "")
        stage = str(payload.get("stage") or "")
        attempt = int(payload.get("recovery_attempt") or 0)
        task_event = TaskExecutionEvent.objects.filter(
            task_execution=execution,
            event_type=envelope.message_type,
            payload__obstacle_episode_id=episode_id,
            payload__stage=stage,
            payload__recovery_attempt=attempt,
        ).order_by("id").first()
        if task_event is None:
            TaskExecutionEvent.objects.create(
                message_id=envelope.message_id,
                task_execution=execution,
                state=execution.state,
                state_version=execution.state_version,
                event_type=envelope.message_type,
                occurred_at=occurred_at,
                payload=payload,
            )
        else:
            task_event.payload = {**dict(task_event.payload or {}), **payload}
            task_event.occurred_at = occurred_at
            task_event.save(update_fields=["payload", "occurred_at", "updated_at"])
        alert, alert_created = AlertService.ingest_obstacle_stage(
            robot, execution, payload, occurred_at=occurred_at
        )
        if alert_created:
            realtime_publisher.publish_alert(
                {
                    "event": EventSerializer(alert).data,
                    "robot": {"id": robot.id, "code": robot.code, "name": robot.name},
                }
            )
        else:
            realtime_publisher.publish_alert_updated(
                {
                    "event": EventSerializer(alert).data,
                    "robot": {"id": robot.id, "code": robot.code, "name": robot.name},
                }
            )
        realtime_publisher.publish_task_event(
            str(execution.id), {"type": "obstacle_stage", "payload": payload}
        )
        emit_center_log(
            robot=robot,
            level="WARNING" if payload.get("stage") in {"DISSUASION", "SAFE_OBSERVING"} else "INFO",
            module="avoidance",
            event_code=f"avoidance.obstacle.{str(payload.get('stage') or 'unknown').lower()}",
            message=str(payload.get("alert_description") or payload.get("stage") or "障碍阶段更新"),
            data=payload,
            task_execution=execution,
            waypoint_index=payload.get("waypoint_index"),
        )
        return {
            "state": execution.state,
            "state_version": execution.state_version,
            "inspection_event_id": str(alert.event_id),
        }
    if envelope.message_type == "navigation.obstacle_recovery":
        realtime_publisher.publish_task_event(
            str(execution.id), {"type": "obstacle_recovery", "payload": payload}
        )
        emit_center_log(
            robot=robot, level="INFO", module="avoidance",
            event_code="navigation.obstacle_recovery",
            message="障碍恢复动作结果", data=payload, task_execution=execution,
            waypoint_index=payload.get("waypoint_index"),
        )
        return {"state": execution.state, "state_version": execution.state_version}
    if envelope.message_type == "task.obstacle_speech":
        command = _queue_obstacle_speech(execution, robot, payload)
        emit_center_log(
            robot=robot, level="WARNING", module="avoidance",
            event_code=f"avoidance.{payload.get('speech_stage') or 'obstacle'}",
            message="避障流程触发", data=payload, task_execution=execution,
            waypoint_index=payload.get("waypoint_index"),
        )
        realtime_publisher.publish_task_event(
            str(execution.id),
            {"type": "obstacle_speech", "payload": payload, "audio_command_id": command.id if command else None},
        )
        return {"state": execution.state, "state_version": execution.state_version, "audio_command_id": command.id if command else None}
    if envelope.message_type in {
        "task.navigation_stage",
        "task.arrival_pending_settle",
        "task.arrival_nav2_stopping",
        "task.arrival_zero_confirming",
        "task.arrival_zero_confirmed",
        "task.arrival_zero_timeout",
        "task.arrival_check",
        "task.arrival_confirmed",
        "task.arrival_degraded_accepted",
        "task.arrival_correcting",
        "task.arrival_heading_aligning",
        "task.arrival_heading_aligned",
        "task.recovery_active",
        "task.waypoint_actions",
        "task.waypoint_degraded",
        "task.waypoint_postprocess_completed",
    }:
        if envelope.message_type in {"task.navigation_stage", "task.arrival_degraded_accepted"}:
            TaskExecutionEvent.objects.get_or_create(
                message_id=envelope.message_id,
                defaults={
                    "task_execution": execution,
                    "state": execution.state,
                    "state_version": int(
                        payload.get("state_version") or execution.state_version
                    ),
                    "event_type": envelope.message_type,
                    "occurred_at": _event_time(
                        payload, "occurred_at", "reported_at"
                    ),
                    "reason_code": str(
                        payload.get("reason_code")
                        or (
                            "ARRIVAL_FINE_REAPPROACH_EXHAUSTED"
                            if envelope.message_type == "task.arrival_degraded_accepted"
                            else ""
                        )
                    ),
                    "reason_message": str(
                        payload.get("reason_message")
                        or (
                            "普通航点按粗到达半径完成"
                            if envelope.message_type == "task.arrival_degraded_accepted"
                            else ""
                        )
                    ),
                    "payload": payload,
                },
            )
        realtime_publisher.publish_task_event(
            str(execution.id),
            {"type": envelope.message_type.removeprefix("task."), "payload": payload},
        )
        emit_center_log(
            robot=robot,
            level="INFO",
            module="navigation",
            event_code=envelope.message_type,
            message=str(payload.get("reason_message") or envelope.message_type),
            data=payload,
            task_execution=execution,
            dedupe_seconds=2,
        )
        return {"state": execution.state, "state_version": execution.state_version}
    if envelope.message_type == "task.safe_hold":
        incoming_version = int(payload.get("state_version") or execution.state_version + 1)
        if incoming_version > execution.state_version and execution.state not in {
            "paused", "failed", "cancelled", "completed",
        }:
            try:
                execution = TaskExecutionService.transition(
                    execution,
                    "paused",
                    event_type="task.safe_hold",
                    state_version=incoming_version,
                    occurred_at=_event_time(payload, "occurred_at", "reported_at"),
                    message_id=envelope.message_id,
                    reason_code=payload.get("reason_code") or "SAFE_HOLD",
                    reason_message=payload.get("reason_message") or "安全保持",
                    payload=payload,
                )
            except TaskStateError:
                pass
        realtime_publisher.publish_task_event(
            str(execution.id),
            {"type": "safe_hold", "payload": payload},
        )
        emit_center_log(
            robot=robot,
            level="WARNING",
            module="navigation",
            event_code="task.safe_hold",
            message=str(payload.get("reason_message") or "安全保持"),
            data=payload,
            task_execution=execution,
        )
        return {"state": execution.state, "state_version": execution.state_version}
    if envelope.message_type == "task.round_started":
        execution.round_number = max(execution.round_number, int(payload.get("round_number") or execution.round_number))
        execution.state_version = max(execution.state_version, int(payload.get("state_version") or execution.state_version))
        execution.save(update_fields=["round_number", "state_version", "updated_at"])
        realtime_publisher.publish_task_event(str(execution.id), {"type": "round_started", "payload": payload})
        return {"state": execution.state, "state_version": execution.state_version, "round_number": execution.round_number}
    if envelope.message_type == "task.progress":
        execution = TaskExecutionService.apply_progress(execution, payload)
        milestone = str(payload.get("milestone") or "")
        if milestone in {"target_dispatched", "waypoint_reached", "arrival_confirmed", "waypoint_passed"} and execution.state_version == int(payload["state_version"]):
            TaskExecutionEvent.objects.get_or_create(
                task_execution=execution,
                state_version=execution.state_version,
                defaults={
                    "state": execution.state,
                    "event_type": f"task.{milestone}",
                    "occurred_at": _event_time(payload, "reported_at", "occurred_at"),
                    "message_id": envelope.message_id,
                    "payload": payload,
                },
            )
        if milestone in {"waypoint_reached", "arrival_confirmed"}:
            waypoint = payload.get("waypoint") or {}
            _queue_waypoint_speech(
                execution,
                robot,
                waypoint_index=payload.get("execution_waypoint_index"),
                waypoint_id=str(waypoint.get("waypoint_id") or payload.get("current_waypoint_id") or ""),
            )
    else:
        target = payload["state"]
        incoming_version = int(payload["state_version"])
        if incoming_version <= execution.state_version:
            return {"ignored": True, "reason": "stale_state_version"}
        try:
            execution = TaskExecutionService.transition(
                execution,
                target,
                event_type=envelope.message_type,
                state_version=incoming_version,
                occurred_at=_event_time(payload, "occurred_at", "reported_at"),
                message_id=envelope.message_id,
                reason_code=payload.get("reason_code") or "",
                reason_message=payload.get("reason_message") or "",
                payload=payload,
            )
        except TaskStateError:
            if target != execution.state:
                raise
    if envelope.message_type == "task.progress":
        milestone = str(payload.get("milestone") or "progress")
        module = "waypoint" if milestone in {"waypoint_reached", "arrival_confirmed"} else "navigation"
        emit_center_log(
            robot=robot, level="INFO", module=module,
            event_code=f"{module}.{milestone}",
            message=(
                "航点已到达"
                if milestone in {"waypoint_reached", "arrival_confirmed"}
                else _navigation_progress_log_message(payload)
            ),
            data=payload, task_execution=execution,
            waypoint_index=(
                payload.get("execution_waypoint_index")
                if payload.get("execution_waypoint_index") is not None
                else payload.get("current_waypoint_index")
            ),
            dedupe_key=(
                f"{payload.get('round_number') or 0}:"
                f"{payload.get('current_waypoint_index') if payload.get('current_waypoint_index') is not None else 'unknown'}:"
                f"{((payload.get('navigation_progress') or {}).get('phase') if isinstance(payload.get('navigation_progress'), dict) else milestone or 'progress')}"
            ),
            dedupe_seconds=2,
        )
    else:
        state = payload.get("state") or envelope.message_type.removeprefix("task.")
        level = "ERROR" if state == "failed" else "WARNING" if state in {"paused", "interrupted", "cancelled"} else "INFO"
        reason = str(payload.get("reason_code") or "")
        module = "localization" if "localization" in reason.lower() else "navigation"
        emit_center_log(
            robot=robot, level=level, module=module,
            event_code=envelope.message_type,
            message=f"巡检任务状态变更为 {state}",
            data=payload, task_execution=execution,
        )
    realtime_publisher.publish_task_event(str(execution.id), TaskExecutionSerializer(execution).data)
    return {"state": execution.state, "state_version": execution.state_version}


def _trajectory_result(receipt: TrajectoryBatchReceipt, *, duplicate: bool) -> dict:
    return {
        "task_execution_id": str(receipt.task_execution_id),
        "batch_id": str(receipt.batch_id),
        "accepted_first_seq": receipt.first_seq,
        "accepted_last_seq": receipt.last_seq,
        "duplicate": duplicate,
        "accepted": True,
    }


def _handle_trajectory(
    envelope: MessageEnvelope,
    robot: Robot,
    publish_response: ResponsePublisher | None,
) -> dict:
    payload = envelope.payload
    batch_id = uuid.UUID(str(payload["batch_id"]))
    with transaction.atomic():
        existing = TrajectoryBatchReceipt.objects.filter(batch_id=batch_id).first()
        if existing:
            result = _trajectory_result(existing, duplicate=True)
            transaction.on_commit(
                lambda: _publish_trajectory_ack(robot, envelope, result, publish_response)
            )
            return result
        try:
            execution = TaskExecution.objects.get(pk=payload["task_execution_id"], robot=robot)
        except TaskExecution.DoesNotExist as exc:
            raise ProtocolError("UNKNOWN_TASK_EXECUTION", "task execution not found") from exc
        loop_session = None
        if execution.loop_session_id:
            loop_session = (
                PatrolLoopSession.objects.select_for_update()
                .filter(pk=execution.loop_session_id)
                .first()
            )
        points = [
            TrajectoryPoint(
                robot=robot,
                task_execution=execution,
                seq=point["seq"],
                sampled_at=point["sampled_at"],
                frame_id=payload.get("frame_id", "map"),
                map_id=payload.get("map_id", ""),
                map_version=payload.get("map_version", ""),
                x=point["x"],
                y=point["y"],
                yaw=point["yaw"],
                speed_mps=point.get("speed_mps"),
                localization_status=point["localization_status"],
                keyframe=point.get("keyframe") if isinstance(point.get("keyframe"), dict) else {},
                batch_id=batch_id,
            )
            for point in payload["points"]
        ]
        try:
            with transaction.atomic():
                TrajectoryPoint.objects.bulk_create(points, ignore_conflicts=True)
                receipt = TrajectoryBatchReceipt.objects.create(
                    batch_id=batch_id,
                    robot=robot,
                    task_execution=execution,
                    first_seq=payload["first_seq"],
                    last_seq=payload["last_seq"],
                    point_count=len(points),
                )
                duplicate = False
        except IntegrityError:
            receipt = TrajectoryBatchReceipt.objects.filter(batch_id=batch_id).first()
            if receipt is None:
                raise
            duplicate = True
        if not duplicate:
            update_patrol_loop_distance(loop_session, execution, batch_id)
        result = _trajectory_result(receipt, duplicate=duplicate)
        transaction.on_commit(
            lambda: _publish_trajectory_ack(robot, envelope, result, publish_response)
        )
        if not duplicate:
            transaction.on_commit(
                lambda: realtime_publisher.publish_task_event(
                    str(execution.id), {"type": "trajectory.updated", **result}
                )
            )
        return result


def _publish_trajectory_ack(
    robot: Robot,
    envelope: MessageEnvelope,
    payload: dict,
    publish_response: ResponsePublisher | None,
) -> None:
    if publish_response:
        publish_response(
            f"robots/{robot.code}/sync/state",
            {
                "protocol_version": "1.0",
                "message_id": str(uuid.uuid4()),
                "message_type": "trajectory.ack",
                "robot_id": robot.code,
                "session_id": "center",
                "sent_at": timezone.now().isoformat(timespec="milliseconds"),
                "trace_id": str(envelope.trace_id),
                "payload": payload,
            },
            1,
            False,
        )


def _handle_sync(
    envelope: MessageEnvelope,
    robot: Robot,
    publish_response: ResponsePublisher | None,
) -> dict:
    payload = envelope.payload
    execution = None
    if payload.get("current_task_execution_id"):
        execution = TaskExecution.objects.filter(pk=payload["current_task_execution_id"], robot=robot).first()
    if execution is None:
        response_payload = {
            "task_execution_id": None,
            "expected_task_state": None,
            "expected_state_version": 0,
            "action": "report_only",
            "last_accepted_trajectory_seq": -1,
        }
    else:
        local_state = str(payload.get("local_task_state") or "")
        try:
            local_version = int(payload.get("local_task_state_version") or 0)
        except (TypeError, ValueError):
            local_version = 0
        reconciled = False
        terminal_reconciled = False
        center_timeout_recovered = False
        if (
            execution.state in {"timed_out", "interrupted"}
            and execution.failure_code == "COMMAND_TIMED_OUT"
            and local_state in TaskExecution.ACTIVE_STATES
            and local_state not in {"created", "dispatching"}
            and local_state != execution.state
        ):
            reason_code = str(payload.get("local_task_reason_code") or "")
            reason_message = str(payload.get("local_task_reason_message") or "")
            try:
                execution = TaskExecutionService.reconcile_edge_active_after_center_timeout(
                    execution,
                    local_state,
                    edge_state_version=local_version,
                    reason_code=reason_code,
                    reason_message=reason_message,
                    payload={
                        "source": "edge_sync",
                        "local_task_state": local_state,
                        "local_task_state_version": local_version,
                        "outbox_pending": payload.get("outbox_pending"),
                    },
                )
            except TaskStateError:
                pass
            else:
                realtime_publisher.publish_task_event(
                    str(execution.id),
                    TaskExecutionSerializer(execution).data,
                )
                reconciled = True
                center_timeout_recovered = True
        if (
            not reconciled
            and execution.state in TaskExecution.ACTIVE_STATES
            and local_state in {state for state, _label in TaskExecution.STATE_CHOICES}
            and local_state != execution.state
            and local_version > execution.state_version
        ):
            previous_cloud_state = execution.state
            terminal_reconciled = local_state in {
                "completed", "failed", "cancelled", "timed_out", "rejected"
            }
            reason_code = str(payload.get("local_task_reason_code") or "")
            reason_message = str(payload.get("local_task_reason_message") or "")
            if terminal_reconciled and local_state != "completed" and not reason_code:
                reason_code = "EDGE_SYNC_TERMINAL"
                reason_message = reason_message or f"Edge 重连时上报终态 {local_state}"
            elif local_state == "paused" and not reason_code:
                reason_code = "EDGE_SYNC_PAUSED"
                reason_message = reason_message or "云边状态对账：设备端任务已暂停"
            try:
                execution = TaskExecutionService.transition(
                    execution,
                    local_state,
                    event_type=(
                        "task.sync_terminal_reconciled"
                        if terminal_reconciled
                        else "task.sync_state_reconciled"
                    ),
                    state_version=local_version,
                    reason_code=reason_code,
                    reason_message=reason_message,
                    payload={
                        "source": "edge_sync",
                        "previous_cloud_state": previous_cloud_state,
                        "local_task_state": local_state,
                        "local_task_state_version": local_version,
                        "outbox_pending": payload.get("outbox_pending"),
                    },
                )
            except TaskStateError:
                terminal_reconciled = False
            else:
                realtime_publisher.publish_task_event(
                    str(execution.id),
                    TaskExecutionSerializer(execution).data,
                )
                reconciled = True
        last_point = execution.trajectory_points.order_by("-seq").first()
        action = "report_only" if reconciled else "continue"
        if not reconciled and execution.state != local_state:
            action = "hold"
            if execution.state in {"cancelling", "cancelled"}:
                action = "cancel"
        response_payload = {
            "task_execution_id": str(execution.id),
            "expected_task_state": execution.state,
            "expected_state_version": execution.state_version,
            "action": action,
            "last_accepted_trajectory_seq": last_point.seq if last_point else -1,
            "state_reconciled": reconciled,
            "terminal_reconciled": reconciled and terminal_reconciled,
            "center_timeout_recovered": center_timeout_recovered,
        }
    from .services.geo_location_service import reference_for_robot
    response_payload["display_georeference"] = reference_for_robot(robot)
    if publish_response:
        publish_response(
            f"robots/{robot.code}/sync/state",
            {
                "protocol_version": "1.0",
                "message_id": str(uuid.uuid4()),
                "message_type": "sync.response",
                "robot_id": robot.code,
                "session_id": "center",
                "sent_at": timezone.now().isoformat(timespec="milliseconds"),
                "trace_id": str(envelope.trace_id),
                "payload": response_payload,
            },
            1,
            False,
        )
    return response_payload
