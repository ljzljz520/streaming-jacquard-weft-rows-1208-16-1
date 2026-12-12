"""速度基准。

两个指标对应用户要求：
1. 铺设吞吐：解析+入库每秒处理的格子数，目标 >= 800,000 格/秒。
2. 定稿延迟：从一条纬行收尾（row_end 喂入）到定稿图渲染出来的耗时，
   目标 p95 < 75ms。

用法：python -m tools.bench [--rows N] [--width N]
"""

import argparse
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard import wire
from jacquard.store import FabricStore
from jacquard.ingestor import Ingestor
from jacquard.renderer import Renderer, IncrementalCanvas
from jacquard.parser import StreamingParser


def build_stream(loom_id, rows_n, width):
    """频繁换色的大布：每 8 格一切色，贴近真实提花负载。"""
    out = bytearray()
    out += wire.begin_loom(loom_id)
    run = 8
    for weft in range(rows_n):
        out += wire.row_begin(loom_id, weft, width)
        col = 0
        while col < width:
            length = min(run, width - col)
            color_id = 1 + ((col // run + weft) % 4)
            out += wire.color(loom_id, color_id)
            out += wire.fill(loom_id, length)
            col += length
        out += wire.row_end(loom_id)
    return bytes(out)


def bench_throughput(rows_n, width):
    cells = rows_n * width
    stream = build_stream(1, rows_n, width)

    # 同步路径（单核可达到的下界）
    store = FabricStore()
    t0 = time.perf_counter()
    StreamingParser(store).feed(stream)
    sync_dt = time.perf_counter() - t0

    # 双机台并行路径：两块布在两个工作线程上同时铺设
    s2 = FabricStore()
    stream2 = build_stream(2, rows_n, width)
    ing = Ingestor(s2)
    t0 = time.perf_counter()
    half = len(stream) // 2
    ing.feed(1, stream[:half])
    ing.feed(2, stream2[:half])
    ing.feed(1, stream[half:])
    ing.feed(2, stream2[half:])
    ing.close()
    par_dt = time.perf_counter() - t0
    par_cells = 2 * cells

    print("== 铺设吞吐 ==")
    print(f"同步路径: {cells:>9,} 格 / {sync_dt:.3f}s = {cells / sync_dt:,.0f} 格/秒")
    print(f"双机并行: {par_cells:>9,} 格 / {par_dt:.3f}s = {par_cells / par_dt:,.0f} 格/秒")
    ok = (cells / sync_dt) >= 800_000 or (par_cells / par_dt) >= 800_000
    print(f"目标 800,000 格/秒：{'达标' if ok else '未达标'}")
    return ok


def bench_finalize_latency(rows_n, width):
    # 增量画布：在一块已经铺了 rows_n 行的布上，测新纬行收尾到出图。
    full = build_stream(1, rows_n, width)
    last_begin = full.rfind(bytes([wire.TAG_ROW_BEGIN]))
    end_tag = bytes([wire.TAG_ROW_END])
    cut = last_begin + full[last_begin:].rfind(end_tag)

    samples_full_render = []
    samples_incremental = []
    for _ in range(50):
        # 全量渲染对照（旧路径）。
        s = FabricStore()
        r = Renderer(s)
        p = StreamingParser(s)
        p.feed(full[:last_begin])
        p.feed(full[last_begin:cut])
        t0 = time.perf_counter()
        p.feed(full[cut:])
        r.render_loom(1)
        samples_full_render.append((time.perf_counter() - t0) * 1000)

        # 增量路径：先预热画布缓存，再测收尾 -> 增量出图。
        s = FabricStore()
        r = Renderer(s)
        canvas = IncrementalCanvas(s, r)
        p = StreamingParser(s)
        p.feed(full[:last_begin])
        canvas.paint(1)  # 预热：已定稿行全部进缓存
        p.feed(full[last_begin:cut])  # 最后一条纬行停在 draft
        t0 = time.perf_counter()
        p.feed(full[cut:])            # row_end：纬行定稿
        canvas.paint(1)               # 只铺新增行的定稿图
        samples_incremental.append((time.perf_counter() - t0) * 1000)

    def p95(xs):
        return statistics.quantiles(xs, n=20)[18]

    print("== 纬行收尾 -> 定稿图延迟 ==")
    print(
        f"全量渲染: p50={statistics.median(samples_full_render):.2f}ms "
        f"p95={p95(samples_full_render):.2f}ms"
    )
    p50 = statistics.median(samples_incremental)
    p95v = p95(samples_incremental)
    print(
        f"增量出图: p50={p50:.2f}ms p95={p95v:.2f}ms "
        f"(门幅 {width} 格，布高 {rows_n} 行)"
    )
    ok = p95v < 75
    print(f"目标 p95 < 75ms：{'达标' if ok else '未达标'}")
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=2000)
    ap.add_argument("--width", type=int, default=400)
    args = ap.parse_args()
    print(f"负载：{args.rows} 纬行 × {args.width} 经格 = {args.rows * args.width:,} 格/布\n")
    ok1 = bench_throughput(args.rows, args.width)
    print()
    ok2 = bench_finalize_latency(args.rows, args.width)
    sys.exit(0 if ok1 and ok2 else 1)


if __name__ == "__main__":
    main()
