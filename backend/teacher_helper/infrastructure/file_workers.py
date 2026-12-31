"""Shared limit for CPU and memory intensive file operations."""

from anyio import CapacityLimiter, to_thread

_slots = CapacityLimiter(2)


async def run_file_work(function, *args):
    return await to_thread.run_sync(function, *args, limiter=_slots)
