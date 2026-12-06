"""Timeout and cancellation for subprocesses started in their own session."""

import asyncio
import os
import signal


async def communicate(
    process: asyncio.subprocess.Process, timeout: float, input_data: bytes | None = None
) -> tuple[bytes, bytes]:
    exchange = asyncio.create_task(process.communicate(input_data))
    try:
        return await asyncio.wait_for(asyncio.shield(exchange), timeout)
    except (TimeoutError, asyncio.CancelledError):
        # Shells and SDKs launch descendants that can retain the pipes after their
        # original process exits. Kill the session even when returncode is set.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(asyncio.shield(exchange), 2)
        except TimeoutError:
            exchange.cancel()
            await asyncio.gather(exchange, return_exceptions=True)
        raise
