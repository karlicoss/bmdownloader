from __future__ import annotations

import asyncio
import struct
import tempfile
import unittest
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from bmdownloader.cli import DeviceNotFoundError, Notification, locate_device, main, write_raw_capture
from bmdownloader.protocol import BLUE_MAESTRO_MANUFACTURER_ID

V42_MANUFACTURER_DATA = bytes.fromhex("2a645802000058030000d4c3b2a130c20c4a08")
RECEIVED_AT = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


class FakeScanner:
    def __init__(
        self, *, detection_callback: Callable[[BLEDevice, AdvertisementData], None], scanning_mode: str
    ) -> None:
        self.detection_callback = detection_callback
        self.scanning_mode = scanning_mode

    async def start(self) -> None:
        device = BLEDevice(address="00000000-0000-0000-0000-000000000001", name="Pantry", details=None)
        data = AdvertisementData(
            local_name="Pantry",
            manufacturer_data={BLUE_MAESTRO_MANUFACTURER_ID: V42_MANUFACTURER_DATA},
            service_data={},
            service_uuids=[],
            tx_power=None,
            rssi=-80,
            platform_data=(),
        )
        self.detection_callback(device, data)

    async def stop(self) -> None:
        pass


@patch("bmdownloader.cli.BleakScanner", FakeScanner)
class LocateDeviceTest(unittest.TestCase):
    def test_find_v42_by_name_or_device_id(self) -> None:
        for selector in ("Pantry", "A1B2C3D4", "a1:b2:c3:d4"):
            with self.subTest(selector=selector):
                located = asyncio.run(locate_device(selector=selector, scan_timeout=1))
                assert located.model.version == 42

    def test_list_seen_devices_when_not_found(self) -> None:
        with pytest.raises(DeviceNotFoundError) as raised:
            asyncio.run(locate_device(selector="Garage", scan_timeout=0.01))

        assert "Garage was not found" in str(raised.value)
        assert "Pantry (v42, device ID A1B2C3D4)" in str(raised.value)


class RawCaptureTest(unittest.TestCase):
    def convert_to_csv(self, *, metadata: dict[str, object], chunks: list[bytes]) -> list[str]:
        with tempfile.TemporaryDirectory() as directory:
            raw_path = Path(directory) / "capture.raw.jsonl"
            csv_path = Path(directory) / "capture.csv"
            notifications = [
                Notification(received_at_utc=RECEIVED_AT + timedelta(seconds=index), data=chunk)
                for index, chunk in enumerate(chunks)
            ]
            write_raw_capture(path=raw_path, notifications=notifications, metadata=metadata)
            main(["--raw-input", str(raw_path), "--interval-seconds", "60", "--output", str(csv_path)])
            return csv_path.read_text(encoding="utf-8").splitlines()

    def test_v42_timestamps_subtract_newest_record_age_from_download_start(self) -> None:
        lines = self.convert_to_csv(
            metadata={"version": 42},
            chunks=[struct.pack("<hhhh", 3202, 2113, 3213, 2116), b",,", b"2|90000|80000|0|0|", b".."],
        )

        assert lines == [
            "index,timestamp_utc,temperature_c,humidity_percent",
            "0,2026-01-01T11:58:50+00:00,32.13,21.16",
            "1,2026-01-01T11:59:50+00:00,32.02,21.13",
        ]

    def test_capture_without_version_is_v27(self) -> None:
        header = struct.pack(">HHHHBBHHc", 0, 2, 2, 2, 1, 0, 0, 0, b":")
        lines = self.convert_to_csv(
            metadata={},
            chunks=[
                header,
                bytes.fromhex("0010fff6") + b",,",
                bytes.fromhex("01f40258") + b",,",
                bytes.fromhex("27742788") + b".",
            ],
        )

        assert lines == [
            "index,timestamp_utc,temperature_c,humidity_percent,pressure_hpa",
            "0,2026-01-01T11:59:00+00:00,1.6,50.0,1010.0",
            "1,2026-01-01T12:00:00+00:00,-1.0,60.0,1012.0",
        ]


if __name__ == "__main__":
    unittest.main()
