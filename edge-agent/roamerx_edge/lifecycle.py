from __future__ import annotations

import faulthandler
import logging
import os
import threading
import time
from pathlib import Path

from .protocol import build_ack, decode_message


LOGGER = logging.getLogger(__name__)


def enable_fault_logging(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    previous = sorted(directory.glob("edge-fault-*.log"), key=lambda path: path.stat().st_mtime)
    for path in previous[:-4]:
        path.unlink(missing_ok=True)
    stream = (directory / f"edge-fault-{time.time_ns()}-{os.getpid()}.log").open("a", buffering=1)
    faulthandler.enable(file=stream, all_threads=True)
    return stream


class StartupPresence:
    """Keep initialization visible without accepting commands before adapters exist."""

    def __init__(self, mqtt, config, stop_event, watchdog):
        self.mqtt = mqtt
        self.config = config
        self.stop_event = stop_event
        self.watchdog = watchdog
        self.finished = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="startup-presence")

    def reject_command(self, raw):
        envelope = decode_message(raw)
        if envelope.robot_id != self.config.robot.id:
            return
        self.mqtt.publish_ack(envelope.payload["command_id"], build_ack(
            envelope, accepted=False, edge_state_version=0,
            code="EDGE_INITIALIZING", message="Edge is initializing; retry after ROS is ready",
        ))

    def start(self):
        self.mqtt.set_handlers(self.reject_command, None)
        self.mqtt.connect()
        self.thread.start()

    def finish(self):
        self.finished.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=2)

    def _run(self):
        deadline = time.monotonic() + 180
        announced = False
        next_heartbeat = 0.0
        current_map = {"map_id": self.config.robot.current_map_id, "map_version": self.config.robot.current_map_version}
        while not self.finished.is_set() and not self.stop_event.is_set():
            if time.monotonic() >= deadline:
                LOGGER.critical("Edge initialization exceeded 180 seconds; restarting")
                os._exit(70)
            self.watchdog()
            if self.mqtt.wait_connected(0.1):
                if not announced:
                    self.mqtt.publish_presence("presence.online", {
                        "agent_version": self.config.robot.agent_version,
                        "capabilities": [], "current_map": current_map, "startup_phase": "initializing",
                    }, retain=True)
                    announced = True
                if time.monotonic() >= next_heartbeat:
                    self.mqtt.publish_presence("presence.heartbeat", {"startup_phase": "initializing"})
                    self.mqtt.publish_status({
                        "runtime": {"ros_ready": False, "nav_ready": False, "startup_phase": "initializing"},
                        "current_map": current_map,
                    })
                    next_heartbeat = time.monotonic() + 5
            else:
                announced = False
            self.finished.wait(1)
