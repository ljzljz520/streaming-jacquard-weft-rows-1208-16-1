"""渲染器与布面点选的基础测试。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard import wire
from jacquard.parser import StreamingParser
from jacquard.store import FabricStore
from jacquard.renderer import Renderer, IncrementalCanvas, DEFAULT_PALETTE


class RendererTests(unittest.TestCase):
    def setUp(self):
        self.store = FabricStore()
        self.parser = StreamingParser(self.store)
        self.renderer = Renderer(self.store)
        self.loom = 1
        self.parser.feed(wire.begin_loom(self.loom))

    def _row(self, weft, colors):
        out = wire.row_begin(self.loom, weft, len(colors))
        run = None
        for c in colors:
            if c != run:
                out += wire.color(self.loom, c)
                run = c
            out += wire.fill(self.loom, 1)
        out += wire.row_end(self.loom)
        self.parser.feed(out)

    def test_rgba_dimensions_and_solid_cells(self):
        self._row(0, [1, 2, 3, 4])
        img = self.renderer.render_loom(self.loom)
        self.assertEqual((img["width"], img["height"]), (4, 1))
        self.assertEqual(img["draft_rows"], [])
        for idx, color in enumerate((1, 2, 3, 4)):
            p = idx * 4
            self.assertEqual(tuple(img["pixels"][p : p + 4]), DEFAULT_PALETTE[color])

    def test_hit_test_finalized_cell(self):
        self._row(0, [1, 2, 3, 4])
        self.assertEqual(self.store.cell(self.loom, 0, 0), (1, True))
        self.assertEqual(self.store.cell(self.loom, 0, 3), (4, True))
        with self.assertRaises(IndexError):
            self.store.cell(self.loom, 0, 99)

    def test_crosscheck_detects_mismatch(self):
        self._row(0, [1, 2, 3, 4])
        self.assertEqual(self.renderer.crosscheck(self.loom, [[1, 2, 3, 4]]), [])
        mismatch = self.renderer.crosscheck(self.loom, [[1, 9, 3, 4]])
        self.assertEqual(mismatch, [(0, 1, 2, 9)])

    def test_unknown_color_uses_stable_fallback(self):
        self._row(0, [999])
        c1 = self.renderer.rgba(999)
        c2 = self.renderer.rgba(999)
        self.assertEqual(c1, c2)
        self.assertEqual(c1[3], 255)


class IncrementalCanvasTests(unittest.TestCase):
    def _feed_row(self, parser, loom, weft, colors, finalize=True):
        out = wire.row_begin(loom, weft, len(colors))
        run = None
        for c in colors:
            if c != run:
                out += wire.color(loom, c)
                run = c
            out += wire.fill(loom, 1)
        if finalize:
            out += wire.row_end(loom)
        parser.feed(out)

    def test_incremental_matches_full_render_at_every_step(self):
        loom = 1
        store = FabricStore()
        renderer = Renderer(store)
        canvas = IncrementalCanvas(store, renderer)
        parser = StreamingParser(store)
        parser.feed(wire.begin_loom(loom))

        rows = [[1, 2, 3, 4], [4, 3, 2, 1], [1, 1, 2, 2]]
        # 每定稿一行、以及中间夹一条 draft，都比对两种渲染逐字节一致。
        self._feed_row(parser, loom, 0, rows[0])
        self._feed_row(parser, loom, 1, rows[1], finalize=False)
        full = renderer.render_loom(loom)
        inc = canvas.paint(loom)
        self.assertEqual(inc["pixels"], full["pixels"])
        self.assertEqual(inc["draft_mask"], full["draft_mask"])
        self.assertEqual(inc["draft_rows"], full["draft_rows"])
        self.assertEqual((inc["width"], inc["height"]), (full["width"], full["height"]))

        # draft 收尾转定稿后，再次一致。
        parser.feed(wire.row_end(loom))
        self._feed_row(parser, loom, 2, rows[2])
        full = renderer.render_loom(loom)
        inc = canvas.paint(loom)
        self.assertEqual(inc["pixels"], full["pixels"])
        self.assertEqual(inc["draft_mask"], full["draft_mask"])
        self.assertEqual(inc["draft_rows"], [])

    def test_incremental_only_repaints_new_row_pixels(self):
        loom = 1
        store = FabricStore()
        renderer = Renderer(store)
        canvas = IncrementalCanvas(store, renderer)
        parser = StreamingParser(store)
        parser.feed(wire.begin_loom(loom))
        self._feed_row(parser, loom, 0, [1, 2, 3, 4])
        canvas.paint(loom)
        # 第一行进缓存；再定稿第二行时缓存只新增一行。
        self.assertEqual(sorted(canvas._cached_rows), [0])
        self._feed_row(parser, loom, 1, [4, 3, 2, 1])
        canvas.paint(loom)
        self.assertEqual(sorted(canvas._cached_rows), [0, 1])


if __name__ == "__main__":
    unittest.main()
