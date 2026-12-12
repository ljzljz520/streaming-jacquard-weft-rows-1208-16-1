"""未定稿纬行（draft）语义测试。

字节没收齐的纬行允许先预览雏形，但：
- 不进入定稿 rows，不算定稿；
- 可以在 draft 里点到格子，状态必须标 finalized=False；
- 一条没收尾的纬行横跨两色切换时，两色格子都按收到的字节铺开；
- 铺满并 row_end 后才转定稿，且与一次读完逐格一致。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard import wire
from jacquard.parser import StreamingParser, ProtocolError
from jacquard.store import FabricStore
from jacquard.renderer import Renderer
from tools.sample_maker import diamond_rows


def make_partial_row(loom, weft, width, first_color, n_first, second_color):
    """构造一条横跨两色、但不收尾的纬行。"""
    return (
        wire.row_begin(loom, weft, width)
        + wire.color(loom, first_color)
        + wire.fill(loom, n_first)
        + wire.color(loom, second_color)
    )


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.store = FabricStore()
        self.parser = StreamingParser(self.store)
        self.renderer = Renderer(self.store)
        self.loom = 1
        self.parser.feed(wire.begin_loom(self.loom))

    def test_unfinished_row_is_draft_not_finalized(self):
        width = 10
        self.parser.feed(make_partial_row(self.loom, 0, width, 1, 4, 2))
        # 没有任何定稿纬行。
        self.assertEqual(self.store.finalized_rows(self.loom), [])
        draft = self.store.draft_snapshot(self.loom)
        self.assertIsNotNone(draft)
        self.assertEqual(draft["weft_no"], 0)
        self.assertEqual(draft["filled"], 4)
        self.assertEqual(draft["cells"], (1, 1, 1, 1))
        self.assertEqual(draft["switches"], 1)  # 横跨两色切换

    def test_draft_cell_clickable_but_marked_not_final(self):
        width = 10
        self.parser.feed(make_partial_row(self.loom, 0, width, 1, 4, 2))
        color_id, finalized = self.store.cell(self.loom, 0, 2)
        self.assertEqual(color_id, 1)
        self.assertFalse(finalized)
        # 未收到字节的经格还不可见。
        with self.assertRaises(KeyError):
            self.store.cell(self.loom, 0, 5)

    def test_render_shows_draft_with_mask(self):
        width = 10
        self.parser.feed(make_partial_row(self.loom, 0, width, 1, 4, 2))
        img = self.renderer.render_loom(self.loom)
        self.assertEqual(img["height"], 1)
        self.assertEqual(img["draft_rows"], [0])
        # 整行都在 draft 掩码里：已收的 4 格是雏形，未收的 6 格是空格。
        self.assertEqual(sum(img["draft_mask"]), width)
        # 雏形颜色被淡化处理，不能等于定稿实色。
        solid = self.renderer.rgba(1)
        p0 = img["pixels"][0:3]
        self.assertNotEqual(tuple(p0), solid[:3])

    def test_draft_excluded_from_measurement_and_sheet(self):
        width = 10
        self.parser.feed(make_partial_row(self.loom, 0, width, 1, 4, 2))
        usage, total = self.renderer.color_usage(self.loom)
        self.assertEqual(total, 0)
        self.assertEqual(usage, {})
        self.assertEqual(self.renderer.export_sheet(self.loom), "")

    def test_finish_row_promotes_draft_to_final(self):
        width = 10
        self.parser.feed(make_partial_row(self.loom, 0, width, 1, 4, 2))
        # 续传第二支梭的格子并收尾。
        self.parser.feed(wire.fill(self.loom, 6) + wire.row_end(self.loom))
        self.assertIsNone(self.store.draft_snapshot(self.loom))
        rows = self.store.finalized_rows(self.loom)
        self.assertEqual(rows, [(0, (1, 1, 1, 1, 2, 2, 2, 2, 2, 2))])
        color_id, finalized = self.store.cell(self.loom, 0, 6)
        self.assertEqual(color_id, 2)
        self.assertTrue(finalized)
        # 定稿后测量与出样单可见，draft 掩码为空。
        usage, total = self.renderer.color_usage(self.loom)
        self.assertEqual(total, 10)
        self.assertEqual(usage, {1: 4, 2: 6})
        img = self.renderer.render_loom(self.loom)
        self.assertEqual(img["draft_rows"], [])
        self.assertEqual(sum(img["draft_mask"]), 0)
        self.assertIn("00000:", self.renderer.export_sheet(self.loom))

    def test_row_end_before_full_width_rejected(self):
        width = 10
        self.parser.feed(make_partial_row(self.loom, 0, width, 1, 4, 2))
        with self.assertRaises(ProtocolError):
            self.parser.feed(wire.row_end(self.loom))
        # 被拒绝后纬行仍是 draft，没有误定稿。
        self.assertEqual(self.store.finalized_rows(self.loom), [])
        self.assertIsNotNone(self.store.draft_snapshot(self.loom))

    def test_cut_inside_second_color_then_resume(self):
        # 第二支梭的整个 color 帧（标签 + 多字节 varint）从字节中间切开。
        width = 12
        big_color = 300
        color_frame = wire.color(self.loom, big_color)
        self.assertGreater(len(color_frame), 2)  # 标签 + 至少两个 varint 字节

        head = (
            wire.row_begin(self.loom, 0, width)
            + wire.color(self.loom, 1)
            + wire.fill(self.loom, 5)
            + color_frame[:1]  # 只发 color 帧首字节，标签与色号都没拼完
        )
        self.parser.feed(head)
        draft = self.store.draft_snapshot(self.loom)
        self.assertEqual(draft["filled"], 5)  # 色号没拼完，第二梭未生效
        # 续传 color 帧剩余字节 + 填充 + 收尾。
        self.parser.feed(
            color_frame[1:]
            + wire.fill(self.loom, 7)
            + wire.row_end(self.loom)
        )
        rows = self.store.finalized_rows(self.loom)
        self.assertEqual(rows[0][1], (1,) * 5 + (300,) * 7)


class FullSampleDraftTransitionTests(unittest.TestCase):
    def test_partial_then_complete_equals_one_shot(self):
        rows = list(diamond_rows(18))
        width = len(rows[0])
        loom = 5
        # 把切断所在纬行换成前半色 1、后半色 2，保证中点必然真实换色。
        cut_row = len(rows) - 2
        switch_col = width // 2
        rows[cut_row] = (1,) * switch_col + (2,) * (width - switch_col)

        def encode_fill1(the_rows, start_weft):
            out = bytearray()
            for weft, row in enumerate(the_rows, start=start_weft):
                out += wire.row_begin(loom, weft, width)
                run = None
                for c in row:
                    if c != run:
                        out += wire.color(loom, c)
                        run = c
                    out += wire.fill(loom, 1)
                out += wire.row_end(loom)
            return bytes(out)

        # 完整金样的流（逐格 fill，字节边界可精确定位）。
        full = wire.begin_loom(loom) + encode_fill1(rows, 0)

        # 路径 A：整条一次读完。
        one_shot = FabricStore()
        StreamingParser(one_shot).feed(full)

        # 路径 B：在 cut_row 半行之后、第二支梭 color 帧之后切断。
        prefix_through_prev = (
            wire.begin_loom(loom) + encode_fill1(rows[:cut_row], 0)
        )
        head_of_row = (
            wire.row_begin(loom, cut_row, width)
            + wire.color(loom, 1)
            + wire.fill(loom, 1) * switch_col
            + wire.color(loom, 2)
        )
        cut = len(prefix_through_prev) + len(head_of_row)
        self.assertEqual(full[len(prefix_through_prev):cut], head_of_row)
        partial, resume = full[:cut], full[cut:]

        store = FabricStore()
        parser = StreamingParser(store)
        parser.feed(partial)
        # 续传前：cut_row 是 draft，且没污染定稿测量。
        self.assertEqual(len(store.finalized_rows(loom)), cut_row)
        draft = store.draft_snapshot(loom)
        self.assertIsNotNone(draft)
        self.assertEqual(draft["switches"], 1)
        # 续传剩余字节，收全后转定稿。
        parser.feed(resume)
        self.assertIsNone(store.draft_snapshot(loom))

        got = dict(store.finalized_rows(loom))
        want = dict(one_shot.finalized_rows(loom))
        self.assertEqual(sorted(got), sorted(want))
        for weft in want:
            self.assertEqual(got[weft], want[weft], f"纬行 {weft} 还原不一致")


if __name__ == "__main__":
    unittest.main()
