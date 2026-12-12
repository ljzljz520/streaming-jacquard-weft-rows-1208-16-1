"""启动预览服务并流式喂入四色菱形样稿。

用法：
  python -m tools.demo                # 整段随机切块边收边铺
  python -m tools.demo --partial      # 停在一条未收尾纬行，保留预览雏形
默认 http://127.0.0.1:8000/
"""

import argparse
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jacquard.server import PreviewServer
from jacquard import wire
from tools.sample_maker import write_sample_package

LOOM = 1


def random_chunks(data, seed=7, max_chunk=11):
    rng = random.Random(seed)
    pos = 0
    while pos < len(data):
        step = rng.randint(1, max_chunk)
        yield data[pos : pos + step]
        pos += step


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--partial", action="store_true", help="只传到一半，保留未定稿纬行")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()

    bin_path, _json, _txt, rows, stream = write_sample_package("samples", loom_id=LOOM)
    server = PreviewServer(port=args.port)

    import threading

    def pump():
        time.sleep(0.5)
        data = stream
        if args.partial:
            # 截到某条纬行的 color/fill 中间，保证最后一条纬行没收尾。
            target_row = len(rows) - 4

            def encode_row(loom, weft, row):
                out = wire.row_begin(loom, weft, len(row))
                run_color = None
                run_len = 0
                for c in row:
                    if c == run_color:
                        run_len += 1
                    else:
                        if run_len:
                            out += wire.fill(loom, run_len)
                        run_color, run_len = c, 1
                        out += wire.color(loom, c)
                if run_len:
                    out += wire.fill(loom, run_len)
                return out

            prefix = wire.begin_loom(LOOM)
            for weft, row in enumerate(rows[:target_row]):
                prefix += encode_row(LOOM, weft, row) + wire.row_end(LOOM)
            # 下一条纬行只发 row_begin + 首色一段 + 第二支梭切换，横跨两色且不收尾。
            row = rows[target_row]
            cut = len(row) // 2
            prefix += wire.row_begin(LOOM, target_row, len(row))
            prefix += wire.color(LOOM, row[0]) + wire.fill(LOOM, cut)
            prefix += wire.color(LOOM, row[len(row) // 2])  # 第二支梭切换
            data = prefix

        for chunk in random_chunks(data):
            server.feed(chunk)
            time.sleep(0.03)

    threading.Thread(target=pump, daemon=True).start()
    print(f"预览服务已启动：http://127.0.0.1:{args.port}/ （Ctrl+C 退出）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
