from __future__ import annotations
from pathlib import Path

import logging
import shlex
import subprocess
import threading
import time
import uuid
from typing import Callable

from .config import ChargeControlConfig
from .power_mode_controller import PowerModeController
from .protocol import ProtocolError


LOGGER = logging.getLogger(__name__)


class ChargeControlAdapter:
    def __init__(
        self,
        config: ChargeControlConfig,
        power_mode: PowerModeController,
        store=None,
        power_refresh: Callable[[], dict] | None = None,
    ) -> None:
        self.config = config
        self.power_mode = power_mode
        self.store = store
        self._power_refresh = power_refresh
        self._lock = threading.RLock()
        self._control_lock = threading.RLock()
        self._mode_transition_lock = threading.Lock()
        self._full_samples = 0
        self._completion_thread: threading.Thread | None = None
        self._thermal_recovery_started_at: float | None = None
        self._last_thermal_retry_at: float | None = None
        self._previous_charge_state: str | None = None
        self._thermal_retry_thread: threading.Thread | None = None
        self._low_battery_samples = 0
        self._last_low_battery_alert_at: float | None = None
        self._manual_disconnect_inhibit_until = 0.0
        self._low_battery_alert_thread: threading.Thread | None = None
        self._charge_begin_thread: threading.Thread | None = None
        self._dock_monitor_thread: threading.Thread | None = None
        self._pending_charge_started_at: float | None = None
        self._state_recovery_thread: threading.Thread | None = None
        self._latest_power: dict = {}
        self._pending_charge = False
        self._low_battery_handler = None
        self._battery_alert_handler = None
        self._low_battery_sample_threshold = None
        self._full_charge_handler = None
        self._charge_started_handler = None
        self._idle_provider = None
        self._auto_charge_thread: threading.Thread | None = None
        self._auto_charge_samples = 0
        self._last_auto_charge_attempt_at: float | None = None
        self._idle_since: float | None = None
        self._pending_contact_timeout: float | None = None
        self._rollback_thread: threading.Thread | None = None
        self._lie_down_handler = None
        self._stand_up_handler = None
        self._auto_charge_active = False
        persisted = store.get_metadata("low_battery_episode") if store else None
        self._low_battery_episode = persisted if isinstance(persisted, dict) else {}

    def set_low_battery_handler(self, handler) -> None:
        """Register the application-level safe-stop callback."""
        self._low_battery_handler = handler

    def set_battery_alert_handler(self, handler) -> None:
        self._battery_alert_handler = handler

    def set_work_mode(self, mode: str, prepare_standby=None) -> dict:
        if mode not in ("normal", "cooling_standby"):
            raise ProtocolError("POWER_MODE_INVALID", "unsupported work mode")
        if not self._mode_transition_lock.acquire(blocking=False):
            raise ProtocolError("POWER_MODE_BUSY", "a work mode change is already running")
        try:
            with self._control_lock:
                if mode == "cooling_standby":
                    stopped = prepare_standby() if prepare_standby else {}
                    state = self.power_mode.enter_cooling()
                    return {"power_mode": state, "stopped": stopped}
                snapshot = self.power_mode.snapshot()
                charging = (
                    self._pending_charge or snapshot.get("auto_charge_enabled")
                    or snapshot.get("charge_stage") not in {None, "idle"}
                    or self._latest_power.get("charging")
                    or self._latest_power.get("charger_controller_mode") == "legacy"
                )
                if charging:
                    result = self.stop()
                    return {"power_mode": result["power_mode"]}
                return {"power_mode": self.power_mode.restore_normal()}
        finally:
            self._mode_transition_lock.release()

    @property
    def work_mode_changing(self) -> bool:
        return self._mode_transition_lock.locked()

    def set_full_charge_handler(self, handler) -> None:
        self._full_charge_handler = handler

    def set_charge_started_handler(self, handler) -> None:
        self._charge_started_handler = handler

    def set_idle_provider(self, provider) -> None:
        """Register the application-level "robot is idle" check for auto charging."""
        self._idle_provider = provider

    def set_posture_handlers(self, lie_down, stand_up) -> None:
        """Register the posture commands used by automatic charging.

        极片接触是"狗身压住桩面"的机械结果，所以盲试前先让机器人趴下。
        """
        self._lie_down_handler = lie_down
        self._stand_up_handler = stand_up

    def start(self) -> dict:
        with self._control_lock:
            return self._start()

    def _start(self) -> dict:
        with self._lock:
            self._previous_charge_state = None
            self._thermal_recovery_started_at = None
            self._pending_charge = True
            self._pending_charge_started_at = time.monotonic()
        # The arbiter stops ARC before enabling the vendor helper. The helper
        # then provides per-pole feedback while the robot waits for contact.
        pile = self._set_legacy_pile_state("lying")
        diagnostics_refreshed = False
        refresh_error = ""
        if self._power_refresh:
            try:
                refreshed = self._power_refresh() or {}
                with self._lock:
                    self._latest_power = dict(refreshed)
                diagnostics_refreshed = True
            except Exception as exc:
                refresh_error = str(exc)
                LOGGER.warning("failed to refresh dock status after starting charge service", exc_info=True)
        detail = (
            self._dock_detail(self._latest_power)
            if diagnostics_refreshed or self._latest_power.get("charger_controller_mode") == "legacy"
            else "充电诊断状态刷新中"
        )
        self._set_charge_stage("waiting_for_dock", detail)
        if self._charger_ready(self._latest_power):
            return self._begin_charge()
        self._start_dock_monitor()
        response = {
            "charge_stage": "waiting_for_dock",
            "charge_pile": pile,
            "dock_ready": False,
            "diagnostics_refreshed": diagnostics_refreshed,
            "pending_monitor": True,
            "missing": (
                self._missing_dock_conditions(self._latest_power)
                if diagnostics_refreshed else ["充电诊断状态刷新中"]
            ),
        }
        if refresh_error:
            response["diagnostics_refresh_error"] = refresh_error
        return response

    def start_motion_control(self) -> dict:
        snapshot = self.power_mode.snapshot()
        if snapshot.get("mode") == "cooling_standby":
            raise ProtocolError("POWER_MODE_STANDBY", "switch to normal work mode first")
        if snapshot.get("auto_charge_enabled") or snapshot.get("charge_stage") not in {None, "idle"}:
            raise ProtocolError("CHARGING_ACTIVE", "cannot start motion control while charging is requested")
        return self._set_motion_control("start")

    def stop_motion_control(self) -> dict:
        return self._set_motion_control("stop")

    def _set_motion_control(self, action: str) -> dict:
        expected = "running" if action == "start" else "stopped"
        if action == "start":
            # `robot-launch start 3 4` exits non-zero when either component
            # is already running.  Starting motion control must be idempotent:
            # retain a healthy dog_task and start only a missing component.
            command = (
                "set -e; "
                "for egg in 3 4; do "
                "if ! robot-launch egg \"$egg\" 2>/dev/null | grep -qi running; then "
                "robot-launch start \"$egg\"; fi; "
                "done; sleep 2; "
                "for egg in 3 4; do "
                "robot-launch egg \"$egg\" 2>/dev/null | grep -qi running; "
                "done"
            )
        else:
            command = (
                "set -e; "
                "robot-launch stop 3 4; sleep 2; "
                "for egg in 3 4; do "
                "robot-launch egg \"$egg\" 2>/dev/null | grep -qi stopped; "
                "done"
            )
        result = self._run(f"motion_{action}", command)
        return {**result, "motion_control": expected}

    def _begin_charge(self) -> dict:
        with self._control_lock:
            return self._begin_charge_locked()

    def _begin_charge_locked(self) -> dict:
        with self._lock:
            if not self._pending_charge:
                return {"charge_stage": "idle"}
            self._pending_charge = False
            self._pending_charge_started_at = None
        self._set_charge_stage("starting_charge", "充电桩接触已确认，正在停止运控")
        mode = self.power_mode.enter_cooling()
        motion = self.stop_motion_control()
        try:
            charge = self._legacy_lying_confirmed()
        except Exception:
            self.power_mode.set_auto_charge_enabled(False)
            self._set_charge_stage("error", "充电服务启动失败")
            raise
        self.power_mode.set_auto_charge_enabled(True)
        self._set_charge_stage("waiting_current", "等待 BMS 上报充电电流")
        result = {
            "charge_stage": "waiting_current",
            "dock_ready": True,
            "diagnostics_refreshed": True,
            "pending_monitor": False,
            "power_mode": mode,
            "motion": motion,
            "charge": charge,
            "auto_restore_on_full": True,
        }
        if self._charge_started_handler:
            try:
                self._charge_started_handler(dict(result))
            except Exception:
                LOGGER.exception("charge-started callback failed")
        return result

    def stop(self, *, manual: bool = True, restore_normal: bool | None = None) -> dict:
        with self._control_lock:
            return self._stop(manual=manual, restore_normal=restore_normal is not False)

    def _stop(self, *, manual: bool, restore_normal: bool) -> dict:
        with self._lock:
            self._pending_charge = False
            self._pending_charge_started_at = None
            if manual:
                self._low_battery_samples = 0
                self._manual_disconnect_inhibit_until = (
                    time.monotonic() + self.config.manual_disconnect_auto_charge_pause_seconds
                )
                LOGGER.info(
                    "manual charge disconnect; automatic low-battery charge paused for %.0f seconds",
                    self.config.manual_disconnect_auto_charge_pause_seconds,
                )
        self.power_mode.set_auto_charge_enabled(False)
        if manual:
            self._set_charge_stage("stopping_charge", "正在断开充电并恢复正常工作")
        elif restore_normal:
            self._set_charge_stage("stopping_charge", "已充满，正在断开充电并恢复正常工作")
        else:
            self._set_charge_stage("stopping_charge", "正在取消充电尝试并保持省电待机")
        try:
            charge = self._return_legacy_and_restore_arc()
            if restore_normal:
                self._wait_for_charge_disconnect()
        except ProtocolError as exc:
            self._set_charge_stage("error", "充电桩未确认断开")
            self._audit("charge_stop_error", manual=manual, error=str(exc))
            raise exc
        detail = "已断开充电，正在恢复正常工作" if restore_normal else "充电尝试已取消（保持省电待机）"
        self._set_charge_stage("idle", detail)
        if restore_normal:
            self.power_mode.restore_normal()
            detail = "已断开充电并恢复正常工作" if manual else "已充满并恢复正常工作"
            self._set_charge_stage("idle", detail)
        else:
            self.power_mode.enter_cooling()
        mode = self.power_mode.snapshot()
        motion = {"skipped": True, "reason": "no_posture_requested"}
        self._audit("charge_stop_restore_normal" if restore_normal else "charge_stop_keep_standby",
                    manual=manual, mode=mode.get("mode"), power=self._latest_power.get("percent"))
        return {"charge": charge, "power_mode": mode, "motion": motion, "auto_restore_on_full": restore_normal}

    def _wait_for_charge_disconnect(self) -> None:
        if not self._power_refresh:
            raise ProtocolError("CHARGE_DISCONNECT_UNCONFIRMED", "power telemetry is required to confirm charging stopped")
        deadline = time.monotonic() + 20
        while True:
            try:
                power = self._power_refresh() or {}
            except Exception:
                LOGGER.warning("charge disconnect telemetry refresh failed", exc_info=True)
                power = {}
            with self._lock:
                self._latest_power = dict(power)
            if power.get("available") and power.get("charging") is False and power.get("charger_controller_mode") != "legacy":
                return
            if time.monotonic() >= deadline:
                raise ProtocolError("CHARGE_DISCONNECT_UNCONFIRMED", "charging has not been confirmed disconnected")
            time.sleep(0.5)

    def _set_legacy_pile_state(self, state: str) -> dict:
        if state not in {"lying", "unknown"}:
            raise ProtocolError("CHARGE_STATE_INVALID", state)
        action = "legacy-lying" if state == "lying" else "legacy-status"
        return self._run(f"pile_{state}", f"sudo {shlex.quote(self.config.arbiter_path)} {action}")

    def _legacy_lying_confirmed(self) -> dict:
        unit = shlex.quote(self.config.service_name)
        command = (
            f"systemctl is-active --quiet {unit}.service; "
            "pgrep -f '[d]og_lying_down' >/dev/null"
        )
        return self._run("legacy_charge_confirm", command)

    def _return_legacy_and_restore_arc(self) -> dict:
        command = (
            f"sudo {shlex.quote(self.config.arbiter_path)} legacy-return; "
            f"robot-launch egg {shlex.quote(self.config.arc_platform_egg)} 2>/dev/null | grep -qi running"
        )
        return self._run("legacy_return", command)

    def observe_power(self, power: dict | None) -> None:
        power = power or {}
        with self._lock:
            self._latest_power = dict(power)
        snapshot = self.power_mode.snapshot()
        _prev_chg = getattr(self, "_last_audited_charging", None)
        _cur_chg = bool(power.get("charging"))
        if _prev_chg is None or _cur_chg != _prev_chg:
            self._last_audited_charging = _cur_chg
            self._audit("charging_state", charging=_cur_chg, percent=power.get("percent"), available=power.get("available"), mode=snapshot.get("mode"))
        if power.get("charging"):
            self._set_charge_stage("charging", "BMS 正在充电")
        elif snapshot.get("auto_charge_enabled") and power.get("thermal_protection"):
            self._set_charge_stage("thermal_protection", "BMS 温度保护")

        # A persisted charging state must not keep the robot in cooling mode
        # after a restart if ARC is back in normal mode and BMS is discharging.
        if (
            snapshot.get("auto_charge_enabled")
            and not power.get("charging")
            and power.get("charger_controller_mode") == "arc_platform"
            and power.get("arc_dock_state") in {None, 0, 5}
        ):
            self.power_mode.set_auto_charge_enabled(False)
            self._set_charge_stage("idle", "充电已断开，保持当前工作模式")
            self._observe_low_battery(power)
            return

        if self._pending_charge and self._charger_ready(power):
            self._begin_charge_async()

        if not snapshot.get("auto_charge_enabled"):
            self._full_samples = 0
            with self._lock:
                self._previous_charge_state = None
                self._thermal_recovery_started_at = None
                pending_charge = self._pending_charge
            if (
                not pending_charge
                and not power.get("charging")
                and snapshot.get("charge_stage") not in {None, "idle"}
            ):
                # A prior disconnect can complete on the dock while a final
                # optional diagnostic fails. Reconcile the UI with the BMS
                # instead of permanently showing "stopping charge".
                self._set_charge_stage("idle", "")
            self._maybe_auto_charge_on_dock(power)
            self._observe_low_battery(power)
            return

        self._observe_low_battery(power)
        self._observe_thermal_recovery(power)
        full = bool(
            power.get("available")
            and int(power.get("percent") or 0) > self.config.full_battery_percent
            and power.get("charger_controller_active")
        )
        self._full_samples = self._full_samples + 1 if full else 0
        if self._full_samples < self.config.full_confirmation_samples:
            return
        with self._lock:
            if self._completion_thread and self._completion_thread.is_alive():
                return
            self._full_samples = 0
            self.power_mode.set_auto_charge_enabled(False)
            self._completion_thread = threading.Thread(
                target=self._finish_full_charge,
                daemon=True,
                name="full-charge-restore",
            )
            self._completion_thread.start()

    def _idle_state(self, now: float) -> tuple[bool, float, dict]:
        """机器人是否空闲、已空闲秒数及判定来源。

        空闲时长由遥测节拍累计，用于"停了很久才允许盲试充电"，避免走廊测试中
        任务间隙被误判为停在桩上。
        """
        state = self.power_mode.snapshot()
        standby = state.get("mode") == "cooling_standby"
        idle = True
        source = "not_configured"
        if standby:
            # Ready standby has already shut down motion and its navigation data sources.
            idle = state.get("transition_state") == "ready"
            source = "cooling_standby" if idle else "mode_transition"
        elif callable(self._idle_provider):
            source = "idle_provider"
            try:
                idle = bool(self._idle_provider())
            except Exception:
                LOGGER.exception("auto-charge idle check failed; skipping this cycle")
                idle = False
        with self._lock:
            if not idle:
                self._idle_since = None
            elif self._idle_since is None:
                self._idle_since = now
            return idle, (now - self._idle_since if self._idle_since is not None else 0.0), {
                "mode": state.get("mode", "normal"),
                "transition_state": state.get("transition_state"),
                "idle_source": source,
            }


    def _audit(self, event: str, **fields) -> None:
        """Append a lightweight diagnostic record to charge_audit.jsonl."""
        try:
            import json
            from datetime import datetime, timezone
            audit_path = Path("/home/dogrobot/runtime/nx-edge/data/edge-agent/charge_audit.jsonl")
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            if audit_path.exists() and audit_path.stat().st_size > 2 * 1024 * 1024:
                rot = audit_path.with_suffix(".jsonl.1")
                if rot.exists():
                    rot.unlink()
                audit_path.rename(rot)
            rec = {"ts": datetime.now(timezone.utc).isoformat(), "event": event}
            rec.update(fields)
            with audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            LOGGER.debug("charge_audit write failed", exc_info=True)

    def _audit_skip(self, reason: str, **fields) -> None:
        now = time.monotonic()
        last = getattr(self, "_last_audit_skip", None)
        key = (reason, fields.get("mode"), fields.get("transition_state"), fields.get("idle_source"))
        if last is not None and last[0] == key and (now - last[1]) < 300.0:
            return
        self._last_audit_skip = (key, now)
        self._audit("auto_charge_skip", reason=reason, **fields)

    def _maybe_auto_charge_on_dock(self, power: dict) -> None:
        """低电量且空闲时自动开始充电。

        接触确认只有在充电桩控制器运行后才会上报，而控制器要等"趴下"动作才启动。
        所以只等接触会形成死锁：机器人停在桩上永远不满足条件。这里改为：
        - 已有接触 → 直接充；
        - 没有接触，但机器人已经空闲超过 auto_charge_idle_seconds → 允许盲试一次，
          由 dock_contact_wait_timeout 兜底，超时后自动回滚（见 _monitor_pending_dock）。
        """
        if not self.config.auto_charge_on_dock_enabled:
            return
        state = self.power_mode.snapshot()
        idle_context = {
            "mode": state.get("mode", "normal"),
            "transition_state": state.get("transition_state"),
            "idle_source": "not_evaluated",
        }
        if not power.get("available") or power.get("percent") is None:
            self._audit_skip("power_unavailable", available=power.get("available"), percent=power.get("percent"), **idle_context)
            with self._lock:
                self._auto_charge_samples = 0
            return
        percent = int(power["percent"])
        if percent >= self.config.auto_charge_on_dock_percent:
            self._audit_skip("battery_above_threshold", percent=percent,
                             threshold_percent=self.config.auto_charge_on_dock_percent, **idle_context)
            with self._lock:
                self._auto_charge_samples = 0
            return
        now = time.monotonic()
        dock_confirmed = self._charger_ready(power)
        idle, idle_seconds, idle_context = self._idle_state(now)
        if not idle:
            self._audit_skip("not_idle", percent=percent, idle_s=round(idle_seconds, 1), **idle_context)
            with self._lock:
                self._auto_charge_samples = 0
            return
        blind = (
            self.config.auto_charge_blind_attempt
            and not dock_confirmed
            and idle_seconds >= self.config.auto_charge_idle_seconds
        )
        if not dock_confirmed and not blind:
            self._audit_skip("waiting_idle_for_blind", percent=percent, idle_s=round(idle_seconds, 1), dock_state=power.get("arc_dock_state"), **idle_context)
            with self._lock:
                self._auto_charge_samples = 0
            return
        with self._lock:
            if now < self._manual_disconnect_inhibit_until:
                self._audit_skip("manual_disconnect_pause", percent=percent, **idle_context)
                self._auto_charge_samples = 0
                return
            if self._pending_charge or self.power_mode.snapshot().get("auto_charge_enabled"):
                self._audit_skip("charge_already_requested", percent=percent, **idle_context)
                self._auto_charge_samples = 0
                return
            if self._charge_begin_thread and self._charge_begin_thread.is_alive():
                self._audit_skip("charge_start_in_progress", percent=percent, **idle_context)
                self._auto_charge_samples = 0
                return
            if self._auto_charge_thread and self._auto_charge_thread.is_alive():
                self._audit_skip("auto_charge_in_progress", percent=percent, **idle_context)
                return
            cooldown_elapsed = (
                self._last_auto_charge_attempt_at is None
                or now - self._last_auto_charge_attempt_at
                >= self.config.auto_charge_on_dock_cooldown_seconds
            )
            if not cooldown_elapsed:
                self._audit_skip("retry_cooldown", percent=percent, **idle_context)
                return
            self._auto_charge_samples += 1
            if self._auto_charge_samples < max(
                1, self.config.auto_charge_on_dock_confirmation_samples
            ):
                return
            self._auto_charge_samples = 0
            self._last_auto_charge_attempt_at = now
            if blind:
                self._pending_contact_timeout = float(self.config.dock_contact_wait_timeout_seconds)
            self._audit("auto_charge_attempt", percent=percent, blind=blind, dock_confirmed=dock_confirmed, idle_s=round(idle_seconds, 1), **idle_context)
            self._auto_charge_thread = threading.Thread(
                target=self._auto_charge_on_dock,
                args=(percent, blind),
                daemon=True,
                name="auto-charge-on-dock",
            )
            self._auto_charge_thread.start()

    def _auto_charge_on_dock(self, percent: int, blind: bool = False) -> None:
        try:
            LOGGER.warning(
                "battery %d%% and robot idle%s; starting charge automatically",
                percent,
                " (no confirmed contact, blind attempt)" if blind else " with dock contact",
            )
            self._auto_charge_active = True
            if blind:
                # 接触靠狗身压住极片，所以先趴下，等姿态稳定再拉起桩控制器。
                self._invoke_posture_handler(self._lie_down_handler, "lie_down")
                settle = max(0.0, float(self.config.auto_charge_lie_down_settle_seconds))
                if settle:
                    time.sleep(settle)
            result = self.start()
            LOGGER.info(
                "automatic charge start: stage=%s dock_ready=%s blind=%s",
                result.get("charge_stage"),
                result.get("dock_ready"),
                blind,
            )
        except Exception:
            LOGGER.exception("automatic charge start failed")
            self._auto_charge_active = False

    @staticmethod
    def _invoke_posture_handler(handler, name: str) -> bool:
        if not callable(handler):
            LOGGER.warning("automatic charge: %s handler is not registered", name)
            return False
        try:
            handler()
            return True
        except Exception:
            LOGGER.exception("automatic charge: %s failed", name)
            return False

    def _rollback_charge_async(self, reason: str) -> None:
        """Cancel a failed charging attempt while retaining standby."""
        with self._lock:
            if self._rollback_thread and self._rollback_thread.is_alive():
                return
            self._rollback_thread = threading.Thread(
                target=self._rollback_charge,
                args=(reason,),
                daemon=True,
                name="auto-charge-rollback",
            )
            self._rollback_thread.start()

    def _rollback_charge(self, reason: str) -> None:
        try:
            LOGGER.warning("rolling back automatic charge attempt: %s", reason)
            self.stop(manual=False, restore_normal=False)
        except Exception:
            LOGGER.exception("automatic charge rollback failed")
        finally:
            self._auto_charge_active = False

    def _observe_low_battery(self, power: dict) -> None:
        if not power.get("available", False) or power.get("percent") is None or power.get("charging"):
            with self._lock:
                self._low_battery_samples = 0
                self._low_battery_sample_threshold = None
            return
        percent = int(power["percent"])
        if not 0 <= percent <= 100:
            return
        now = time.monotonic()
        with self._lock:
            if self._low_battery_alert_thread and self._low_battery_alert_thread.is_alive():
                return
            pending = self._low_battery_episode.get("pending_alert")
            if pending:
                self._start_low_battery_alert(pending)
                return
            if percent >= self.config.low_battery_rearm_percent:
                self._low_battery_samples = 0
                self._low_battery_sample_threshold = None
                if self._low_battery_episode.get("active"):
                    self._low_battery_episode = {}
                    self._persist_low_battery_episode()
                    LOGGER.info(
                        "battery recovered to %d%%; low-battery alert latch re-armed",
                        percent,
                    )
                return
            thresholds = {self.config.low_battery_start_percent, 10, 6}
            triggered = set(self._low_battery_episode.get("triggered_thresholds", []))
            if self._low_battery_episode.get("active") and not triggered:
                triggered.add(self.config.low_battery_start_percent)
            eligible = [threshold for threshold in thresholds if percent < threshold and threshold not in triggered]
            threshold = min(eligible) if eligible else None
            if threshold is None:
                self._low_battery_samples = 0
                self._low_battery_sample_threshold = None
                return
            if threshold == self.config.low_battery_start_percent and (
                now < self._manual_disconnect_inhibit_until or self._pending_charge
                or self.power_mode.snapshot().get("auto_charge_enabled")
                or (self._charge_begin_thread and self._charge_begin_thread.is_alive())
            ):
                self._low_battery_samples = 0
                return
            if self._low_battery_sample_threshold != threshold:
                self._low_battery_samples = 0
                self._low_battery_sample_threshold = threshold
            self._low_battery_samples += 1
            cooldown_elapsed = (
                self._last_low_battery_alert_at is None
                or now - self._last_low_battery_alert_at >= self.config.low_battery_start_cooldown_seconds
            )
            if self._low_battery_samples < self.config.low_battery_confirmation_samples:
                return
            if threshold == self.config.low_battery_start_percent and not cooldown_elapsed:
                return
            self._low_battery_samples = 0
            self._last_low_battery_alert_at = now
            episode_id = self._low_battery_episode.get("episode_id") or str(uuid.uuid4())
            pending = {"episode_id": episode_id, "battery_percent": percent, "threshold_percent": threshold}
            self._low_battery_episode = {
                **self._low_battery_episode,
                "active": True,
                "episode_id": episode_id,
                "battery_percent": percent,
                "triggered_at_epoch": time.time(),
                "triggered_thresholds": sorted(triggered | {tier for tier in thresholds if tier >= threshold}),
                "pending_alert": pending,
            }
            self._persist_low_battery_episode()
            self._start_low_battery_alert(pending)

    def _start_low_battery_alert(self, pending: dict) -> None:
        self._low_battery_alert_thread = threading.Thread(
                target=self._alert_for_low_battery,
                args=(pending["episode_id"], pending["battery_percent"], pending["threshold_percent"]),
                daemon=True,
                name="low-battery-alert",
            )
        self._low_battery_alert_thread.start()

    def _persist_low_battery_episode(self) -> None:
        if self.store:
            self.store.set_metadata("low_battery_episode", self._low_battery_episode)

    def _alert_for_low_battery(self, episode_id: str, percent: int, threshold: int | None = None) -> None:
        threshold = threshold if threshold is not None else self.config.low_battery_start_percent
        try:
            LOGGER.warning(
                "battery is %d%% (below %d%%); stopping navigation and raising an alert only episode=%s",
                percent,
                threshold,
                episode_id,
            )
            if callable(self._battery_alert_handler):
                self._battery_alert_handler(episode_id, percent, threshold)
            elif callable(self._low_battery_handler):
                self._low_battery_handler(episode_id, percent)
            with self._lock:
                if self._low_battery_episode.get("episode_id") == episode_id:
                    self._low_battery_episode.pop("pending_alert", None)
                    self._persist_low_battery_episode()
        except Exception:
            LOGGER.exception("low-battery alert callback failed episode=%s", episode_id)

    def _observe_thermal_recovery(self, power: dict) -> None:
        state = power.get("charge_state")
        if not state or not power.get("available", False):
            return
        now = time.monotonic()
        with self._lock:
            previous = self._previous_charge_state
            self._previous_charge_state = str(state)
            if previous == "thermal_protection" and state == "waiting":
                self._thermal_recovery_started_at = now
                LOGGER.info("thermal protection cleared; waiting for charger recovery")
            elif state != "waiting":
                self._thermal_recovery_started_at = None

            recovery_started = self._thermal_recovery_started_at
            cooldown_elapsed = (
                self._last_thermal_retry_at is None
                or now - self._last_thermal_retry_at >= self.config.thermal_retry_cooldown_seconds
            )
            retry_running = bool(
                self._thermal_retry_thread and self._thermal_retry_thread.is_alive()
            )
            should_retry = bool(
                state == "waiting"
                and recovery_started is not None
                and now - recovery_started >= self.config.thermal_recovery_delay_seconds
                and cooldown_elapsed
                and not retry_running
            )
            if should_retry:
                self._last_thermal_retry_at = now
                self._thermal_recovery_started_at = None
                self._thermal_retry_thread = threading.Thread(
                    target=self._retry_after_thermal_protection,
                    daemon=True,
                    name="thermal-charge-retry",
                )
                self._thermal_retry_thread.start()

    def _retry_after_thermal_protection(self) -> None:
        try:
            LOGGER.warning("retrying charge start after thermal protection recovery")
            result = self._set_legacy_pile_state("lying")
            LOGGER.info("charge retry completed: %s", result.get("stdout", "").strip()[-200:])
        except Exception:
            LOGGER.exception("automatic charge retry after thermal protection failed")

    def _finish_full_charge(self) -> None:
        try:
            LOGGER.info("battery full confirmed; stopping charge and restoring normal work")
            self.stop(manual=False)
            if callable(self._full_charge_handler):
                self._full_charge_handler()
        except Exception:
            LOGGER.exception("automatic full-charge restore failed")
        finally:
            self._auto_charge_active = False

    def _restore_after_stale_charge_async(self) -> None:
        with self._lock:
            if self._state_recovery_thread and self._state_recovery_thread.is_alive():
                return
            self._state_recovery_thread = threading.Thread(
                target=self._restore_after_stale_charge,
                daemon=True,
                name="stale-charge-state-restore",
            )
            self._state_recovery_thread.start()

    def _restore_after_stale_charge(self) -> None:
        self.power_mode.set_auto_charge_enabled(False)
        self._set_charge_stage("idle", "充电已断开，保持当前工作模式")

    def _run(self, action: str, remote_command: str) -> dict:
        completed = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", self.config.remote_host, remote_command],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=self.config.command_timeout_seconds,
        )
        result = {
            "action": action,
            "returncode": completed.returncode,
            "stdout": completed.stdout[-3000:],
            "stderr": completed.stderr[-3000:],
        }
        if completed.returncode != 0:
            raise ProtocolError("CHARGE_CONTROL_FAILED", result["stderr"] or result["stdout"])
        return result

    @staticmethod
    def _charger_ready(power: dict) -> bool:
        return all((
            power.get("charger_controller_mode") == "legacy",
            power.get("bluetooth_connected") is True,
            power.get("charge_pin") == 1,
            power.get("negative_contact") == 1,
            power.get("positive_contact") == 1,
        ))

    @staticmethod
    def _missing_dock_conditions(power: dict) -> list[str]:
        checks = (
            ("charger_controller_mode", "旧版充电诊断未运行"),
            ("bluetooth_connected", "蓝牙未连接"),
            ("charge_pin", "充电极片未接触"),
            ("negative_contact", "负极异常"),
            ("positive_contact", "正极异常"),
        )
        return [
            label for key, label in checks
            if (
                power.get(key) != "legacy"
                if key == "charger_controller_mode"
                else power.get(key) is not True and power.get(key) != 1
            )
        ]

    def _dock_detail(self, power: dict) -> str:
        missing = self._missing_dock_conditions(power)
        return "、".join(missing) if missing else "充电桩接触已确认"

    def _begin_charge_async(self) -> None:
        with self._lock:
            if self._charge_begin_thread and self._charge_begin_thread.is_alive():
                return
            self._charge_begin_thread = threading.Thread(
                target=self._begin_charge,
                daemon=True,
                name="verified-dock-charge-start",
            )
            self._charge_begin_thread.start()

    def _start_dock_monitor(self) -> None:
        if not self._power_refresh:
            return
        with self._lock:
            if self._dock_monitor_thread and self._dock_monitor_thread.is_alive():
                return
            self._dock_monitor_thread = threading.Thread(
                target=self._monitor_pending_dock,
                daemon=True,
                name="pending-dock-status-monitor",
            )
            self._dock_monitor_thread.start()

    def _monitor_pending_dock(self) -> None:
        interval = max(0.1, float(self.config.dock_status_poll_interval_seconds))
        while True:
            with self._lock:
                if not self._pending_charge:
                    return
                timeout = max(
                    interval,
                    float(
                        self._pending_contact_timeout
                        or self.config.dock_contact_wait_timeout_seconds
                    ),
                )
                started_at = self._pending_charge_started_at or time.monotonic()
                elapsed = time.monotonic() - started_at
                if elapsed >= timeout:
                    self._pending_charge = False
                    self._pending_charge_started_at = None
                    self._set_charge_stage("error", "等待充电极片接触超时")
                    LOGGER.error("dock contact was not confirmed within %.1f seconds", timeout)
                    # 盲试失败：机器人可能正趴在平地上，必须把姿态和 ARC 恢复回去
                    self._rollback_charge_async("dock contact timeout")
                    return
            time.sleep(interval)
            try:
                power = self._power_refresh() or {}
            except Exception:
                LOGGER.warning("pending dock status refresh failed", exc_info=True)
                continue
            self.observe_power(power)

    def _set_charge_stage(self, stage: str, detail: str = "") -> None:
        setter = getattr(self.power_mode, "set_charge_stage", None)
        if callable(setter):
            setter(stage, detail)
