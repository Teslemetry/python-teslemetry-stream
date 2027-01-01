"""Vehicle class for handling streaming field updates."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

import aiohttp

from .const import (
    BMSState,
    BuckleStatus,
    CabinOverheatProtectionModeState,
    CableType,
    CarType,
    ChargePort,
    ChargePortLatch,
    ChargeState,
    ChargeUnitPreference,
    ClimateKeeperModeState,
    ClimateOverheatProtectionTempLimit,
    DefrostModeState,
    DetailedChargeState,
    DisplayState,
    DistanceUnit,
    DriveInverterState,
    FastCharger,
    FollowDistance,
    ForwardCollisionSensitivity,
    GuestModeMobileAccess,
    HvacAutoModeState,
    HvacPowerState,
    HvilStatus,
    Key,
    LaneAssistLevel,
    MediaStatus,
    NetworkInterface,
    PowershareState,
    PowershareStopReasonStatus,
    PowershareTypeStatus,
    PressureUnit,
    ScheduledChargingMode,
    SentryModeState,
    ShiftState,
    Signal,
    SpeedAssistLevel,
    State,
    Status,
    SunroofInstalledState,
    TemperatureUnit,
    TeslaLocation,
    TonneauPositionState,
    TonneauTentModeState,
    TurnSignalState,
    WindowState,
)

if TYPE_CHECKING:
    from .stream import TeslemetryStream
else:
    TeslemetryStream = None

LOGGER = logging.getLogger(__package__)


_T = TypeVar("_T")

AlertChange = Literal["started", "ended"]


class TeslemetryStreamVehicle:
    """Handle streaming field updates."""

    fields: dict[str, dict[str, int]]
    _config: dict[str, Any]
    _flight: asyncio.Task[None] | None
    _populated: bool
    _populate_flight: asyncio.Task[None] | None

    def __init__(self, stream: TeslemetryStream, vin: str):
        # A dictionary of TelemetryField keys and null values
        self.stream = stream
        self.vin: str = vin
        self.lock = asyncio.Lock()
        # Per-instance: class-level dicts would share pending config between vehicles
        self.fields = {}
        self._config = {}
        # Whether fields reflects a real server answer (a push event or a
        # REST fetch) rather than just its unset default - gates add_field's
        # lazy REST fetch below.
        self._populated = False
        # The single in-flight (or most recently completed) coalesced flush.
        # Callers that arrive while it is running merge into `_config` and
        # await it instead of starting their own PATCH.
        self._flight = None
        # The single in-flight populating get_config() call, so a batch of
        # listeners (e.g. HA integration setup) discovering an unpopulated
        # vehicle joins one GET instead of each starting its own.
        self._populate_flight = None
        # Callbacks told when the server refuses a config update.
        self._config_refused_listeners: dict[
            object, Callable[[str, str | None], None]
        ] = {}
        # Registered from birth, not lazily, so no connection can ever
        # predate this listener and miss a config event. Safe outside a
        # running loop: `internal=True` makes async_add_listener's
        # schedule_refresh unconditionally False, so it never reaches the
        # asyncio.create_task() call that requires one.
        self.stream.async_add_listener(
            self._on_config_event,
            {Key.VIN: self.vin, Key.CONFIG: None},
            internal=True,
        )
        # A disconnect can leave fields stale until the next connection's
        # config snapshot arrives - unpopulate so a field-config call
        # landing in that window awaits a fresh fetch instead of trusting
        # the pre-disconnect record.
        self.stream.async_add_connection_listener(self._on_connection_event)
        # Alerts seen, keyed by (name, startedAt), newest first.
        self._alerts: dict[tuple[str, str], dict[str, Any]] = {}
        # The transitions found in the alerts event being dispatched, read by
        # each listen_AlertChanges listener, which dispatch runs after this
        # internal one.
        self._alert_event: dict[str, Any] | None = None
        self._alert_changes: list[tuple[AlertChange, dict[str, Any]]] = []
        self.stream.async_add_listener(
            self._on_alerts_event,
            {Key.VIN: self.vin, Key.ALERTS: None},
            internal=True,
        )

    @property
    def config(self) -> dict[str, Any]:
        """Return current configuration."""
        return {
            "fields": self.fields,
        }

    async def get_config(self) -> None:
        """Get the current configuration for the vehicle."""

        headers = await self.stream.headers()
        req = await self.stream._session.get(
            f"https://api.teslemetry.com/api/config/{self.vin}",
            headers=headers,
            raise_for_status=False,
        )
        if req.status == 200:
            response = await req.json()

            self.fields = response.get("fields", {})
            self._populated = True
            return
        if req.status == 404:
            # No config exists for this vehicle yet - an authoritative
            # answer (empty), not a missing one. Clear any fields left over
            # from before a disconnect: without this, a config deleted
            # elsewhere while offline would leave add_field() no-op'ing
            # forever against a record the server no longer has.
            self.fields = {}
            self._populated = True
            return

        req.raise_for_status()

    def _on_connection_event(self, connected: bool) -> None:
        """Unpopulate on disconnect - see the __init__ registration comment."""
        if not connected:
            self._populated = False

    async def _ensure_populated(self) -> None:
        """Lazily fetch current config over REST if not yet known.

        Optimistic updates from `_on_config_event` keep the record fresh
        once established; this only covers the gap before a connection's
        first snapshot (or after a disconnect) arrives. Concurrent callers
        join the same fetch rather than each issuing their own GET.
        """
        if self._populated:
            return
        flight = self._populate_flight
        if flight is None or flight.done():
            flight = asyncio.ensure_future(self.get_config())
            self._populate_flight = flight
        try:
            await asyncio.shield(flight)
        except (TimeoutError, aiohttp.ClientError) as error:
            # Unlike a 404, a failed fetch isn't authoritative - stay
            # unpopulated and let the caller proceed against whatever
            # `fields` currently holds, rather than raising into a
            # fire-and-forget `_enable_field()` task where nobody would
            # ever see the exception or retry the stranded field request.
            LOGGER.warning(
                "Config fetch failed for %s, proceeding without it: %s", self.vin, error
            )

    def _on_config_event(self, event: dict[str, Any]) -> None:
        """Sync the record from a server-pushed config event.

        This keeps `fields` current with changes made elsewhere, such as by
        another client or the console.
        A well-typed `fields` piece replaces the record; a malformed one is
        logged and skipped so it can't corrupt the last-known-good record.
        """
        config = event.get(Key.CONFIG)
        if not isinstance(config, dict):
            LOGGER.warning(
                "Ignoring malformed config event for %s: %r", self.vin, config
            )
            return

        self._populated = True

        if "fields" in config:
            fields = config["fields"]
            # Every entry must itself be a dict (e.g. {"interval_seconds": 60}
            # or {}) - `fields: dict[str, dict[str, int]]` - so a downstream
            # `self.fields[field].get(...)` (add_field's no-op check) can't
            # raise AttributeError on a null/scalar entry that snuck in.
            if isinstance(fields, dict) and all(
                isinstance(value, dict) for value in fields.values()
            ):
                # Copied, not aliased - the event dict is also handed to
                # public listeners, and a consumer mutating it in place
                # must not corrupt this record.
                self.fields = {field: dict(value) for field, value in fields.items()}
            else:
                LOGGER.warning(
                    "Ignoring malformed fields in config event for %s: %r",
                    self.vin,
                    fields,
                )

    async def update_config(self, config: dict[str, Any]) -> None:
        """Request a configuration update for the vehicle.

        Merges into the pending desired config and joins the single in-flight
        flush for this vehicle rather than starting a new one, so that a
        batch of listeners scheduled at the same time produces one PATCH.
        """

        async with self.lock:
            self._config = merge(config, self._config)
            flight = self._flight
            if flight is None or flight.done():
                flight = asyncio.ensure_future(self._flush())
                self._flight = flight

        # Shielded: if this caller is cancelled or times out, it must not
        # cancel the shared flush that every other waiter is also awaiting.
        # The cancelled caller still sees CancelledError; the flush continues.
        await asyncio.shield(flight)

    async def _flush(self) -> None:
        """Coalesce the pending config into one PATCH and apply the result.

        On a deterministic upstream rejection (an error-shaped body), the
        batch is terminal: it is not replayed, but the desired config is
        left in place for the next explicit trigger to attempt again, except
        on ``streaming_allowance_exceeded``, which discards it.
        """

        await asyncio.sleep(1)

        async with self.lock:
            if not self._config:
                return

            data = await self._patch_with_bounded_retry(self._config)
            if data is None:
                return

            # Errors arrive wrapped ({"response": null, "error": ...}) but success
            # is flat ({"updated_vehicles": n}), so never look under "response".
            if error := data.get("error"):
                LOGGER.error(
                    "Error updating streaming config for %s: %s",
                    self.vin,
                    data.get("error_description") or error,
                )
                description = data.get("error_description")
                if error == "streaming_allowance_exceeded":
                    # The account is over its streaming allowance, so replaying
                    # this config on the next trigger would be refused again.
                    self._config.clear()
                self._notify_config_refused(str(error), description)
                return

            ignored = data.get("ignoredFields") or []
            if ignored:
                LOGGER.warning(
                    "Streaming fields not available for %s and were ignored: %s",
                    self.vin,
                    ", ".join(ignored),
                )

            LOGGER.info("Updated vehicle streaming config for %s", self.vin)
            if fields := self._config.get("fields"):
                # The API dropped the ignored ones, so they are not configured.
                # A requested default has no options; record it as an empty mapping.
                applied = {
                    field: value or {}
                    for field, value in fields.items()
                    if field not in ignored
                }
                LOGGER.debug("Configured streaming fields %s", ", ".join(applied))
                self.fields = {**self.fields, **applied}
            self._config.clear()

    def _notify_config_refused(self, error: str, description: str | None) -> None:
        """Tell each config-refused listener; one failing must not stop the rest."""
        for callback in list(self._config_refused_listeners.values()):
            try:
                callback(error, description)
            except Exception:
                LOGGER.exception(
                    "Config refused listener failed for %s", self.vin
                )

    def listen_config_refused(
        self, callback: Callable[[str, str | None], None]
    ) -> Callable[[], None]:
        """Call back with (error, description) when the server refuses a config.

        Fires for every error-shaped response to a config update, for example
        ``streaming_allowance_exceeded``; the caller filters on ``error``.
        Returns a function that removes the listener.
        """
        # Each registration has its own identity, so registering the same
        # callback twice gives two independent removers, and a repeated
        # remove() only ever removes its own registration.
        key = object()
        self._config_refused_listeners[key] = callback

        def remove() -> None:
            self._config_refused_listeners.pop(key, None)

        return remove

    async def _patch_with_bounded_retry(
        self, config: dict[str, Any]
    ) -> dict[str, Any] | None:
        """PATCH the config, allowing one retry for a transport-level failure.

        A response that the server actually answered (including an
        error-shaped body) is not a transport failure and is returned as-is
        for the caller to classify.
        """
        for attempt in (1, 2):
            try:
                return await self.patch_config(config)
            except (TimeoutError, aiohttp.ClientError) as error:
                LOGGER.error(
                    "Network error updating streaming config for %s (attempt %s/2): %s",
                    self.vin,
                    attempt,
                    error,
                )
                if attempt == 1:
                    await asyncio.sleep(1)
        return None

    async def patch_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """Modify the configuration for the vehicle."""
        headers = await self.stream.headers()
        resp = await self.stream._session.patch(
            f"https://api.teslemetry.com/api/config/{self.vin}",
            headers=headers,
            json=config,
            raise_for_status=False,
        )
        return cast(dict[str, Any], await resp.json())

    async def post_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """Overwrite the configuration for the vehicle."""
        headers = await self.stream.headers()
        resp = await self.stream._session.post(
            f"https://api.teslemetry.com/api/config/{self.vin}",
            headers=headers,
            json=config,
            raise_for_status=False,
        )
        return cast(dict[str, Any], await resp.json())

    async def add_field(self, field: Signal | str, interval: int | None = None) -> None:
        """Enable a streaming field, optionally at an interval in seconds.

        Nothing is sent if the field is already configured as asked.
        """
        if isinstance(field, Signal):
            field = field.value

        await self._ensure_populated()

        if field in self.fields and (
            interval is None or self.fields[field].get("interval_seconds") == interval
        ):
            LOGGER.debug(
                "Streaming field %s already enabled @ %ss",
                field,
                self.fields[field].get("interval_seconds"),
            )
            return

        value = {"interval_seconds": interval} if interval else None
        await self.update_config({"fields": {field: value}})

    def ingest(
        self,
        data: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """Ingest an externally sourced observation for this vehicle.

        A convenience for `TeslemetryStream.ingest` with this vehicle's VIN
        filled in; see it for the wire format, the metadata dict, and the
        dispatch rules.
        """
        return self.stream.ingest(
            data, vin=self.vin, metadata=metadata, created_at=created_at
        )

    def _enable_field(self, field: Signal) -> None:
        """Enable a field for streaming from a listener."""
        asyncio.create_task(self.add_field(field))

    # Add listeners for other streaming fields
    def listen_State(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """Listen for State polling."""
        return self.stream.async_add_listener(
            lambda x: callback(x[Key.STATE] == State.ONLINE),
            {Key.VIN: self.vin, Key.STATE: None},
        )

    def listen_VehicleData(
        self, callback: Callable[[dict[str, Any]], None]
    ) -> Callable[[], None]:
        """Listen for Vehicle Data polling."""
        return self.stream.async_add_listener(
            lambda x: callback(x[Key.VEHICLE_DATA]),
            {Key.VIN: self.vin, Key.VEHICLE_DATA: None},
        )

    def listen_Cellular(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """Listen for Cellular connectivity."""
        return self.stream.async_add_listener(
            lambda x: callback(x[Key.STATUS] == Status.CONNECTED),
            {Key.VIN: self.vin, Key.NETWORK_INTERFACE: NetworkInterface.CELLULAR},
        )

    def listen_Wifi(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """Listen for WiFi connectivity."""
        return self.stream.async_add_listener(
            lambda x: callback(x[Key.STATUS] == Status.CONNECTED),
            {Key.VIN: self.vin, Key.NETWORK_INTERFACE: NetworkInterface.WIFI},
        )

    def listen_Alerts(
        self, callback: Callable[[list[dict[str, Any]]], None]
    ) -> Callable[[], None]:
        """Listen for Alerts."""
        return self.stream.async_add_listener(
            lambda x: callback(x[Key.ALERTS]), {Key.VIN: self.vin, Key.ALERTS: None}
        )

    def listen_Errors(
        self, callback: Callable[[list[dict[str, Any]]], None]
    ) -> Callable[[], None]:
        """Listen for Errors."""
        return self.stream.async_add_listener(
            lambda x: callback(x[Key.ERRORS]), {Key.VIN: self.vin, Key.ERRORS: None}
        )

    @property
    def alerts(self) -> list[dict[str, Any]]:
        """The alerts in the vehicle's latest alerts batch, newest first.

        An alert without ``endedAt`` is active.
        """
        return [dict(alert) for alert in self._alerts.values()]

    def _on_alerts_event(self, event: dict[str, Any]) -> None:
        """Take an alerts batch as `alerts` and record its transitions.

        Each batch is the vehicle's window of recent alerts, newest first and
        ended ones included, and is resent unchanged (on every reconnect
        too), so only an alert not seen before or newly ended is a
        transition. Newness comes from batch position, not ``startedAt``,
        which the vehicle's clock can skew. The first batch only seeds:
        without anything seen yet, nothing in it can be told apart from
        history.
        """
        alerts = event.get(Key.ALERTS)
        if not isinstance(alerts, list):
            LOGGER.warning("Ignoring malformed alerts event for %s: %r", self.vin, alerts)
            return

        seeding = self._alert_event is None
        # Unseen alerts behind one already seen are older history, not starts.
        first_known = next(
            (i for i, alert in enumerate(alerts) if _alert_key(alert) in self._alerts),
            len(alerts),
        )
        batch: dict[tuple[str, str], dict[str, Any]] = {}
        changes: list[tuple[AlertChange, dict[str, Any]]] = []
        # Oldest first, so transitions are reported in the order they happened.
        for index in reversed(range(len(alerts))):
            alert = alerts[index]
            key = _alert_key(alert)
            known = self._alerts.get(key)
            if known is None:
                known = dict(alert)
                if not seeding and index < first_known:
                    changes.append(("started", known))
                    if "endedAt" in known:
                        changes.append(("ended", known))
            elif "endedAt" not in known and "endedAt" in alert:
                known = dict(alert)
                changes.append(("ended", known))
            # A copy of an ended alert without endedAt is stale and never
            # revives it.
            batch[key] = known

        self._alerts = dict(reversed(batch.items()))
        self._alert_event = event
        self._alert_changes = changes

    def listen_AlertChanges(
        self, callback: Callable[[AlertChange, dict[str, Any]], None]
    ) -> Callable[[], None]:
        """Call back with ("started" | "ended", alert) for each alert transition.

        The first alerts batch after the vehicle is created seeds `alerts`
        without calling back; a later batch, including the snapshot replayed
        on reconnect, calls back only for alerts that started or ended since.
        An alert that both started and ended between batches calls back twice.
        """

        def handle(event: dict[str, Any]) -> None:
            if event is self._alert_event:
                for change, alert in self._alert_changes:
                    callback(change, dict(alert))

        return self.stream.async_add_listener(handle, {Key.VIN: self.vin, Key.ALERTS: None})

    # Add listeners for each signal
    def listen_ACChargingEnergyIn(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for AC Charging Energy In."""
        self._enable_field(Signal.AC_CHARGING_ENERGY_IN)
        return self.stream.async_add_listener(
            make_float(Signal.AC_CHARGING_ENERGY_IN, callback),
            {"vin": self.vin, "data": {Signal.AC_CHARGING_ENERGY_IN: None}},
        )

    def listen_ACChargingPower(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for AC Charging Power."""
        self._enable_field(Signal.AC_CHARGING_POWER)
        return self.stream.async_add_listener(
            make_float(Signal.AC_CHARGING_POWER, callback),
            {"vin": self.vin, "data": {Signal.AC_CHARGING_POWER: None}},
        )

    def listen_AutoSeatClimateLeft(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Auto Seat Climate Left."""
        self._enable_field(Signal.AUTO_SEAT_CLIMATE_LEFT)
        return self.stream.async_add_listener(
            make_bool(Signal.AUTO_SEAT_CLIMATE_LEFT, callback),
            {"vin": self.vin, "data": {Signal.AUTO_SEAT_CLIMATE_LEFT: None}},
        )

    def listen_AutoSeatClimateRight(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Auto Seat Climate Right."""
        self._enable_field(Signal.AUTO_SEAT_CLIMATE_RIGHT)
        return self.stream.async_add_listener(
            make_bool(Signal.AUTO_SEAT_CLIMATE_RIGHT, callback),
            {"vin": self.vin, "data": {Signal.AUTO_SEAT_CLIMATE_RIGHT: None}},
        )

    def listen_AutomaticBlindSpotCamera(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Automatic Blind Spot Camera."""
        self._enable_field(Signal.AUTOMATIC_BLIND_SPOT_CAMERA)
        return self.stream.async_add_listener(
            make_bool(Signal.AUTOMATIC_BLIND_SPOT_CAMERA, callback),
            {"vin": self.vin, "data": {Signal.AUTOMATIC_BLIND_SPOT_CAMERA: None}},
        )

    def listen_AutomaticEmergencyBrakingOff(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Automatic Emergency Braking Off."""
        self._enable_field(Signal.AUTOMATIC_EMERGENCY_BRAKING_OFF)
        return self.stream.async_add_listener(
            make_bool(Signal.AUTOMATIC_EMERGENCY_BRAKING_OFF, callback),
            {"vin": self.vin, "data": {Signal.AUTOMATIC_EMERGENCY_BRAKING_OFF: None}},
        )

    def listen_BMSState(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for BMS State."""
        self._enable_field(Signal.BMS_STATE)
        return self.stream.async_add_listener(
            lambda x: callback(BMSState.get(x["data"][Signal.BMS_STATE])),
            {"vin": self.vin, "data": {Signal.BMS_STATE: None}},
        )

    def listen_BatteryHeaterOn(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Battery Heater On."""
        self._enable_field(Signal.BATTERY_HEATER_ON)
        return self.stream.async_add_listener(
            make_bool(Signal.BATTERY_HEATER_ON, callback),  # Unsure about this
            {"vin": self.vin, "data": {Signal.BATTERY_HEATER_ON: None}},
        )

    def listen_BatteryLevel(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Battery Level."""
        self._enable_field(Signal.BATTERY_LEVEL)
        return self.stream.async_add_listener(
            make_float(Signal.BATTERY_LEVEL, callback),
            {"vin": self.vin, "data": {Signal.BATTERY_LEVEL: None}},
        )

    def listen_BlindSpotCollisionWarningChime(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Blind Spot Collision Warning Chime."""
        self._enable_field(Signal.BLIND_SPOT_COLLISION_WARNING_CHIME)
        return self.stream.async_add_listener(
            make_bool(Signal.BLIND_SPOT_COLLISION_WARNING_CHIME, callback),
            {
                "vin": self.vin,
                "data": {Signal.BLIND_SPOT_COLLISION_WARNING_CHIME: None},
            },
        )

    def listen_BmsFullchargecomplete(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for BMS Full Charge Complete."""
        self._enable_field(Signal.BMS_FULL_CHARGE_COMPLETE)
        return self.stream.async_add_listener(
            make_bool(Signal.BMS_FULL_CHARGE_COMPLETE, callback),
            {"vin": self.vin, "data": {Signal.BMS_FULL_CHARGE_COMPLETE: None}},
        )

    def listen_BrakePedal(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Brake Pedal."""
        self._enable_field(Signal.BRAKE_PEDAL)
        return self.stream.async_add_listener(
            make_bool(Signal.BRAKE_PEDAL, callback),
            {"vin": self.vin, "data": {Signal.BRAKE_PEDAL: None}},
        )

    def listen_BrakePedalPos(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Brake Pedal Position."""
        self._enable_field(Signal.BRAKE_PEDAL_POS)
        return self.stream.async_add_listener(
            make_float(Signal.BRAKE_PEDAL_POS, callback),
            {"vin": self.vin, "data": {Signal.BRAKE_PEDAL_POS: None}},
        )

    def listen_BrickVoltageMax(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Brick Voltage Maximum."""
        self._enable_field(Signal.BRICK_VOLTAGE_MAX)
        return self.stream.async_add_listener(
            make_float(Signal.BRICK_VOLTAGE_MAX, callback),
            {"vin": self.vin, "data": {Signal.BRICK_VOLTAGE_MAX: None}},
        )

    def listen_BrickVoltageMin(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Brick Voltage Minimum."""
        self._enable_field(Signal.BRICK_VOLTAGE_MIN)
        return self.stream.async_add_listener(
            make_float(Signal.BRICK_VOLTAGE_MIN, callback),
            {"vin": self.vin, "data": {Signal.BRICK_VOLTAGE_MIN: None}},
        )

    def listen_CabinOverheatProtectionMode(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Cabin Overheat Protection Mode."""
        self._enable_field(Signal.CABIN_OVERHEAT_PROTECTION_MODE)
        return self.stream.async_add_listener(
            lambda x: callback(
                CabinOverheatProtectionModeState.get(
                    x["data"][Signal.CABIN_OVERHEAT_PROTECTION_MODE]
                )
            ),
            {"vin": self.vin, "data": {Signal.CABIN_OVERHEAT_PROTECTION_MODE: None}},
        )

    def listen_CabinOverheatProtectionTemperatureLimit(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Cabin Overheat Protection Temperature Limit."""
        self._enable_field(Signal.CABIN_OVERHEAT_PROTECTION_TEMPERATURE_LIMIT)
        return self.stream.async_add_listener(
            lambda x: callback(
                ClimateOverheatProtectionTempLimit.get(
                    x["data"][Signal.CABIN_OVERHEAT_PROTECTION_TEMPERATURE_LIMIT]
                )
            ),
            {
                "vin": self.vin,
                "data": {Signal.CABIN_OVERHEAT_PROTECTION_TEMPERATURE_LIMIT: None},
            },
        )

    def listen_CarType(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Car Type."""
        self._enable_field(Signal.CAR_TYPE)
        return self.stream.async_add_listener(
            lambda x: callback(CarType.get(x["data"][Signal.CAR_TYPE])),
            {"vin": self.vin, "data": {Signal.CAR_TYPE: None}},
        )

    def listen_CenterDisplay(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Center Display."""
        self._enable_field(Signal.CENTER_DISPLAY)
        return self.stream.async_add_listener(
            lambda x: callback(DisplayState.get(x["data"][Signal.CENTER_DISPLAY])),
            {"vin": self.vin, "data": {Signal.CENTER_DISPLAY: None}},
        )

    def listen_ChargeAmps(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Amps."""
        self._enable_field(Signal.CHARGE_AMPS)
        return self.stream.async_add_listener(
            make_float(Signal.CHARGE_AMPS, callback),
            {"vin": self.vin, "data": {Signal.CHARGE_AMPS: None}},
        )

    def listen_ChargeCurrentRequest(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Current Request."""
        self._enable_field(Signal.CHARGE_CURRENT_REQUEST)
        return self.stream.async_add_listener(
            make_int(Signal.CHARGE_CURRENT_REQUEST, callback),
            {"vin": self.vin, "data": {Signal.CHARGE_CURRENT_REQUEST: None}},
        )

    def listen_ChargeCurrentRequestMax(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Current Request Max."""
        self._enable_field(Signal.CHARGE_CURRENT_REQUEST_MAX)
        return self.stream.async_add_listener(
            make_int(Signal.CHARGE_CURRENT_REQUEST_MAX, callback),
            {"vin": self.vin, "data": {Signal.CHARGE_CURRENT_REQUEST_MAX: None}},
        )

    def listen_ChargeEnableRequest(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Enable Request."""
        self._enable_field(Signal.CHARGE_ENABLE_REQUEST)
        return self.stream.async_add_listener(
            make_bool(Signal.CHARGE_ENABLE_REQUEST, callback),
            {"vin": self.vin, "data": {Signal.CHARGE_ENABLE_REQUEST: None}},
        )

    def listen_ChargeLimitSoc(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Limit State of Charge."""
        self._enable_field(Signal.CHARGE_LIMIT_SOC)
        return self.stream.async_add_listener(
            make_int(Signal.CHARGE_LIMIT_SOC, callback),
            {"vin": self.vin, "data": {Signal.CHARGE_LIMIT_SOC: None}},
        )

    def listen_ChargePort(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Port."""
        self._enable_field(Signal.CHARGE_PORT)
        return self.stream.async_add_listener(
            lambda x: callback(ChargePort.get(x["data"][Signal.CHARGE_PORT])),
            {"vin": self.vin, "data": {Signal.CHARGE_PORT: None}},
        )

    def listen_ChargePortColdWeatherMode(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Port Cold Weather Mode."""
        self._enable_field(Signal.CHARGE_PORT_COLD_WEATHER_MODE)
        return self.stream.async_add_listener(
            make_bool(Signal.CHARGE_PORT_COLD_WEATHER_MODE, callback),
            {"vin": self.vin, "data": {Signal.CHARGE_PORT_COLD_WEATHER_MODE: None}},
        )

    def listen_ChargePortDoorOpen(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Port Door Open."""
        self._enable_field(Signal.CHARGE_PORT_DOOR_OPEN)
        return self.stream.async_add_listener(
            make_bool(Signal.CHARGE_PORT_DOOR_OPEN, callback),
            {"vin": self.vin, "data": {Signal.CHARGE_PORT_DOOR_OPEN: None}},
        )

    def listen_ChargePortLatch(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Port Latch."""
        self._enable_field(Signal.CHARGE_PORT_LATCH)
        return self.stream.async_add_listener(
            lambda x: callback(
                ChargePortLatch.get(x["data"][Signal.CHARGE_PORT_LATCH])
            ),
            {"vin": self.vin, "data": {Signal.CHARGE_PORT_LATCH: None}},
        )

    def listen_ChargerVoltage(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Charger Voltage."""
        self._enable_field(Signal.CHARGER_VOLTAGE)
        return self.stream.async_add_listener(
            make_float(Signal.CHARGER_VOLTAGE, callback),
            {"vin": self.vin, "data": {Signal.CHARGER_VOLTAGE: None}},
        )

    def listen_ChargeState(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge State."""
        self._enable_field(Signal.CHARGE_STATE)
        return self.stream.async_add_listener(
            lambda x: callback(ChargeState.get(x["data"][Signal.CHARGE_STATE])),
            {"vin": self.vin, "data": {Signal.CHARGE_STATE: None}},
        )

    def listen_ChargerPhases(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Charger Phases."""
        self._enable_field(Signal.CHARGER_PHASES)
        return self.stream.async_add_listener(
            make_int(Signal.CHARGER_PHASES, callback),
            {"vin": self.vin, "data": {Signal.CHARGER_PHASES: None}},
        )

    def listen_ChargingCableType(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Charging Cable Type."""
        self._enable_field(Signal.CHARGING_CABLE_TYPE)
        return self.stream.async_add_listener(
            lambda x: callback(CableType.get(x["data"][Signal.CHARGING_CABLE_TYPE])),
            {"vin": self.vin, "data": {Signal.CHARGING_CABLE_TYPE: None}},
        )

    def listen_ClimateKeeperMode(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Climate Keeper Mode."""
        self._enable_field(Signal.CLIMATE_KEEPER_MODE)
        return self.stream.async_add_listener(
            lambda x: callback(
                ClimateKeeperModeState.get(x["data"][Signal.CLIMATE_KEEPER_MODE])
            ),
            {"vin": self.vin, "data": {Signal.CLIMATE_KEEPER_MODE: None}},
        )

    def listen_ClimateSeatCoolingFrontLeft(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Climate Seat Cooling Front Left."""
        self._enable_field(Signal.CLIMATE_SEAT_COOLING_FRONT_LEFT)
        return self.stream.async_add_listener(
            make_int(Signal.CLIMATE_SEAT_COOLING_FRONT_LEFT, callback),
            {"vin": self.vin, "data": {Signal.CLIMATE_SEAT_COOLING_FRONT_LEFT: None}},
        )

    def listen_ClimateSeatCoolingFrontRight(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Climate Seat Cooling Front Right."""
        self._enable_field(Signal.CLIMATE_SEAT_COOLING_FRONT_RIGHT)
        return self.stream.async_add_listener(
            make_int(Signal.CLIMATE_SEAT_COOLING_FRONT_RIGHT, callback),
            {"vin": self.vin, "data": {Signal.CLIMATE_SEAT_COOLING_FRONT_RIGHT: None}},
        )

    def listen_CruiseFollowDistance(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Cruise Follow Distance."""
        self._enable_field(Signal.CRUISE_FOLLOW_DISTANCE)
        return self.stream.async_add_listener(
            lambda x: callback(
                FollowDistance.get(x["data"][Signal.CRUISE_FOLLOW_DISTANCE])
            ),
            {"vin": self.vin, "data": {Signal.CRUISE_FOLLOW_DISTANCE: None}},
        )

    def listen_CruiseSetSpeed(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Cruise Set Speed."""
        self._enable_field(Signal.CRUISE_SET_SPEED)
        # fields.json declares this "real" (float), but real-world streamed
        # values are always whole numbers, so we deliver it as int.
        return self.stream.async_add_listener(
            make_int(Signal.CRUISE_SET_SPEED, callback),
            {"vin": self.vin, "data": {Signal.CRUISE_SET_SPEED: None}},
        )

    def listen_CurrentLimitMph(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Current Limit MPH."""
        self._enable_field(Signal.CURRENT_LIMIT_MPH)
        return self.stream.async_add_listener(
            make_float(Signal.CURRENT_LIMIT_MPH, callback),
            {"vin": self.vin, "data": {Signal.CURRENT_LIMIT_MPH: None}},
        )

    def listen_DCChargingEnergyIn(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for DC Charging Energy In."""
        self._enable_field(Signal.DC_CHARGING_ENERGY_IN)
        return self.stream.async_add_listener(
            make_float(Signal.DC_CHARGING_ENERGY_IN, callback),
            {"vin": self.vin, "data": {Signal.DC_CHARGING_ENERGY_IN: None}},
        )

    def listen_DCChargingPower(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for DC Charging Power."""
        self._enable_field(Signal.DC_CHARGING_POWER)
        return self.stream.async_add_listener(
            make_float(Signal.DC_CHARGING_POWER, callback),
            {"vin": self.vin, "data": {Signal.DC_CHARGING_POWER: None}},
        )

    def listen_DCDCEnable(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for DCDC Enable."""
        self._enable_field(Signal.DCDC_ENABLE)
        return self.stream.async_add_listener(
            make_bool(Signal.DCDC_ENABLE, callback),
            {"vin": self.vin, "data": {Signal.DCDC_ENABLE: None}},
        )

    def listen_DefrostForPreconditioning(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Defrost For Preconditioning."""
        self._enable_field(Signal.DEFROST_FOR_PRECONDITIONING)
        return self.stream.async_add_listener(
            make_bool(Signal.DEFROST_FOR_PRECONDITIONING, callback),
            {"vin": self.vin, "data": {Signal.DEFROST_FOR_PRECONDITIONING: None}},
        )

    def listen_DefrostMode(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Defrost Mode."""
        self._enable_field(Signal.DEFROST_MODE)
        return self.stream.async_add_listener(
            lambda x: callback(DefrostModeState.get(x["data"][Signal.DEFROST_MODE])),
            {"vin": self.vin, "data": {Signal.DEFROST_MODE: None}},
        )

    def listen_DestinationLocation(
        self, callback: Callable[[TeslaLocation | None], None]
    ) -> Callable[[], None]:
        """Listen for Destination Location."""
        self._enable_field(Signal.DESTINATION_LOCATION)
        return self.stream.async_add_listener(
            make_location(Signal.DESTINATION_LOCATION, callback),
            {"vin": self.vin, "data": {Signal.DESTINATION_LOCATION: None}},
        )

    def listen_DestinationName(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Destination Name."""
        self._enable_field(Signal.DESTINATION_NAME)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.DESTINATION_NAME]),
            {"vin": self.vin, "data": {Signal.DESTINATION_NAME: None}},
        )

    def listen_DetailedChargeState(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Detailed Charge State."""
        self._enable_field(Signal.DETAILED_CHARGE_STATE)
        return self.stream.async_add_listener(
            lambda x: callback(
                DetailedChargeState.get(x["data"][Signal.DETAILED_CHARGE_STATE])
            ),
            {"vin": self.vin, "data": {Signal.DETAILED_CHARGE_STATE: None}},
        )

    def listen_DiAxleSpeedF(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Axle Speed Front."""
        self._enable_field(Signal.DI_AXLE_SPEED_F)
        return self.stream.async_add_listener(
            make_float(Signal.DI_AXLE_SPEED_F, callback),
            {"vin": self.vin, "data": {Signal.DI_AXLE_SPEED_F: None}},
        )

    def listen_DiAxleSpeedR(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Axle Speed Rear."""
        self._enable_field(Signal.DI_AXLE_SPEED_R)
        return self.stream.async_add_listener(
            make_float(Signal.DI_AXLE_SPEED_R, callback),
            {"vin": self.vin, "data": {Signal.DI_AXLE_SPEED_R: None}},
        )

    def listen_DiAxleSpeedREL(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Axle Speed Rear Left."""
        self._enable_field(Signal.DI_AXLE_SPEED_REL)
        return self.stream.async_add_listener(
            make_float(Signal.DI_AXLE_SPEED_REL, callback),
            {"vin": self.vin, "data": {Signal.DI_AXLE_SPEED_REL: None}},
        )

    def listen_DiAxleSpeedRER(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Axle Speed Rear Right."""
        self._enable_field(Signal.DI_AXLE_SPEED_RER)
        return self.stream.async_add_listener(
            make_float(Signal.DI_AXLE_SPEED_RER, callback),
            {"vin": self.vin, "data": {Signal.DI_AXLE_SPEED_RER: None}},
        )

    def listen_DiHeatsinkTF(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Heatsink Temperature Front."""
        self._enable_field(Signal.DI_HEATSINK_TF)
        return self.stream.async_add_listener(
            make_float(Signal.DI_HEATSINK_TF, callback),
            {"vin": self.vin, "data": {Signal.DI_HEATSINK_TF: None}},
        )

    def listen_DiHeatsinkTR(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Heatsink Temperature Rear."""
        self._enable_field(Signal.DI_HEATSINK_TR)
        return self.stream.async_add_listener(
            make_float(Signal.DI_HEATSINK_TR, callback),
            {"vin": self.vin, "data": {Signal.DI_HEATSINK_TR: None}},
        )

    def listen_DiHeatsinkTREL(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Heatsink Temperature Rear Left."""
        self._enable_field(Signal.DI_HEATSINK_TREL)
        return self.stream.async_add_listener(
            make_float(Signal.DI_HEATSINK_TREL, callback),
            {"vin": self.vin, "data": {Signal.DI_HEATSINK_TREL: None}},
        )

    def listen_DiHeatsinkTRER(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Heatsink Temperature Rear Right."""
        self._enable_field(Signal.DI_HEATSINK_TRER)
        return self.stream.async_add_listener(
            make_float(Signal.DI_HEATSINK_TRER, callback),
            {"vin": self.vin, "data": {Signal.DI_HEATSINK_TRER: None}},
        )

    def listen_DiInverterTF(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Temperature Front."""
        self._enable_field(Signal.DI_INVERTER_TF)
        return self.stream.async_add_listener(
            make_float(Signal.DI_INVERTER_TF, callback),
            {"vin": self.vin, "data": {Signal.DI_INVERTER_TF: None}},
        )

    def listen_DiInverterTR(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Temperature Rear."""
        self._enable_field(Signal.DI_INVERTER_TR)
        return self.stream.async_add_listener(
            make_float(Signal.DI_INVERTER_TR, callback),
            {"vin": self.vin, "data": {Signal.DI_INVERTER_TR: None}},
        )

    def listen_DiInverterTREL(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Temperature Rear Left."""
        self._enable_field(Signal.DI_INVERTER_TREL)
        return self.stream.async_add_listener(
            make_float(Signal.DI_INVERTER_TREL, callback),
            {"vin": self.vin, "data": {Signal.DI_INVERTER_TREL: None}},
        )

    def listen_DiInverterTRER(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Temperature Rear Right."""
        self._enable_field(Signal.DI_INVERTER_TRER)
        return self.stream.async_add_listener(
            make_float(Signal.DI_INVERTER_TRER, callback),
            {"vin": self.vin, "data": {Signal.DI_INVERTER_TRER: None}},
        )

    def listen_DiMotorCurrentF(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Motor Current Front."""
        self._enable_field(Signal.DI_MOTOR_CURRENT_F)
        return self.stream.async_add_listener(
            make_float(Signal.DI_MOTOR_CURRENT_F, callback),
            {"vin": self.vin, "data": {Signal.DI_MOTOR_CURRENT_F: None}},
        )

    def listen_DiMotorCurrentR(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Motor Current Rear."""
        self._enable_field(Signal.DI_MOTOR_CURRENT_R)
        return self.stream.async_add_listener(
            make_float(Signal.DI_MOTOR_CURRENT_R, callback),
            {"vin": self.vin, "data": {Signal.DI_MOTOR_CURRENT_R: None}},
        )

    def listen_DiMotorCurrentREL(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Motor Current Rear Left."""
        self._enable_field(Signal.DI_MOTOR_CURRENT_REL)
        return self.stream.async_add_listener(
            make_float(Signal.DI_MOTOR_CURRENT_REL, callback),
            {"vin": self.vin, "data": {Signal.DI_MOTOR_CURRENT_REL: None}},
        )

    def listen_DiMotorCurrentRER(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Motor Current Rear Right."""
        self._enable_field(Signal.DI_MOTOR_CURRENT_RER)
        return self.stream.async_add_listener(
            make_float(Signal.DI_MOTOR_CURRENT_RER, callback),
            {"vin": self.vin, "data": {Signal.DI_MOTOR_CURRENT_RER: None}},
        )

    def listen_DiSlaveTorqueCmd(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Slave Torque Command."""
        self._enable_field(Signal.DI_SLAVE_TORQUE_CMD)
        return self.stream.async_add_listener(
            make_float(Signal.DI_SLAVE_TORQUE_CMD, callback),
            {"vin": self.vin, "data": {Signal.DI_SLAVE_TORQUE_CMD: None}},
        )

    def listen_DiStateF(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter State Front."""
        self._enable_field(Signal.DI_STATE_F)
        return self.stream.async_add_listener(
            lambda x: callback(DriveInverterState.get(x["data"][Signal.DI_STATE_F])),
            {"vin": self.vin, "data": {Signal.DI_STATE_F: None}},
        )

    def listen_DiStateR(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter State Rear."""
        self._enable_field(Signal.DI_STATE_R)
        return self.stream.async_add_listener(
            lambda x: callback(DriveInverterState.get(x["data"][Signal.DI_STATE_R])),
            {"vin": self.vin, "data": {Signal.DI_STATE_R: None}},
        )

    def listen_DiStateREL(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter State Rear Left."""
        self._enable_field(Signal.DI_STATE_REL)
        return self.stream.async_add_listener(
            lambda x: callback(DriveInverterState.get(x["data"][Signal.DI_STATE_REL])),
            {"vin": self.vin, "data": {Signal.DI_STATE_REL: None}},
        )

    def listen_DiStateRER(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter State Rear Right."""
        self._enable_field(Signal.DI_STATE_RER)
        return self.stream.async_add_listener(
            lambda x: callback(DriveInverterState.get(x["data"][Signal.DI_STATE_RER])),
            {"vin": self.vin, "data": {Signal.DI_STATE_RER: None}},
        )

    def listen_DiStatorTempF(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Stator Temperature Front."""
        self._enable_field(Signal.DI_STATOR_TEMP_F)
        return self.stream.async_add_listener(
            make_float(Signal.DI_STATOR_TEMP_F, callback),
            {"vin": self.vin, "data": {Signal.DI_STATOR_TEMP_F: None}},
        )

    def listen_DiStatorTempR(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Stator Temperature Rear."""
        self._enable_field(Signal.DI_STATOR_TEMP_R)
        return self.stream.async_add_listener(
            make_float(Signal.DI_STATOR_TEMP_R, callback),
            {"vin": self.vin, "data": {Signal.DI_STATOR_TEMP_R: None}},
        )

    def listen_DiStatorTempREL(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Stator Temperature Rear Left."""
        self._enable_field(Signal.DI_STATOR_TEMP_REL)
        return self.stream.async_add_listener(
            make_float(Signal.DI_STATOR_TEMP_REL, callback),
            {"vin": self.vin, "data": {Signal.DI_STATOR_TEMP_REL: None}},
        )

    def listen_DiStatorTempRER(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Stator Temperature Rear Right."""
        self._enable_field(Signal.DI_STATOR_TEMP_RER)
        return self.stream.async_add_listener(
            make_float(Signal.DI_STATOR_TEMP_RER, callback),
            {"vin": self.vin, "data": {Signal.DI_STATOR_TEMP_RER: None}},
        )

    def listen_DiTorqueActualF(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Torque Actual Front."""
        self._enable_field(Signal.DI_TORQUE_ACTUAL_F)
        return self.stream.async_add_listener(
            make_float(Signal.DI_TORQUE_ACTUAL_F, callback),
            {"vin": self.vin, "data": {Signal.DI_TORQUE_ACTUAL_F: None}},
        )

    def listen_DiTorqueActualR(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Torque Actual Rear."""
        self._enable_field(Signal.DI_TORQUE_ACTUAL_R)
        return self.stream.async_add_listener(
            make_float(Signal.DI_TORQUE_ACTUAL_R, callback),
            {"vin": self.vin, "data": {Signal.DI_TORQUE_ACTUAL_R: None}},
        )

    def listen_DiTorqueActualREL(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Torque Actual Rear Left."""
        self._enable_field(Signal.DI_TORQUE_ACTUAL_REL)
        return self.stream.async_add_listener(
            make_float(Signal.DI_TORQUE_ACTUAL_REL, callback),
            {"vin": self.vin, "data": {Signal.DI_TORQUE_ACTUAL_REL: None}},
        )

    def listen_DiTorqueActualRER(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Torque Actual Rear Right."""
        self._enable_field(Signal.DI_TORQUE_ACTUAL_RER)
        return self.stream.async_add_listener(
            make_float(Signal.DI_TORQUE_ACTUAL_RER, callback),
            {"vin": self.vin, "data": {Signal.DI_TORQUE_ACTUAL_RER: None}},
        )

    def listen_DiTorquemotor(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Torque Motor."""
        self._enable_field(Signal.DI_TORQUEMOTOR)
        # fields.json declares this "real" (float), but real-world streamed
        # values are always whole numbers, so we deliver it as int.
        return self.stream.async_add_listener(
            make_int(Signal.DI_TORQUEMOTOR, callback),
            {"vin": self.vin, "data": {Signal.DI_TORQUEMOTOR: None}},
        )

    def listen_DiVBatF(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Battery Voltage Front."""
        self._enable_field(Signal.DI_V_BAT_F)
        return self.stream.async_add_listener(
            make_float(Signal.DI_V_BAT_F, callback),
            {"vin": self.vin, "data": {Signal.DI_V_BAT_F: None}},
        )

    def listen_DiVBatR(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Battery Voltage Rear."""
        self._enable_field(Signal.DI_V_BAT_R)
        return self.stream.async_add_listener(
            make_float(Signal.DI_V_BAT_R, callback),
            {"vin": self.vin, "data": {Signal.DI_V_BAT_R: None}},
        )

    def listen_DiVBatREL(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Battery Voltage Rear Left."""
        self._enable_field(Signal.DI_V_BAT_REL)
        return self.stream.async_add_listener(
            make_float(Signal.DI_V_BAT_REL, callback),
            {"vin": self.vin, "data": {Signal.DI_V_BAT_REL: None}},
        )

    def listen_DiVBatRER(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Inverter Battery Voltage Rear Right."""
        self._enable_field(Signal.DI_V_BAT_RER)
        return self.stream.async_add_listener(
            make_float(Signal.DI_V_BAT_RER, callback),
            {"vin": self.vin, "data": {Signal.DI_V_BAT_RER: None}},
        )

    def listen_DoorState(
        self, callback: Callable[[dict[str, Any] | None], None]
    ) -> Callable[[], None]:
        """Listen for Door State."""
        self._enable_field(Signal.DOOR_STATE)
        return self.stream.async_add_listener(
            make_dict(Signal.DOOR_STATE, callback),
            {"vin": self.vin, "data": {Signal.DOOR_STATE: None}},
        )

    def listen_FrontDriverDoor(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Front Driver Door State."""
        self._enable_field(Signal.DOOR_STATE)
        return self.stream.async_add_listener(
            make_door("DriverFront", callback),
            {"vin": self.vin, "data": {Signal.DOOR_STATE: None}},
        )

    def listen_RearDriverDoor(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Rear Driver Door State."""
        self._enable_field(Signal.DOOR_STATE)
        return self.stream.async_add_listener(
            make_door("DriverRear", callback),
            {"vin": self.vin, "data": {Signal.DOOR_STATE: None}},
        )

    def listen_FrontPassengerDoor(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Front Passenger Door State."""
        self._enable_field(Signal.DOOR_STATE)
        return self.stream.async_add_listener(
            make_door("PassengerFront", callback),
            {"vin": self.vin, "data": {Signal.DOOR_STATE: None}},
        )

    def listen_RearPassengerDoor(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Rear Passenger Door State."""
        self._enable_field(Signal.DOOR_STATE)
        return self.stream.async_add_listener(
            make_door("PassengerRear", callback),
            {"vin": self.vin, "data": {Signal.DOOR_STATE: None}},
        )

    def listen_TrunkFront(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Front Trunk Door State."""
        self._enable_field(Signal.DOOR_STATE)
        return self.stream.async_add_listener(
            make_door("TrunkFront", callback),
            {"vin": self.vin, "data": {Signal.DOOR_STATE: None}},
        )

    def listen_TrunkRear(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Rear Trunk Door State."""
        self._enable_field(Signal.DOOR_STATE)
        return self.stream.async_add_listener(
            make_door("TrunkRear", callback),
            {"vin": self.vin, "data": {Signal.DOOR_STATE: None}},
        )

    def listen_DriveRail(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Drive Rail."""
        self._enable_field(Signal.DRIVE_RAIL)
        return self.stream.async_add_listener(
            make_bool(Signal.DRIVE_RAIL, callback),
            {"vin": self.vin, "data": {Signal.DRIVE_RAIL: None}},
        )

    def listen_DriverSeatBelt(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Driver Seat Belt.

        True only when the driver seat is occupied and its belt is undone -
        this is the safety-warning condition, not raw belt state.
        """
        self._enable_field(Signal.DRIVER_SEAT_BELT)
        return self.stream.async_add_listener(
            make_bool(Signal.DRIVER_SEAT_BELT, callback),
            {"vin": self.vin, "data": {Signal.DRIVER_SEAT_BELT: None}},
        )

    def listen_DriverSeatOccupied(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Driver Seat Occupied."""
        self._enable_field(Signal.DRIVER_SEAT_OCCUPIED)
        return self.stream.async_add_listener(
            make_bool(Signal.DRIVER_SEAT_OCCUPIED, callback),
            {"vin": self.vin, "data": {Signal.DRIVER_SEAT_OCCUPIED: None}},
        )

    def listen_EfficiencyPackage(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Efficiency Package."""
        self._enable_field(Signal.EFFICIENCY_PACKAGE)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.EFFICIENCY_PACKAGE]),
            {"vin": self.vin, "data": {Signal.EFFICIENCY_PACKAGE: None}},
        )

    def listen_EmergencyLaneDepartureAvoidance(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Emergency Lane Departure Avoidance."""
        self._enable_field(Signal.EMERGENCY_LANE_DEPARTURE_AVOIDANCE)
        return self.stream.async_add_listener(
            make_bool(Signal.EMERGENCY_LANE_DEPARTURE_AVOIDANCE, callback),
            {
                "vin": self.vin,
                "data": {Signal.EMERGENCY_LANE_DEPARTURE_AVOIDANCE: None},
            },
        )

    def listen_EnergyRemaining(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Energy Remaining."""
        self._enable_field(Signal.ENERGY_REMAINING)
        return self.stream.async_add_listener(
            make_float(Signal.ENERGY_REMAINING, callback),
            {"vin": self.vin, "data": {Signal.ENERGY_REMAINING: None}},
        )

    def listen_EstBatteryRange(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Estimated Battery Range."""
        self._enable_field(Signal.EST_BATTERY_RANGE)
        return self.stream.async_add_listener(
            make_float(Signal.EST_BATTERY_RANGE, callback),
            {"vin": self.vin, "data": {Signal.EST_BATTERY_RANGE: None}},
        )

    def listen_EstimatedHoursToChargeTermination(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Estimated Hours to Charge Termination."""
        self._enable_field(Signal.ESTIMATED_HOURS_TO_CHARGE_TERMINATION)
        return self.stream.async_add_listener(
            make_float(Signal.ESTIMATED_HOURS_TO_CHARGE_TERMINATION, callback),
            {
                "vin": self.vin,
                "data": {Signal.ESTIMATED_HOURS_TO_CHARGE_TERMINATION: None},
            },
        )

    def listen_EuropeVehicle(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Europe Vehicle."""
        self._enable_field(Signal.EUROPE_VEHICLE)
        return self.stream.async_add_listener(
            make_bool(Signal.EUROPE_VEHICLE, callback),
            {"vin": self.vin, "data": {Signal.EUROPE_VEHICLE: None}},
        )

    def listen_ExpectedEnergyPercentAtTripArrival(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Expected Energy Percent at Trip Arrival."""
        self._enable_field(Signal.EXPECTED_ENERGY_PERCENT_AT_TRIP_ARRIVAL)
        # fields.json declares this "real" (float), but real-world streamed
        # values are always whole numbers, so we deliver it as int.
        return self.stream.async_add_listener(
            make_int(Signal.EXPECTED_ENERGY_PERCENT_AT_TRIP_ARRIVAL, callback),
            {
                "vin": self.vin,
                "data": {Signal.EXPECTED_ENERGY_PERCENT_AT_TRIP_ARRIVAL: None},
            },
        )

    def listen_ExteriorColor(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Exterior Color."""
        self._enable_field(Signal.EXTERIOR_COLOR)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.EXTERIOR_COLOR]),
            {"vin": self.vin, "data": {Signal.EXTERIOR_COLOR: None}},
        )

    def listen_FastChargerPresent(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Fast Charger Present."""
        self._enable_field(Signal.FAST_CHARGER_PRESENT)
        return self.stream.async_add_listener(
            make_bool(Signal.FAST_CHARGER_PRESENT, callback),
            {"vin": self.vin, "data": {Signal.FAST_CHARGER_PRESENT: None}},
        )

    def listen_FastChargerType(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Fast Charger Type."""
        self._enable_field(Signal.FAST_CHARGER_TYPE)
        return self.stream.async_add_listener(
            lambda x: callback(FastCharger.get(x["data"][Signal.FAST_CHARGER_TYPE])),
            {"vin": self.vin, "data": {Signal.FAST_CHARGER_TYPE: None}},
        )

    def listen_FrontDriverWindow(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Front Driver Window State."""
        self._enable_field(Signal.FD_WINDOW)
        return self.stream.async_add_listener(
            lambda x: callback(WindowState.get(x["data"][Signal.FD_WINDOW])),
            {"vin": self.vin, "data": {Signal.FD_WINDOW: None}},
        )

    def listen_ForwardCollisionWarning(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Forward Collision Warning."""
        self._enable_field(Signal.FORWARD_COLLISION_WARNING)
        return self.stream.async_add_listener(
            lambda x: callback(
                ForwardCollisionSensitivity.get(
                    x["data"][Signal.FORWARD_COLLISION_WARNING]
                )
            ),
            {"vin": self.vin, "data": {Signal.FORWARD_COLLISION_WARNING: None}},
        )

    def listen_FrontPassengerWindow(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Front Passenger Window State."""
        self._enable_field(Signal.FP_WINDOW)
        return self.stream.async_add_listener(
            lambda x: callback(WindowState.get(x["data"][Signal.FP_WINDOW])),
            {"vin": self.vin, "data": {Signal.FP_WINDOW: None}},
        )

    def listen_Gear(self, callback: Callable[[str | None], None]) -> Callable[[], None]:
        """Listen for Gear State."""
        self._enable_field(Signal.GEAR)
        return self.stream.async_add_listener(
            lambda x: callback(ShiftState.get(x["data"][Signal.GEAR])),
            {"vin": self.vin, "data": {Signal.GEAR: None}},
        )

    def listen_GpsHeading(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for GPS Heading."""
        self._enable_field(Signal.GPS_HEADING)
        return self.stream.async_add_listener(
            make_float(Signal.GPS_HEADING, callback),
            {"vin": self.vin, "data": {Signal.GPS_HEADING: None}},
        )

    def listen_GpsState(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for GPS State."""
        self._enable_field(Signal.GPS_STATE)
        return self.stream.async_add_listener(
            make_bool(Signal.GPS_STATE, callback),
            {"vin": self.vin, "data": {Signal.GPS_STATE: None}},
        )

    def listen_GuestModeEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Guest Mode Enabled."""
        self._enable_field(Signal.GUEST_MODE_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.GUEST_MODE_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.GUEST_MODE_ENABLED: None}},
        )

    def listen_GuestModeMobileAccessState(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Guest Mode Mobile Access State."""
        self._enable_field(Signal.GUEST_MODE_MOBILE_ACCESS_STATE)
        return self.stream.async_add_listener(
            lambda x: callback(
                GuestModeMobileAccess.get(
                    x["data"][Signal.GUEST_MODE_MOBILE_ACCESS_STATE]
                )
            ),
            {"vin": self.vin, "data": {Signal.GUEST_MODE_MOBILE_ACCESS_STATE: None}},
        )

    def listen_HomelinkDeviceCount(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Homelink Device Count."""
        self._enable_field(Signal.HOMELINK_DEVICE_COUNT)
        return self.stream.async_add_listener(
            make_int(Signal.HOMELINK_DEVICE_COUNT, callback),
            {"vin": self.vin, "data": {Signal.HOMELINK_DEVICE_COUNT: None}},
        )

    def listen_HomelinkNearby(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Homelink Nearby."""
        self._enable_field(Signal.HOMELINK_NEARBY)
        return self.stream.async_add_listener(
            make_bool(Signal.HOMELINK_NEARBY, callback),
            {"vin": self.vin, "data": {Signal.HOMELINK_NEARBY: None}},
        )

    def listen_HvacACEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC AC Enabled."""
        self._enable_field(Signal.HVAC_AC_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.HVAC_AC_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.HVAC_AC_ENABLED: None}},
        )

    def listen_HvacAutoMode(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC Auto Mode."""
        self._enable_field(Signal.HVAC_AUTO_MODE)
        return self.stream.async_add_listener(
            lambda x: callback(HvacAutoModeState.get(x["data"][Signal.HVAC_AUTO_MODE])),
            {"vin": self.vin, "data": {Signal.HVAC_AUTO_MODE: None}},
        )

    def listen_HvacFanSpeed(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC Fan Speed."""
        self._enable_field(Signal.HVAC_FAN_SPEED)
        return self.stream.async_add_listener(
            make_int(Signal.HVAC_FAN_SPEED, callback),
            {"vin": self.vin, "data": {Signal.HVAC_FAN_SPEED: None}},
        )

    def listen_HvacFanStatus(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC Fan Status."""
        self._enable_field(Signal.HVAC_FAN_STATUS)
        return self.stream.async_add_listener(
            make_int(Signal.HVAC_FAN_STATUS, callback),
            {"vin": self.vin, "data": {Signal.HVAC_FAN_STATUS: None}},
        )

    def listen_HvacLeftTemperatureRequest(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC Left Temperature Request."""
        self._enable_field(Signal.HVAC_LEFT_TEMPERATURE_REQUEST)
        return self.stream.async_add_listener(
            make_float(Signal.HVAC_LEFT_TEMPERATURE_REQUEST, callback),
            {"vin": self.vin, "data": {Signal.HVAC_LEFT_TEMPERATURE_REQUEST: None}},
        )

    def listen_HvacPower(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC Power."""
        self._enable_field(Signal.HVAC_POWER)
        return self.stream.async_add_listener(
            lambda x: callback(HvacPowerState.get(x["data"][Signal.HVAC_POWER])),
            {"vin": self.vin, "data": {Signal.HVAC_POWER: None}},
        )

    def listen_HvacRightTemperatureRequest(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC Right Temperature Request."""
        self._enable_field(Signal.HVAC_RIGHT_TEMPERATURE_REQUEST)
        return self.stream.async_add_listener(
            make_float(Signal.HVAC_RIGHT_TEMPERATURE_REQUEST, callback),
            {"vin": self.vin, "data": {Signal.HVAC_RIGHT_TEMPERATURE_REQUEST: None}},
        )

    def listen_HvacSteeringWheelHeatAuto(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC Steering Wheel Heat Auto."""
        self._enable_field(Signal.HVAC_STEERING_WHEEL_HEAT_AUTO)
        return self.stream.async_add_listener(
            make_bool(Signal.HVAC_STEERING_WHEEL_HEAT_AUTO, callback),
            {"vin": self.vin, "data": {Signal.HVAC_STEERING_WHEEL_HEAT_AUTO: None}},
        )

    def listen_HvacSteeringWheelHeatLevel(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for HVAC Steering Wheel Heat Level."""
        self._enable_field(Signal.HVAC_STEERING_WHEEL_HEAT_LEVEL)
        return self.stream.async_add_listener(
            make_int(Signal.HVAC_STEERING_WHEEL_HEAT_LEVEL, callback),
            {"vin": self.vin, "data": {Signal.HVAC_STEERING_WHEEL_HEAT_LEVEL: None}},
        )

    def listen_Hvil(self, callback: Callable[[str | None], None]) -> Callable[[], None]:
        """Listen for HVIL."""
        self._enable_field(Signal.HVIL)
        return self.stream.async_add_listener(
            lambda x: callback(HvilStatus.get(x["data"][Signal.HVIL])),
            {"vin": self.vin, "data": {Signal.HVIL: None}},
        )

    def listen_IdealBatteryRange(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Ideal Battery Range."""
        self._enable_field(Signal.IDEAL_BATTERY_RANGE)
        return self.stream.async_add_listener(
            make_float(Signal.IDEAL_BATTERY_RANGE, callback),
            {"vin": self.vin, "data": {Signal.IDEAL_BATTERY_RANGE: None}},
        )

    def listen_InsideTemp(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Inside Temperature."""
        self._enable_field(Signal.INSIDE_TEMP)
        return self.stream.async_add_listener(
            make_float(Signal.INSIDE_TEMP, callback),
            {"vin": self.vin, "data": {Signal.INSIDE_TEMP: None}},
        )

    def listen_IsolationResistance(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Isolation Resistance."""
        self._enable_field(Signal.ISOLATION_RESISTANCE)
        return self.stream.async_add_listener(
            make_float(Signal.ISOLATION_RESISTANCE, callback),
            {"vin": self.vin, "data": {Signal.ISOLATION_RESISTANCE: None}},
        )

    def listen_LaneDepartureAvoidance(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Lane Departure Avoidance."""
        self._enable_field(Signal.LANE_DEPARTURE_AVOIDANCE)
        return self.stream.async_add_listener(
            lambda x: callback(
                LaneAssistLevel.get(x["data"][Signal.LANE_DEPARTURE_AVOIDANCE])
            ),
            {"vin": self.vin, "data": {Signal.LANE_DEPARTURE_AVOIDANCE: None}},
        )

    def listen_LateralAcceleration(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Lateral Acceleration."""
        self._enable_field(Signal.LATERAL_ACCELERATION)
        return self.stream.async_add_listener(
            make_float(Signal.LATERAL_ACCELERATION, callback),
            {"vin": self.vin, "data": {Signal.LATERAL_ACCELERATION: None}},
        )

    def listen_LifetimeEnergyUsed(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Lifetime Energy Used."""
        self._enable_field(Signal.LIFETIME_ENERGY_USED)
        return self.stream.async_add_listener(
            make_float(Signal.LIFETIME_ENERGY_USED, callback),
            {"vin": self.vin, "data": {Signal.LIFETIME_ENERGY_USED: None}},
        )

    def listen_LifetimeEnergyGainedRegen(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Lifetime Energy Gained from Regeneration."""
        self._enable_field(Signal.LIFETIME_ENERGY_GAINED_REGEN)
        return self.stream.async_add_listener(
            make_float(Signal.LIFETIME_ENERGY_GAINED_REGEN, callback),
            {"vin": self.vin, "data": {Signal.LIFETIME_ENERGY_GAINED_REGEN: None}},
        )

    def listen_LifetimeEnergyUsedDrive(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Lifetime Energy Used for Driving."""
        self._enable_field(Signal.LIFETIME_ENERGY_USED_DRIVE)
        return self.stream.async_add_listener(
            make_float(Signal.LIFETIME_ENERGY_USED_DRIVE, callback),
            {"vin": self.vin, "data": {Signal.LIFETIME_ENERGY_USED_DRIVE: None}},
        )

    def listen_LocatedAtFavorite(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Located At Favorite."""
        self._enable_field(Signal.LOCATED_AT_FAVORITE)
        return self.stream.async_add_listener(
            make_bool(Signal.LOCATED_AT_FAVORITE, callback),
            {"vin": self.vin, "data": {Signal.LOCATED_AT_FAVORITE: None}},
        )

    def listen_LocatedAtHome(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Located At Home."""
        self._enable_field(Signal.LOCATED_AT_HOME)
        return self.stream.async_add_listener(
            make_bool(Signal.LOCATED_AT_HOME, callback),
            {"vin": self.vin, "data": {Signal.LOCATED_AT_HOME: None}},
        )

    def listen_LocatedAtWork(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Located At Work."""
        self._enable_field(Signal.LOCATED_AT_WORK)
        return self.stream.async_add_listener(
            make_bool(Signal.LOCATED_AT_WORK, callback),
            {"vin": self.vin, "data": {Signal.LOCATED_AT_WORK: None}},
        )

    def listen_Location(
        self, callback: Callable[[TeslaLocation | None], None]
    ) -> Callable[[], None]:
        """Listen for Location."""
        self._enable_field(Signal.LOCATION)
        return self.stream.async_add_listener(
            make_location(Signal.LOCATION, callback),
            {"vin": self.vin, "data": {Signal.LOCATION: None}},
        )

    def listen_Locked(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Locked."""
        self._enable_field(Signal.LOCKED)
        return self.stream.async_add_listener(
            make_bool(Signal.LOCKED, callback),
            {"vin": self.vin, "data": {Signal.LOCKED: None}},
        )

    def listen_LongitudinalAcceleration(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Longitudinal Acceleration."""
        self._enable_field(Signal.LONGITUDINAL_ACCELERATION)
        return self.stream.async_add_listener(
            make_float(Signal.LONGITUDINAL_ACCELERATION, callback),
            {"vin": self.vin, "data": {Signal.LONGITUDINAL_ACCELERATION: None}},
        )

    def listen_MilesSinceReset(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Miles Since Reset."""
        self._enable_field(Signal.MILES_SINCE_RESET)
        return self.stream.async_add_listener(
            make_float(Signal.MILES_SINCE_RESET, callback),
            {"vin": self.vin, "data": {Signal.MILES_SINCE_RESET: None}},
        )

    def listen_MilesToArrival(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Miles to Arrival."""
        self._enable_field(Signal.MILES_TO_ARRIVAL)
        return self.stream.async_add_listener(
            make_float(Signal.MILES_TO_ARRIVAL, callback),
            {"vin": self.vin, "data": {Signal.MILES_TO_ARRIVAL: None}},
        )

    def listen_MinutesToArrival(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Minutes to Arrival."""
        self._enable_field(Signal.MINUTES_TO_ARRIVAL)
        return self.stream.async_add_listener(
            make_float(Signal.MINUTES_TO_ARRIVAL, callback),
            {"vin": self.vin, "data": {Signal.MINUTES_TO_ARRIVAL: None}},
        )

    def listen_ModuleTempMax(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Module Temperature Maximum."""
        self._enable_field(Signal.MODULE_TEMP_MAX)
        return self.stream.async_add_listener(
            make_float(Signal.MODULE_TEMP_MAX, callback),
            {"vin": self.vin, "data": {Signal.MODULE_TEMP_MAX: None}},
        )

    def listen_ModuleTempMin(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Module Temperature Minimum."""
        self._enable_field(Signal.MODULE_TEMP_MIN)
        return self.stream.async_add_listener(
            make_float(Signal.MODULE_TEMP_MIN, callback),
            {"vin": self.vin, "data": {Signal.MODULE_TEMP_MIN: None}},
        )

    def listen_NotEnoughPowerToHeat(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Not Enough Power to Heat."""
        self._enable_field(Signal.NOT_ENOUGH_POWER_TO_HEAT)
        return self.stream.async_add_listener(
            make_bool(Signal.NOT_ENOUGH_POWER_TO_HEAT, callback),
            {"vin": self.vin, "data": {Signal.NOT_ENOUGH_POWER_TO_HEAT: None}},
        )

    def listen_NumBrickVoltageMax(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Number of Brick Voltage Maximum."""
        self._enable_field(Signal.NUM_BRICK_VOLTAGE_MAX)
        return self.stream.async_add_listener(
            make_int(Signal.NUM_BRICK_VOLTAGE_MAX, callback),
            {"vin": self.vin, "data": {Signal.NUM_BRICK_VOLTAGE_MAX: None}},
        )

    def listen_NumBrickVoltageMin(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Number of Brick Voltage Minimum."""
        self._enable_field(Signal.NUM_BRICK_VOLTAGE_MIN)
        return self.stream.async_add_listener(
            make_int(Signal.NUM_BRICK_VOLTAGE_MIN, callback),
            {"vin": self.vin, "data": {Signal.NUM_BRICK_VOLTAGE_MIN: None}},
        )

    def listen_NumModuleTempMax(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Number of Module Temperature Maximum."""
        self._enable_field(Signal.NUM_MODULE_TEMP_MAX)
        return self.stream.async_add_listener(
            make_int(Signal.NUM_MODULE_TEMP_MAX, callback),
            {"vin": self.vin, "data": {Signal.NUM_MODULE_TEMP_MAX: None}},
        )

    def listen_NumModuleTempMin(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Number of Module Temperature Minimum."""
        self._enable_field(Signal.NUM_MODULE_TEMP_MIN)
        return self.stream.async_add_listener(
            make_int(Signal.NUM_MODULE_TEMP_MIN, callback),
            {"vin": self.vin, "data": {Signal.NUM_MODULE_TEMP_MIN: None}},
        )

    def listen_Odometer(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Odometer."""
        self._enable_field(Signal.ODOMETER)
        return self.stream.async_add_listener(
            make_float(Signal.ODOMETER, callback),
            {"vin": self.vin, "data": {Signal.ODOMETER: None}},
        )

    def listen_OffroadLightbarPresent(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Offroad Lightbar Present."""
        self._enable_field(Signal.OFFROAD_LIGHTBAR_PRESENT)
        return self.stream.async_add_listener(
            make_bool(Signal.OFFROAD_LIGHTBAR_PRESENT, callback),
            {"vin": self.vin, "data": {Signal.OFFROAD_LIGHTBAR_PRESENT: None}},
        )

    def listen_OriginLocation(
        self, callback: Callable[[TeslaLocation | None], None]
    ) -> Callable[[], None]:
        """Listen for Origin Location."""
        self._enable_field(Signal.ORIGIN_LOCATION)
        return self.stream.async_add_listener(
            make_location(Signal.ORIGIN_LOCATION, callback),
            {"vin": self.vin, "data": {Signal.ORIGIN_LOCATION: None}},
        )

    def listen_OutsideTemp(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Outside Temperature."""
        self._enable_field(Signal.OUTSIDE_TEMP)
        return self.stream.async_add_listener(
            make_float(Signal.OUTSIDE_TEMP, callback),
            {"vin": self.vin, "data": {Signal.OUTSIDE_TEMP: None}},
        )

    def listen_PackCurrent(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Pack Current."""
        self._enable_field(Signal.PACK_CURRENT)
        return self.stream.async_add_listener(
            make_float(Signal.PACK_CURRENT, callback),
            {"vin": self.vin, "data": {Signal.PACK_CURRENT: None}},
        )

    def listen_PackVoltage(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Pack Voltage."""
        self._enable_field(Signal.PACK_VOLTAGE)
        return self.stream.async_add_listener(
            make_float(Signal.PACK_VOLTAGE, callback),
            {"vin": self.vin, "data": {Signal.PACK_VOLTAGE: None}},
        )

    def listen_PairedPhoneKeyAndKeyFobQty(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Paired Phone Key and Key Fob Quantity."""
        self._enable_field(Signal.PAIRED_PHONE_KEY_AND_KEY_FOB_QTY)
        return self.stream.async_add_listener(
            make_int(Signal.PAIRED_PHONE_KEY_AND_KEY_FOB_QTY, callback),
            {"vin": self.vin, "data": {Signal.PAIRED_PHONE_KEY_AND_KEY_FOB_QTY: None}},
        )

    def listen_PassengerSeatBelt(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Passenger Seat Belt.

        Despite the name, this reports the 2nd row centre belt, not the
        front passenger belt.
        """
        self._enable_field(Signal.PASSENGER_SEAT_BELT)
        return self.stream.async_add_listener(
            lambda x: callback(
                BuckleStatus.get(x["data"][Signal.PASSENGER_SEAT_BELT])
            ),
            {"vin": self.vin, "data": {Signal.PASSENGER_SEAT_BELT: None}},
        )

    def listen_PedalPosition(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Pedal Position."""
        self._enable_field(Signal.PEDAL_POSITION)
        return self.stream.async_add_listener(
            make_float(Signal.PEDAL_POSITION, callback),
            {"vin": self.vin, "data": {Signal.PEDAL_POSITION: None}},
        )

    def listen_PinToDriveEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Pin to Drive Enabled."""
        self._enable_field(Signal.PIN_TO_DRIVE_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.PIN_TO_DRIVE_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.PIN_TO_DRIVE_ENABLED: None}},
        )

    def listen_PowershareHoursLeft(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Powershare Hours Left."""
        self._enable_field(Signal.POWERSHARE_HOURS_LEFT)
        return self.stream.async_add_listener(
            make_float(Signal.POWERSHARE_HOURS_LEFT, callback),
            {"vin": self.vin, "data": {Signal.POWERSHARE_HOURS_LEFT: None}},
        )

    def listen_PowershareInstantaneousPowerKW(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Powershare Instantaneous Power kW."""
        self._enable_field(Signal.POWERSHARE_INSTANTANEOUS_POWER_KW)
        return self.stream.async_add_listener(
            make_float(Signal.POWERSHARE_INSTANTANEOUS_POWER_KW, callback),
            {"vin": self.vin, "data": {Signal.POWERSHARE_INSTANTANEOUS_POWER_KW: None}},
        )

    def listen_PowershareStatus(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Powershare Status."""
        self._enable_field(Signal.POWERSHARE_STATUS)
        return self.stream.async_add_listener(
            lambda x: callback(
                PowershareState.get(x["data"][Signal.POWERSHARE_STATUS])
            ),
            {"vin": self.vin, "data": {Signal.POWERSHARE_STATUS: None}},
        )

    def listen_PowershareStopReason(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Powershare Stop Reason."""
        self._enable_field(Signal.POWERSHARE_STOP_REASON)
        return self.stream.async_add_listener(
            lambda x: callback(
                PowershareStopReasonStatus.get(x["data"][Signal.POWERSHARE_STOP_REASON])
            ),
            {"vin": self.vin, "data": {Signal.POWERSHARE_STOP_REASON: None}},
        )

    def listen_PowershareType(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Powershare Type."""
        self._enable_field(Signal.POWERSHARE_TYPE)
        return self.stream.async_add_listener(
            lambda x: callback(
                PowershareTypeStatus.get(x["data"][Signal.POWERSHARE_TYPE])
            ),
            {"vin": self.vin, "data": {Signal.POWERSHARE_TYPE: None}},
        )

    def listen_PreconditioningEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Preconditioning Enabled."""
        self._enable_field(Signal.PRECONDITIONING_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.PRECONDITIONING_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.PRECONDITIONING_ENABLED: None}},
        )

    def listen_RatedRange(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Rated Range."""
        self._enable_field(Signal.RATED_RANGE)
        return self.stream.async_add_listener(
            make_float(Signal.RATED_RANGE, callback),
            {"vin": self.vin, "data": {Signal.RATED_RANGE: None}},
        )

    def listen_RearDriverWindow(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Rear Driver Window State."""
        self._enable_field(Signal.RD_WINDOW)
        return self.stream.async_add_listener(
            lambda x: callback(WindowState.get(x["data"][Signal.RD_WINDOW])),
            {"vin": self.vin, "data": {Signal.RD_WINDOW: None}},
        )

    def listen_RearDisplayHvacEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Rear Display HVAC Enabled."""
        self._enable_field(Signal.REAR_DISPLAY_HVAC_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.REAR_DISPLAY_HVAC_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.REAR_DISPLAY_HVAC_ENABLED: None}},
        )

    def listen_RearSeatHeaters(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Rear Seat Heaters."""
        self._enable_field(Signal.REAR_SEAT_HEATERS)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.REAR_SEAT_HEATERS]),
            {"vin": self.vin, "data": {Signal.REAR_SEAT_HEATERS: None}},
        )

    def listen_RemoteStartEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Remote Start Enabled."""
        self._enable_field(Signal.REMOTE_START_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.REMOTE_START_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.REMOTE_START_ENABLED: None}},
        )

    def listen_RightHandDrive(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Right Hand Drive."""
        self._enable_field(Signal.RIGHT_HAND_DRIVE)
        return self.stream.async_add_listener(
            make_bool(Signal.RIGHT_HAND_DRIVE, callback),
            {"vin": self.vin, "data": {Signal.RIGHT_HAND_DRIVE: None}},
        )

    def listen_RoofColor(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Roof Color."""
        self._enable_field(Signal.ROOF_COLOR)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.ROOF_COLOR]),
            {"vin": self.vin, "data": {Signal.ROOF_COLOR: None}},
        )

    def listen_RouteLastUpdated(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Route Last Updated."""
        self._enable_field(Signal.ROUTE_LAST_UPDATED)
        return self.stream.async_add_listener(
            make_int(Signal.ROUTE_LAST_UPDATED, callback),
            {"vin": self.vin, "data": {Signal.ROUTE_LAST_UPDATED: None}},
        )

    def listen_RouteLine(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Route Line."""
        self._enable_field(Signal.ROUTE_LINE)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.ROUTE_LINE]),
            {"vin": self.vin, "data": {Signal.ROUTE_LINE: None}},
        )

    def listen_RouteTrafficMinutesDelay(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Route Traffic Minutes Delay."""
        self._enable_field(Signal.ROUTE_TRAFFIC_MINUTES_DELAY)
        return self.stream.async_add_listener(
            make_int(Signal.ROUTE_TRAFFIC_MINUTES_DELAY, callback),
            {"vin": self.vin, "data": {Signal.ROUTE_TRAFFIC_MINUTES_DELAY: None}},
        )

    def listen_RearPassengerWindow(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Rear Passenger Window State."""
        self._enable_field(Signal.RP_WINDOW)
        return self.stream.async_add_listener(
            lambda x: callback(WindowState.get(x["data"][Signal.RP_WINDOW])),
            {"vin": self.vin, "data": {Signal.RP_WINDOW: None}},
        )

    def listen_ScheduledChargingMode(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Scheduled Charging Mode."""
        self._enable_field(Signal.SCHEDULED_CHARGING_MODE)
        return self.stream.async_add_listener(
            lambda x: callback(
                ScheduledChargingMode.get(x["data"][Signal.SCHEDULED_CHARGING_MODE])
            ),
            {"vin": self.vin, "data": {Signal.SCHEDULED_CHARGING_MODE: None}},
        )

    def listen_ScheduledChargingPending(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Scheduled Charging Pending."""
        self._enable_field(Signal.SCHEDULED_CHARGING_PENDING)
        return self.stream.async_add_listener(
            make_bool(Signal.SCHEDULED_CHARGING_PENDING, callback),
            {"vin": self.vin, "data": {Signal.SCHEDULED_CHARGING_PENDING: None}},
        )

    def listen_ScheduledChargingStartTime(
        self, callback: Callable[[datetime | None], None]
    ) -> Callable[[], None]:
        """Listen for Scheduled Charging Start Time."""
        self._enable_field(Signal.SCHEDULED_CHARGING_START_TIME)
        return self.stream.async_add_listener(
            make_datetime(Signal.SCHEDULED_CHARGING_START_TIME, callback),
            {"vin": self.vin, "data": {Signal.SCHEDULED_CHARGING_START_TIME: None}},
        )

    def listen_ScheduledDepartureTime(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Scheduled Departure Time."""
        self._enable_field(Signal.SCHEDULED_DEPARTURE_TIME)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.SCHEDULED_DEPARTURE_TIME]),
            {"vin": self.vin, "data": {Signal.SCHEDULED_DEPARTURE_TIME: None}},
        )

    def listen_SeatHeaterLeft(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Seat Heater Left."""
        self._enable_field(Signal.SEAT_HEATER_LEFT)
        return self.stream.async_add_listener(
            make_int(Signal.SEAT_HEATER_LEFT, callback),
            {"vin": self.vin, "data": {Signal.SEAT_HEATER_LEFT: None}},
        )

    def listen_SeatHeaterRearCenter(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Seat Heater Rear Center."""
        self._enable_field(Signal.SEAT_HEATER_REAR_CENTER)
        return self.stream.async_add_listener(
            make_int(Signal.SEAT_HEATER_REAR_CENTER, callback),
            {"vin": self.vin, "data": {Signal.SEAT_HEATER_REAR_CENTER: None}},
        )

    def listen_SeatHeaterRearLeft(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Seat Heater Rear Left."""
        self._enable_field(Signal.SEAT_HEATER_REAR_LEFT)
        return self.stream.async_add_listener(
            make_int(Signal.SEAT_HEATER_REAR_LEFT, callback),
            {"vin": self.vin, "data": {Signal.SEAT_HEATER_REAR_LEFT: None}},
        )

    def listen_SeatHeaterRearRight(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Seat Heater Rear Right."""
        self._enable_field(Signal.SEAT_HEATER_REAR_RIGHT)
        return self.stream.async_add_listener(
            make_int(Signal.SEAT_HEATER_REAR_RIGHT, callback),
            {"vin": self.vin, "data": {Signal.SEAT_HEATER_REAR_RIGHT: None}},
        )

    def listen_SeatHeaterRight(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Seat Heater Right."""
        self._enable_field(Signal.SEAT_HEATER_RIGHT)
        return self.stream.async_add_listener(
            make_int(Signal.SEAT_HEATER_RIGHT, callback),
            {"vin": self.vin, "data": {Signal.SEAT_HEATER_RIGHT: None}},
        )

    def listen_SentryMode(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Sentry Mode."""
        self._enable_field(Signal.SENTRY_MODE)
        return self.stream.async_add_listener(
            lambda x: callback(SentryModeState.get(x["data"][Signal.SENTRY_MODE])),
            {"vin": self.vin, "data": {Signal.SENTRY_MODE: None}},
        )

    def listen_ServiceMode(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Service Mode."""
        self._enable_field(Signal.SERVICE_MODE)
        return self.stream.async_add_listener(
            make_bool(Signal.SERVICE_MODE, callback),
            {"vin": self.vin, "data": {Signal.SERVICE_MODE: None}},
        )

    def listen_Setting24HourTime(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for 24 Hour Time Setting."""
        self._enable_field(Signal.SETTING_24_HOUR_TIME)
        return self.stream.async_add_listener(
            make_bool(Signal.SETTING_24_HOUR_TIME, callback),
            {"vin": self.vin, "data": {Signal.SETTING_24_HOUR_TIME: None}},
        )

    def listen_SettingChargeUnit(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Unit Setting."""
        self._enable_field(Signal.SETTING_CHARGE_UNIT)
        return self.stream.async_add_listener(
            lambda x: callback(
                ChargeUnitPreference.get(x["data"][Signal.SETTING_CHARGE_UNIT])
            ),
            {"vin": self.vin, "data": {Signal.SETTING_CHARGE_UNIT: None}},
        )

    def listen_SettingDistanceUnit(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Distance Unit Setting."""
        self._enable_field(Signal.SETTING_DISTANCE_UNIT)
        return self.stream.async_add_listener(
            lambda x: callback(
                DistanceUnit.get(x["data"][Signal.SETTING_DISTANCE_UNIT])
            ),
            {"vin": self.vin, "data": {Signal.SETTING_DISTANCE_UNIT: None}},
        )

    def listen_SettingTemperatureUnit(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Temperature Unit Setting."""
        self._enable_field(Signal.SETTING_TEMPERATURE_UNIT)
        return self.stream.async_add_listener(
            lambda x: callback(
                TemperatureUnit.get(x["data"][Signal.SETTING_TEMPERATURE_UNIT])
            ),
            {"vin": self.vin, "data": {Signal.SETTING_TEMPERATURE_UNIT: None}},
        )

    def listen_SettingTirePressureUnit(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Tire Pressure Unit Setting."""
        self._enable_field(Signal.SETTING_TIRE_PRESSURE_UNIT)
        return self.stream.async_add_listener(
            lambda x: callback(
                PressureUnit.get(x["data"][Signal.SETTING_TIRE_PRESSURE_UNIT])
            ),
            {"vin": self.vin, "data": {Signal.SETTING_TIRE_PRESSURE_UNIT: None}},
        )

    def listen_Soc(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for State of Charge."""
        self._enable_field(Signal.SOC)
        return self.stream.async_add_listener(
            make_float(Signal.SOC, callback),
            {"vin": self.vin, "data": {Signal.SOC: None}},
        )

    def listen_SoftwareUpdateDownloadPercentComplete(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Software Update Download Percent Complete."""
        self._enable_field(Signal.SOFTWARE_UPDATE_DOWNLOAD_PERCENT_COMPLETE)
        return self.stream.async_add_listener(
            make_int(Signal.SOFTWARE_UPDATE_DOWNLOAD_PERCENT_COMPLETE, callback),
            {
                "vin": self.vin,
                "data": {Signal.SOFTWARE_UPDATE_DOWNLOAD_PERCENT_COMPLETE: None},
            },
        )

    def listen_SoftwareUpdateExpectedDurationMinutes(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Software Update Expected Duration Minutes."""
        self._enable_field(Signal.SOFTWARE_UPDATE_EXPECTED_DURATION_MINUTES)
        return self.stream.async_add_listener(
            make_int(Signal.SOFTWARE_UPDATE_EXPECTED_DURATION_MINUTES, callback),
            {
                "vin": self.vin,
                "data": {Signal.SOFTWARE_UPDATE_EXPECTED_DURATION_MINUTES: None},
            },
        )

    def listen_SoftwareUpdateInstallationPercentComplete(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Software Update Installation Percent Complete."""
        self._enable_field(Signal.SOFTWARE_UPDATE_INSTALLATION_PERCENT_COMPLETE)
        return self.stream.async_add_listener(
            make_int(Signal.SOFTWARE_UPDATE_INSTALLATION_PERCENT_COMPLETE, callback),
            {
                "vin": self.vin,
                "data": {Signal.SOFTWARE_UPDATE_INSTALLATION_PERCENT_COMPLETE: None},
            },
        )

    def listen_SoftwareUpdateScheduledStartTime(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Software Update Scheduled Start Time."""
        self._enable_field(Signal.SOFTWARE_UPDATE_SCHEDULED_START_TIME)
        return self.stream.async_add_listener(
            make_int(Signal.SOFTWARE_UPDATE_SCHEDULED_START_TIME, callback),
            {
                "vin": self.vin,
                "data": {Signal.SOFTWARE_UPDATE_SCHEDULED_START_TIME: None},
            },
        )

    def listen_SoftwareUpdateVersion(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Software Update Version."""
        self._enable_field(Signal.SOFTWARE_UPDATE_VERSION)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.SOFTWARE_UPDATE_VERSION]),
            {"vin": self.vin, "data": {Signal.SOFTWARE_UPDATE_VERSION: None}},
        )

    def listen_SpeedLimitMode(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Speed Limit Mode."""
        self._enable_field(Signal.SPEED_LIMIT_MODE)
        return self.stream.async_add_listener(
            make_bool(Signal.SPEED_LIMIT_MODE, callback),
            {"vin": self.vin, "data": {Signal.SPEED_LIMIT_MODE: None}},
        )

    def listen_SpeedLimitWarning(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Speed Limit Warning."""
        self._enable_field(Signal.SPEED_LIMIT_WARNING)
        return self.stream.async_add_listener(
            lambda x: callback(
                SpeedAssistLevel.get(x["data"][Signal.SPEED_LIMIT_WARNING])
            ),
            {"vin": self.vin, "data": {Signal.SPEED_LIMIT_WARNING: None}},
        )

    def listen_SuperchargerSessionTripPlanner(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Supercharger Session Trip Planner."""
        self._enable_field(Signal.SUPERCHARGER_SESSION_TRIP_PLANNER)
        return self.stream.async_add_listener(
            make_bool(Signal.SUPERCHARGER_SESSION_TRIP_PLANNER, callback),
            {"vin": self.vin, "data": {Signal.SUPERCHARGER_SESSION_TRIP_PLANNER: None}},
        )

    def listen_TimeToFullCharge(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Time to Full Charge."""
        self._enable_field(Signal.TIME_TO_FULL_CHARGE)
        return self.stream.async_add_listener(
            make_float(Signal.TIME_TO_FULL_CHARGE, callback),
            {"vin": self.vin, "data": {Signal.TIME_TO_FULL_CHARGE: None}},
        )

    def listen_TonneauOpenPercent(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Tonneau Open Percent."""
        self._enable_field(Signal.TONNEAU_OPEN_PERCENT)
        return self.stream.async_add_listener(
            make_float(Signal.TONNEAU_OPEN_PERCENT, callback),
            {"vin": self.vin, "data": {Signal.TONNEAU_OPEN_PERCENT: None}},
        )

    def listen_TonneauPosition(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Tonneau Position."""
        self._enable_field(Signal.TONNEAU_POSITION)
        return self.stream.async_add_listener(
            lambda x: callback(
                TonneauPositionState.get(x["data"][Signal.TONNEAU_POSITION])
            ),
            {"vin": self.vin, "data": {Signal.TONNEAU_POSITION: None}},
        )

    def listen_TonneauTentMode(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Tonneau Tent Mode."""
        self._enable_field(Signal.TONNEAU_TENT_MODE)
        return self.stream.async_add_listener(
            lambda x: callback(
                TonneauTentModeState.get(x["data"][Signal.TONNEAU_TENT_MODE])
            ),
            {"vin": self.vin, "data": {Signal.TONNEAU_TENT_MODE: None}},
        )

    def listen_TpmsHardWarnings(
        self, callback: Callable[[dict[str, Any] | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Hard Warnings."""
        self._enable_field(Signal.TPMS_HARD_WARNINGS)
        return self.stream.async_add_listener(
            make_dict(Signal.TPMS_HARD_WARNINGS, callback),
            {"vin": self.vin, "data": {Signal.TPMS_HARD_WARNINGS: None}},
        )

    def listen_TpmsLastSeenPressureTimeFl(
        self, callback: Callable[[datetime | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Last Seen Pressure Time Front Left."""
        self._enable_field(Signal.TPMS_LAST_SEEN_PRESSURE_TIME_FL)
        return self.stream.async_add_listener(
            make_datetime(Signal.TPMS_LAST_SEEN_PRESSURE_TIME_FL, callback),
            {"vin": self.vin, "data": {Signal.TPMS_LAST_SEEN_PRESSURE_TIME_FL: None}},
        )

    def listen_TpmsLastSeenPressureTimeFr(
        self, callback: Callable[[datetime | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Last Seen Pressure Time Front Right."""
        self._enable_field(Signal.TPMS_LAST_SEEN_PRESSURE_TIME_FR)
        return self.stream.async_add_listener(
            make_datetime(Signal.TPMS_LAST_SEEN_PRESSURE_TIME_FR, callback),
            {"vin": self.vin, "data": {Signal.TPMS_LAST_SEEN_PRESSURE_TIME_FR: None}},
        )

    def listen_TpmsLastSeenPressureTimeRl(
        self, callback: Callable[[datetime | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Last Seen Pressure Time Rear Left."""
        self._enable_field(Signal.TPMS_LAST_SEEN_PRESSURE_TIME_RL)
        return self.stream.async_add_listener(
            make_datetime(Signal.TPMS_LAST_SEEN_PRESSURE_TIME_RL, callback),
            {"vin": self.vin, "data": {Signal.TPMS_LAST_SEEN_PRESSURE_TIME_RL: None}},
        )

    def listen_TpmsLastSeenPressureTimeRr(
        self, callback: Callable[[datetime | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Last Seen Pressure Time Rear Right."""
        self._enable_field(Signal.TPMS_LAST_SEEN_PRESSURE_TIME_RR)
        return self.stream.async_add_listener(
            make_datetime(Signal.TPMS_LAST_SEEN_PRESSURE_TIME_RR, callback),
            {"vin": self.vin, "data": {Signal.TPMS_LAST_SEEN_PRESSURE_TIME_RR: None}},
        )

    def listen_TpmsPressureFl(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Pressure Front Left."""
        self._enable_field(Signal.TPMS_PRESSURE_FL)
        return self.stream.async_add_listener(
            make_float(Signal.TPMS_PRESSURE_FL, callback),
            {"vin": self.vin, "data": {Signal.TPMS_PRESSURE_FL: None}},
        )

    def listen_TpmsPressureFr(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Pressure Front Right."""
        self._enable_field(Signal.TPMS_PRESSURE_FR)
        return self.stream.async_add_listener(
            make_float(Signal.TPMS_PRESSURE_FR, callback),
            {"vin": self.vin, "data": {Signal.TPMS_PRESSURE_FR: None}},
        )

    def listen_TpmsPressureRl(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Pressure Rear Left."""
        self._enable_field(Signal.TPMS_PRESSURE_RL)
        return self.stream.async_add_listener(
            make_float(Signal.TPMS_PRESSURE_RL, callback),
            {"vin": self.vin, "data": {Signal.TPMS_PRESSURE_RL: None}},
        )

    def listen_TpmsPressureRr(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Pressure Rear Right."""
        self._enable_field(Signal.TPMS_PRESSURE_RR)
        return self.stream.async_add_listener(
            make_float(Signal.TPMS_PRESSURE_RR, callback),
            {"vin": self.vin, "data": {Signal.TPMS_PRESSURE_RR: None}},
        )

    def listen_TpmsSoftWarnings(
        self, callback: Callable[[dict[str, Any] | None], None]
    ) -> Callable[[], None]:
        """Listen for TPMS Soft Warnings."""
        self._enable_field(Signal.TPMS_SOFT_WARNINGS)
        return self.stream.async_add_listener(
            make_dict(Signal.TPMS_SOFT_WARNINGS, callback),
            {"vin": self.vin, "data": {Signal.TPMS_SOFT_WARNINGS: None}},
        )

    def listen_Trim(self, callback: Callable[[str | None], None]) -> Callable[[], None]:
        """Listen for Trim."""
        self._enable_field(Signal.TRIM)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.TRIM]),
            {"vin": self.vin, "data": {Signal.TRIM: None}},
        )

    def listen_ValetModeEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Valet Mode Enabled."""
        self._enable_field(Signal.VALET_MODE_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.VALET_MODE_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.VALET_MODE_ENABLED: None}},
        )

    def listen_VehicleName(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Vehicle Name."""
        self._enable_field(Signal.VEHICLE_NAME)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.VEHICLE_NAME]),
            {"vin": self.vin, "data": {Signal.VEHICLE_NAME: None}},
        )

    def listen_VehicleSpeed(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Vehicle Speed."""
        self._enable_field(Signal.VEHICLE_SPEED)
        return self.stream.async_add_listener(
            make_float(Signal.VEHICLE_SPEED, callback),
            {"vin": self.vin, "data": {Signal.VEHICLE_SPEED: None}},
        )

    def listen_Version(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Version."""
        self._enable_field(Signal.VERSION)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.VERSION]),
            {"vin": self.vin, "data": {Signal.VERSION: None}},
        )

    def listen_WheelType(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Wheel Type."""
        self._enable_field(Signal.WHEEL_TYPE)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.WHEEL_TYPE]),
            {"vin": self.vin, "data": {Signal.WHEEL_TYPE: None}},
        )

    def listen_WiperHeatEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Wiper Heat Enabled."""
        self._enable_field(Signal.WIPER_HEAT_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.WIPER_HEAT_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.WIPER_HEAT_ENABLED: None}},
        )

    def listen_LightsHazardsActive(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Lights Hazards Active."""
        self._enable_field(Signal.LIGHTS_HAZARDS_ACTIVE)
        return self.stream.async_add_listener(
            make_bool(Signal.LIGHTS_HAZARDS_ACTIVE, callback),
            {"vin": self.vin, "data": {Signal.LIGHTS_HAZARDS_ACTIVE: None}},
        )

    def listen_LightsTurnSignal(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Lights Turn Signal."""
        self._enable_field(Signal.LIGHTS_TURN_SIGNAL)
        return self.stream.async_add_listener(
            lambda x: callback(
                TurnSignalState.get(x["data"][Signal.LIGHTS_TURN_SIGNAL])
            ),
            {"vin": self.vin, "data": {Signal.LIGHTS_TURN_SIGNAL: None}},
        )

    def listen_LightsHighBeams(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Lights High Beams."""
        self._enable_field(Signal.LIGHTS_HIGH_BEAMS)
        return self.stream.async_add_listener(
            make_bool(Signal.LIGHTS_HIGH_BEAMS, callback),
            {"vin": self.vin, "data": {Signal.LIGHTS_HIGH_BEAMS: None}},
        )

    def listen_MediaPlaybackStatus(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Playback Status."""
        self._enable_field(Signal.MEDIA_PLAYBACK_STATUS)
        return self.stream.async_add_listener(
            lambda x: callback(
                MediaStatus.get(x["data"][Signal.MEDIA_PLAYBACK_STATUS])
            ),
            {"vin": self.vin, "data": {Signal.MEDIA_PLAYBACK_STATUS: None}},
        )

    def listen_MediaPlaybackSource(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Playback Source."""
        self._enable_field(Signal.MEDIA_PLAYBACK_SOURCE)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.MEDIA_PLAYBACK_SOURCE]),
            {"vin": self.vin, "data": {Signal.MEDIA_PLAYBACK_SOURCE: None}},
        )

    def listen_MediaAudioVolume(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Audio Volume."""
        self._enable_field(Signal.MEDIA_AUDIO_VOLUME)
        return self.stream.async_add_listener(
            make_float(Signal.MEDIA_AUDIO_VOLUME, callback),
            {"vin": self.vin, "data": {Signal.MEDIA_AUDIO_VOLUME: None}},
        )

    def listen_MediaNowPlayingDuration(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Now Playing Duration."""
        self._enable_field(Signal.MEDIA_NOW_PLAYING_DURATION)
        return self.stream.async_add_listener(
            make_int(Signal.MEDIA_NOW_PLAYING_DURATION, callback),
            {"vin": self.vin, "data": {Signal.MEDIA_NOW_PLAYING_DURATION: None}},
        )

    def listen_MediaNowPlayingElapsed(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Now Playing Elapsed."""
        self._enable_field(Signal.MEDIA_NOW_PLAYING_ELAPSED)
        return self.stream.async_add_listener(
            make_int(Signal.MEDIA_NOW_PLAYING_ELAPSED, callback),
            {"vin": self.vin, "data": {Signal.MEDIA_NOW_PLAYING_ELAPSED: None}},
        )

    def listen_MediaNowPlayingArtist(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Now Playing Artist."""
        self._enable_field(Signal.MEDIA_NOW_PLAYING_ARTIST)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.MEDIA_NOW_PLAYING_ARTIST]),
            {"vin": self.vin, "data": {Signal.MEDIA_NOW_PLAYING_ARTIST: None}},
        )

    def listen_MediaNowPlayingTitle(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Now Playing Title."""
        self._enable_field(Signal.MEDIA_NOW_PLAYING_TITLE)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.MEDIA_NOW_PLAYING_TITLE]),
            {"vin": self.vin, "data": {Signal.MEDIA_NOW_PLAYING_TITLE: None}},
        )

    def listen_MediaNowPlayingAlbum(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Now Playing Album."""
        self._enable_field(Signal.MEDIA_NOW_PLAYING_ALBUM)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.MEDIA_NOW_PLAYING_ALBUM]),
            {"vin": self.vin, "data": {Signal.MEDIA_NOW_PLAYING_ALBUM: None}},
        )

    def listen_MediaNowPlayingStation(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Now Playing Station."""
        self._enable_field(Signal.MEDIA_NOW_PLAYING_STATION)
        return self.stream.async_add_listener(
            lambda x: callback(x["data"][Signal.MEDIA_NOW_PLAYING_STATION]),
            {"vin": self.vin, "data": {Signal.MEDIA_NOW_PLAYING_STATION: None}},
        )

    def listen_MediaAudioVolumeIncrement(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Audio Volume Increment."""
        self._enable_field(Signal.MEDIA_AUDIO_VOLUME_INCREMENT)
        return self.stream.async_add_listener(
            make_float(Signal.MEDIA_AUDIO_VOLUME_INCREMENT, callback),
            {"vin": self.vin, "data": {Signal.MEDIA_AUDIO_VOLUME_INCREMENT: None}},
        )

    def listen_MediaAudioVolumeMax(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Media Audio Volume Maximum."""
        self._enable_field(Signal.MEDIA_AUDIO_VOLUME_MAX)
        return self.stream.async_add_listener(
            make_float(Signal.MEDIA_AUDIO_VOLUME_MAX, callback),
            {"vin": self.vin, "data": {Signal.MEDIA_AUDIO_VOLUME_MAX: None}},
        )

    def listen_SunroofInstalled(
        self, callback: Callable[[str | None], None]
    ) -> Callable[[], None]:
        """Listen for Sunroof Installed."""
        self._enable_field(Signal.SUNROOF_INSTALLED)
        return self.stream.async_add_listener(
            lambda x: callback(
                SunroofInstalledState.get(x["data"][Signal.SUNROOF_INSTALLED])
            ),
            {"vin": self.vin, "data": {Signal.SUNROOF_INSTALLED: None}},
        )

    def listen_SeatVentEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Seat Vent Enabled."""
        self._enable_field(Signal.SEAT_VENT_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.SEAT_VENT_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.SEAT_VENT_ENABLED: None}},
        )

    def listen_SelfDrivingMilesSinceReset(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Self Driving Miles Since Reset."""
        self._enable_field(Signal.SELF_DRIVING_MILES_SINCE_RESET)
        return self.stream.async_add_listener(
            make_float(Signal.SELF_DRIVING_MILES_SINCE_RESET, callback),
            {"vin": self.vin, "data": {Signal.SELF_DRIVING_MILES_SINCE_RESET: None}},
        )

    def listen_SemitruckPassengerSeatFoldPosition(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck Passenger Seat Fold Position."""
        self._enable_field(Signal.SEMITRUCK_PASSENGER_SEAT_FOLD_POSITION)
        return self.stream.async_add_listener(
            make_int(Signal.SEMITRUCK_PASSENGER_SEAT_FOLD_POSITION, callback),
            {
                "vin": self.vin,
                "data": {Signal.SEMITRUCK_PASSENGER_SEAT_FOLD_POSITION: None},
            },
        )

    def listen_SemitruckTpmsPressureRe1L0(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck TPMS Pressure Rear Axle 1 Left 0."""
        self._enable_field(Signal.SEMITRUCK_TPMS_PRESSURE_RE1L0)
        return self.stream.async_add_listener(
            make_float(Signal.SEMITRUCK_TPMS_PRESSURE_RE1L0, callback),
            {"vin": self.vin, "data": {Signal.SEMITRUCK_TPMS_PRESSURE_RE1L0: None}},
        )

    def listen_SemitruckTpmsPressureRe1L1(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck TPMS Pressure Rear Axle 1 Left 1."""
        self._enable_field(Signal.SEMITRUCK_TPMS_PRESSURE_RE1L1)
        return self.stream.async_add_listener(
            make_float(Signal.SEMITRUCK_TPMS_PRESSURE_RE1L1, callback),
            {"vin": self.vin, "data": {Signal.SEMITRUCK_TPMS_PRESSURE_RE1L1: None}},
        )

    def listen_SemitruckTpmsPressureRe1R0(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck TPMS Pressure Rear Axle 1 Right 0."""
        self._enable_field(Signal.SEMITRUCK_TPMS_PRESSURE_RE1R0)
        return self.stream.async_add_listener(
            make_float(Signal.SEMITRUCK_TPMS_PRESSURE_RE1R0, callback),
            {"vin": self.vin, "data": {Signal.SEMITRUCK_TPMS_PRESSURE_RE1R0: None}},
        )

    def listen_SemitruckTpmsPressureRe1R1(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck TPMS Pressure Rear Axle 1 Right 1."""
        self._enable_field(Signal.SEMITRUCK_TPMS_PRESSURE_RE1R1)
        return self.stream.async_add_listener(
            make_float(Signal.SEMITRUCK_TPMS_PRESSURE_RE1R1, callback),
            {"vin": self.vin, "data": {Signal.SEMITRUCK_TPMS_PRESSURE_RE1R1: None}},
        )

    def listen_SemitruckTpmsPressureRe2L0(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck TPMS Pressure Rear Axle 2 Left 0."""
        self._enable_field(Signal.SEMITRUCK_TPMS_PRESSURE_RE2L0)
        return self.stream.async_add_listener(
            make_float(Signal.SEMITRUCK_TPMS_PRESSURE_RE2L0, callback),
            {"vin": self.vin, "data": {Signal.SEMITRUCK_TPMS_PRESSURE_RE2L0: None}},
        )

    def listen_SemitruckTpmsPressureRe2L1(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck TPMS Pressure Rear Axle 2 Left 1."""
        self._enable_field(Signal.SEMITRUCK_TPMS_PRESSURE_RE2L1)
        return self.stream.async_add_listener(
            make_float(Signal.SEMITRUCK_TPMS_PRESSURE_RE2L1, callback),
            {"vin": self.vin, "data": {Signal.SEMITRUCK_TPMS_PRESSURE_RE2L1: None}},
        )

    def listen_SemitruckTpmsPressureRe2R0(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck TPMS Pressure Rear Axle 2 Right 0."""
        self._enable_field(Signal.SEMITRUCK_TPMS_PRESSURE_RE2R0)
        return self.stream.async_add_listener(
            make_float(Signal.SEMITRUCK_TPMS_PRESSURE_RE2R0, callback),
            {"vin": self.vin, "data": {Signal.SEMITRUCK_TPMS_PRESSURE_RE2R0: None}},
        )

    def listen_SemitruckTpmsPressureRe2R1(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck TPMS Pressure Rear Axle 2 Right 1."""
        self._enable_field(Signal.SEMITRUCK_TPMS_PRESSURE_RE2R1)
        return self.stream.async_add_listener(
            make_float(Signal.SEMITRUCK_TPMS_PRESSURE_RE2R1, callback),
            {"vin": self.vin, "data": {Signal.SEMITRUCK_TPMS_PRESSURE_RE2R1: None}},
        )

    def listen_SemitruckTractorParkBrakeStatus(
        self, callback: Callable[[dict[str, Any] | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck Tractor Park Brake Status."""
        self._enable_field(Signal.SEMITRUCK_TRACTOR_PARK_BRAKE_STATUS)
        return self.stream.async_add_listener(
            make_dict(Signal.SEMITRUCK_TRACTOR_PARK_BRAKE_STATUS, callback),
            {
                "vin": self.vin,
                "data": {Signal.SEMITRUCK_TRACTOR_PARK_BRAKE_STATUS: None},
            },
        )

    def listen_SemitruckTrailerParkBrakeStatus(
        self, callback: Callable[[dict[str, Any] | None], None]
    ) -> Callable[[], None]:
        """Listen for Semitruck Trailer Park Brake Status."""
        self._enable_field(Signal.SEMITRUCK_TRAILER_PARK_BRAKE_STATUS)
        return self.stream.async_add_listener(
            make_dict(Signal.SEMITRUCK_TRAILER_PARK_BRAKE_STATUS, callback),
            {
                "vin": self.vin,
                "data": {Signal.SEMITRUCK_TRAILER_PARK_BRAKE_STATUS: None},
            },
        )

    def listen_RearDefrostEnabled(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Rear Defrost Enabled."""
        self._enable_field(Signal.REAR_DEFROST_ENABLED)
        return self.stream.async_add_listener(
            make_bool(Signal.REAR_DEFROST_ENABLED, callback),
            {"vin": self.vin, "data": {Signal.REAR_DEFROST_ENABLED: None}},
        )

    def listen_ChargeRateMilePerHour(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Charge Rate Mile Per Hour."""
        self._enable_field(Signal.CHARGE_RATE_MILE_PER_HOUR)
        return self.stream.async_add_listener(
            make_float(Signal.CHARGE_RATE_MILE_PER_HOUR, callback),
            {"vin": self.vin, "data": {Signal.CHARGE_RATE_MILE_PER_HOUR: None}},
        )

    def listen_GpsAccuracyMeters(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for GPS Accuracy Meters."""
        self._enable_field(Signal.GPS_ACCURACY_METERS)
        return self.stream.async_add_listener(
            make_float(Signal.GPS_ACCURACY_METERS, callback),
            {"vin": self.vin, "data": {Signal.GPS_ACCURACY_METERS: None}},
        )

    def listen_LifetimeEnergyChargedKwh(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Lifetime Energy Charged."""
        self._enable_field(Signal.LIFETIME_ENERGY_CHARGED_KWH)
        return self.stream.async_add_listener(
            make_float(Signal.LIFETIME_ENERGY_CHARGED_KWH, callback),
            {"vin": self.vin, "data": {Signal.LIFETIME_ENERGY_CHARGED_KWH: None}},
        )

    def listen_BrickSocMinPercent(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Brick State of Charge Minimum Percent."""
        self._enable_field(Signal.BRICK_SOC_MIN_PERCENT)
        return self.stream.async_add_listener(
            make_float(Signal.BRICK_SOC_MIN_PERCENT, callback),
            {"vin": self.vin, "data": {Signal.BRICK_SOC_MIN_PERCENT: None}},
        )

    def listen_NominalFullPackEnergyKwh(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Nominal Full Pack Energy."""
        self._enable_field(Signal.NOMINAL_FULL_PACK_ENERGY_KWH)
        return self.stream.async_add_listener(
            make_float(Signal.NOMINAL_FULL_PACK_ENERGY_KWH, callback),
            {"vin": self.vin, "data": {Signal.NOMINAL_FULL_PACK_ENERGY_KWH: None}},
        )

    def listen_GradeEstimatePercent(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Grade Estimate Percent."""
        self._enable_field(Signal.GRADE_ESTIMATE_PERCENT)
        return self.stream.async_add_listener(
            make_float(Signal.GRADE_ESTIMATE_PERCENT, callback),
            {"vin": self.vin, "data": {Signal.GRADE_ESTIMATE_PERCENT: None}},
        )

    def listen_MaxSpeedToReachDestinationMph(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Max Speed to Reach Destination MPH."""
        self._enable_field(Signal.MAX_SPEED_TO_REACH_DESTINATION_MPH)
        return self.stream.async_add_listener(
            make_float(Signal.MAX_SPEED_TO_REACH_DESTINATION_MPH, callback),
            {
                "vin": self.vin,
                "data": {Signal.MAX_SPEED_TO_REACH_DESTINATION_MPH: None},
            },
        )

    def listen_SoftwareUpdateAvailable(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Software Update Available."""
        self._enable_field(Signal.SOFTWARE_UPDATE_AVAILABLE)
        return self.stream.async_add_listener(
            make_bool(Signal.SOFTWARE_UPDATE_AVAILABLE, callback),
            {"vin": self.vin, "data": {Signal.SOFTWARE_UPDATE_AVAILABLE: None}},
        )

    def listen_SoftwareUpdateInProgress(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Software Update In Progress."""
        self._enable_field(Signal.SOFTWARE_UPDATE_IN_PROGRESS)
        return self.stream.async_add_listener(
            make_bool(Signal.SOFTWARE_UPDATE_IN_PROGRESS, callback),
            {"vin": self.vin, "data": {Signal.SOFTWARE_UPDATE_IN_PROGRESS: None}},
        )

    def listen_RemoteStartActive(
        self, callback: Callable[[bool | None], None]
    ) -> Callable[[], None]:
        """Listen for Remote Start Active."""
        self._enable_field(Signal.REMOTE_START_ACTIVE)
        return self.stream.async_add_listener(
            make_bool(Signal.REMOTE_START_ACTIVE, callback),
            {"vin": self.vin, "data": {Signal.REMOTE_START_ACTIVE: None}},
        )

    def listen_SemiCruiseSpeedLimitMph(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for Semi-truck Cruise Speed Limit MPH."""
        self._enable_field(Signal.SEMI_CRUISE_SPEED_LIMIT_MPH)
        return self.stream.async_add_listener(
            make_float(Signal.SEMI_CRUISE_SPEED_LIMIT_MPH, callback),
            {"vin": self.vin, "data": {Signal.SEMI_CRUISE_SPEED_LIMIT_MPH: None}},
        )

    def _listen_charging(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """Listen for charging starting and ending, from Detailed Charge State.

        Starting/Charging is charging, Disconnected/NoPower/Complete/Stopped is
        not, and any other state (or none) says nothing. Calls back on the
        first state that says either, then only when that changes.
        """
        charging: bool | None = None

        def _update(state: str | None) -> None:
            nonlocal charging
            was_charging = charging
            if state in {"Starting", "Charging"}:
                charging = True
            elif state in {"Disconnected", "NoPower", "Complete", "Stopped"}:
                charging = False
            if charging is not None and charging is not was_charging:
                callback(charging)

        return self.listen_DetailedChargeState(_update)

    def listen_ChargerPower(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for charger power, which arrives as AC or DC power.

        Combines AC Charging Power and DC Charging Power into one value, gated
        by Detailed Charge State. Power is zeroed when charging ends, since
        neither source is reliably reset then.
        """
        power: dict[str, float | None] = {"ac": None, "dc": None}
        charging: bool | None = None
        seen: set[str] = set()

        def _update(key: str, value: float | None) -> None:
            # Power is not reliably reset when a charging session ends
            power[key] = value if charging is not False or value is None else 0
            seen.add(key)
            ac, dc = power["ac"], power["dc"]
            # While charging, a lone zero may precede the other source's
            # restored power; otherwise that source may never report
            if charging and len(seen) < 2 and not (ac or dc):
                return
            seen.update(power)
            callback(dc or (ac if ac is not None else dc))

        def _update_charging(value: bool) -> None:
            nonlocal charging
            charging = value
            # The consumer may hold a restored power that was never streamed here
            if not charging:
                power["ac"] = power["dc"] = 0
                callback(0)

        # Listeners run in registration order, so the charge state is
        # registered first to gate power sent in the same message
        unsub_state = self._listen_charging(_update_charging)
        unsub_ac = self.listen_ACChargingPower(lambda value: _update("ac", value))
        unsub_dc = self.listen_DCChargingPower(lambda value: _update("dc", value))

        def _unsubscribe() -> None:
            unsub_ac()
            unsub_dc()
            unsub_state()

        return _unsubscribe

    def _listen_active_route(
        self,
        listen: Callable[[Callable[[_T | None], None]], Callable[[], None]],
        callback: Callable[[_T | None], None],
    ) -> Callable[[], None]:
        """Listen for a route field, reporting None while no navigation is active.

        After navigation ends Minutes to Arrival goes null, but the car keeps
        the last trip's destination location, arrival energy and traffic delay.
        Reports None once Minutes to Arrival is null, otherwise the value once
        both have been seen.
        """
        value: _T | None = None
        minutes: float | None = None
        value_seen = minutes_seen = changed = False

        def _value_callback(new_value: _T | None) -> None:
            nonlocal value, value_seen, changed
            value, value_seen, changed = new_value, True, True

        def _minutes_callback(new_minutes: float | None) -> None:
            nonlocal minutes, minutes_seen, changed
            minutes, minutes_seen, changed = new_minutes, True, True

        def _event_callback(event: dict[str, Any]) -> None:
            # Registered last, so both fields from one event are applied
            # together rather than briefly reporting a value from a route
            # that just ended
            nonlocal changed
            if not changed:
                return
            changed = False
            if minutes_seen and minutes is None:
                callback(None)
            elif minutes_seen and value_seen:
                callback(value)

        unsubs = (
            listen(_value_callback),
            self.listen_MinutesToArrival(_minutes_callback),
            self.stream.async_add_listener(
                _event_callback, {"vin": self.vin, "data": {}}
            ),
        )

        def _unsubscribe() -> None:
            for unsub in unsubs:
                unsub()

        return _unsubscribe

    def listen_ActiveRouteDestinationLocation(
        self, callback: Callable[[TeslaLocation | None], None]
    ) -> Callable[[], None]:
        """Listen for Destination Location during navigation."""
        return self._listen_active_route(self.listen_DestinationLocation, callback)

    def listen_ActiveRouteTrafficMinutesDelay(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Route Traffic Minutes Delay during navigation."""
        return self._listen_active_route(
            self.listen_RouteTrafficMinutesDelay, callback
        )

    def listen_ActiveRouteExpectedEnergyPercentAtTripArrival(
        self, callback: Callable[[int | None], None]
    ) -> Callable[[], None]:
        """Listen for Expected Energy Percent at Trip Arrival during navigation."""
        return self._listen_active_route(
            self.listen_ExpectedEnergyPercentAtTripArrival, callback
        )

    def listen_ACChargerPower(
        self, callback: Callable[[float | None], None]
    ) -> Callable[[], None]:
        """Listen for AC charger power, zeroed when charging ends.

        AC Charging Power gated by Detailed Charge State, since vehicles do
        not reliably send a final zero.
        """
        charging: bool | None = None

        def _update(value: float | None) -> None:
            callback(value if charging is not False or value is None else 0)

        def _update_charging(value: bool) -> None:
            nonlocal charging
            charging = value
            # The consumer may hold a restored power that was never streamed here
            if not charging:
                callback(0)

        # Listeners run in registration order, so the charge state is
        # registered first to gate power sent in the same message
        unsub_state = self._listen_charging(_update_charging)
        unsub_ac = self.listen_ACChargingPower(_update)

        def _unsubscribe() -> None:
            unsub_ac()
            unsub_state()

        return _unsubscribe


def make_int(
    signal: Signal, callback: Callable[[int | None], None]
) -> Callable[[dict[str, Any]], None]:
    """Listener factory"""

    def typer(event: dict[str, Any]) -> None:
        data = event["data"][signal]
        if isinstance(data, str):
            # Some vehicles still stream string-encoded values even with
            # prefer_typed enabled by default - keep coercing rather than
            # assuming every vehicle is typed.
            data = int(data)
        callback(data)

    return typer


def make_float(
    signal: Signal, callback: Callable[[float | None], None]
) -> Callable[[dict[str, Any]], None]:
    """Listener factory"""

    def typer(event: dict[str, Any]) -> None:
        data = event["data"][signal]
        if isinstance(data, str):
            # Some vehicles still stream string-encoded values even with
            # prefer_typed enabled by default - keep coercing rather than
            # assuming every vehicle is typed.
            data = float(data)
        callback(data)

    return typer


def make_bool(
    signal: Signal, callback: Callable[[bool | None], None]
) -> Callable[[dict[str, Any]], None]:
    """Listener factory"""

    def typer(event: dict[str, Any]) -> None:
        data = event["data"][signal]
        if isinstance(data, str):
            # Some vehicles still stream string-encoded values even with
            # prefer_typed enabled by default - keep coercing rather than
            # assuming every vehicle is typed.
            data = data == "true"
        callback(data)

    return typer


def make_dict(
    signal: Signal, callback: Callable[[dict[str, Any] | None], None]
) -> Callable[[dict[str, Any]], None]:
    """Listener factory"""

    def typer(event: dict[str, Any]) -> None:
        data = event["data"][signal]
        if not isinstance(data, dict):
            data = None
        callback(data)

    return typer


def make_door(
    key: str, callback: Callable[[bool | None], None]
) -> Callable[[dict[str, Any]], None]:
    """Listener factory for one door within DoorState; a null or non-dict DoorState yields None."""

    def typer(event: dict[str, Any]) -> None:
        data = event["data"][Signal.DOOR_STATE]
        callback(data.get(key) if isinstance(data, dict) else None)

    return typer


def make_location(
    signal: Signal, callback: Callable[[TeslaLocation | None], None]
) -> Callable[[dict[str, Any]], None]:
    """Listener factory"""

    def typer(event: dict[str, Any]) -> None:
        data = event["data"][signal]
        if isinstance(data, dict) and "longitude" in data and "latitude" in data:
            callback(
                TeslaLocation(latitude=data["latitude"], longitude=data["longitude"])
            )
        else:
            callback(None)

    return typer


def make_datetime(
    signal: Signal, callback: Callable[[datetime | None], None]
) -> Callable[[dict[str, Any]], None]:
    """Listener factory"""

    def typer(event: dict[str, Any]) -> None:
        data = event["data"][signal]
        if isinstance(data, int):
            try:
                data = datetime.fromtimestamp(data, tz=UTC)
            except ValueError:
                data = None
        callback(data)

    return typer


def _alert_key(alert: dict[str, Any]) -> tuple[str, str]:
    """Identify an alert across batches."""
    return (alert["name"], alert["startedAt"])


def merge(source: dict[Any, Any], destination: dict[Any, Any]) -> dict[Any, Any]:
    for key, value in source.items():
        if isinstance(value, dict):
            node = destination.setdefault(key, {})
            merge(value, node)
        else:
            destination[key] = value

    return destination
