from __future__ import annotations

import struct
import unittest
from datetime import timedelta

import pytest

from bmdownloader.protocol import V27Advertisement, V27DownloadParser, V42Advertisement, V42DownloadParser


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


class V42AdvertisementTest(unittest.TestCase):
    def test_parse_packet(self) -> None:
        data = bytes.fromhex("2a645802000058030000d4c3b2a130c20c4a08")

        advertisement = V42Advertisement.from_manufacturer_data(data)

        assert advertisement.battery_percent == 100
        assert advertisement.interval_seconds == 60
        assert advertisement.log_count == 856
        assert advertisement.device_id == "A1B2C3D4"
        assert advertisement.flags == 0x30
        assert advertisement.temperature_c == 32.66
        assert advertisement.humidity_percent == 21.22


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


class V42DownloadParserTest(unittest.TestCase):
    def test_parse_download_split_inside_a_record(self) -> None:
        records = struct.pack("<hhhh", 3202, 2113, -150, 2116)
        parser = V42DownloadParser()

        for chunk in (records[:3], records[3:], b",,", b"2|53751575|53725345|0|0|", b".."):
            assert parser.done is False
            parser.feed(chunk)

        assert parser.done is True
        assert parser.value_count == 4
        result = parser.result()
        assert result.temperature_c == (-1.5, 32.02)
        assert result.humidity_percent == (21.16, 21.13)
        assert result.newest_record_age == timedelta(milliseconds=26230)

    def test_reject_missing_records(self) -> None:
        parser = V42DownloadParser()
        parser.feed(struct.pack("<hh", 3202, 2113) + b",,2|53751575|53725345|0|0|..")

        with pytest.raises(AssertionError):
            parser.result()


if __name__ == "__main__":
    unittest.main()
