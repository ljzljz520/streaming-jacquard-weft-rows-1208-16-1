"""提花纹样的流传输线格式。

一帧 = 标签字节 + 若干无符号 LEB128 变长整数。多字节整数可以被任意
切成两段在不同数据块里送达，解析器逐字节拼回，因此「从任意色号中间
切开再续传」与整段一次读完得到完全相同的整数与帧序列。
"""

TAG_BEGIN_LOOM = 0x01
TAG_DOFF = 0x02
TAG_ROW_BEGIN = 0x03
TAG_ROW_END = 0x04
TAG_COLOR = 0x05
TAG_FILL = 0x06

ALL_TAGS = frozenset(
    {TAG_BEGIN_LOOM, TAG_DOFF, TAG_ROW_BEGIN, TAG_COLOR, TAG_FILL, TAG_ROW_END}
)


def encode_varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("varint 只能编码非负整数")
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _frame(tag: int, *fields: int) -> bytes:
    return bytes([tag]) + b"".join(encode_varint(f) for f in fields)


def begin_loom(loom_id: int) -> bytes:
    return _frame(TAG_BEGIN_LOOM, loom_id)


def doff(loom_id: int) -> bytes:
    return _frame(TAG_DOFF, loom_id)


def row_begin(loom_id: int, weft_no: int, width: int) -> bytes:
    return _frame(TAG_ROW_BEGIN, loom_id, weft_no, width)


def color(loom_id: int, color_id: int) -> bytes:
    return _frame(TAG_COLOR, loom_id, color_id)


def fill(loom_id: int, count: int) -> bytes:
    return _frame(TAG_FILL, loom_id, count)


def row_end(loom_id: int) -> bytes:
    return _frame(TAG_ROW_END, loom_id)
