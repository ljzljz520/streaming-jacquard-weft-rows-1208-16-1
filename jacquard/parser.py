"""按字节消费的流式帧解析器。

feed() 可以接受任意长度的数据块：多字节 varint 与整帧都允许跨块。
解析器只负责把字节还原成帧并回调 sink，不持有任何织带语义状态，
因此同一段字节无论被切成多少块、在哪个字节切，回调序列都一致。
"""


class ProtocolError(ValueError):
    """违反线格式或织带协议时抛出。"""


class _NeedData(Exception):
    """当前缓冲区不够一帧，等待后续数据块。"""


_VARINT_LIMIT_BYTES = 10
_VARINT_MAX_VALUE = (1 << 64) - 1


class StreamingParser:
    def __init__(self, sink):
        # sink 需要实现：on_begin_loom / on_doff / on_row_begin /
        # on_color / on_fill / on_row_end，参数均为 int。
        self._sink = sink
        self._buf = bytearray()
        self._pos = 0
        self._frame_start = 0

    def feed(self, chunk: bytes) -> None:
        if chunk:
            self._buf.extend(chunk)
        # _pump 每次都从缓冲起点解析；遇到数据不足时回退到当前帧起点，
        # 保留帧内已经读过的字节，等后续数据块补齐再重试。
        while True:
            self._pos = 0
            self._frame_start = 0
            try:
                self._pump()
            except _NeedData:
                del self._buf[: self._frame_start]
                return
            else:
                del self._buf[: self._pos]
                if not self._buf:
                    return

    def _pump(self) -> None:
        while self._pos < len(self._buf):
            self._frame_start = self._pos
            tag = self._read_byte()
            if tag == 0x01:
                self._sink.on_begin_loom(self._read_varint())
            elif tag == 0x02:
                self._sink.on_doff(self._read_varint())
            elif tag == 0x03:
                loom_id = self._read_varint()
                weft_no = self._read_varint()
                width = self._read_varint()
                self._sink.on_row_begin(loom_id, weft_no, width)
            elif tag == 0x04:
                self._sink.on_row_end(self._read_varint())
            elif tag == 0x05:
                loom_id = self._read_varint()
                color_id = self._read_varint()
                self._sink.on_color(loom_id, color_id)
            elif tag == 0x06:
                loom_id = self._read_varint()
                count = self._read_varint()
                self._sink.on_fill(loom_id, count)
            else:
                raise ProtocolError(f"未知帧标签 0x{tag:02x}")

    def _read_byte(self) -> int:
        if self._pos >= len(self._buf):
            raise _NeedData
        b = self._buf[self._pos]
        self._pos += 1
        return b

    def _read_varint(self) -> int:
        result = 0
        shift = 0
        for size in range(1, _VARINT_LIMIT_BYTES + 1):
            b = self._read_byte()
            result |= (b & 0x7F) << shift
            if not (b & 0x80):
                if result > _VARINT_MAX_VALUE:
                    raise ProtocolError("varint 超过 64 位上限")
                return result
            shift += 7
            if size == _VARINT_LIMIT_BYTES:
                raise ProtocolError("varint 超过 64 位上限")
