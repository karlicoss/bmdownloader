# bmdownloader

Download the stored history from a BlueMaestro device over Bluetooth Low Energy.
The downloader sends one read-only command, `*logall` (v27) or `logall` (v41, v42, v43); it does not alter settings or clear data.

Supported devices:

| Version | Product | Readings | Protocol reference |
| --- | --- | --- | --- |
| v27 | Tempo Disc / Disc Mini 4-in-1 | temperature, humidity, pressure | [v27 iOS SDK](https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/Device-27/TempoDisc/TempoDisc/Utilities/UARTAllDataDownloader/TDUARTAllDataDownloader.m) |
| v41 (untested) | Disc Maxi Temp with Alerts (`disc-maxi-alerts-001`) | temperature | [Device API](https://bluemaestro.com/developer) |
| v42 | Disc Maxi 3-in-1 with Alerts (`disc-maxi-alerts-003`) | temperature, humidity | [Device API](https://bluemaestro.com/developer) |
| v43 (untested) | Disc Maxi 4-in-1 with Alerts (`disc-maxi-alerts-004`) | temperature, humidity, pressure | [Device API](https://bluemaestro.com/developer) |

Dew point is not in the CSV, but you can calculate it from the temperature and humidity.

For v41 and v43, check the CSV timestamps before relying on them: the last row should match the device's current reading. If the first row matches it, the timestamps are reversed.

## Usage

Install dependencies and download the device identified by its advertised name:

```shell
uv sync
uv run bmdownloader --device A1B2C3D4 --output readings.csv
```

The selector can also be its BLE address:

```shell
uv run bmdownloader --device AA:BB:CC:DD:EE:FF --output readings.csv
```

On macOS, use the advertised name or the 8-character device ID of a v41, v42, or v43 device, because macOS replaces BLE addresses with UUIDs.

The command writes:

- a CSV containing the device's readings;
- a `.raw.jsonl` sidecar containing every exact BLE notification.

The raw capture is retained even if parsing or validation fails.

An existing capture can be parsed without reconnecting to the device:

```shell
uv run bmdownloader --raw-input capture.raw.jsonl --interval-seconds 60 --output readings.csv
```

`--interval-seconds` is only needed for captures made before advertisement metadata was added.

## Timestamps

Log records do not contain individual timestamps. The CSV infers them by stepping backwards from the newest record time by the advertised logging interval. The newest record time depends on the version:

- v27: the advertisement scan time.
- v41, v42, v43: the download start time minus the age of the newest record.

Independent downloads can therefore assign different timestamps to the same readings.

## Tests

```shell
tox -e ruff
tox -e format
tox -e tests
tox -e mypy
tox -e ty
```

Tests live next to the package modules under `src/bmdownloader`, following the pymplate project layout.
The `.ci/run` entry point is for GitHub Actions; use the direct tox commands for local development.
