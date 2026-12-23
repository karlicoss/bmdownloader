from __future__ import annotations

import struct
import unittest
from datetime import timedelta

import pytest

from bmdownloader.protocol import (
    MODERN_SENSORS,
    ModernAdvertisement,
    ModernDownloadParser,
    V27Advertisement,
    V27DownloadParser,
    find_device_model,
)


def header(*, records: int) -> bytes:
    return struct.pack(">HHHHBBHHc", 0, records, records, 2, 1, 0, 0, 0, b":")


class V27AdvertisementTest(unittest.TestCase):
    def test_parse_observed_packet(self) -> None:
        data = bytes.fromhex("1b64003c17700117018327810100")

        advertisement = V27Advertisement.from_manufacturer_data(data)

        assert advertisement.battery_percent == 100
        assert advertisement.interval_seconds == 60
        assert advertisement.log_count == 6000
        assert advertisement.temperature_c == 27.9
        assert advertisement.humidity_percent == 38.7
        assert advertisement.pressure_hpa == 1011.3


class ModernAdvertisementTest(unittest.TestCase):
    def test_parse_packet(self) -> None:
        shared_fields = "645802000058030000d4c3b2a130"
        cases = {
            41: ("29" + shared_fields + "c20c", {"temperature_c": 32.66}),
            42: ("2a" + shared_fields + "c20c4a08", {"temperature_c": 32.66, "humidity_percent": 21.22}),
            43: (
                "2b" + shared_fields + "c20c4a08cd8b0100",
                {"temperature_c": 32.66, "humidity_percent": 21.22, "pressure_hpa": 1013.25},
            ),
        }
        for version, (packet, readings) in cases.items():
            with self.subTest(version=version):
                data = bytes.fromhex(packet)
                model = find_device_model(data)
                assert model is not None
                assert model.version == version

                advertisement = ModernAdvertisement.from_manufacturer_data(data)

                assert advertisement.battery_percent == 100
                assert advertisement.interval_seconds == 60
                assert advertisement.log_count == 856
                assert advertisement.device_id == "A1B2C3D4"
                assert advertisement.flags == 0x30
                assert advertisement.readings == readings


class V27DownloadParserTest(unittest.TestCase):
    def test_parse_download(self) -> None:
        parser = V27DownloadParser()

        parser.feed(header(records=2))
        parser.feed(bytes.fromhex("0010fff6") + b",," + bytes(14))
        parser.feed(bytes.fromhex("01f40258") + b",," + bytes(14))
        parser.feed(bytes.fromhex("27742788") + b"." + bytes(15))
        result = parser.result()

        assert result.temperature_c == (1.6, -1.0)
        assert result.humidity_percent == (50.0, 60.0)
        assert result.pressure_hpa == (1010.0, 1012.0)


class ModernDownloadParserTest(unittest.TestCase):
    def test_parse_v41_download(self) -> None:
        parser = ModernDownloadParser(sensors=MODERN_SENSORS[41])

        parser.feed(struct.pack("<hh", 3202, -150) + b",,2|53751575|53725345|0|0|..")

        assert parser.result().columns == {"temperature_c": (-1.5, 32.02)}

    def test_parse_v43_pressure_containing_separator_and_terminator_bytes(self) -> None:
        pressure_with_separator = int.from_bytes(b",,\x01\x00", byteorder="little")
        pressure_with_terminator = int.from_bytes(b"..\x01\x00", byteorder="little")
        records = struct.pack("<hhihhi", 2000, 5000, pressure_with_separator, 2100, 5100, pressure_with_terminator)
        parser = ModernDownloadParser(sensors=MODERN_SENSORS[43])

        for chunk in (records[:14], records[14:], b",,2|53751575|53725345|0|0|", b".."):
            assert parser.done is False
            parser.feed(chunk)

        assert parser.value_count == 6
        assert parser.result().columns == {
            "temperature_c": (21.0, 20.0),
            "humidity_percent": (51.0, 50.0),
            "pressure_hpa": (773.58, 768.44),
        }

    def test_parse_v42_download_split_inside_a_record(self) -> None:
        records = struct.pack("<hhhh", 3202, 2113, -150, 2116)
        parser = ModernDownloadParser(sensors=MODERN_SENSORS[42])

        for chunk in (records[:3], records[3:], b",,", b"2|53751575|53725345|0|0|", b".."):
            assert parser.done is False
            parser.feed(chunk)

        assert parser.done is True
        assert parser.value_count == 4
        result = parser.result()
        assert result.columns == {"temperature_c": (-1.5, 32.02), "humidity_percent": (21.16, 21.13)}
        assert result.newest_record_age == timedelta(milliseconds=26230)

    def test_reject_missing_records(self) -> None:
        parser = ModernDownloadParser(sensors=MODERN_SENSORS[42])
        parser.feed(struct.pack("<hh", 3202, 2113) + b",,2|53751575|53725345|0|0|..")

        with pytest.raises(AssertionError):
            parser.result()


if __name__ == "__main__":
    unittest.main()
