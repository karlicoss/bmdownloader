# bmdownloader

Download the stored history from a BlueMaestro Tempo Disc v27 over Bluetooth Low Energy.
The downloader only sends `*logall`; it does not alter settings or clear data.

Protocol constants and framing were validated against BlueMaestro's public v27 iOS SDK:
[`TDUARTAllDataDownloader.m`](https://github.com/BlueMaestro/IOS-Tempo-Utility-App-SDK/blob/Device-27/TempoDisc/TempoDisc/Utilities/UARTAllDataDownloader/TDUARTAllDataDownloader.m).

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

The command writes:

- a CSV containing temperature, humidity, and pressure;
- a `.raw.jsonl` sidecar containing every exact BLE notification.

The raw capture is retained even if parsing or validation fails.

An existing capture can be parsed without reconnecting to the device:

```shell
uv run bmdownloader --raw-input capture.raw.jsonl --interval-seconds 60 --output readings.csv
```

`--interval-seconds` is only needed for captures made before advertisement metadata was added.

## Timestamps

Tempo Disc log records do not contain individual timestamps. The CSV infers them by treating the advertisement scan time as the newest record time and stepping backwards by the advertised logging interval. Independent downloads can therefore assign different timestamps to the same readings.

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
