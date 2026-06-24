from __future__ import annotations

import asyncio
import itertools
import json
from typing import Any


class RealtimeEvent:
    def __init__(self, seq: int, event_type: str, data: dict[str, Any]) -> None:
        self.seq = seq
        self.event_type = event_type
        self.data = data

    def as_sse(self) -> str:
        payload = {"seq": self.seq, "type": self.event_type, "data": self.data}
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class RealtimeEventBroker:
    """Tiny fan-out broker: publish() pushes an event to every subscriber queue.

    publish() is sync and uses put_nowait so it is safe to call from the SDK
    receive-loop callback running on the event loop thread.
    """

    def __init__(self) -> None:
        self._subscribers: list[asyncio.Queue[RealtimeEvent]] = []
        self._seq = itertools.count(1)

    def subscribe(self) -> asyncio.Queue[RealtimeEvent]:
        queue: asyncio.Queue[RealtimeEvent] = asyncio.Queue(maxsize=1000)
        self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[RealtimeEvent]) -> None:
        if queue in self._subscribers:
            self._subscribers.remove(queue)

    def publish(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        event = RealtimeEvent(next(self._seq), event_type, data or {})
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass
