from __future__ import annotations

import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import ClassVar

# BlueMaestro's company identifier and v27 model identifier are defined here:
# https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Models/TempoDisc/TDTempoDisc.m#L10-L19
BLUE_MAESTRO_MANUFACTURER_ID = 0x0133
V27_VERSION = 27
V27_ADVERTISEMENT_LENGTH = 14
V42_VERSION = 42
V42_ADVERTISEMENT_LENGTH = 19
V42_TRAILER_SEPARATOR = b",,"
V42_TERMINATOR = b".."
# BlueMaestro documents this marker as an incomplete transmission to ignore: https://bluemaestro.com/developer
INCOMPLETE_TRANSMISSION_MARKER = b"~~"
# BlueMaestro's v27 downloader advances through temperature, humidity, then pressure:
# https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Utilities/UARTAllDataDownloader/TDUARTAllDataDownloader.m#L255-L291
V27_SENSOR_NAMES = ("temperature_c", "humidity_percent", "pressure_hpa")


@dataclass(frozen=True)
class V27Advertisement:
    battery_percent: int
    interval_seconds: int
    log_count: int
    temperature_c: float
    humidity_percent: float
    pressure_hpa: float
    mode: int
    breach_count: int

    @property
    def device_id(self) -> None:
        """None, because v27 advertisements do not contain a device ID."""
        return

    @classmethod
    def from_manufacturer_data(cls, data: bytes) -> V27Advertisement:
        # Bleak exposes the company identifier as the manufacturer_data mapping key, so data starts at the model byte.
        # https://bleak.readthedocs.io/en/stable/backends/index.html#bleak.backends.scanner.AdvertisementData.manufacturer_data
        # BlueMaestro's parser documents the v27 fields and tenths scaling here:
        # https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Models/TempoDisc/TDTempoDisc.m#L266-L292
        # The remaining payload is:
        #   model:u8, battery:u8, interval:u16be, log_count:u16be (called intervalCounter by the SDK), temperature:i16be/10,
        #   humidity:i16be/10, pressure:i16be/10, mode:u8, breach_count:u8.
        assert len(data) == V27_ADVERTISEMENT_LENGTH, data.hex()
        version, battery, interval, log_count, temperature, humidity, pressure, mode, breaches = struct.unpack(
            ">BBHHhhhBB", data
        )
        assert version == V27_VERSION, version
        assert interval > 0, interval
        return cls(
            battery_percent=battery,
            interval_seconds=interval,
            log_count=log_count,
            temperature_c=temperature / 10,
            humidity_percent=humidity / 10,
            pressure_hpa=pressure / 10,
            mode=mode,
            breach_count=breaches,
        )


@dataclass(frozen=True)
class V42Advertisement:
    battery_percent: int
    interval_seconds: float
    log_count: int
    device_id: str
    flags: int
    temperature_c: float
    humidity_percent: float

    @classmethod
    def from_manufacturer_data(cls, data: bytes) -> V42Advertisement:
        # BlueMaestro documents the v42 fields, little-endian byte order, and hundredths scaling in sections 3.4 and 3.5:
        # https://bluemaestro.com/developer
        # The payload after the company identifier is:
        #   model:u8, battery:u8, interval:u32le/10, log_count:u32le,
        #   device_id:u8[4] in reversed order (called MAC Address by BlueMaestro), flags:u8,
        #   temperature:i16le/100, humidity:i16le/100.
        assert len(data) == V42_ADVERTISEMENT_LENGTH, data.hex()
        version, battery, interval, log_count, reversed_device_id, flags, temperature, humidity = struct.unpack(
            "<BBII4sBhh", data
        )
        assert version == V42_VERSION, version
        assert interval > 0, interval
        return cls(
            battery_percent=battery,
            interval_seconds=interval / 10,
            log_count=log_count,
            device_id=reversed_device_id[::-1].hex().upper(),
            flags=flags,
            temperature_c=temperature / 100,
            humidity_percent=humidity / 100,
        )


@dataclass(frozen=True)
class DownloadHeader:
    log_pointer: int
    records_needed: int
    global_log_count: int
    record_size: int
    mode: int
    alarm_flag: int
    alarm_1_value: int
    alarm_2_value: int

    @classmethod
    def from_bytes(cls, data: bytes) -> DownloadHeader:
        # BlueMaestro's *logall parser names these fields and uses ':' as the header terminator:
        # https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Utilities/UARTAllDataDownloader/TDUARTAllDataDownloader.m#L119-L140
        # The 14 bytes before ':' are laid out as:
        #   log_pointer:u16, records_needed:u16, global_log_count:u16, record_size:u16,
        #   mode:u8, alarm_flag:u8, alarm_1_value:u16, alarm_2_value:u16.
        # The SDK's final alarm-value indices appear to include the ':' byte, so its placement here is inferred from the preceding fields and total length.
        assert len(data) == 15, data.hex()
        assert data[-1:] == b":", data.hex()
        values = struct.unpack(">HHHHBBHH", data[:-1])
        return cls(*values)


@dataclass(frozen=True)
class V27Download:
    decimal_places: ClassVar[int] = 1

    header: DownloadHeader
    temperature_c: tuple[float, ...]
    humidity_percent: tuple[float, ...]
    pressure_hpa: tuple[float, ...]

    @property
    def record_count(self) -> int:
        return len(self.temperature_c)

    @property
    def columns(self) -> Mapping[str, tuple[float, ...]]:
        return {
            "temperature_c": self.temperature_c,
            "humidity_percent": self.humidity_percent,
            "pressure_hpa": self.pressure_hpa,
        }

    @property
    def newest_record_age(self) -> None:
        """None, because v27 downloads do not contain the age of the newest record."""
        return


@dataclass(frozen=True)
class V42Download:
    """Records ordered from oldest to newest."""

    decimal_places: ClassVar[int] = 2

    temperature_c: tuple[float, ...]
    humidity_percent: tuple[float, ...]
    newest_record_age: timedelta

    @property
    def record_count(self) -> int:
        return len(self.temperature_c)

    @property
    def columns(self) -> Mapping[str, tuple[float, ...]]:
        return {"temperature_c": self.temperature_c, "humidity_percent": self.humidity_percent}


@dataclass
class V27DownloadParser:
    sensor_index: int = 0
    header: DownloadHeader | None = None
    values: list[list[float]] = field(default_factory=lambda: [[], [], []])
    done: bool = False

    @property
    def current_sensor(self) -> str:
        return V27_SENSOR_NAMES[self.sensor_index]

    @property
    def value_count(self) -> int:
        return sum(len(values) for values in self.values)

    def feed(self, data: bytes) -> None:
        assert self.done is False, data.hex()
        assert len(data) > 0

        if data == INCOMPLETE_TRANSMISSION_MARKER:  # Observed before the header in v27 downloads.
            return

        if len(data) == 15 and data[-1:] == b":":
            assert self.sensor_index == 0, self.sensor_index
            assert self.header is None, self.header
            self.header = DownloadHeader.from_bytes(data)
            assert self.header.record_size == 2, self.header
            return

        assert self.header is not None, data.hex()

        offset = 0
        while offset < len(data):
            # BlueMaestro's parser uses ',,' between sensor channels, '.' after the last channel,
            #   two-byte big-endian signed samples, and divides readings by 10:
            # https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Utilities/UARTAllDataDownloader/TDUARTAllDataDownloader.m#L176-L241
            if self.sensor_index < 2 and data[offset : offset + 2] == b",,":
                self._finish_current_sensor()
                assert set(data[offset + 2 :]).issubset({0}), data.hex()
                return

            if self.sensor_index == 2 and data[offset : offset + 1] == b".":
                self._finish_current_sensor()
                self.done = True
                assert set(data[offset + 1 :]).issubset({0}), data.hex()
                return

            sample = data[offset : offset + 2]
            assert len(sample) == 2, data.hex()
            raw_value = int.from_bytes(sample, byteorder="big", signed=True)
            self.values[self.sensor_index].append(raw_value / 10)
            offset += 2

    def result(self) -> V27Download:
        assert self.done is True
        assert self.header is not None
        counts = tuple(len(values) for values in self.values)
        assert counts[0] == counts[1] == counts[2], counts
        return V27Download(
            header=self.header,
            temperature_c=tuple(self.values[0]),
            humidity_percent=tuple(self.values[1]),
            pressure_hpa=tuple(self.values[2]),
        )

    def _finish_current_sensor(self) -> None:
        assert self.header is not None
        actual_count = len(self.values[self.sensor_index])
        assert actual_count == self.header.records_needed, (
            self.current_sensor,
            actual_count,
            self.header,
        )
        if self.sensor_index < 2:
            self.sensor_index += 1


@dataclass
class V42DownloadParser:
    received: bytearray = field(default_factory=bytearray)

    @property
    def done(self) -> bool:
        return self.received.endswith(V42_TERMINATOR) and V42_TRAILER_SEPARATOR in self.received

    @property
    def value_count(self) -> int:
        records_data, _, _ = self.received.partition(V42_TRAILER_SEPARATOR)
        return len(records_data) // 2

    def feed(self, data: bytes) -> None:
        assert self.done is False, data.hex()
        assert len(data) > 0

        if data == INCOMPLETE_TRANSMISSION_MARKER:
            return
        self.received += data

    def result(self) -> V42Download:
        assert self.done is True
        # BlueMaestro documents the records as temperature:i16le/100, humidity:i16le/100, and '..' as the terminator:
        # https://bluemaestro.com/developer
        # The newest-first record order and this ASCII trailer are undocumented. Both were observed in v42 downloads,
        #   and the trailer field names are inferred:
        #   ,,record_count|uptime_ms|newest_record_uptime_ms|0|0|..
        records_data, _, trailer = bytes(self.received).partition(V42_TRAILER_SEPARATOR)
        record_count, uptime_ms, newest_record_uptime_ms = (int(value) for value in trailer.split(b"|")[:3])
        assert len(records_data) == record_count * 4, (len(records_data), trailer)
        assert uptime_ms >= newest_record_uptime_ms, trailer

        oldest_first = list(struct.iter_unpack("<hh", records_data))[::-1]
        return V42Download(
            temperature_c=tuple(temperature / 100 for temperature, _ in oldest_first),
            humidity_percent=tuple(humidity / 100 for _, humidity in oldest_first),
            newest_record_age=timedelta(milliseconds=uptime_ms - newest_record_uptime_ms),
        )


type Advertisement = V27Advertisement | V42Advertisement
type Download = V27Download | V42Download
type DownloadParser = V27DownloadParser | V42DownloadParser


@dataclass(frozen=True)
class DeviceModel:
    version: int
    advertisement_length: int
    parse_advertisement: Callable[[bytes], Advertisement]
    download_command: bytes
    create_parser: Callable[[], DownloadParser]


DEVICE_MODELS = {
    model.version: model
    for model in (
        # BlueMaestro's v27 downloader defines the read-only *logall command:
        # https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Utilities/UARTAllDataDownloader/TDUARTAllDataDownloader.m#L14-L26
        DeviceModel(
            version=V27_VERSION,
            advertisement_length=V27_ADVERTISEMENT_LENGTH,
            parse_advertisement=V27Advertisement.from_manufacturer_data,
            download_command=b"*logall",
            create_parser=V27DownloadParser,
        ),
        # BlueMaestro documents the v42 logall command without the asterisk: https://bluemaestro.com/developer
        DeviceModel(
            version=V42_VERSION,
            advertisement_length=V42_ADVERTISEMENT_LENGTH,
            parse_advertisement=V42Advertisement.from_manufacturer_data,
            download_command=b"logall",
            create_parser=V42DownloadParser,
        ),
    )
}


def find_device_model(manufacturer_data: bytes) -> DeviceModel | None:
    """Return None when the version is unsupported or the length does not match that version's advertisement."""
    model = DEVICE_MODELS.get(manufacturer_data[0]) if len(manufacturer_data) > 0 else None
    if model is None or len(manufacturer_data) != model.advertisement_length:
        return None
    return model
