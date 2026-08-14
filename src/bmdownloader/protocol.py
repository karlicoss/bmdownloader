from __future__ import annotations

import struct
from dataclasses import dataclass, field

# BlueMaestro's company identifier and v27 model identifier are defined here:
# https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Models/TempoDisc/TDTempoDisc.m#L10-L19
BLUE_MAESTRO_MANUFACTURER_ID = 0x0133
V27_VERSION = 27
V27_ADVERTISEMENT_LENGTH = 14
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
    header: DownloadHeader
    temperature_c: tuple[float, ...]
    humidity_percent: tuple[float, ...]
    pressure_hpa: tuple[float, ...]

    @property
    def record_count(self) -> int:
        return len(self.temperature_c)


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

        if data == b"~~":  # Observed before the header in v27 downloads.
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
