"""Checks the SSE `cursor` resume (the per-region SSE cursor design, and the
vehicle metadata design that replaced its per-event region): each event's
cursor is filed under its vehicle's region and sent back as `<region>_cursor`
on every reconnect, so the connect snapshot starts after it.

The region comes from the newest `vehicle_metadata` event for the vin on the
current connection; until one has come, from the event's own `region`. A
cursor with neither is ignored. The map is reset on every connect, and a
later metadata replaces an earlier one (the vehicle metadata design's
mid-stream rule: the server sends the metadata again). A first connect sends
`na_cursor=0` and `eu_cursor=0` (no position yet), which is what makes the
server give both regions' positions. Every connect sends `cache=true` and
`local=false` explicitly, and never a bare `cursor`.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from teslemetry_stream.stream import TeslemetryStream

VIN = "LRW3F7EK4NC000001"


def line(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event)}\n".encode()


def event(
    cursor: int | None = None, region: str | None = None, vin: str = VIN
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "vin": vin,
        "createdAt": "2026-11-07T10:00:00.000Z",
        "data": {"Odometer": 1},
    }
    if cursor is not None:
        ev["cursor"] = cursor
    if region is not None:
        ev["region"] = region
    return ev


def metadata(region: str, vin: str = VIN) -> dict[str, Any]:
    return {
        "vehicle_metadata": {"region": region},
        "vin": vin,
        "createdAt": "2026-11-07T10:00:00.000Z",
    }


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


async def test_cursor_without_region(results: list[bool]) -> None:
    session = FakeSession([FakeResponse([event(5), event()]), FakeResponse([event()])])
    stream = make_stream(session, topics=["data"])
    stream.active = True

    await stream.__anext__()
    await stream.__anext__()
    await stream.__anext__()  # body ends, reconnects
    results.append(
        check(
            "a cursor with no metadata and no region is ignored",
            sent_cursor_names(session, 1) == ["eu_cursor", "na_cursor"]
            and sent_cursor(session, 1, "na_cursor") == "0"
            and sent_cursor(session, 1, "eu_cursor") == "0",
            f"got {session.calls[1]['params']}",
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


async def test_metadata_region(results: list[bool]) -> None:
    other = "5YJ3E1EA7KF000002"
    session = FakeSession(
        [
            FakeResponse(
                [
                    metadata("eu"),
                    event(12),
                    event(20, "na"),
                    event(3, "na", vin=other),
                ]
            ),
            FakeResponse([event()]),
        ]
    )
    stream = make_stream(session)
    stream.active = True

    for _ in range(5):
        await stream.__anext__()
    results.append(
        check(
            "metadata files a region-less cursor; it beats the event's region",
            sent_cursor(session, 1, "eu_cursor") == "20"
            and sent_cursor(session, 1, "na_cursor") == "3"
            and sent_cursor(session, 1) is None,
            f"got {session.calls[1]['params']}",
        )
    )


async def test_metadata_replaced(results: list[bool]) -> None:
    session = FakeSession(
        [
            FakeResponse([metadata("na"), event(5), metadata("eu"), event(6)]),
            FakeResponse([event()]),
        ]
    )
    stream = make_stream(session)
    stream.active = True

    for _ in range(5):
        await stream.__anext__()
    results.append(
        check(
            "a later metadata for the vin replaces the earlier one",
            sent_cursor(session, 1, "na_cursor") == "5"
            and sent_cursor(session, 1, "eu_cursor") == "6",
            f"got {session.calls[1]['params']}",
        )
    )


async def test_metadata_reset_on_reconnect(results: list[bool]) -> None:
    session = FakeSession(
        [
            FakeResponse([metadata("eu"), event(12)]),
            FakeResponse([event(30)]),
            FakeResponse([event()]),
        ]
    )
    stream = make_stream(session)
    stream.active = True

    await stream.__anext__()
    await stream.__anext__()
    await stream.__anext__()  # body ends, reconnects, reads event(30)
    await stream.__anext__()  # body ends, reconnects
    results.append(
        check(
            "metadata from an earlier connection files no cursor",
            sent_cursor(session, 2, "eu_cursor") == "12"
            and sent_cursor(session, 2, "na_cursor") == "0",
            f"got {session.calls[2]['params']}",
        )
    )


async def test_metadata_dispatch(results: list[bool]) -> None:
    # The event is routed under its own member, so a {"vin"} listener sees it
    # without mistaking it for ingest's `metadata` provenance, and a listener
    # waiting for signal data never receives it.
    session = FakeSession([FakeResponse([metadata("eu"), event(12)])])
    stream = make_stream(session, parse_timestamp=True)
    by_vin: list[dict[str, Any]] = []
    by_data: list[dict[str, Any]] = []
    stream.async_add_listener(by_vin.append, {"vin": VIN})
    stream.async_add_listener(by_data.append, {"vin": VIN, "data": None})
    stream.active = True

    stream._dispatch(await stream.__anext__())
    stream._dispatch(await stream.__anext__())
    first = by_vin[0] if by_vin else {}
    results.append(
        check(
            "a vin listener gets vehicle_metadata under its own member",
            first.get("vehicle_metadata") == {"region": "eu"}
            and "metadata" not in first
            and first.get("timestamp") == 1794045600000,
            f"got {first}",
        )
    )
    results.append(
        check(
            "a data listener receives only the data event",
            [e.get("cursor") for e in by_data] == [12],
            f"got {by_data}",
        )
    )


async def main() -> int:
    results: list[bool] = []
    await test_cursor_without_region(results)
    await test_first_connect_params(results)
    await test_regional_resume(results)
    await test_unknown_region(results)
    await test_metadata_region(results)
    await test_metadata_replaced(results)
    await test_metadata_reset_on_reconnect(results)
    await test_metadata_dispatch(results)
    passed = sum(results)
    print(f"\n{passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
