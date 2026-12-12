"""机台隔离测试。

场景：机台 A 有一条没收尾、横跨两色切换的纬行（纬号 N），此时隔壁
机台 B 已经传来同号纬行。两台机器的纬号、定稿行、draft、落布计数
必须完全互不影响；落布只清本机台，续织纬号也只在本机台内延续。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard import wire
from jacquard.parser import StreamingParser, ProtocolError
from jacquard.store import FabricStore
from jacquard.ingestor import Ingestor


class LoomIsolationTests(unittest.TestCase):
    def setUp(self):
        self.store = FabricStore()
        self.parser = StreamingParser(self.store)
        self.a, self.b = 1, 2

    def _feed(self, data):
        self.parser.feed(data)

    def test_same_weft_number_independent_across_looms(self):
        # 机台 A：纬行 0 定稿后，纬行 1 停在横跨两色的未定稿状态。
        self._feed(wire.begin_loom(self.a))
        self._feed(wire.begin_loom(self.b))

        self._feed(
            wire.row_begin(self.a, 0, 8)
            + wire.color(self.a, 1) + wire.fill(self.a, 8)
            + wire.row_end(self.a)
        )
        # A 的纬行 1：两色切换但不收尾。
        self._feed(
            wire.row_begin(self.a, 1, 8)
            + wire.color(self.a, 1) + wire.fill(self.a, 3)
            + wire.color(self.a, 2)
        )

        # 隔壁机台 B 传来同号纬行 0、1，且完整定稿。
        self._feed(
            wire.row_begin(self.b, 0, 8)
            + wire.color(self.b, 3) + wire.fill(self.b, 8)
            + wire.row_end(self.b)
        )
        self._feed(
            wire.row_begin(self.b, 1, 8)
            + wire.color(self.b, 4) + wire.fill(self.b, 5)
            + wire.color(self.b, 3) + wire.fill(self.b, 3)
            + wire.row_end(self.b)
        )

        # A：只有纬行 0 定稿，纬行 1 仍是 draft。
        a_rows = dict(self.store.finalized_rows(self.a))
        self.assertEqual(sorted(a_rows), [0])
        self.assertEqual(a_rows[0], (1,) * 8)
        a_draft = self.store.draft_snapshot(self.a)
        self.assertEqual(a_draft["weft_no"], 1)
        self.assertEqual(a_draft["filled"], 3)
        self.assertEqual(a_draft["switches"], 1)

        # B：纬行 0、1 都定稿，内容独立。
        b_rows = dict(self.store.finalized_rows(self.b))
        self.assertEqual(sorted(b_rows), [0, 1])
        self.assertEqual(b_rows[0], (3,) * 8)
        self.assertEqual(b_rows[1], (4,) * 5 + (3,) * 3)
        self.assertIsNone(self.store.draft_snapshot(self.b))

        # 点选同号纬行：两台机器返回各自的色号。
        self.assertEqual(self.store.cell(self.a, 0, 0), (1, True))
        self.assertEqual(self.store.cell(self.b, 0, 0), (3, True))
        # A 的纬行 1 点到的是未定稿格子。
        self.assertEqual(self.store.cell(self.a, 1, 2), (1, False))

    def test_doff_isolated_per_loom(self):
        self._feed(wire.begin_loom(self.a))
        self._feed(wire.begin_loom(self.b))
        for loom, color in ((self.a, 1), (self.b, 2)):
            self._feed(
                wire.row_begin(loom, 0, 4)
                + wire.color(loom, color) + wire.fill(loom, 4)
                + wire.row_end(loom)
            )

        # 只对 A 落布。
        self._feed(wire.doff(self.a))

        # A 被清空、纬号计数归零；B 原样保留。
        self.assertEqual(self.store.finalized_rows(self.a), [])
        b_rows = self.store.finalized_rows(self.b)
        self.assertEqual(b_rows, [(0, (2, 2, 2, 2))])

        # A 续织从纬号 0 重新开始；B 的下一条必须是纬号 1。
        self._feed(
            wire.row_begin(self.a, 0, 4)
            + wire.color(self.a, 3) + wire.fill(self.a, 4)
            + wire.row_end(self.a)
        )
        with self.assertRaises(ProtocolError):
            # B 若也从 0 开始就是纬号断档（它的下一号应是 1）。
            self._feed(
                wire.row_begin(self.b, 0, 4)
                + wire.color(self.b, 2) + wire.fill(self.b, 4)
                + wire.row_end(self.b)
            )

    def test_doff_blocked_while_draft_open(self):
        self._feed(wire.begin_loom(self.a))
        self._feed(
            wire.row_begin(self.a, 0, 6)
            + wire.color(self.a, 1) + wire.fill(self.a, 2)
        )
        with self.assertRaises(ProtocolError):
            self._feed(wire.doff(self.a))
        # 落布被拒后状态不丢。
        self.assertIsNotNone(self.store.draft_snapshot(self.a))

    def test_weft_gap_rejected_per_loom(self):
        self._feed(wire.begin_loom(self.a))
        with self.assertRaises(ProtocolError):
            self._feed(wire.row_begin(self.a, 3, 4))  # 期望纬号 0


class ParallelIngestorIsolationTests(unittest.TestCase):
    def test_two_looms_concurrent_then_close(self):
        store = FabricStore()
        ing = Ingestor(store)

        def stream_for(loom, color):
            out = wire.begin_loom(loom)
            for weft in range(20):
                out += (
                    wire.row_begin(loom, weft, 10)
                    + wire.color(loom, color) + wire.fill(loom, 5)
                    + wire.color(loom, color + 1) + wire.fill(loom, 5)
                    + wire.row_end(loom)
                )
            return out

        s1, s2 = stream_for(1, 1), stream_for(2, 3)
        # 先用 begin_loom 帧把两个 worker 建起来，再交错小块喂入，
        # 模拟两台机器同时传、各自字节流可被任意切断。
        ing.feed(1, wire.begin_loom(1))
        ing.feed(2, wire.begin_loom(2))
        body1, body2 = s1[len(wire.begin_loom(1)):], s2[len(wire.begin_loom(2)):]
        for i in range(0, max(len(body1), len(body2)), 7):
            ing.feed(1, body1[i : i + 7])
            ing.feed(2, body2[i : i + 7])
        ing.close()

        r1 = dict(store.finalized_rows(1))
        r2 = dict(store.finalized_rows(2))
        self.assertEqual(sorted(r1), list(range(20)))
        self.assertEqual(sorted(r2), list(range(20)))
        self.assertEqual(r1[0], (1,) * 5 + (2,) * 5)
        self.assertEqual(r2[0], (3,) * 5 + (4,) * 5)
        self.assertIsNone(store.draft_snapshot(1))
        self.assertIsNone(store.draft_snapshot(2))


if __name__ == "__main__":
    unittest.main()
