import asyncio

import websockets
from django.core.management.base import BaseCommand

from monitoring.webterm import terminal_connection


class Command(BaseCommand):
    help = "Serve authenticated SSH web terminals on the cloud host."

    def add_arguments(self, parser):
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=8766)

    def handle(self, *args, **options):
        async def serve():
            async with websockets.serve(
                terminal_connection, options["host"], options["port"],
                max_size=65536, ping_interval=20, close_timeout=3,
            ):
                self.stdout.write(f"Web terminal listening on {options['host']}:{options['port']}")
                await asyncio.Future()

        try:
            asyncio.run(serve())
        except KeyboardInterrupt:
            pass
