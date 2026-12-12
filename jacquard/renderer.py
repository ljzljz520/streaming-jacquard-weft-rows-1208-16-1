"""渲染与测量层。

- render_loom：把一台机器的布面铺成 RGBA 缓冲；已定稿格子实色，
  没收尾的纬行用斜纹预览并由 draft 掩码标出，调用方不得把掩码内
  格子计入测量或出样单。
- color_usage / export_sheet：只统计已定稿格子，draft 一律不可见。
- crosscheck：与手织分色样逐格校对。
"""

DEFAULT_PALETTE = {
    1: (220, 60, 60, 255),    # 朱红
    2: (50, 110, 220, 255),   # 靛蓝
    3: (240, 200, 70, 255),   # 藤黄
    4: (60, 170, 110, 255),   # 松绿
}
_DRAFT_BASE = (236, 236, 236, 255)
_DRAFT_HATCH = (150, 150, 150, 255)


def _fallback_color(color_id):
    # 调色板外的色号：确定性 hash，保证同一色号每次同色。
    h = (color_id * 2654435761) & 0xFFFFFFFF
    return (h & 0xFF, (h >> 8) & 0xFF, (h >> 16) & 0xFF, 255)


class Renderer:
    def __init__(self, store, palette=None):
        self._store = store
        self.palette = dict(DEFAULT_PALETTE)
        if palette:
            self.palette.update(palette)

    def rgba(self, color_id):
        return self.palette.get(color_id) or _fallback_color(color_id)

    # ---- 出图 ----
    def render_loom(self, loom_id):
        """返回 dict：pixels(rgba bytes)、width、height、draft_mask、draft_rows。"""
        width = self._store.fabric_width(loom_id)
        rows = self._store.finalized_rows(loom_id)
        draft = self._store.draft_snapshot(loom_id)

        height = len(rows) + (1 if draft else 0)
        if width == 0 and draft:
            width = draft["width"]
        pixels = bytearray(width * height * 4)
        draft_mask = bytearray(width * height)

        y = 0
        for _weft, cells in rows:
            base = y * width * 4
            for x, color_id in enumerate(cells):
                p = base + x * 4
                r, g, b, a = self.rgba(color_id)
                pixels[p : p + 4] = bytes((r, g, b, a))
            y += 1

        draft_rows = []
        if draft:
            draft_rows.append(y)
            cells = draft["cells"]
            base = y * width * 4
            for x in range(width):
                p = base + x * 4
                if x < len(cells):
                    r, g, b, _a = self.rgba(cells[x])
                    # 与浅底混合做淡化，再叠斜纹，明确「雏形未定稿」。
                    r = (r + _DRAFT_BASE[0]) >> 1
                    g = (g + _DRAFT_BASE[1]) >> 1
                    b = (b + _DRAFT_BASE[2]) >> 1
                    if ((x + y) & 1) == 0:
                        r, g, b = _DRAFT_HATCH[:3]
                    pixels[p : p + 4] = bytes((r, g, b, 255))
                else:
                    pixels[p : p + 4] = _DRAFT_BASE
                draft_mask[y * width + x] = 1

        return {
            "pixels": bytes(pixels),
            "width": width,
            "height": height,
            "draft_mask": bytes(draft_mask),
            "draft_rows": draft_rows,
        }

    # ---- 测量 / 出样单：只认已定稿格子 ----
    def color_usage(self, loom_id):
        """分色用量计数。返回 (usage_dict, total_finalized)，draft 不计入。"""
        usage = {}
        total = 0
        for _weft, cells in self._store.finalized_rows(loom_id):
            for color_id in cells:
                usage[color_id] = usage.get(color_id, 0) + 1
                total += 1
        return usage, total

    def export_sheet(self, loom_id):
        """出样单：每行一条文本，色号空格分隔。只含已定稿纬行。"""
        lines = []
        for weft, cells in self._store.finalized_rows(loom_id):
            lines.append(f"{weft:05d}: " + " ".join(str(c) for c in cells))
        return "\n".join(lines)

    def crosscheck(self, loom_id, golden_rows):
        """与手织分色样逐格校对。golden_rows: 行序列，每行色号序列。

        只校对已定稿格子；返回不匹配列表 [(weft, col, got, want), ...]。
        """
        finalized = dict(self._store.finalized_rows(loom_id))
        mismatches = []
        for weft, want_row in enumerate(golden_rows):
            got_row = finalized.get(weft)
            if got_row is None:
                continue  # 未定稿不参与校对，避免雏形污染结果
            if len(got_row) != len(want_row):
                mismatches.append((weft, -1, len(got_row), len(want_row)))
                continue
            for col, (got, want) in enumerate(zip(got_row, want_row)):
                if got != want:
                    mismatches.append((weft, col, got, want))
        return mismatches


class IncrementalCanvas:
    """只重画发生变化的像素行，保证纬行收尾到出图是 O(门幅) 而非 O(整布)。

    定稿纬行按纬号追加在主体区；当前未定稿纬行固定在最底部一行，
    每次字节到达只更新这一行。draft 不进缓存，落布时整幅作废重建。
    """

    def __init__(self, store, renderer):
        self._store = store
        self._renderer = renderer
        self._cached_rows = {}   # weft_no -> 已定稿像素行（RGBA bytes）
        self._ordered = []       # 已缓存纬号升序
        self._width = 0

    def invalidate(self):
        self._cached_rows.clear()
        self._ordered.clear()
        self._width = 0

    def _paint_solid_row(self, cells):
        row = bytearray(len(cells) * 4)
        for x, color_id in enumerate(cells):
            r, g, b, a = self._renderer.rgba(color_id)
            p = x * 4
            row[p : p + 4] = bytes((r, g, b, a))
        return bytes(row)

    def _paint_draft_row(self, width, draft, y):
        row = bytearray(width * 4)
        cells = draft["cells"] if draft else ()
        for x in range(width):
            p = x * 4
            if x < len(cells):
                r, g, b, _a = self._renderer.rgba(cells[x])
                r = (r + _DRAFT_BASE[0]) >> 1
                g = (g + _DRAFT_BASE[1]) >> 1
                b = (b + _DRAFT_BASE[2]) >> 1
                if ((x + y) & 1) == 0:
                    r, g, b = _DRAFT_HATCH[:3]
                row[p : p + 4] = bytes((r, g, b, 255))
            else:
                row[p : p + 4] = _DRAFT_BASE
        return bytes(row)

    def paint(self, loom_id):
        """增量出图：只铺新增定稿行 + 底部 draft 行，返回与 render_loom 同构。"""
        width = self._store.fabric_width(loom_id)
        finalized = self._store.finalized_rows(loom_id)
        draft = self._store.draft_snapshot(loom_id)
        if width == 0 and draft:
            width = draft["width"]
        self._width = max(self._width, width)
        width = self._width

        # 仅为新定稿的纬行构建像素行并缓存。
        for weft, cells in finalized:
            if weft not in self._cached_rows:
                self._cached_rows[weft] = self._paint_solid_row(cells)
                self._ordered.append(weft)
        self._ordered.sort()

        n_final = len(self._ordered)
        height = n_final + (1 if draft else 0)
        pixels = bytearray(width * height * 4)
        draft_mask = bytearray(width * height)
        stride = width * 4

        for y, weft in enumerate(self._ordered):
            row = self._cached_rows[weft]
            pixels[y * stride : y * stride + len(row)] = row

        draft_rows = []
        if draft:
            y = n_final
            draft_rows.append(y)
            pixels[y * stride : (y + 1) * stride] = self._paint_draft_row(
                width, draft, y
            )
            for x in range(width):
                draft_mask[y * width + x] = 1

        return {
            "pixels": bytes(pixels),
            "width": width,
            "height": height,
            "draft_mask": bytes(draft_mask),
            "draft_rows": draft_rows,
        }
