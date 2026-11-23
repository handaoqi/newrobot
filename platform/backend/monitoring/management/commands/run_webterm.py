import asyncio
import logging

import websockets
from django.core.management.base import BaseCommand

from monitoring.webterm import terminal_connection


class Command(BaseCommand):
    help = "Serve authenticated SSH web terminals on the cloud host."

    def add_arguments(self, parser):
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=8766)

    def handle(self, *args, **options):
        logger = logging.getLogger("monitoring.webterm")
        logger.setLevel(logging.INFO)
        if not logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logger.addHandler(handler)
        logger.propagate = False

        async def serve():
            async with websockets.serve(
                terminal_connection, options["host"], options["port"],
                max_size=65536, ping_interval=20, ping_timeout=120, close_timeout=3,
            ):
                self.stdout.write(f"Web terminal listening on {options['host']}:{options['port']}")
                await asyncio.Future()

        try:
            asyncio.run(serve())
        except KeyboardInterrupt:
            pass
