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
        pause = float(power_mode.snapshot().get("manual_disconnect_until_epoch", 0))
        remaining_pause = max(0.0, pause - time.time())
        self._manual_disconnect_inhibit_until = time.monotonic() + remaining_pause if remaining_pause else 0.0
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
        self._waiting_current_since: float | None = None
        self._rollback_thread: threading.Thread | None = None
        self._lie_down_handler = None
        self._stand_up_handler = None
        self._auto_charge_active = False
        self._last_observed_power_sample_id = None
        persisted = store.get_metadata("low_battery_episode") if store else None
        self._low_battery_episode = persisted if isinstance(persisted, dict) else {}

    def set_low_battery_handler(self, handler) -> None:
        """Register the application-level safe-stop callback."""
        self._low_battery_handler = handler

    def reconcile_startup(self) -> None:
        state = self.power_mode.snapshot()
        if state.get("normal_restore_pending"):
            return
        if state.get("charge_stage") in {"waiting_for_dock", "starting_charge"}:
            with self._lock:
                self._pending_charge = True
                self._pending_charge_started_at = time.monotonic()
                self._pending_contact_timeout = min(self.config.dock_probe_timeout_seconds,
                                                    self.config.dock_contact_wait_timeout_seconds)
            self._start_dock_monitor()
        elif state.get("charge_stage") == "waiting_current":
            self._waiting_current_since = time.monotonic()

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
        self._set_charge_recovery(False)
        with self._lock:
            self._previous_charge_state = None
            self._thermal_recovery_started_at = None
            self._pending_charge = True
            self._pending_charge_started_at = time.monotonic()
            self._latest_power = {}
            self._full_samples = 0
            if not self._auto_charge_active:
                self._pending_contact_timeout = None
        self._set_charge_stage("waiting_for_dock", "正在切换充电协议并检测桩端接触")
        # The arbiter stops ARC before enabling the vendor helper. The helper
        # then provides per-pole feedback while the robot waits for contact.
        try:
            pile = self._set_legacy_pile_state("lying")
        except Exception as exc:
            with self._lock:
                self._pending_charge = False
                self._pending_charge_started_at = None
            self.power_mode.set_auto_charge_enabled(False)
            detail = f"充电控制器初始化失败：{exc}"
            self._set_charge_stage("error", detail)
            self._set_charge_recovery(False, error=detail)
            self._audit("charge_start_error", error=str(exc))
            raise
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
        if self._latest_power.get("charger_controller_mode") == "legacy" and self._charger_ready(self._latest_power):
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
            if (self._latest_power.get("charger_controller_mode") != "legacy"
                    or not self._charger_ready(self._latest_power)):
                return {"charge_stage": "waiting_for_dock", "dock_ready": False}
            self._pending_charge = False
            self._pending_charge_started_at = None
        self._set_charge_stage("starting_charge", "充电桩接触已确认")
        mode = self.power_mode.snapshot()
        motion = (self.stop_motion_control() if mode.get("mode", "normal") == "normal"
                  else {"skipped": True, "reason": "standby_motion_stopped"})
        try:
            charge = self._legacy_lying_confirmed()
        except Exception:
            self.power_mode.set_auto_charge_enabled(False)
            self._set_charge_stage("error", "充电服务启动失败")
            raise
        self.power_mode.set_auto_charge_enabled(True)
        self._waiting_current_since = time.monotonic()
        self._set_charge_stage("waiting_current", "等待 BMS 上报充电电流")
        result = {
            "charge_stage": "waiting_current",
            "dock_ready": True,
            "diagnostics_refreshed": True,
            "pending_monitor": False,
            "power_mode": self.power_mode.snapshot(),
            "motion": motion,
            "charge": charge,
            "auto_restore_on_full": False,
            "auto_disconnect_on_full": True,
        }
        if self._charge_started_handler:
            try:
                self._charge_started_handler(dict(result))
            except Exception:
                LOGGER.exception("charge-started callback failed")
        return result

    def stop(self, *, manual: bool = True, restore_normal: bool | None = None) -> dict:
        with self._control_lock:
            return self._stop(manual=manual)

    def _stop(self, *, manual: bool) -> dict:
        recovery = self.power_mode.snapshot()
        source = "manual" if manual else recovery.get("normal_restore_source") or "full_charge"
        attempts = 1 if manual else int(recovery.get("normal_restore_attempts", 0)) + 1
        retry_at = time.time() + max(1.0, self.config.normal_restore_retry_seconds)
        self._set_charge_recovery(True, source=source, attempts=attempts, retry_at=retry_at)
        with self._lock:
            self._pending_charge = False
            self._pending_charge_started_at = None
            self._pending_contact_timeout = None
            self._waiting_current_since = None
            self._auto_charge_active = False
            if manual:
                self._low_battery_samples = 0
                self._manual_disconnect_inhibit_until = (
                    time.monotonic() + self.config.manual_disconnect_auto_charge_pause_seconds
                )
                persist_pause = getattr(self.power_mode, "set_manual_disconnect_pause", None)
                if callable(persist_pause):
                    persist_pause(time.time() + self.config.manual_disconnect_auto_charge_pause_seconds)
                LOGGER.info(
                    "manual charge disconnect; automatic low-battery charge paused for %.0f seconds",
                    self.config.manual_disconnect_auto_charge_pause_seconds,
                )
        self.power_mode.set_auto_charge_enabled(False)
        self._set_charge_stage("stopping_charge", "正在断开充电，保持当前工作模式")
        phase = "退充"
        try:
            charge = self._set_legacy_pile_state("unknown")
            self._wait_for_charge_disconnect("legacy")
            motion = {"skipped": True, "reason": "standby_motion_stopped"}
            if self.power_mode.snapshot().get("mode", "normal") == "normal":
                phase = "切换正常模式充电控制器"
                charge["arc"] = self._run("arc_restore", f"sudo {shlex.quote(self.config.arbiter_path)} arc")
                self._wait_for_charge_disconnect("arc_platform")
                motion = self._set_motion_control("start")
            self._set_charge_recovery(False)
            detail = "已断开充电，保持当前工作模式" if manual else "充电已停止，保持当前工作模式"
            self._set_charge_stage("idle", detail)
        except Exception as exc:
            if phase != "退充":
                try:
                    self._set_legacy_pile_state("unknown")
                except Exception:
                    LOGGER.exception("failed to retain unknown after charge disconnect failure")
            detail = f"{phase}失败：{exc}"
            if attempts >= max(1, self.config.normal_restore_max_attempts):
                detail += "；自动重试次数已用尽，请检查充电控制器后重试"
            self._set_charge_stage("error", detail)
            self._set_charge_recovery(True, source=source, attempts=attempts,
                                      retry_at=retry_at, error=detail)
            self._audit("charge_stop_error", manual=manual, phase=phase, attempts=attempts, error=str(exc))
            if isinstance(exc, ProtocolError):
                raise
            raise ProtocolError("CHARGE_CONTROL_FAILED", detail) from exc
        mode = self.power_mode.snapshot()
        self._audit("charge_stop_preserve_mode",
                    manual=manual, mode=mode.get("mode"), power=self._latest_power.get("percent"))
        return {"charge": charge, "power_mode": mode, "motion": motion,
                "auto_restore_on_full": False, "auto_disconnect_on_full": True}

    def _wait_for_charge_disconnect(self, controller_mode: str = "arc_platform") -> None:
        if not self._power_refresh:
            raise ProtocolError("CHARGE_DISCONNECT_UNCONFIRMED", "power telemetry is required to confirm charging stopped")
        deadline = time.monotonic() + 20
        confirmations = 0
        previous_sample = None
        while True:
            try:
                power = self._power_refresh() or {}
            except Exception:
                LOGGER.warning("charge disconnect telemetry refresh failed", exc_info=True)
                power = {}
            with self._lock:
                self._latest_power = dict(power)
            expected_controller = (power.get("charger_controller_mode") == controller_mode
                                   and (controller_mode != "legacy" or power.get("legacy_charge_module") == "unknown"))
            stopped = (power.get("available") and power.get("charging") is False
                       and expected_controller and (power.get("current_a") is None or power["current_a"] <= 0))
            if stopped:
                sample_id = power.get("power_sample_id")
                if sample_id is None or sample_id != previous_sample:
                    confirmations += 1
                    previous_sample = sample_id
                if confirmations >= 2:
                    return
            else:
                confirmations = 0
            if time.monotonic() >= deadline:
                raise ProtocolError("CHARGE_DISCONNECT_UNCONFIRMED", "charging has not been confirmed disconnected")
            time.sleep(0.5)

    def _set_legacy_pile_state(self, state: str) -> dict:
        actions = {"lying": "legacy-lying", "return": "legacy-return", "unknown": "legacy-unknown"}
        if state not in actions:
            raise ProtocolError("CHARGE_STATE_INVALID", state)
        action = actions[state]
        return self._run(f"pile_{state}", f"sudo {shlex.quote(self.config.arbiter_path)} {action}")

    def _legacy_lying_confirmed(self) -> dict:
        unit = shlex.quote(self.config.service_name)
        command = (
            f"set -e; systemctl is-active --quiet {unit}.service; "
            "pgrep -f '[d]og_lying_down' >/dev/null"
        )
        return self._run("legacy_charge_confirm", command)

    def _return_legacy_and_restore_arc(self) -> dict:
        command = (
            f"set -e; sudo {shlex.quote(self.config.arbiter_path)} legacy-return; "
            f"robot-launch egg {shlex.quote(self.config.arc_platform_egg)} 2>/dev/null | grep -qi running"
        )
        return self._run("legacy_return", command)

    def observe_power(self, power: dict | None) -> None:
        power = power or {}
        with self._lock:
            self._latest_power = dict(power)
            sample_id = power.get("power_sample_id")
            if sample_id is not None and sample_id == self._last_observed_power_sample_id:
                return
            self._last_observed_power_sample_id = sample_id
        snapshot = self.power_mode.snapshot()
        _prev_chg = getattr(self, "_last_audited_charging", None)
        _cur_chg = bool(power.get("charging"))
        if _prev_chg is None or _cur_chg != _prev_chg:
            self._last_audited_charging = _cur_chg
            self._audit("charging_state", charging=_cur_chg, percent=power.get("percent"), available=power.get("available"), mode=snapshot.get("mode"))
        if snapshot.get("normal_restore_pending"):
            self._observe_low_battery(power)
            if (power.get("available")
                    and int(snapshot.get("normal_restore_attempts", 0)) < max(1, self.config.normal_restore_max_attempts)
                    and time.time() >= float(snapshot.get("normal_restore_retry_at", 0))):
                self._schedule_normal_restore()
            return
        if power.get("charging"):
            self._waiting_current_since = None
            if (power.get("charger_controller_mode") == "legacy"
                    and power.get("legacy_charge_module") == "lying"
                    and not snapshot.get("auto_charge_enabled") and not self._pending_charge):
                self.power_mode.set_auto_charge_enabled(True)
                snapshot = self.power_mode.snapshot()
            self._set_charge_stage("charging", "BMS 正在充电")
        elif snapshot.get("auto_charge_enabled") and power.get("thermal_protection"):
            self._set_charge_stage("thermal_protection", "BMS 温度保护")
        elif (snapshot.get("auto_charge_enabled") and snapshot.get("charge_stage") == "waiting_current"
              and self._waiting_current_since is not None
              and time.monotonic() - self._waiting_current_since >= self.config.dock_current_wait_timeout_seconds):
            self._rollback_charge_async("等待充电电流超时")
            return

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

        if (self._pending_charge and power.get("charger_controller_mode") == "legacy"
                and self._charger_ready(power)):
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
                and snapshot.get("charge_stage") not in {None, "idle", "error"}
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
            if not self.power_mode.snapshot().get("normal_restore_pending"):
                self._set_charge_recovery(True, source="full_charge")
            self._schedule_normal_restore()

    def _set_charge_recovery(self, pending: bool, **fields) -> None:
        setter = getattr(self.power_mode, "set_charge_recovery", None)
        if callable(setter):
            setter(pending, **fields)

    def _schedule_normal_restore(self) -> None:
        with self._lock:
            if self.work_mode_changing or (self._completion_thread and self._completion_thread.is_alive()):
                return
            self._completion_thread = threading.Thread(
                target=self._finish_full_charge, daemon=True, name="full-charge-restore",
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
        if state.get("transition_state") != "ready":
            idle = False
            source = "mode_transition"
        elif standby:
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
        # Track idle time above the battery threshold too, and reset it on motion.
        now = time.monotonic()
        idle, idle_seconds, idle_context = self._idle_state(now)
        if not power.get("available") or power.get("percent") is None:
            self._audit_skip("power_unavailable", available=power.get("available"), percent=power.get("percent"), **idle_context)
            with self._lock:
                self._auto_charge_samples = 0
            return
        percent = int(power["percent"])
        if power.get("charging") is True:
            self._audit_skip("already_charging", percent=percent, **idle_context)
            with self._lock:
                self._auto_charge_samples = 0
            return
        if percent >= self.config.auto_charge_on_dock_percent:
            self._audit_skip("battery_above_threshold", percent=percent,
                             threshold_percent=self.config.auto_charge_on_dock_percent, **idle_context)
            with self._lock:
                self._auto_charge_samples = 0
            return
        dock_confirmed = self._charger_ready(power)
        probe = self._can_probe_dock(power)
        if not idle:
            self._audit_skip("not_idle", percent=percent, idle_s=round(idle_seconds, 1), **idle_context)
            with self._lock:
                self._auto_charge_samples = 0
            return
        blind = (
            self.config.auto_charge_blind_attempt
            and not dock_confirmed
            and not probe
            and idle_context.get("mode") != "cooling_standby"
            and idle_seconds >= self.config.auto_charge_idle_seconds
        )
        if not dock_confirmed and not blind and not probe:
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
            elif probe:
                self._pending_contact_timeout = min(self.config.dock_probe_timeout_seconds,
                                                    self.config.dock_contact_wait_timeout_seconds)
            self._audit("auto_charge_attempt", percent=percent, blind=blind, probe=probe,
                        dock_confirmed=dock_confirmed, idle_s=round(idle_seconds, 1), **idle_context)
            self._auto_charge_thread = threading.Thread(
                target=self._auto_charge_on_dock,
                args=(percent, blind, probe),
                daemon=True,
                name="auto-charge-on-dock",
            )
            self._auto_charge_thread.start()

    def _auto_charge_on_dock(self, percent: int, blind: bool = False, probe: bool = False) -> None:
        try:
            LOGGER.warning(
                "battery %d%% and robot idle%s; starting charge automatically",
                percent,
                " (no confirmed contact, blind attempt)" if blind else " with dock contact",
            )
            self._auto_charge_active = True
            if blind:
                # 接触靠狗身压住极片，所以先趴下，等姿态稳定再拉起桩控制器。
                if self.power_mode.snapshot().get("mode") == "cooling_standby":
                    raise ProtocolError("CHARGE_CONTACT_UNCONFIRMED", "待机接触未确认，保持待机并等待人工检查")
                if not self._invoke_posture_handler(self._lie_down_handler, "lie_down"):
                    raise ProtocolError("CHARGE_POSTURE_UNCONFIRMED", "趴下动作未确认，已取消自动充电")
                settle = max(0.0, float(self.config.auto_charge_lie_down_settle_seconds))
                if settle:
                    time.sleep(settle)
            with self._control_lock:
                idle, _, _ = self._idle_state(time.monotonic())
                latest = self._latest_power
                if (not idle or self.work_mode_changing
                        or time.monotonic() < self._manual_disconnect_inhibit_until
                        or not latest.get("available") or latest.get("charging")
                        or (probe and not self._can_probe_dock(latest))
                        or latest.get("percent") is None
                        or int(latest["percent"]) >= self.config.auto_charge_on_dock_percent):
                    self._auto_charge_active = False
                    self._audit("auto_charge_cancelled", reason="pre_start_conditions_changed")
                    return
                result = self.start()
            LOGGER.info(
                "automatic charge start: stage=%s dock_ready=%s blind=%s",
                result.get("charge_stage"),
                result.get("dock_ready"),
                blind,
            )
        except Exception as exc:
            LOGGER.exception("automatic charge start failed")
            if isinstance(exc, ProtocolError) and exc.code == "CHARGE_POSTURE_UNCONFIRMED":
                self._set_charge_recovery(False, error=str(exc))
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
        """Cancel a failed charging attempt while retaining the selected work mode."""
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
            self._set_charge_recovery(False, error=reason)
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
            with self._control_lock:
                state = self.power_mode.snapshot()
                if not state.get("auto_charge_enabled") or state.get("normal_restore_pending"):
                    return
                LOGGER.warning("retrying charge start after thermal protection recovery")
                result = self._set_legacy_pile_state("lying")
                LOGGER.info("charge retry completed: %s", result.get("stdout", "").strip()[-200:])
        except Exception:
            LOGGER.exception("automatic charge retry after thermal protection failed")

    def _finish_full_charge(self) -> None:
        try:
            with self._control_lock:
                recovery = self.power_mode.snapshot()
                if not recovery.get("normal_restore_pending"):
                    return
                LOGGER.info("disconnecting charge while preserving work mode, attempt %s",
                            int(recovery.get("normal_restore_attempts", 0)) + 1)
                self.stop(manual=False)
                if recovery.get("normal_restore_source") == "full_charge" and callable(self._full_charge_handler):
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
            if "Timeout waiting for OK response to command: AT+ROLE?" in result["stderr"]:
                raise ProtocolError(
                    "CHARGE_AT_UNRESPONSIVE", "充电桩串口蓝牙模块无 AT 响应，请检查模块供电及串口连接", result,
                )
            raise ProtocolError("CHARGE_CONTROL_FAILED", result["stderr"] or result["stdout"])
        return result

    @staticmethod
    def _can_probe_dock(power: dict) -> bool:
        age = power.get("dock_feedback_age_seconds")
        return bool(power.get("charger_controller_active") is True
                    and power.get("charger_controller_mode") == "legacy"
                    and power.get("legacy_charge_module") == "unknown"
                    and power.get("dock_feedback_valid") is True
                    and age is not None and 0 <= float(age) <= 10
                    and power.get("bluetooth_connected") is True
                    and all(power.get(key) in {0, 1} for key in
                            ("charge_pin", "negative_contact", "positive_contact")))

    @staticmethod
    def _charger_ready(power: dict) -> bool:
        if (not power.get("available") or power.get("charger_controller_active") is not True
                or power.get("dock_feedback_valid") is not True
                or power.get("dock_contact_confirmed") is not True):
            return False
        age = power.get("dock_feedback_age_seconds")
        if age is None or not 0 <= float(age) <= 10.0:
            return False
        if power.get("charger_controller_mode") == "arc_platform":
            return (power.get("arc_platform_active") is True and power.get("arc_dock_state") in {1, 2}
                    and power.get("arc_dock_error_code") == 0 and not power.get("arc_dock_error"))
        return all((
            power.get("charger_controller_mode") == "legacy",
            power.get("bluetooth_connected") is True,
            power.get("charge_pin") == 1,
            power.get("negative_contact") == 1,
            power.get("positive_contact") == 1,
        ))

    @staticmethod
    def _missing_dock_conditions(power: dict) -> list[str]:
        if power.get("charger_controller_active") is not True:
            return ["充电控制器未运行"]
        if power.get("dock_feedback_valid") is not True:
            return ["等待本次控制器的实时停靠反馈"]
        if power.get("charger_controller_mode") == "arc_platform":
            return [power.get("arc_dock_error") or "ARC 尚未确认停靠接触"]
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
