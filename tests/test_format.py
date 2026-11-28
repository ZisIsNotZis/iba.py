import io
import math
import struct
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from iba_py import FormatError, UnsupportedFormatError, dec, enc
from iba_py.iba import _MAGIC, _sections, decadr, encadr


# Hand-assembled from the layout used by the original repository, not enc().
# This is synthetic and is not a fixture exported by an iba product.
PREFIX = b"PDA2\x3e\xc2\x8f\x9d"
HEADER = (
    b"beginheader:\r\nstarttime:20.05.2024 09:00:00.1234\r\n"
    b"clk:0.2\r\nibaFiles:3.2\r\ntyp:real\r\nframes:3\r\nendheader:\r\n"
    b"beginchannel:0\r\nname:Flow rate\r\nchannel_offset:OA2FE56114747A2DE\r\nendchannel:\r\n"
    b"beginchannel:33\r\nname:Pump on\r\nchannel_offset:OA2FE56114747A2CE\r\n"
    b"digchannel:\r\nendchannel:\r\n"
)
# At byte 32: two float runs (2 x 1.5, 1 x -2); at byte 48: two digital
# runs (1 x false, 2 x true). Header starts at byte 58.
FIXTURE = (
    PREFIX + b"\x3a\x00\x00\x00" + bytes(20)
    + bytes.fromhex("02 00 00 00 00 00 02 00 00 c0 3f 01 00 00 00 c0")
    + bytes.fromhex("02 00 00 00 00 00 01 40 02 c0") + HEADER
)


class FormatTests(unittest.TestCase):
    def test_reads_hand_assembled_layout(self):
        self.assertEqual(dec(io.BytesIO(FIXTURE)), (
            datetime(2024, 5, 20, 9, 0, 0, 123400), 0.2,
            {"Flow rate": [1.5, 1.5, -2.0], "Pump on": [False, True, True]},
        ))

    def test_writer_bytes_without_project_decoder(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.dat"
            enc(path, "2024-05-20T09:00:00.123456", 0.2,
                {"Flow rate": [1.5, 1.5, -2], "Pump on": [False, True, True]})
            written = path.read_bytes()
        self.assertEqual(written[:58], FIXTURE[:58])
        # The writer uses different offset tokens but must address the same chunks.
        self.assertEqual(written[58:], HEADER.replace(
            b"A2FE56114747A2DE", b"3486129290023").replace(
            b"A2FE56114747A2CE", b"3486129290033"))

    def test_run_limits_chain_and_float32(self):
        values = [1.25] * 255 + [2.25] * 510 + [-0.0, 0.0] + [12345.123] * 3
        bit = [True] * len(values)
        stream = io.BytesIO()
        enc(stream, "2024-05-20T09:00:00", 0.2, {"analog": values, "bit": bit})
        raw = stream.getvalue()
        n, nxt = struct.unpack_from("<HI", raw, 32)
        self.assertEqual((n, nxt), (6, 0))
        self.assertEqual([raw[38 + 5 * i] for i in range(n)], [255, 255, 255, 1, 1, 3])
        self.assertEqual(raw[39 + 5 * 3:43 + 5 * 3], bytes.fromhex("00 00 00 80"))
        _, _, result = dec(stream)
        self.assertEqual(result["bit"], bit)
        self.assertEqual(result["analog"][:-3], values[:-3])
        self.assertNotEqual(result["analog"][-1], values[-1])
        self.assertTrue(math.isclose(result["analog"][-1], values[-1], rel_tol=2**-24))

        stream = io.BytesIO()
        alternating = [bool(i % 2) for i in range(5001)]
        enc(stream, "2024-05-20T09:00:00", 0.2, {"bit": alternating})
        raw = stream.getvalue()
        self.assertEqual(struct.unpack_from("<HI", raw, 32), (5000, 10038))
        self.assertEqual(raw[10038:10046], bytes.fromhex("01 00 00 00 00 00 01 40"))
        self.assertIn(b"typ:int16\r\n", raw)
        self.assertEqual(dec(stream)[2], {"bit": alternating})

    def test_ignores_unknown_metadata_but_keeps_known_fields(self):
        crlf = bytes((13, 10))
        extended = (FIXTURE.replace(b"clk:0.2", b"clk:0.2" + crlf + b"operator:Shift A")
                    .replace(b"frames:3", b"frames:3" + crlf + b"comment:smoke test")
                    .replace(b"name:Flow rate", b"name:Flow rate" + crlf + b"unit:m3/h"))
        self.assertEqual(dec(io.BytesIO(extended)), dec(io.BytesIO(FIXTURE)))

    def test_rejects_bad_structure(self):
        for bad in [
            FIXTURE[:-4],
            FIXTURE[:8] + bytes(4) + FIXTURE[12:],
            FIXTURE[:33],
            FIXTURE.replace(b"frames:3", b"frames:2"),
            FIXTURE.replace(b"Flow rate", b"Pump on"),
            FIXTURE.replace(b"\x00\x00\x02\x00\x00\xc0", b"\x00\x00\x00\x00\x00\xc0", 1),
            FIXTURE[:34] + b"\x3a\x00\x00\x00" + FIXTURE[38:],  # points into header
        ]:
            with self.subTest(bad=bad[:40]), self.assertRaises(FormatError):
                dec(io.BytesIO(bad))

    def test_reports_unsupported_variants(self):
        for bad, reason in [
            (b"PDA2\x00\x00\x00\x00" + FIXTURE[8:], "PDA2"),
            (FIXTURE.replace(b"ibaFiles:3.2", b"ibaFiles:9.9"), "9.9"),
            (FIXTURE.replace(b"typ:real", b"typ:int16"), "int16"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(UnsupportedFormatError, reason):
                dec(io.BytesIO(bad))

    def test_reads_files_from_previous_release_and_rejects_its_offset_bug(self):
        fixtures = Path(__file__).with_name("fixtures")
        expected = {
            b"Temperature C": [1.5, 1.5, -2.0, 0.0, 0.0003000000142492354],
            b"Pressure": [101.30000305175781, 101.4000015258789, 101.3499984741211,
                         101.19999694824219, 101.30000305175781],
        }
        begin, interval, channels = dec(fixtures / "legacy_analog.dat")
        self.assertEqual((begin, interval), (datetime(2024, 5, 20, 9, 0), 0.2))
        self.assertEqual({k.encode(): v for k, v in channels.items()}, expected)
        self.assertEqual(dec(fixtures / "legacy_digital.dat")[2],
                         {"Pump on": [True, True, False, False, True]})
        self.assertEqual(dec(fixtures / "legacy_mixed.dat")[2],
                         {"Analog": [1.0, 2.0, 3.0], "Digital": [True, False, True]})
        # 0.1.0 wrote a header offset three bytes early whenever a channel
        # began with False; this must be reported, not silently misread.
        with self.assertRaisesRegex(FormatError, "beginheader"):
            dec(fixtures / "legacy_leading_false_bug.dat")

    def test_rewriting_previous_release_files_is_byte_identical(self):
        # The writer must stay a drop-in replacement: same bytes for the same
        # data, so any compatibility the old output had still holds.
        fixtures = Path(__file__).with_name("fixtures")
        for legacy in ("legacy_analog.dat", "legacy_digital.dat", "legacy_mixed.dat"):
            with self.subTest(legacy=legacy):
                path = fixtures / legacy
                stream = io.BytesIO()
                enc(stream, *dec(path))
                self.assertEqual(stream.getvalue(), path.read_bytes())

    def test_the_documented_1_release_differences_are_the_only_ones(self):
        # README "Interoperability": ordinary inputs keep 0.1.0's bytes; the 255-run and
        # leading-False layouts change because 0.1.0 was wrong there; a fractional start
        # time keeps its fraction, which 0.1.0 never wrote.
        ordinary = [
            ("2024-05-20T09:00:00", 1, {"A": [1.5, 2.5]}),
            ("2024-05-20T09:00:00", 1, {"D": [True, False]}),
            ("2024-05-20T09:00:00", 0.2, {"A": [1.0], "D": [True]}),
            ("2024-05-20T09:00:00", 1.2345e-5, {"a": [1.0]}),
        ]
        for begin, interval, channels in ordinary:
            with self.subTest(channels=sorted(channels)):
                stream = io.BytesIO()
                enc(stream, begin, interval, channels)
                self.assertIn(b"starttime:20.05.2024 09:00:00.0000\r\n", stream.getvalue())

        stream = io.BytesIO()
        enc(stream, "2024-05-20T09:00:00", 1, {"A": [1.0] * 255})
        self.assertIn(b"frames:255\r\n", stream.getvalue())
        self.assertEqual(len(dec(stream)[2]["A"]), 255)

        stream = io.BytesIO()
        enc(stream, "2024-05-20T09:00:00", 0.1, {"D": [False, False, True]})
        raw = stream.getvalue()
        self.assertIn(b"typ:int16\r\n", raw)
        self.assertEqual(struct.unpack_from("<I", raw, 8)[0], raw.find(b"beginheader:"))
        self.assertEqual(dec(stream)[2], {"D": [False, False, True]})

        stream = io.BytesIO()
        enc(stream, "2024-05-20T09:00:00.123456", 1, {"a": [1.0]})
        self.assertIn(b"starttime:20.05.2024 09:00:00.1234\r\n", stream.getvalue())
        self.assertEqual(dec(stream)[0], datetime(2024, 5, 20, 9, 0, 0, 123400))

    def test_every_accepted_interval_reads_back_exactly(self):
        for interval in (5e-7, 1e-7, 1e-20, 1.2345e-5, 0.2, 1, 3600, 1e20):
            with self.subTest(interval=interval):
                stream = io.BytesIO()
                enc(stream, "2024-05-20T09:00:00", interval, {"a": [1.0]})
                self.assertEqual(dec(stream)[1], float(interval))

    def test_truncation_anywhere_is_reported(self):
        stream = io.BytesIO()
        enc(stream, "2024-05-20T09:00:00", 0.2,
            {"A": [1.5, 1.5, -2.0], "B": [10.0, 20.0, 30.0], "D": [True, False, True]})
        full = stream.getvalue()
        accepted = []
        for cut in range(len(full)):
            with self.subTest(cut=cut):
                try:
                    channels = dec(io.BytesIO(full[:cut]))[2]
                except FormatError:
                    continue
                accepted.append(cut)
                # Only a missing final line break may still parse, and then it
                # must not hide any channel or sample.
                self.assertGreaterEqual(cut, len(full) - 2)
                self.assertEqual(len(channels), 3)
                self.assertEqual(sum(map(len, channels.values())), 9)
        self.assertEqual(accepted, [len(full) - 2, len(full) - 1])

    def test_shared_chunks_are_allowed_but_unreferenced_bytes_are_not(self):
        chunk = struct.pack("<HI", 1, 0) + bytes([1]) + struct.pack("<f", 7.5)
        token = f"O{encadr(32):x}".encode()
        end = 32 + len(chunk)
        header = (b"beginheader:\r\nstarttime:20.05.2024 09:00:00.0000\r\nclk:1\r\n"
                  b"ibaFiles:3.2\r\ntyp:real\r\nframes:1\r\nendheader:\r\n"
                  b"beginchannel:0\r\nname:first\r\nchannel_offset:" + token + b"\r\nendchannel:\r\n"
                  b"beginchannel:1\r\nname:second\r\nchannel_offset:" + token + b"\r\nendchannel:\r\n")
        shared = _MAGIC + struct.pack("<I", end) + bytes(20) + chunk + header
        self.assertEqual(dec(io.BytesIO(shared))[2], {"first": [7.5], "second": [7.5]})
        gap = _MAGIC + struct.pack("<I", end + 3) + bytes(20) + chunk + bytes(3) + header
        with self.assertRaisesRegex(UnsupportedFormatError, "unreferenced"):
            dec(io.BytesIO(gap))

    def test_writer_output_tiles_the_data_section(self):
        stream = io.BytesIO()
        enc(stream, "2024-05-20T09:00:00", 0.2, {
            "A": [1.5, 1.5, -2.0] + [0.0] * 57,
            "B": [float(i % 50) for i in range(60)],
            "D": [True, False] + [True] * 58,
        })
        raw = stream.getvalue()
        end = struct.unpack_from("<I", raw, 8)[0]
        spans = []
        for channel in _sections(raw[end:])[1]:
            digital = b"digchannel" in channel
            size = 2 if digital else 5
            pos = decadr(int(channel[b"channel_offset"].strip()[1:], 16))
            while pos:
                n, nxt = struct.unpack_from("<HI", raw, pos)
                spans.append((pos, pos + 6 + n * size))
                pos = nxt
        spans.sort()
        self.assertEqual(spans[0][0], 32)
        self.assertEqual(spans[-1][1], end)
        for (start, stop), (next_start, _) in zip(spans, spans[1:]):
            self.assertEqual(stop, next_start)

    def test_invalid_write_inputs_do_not_open_target(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.dat"
            path.write_bytes(b"keep")
            valid_begin = "2024-05-20T09:00:00"
            for begin, interval, channels in [
                (valid_begin, 0, {"a": [1]}),
                (valid_begin, True, {"a": [1]}),
                (valid_begin, math.inf, {"a": [1]}),
                (valid_begin, 10**400, {"a": [1]}),
                (valid_begin + "+02:00", 1, {"a": [1]}),
                ("2024-05-20", 1, {"a": [1]}),
                (valid_begin, 1, {}),
                (valid_begin, 1, {"a": []}),
                (valid_begin, 1, {"a": [True, 2]}),
                (valid_begin, 1, {"a": [1], "b": [1, 2]}),
                (valid_begin, 1, {"a\r\nendchannel:": [1]}),
                (valid_begin, 1, {"\ud800": [1]}),
                (valid_begin, 1, {"a": [math.nan]}),
                (valid_begin, 1, {"a": [1e39]}),
            ]:
                with self.subTest(begin=begin, interval=interval, channels=channels):
                    with self.assertRaises(FormatError):
                        enc(path, begin, interval, channels)
                    self.assertEqual(path.read_bytes(), b"keep")
