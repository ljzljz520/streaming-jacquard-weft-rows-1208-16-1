"""四色菱形样稿生成。

布面为 size×size 的方格，按到中心的曼哈顿距离分成四个色环，色号
1..4，天然保证每条纬行内部至少跨两色、颜色切换频繁，适合做流式
任意切割的还原测试。
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard import wire

# 大色号：varint 编码为多字节（300 = 0xAC 0x02），专门用来验证
# 「从色号字节中间切开再续传」。
LARGE_COLOR_BASE = 300


def diamond_rows(size=24, color_base=1):
    """返回四色菱形的金样：list[tuple[int]]，每行一个色号元组。"""
    center = (size - 1) / 2
    max_dist = 2 * center
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            dist = abs(x - center) + abs(y - center)
            band = min(3, int(4 * dist / (max_dist + 1e-9)))
            row.append(color_base + band)
        rows.append(tuple(row))
    return rows


def encode_rows(loom_id, rows, start_weft=0):
    """把金样编码成线格式字节流（游程：color + fill）。"""
    out = bytearray()
    out += wire.begin_loom(loom_id)
    for weft, row in enumerate(rows, start=start_weft):
        out += wire.row_begin(loom_id, weft, len(row))
        run_color = None
        run_len = 0
        for color_id in row:
            if color_id == run_color:
                run_len += 1
            else:
                if run_len:
                    out += wire.fill(loom_id, run_len)
                run_color = color_id
                run_len = 1
                out += wire.color(loom_id, color_id)
        if run_len:
            out += wire.fill(loom_id, run_len)
        out += wire.row_end(loom_id)
    return bytes(out)


def write_sample_package(directory, size=24, loom_id=1):
    import os

    rows = diamond_rows(size)
    stream = encode_rows(loom_id, rows)
    os.makedirs(directory, exist_ok=True)

    bin_path = os.path.join(directory, "four_color_diamond.jac")
    with open(bin_path, "wb") as f:
        f.write(stream)

    meta = {
        "loom_id": loom_id,
        "size": size,
        "width": size,
        "height": size,
        "colors": [1, 2, 3, 4],
        "rows": [list(r) for r in rows],
    }
    json_path = os.path.join(directory, "four_color_diamond.golden.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    # 手织分色样：纯文本逐格列出色号。
    txt_path = os.path.join(directory, "four_color_diamond.handloom.txt")
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write("# 手织分色样 四色菱形 色号 1-4\n")
        for weft, row in enumerate(rows):
            f.write(f"{weft:03d} | " + " ".join(f"{c:>2}" for c in row) + "\n")

    return bin_path, json_path, txt_path, rows, stream


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "samples"
    paths = write_sample_package(target)
    for p in paths[:3]:
        print(p)
