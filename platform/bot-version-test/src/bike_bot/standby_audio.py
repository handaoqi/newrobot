from __future__ import annotations

import argparse
import logging
import signal
import threading

from .audio_commands import AudioCommandClient
from .config import AppConfig


LOGGER = logging.getLogger(__name__)


def run(stop_event: threading.Event, client: AudioCommandClient) -> None:
    try:
        while not stop_event.is_set():
            try:
                command = client.poll_once()
                if command:
                    client.replace_command(command)
            except Exception:
                LOGGER.exception("standby audio command poll failed")
                stop_event.wait(2)
                continue
            stop_event.wait(0.5)
    finally:
        client.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description="Standby alert audio worker")
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_args: stop.set())
    client = AudioCommandClient(AppConfig.from_file(args.config))
    run(stop, client)


if __name__ == "__main__":
    main()
