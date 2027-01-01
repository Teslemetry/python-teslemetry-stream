"""Tests for listen_ACChargerPower: AC power that drops to zero when charging ends.

Each case lists every value the consumer is called back with, in order.
"""

from __future__ import annotations

import asyncio
from typing import Any

from teslemetry_stream.const import Signal
from teslemetry_stream.stream import TeslemetryStream
from teslemetry_stream.vehicle import TeslemetryStreamVehicle

VIN = "TESTVIN0000000001"
STATE = Signal.DETAILED_CHARGE_STATE
AC = Signal.AC_CHARGING_POWER
DC = Signal.DC_CHARGING_POWER

CHARGING = "DetailedChargeStateCharging"
COMPLETE = "DetailedChargeStateComplete"

CASES: list[tuple[str, list[dict[Signal, Any]], list[float | None]]] = [
    *[
        (
            f"{state} alone ends charging",
            [{STATE: CHARGING, AC: 7}, {STATE: f"DetailedChargeState{state}"}],
            [7, 0],
        )
        for state in ("Disconnected", "NoPower", "Complete", "Stopped")
    ],
    ("first state seen is not charging", [{STATE: COMPLETE}], [0]),
    ("charging state alone reports nothing", [{STATE: CHARGING}], []),
    (
        "zero reported once across not-charging states",
        [{STATE: COMPLETE}, {STATE: "DetailedChargeStateDisconnected"}],
        [0],
    ),
    ("late power while not charging", [{STATE: COMPLETE}, {AC: 7}], [0, 0]),
    (
        "power in the message that ends charging",
        [{STATE: CHARGING, AC: 7}, {AC: 7, STATE: COMPLETE}],
        [7, 0, 0],
    ),
    (
        "power in the message that starts charging",
        [{STATE: COMPLETE}, {AC: 2, STATE: "DetailedChargeStateStarting"}],
        [0, 2],
    ),
    (
        "null passes through",
        [{STATE: CHARGING, AC: None}, {STATE: COMPLETE}, {AC: None}],
        [None, 0, None],
    ),
    ("power before any charge state", [{AC: 7}], [7]),
    ("zero while charging", [{STATE: CHARGING, AC: 0}], [0]),
    ("DC power is ignored", [{STATE: CHARGING, AC: 0, DC: 150}, {DC: 148}], [0]),
    *[
        (
            f"{state} state says nothing",
            [
                {STATE: state},
                {STATE: CHARGING, AC: 7},
                {STATE: state},
                {AC: 8},
                {STATE: COMPLETE},
                {STATE: state},
                {AC: 8},
            ],
            [7, 8, 0, 0],
        )
        for state in (None, "DetailedChargeStateUnknown", "DetailedChargeStateCalibrating")
    ],
]


async def main() -> None:
    failed = False
    for name, messages, expected in CASES:
        stream = TeslemetryStream(None, "token", manual=True)  # type: ignore[arg-type]
        vehicle = TeslemetryStreamVehicle(stream, VIN)
        vehicle.fields = {STATE.value: {}, AC.value: {}}
        vehicle._populated = True
        before = len(stream._listeners)
        got: list[float | None] = []
        unsub = vehicle.listen_ACChargerPower(got.append)
        for message in messages:
            stream.ingest({k.value: v for k, v in message.items()}, vin=VIN)
        unsub()
        left = len(stream._listeners) - before
        ok = got == expected and left == 0
        failed |= not ok
        print(f"{name:<60} {'PASS' if ok else 'FAIL'}  got {got}, {left} listeners left")
    await asyncio.sleep(0)
    print("FAILURES PRESENT" if failed else "ALL PASS")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
