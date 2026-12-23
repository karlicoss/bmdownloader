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
    DEVICE_MODELS,
    V27_VERSION,
    Advertisement,
    DeviceModel,
    Download,
    find_device_model,
)

# BlueMaestro's downloader defines these Nordic UART characteristics:
# https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/f9fa41302b7974fb6d7f533a66bf9407f67387aa/TempoDisc/TempoDisc/Utilities/UARTAllDataDownloader/TDUARTAllDataDownloader.m#L14-L26
NUS_RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
NUS_TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
# Exceed Bleak's 10-second default, because connecting to a v42 device was observed to take longer.
CONNECT_TIMEOUT_SECONDS = 60


class DeviceNotFoundError(Exception):
    pass


@dataclass(frozen=True)
class Notification:
    received_at_utc: datetime
    data: bytes


@dataclass(frozen=True)
class LocatedDevice:
    device: BLEDevice
    model: DeviceModel
    advertisement: Advertisement
    detected_at_utc: datetime


def _matches_selector(*, selector: str, candidates: Sequence[str | None]) -> bool:
    normalized_selector = selector.replace(":", "").upper()
    return any(
        candidate is not None and candidate.replace(":", "").upper() == normalized_selector for candidate in candidates
    )


def _not_found_message(*, selector: str, scan_timeout: float, seen_devices: Sequence[str]) -> str:
    seen = "\n".join(f"  {device}" for device in seen_devices) or "  none"
    return (
        f"{selector} was not found within {scan_timeout:g} seconds.\n"
        f"BlueMaestro devices seen:\n{seen}\n"
        "Move the device closer, close other apps that are connected to it, or raise --scan-timeout."
    )


async def locate_device(*, selector: str, scan_timeout: float) -> LocatedDevice:
    loop = asyncio.get_running_loop()
    found: asyncio.Future[LocatedDevice] = loop.create_future()
    seen_devices: dict[str, str] = {}

    def on_detection(device: BLEDevice, data: AdvertisementData) -> None:
        if found.done() is True:
            return
        manufacturer_data = data.manufacturer_data.get(BLUE_MAESTRO_MANUFACTURER_ID)
        if manufacturer_data is None:
            return
        name = data.local_name or device.name or device.address
        model = find_device_model(manufacturer_data)
        if model is None:
            seen_devices.setdefault(device.address, f"{name} (unsupported advertisement {manufacturer_data.hex()})")
            return
        advertisement = model.parse_advertisement(manufacturer_data)
        device_id = advertisement.device_id
        seen_devices[device.address] = (
            f"{name} (v{model.version}{'' if device_id is None else f', device ID {device_id}'})"
        )
        candidates = (device.address, device.name, data.local_name, device_id)
        if _matches_selector(selector=selector, candidates=candidates) is False:
            return
        found.set_result(
            LocatedDevice(
                device=device,
                model=model,
                advertisement=advertisement,
                detected_at_utc=datetime.now(tz=UTC),
            )
        )

    scanner = BleakScanner(detection_callback=on_detection, scanning_mode="active")
    await scanner.start()
    try:
        return await asyncio.wait_for(found, timeout=scan_timeout)
    except TimeoutError as error:
        message = _not_found_message(
            selector=selector, scan_timeout=scan_timeout, seen_devices=list(seen_devices.values())
        )
        raise DeviceNotFoundError(message) from error
    finally:
        await scanner.stop()


async def download_logs(
    *,
    located: LocatedDevice,
    notifications: list[Notification],
    download_timeout: float,
) -> Download:
    parser = located.model.create_parser()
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

    async with BleakClient(
        located.device, disconnected_callback=on_disconnect, timeout=CONNECT_TIMEOUT_SECONDS
    ) as client:
        await client.start_notify(NUS_TX_UUID, on_notification)
        await client.write_gatt_char(NUS_RX_UUID, located.model.download_command, response=True)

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


def newest_record_time(
    *, download: Download, notifications: Sequence[Notification], detected_at_utc: datetime
) -> datetime:
    if download.newest_record_age is None:
        return detected_at_utc
    # Subtract from the first notification, not the last: the device reports the age at the end of the download,
    #   but v42 was observed to measure it at the start, and a full download lasts several seconds.
    return notifications[0].received_at_utc - download.newest_record_age


def write_csv(
    *,
    path: Path,
    download: Download,
    interval_seconds: float,
    newest_record_at_utc: datetime,
) -> None:
    first_timestamp = newest_record_at_utc - timedelta(seconds=(download.record_count - 1) * interval_seconds)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["index", "timestamp_utc", *download.columns])
        for index, values in enumerate(zip(*download.columns.values(), strict=True)):
            timestamp = first_timestamp + timedelta(seconds=index * interval_seconds)
            writer.writerow(
                [index, timestamp.isoformat(), *(f"{value:.{download.decimal_places}f}" for value in values)]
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


def parse_raw_capture(*, model: DeviceModel, notifications: Sequence[Notification]) -> Download:
    parser = model.create_parser()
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
) -> tuple[LocatedDevice, Download]:
    print(f"Scanning for {selector} for up to {scan_timeout:g} seconds...")
    located = await locate_device(selector=selector, scan_timeout=scan_timeout)
    located_sink.append(located)
    advertisement = located.advertisement
    print(
        f"Found {located.device.name or selector} at {located.device.address}: "
        f"v{located.model.version}, battery {advertisement.battery_percent}%, "
        f"interval {advertisement.interval_seconds:g}s, logs {advertisement.log_count}"
    )
    print("Connecting and requesting all stored logs (read-only)...")
    download = await download_logs(
        located=located,
        notifications=notifications,
        download_timeout=download_timeout,
    )
    return located, download


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download stored data from a BlueMaestro v27, v41, v42, or v43 device."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--device", help="BLE name, BLE address, or device ID (v41, v42, v43)")
    source.add_argument("--raw-input", type=Path, help="parse an existing .raw.jsonl capture")
    parser.add_argument("--output", type=Path, help="CSV destination")
    parser.add_argument("--scan-timeout", type=float, default=60)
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
        # Default to v27, because captures made before v42 support do not record a version.
        model = DEVICE_MODELS[raw_metadata.get("version", V27_VERSION)]
        download = parse_raw_capture(model=model, notifications=raw_notifications)
        advertisement_data = raw_metadata.get("advertisement")
        interval_seconds = args.interval_seconds
        if interval_seconds is None and advertisement_data is not None:
            interval_seconds = advertisement_data["interval_seconds"]
        assert interval_seconds is not None, "pass --interval-seconds for this capture"
        write_csv(
            path=output_path,
            download=download,
            interval_seconds=interval_seconds,
            newest_record_at_utc=newest_record_time(
                download=download,
                notifications=raw_notifications,
                detected_at_utc=raw_notifications[0].received_at_utc,
            ),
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
    except DeviceNotFoundError as error:
        raise SystemExit(str(error)) from error
    finally:
        metadata: dict[str, Any] = {"device_selector": args.device}
        if len(located_sink) == 1:
            located_for_metadata = located_sink[0]
            metadata.update(
                {
                    "device_address": located_for_metadata.device.address,
                    "version": located_for_metadata.model.version,
                    "advertisement": asdict(located_for_metadata.advertisement),
                    "detected_at_utc": located_for_metadata.detected_at_utc.isoformat(),
                }
            )
        write_raw_capture(path=raw_path, notifications=notifications, metadata=metadata)

    write_csv(
        path=output_path,
        download=download,
        interval_seconds=located.advertisement.interval_seconds,
        newest_record_at_utc=newest_record_time(
            download=download, notifications=notifications, detected_at_utc=located.detected_at_utc
        ),
    )
    print(f"Wrote {download.record_count} records to {output_path}")
    print(f"Wrote the exact BLE notification capture to {raw_path}")
    print(
        "CSV timestamps are inferred by stepping backwards from the newest record by the advertised logging interval."
    )


if __name__ == "__main__":
    main()
