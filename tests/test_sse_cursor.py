"""Checks the SSE `cursor` resume: the stream keeps the last `cursor` an event
carried and sends it back on every reconnect, so the connect snapshot starts
after it. A first connect omits it and takes a full snapshot.

Per-region resume (the per-region SSE cursor design): an event naming its
`region` files its cursor under that region, sent back as `<region>_cursor`;
a first connect sends `na_cursor=0` and `eu_cursor=0` (no position yet), which
is what makes the server give both regions' positions. A server that names no
region keeps the legacy single `cursor`, sent alone. Every connect sends
`cache=true` and `local=false` explicitly.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from teslemetry_stream.stream import TeslemetryStream

VIN = "LRW3F7EK4NC000001"


def line(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event)}\n".encode()


def event(cursor: int | None = None, region: str | None = None) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "vin": VIN,
        "createdAt": "2026-11-07T10:00:00.000Z",
        "data": {"Odometer": 1},
    }
    if cursor is not None:
        ev["cursor"] = cursor
    if region is not None:
        ev["region"] = region
    return ev


class FakeContent:
    """Response body that yields its lines once, then ends cleanly."""

    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    def __aiter__(self) -> FakeContent:
        return self

    async def __anext__(self) -> bytes:
        if not self._lines:
            raise StopAsyncIteration
        return self._lines.pop(0)


class FakeResponse:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.url = "https://fake.teslemetry.com/sse"
        self.status = 200
        self.content = FakeContent([line(e) for e in events])

    def close(self) -> None:
        pass


class FakeSession:
    def __init__(self, responses: list[FakeResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_stream(session: FakeSession, **kwargs: Any) -> TeslemetryStream:
    return TeslemetryStream(
        session=session,  # type: ignore[arg-type]
        access_token="test-token",
        server="api.teslemetry.com",
        manual=True,
        **kwargs,
    )


def sent_cursor(session: FakeSession, index: int, name: str = "cursor") -> str | None:
    return session.calls[index]["params"].get(name)


def sent_cursor_names(session: FakeSession, index: int) -> list[str]:
    return sorted(k for k in session.calls[index]["params"] if k.endswith("cursor"))


def check(label: str, ok: bool, detail: str = "") -> bool:
    print(f"{label:<72} {'PASS' if ok else 'FAIL'}{'  ' + detail if detail else ''}")
    return ok


async def test_resume(results: list[bool]) -> None:
    session = FakeSession(
        [
            FakeResponse([event(5), event()]),
            FakeResponse([event(9)]),
            FakeResponse([event()]),
        ]
    )
    stream = make_stream(session, topics=["data"])
    stream.active = True

    await stream.__anext__()
    results.append(
        check("first connect omits the legacy cursor", sent_cursor(session, 0) is None)
    )
    results.append(check("cursor tracked from an event", stream._cursor == 5))

    await stream.__anext__()
    results.append(
        check("an event without cursor keeps the last value", stream._cursor == 5)
    )

    await stream.__anext__()  # body ends, reconnects
    results.append(
        check(
            "reconnect sends the last cursor",
            sent_cursor(session, 1) == "5",
            f"got {sent_cursor(session, 1)!r}",
        )
    )
    results.append(
        check(
            "cursor sent next to cache=true",
            session.calls[1]["params"].get("cache") == "true",
        )
    )
    results.append(
        check(
            "older server: the legacy cursor is sent alone",
            sent_cursor_names(session, 1) == ["cursor"],
            f"got {sent_cursor_names(session, 1)}",
        )
    )


async def test_first_connect_params(results: list[bool]) -> None:
    session = FakeSession([FakeResponse([event(5, "na")])])
    stream = make_stream(session)
    stream.active = True

    await stream.__anext__()
    params = session.calls[0]["params"]
    results.append(
        check(
            "first connect sends na_cursor=0 and eu_cursor=0 only",
            sent_cursor_names(session, 0) == ["eu_cursor", "na_cursor"]
            and sent_cursor(session, 0, "na_cursor") == "0"
            and sent_cursor(session, 0, "eu_cursor") == "0",
            f"got {session.calls[0]['params']}",
        )
    )
    results.append(check("first connect sends cache=true", params.get("cache") == "true"))
    results.append(check("first connect sends local=false", params.get("local") == "false"))


async def test_regional_resume(results: list[bool]) -> None:
    session = FakeSession(
        [
            FakeResponse(
                [event(5, "na"), event(12, "eu"), event(None, "na"), event(7, "na")]
            ),
            FakeResponse([event(8, "na")]),
        ]
    )
    stream = make_stream(session)
    stream.active = True

    for _ in range(4):
        await stream.__anext__()
    await stream.__anext__()  # body ends, reconnects

    results.append(
        check(
            "reconnect sends each region's last cursor",
            sent_cursor(session, 1, "na_cursor") == "7"
            and sent_cursor(session, 1, "eu_cursor") == "12",
            f"got na={sent_cursor(session, 1, 'na_cursor')!r} "
            f"eu={sent_cursor(session, 1, 'eu_cursor')!r}",
        )
    )
    results.append(
        check(
            "regional reconnect sends no legacy cursor",
            sent_cursor(session, 1) is None,
            f"got {sent_cursor(session, 1)!r}",
        )
    )
    results.append(
        check(
            "regional reconnect keeps cache=true and local=false",
            session.calls[1]["params"].get("cache") == "true"
            and session.calls[1]["params"].get("local") == "false",
        )
    )


async def test_unknown_region(results: list[bool]) -> None:
    session = FakeSession(
        [FakeResponse([event(5, "na"), event(31, "ap")]), FakeResponse([event()])]
    )
    stream = make_stream(session)
    stream.active = True

    await stream.__anext__()
    await stream.__anext__()
    await stream.__anext__()  # body ends, reconnects
    results.append(
        check(
            "an unknown region is sent as <region>_cursor",
            sent_cursor(session, 1, "ap_cursor") == "31"
            and sent_cursor(session, 1, "na_cursor") == "5"
            and sent_cursor(session, 1, "eu_cursor") == "0",
            f"got {sent_cursor_names(session, 1)}",
        )
    )


async def test_server_version_change(results: list[bool]) -> None:
    # A deploy can move the stream between a server that names regions and
    # one that does not; each kind of cursor replaces the other.
    session = FakeSession(
        [
            FakeResponse([event(5), event(9, "na")]),
            FakeResponse([event(10, "na"), event(4, "eu"), event(11)]),
            FakeResponse([event(12, "na")]),
            FakeResponse([event()]),
        ]
    )
    stream = make_stream(session)
    stream.active = True

    await stream.__anext__()
    await stream.__anext__()
    await stream.__anext__()  # body ends, reconnects
    results.append(
        check(
            "a region-tagged cursor replaces the legacy one",
            sent_cursor_names(session, 1) == ["eu_cursor", "na_cursor"]
            and sent_cursor(session, 1, "na_cursor") == "9"
            and sent_cursor(session, 1, "eu_cursor") == "0",
            f"got {session.calls[1]['params']}",
        )
    )

    await stream.__anext__()
    await stream.__anext__()
    await stream.__anext__()  # body ends, reconnects
    results.append(
        check(
            "an untagged cursor replaces the regional ones",
            sent_cursor_names(session, 2) == ["cursor"]
            and sent_cursor(session, 2) == "11",
            f"got {session.calls[2]['params']}",
        )
    )

    await stream.__anext__()  # body ends, reconnects
    results.append(
        check(
            "regional positions held before an untagged cursor are dropped",
            sent_cursor(session, 3, "na_cursor") == "12"
            and sent_cursor(session, 3, "eu_cursor") == "0",
            f"got {session.calls[3]['params']}",
        )
    )


async def main() -> int:
    results: list[bool] = []
    await test_resume(results)
    await test_first_connect_params(results)
    await test_regional_resume(results)
    await test_unknown_region(results)
    await test_server_version_change(results)
    passed = sum(results)
    print(f"\n{passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
