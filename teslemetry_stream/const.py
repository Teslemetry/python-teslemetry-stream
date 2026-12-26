from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from functools import cached_property
from typing import Any


class IntEnum(int, Enum):
    """Integer Enum"""


class StrEnum(str, Enum):
    """String Enum"""


class Key(StrEnum):
    """Topics available in Fleet Telemetry streams"""

    VIN = "vin"
    DATA = "data"
    ALERTS = "alerts"
    ERRORS = "errors"
    VEHICLE_DATA = "vehicle_data"
    STATE = "state"
    CONFIG = "config"
    STATUS = "status"
    NETWORK_INTERFACE = "networkInterface"
    SITE_ID = "site_id"
    LIVE_STATUS = "live_status"
    SITE_INFO = "site_info"
    IS_CACHE = "isCache"
    CREATED_AT = "createdAt"
    DATE = "date"
    ID = "id"
    PRODUCT_TYPE = "product_type"
    TOPIC = "topic"
    URL = "url"
    TOTALS = "totals"
    TARIFF_CONTENT_V2 = "tariff_content_v2"
    #: The provenance dict of an ingested event (see `Metadata`).
    METADATA = "metadata"
    #: The server event naming the region a vin's cursors count on; not
    #: related to METADATA.
    VEHICLE_METADATA = "vehicle_metadata"


class Metadata(StrEnum):
    """Conventional keys inside an ingested event's `metadata` dict.

    The dict is open ended by design, so a new key can be added without a
    format break; these are the ones every source is expected to speak.
    """

    #: Where the observation came from, e.g. "bluetooth". Provenance is
    #: recorded so it stays visible, never so the library can rank sources.
    SOURCE = "source"
    #: The wire value before any translation, kept because collapsing it to
    #: the streamed type (e.g. any-unlocked-is-unlocked) discards fidelity.
    RAW = "raw"


# Tracks https://api.teslemetry.com/fields.json. It may lag that list: the config
# API drops a retired field and names it in `ignoredFields` instead of failing
# the request.
class Signal(StrEnum):
    """Signals available in Fleet Telemetry streams"""

    AC_CHARGING_ENERGY_IN = "ACChargingEnergyIn"
    AC_CHARGING_POWER = "ACChargingPower"
    AUTO_SEAT_CLIMATE_LEFT = "AutoSeatClimateLeft"
    AUTO_SEAT_CLIMATE_RIGHT = "AutoSeatClimateRight"
    AUTOMATIC_BLIND_SPOT_CAMERA = "AutomaticBlindSpotCamera"
    AUTOMATIC_EMERGENCY_BRAKING_OFF = "AutomaticEmergencyBrakingOff"
    BMS_STATE = "BMSState"
    BATTERY_HEATER_ON = "BatteryHeaterOn"
    BATTERY_LEVEL = "BatteryLevel"
    BLIND_SPOT_COLLISION_WARNING_CHIME = "BlindSpotCollisionWarningChime"
    BMS_FULL_CHARGE_COMPLETE = "BmsFullchargecomplete"
    BRAKE_PEDAL = "BrakePedal"
    BRAKE_PEDAL_POS = "BrakePedalPos"
    BRICK_SOC_MIN_PERCENT = "BrickSocMinPercent"
    BRICK_VOLTAGE_MAX = "BrickVoltageMax"
    BRICK_VOLTAGE_MIN = "BrickVoltageMin"
    CABIN_OVERHEAT_PROTECTION_MODE = "CabinOverheatProtectionMode"
    CABIN_OVERHEAT_PROTECTION_TEMPERATURE_LIMIT = (
        "CabinOverheatProtectionTemperatureLimit"
    )
    CAR_TYPE = "CarType"
    CENTER_DISPLAY = "CenterDisplay"
    CHARGE_AMPS = "ChargeAmps"
    CHARGE_CURRENT_REQUEST = "ChargeCurrentRequest"
    CHARGE_CURRENT_REQUEST_MAX = "ChargeCurrentRequestMax"
    CHARGE_ENABLE_REQUEST = "ChargeEnableRequest"
    CHARGE_LIMIT_SOC = "ChargeLimitSoc"
    CHARGE_PORT = "ChargePort"
    CHARGE_PORT_COLD_WEATHER_MODE = "ChargePortColdWeatherMode"
    CHARGE_PORT_DOOR_OPEN = "ChargePortDoorOpen"
    CHARGE_PORT_LATCH = "ChargePortLatch"
    CHARGE_RATE_MILE_PER_HOUR = "ChargeRateMilePerHour"
    CHARGE_STATE = "ChargeState"
    CHARGER_PHASES = "ChargerPhases"
    CHARGER_VOLTAGE = "ChargerVoltage"
    CHARGING_CABLE_TYPE = "ChargingCableType"
    CLIMATE_KEEPER_MODE = "ClimateKeeperMode"
    CLIMATE_SEAT_COOLING_FRONT_LEFT = "ClimateSeatCoolingFrontLeft"
    CLIMATE_SEAT_COOLING_FRONT_RIGHT = "ClimateSeatCoolingFrontRight"
    CRUISE_FOLLOW_DISTANCE = "CruiseFollowDistance"
    CRUISE_SET_SPEED = "CruiseSetSpeed"
    CURRENT_LIMIT_MPH = "CurrentLimitMph"
    DC_CHARGING_ENERGY_IN = "DCChargingEnergyIn"
    DC_CHARGING_POWER = "DCChargingPower"
    DCDC_ENABLE = "DCDCEnable"
    DEFROST_FOR_PRECONDITIONING = "DefrostForPreconditioning"
    DEFROST_MODE = "DefrostMode"
    DESTINATION_LOCATION = "DestinationLocation"
    DESTINATION_NAME = "DestinationName"
    DETAILED_CHARGE_STATE = "DetailedChargeState"
    DI_AXLE_SPEED_F = "DiAxleSpeedF"
    DI_AXLE_SPEED_R = "DiAxleSpeedR"
    DI_AXLE_SPEED_REL = "DiAxleSpeedREL"
    DI_AXLE_SPEED_RER = "DiAxleSpeedRER"
    DI_HEATSINK_TF = "DiHeatsinkTF"
    DI_HEATSINK_TR = "DiHeatsinkTR"
    DI_HEATSINK_TREL = "DiHeatsinkTREL"
    DI_HEATSINK_TRER = "DiHeatsinkTRER"
    DI_INVERTER_TF = "DiInverterTF"
    DI_INVERTER_TR = "DiInverterTR"
    DI_INVERTER_TREL = "DiInverterTREL"
    DI_INVERTER_TRER = "DiInverterTRER"
    DI_MOTOR_CURRENT_F = "DiMotorCurrentF"
    DI_MOTOR_CURRENT_R = "DiMotorCurrentR"
    DI_MOTOR_CURRENT_REL = "DiMotorCurrentREL"
    DI_MOTOR_CURRENT_RER = "DiMotorCurrentRER"
    DI_SLAVE_TORQUE_CMD = "DiSlaveTorqueCmd"
    DI_STATE_F = "DiStateF"
    DI_STATE_R = "DiStateR"
    DI_STATE_REL = "DiStateREL"
    DI_STATE_RER = "DiStateRER"
    DI_STATOR_TEMP_F = "DiStatorTempF"
    DI_STATOR_TEMP_R = "DiStatorTempR"
    DI_STATOR_TEMP_REL = "DiStatorTempREL"
    DI_STATOR_TEMP_RER = "DiStatorTempRER"
    DI_TORQUE_ACTUAL_F = "DiTorqueActualF"
    DI_TORQUE_ACTUAL_R = "DiTorqueActualR"
    DI_TORQUE_ACTUAL_REL = "DiTorqueActualREL"
    DI_TORQUE_ACTUAL_RER = "DiTorqueActualRER"
    DI_TORQUEMOTOR = "DiTorquemotor"
    DI_V_BAT_F = "DiVBatF"
    DI_V_BAT_R = "DiVBatR"
    DI_V_BAT_REL = "DiVBatREL"
    DI_V_BAT_RER = "DiVBatRER"
    DOOR_STATE = "DoorState"
    DRIVE_RAIL = "DriveRail"
    DRIVER_SEAT_BELT = "DriverSeatBelt"
    DRIVER_SEAT_OCCUPIED = "DriverSeatOccupied"
    EFFICIENCY_PACKAGE = "EfficiencyPackage"
    EMERGENCY_LANE_DEPARTURE_AVOIDANCE = "EmergencyLaneDepartureAvoidance"
    ENERGY_REMAINING = "EnergyRemaining"
    EST_BATTERY_RANGE = "EstBatteryRange"
    ESTIMATED_HOURS_TO_CHARGE_TERMINATION = "EstimatedHoursToChargeTermination"
    EUROPE_VEHICLE = "EuropeVehicle"
    EXPECTED_ENERGY_PERCENT_AT_TRIP_ARRIVAL = "ExpectedEnergyPercentAtTripArrival"
    EXTERIOR_COLOR = "ExteriorColor"
    FAST_CHARGER_PRESENT = "FastChargerPresent"
    FAST_CHARGER_TYPE = "FastChargerType"
    FD_WINDOW = "FdWindow"
    FORWARD_COLLISION_WARNING = "ForwardCollisionWarning"
    FP_WINDOW = "FpWindow"
    GEAR = "Gear"
    GPS_ACCURACY_METERS = "GpsAccuracyMeters"
    GPS_HEADING = "GpsHeading"
    GPS_STATE = "GpsState"
    GRADE_ESTIMATE_PERCENT = "GradeEstimatePercent"
    GUEST_MODE_ENABLED = "GuestModeEnabled"
    GUEST_MODE_MOBILE_ACCESS_STATE = "GuestModeMobileAccessState"
    HOMELINK_DEVICE_COUNT = "HomelinkDeviceCount"
    HOMELINK_NEARBY = "HomelinkNearby"
    HVAC_AC_ENABLED = "HvacACEnabled"
    HVAC_AUTO_MODE = "HvacAutoMode"
    HVAC_FAN_SPEED = "HvacFanSpeed"
    HVAC_FAN_STATUS = "HvacFanStatus"
    HVAC_LEFT_TEMPERATURE_REQUEST = "HvacLeftTemperatureRequest"
    HVAC_POWER = "HvacPower"
    HVAC_RIGHT_TEMPERATURE_REQUEST = "HvacRightTemperatureRequest"
    HVAC_STEERING_WHEEL_HEAT_AUTO = "HvacSteeringWheelHeatAuto"
    HVAC_STEERING_WHEEL_HEAT_LEVEL = "HvacSteeringWheelHeatLevel"
    HVIL = "Hvil"
    IDEAL_BATTERY_RANGE = "IdealBatteryRange"
    INSIDE_TEMP = "InsideTemp"
    ISOLATION_RESISTANCE = "IsolationResistance"
    LANE_DEPARTURE_AVOIDANCE = "LaneDepartureAvoidance"
    LATERAL_ACCELERATION = "LateralAcceleration"
    LIFETIME_ENERGY_CHARGED_KWH = "LifetimeEnergyChargedKwh"
    LIFETIME_ENERGY_GAINED_REGEN = "LifetimeEnergyGainedRegen"
    LIFETIME_ENERGY_USED = "LifetimeEnergyUsed"
    LIFETIME_ENERGY_USED_DRIVE = "LifetimeEnergyUsedDrive"
    LIGHTS_HAZARDS_ACTIVE = "LightsHazardsActive"
    LIGHTS_HIGH_BEAMS = "LightsHighBeams"
    LIGHTS_TURN_SIGNAL = "LightsTurnSignal"
    LOCATED_AT_FAVORITE = "LocatedAtFavorite"
    LOCATED_AT_HOME = "LocatedAtHome"
    LOCATED_AT_WORK = "LocatedAtWork"
    LOCATION = "Location"
    LOCKED = "Locked"
    LONGITUDINAL_ACCELERATION = "LongitudinalAcceleration"
    MAX_SPEED_TO_REACH_DESTINATION_MPH = "MaxSpeedToReachDestinationMph"
    MEDIA_AUDIO_VOLUME = "MediaAudioVolume"
    MEDIA_AUDIO_VOLUME_INCREMENT = "MediaAudioVolumeIncrement"
    MEDIA_AUDIO_VOLUME_MAX = "MediaAudioVolumeMax"
    MEDIA_NOW_PLAYING_ALBUM = "MediaNowPlayingAlbum"
    MEDIA_NOW_PLAYING_ARTIST = "MediaNowPlayingArtist"
    MEDIA_NOW_PLAYING_DURATION = "MediaNowPlayingDuration"
    MEDIA_NOW_PLAYING_ELAPSED = "MediaNowPlayingElapsed"
    MEDIA_NOW_PLAYING_STATION = "MediaNowPlayingStation"
    MEDIA_NOW_PLAYING_TITLE = "MediaNowPlayingTitle"
    MEDIA_PLAYBACK_SOURCE = "MediaPlaybackSource"
    MEDIA_PLAYBACK_STATUS = "MediaPlaybackStatus"
    MILES_TO_ARRIVAL = "MilesToArrival"
    MINUTES_TO_ARRIVAL = "MinutesToArrival"
    MODULE_TEMP_MAX = "ModuleTempMax"
    MODULE_TEMP_MIN = "ModuleTempMin"
    NOMINAL_FULL_PACK_ENERGY_KWH = "NominalFullPackEnergyKwh"
    NOT_ENOUGH_POWER_TO_HEAT = "NotEnoughPowerToHeat"
    NUM_BRICK_VOLTAGE_MAX = "NumBrickVoltageMax"
    NUM_BRICK_VOLTAGE_MIN = "NumBrickVoltageMin"
    NUM_MODULE_TEMP_MAX = "NumModuleTempMax"
    NUM_MODULE_TEMP_MIN = "NumModuleTempMin"
    ODOMETER = "Odometer"
    OFFROAD_LIGHTBAR_PRESENT = "OffroadLightbarPresent"
    ORIGIN_LOCATION = "OriginLocation"
    OUTSIDE_TEMP = "OutsideTemp"
    PACK_CURRENT = "PackCurrent"
    PACK_VOLTAGE = "PackVoltage"
    PAIRED_PHONE_KEY_AND_KEY_FOB_QTY = "PairedPhoneKeyAndKeyFobQty"
    PASSENGER_SEAT_BELT = "PassengerSeatBelt"
    PEDAL_POSITION = "PedalPosition"
    PIN_TO_DRIVE_ENABLED = "PinToDriveEnabled"
    POWERSHARE_HOURS_LEFT = "PowershareHoursLeft"
    POWERSHARE_INSTANTANEOUS_POWER_KW = "PowershareInstantaneousPowerKW"
    POWERSHARE_STATUS = "PowershareStatus"
    POWERSHARE_STOP_REASON = "PowershareStopReason"
    POWERSHARE_TYPE = "PowershareType"
    PRECONDITIONING_ENABLED = "PreconditioningEnabled"
    RATED_RANGE = "RatedRange"
    RD_WINDOW = "RdWindow"
    REAR_DEFROST_ENABLED = "RearDefrostEnabled"
    REAR_DISPLAY_HVAC_ENABLED = "RearDisplayHvacEnabled"
    REAR_SEAT_HEATERS = "RearSeatHeaters"
    REMOTE_START_ACTIVE = "RemoteStartActive"
    REMOTE_START_ENABLED = "RemoteStartEnabled"
    RIGHT_HAND_DRIVE = "RightHandDrive"
    ROOF_COLOR = "RoofColor"
    ROUTE_LAST_UPDATED = "RouteLastUpdated"
    ROUTE_LINE = "RouteLine"
    ROUTE_TRAFFIC_MINUTES_DELAY = "RouteTrafficMinutesDelay"
    RP_WINDOW = "RpWindow"
    SCHEDULED_CHARGING_MODE = "ScheduledChargingMode"
    SCHEDULED_CHARGING_PENDING = "ScheduledChargingPending"
    SCHEDULED_CHARGING_START_TIME = "ScheduledChargingStartTime"
    SCHEDULED_DEPARTURE_TIME = "ScheduledDepartureTime"
    SEAT_HEATER_LEFT = "SeatHeaterLeft"
    SEAT_HEATER_REAR_CENTER = "SeatHeaterRearCenter"
    SEAT_HEATER_REAR_LEFT = "SeatHeaterRearLeft"
    SEAT_HEATER_REAR_RIGHT = "SeatHeaterRearRight"
    SEAT_HEATER_RIGHT = "SeatHeaterRight"
    SEAT_VENT_ENABLED = "SeatVentEnabled"
    SELF_DRIVING_MILES_SINCE_RESET = "SelfDrivingMilesSinceReset"
    SEMITRUCK_PASSENGER_SEAT_FOLD_POSITION = "SemitruckPassengerSeatFoldPosition"
    SEMITRUCK_TPMS_PRESSURE_RE1L0 = "SemitruckTpmsPressureRe1L0"
    SEMITRUCK_TPMS_PRESSURE_RE1L1 = "SemitruckTpmsPressureRe1L1"
    SEMITRUCK_TPMS_PRESSURE_RE1R0 = "SemitruckTpmsPressureRe1R0"
    SEMITRUCK_TPMS_PRESSURE_RE1R1 = "SemitruckTpmsPressureRe1R1"
    SEMITRUCK_TPMS_PRESSURE_RE2L0 = "SemitruckTpmsPressureRe2L0"
    SEMITRUCK_TPMS_PRESSURE_RE2L1 = "SemitruckTpmsPressureRe2L1"
    SEMITRUCK_TPMS_PRESSURE_RE2R0 = "SemitruckTpmsPressureRe2R0"
    SEMITRUCK_TPMS_PRESSURE_RE2R1 = "SemitruckTpmsPressureRe2R1"
    SEMITRUCK_TRACTOR_PARK_BRAKE_STATUS = "SemitruckTractorParkBrakeStatus"
    SEMITRUCK_TRAILER_PARK_BRAKE_STATUS = "SemitruckTrailerParkBrakeStatus"
    SEMI_CRUISE_SPEED_LIMIT_MPH = "SemiCruiseSpeedLimitMph"
    SENTRY_MODE = "SentryMode"
    SERVICE_MODE = "ServiceMode"
    SETTING_24_HOUR_TIME = "Setting24HourTime"
    SETTING_CHARGE_UNIT = "SettingChargeUnit"
    SETTING_DISTANCE_UNIT = "SettingDistanceUnit"
    SETTING_TEMPERATURE_UNIT = "SettingTemperatureUnit"
    SETTING_TIRE_PRESSURE_UNIT = "SettingTirePressureUnit"
    SOC = "Soc"
    SOFTWARE_UPDATE_AVAILABLE = "SoftwareUpdateAvailable"
    SOFTWARE_UPDATE_DOWNLOAD_PERCENT_COMPLETE = "SoftwareUpdateDownloadPercentComplete"
    SOFTWARE_UPDATE_EXPECTED_DURATION_MINUTES = "SoftwareUpdateExpectedDurationMinutes"
    SOFTWARE_UPDATE_INSTALLATION_PERCENT_COMPLETE = (
        "SoftwareUpdateInstallationPercentComplete"
    )
    SOFTWARE_UPDATE_IN_PROGRESS = "SoftwareUpdateInProgress"
    SOFTWARE_UPDATE_SCHEDULED_START_TIME = "SoftwareUpdateScheduledStartTime"
    SOFTWARE_UPDATE_VERSION = "SoftwareUpdateVersion"
    SPEED_LIMIT_MODE = "SpeedLimitMode"
    SPEED_LIMIT_WARNING = "SpeedLimitWarning"
    SUNROOF_INSTALLED = "SunroofInstalled"
    SUPERCHARGER_SESSION_TRIP_PLANNER = "SuperchargerSessionTripPlanner"
    TIME_TO_FULL_CHARGE = "TimeToFullCharge"
    TONNEAU_OPEN_PERCENT = "TonneauOpenPercent"
    TONNEAU_POSITION = "TonneauPosition"
    TONNEAU_TENT_MODE = "TonneauTentMode"
    TPMS_HARD_WARNINGS = "TpmsHardWarnings"
    TPMS_LAST_SEEN_PRESSURE_TIME_FL = "TpmsLastSeenPressureTimeFl"
    TPMS_LAST_SEEN_PRESSURE_TIME_FR = "TpmsLastSeenPressureTimeFr"
    TPMS_LAST_SEEN_PRESSURE_TIME_RL = "TpmsLastSeenPressureTimeRl"
    TPMS_LAST_SEEN_PRESSURE_TIME_RR = "TpmsLastSeenPressureTimeRr"
    TPMS_PRESSURE_FL = "TpmsPressureFl"
    TPMS_PRESSURE_FR = "TpmsPressureFr"
    TPMS_PRESSURE_RL = "TpmsPressureRl"
    TPMS_PRESSURE_RR = "TpmsPressureRr"
    TPMS_SOFT_WARNINGS = "TpmsSoftWarnings"
    TRIM = "Trim"
    VALET_MODE_ENABLED = "ValetModeEnabled"
    VEHICLE_NAME = "VehicleName"
    VEHICLE_SPEED = "VehicleSpeed"
    VERSION = "Version"
    WHEEL_TYPE = "WheelType"
    WIPER_HEAT_ENABLED = "WiperHeatEnabled"
    MILES_SINCE_RESET = "MilesSinceReset"


class Alert(StrEnum):
    """Alerts available in Fleet Telemetry streams"""

    CUSTOMER = "Customer"
    SERVICE = "Service"
    SERVICE_FIX = "ServiceFix"


class State(StrEnum):
    """States available in Fleet Telemetry streams"""

    ONLINE = "online"
    OFFLINE = "offline"
    ASLEEP = "asleep"


class NetworkInterface(StrEnum):
    """Network interfaces available in Fleet Telemetry streams"""

    WIFI = "wifi"
    CELLULAR = "cellular"


class Status(StrEnum):
    """Statuses available in Fleet Telemetry streams"""

    CONNECTED = "CONNECTED"
    DISCONNECTED = "DISCONNECTED"


class ProductType(StrEnum):
    """Product types carried by the uniform refresh-notification schema."""

    ENERGY_SITE = "energy_site"


class RefreshTopic(StrEnum):
    """Topics carried by the uniform refresh-notification schema."""

    ENERGY_TOTALS = "energy_totals"


class SseTopic(StrEnum):
    """Exact SSE wire event names selectable via `TeslemetryStream(topics=...)`.

    Mirrors the api's closed `SSE_TOPICS` set (`src/lib/sseTopics.ts`) - a
    name here must match the server's allowlist exactly, since the server
    validates `topics` and 400s on anything it does not recognize.
    """

    STATE = "state"
    DATA = "data"
    ALERTS = "alerts"
    ERRORS = "errors"
    CONNECTIVITY = "connectivity"
    VEHICLE_DATA = "vehicle_data"
    CONFIG = "config"
    LIVE_STATUS = "live_status"
    SITE_INFO = "site_info"
    TARIFF_CONTENT_V2 = "tariff_content_v2"
    ENERGY_TOTALS = "energy_totals"
    WALL_CONNECTOR_TOTALS = "wall_connector_totals"
    CREDITS = "credits"


# The presets are flat lists per product kind, not split by whether a topic has a
# connect-time snapshot: that is server behaviour this library does not encode.

#: Convenience preset - every vehicle topic. Expands client-side to exact
#: wire names; passing this to `TeslemetryStream(topics=...)` is equivalent
#: to legacy-all for a vehicle connection, minus energy/account topics.
SSE_VEHICLE_TOPICS: tuple[SseTopic, ...] = (
    SseTopic.STATE,
    SseTopic.DATA,
    SseTopic.ALERTS,
    SseTopic.ERRORS,
    SseTopic.CONNECTIVITY,
    SseTopic.VEHICLE_DATA,
    SseTopic.CONFIG,
)

#: Convenience preset - every energy site topic.
SSE_ENERGY_TOPICS: tuple[SseTopic, ...] = (
    SseTopic.LIVE_STATUS,
    SseTopic.SITE_INFO,
    SseTopic.TARIFF_CONTENT_V2,
    SseTopic.ENERGY_TOTALS,
    SseTopic.WALL_CONNECTOR_TOTALS,
)

#: Convenience preset - every account-wide topic.
SSE_ACCOUNT_TOPICS: tuple[SseTopic, ...] = (SseTopic.CREDITS,)

#: Convenience preset - every known topic, equivalent to omitting `topics`.
SSE_ALL_TOPICS: tuple[SseTopic, ...] = (
    *SSE_VEHICLE_TOPICS,
    *SSE_ENERGY_TOPICS,
    *SSE_ACCOUNT_TOPICS,
)


@dataclass
class EnergyHistoryTotals:
    """Cumulative per-type totals from a refreshed energy_totals document.

    Mirrors the api's `ENERGY_HISTORY_TOTAL_FIELDS` (same names, same
    order): each field sums that quantity across the polled day's
    time_series. For a valid, non-empty day the server sends 0 for a field
    that never appeared in any period; a field is `None` only when the
    whole day is empty or malformed.
    """

    solar_energy_exported: float | None
    generator_energy_exported: float | None
    grid_energy_imported: float | None
    grid_services_energy_imported: float | None
    grid_services_energy_exported: float | None
    grid_energy_exported_from_solar: float | None
    grid_energy_exported_from_generator: float | None
    grid_energy_exported_from_battery: float | None
    battery_energy_exported: float | None
    battery_energy_imported_from_grid: float | None
    battery_energy_imported_from_solar: float | None
    battery_energy_imported_from_generator: float | None
    consumer_energy_imported_from_grid: float | None
    consumer_energy_imported_from_solar: float | None
    consumer_energy_imported_from_battery: float | None
    consumer_energy_imported_from_generator: float | None
    total_home_usage: float | None
    total_battery_charge: float | None
    total_battery_discharge: float | None
    total_solar_generation: float | None
    total_grid_energy_exported: float | None

    @classmethod
    def from_dict(cls, data: dict[str, float | None]) -> EnergyHistoryTotals:
        """Build from the event's `totals` dict."""
        return cls(**{field: data.get(field) for field in cls.__dataclass_fields__})


def parse_created_at(created_at: str) -> datetime:
    """Parse a stream `createdAt` string into an aware UTC datetime.

    Same wire format (and precision) as `stream.py`'s own `createdAt`
    parsing, just returned as a `datetime` instead of epoch milliseconds.
    """
    main, _, fraction = created_at.partition(".")
    dt = datetime.strptime(main, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return dt.replace(microsecond=int(fraction[:3] or 0) * 1000) if fraction else dt


@dataclass
class EnergyTotalsEvent:
    """A refreshed `energy_totals` notification.

    Wraps the cumulative `totals` with the metadata needed to place them in
    time: `date` is the site-local day the totals belong to, passed through
    exactly as sent - the server's day boundary is site-local, so this must
    never be reinterpreted in the client's own timezone. `created_at` is
    derived from the latest period end. `is_cache` is `True` only for the
    connect-time snapshot delivery.
    """

    date: str
    created_at: datetime
    is_cache: bool
    totals: EnergyHistoryTotals

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnergyTotalsEvent:
        """Build from the event's top-level dict."""
        return cls(
            date=data[Key.DATE],
            created_at=parse_created_at(data[Key.CREATED_AT]),
            is_cache=bool(data.get(Key.IS_CACHE, False)),
            totals=EnergyHistoryTotals.from_dict(data[Key.TOTALS]),
        )


def is_energy_totals(totals: dict[str, Any]) -> bool:
    """Tell an `energy_totals` payload from a `wall_connector_totals` one.

    Both events share the `{id, date, createdAt, isCache?, totals}` envelope
    and the decoded event carries no topic name, so the `totals` keys decide:
    `energy_totals` always carries the fixed `EnergyHistoryTotals` names
    (null when the day is empty), while `wall_connector_totals` is keyed by
    Wall Connector DIN and may be empty.
    """
    # A new topic with this envelope needs its own payload discriminator.
    return any(field in totals for field in EnergyHistoryTotals.__dataclass_fields__)


@dataclass
class WallConnectorTotalsEvent:
    """A `wall_connector_totals` notification.

    `totals` maps Wall Connector DIN to Wh delivered on `date`; a Wall
    Connector with no session that day is absent. `date` is the
    installation-local day, passed through exactly as sent - never
    reinterpreted in the client's own timezone. Key updates by
    `(site_id, din, date)` and use `created_at` to reject an older replay.
    `is_cache` is `True` only for the connect-time snapshot, which may be
    an earlier date.
    """

    date: str
    created_at: datetime
    is_cache: bool
    totals: dict[str, float]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WallConnectorTotalsEvent:
        """Build from the event's top-level dict."""
        return cls(
            date=data[Key.DATE],
            created_at=parse_created_at(data[Key.CREATED_AT]),
            is_cache=bool(data.get(Key.IS_CACHE, False)),
            totals=dict(data[Key.TOTALS]),
        )


@dataclass
class CreditsEvent:
    """A credits accounting event.

    `quota` is carried through as the server sends it rather than typed
    field-by-field - every observed payload has shipped it empty, so there
    is no evidence yet of what it contains when populated.
    """

    type: str
    cost: int
    name: str
    balance: int
    quota: dict[str, Any]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CreditsEvent:
        """Build from the event's `credits` dict."""
        return cls(
            type=data["type"],
            cost=data["cost"],
            name=data["name"],
            balance=data["balance"],
            quota=data.get("quota", {}),
        )


@dataclass
class TeslaLocation:
    """Location data"""

    latitude: float
    longitude: float


@dataclass
class TeslaDoors:
    """Door data"""

    DriverFront: bool
    PassengerFront: bool
    DriverRear: bool
    PassengerRear: bool
    TrunkFront: bool
    TrunkRear: bool


# The value tables below are maintained by hand against the proto enum
# descriptors of the `tesla-protocol` package rather than derived at runtime:
# it brings protobuf and googleapis-common-protos, too heavy for static string
# lists, and consumers such as Home Assistant integrations are sensitive to
# protobuf pinning. tests/test_enum_tables.py pins the drift-prone tables for a
# manual re-check; it is not a live comparison.
class TeslemetryEnum:
    """Helper class to handle options for protobuf enums."""

    prefix: str
    options: list[str]
    values: list[str]

    def __init__(self, prefix: str, options: list[str]) -> None:
        """Create a new options list."""
        self.prefix = prefix
        self.options = options
        self.values = [f"{prefix}{option}" for option in options]

    def get(self, value: Any, default: str | None = None) -> str | None:
        """Get the value if it is a valid option."""
        if isinstance(value, str):
            option = value.replace(self.prefix, "")
            if option in self.options:
                return option
        return default

    def lower(self, value: Any, default: str | None = None) -> str | None:
        """Get the value if it is a valid option."""
        if isinstance(value, str):
            option = value.replace(self.prefix, "")
            if option in self.options:
                return option.lower()
        return default

    def upper(self, value: Any, default: str | None = None) -> str | None:
        """Get the value if it is a valid option."""
        if isinstance(value, str):
            option = value.replace(self.prefix, "")
            if option in self.options:
                return option.upper()
        return default

    @cached_property
    def hass_options(self) -> list[str]:
        """Get options in lower case excluding 'Unknown'."""
        return [option.lower() for option in self.options if option != "Unknown"]

    @cached_property
    def lower_options(self) -> list[str]:
        """Get all options in lower case."""
        return [option.lower() for option in self.options]

    @cached_property
    def upper_options(self) -> list[str]:
        """Get all options in upper case."""
        return [option.upper() for option in self.options]


# This isnt a real Enum, and doesnt match the proto.
# Tesla has deprecated this field
ChargeState = TeslemetryEnum(
    "ChargeState",
    [
        "Idle",
        "ClearFaults",
        "Enable",
        "QualifyLineConfig",
        "Shutdown",
        "Startup",
        "SystemConfig",
        "WaitForLineVoltage",
    ],
)

DetailedChargeState = TeslemetryEnum(
    "DetailedChargeState",
    [
        "Unknown",
        "Disconnected",
        "NoPower",
        "Starting",
        "Charging",
        "Complete",
        "Stopped",
        "Calibrating",
    ],
)

ShiftState = TeslemetryEnum(
    "ShiftState", ["Unknown", "Invalid", "P", "R", "N", "D", "SNA"]
)

FollowDistance = TeslemetryEnum(
    "FollowDistance", ["Unknown", "1", "2", "3", "4", "5", "6", "7"]
)

ForwardCollisionSensitivity = TeslemetryEnum(
    "ForwardCollisionSensitivity", ["Unknown", "Off", "Late", "Average", "Early"]
)

GuestModeMobileAccess = TeslemetryEnum(
    "GuestModeMobileAccess",
    [
        "Unknown",
        "Init",
        "NotAuthenticated",
        "Authenticated",
        "AbortedDriving",
        "AbortedUsingRemoteStart",
        "AbortedUsingBLEKeys",
        "AbortedValetMode",
        "AbortedGuestModeOff",
        "AbortedDriveAuthTimeExceeded",
        "AbortedNoDataReceived",
        "RequestingFromMothership",
        "RequestingFromAuthD",
        "AbortedFetchFailed",
        "AbortedBadDataReceived",
        "ShowingQRCode",
        "SwipedAway",
        "DismissedQRCodeExpired",
        "SucceededPairedNewBLEKey",
    ],
)

LaneAssistLevel = TeslemetryEnum(
    "LaneAssistLevel", ["Unknown", "None", "Warning", "Assist"]
)

ScheduledChargingMode = TeslemetryEnum(
    "ScheduledChargingMode", ["Unknown", "Off", "StartAt", "DepartBy"]
)

SentryModeState = TeslemetryEnum(
    "SentryModeState", ["Unknown", "Off", "Idle", "Armed", "Aware", "Panic", "Quiet"]
)

SpeedAssistLevel = TeslemetryEnum(
    "SpeedAssistLevel", ["Unknown", "None", "Display", "Chime"]
)

BMSState = TeslemetryEnum(
    "BMSState",
    [
        "Unknown",
        "Standby",
        "Drive",
        "Support",
        "Charge",
        "FEIM",
        "ClearFault",
        "Fault",
        "Weld",
        "Test",
        "SNA",
    ],
)

# Unused
BuckleStatus = TeslemetryEnum(
    "BuckleStatus", ["Unknown", "Unlatched", "Latched", "Faulted", "SNA"]
)

CarType = TeslemetryEnum(
    "CarType",
    [
        "Unknown",
        "ModelS",
        "ModelX",
        "Model3",
        "ModelY",
        "SemiTruck",
        "Cybertruck",
        "SemiTruckV2",
        "Cybercab",
    ],
)

ChargePort = TeslemetryEnum("ChargePort", ["Unknown", "US", "EU", "GB", "CCS"])

ChargePortLatch = TeslemetryEnum(
    "ChargePortLatch", ["Unknown", "SNA", "Disengaged", "Engaged", "Blocking"]
)

DriveInverterState = TeslemetryEnum(
    "DriveInverterState",
    ["Unknown", "Unavailable", "Standby", "Fault", "Abort", "Enable"],
)

HvilStatus = TeslemetryEnum("HvilStatus", ["Unknown", "Fault", "OK"])

WindowState = TeslemetryEnum(
    "WindowState", ["Unknown", "Closed", "PartiallyOpen", "Opened"]
)

SeatFoldPosition = TeslemetryEnum(
    "SeatFoldPosition",
    ["Unknown", "SNA", "Faulted", "NotConfigured", "Folded", "Unfolded"],
)

TractorAirStatus = TeslemetryEnum(
    "TractorAirStatus",
    [
        "Unknown",
        "NotAvailable",
        "Error",
        "Charged",
        "BuildingPressureIntermediate",
        "ExhaustingPressureIntermediate",
        "Exhausted",
    ],
)

TrailerAirStatus = TeslemetryEnum(
    "TrailerAirStatus",
    [
        "Unknown",
        "SNA",
        "Invalid",
        "BobtailMode",
        "Charged",
        "BuildingPressureIntermediate",
        "ExhaustingPressureIntermediate",
        "Exhausted",
    ],
)

HvacAutoModeState = TeslemetryEnum("HvacAutoModeState", ["Unknown", "On", "Override"])

CabinOverheatProtectionModeState = TeslemetryEnum(
    "CabinOverheatProtectionModeState", ["Unknown", "Off", "On", "FanOnly"]
)

ClimateOverheatProtectionTempLimit = TeslemetryEnum(
    "ClimateOverheatProtectionTempLimit", ["Unknown", "High", "Medium", "Low"]
)

DefrostModeState = TeslemetryEnum(
    "DefrostModeState", ["Unknown", "Off", "Normal", "Max", "AutoDefog"]
)

ClimateKeeperModeState = TeslemetryEnum(
    "ClimateKeeperModeState", ["Unknown", "Off", "On", "Dog", "Party"]
)

HvacPowerState = TeslemetryEnum(
    "HvacPowerState", ["Unknown", "Off", "On", "Precondition", "OverheatProtect"]
)

FastCharger = TeslemetryEnum(
    "FastCharger",
    [
        "Unknown",
        "Supercharger",
        "CHAdeMO",
        "GB",
        "ACSingleWireCAN",
        "Combo",
        "MCSingleWireCAN",
        "Other",
        "SNA",
    ],
)

CableType = TeslemetryEnum(
    "CableType", ["Unknown", "IEC", "SAE", "GB_AC", "GB_DC", "SNA"]
)

TonneauTentModeState = TeslemetryEnum(
    "TonneauTentModeState", ["Unknown", "Inactive", "Moving", "Failed", "Active"]
)

TonneauPositionState = TeslemetryEnum(
    "TonneauPositionState",
    ["Unknown", "Invalid", "Closed", "PartiallyOpen", "FullyOpen"],
)

PowershareState = TeslemetryEnum(
    "PowershareState",
    [
        "Unknown",
        "Inactive",
        "Handshaking",
        "Init",
        "Enabled",
        "EnabledReconnectingSoon",
        "Stopped",
    ],
)

PowershareStopReasonStatus = TeslemetryEnum(
    "PowershareStopReasonStatus",
    [
        "Unknown",
        "None",
        "SOCTooLow",
        "Retry",
        "Fault",
        "User",
        "Reconnecting",
        "Authentication",
    ],
)

PowershareTypeStatus = TeslemetryEnum(
    "PowershareTypeStatus", ["Unknown", "None", "Load", "Home"]
)

DisplayState = TeslemetryEnum(
    "DisplayState",
    [
        "Unknown",
        "Off",
        "Dim",
        "Accessory",
        "On",
        "Driving",
        "Charging",
        "Lock",
        "Sentry",
        "Dog",
        "Entertainment",
    ],
)

DistanceUnit = TeslemetryEnum("DistanceUnit", ["Unknown", "Miles", "Kilometers"])

TemperatureUnit = TeslemetryEnum(
    "TemperatureUnit", ["Unknown", "Fahrenheit", "Celsius"]
)

PressureUnit = TeslemetryEnum("PressureUnit", ["Unknown", "Psi", "Bar"])

ChargeUnitPreference = TeslemetryEnum("ChargeUnit", ["Unknown", "Distance", "Percent"])

SunroofInstalledState = TeslemetryEnum(
    "SunroofInstalledState",
    ["Unknown", "NotInstalled", "Gen1Installed", "Gen2Installed"],
)

TurnSignalState = TeslemetryEnum(
    "TurnSignalState", ["Unknown", "Off", "Left", "Right", "Both"]
)

MediaStatus = TeslemetryEnum("MediaStatus", ["Unknown", "Stopped", "Playing", "Paused"])
