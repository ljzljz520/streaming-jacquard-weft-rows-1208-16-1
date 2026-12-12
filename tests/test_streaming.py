"""流式解析的核心保证：任意字节边界切割 + 续传，与整段一次读完完全等价。

重点覆盖用户卡死的场景：拿样稿每一行从「任意色号的中间」切开再续传，
收全后逐格还原必须和整条织带一次读完对得上。色号包含多字节 varint
（300 起），确保切点落在色号字节中间。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard import wire
from jacquard.parser import StreamingParser, ProtocolError
from jacquard.store import FabricStore
from jacquard.ingestor import DirectIngestor
from tools.sample_maker import diamond_rows, encode_rows


class EventRecorder:
    """记录解析器吐出的原始帧，用于比较两条喂入路径的回调序列。"""

    def __init__(self):
        self.events = []

    def on_begin_loom(self, loom_id):
        self.events.append(("begin", loom_id))

    def on_doff(self, loom_id):
        self.events.append(("doff", loom_id))

    def on_row_begin(self, loom_id, weft_no, width):
        self.events.append(("row_begin", loom_id, weft_no, width))

    def on_color(self, loom_id, color_id):
        self.events.append(("color", loom_id, color_id))

    def on_fill(self, loom_id, count):
        self.events.append(("fill", loom_id, count))

    def on_row_end(self, loom_id):
        self.events.append(("row_end", loom_id))


def feed_in_chunks(sink, data, cut_points):
    parser = StreamingParser(sink)
    prev = 0
    for cut in cut_points:
        parser.feed(data[prev:cut])
        prev = cut
    parser.feed(data[prev:])


def all_cut_points(stream):
    """流里每一个字节间隙，包括 varint 字节中间。"""
    return list(range(1, len(stream)))


class CutSafetyTests(unittest.TestCase):
    def _assert_grid_equals(self, store, loom_id, golden_rows):
        got = dict(store.finalized_rows(loom_id))
        self.assertEqual(sorted(got), list(range(len(golden_rows))))
        for weft, want in enumerate(golden_rows):
            self.assertEqual(
                got[weft], tuple(want),
                f"纬行 {weft} 逐格对不上",
            )

    def test_whole_stream_matches_golden(self):
        rows = diamond_rows(24)
        stream = encode_rows(1, rows)
        store = FabricStore()
        DirectIngestor(store).feed(stream)
        self._assert_grid_equals(store, 1, rows)

    def test_every_single_byte_cut_small_color(self):
        # 单色号 1..4 的完整样稿：在每一个字节间隙切开（含帧内、字段内）。
        rows = diamond_rows(24)
        stream = encode_rows(1, rows)
        reference = FabricStore()
        DirectIngestor(reference).feed(stream)
        ref_events = EventRecorder()
        StreamingParser(ref_events).feed(stream)

        for cut in all_cut_points(stream):
            store = FabricStore()
            feed_in_chunks(store, stream, [cut])
            self._assert_grid_equals(store, 1, rows)

            rec = EventRecorder()
            feed_in_chunks(rec, stream, [cut])
            self.assertEqual(rec.events, ref_events.events)

    def test_multibyte_color_cut_in_the_middle(self):
        # 色号 300..303，varint 至少两字节；穷举每个字节间隙，
        # 其中大量切点直接落在色号 varint 的两个字节中间。
        rows = diamond_rows(16, color_base=300)
        stream = encode_rows(7, rows)
        self.assertGreater(len(stream), 100)
        # 确认流里确实存在多字节色号（300 -> 0xAC 0x02）。
        self.assertIn(wire.encode_varint(300), stream)

        reference = FabricStore()
        DirectIngestor(reference).feed(stream)

        for cut in all_cut_points(stream):
            store = FabricStore()
            feed_in_chunks(store, stream, [cut])
            self._assert_grid_equals(store, 7, rows)

    def test_three_piece_chunks_cover_varint_middle(self):
        rows = diamond_rows(16, color_base=300)
        stream = encode_rows(3, rows)
        # 固定步长 3 字节：保证反复从多字节整数中间切断、跨块续传。
        for step in (2, 3, 5, 7):
            store = FabricStore()
            parser = StreamingParser(store)
            for i in range(0, len(stream), step):
                parser.feed(stream[i : i + step])
            self._assert_grid_equals(store, 3, rows)

    def test_random_chunking_many_seeds(self):
        import random
        rows = diamond_rows(20, color_base=300)
        stream = encode_rows(4, rows)
        for seed in range(40):
            rng = random.Random(seed)
            store = FabricStore()
            parser = StreamingParser(store)
            pos = 0
            while pos < len(stream):
                step = rng.randint(1, 9)
                parser.feed(stream[pos : pos + step])
                pos += step
            self._assert_grid_equals(store, 4, rows)

    def test_feed_empty_and_one_byte_at_a_time(self):
        rows = diamond_rows(12)
        stream = encode_rows(1, rows)
        store = FabricStore()
        parser = StreamingParser(store)
        parser.feed(b"")
        for byte in stream:
            parser.feed(bytes([byte]))
        self._assert_grid_equals(store, 1, rows)


class ProtocolTests(unittest.TestCase):
    def test_unknown_tag_raises(self):
        store = FabricStore()
        with self.assertRaises(ProtocolError):
            StreamingParser(store).feed(b"\xFF\x01")

    def test_truncated_varint_waits_then_completes(self):
        # 只发 varint 的第一个续位字节，解析器必须等待而不是报错。
        rec = EventRecorder()
        parser = StreamingParser(rec)
        parser.feed(bytes([wire.TAG_BEGIN_LOOM, 0x81]))  # 首字节：低 7 位 = 1
        self.assertEqual(rec.events, [])
        parser.feed(bytes([0x44]))  # 续传：高位 = 0x44，值 = 1 + 0x44*128
        self.assertEqual(rec.events, [("begin", 1 + 0x44 * 128)])

    def test_oversized_varint_rejected(self):
        store = FabricStore()
        # 10 个字节且末字节 > 1：值超过 2^64-1，必须拒绝。
        bad = bytes([wire.TAG_BEGIN_LOOM]) + b"\x80\x80\x80\x80\x80\x80\x80\x80\x80\x02"
        with self.assertRaises(ProtocolError):
            StreamingParser(store).feed(bad)

    def test_max_64bit_varint_accepted(self):
        rec = EventRecorder()
        parser = StreamingParser(rec)
        # 2^64-1 的合法 10 字节 varint 编码。
        max_bytes = b"\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\xFF\x01"
        parser.feed(bytes([wire.TAG_BEGIN_LOOM]) + max_bytes)
        self.assertEqual(rec.events, [("begin", (1 << 64) - 1)])


if __name__ == "__main__":
    unittest.main()
