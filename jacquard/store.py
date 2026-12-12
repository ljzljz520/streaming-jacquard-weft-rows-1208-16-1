"""织带状态库：解析器的语义落地层。

每个机台 (loom_id) 拥有完全独立的状态：纬号计数、已定稿纬行、当前
没收尾的纬行。未定稿纬行只存在 draft 里，绝不进入 rows，因此测量与
出样单天然看不到它；只有 row_end 且格数与门幅对齐时才定稿。
"""

import threading

from .parser import ProtocolError


class LoomState:
    __slots__ = (
        "loom_id",
        "rows",
        "widths",
        "next_weft",
        "doff_count",
        "draft",
    )

    def __init__(self, loom_id):
        self.loom_id = loom_id
        self.rows = {}          # weft_no -> tuple[int] 已定稿格子
        self.widths = {}        # weft_no -> 门幅
        self.next_weft = 0
        self.doff_count = 0
        self.draft = None      # 未定稿纬行的工作区，收尾后置 None

    def reset_piece(self):
        self.rows.clear()
        self.widths.clear()
        self.next_weft = 0
        self.doff_count += 1
        self.draft = None


class FabricStore:
    def __init__(self):
        self._lock = __import__("threading").RLock()
        self._looms = {}
        self._listeners = []

    # ---- 事件订阅（仅定稿/落布等低频事件，回调在锁外执行）----
    def add_listener(self, callback):
        self._listeners.append(callback)

    def _emit(self, event):
        for cb in list(self._listeners):
            cb(event)

    def _require_loom(self, loom_id):
        loom = self._looms.get(loom_id)
        if loom is None:
            raise ProtocolError(f"机台 {loom_id} 尚未建立 (begin_loom)")
        return loom

    # ---- parser sink 回调 ----
    def on_begin_loom(self, loom_id):
        with self._lock:
            if loom_id not in self._looms:
                self._looms[loom_id] = LoomState(loom_id)
        self._emit({"type": "begin_loom", "loom": loom_id})

    def on_doff(self, loom_id):
        with self._lock:
            loom = self._require_loom(loom_id)
            if loom.draft is not None:
                raise ProtocolError(
                    f"机台 {loom_id} 纬行 {loom.draft['weft_no']} 未定稿，不能落布"
                )
            loom.reset_piece()
            doff_count = loom.doff_count
        self._emit({"type": "doff", "loom": loom_id, "piece": doff_count})

    def on_row_begin(self, loom_id, weft_no, width):
        with self._lock:
            loom = self._require_loom(loom_id)
            if loom.draft is not None:
                raise ProtocolError(
                    f"机台 {loom_id} 纬行 {loom.draft['weft_no']} 尚未收尾"
                )
            if width <= 0:
                raise ProtocolError(f"门幅必须为正，收到 {width}")
            if weft_no != loom.next_weft:
                raise ProtocolError(
                    f"机台 {loom_id} 纬号断档：期望 {loom.next_weft}，收到 {weft_no}"
                )
            loom.draft = {
                "weft_no": weft_no,
                "width": width,
                "cells": [],
                "color": None,
                "filled": 0,
                "switches": 0,
            }

    def on_color(self, loom_id, color_id):
        with self._lock:
            loom = self._require_loom(loom_id)
            draft = loom.draft
            if draft is None:
                raise ProtocolError("color 帧必须位于一条纬行内部")
            if draft["color"] != color_id:
                if draft["color"] is not None:
                    draft["switches"] += 1
                draft["color"] = color_id

    def on_fill(self, loom_id, count):
        with self._lock:
            loom = self._require_loom(loom_id)
            draft = loom.draft
            if draft is None:
                raise ProtocolError("fill 帧必须位于一条纬行内部")
            if count <= 0:
                raise ProtocolError(f"fill 长度必须为正，收到 {count}")
            if draft["color"] is None:
                raise ProtocolError("fill 之前必须先指定色号")
            if draft["filled"] + count > draft["width"]:
                raise ProtocolError(
                    f"纬行 {draft['weft_no']} 越界："
                    f"{draft['filled']}+{count} > 门幅 {draft['width']}"
                )
            draft["cells"].extend([draft["color"]] * count)
            draft["filled"] += count

    def on_row_end(self, loom_id):
        with self._lock:
            loom = self._require_loom(loom_id)
            draft = loom.draft
            if draft is None:
                raise ProtocolError("row_end 没有对应的 row_begin")
            if draft["filled"] != draft["width"]:
                raise ProtocolError(
                    f"纬行 {draft['weft_no']} 未铺满："
                    f"{draft['filled']}/{draft['width']}，不能定稿"
                )
            weft_no = draft["weft_no"]
            cells = tuple(draft["cells"])
            width = draft["width"]
            loom.rows[weft_no] = cells
            loom.widths[weft_no] = width
            loom.draft = None
            loom.next_weft = weft_no + 1
        self._emit(
            {
                "type": "row_end",
                "loom": loom_id,
                "weft": weft_no,
                "width": width,
            }
        )

    # ---- 查询接口（渲染 / 点选 / 测量都走这里）----
    def looms(self):
        with self._lock:
            return sorted(self._looms)

    def finalized_rows(self, loom_id):
        """返回 [(weft_no, cells_tuple), ...]，按纬号升序。"""
        with self._lock:
            loom = self._require_loom(loom_id)
            return [(w, loom.rows[w]) for w in sorted(loom.rows)]

    def draft_snapshot(self, loom_id):
        """未定稿纬行的只读快照；没有则返回 None。"""
        with self._lock:
            loom = self._require_loom(loom_id)
            d = loom.draft
            if d is None:
                return None
            return {
                "weft_no": d["weft_no"],
                "width": d["width"],
                "filled": d["filled"],
                "switches": d["switches"],
                "color": d["color"],
                "cells": tuple(d["cells"]),
            }

    def cell(self, loom_id, weft_no, col):
        """布面点选：返回 (color_id, finalized)。未定稿格子 finalized=False。"""
        with self._lock:
            loom = self._require_loom(loom_id)
            row = loom.rows.get(weft_no)
            if row is not None:
                if not 0 <= col < len(row):
                    raise IndexError(f"经格 {col} 超出纬行 {weft_no}")
                return row[col], True
            d = loom.draft
            if d is not None and d["weft_no"] == weft_no and 0 <= col < d["filled"]:
                return d["cells"][col], False
            raise KeyError(f"机台 {loom_id} 纬行 {weft_no} 经格 {col} 尚不可见")

    def fabric_width(self, loom_id):
        with self._lock:
            loom = self._require_loom(loom_id)
            if not loom.widths:
                return 0
            return max(loom.widths.values())
