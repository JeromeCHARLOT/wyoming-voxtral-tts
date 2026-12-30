"""Vérifie que le serveur répond au message Wyoming 'describe' (sans appeler l'API)."""

import asyncio

from wyoming.client import AsyncTcpClient
from wyoming.info import Describe, Info


async def main() -> None:
    async with AsyncTcpClient("127.0.0.1", 10200) as client:
        await client.write_event(Describe().event())
        event = await client.read_event()
        if event is None or not Info.is_type(event.type):
            raise SystemExit(1)


asyncio.run(asyncio.wait_for(main(), timeout=4))
