from __future__ import annotations

import struct
import unittest

from bmdownloader.protocol import V27Advertisement, V27DownloadParser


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


if __name__ == "__main__":
    unittest.main()
