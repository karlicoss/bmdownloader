from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from .protocol import (
    BLUE_MAESTRO_MANUFACTURER_ID,
    V27_ADVERTISEMENT_LENGTH,
    V27_VERSION,
    V27Advertisement,
    V27Download,
    V27DownloadParser,
)

# BlueMaestro's downloader defines these Nordic UART characteristics and the read-only *logall command:
# https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Utilities/UARTAllDataDownloader/TDUARTAllDataDownloader.m#L14-L26
NUS_RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
NUS_TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
DOWNLOAD_COMMAND = b"*logall"


@dataclass(frozen=True)
class Notification:
    received_at_utc: datetime
    data: bytes


@dataclass(frozen=True)
class LocatedDevice:
    device: BLEDevice
    advertisement: V27Advertisement
    detected_at_utc: datetime


def _matches_selector(*, selector: str, device: BLEDevice, data: AdvertisementData) -> bool:
    normalized_selector = selector.replace(":", "").upper()
    candidates = (device.address, device.name, data.local_name)
    return any(
        candidate is not None and candidate.replace(":", "").upper() == normalized_selector for candidate in candidates
    )


async def locate_v27(*, selector: str, scan_timeout: float) -> LocatedDevice:
    loop = asyncio.get_running_loop()
    found: asyncio.Future[LocatedDevice] = loop.create_future()

    def on_detection(device: BLEDevice, data: AdvertisementData) -> None:
        if found.done() is True:
            return
        if _matches_selector(selector=selector, device=device, data=data) is False:
            return
        manufacturer_data = data.manufacturer_data.get(BLUE_MAESTRO_MANUFACTURER_ID)
        if manufacturer_data is None or len(manufacturer_data) != V27_ADVERTISEMENT_LENGTH:
            return
        if manufacturer_data[0] != V27_VERSION:
            return
        advertisement = V27Advertisement.from_manufacturer_data(manufacturer_data)
        found.set_result(
            LocatedDevice(
                device=device,
                advertisement=advertisement,
                detected_at_utc=datetime.now(tz=UTC),
            )
        )

    scanner = BleakScanner(detection_callback=on_detection, scanning_mode="active")
    await scanner.start()
    try:
        return await asyncio.wait_for(found, timeout=scan_timeout)
    finally:
        await scanner.stop()


async def download_v27(
    *,
    located: LocatedDevice,
    notifications: list[Notification],
    download_timeout: float,
) -> V27Download:
    parser = V27DownloadParser()
    complete = asyncio.Event()
    disconnected = asyncio.Event()
    failed = asyncio.Event()
    last_reported_count = 0
    parser_error: AssertionError | None = None

    def on_disconnect(_: BleakClient) -> None:
        disconnected.set()

    def on_notification(_: BleakGATTCharacteristic, data: bytearray) -> None:
        nonlocal last_reported_count, parser_error
        payload = bytes(data)
        notifications.append(Notification(received_at_utc=datetime.now(tz=UTC), data=payload))
        try:
            parser.feed(payload)
        except AssertionError as error:
            parser_error = error
            failed.set()
            return
        if parser.value_count >= last_reported_count + 500:
            last_reported_count = parser.value_count
            print(f"Received {parser.value_count} sensor values...")
        if parser.done is True:
            complete.set()

    async with BleakClient(located.device, disconnected_callback=on_disconnect) as client:
        await client.start_notify(NUS_TX_UUID, on_notification)
        await client.write_gatt_char(NUS_RX_UUID, DOWNLOAD_COMMAND, response=True)

        complete_task = asyncio.create_task(complete.wait())
        disconnected_task = asyncio.create_task(disconnected.wait())
        failed_task = asyncio.create_task(failed.wait())
        done, pending = await asyncio.wait(
            {complete_task, disconnected_task, failed_task},
            timeout=download_timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        assert len(done) > 0, f"download timed out after {download_timeout:.0f} seconds"
        if parser_error is not None:
            raise parser_error
        assert parser.done is True, "device disconnected before the download terminator"
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(disconnected.wait(), timeout=5)

    return parser.result()


def write_csv(
    *,
    path: Path,
    download: V27Download,
    interval_seconds: int,
    detected_at_utc: datetime,
) -> None:
    first_timestamp = detected_at_utc - timedelta(seconds=(download.record_count - 1) * interval_seconds)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["index", "timestamp_utc", "temperature_c", "humidity_percent", "pressure_hpa"])
        for index, (temperature, humidity, pressure) in enumerate(
            zip(
                download.temperature_c,
                download.humidity_percent,
                download.pressure_hpa,
                strict=True,
            )
        ):
            timestamp = first_timestamp + timedelta(seconds=index * interval_seconds)
            writer.writerow(
                [
                    index,
                    timestamp.isoformat(),
                    f"{temperature:.1f}",
                    f"{humidity:.1f}",
                    f"{pressure:.1f}",
                ]
            )


def write_raw_capture(
    *,
    path: Path,
    notifications: Sequence[Notification],
    metadata: dict[str, Any],
) -> None:
    with path.open("w", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "metadata", **metadata}, sort_keys=True) + "\n")
        for index, notification in enumerate(notifications):
            record = {
                "type": "notification",
                "index": index,
                "received_at_utc": notification.received_at_utc.isoformat(),
                "data_hex": notification.data.hex(),
            }
            stream.write(json.dumps(record, sort_keys=True) + "\n")


def read_raw_capture(*, path: Path) -> tuple[dict[str, Any], list[Notification]]:
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(records) > 1
    metadata = records[0]
    assert metadata.pop("type") == "metadata", metadata
    notifications = [
        Notification(
            received_at_utc=datetime.fromisoformat(record["received_at_utc"]),
            data=bytes.fromhex(record["data_hex"]),
        )
        for record in records[1:]
    ]
    return metadata, notifications


def parse_raw_capture(*, notifications: Sequence[Notification]) -> V27Download:
    parser = V27DownloadParser()
    for notification in notifications:
        parser.feed(notification.data)
    return parser.result()


async def run(
    *,
    selector: str,
    scan_timeout: float,
    download_timeout: float,
    notifications: list[Notification],
    located_sink: list[LocatedDevice],
) -> tuple[LocatedDevice, V27Download]:
    print(f"Scanning for {selector}...")
    located = await locate_v27(selector=selector, scan_timeout=scan_timeout)
    located_sink.append(located)
    advertisement = located.advertisement
    print(
        f"Found {located.device.name or selector} at {located.device.address}: "
        f"v27, battery {advertisement.battery_percent}%, "
        f"interval {advertisement.interval_seconds}s, logs {advertisement.log_count}"
    )
    print("Connecting and requesting all stored logs (read-only)...")
    download = await download_v27(
        located=located,
        notifications=notifications,
        download_timeout=download_timeout,
    )
    return located, download


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download stored data from a BlueMaestro Tempo Disc v27.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--device", help="BLE name or address")
    source.add_argument("--raw-input", type=Path, help="parse an existing .raw.jsonl capture")
    parser.add_argument("--output", type=Path, help="CSV destination")
    parser.add_argument("--scan-timeout", type=float, default=20)
    parser.add_argument("--download-timeout", type=float, default=900)
    parser.add_argument(
        "--interval-seconds",
        type=int,
        help="logging interval for a raw capture without advertisement metadata",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)

    if args.raw_input is not None:
        output_path = args.output or args.raw_input.with_suffix("").with_suffix(".csv")
        raw_metadata, raw_notifications = read_raw_capture(path=args.raw_input)
        download = parse_raw_capture(notifications=raw_notifications)
        advertisement_data = raw_metadata.get("advertisement")
        interval_seconds = args.interval_seconds
        if interval_seconds is None and advertisement_data is not None:
            interval_seconds = advertisement_data["interval_seconds"]
        assert interval_seconds is not None, "pass --interval-seconds for this capture"
        detected_at = raw_notifications[0].received_at_utc
        write_csv(
            path=output_path,
            download=download,
            interval_seconds=interval_seconds,
            detected_at_utc=detected_at,
        )
        print(f"Wrote {download.record_count} records to {output_path}")
        return

    assert args.device is not None
    timestamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
    output_path = args.output or Path(f"{args.device}-{timestamp}.csv")
    raw_path = output_path.with_suffix(".raw.jsonl")

    notifications: list[Notification] = []
    located_sink: list[LocatedDevice] = []

    try:
        located, download = asyncio.run(
            run(
                selector=args.device,
                scan_timeout=args.scan_timeout,
                download_timeout=args.download_timeout,
                notifications=notifications,
                located_sink=located_sink,
            )
        )
    finally:
        metadata: dict[str, Any] = {"device_selector": args.device}
        if len(located_sink) == 1:
            located_for_metadata = located_sink[0]
            metadata.update(
                {
                    "device_address": located_for_metadata.device.address,
                    "advertisement": asdict(located_for_metadata.advertisement),
                    "detected_at_utc": located_for_metadata.detected_at_utc.isoformat(),
                }
            )
        write_raw_capture(path=raw_path, notifications=notifications, metadata=metadata)

    write_csv(
        path=output_path,
        download=download,
        interval_seconds=located.advertisement.interval_seconds,
        detected_at_utc=located.detected_at_utc,
    )
    print(f"Wrote {download.record_count} records to {output_path}")
    print(f"Wrote the exact BLE notification capture to {raw_path}")
    print("CSV timestamps are inferred from the scan time and the advertised logging interval.")


if __name__ == "__main__":
    main()
