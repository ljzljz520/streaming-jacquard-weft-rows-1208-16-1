"""测试包内四色菱形样稿的完整性与逐格校对。

- 样稿随测试包一起落在 samples/（缺了会现场生成，保证自包含）；
- 恢复后按手织分色样逐格校对，必须零差异；
- 未定稿纬行的预览底色绝不能进入分色测量或出样单。
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard import wire
from jacquard.parser import StreamingParser
from jacquard.store import FabricStore
from jacquard.renderer import Renderer
from tools.sample_maker import write_sample_package, diamond_rows, encode_rows

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE_DIR = os.path.join(ROOT, "samples")
BIN = os.path.join(SAMPLE_DIR, "four_color_diamond.jac")
GOLDEN = os.path.join(SAMPLE_DIR, "four_color_diamond.golden.json")
HANDLOOM = os.path.join(SAMPLE_DIR, "four_color_diamond.handloom.txt")


def ensure_sample():
    if not (os.path.exists(BIN) and os.path.exists(GOLDEN) and os.path.exists(HANDLOOM)):
        write_sample_package(SAMPLE_DIR)


class SamplePackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_sample()
        with open(GOLDEN, encoding="utf-8") as f:
            cls.meta = json.load(f)
        with open(BIN, "rb") as f:
            cls.stream = f.read()
        with open(HANDLOOM, encoding="utf-8") as f:
            cls.handloom_text = f.read()

    def test_sample_files_present(self):
        for path in (BIN, GOLDEN, HANDLOOM):
            self.assertTrue(os.path.exists(path), f"缺少样稿文件 {path}")
        self.assertEqual(self.meta["colors"], [1, 2, 3, 4])
        self.assertEqual(self.meta["width"], self.meta["height"])

    def test_four_colors_all_used_in_diamond(self):
        used = {c for row in self.meta["rows"] for c in row}
        self.assertEqual(used, {1, 2, 3, 4})

    def test_stream_reproduces_golden_cell_by_cell(self):
        store = FabricStore()
        StreamingParser(store).feed(self.stream)
        renderer = Renderer(store)
        # 按手织分色样（金样）逐格校对。
        mismatches = renderer.crosscheck(self.meta["loom_id"], self.meta["rows"])
        self.assertEqual(mismatches, [], f"逐格校对出现差异：{mismatches[:5]}")

    def test_handloom_text_matches_golden(self):
        # 手织分色样文本里每行的色号序列必须等于金样。
        data_lines = [
            ln for ln in self.handloom_text.splitlines()
            if ln and not ln.startswith("#")
        ]
        self.assertEqual(len(data_lines), len(self.meta["rows"]))
        for line, want in zip(data_lines, self.meta["rows"]):
            got = [int(tok) for tok in line.split("|", 1)[1].split()]
            self.assertEqual(got, list(want))

    def test_draft_does_not_pollute_measurement_or_sheet(self):
        loom = self.meta["loom_id"]
        rows = [tuple(r) for r in self.meta["rows"]]
        width = self.meta["width"]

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

        # 构造一条保证中点必然换色的最后纬行：前半色 1、后半色 2，
        # 这样半行之后紧跟一个真实的 color 帧，切点精确无歧义。
        last_idx = len(rows) - 1
        switch_col = width // 2
        synthetic_last = (1,) * switch_col + (2,) * (width - switch_col)
        synth_rows = rows[:-1] + [synthetic_last]
        full = wire.begin_loom(loom) + encode_fill1(synth_rows, 0)

        prefix_through_prev = wire.begin_loom(loom) + encode_fill1(rows[:-1], 0)
        head_last = (
            wire.row_begin(loom, last_idx, width)
            + wire.color(loom, 1)
            + wire.fill(loom, 1) * switch_col
            + wire.color(loom, 2)
        )
        cut = len(prefix_through_prev) + len(head_last)
        self.assertEqual(full[len(prefix_through_prev):cut], head_last)
        partial, resume = full[:cut], full[cut:]

        # 对照基线也用合成后的整稿。
        clean = FabricStore()
        StreamingParser(clean).feed(full)
        clean_renderer = Renderer(clean)
        base_usage, base_total = clean_renderer.color_usage(loom)
        base_sheet = clean_renderer.export_sheet(loom)

        store = FabricStore()
        StreamingParser(store).feed(partial)
        renderer = Renderer(store)

        # 测量与出样单只包含前面已定稿的纬行，draft 一个格子都不能混进去。
        usage, total = renderer.color_usage(loom)
        expected_total = sum(len(r) for r in rows[:-1])
        self.assertEqual(total, expected_total)
        draft = store.draft_snapshot(loom)
        self.assertEqual(draft["filled"], switch_col)

        # 定稿行的逐格校对仍然零差异（crosscheck 跳过未定稿纬行）。
        self.assertEqual(renderer.crosscheck(loom, synth_rows), [])

        # 出样单行数 = 已定稿纬行数，不含最后一条 draft；与基线前 N 行一致。
        sheet = renderer.export_sheet(loom)
        self.assertEqual(len(sheet.splitlines()), len(rows) - 1)
        self.assertEqual(sheet, "\n".join(base_sheet.splitlines()[: len(rows) - 1]))

        # 续传收全后，测量与出样单回到基线。
        parser2 = StreamingParser(store)
        parser2.feed(resume)
        self.assertIsNone(store.draft_snapshot(loom))
        u2, t2 = renderer.color_usage(loom)
        self.assertEqual(t2, base_total)
        self.assertEqual(u2, base_usage)
        self.assertEqual(renderer.export_sheet(loom), base_sheet)
        self.assertEqual(renderer.crosscheck(loom, synth_rows), [])


class GoldenDeterminismTests(unittest.TestCase):
    def test_diamond_rows_deterministic(self):
        self.assertEqual(diamond_rows(24), diamond_rows(24))
        a = encode_rows(9, diamond_rows(24))
        b = encode_rows(9, diamond_rows(24))
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
