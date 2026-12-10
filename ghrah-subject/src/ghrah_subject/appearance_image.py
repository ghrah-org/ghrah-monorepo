"""从外观图片的实际字节读取受支持的格式与有界尺寸。"""

from .storage import SubjectError

MAX_PIXELS = 16_000_000
PNG = b"\x89PNG\r\n\x1a\n"
JPEG_FRAME_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def _jpeg_size(data: bytes | bytearray) -> tuple[int, int]:
    if not data.endswith(b"\xff\xd9"):
        raise ValueError
    offset = 2
    while offset < len(data) and data[offset] == 0xFF:
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        marker = data[offset]
        offset += 1
        length = int.from_bytes(data[offset : offset + 2], "big")
        if length < 2 or offset + length > len(data) or marker in (0xD9, 0xDA):
            break
        if marker in JPEG_FRAME_MARKERS and length >= 8:
            height = int.from_bytes(data[offset + 3 : offset + 5], "big")
            width = int.from_bytes(data[offset + 5 : offset + 7], "big")
            return width, height
        offset += length
    raise ValueError


def _webp_size(data: bytes | bytearray) -> tuple[int, int]:
    if int.from_bytes(data[4:8], "little") + 8 != len(data):
        raise ValueError
    length = int.from_bytes(data[16:20], "little")
    if length + 20 > len(data):
        raise ValueError
    match data[12:16]:
        case b"VP8X" if length == 10 and len(data) > 38:
            return (
                1 + int.from_bytes(data[24:27], "little"),
                1 + int.from_bytes(data[27:30], "little"),
            )
        case b"VP8L" if length > 5 and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
        case b"VP8 " if length > 10 and data[23:26] == b"\x9d\x01\x2a":
            return (
                int.from_bytes(data[26:28], "little") & 0x3FFF,
                int.from_bytes(data[28:30], "little") & 0x3FFF,
            )
        case _:
            raise ValueError


def image_format(data: bytes | bytearray) -> tuple[str, int, int]:
    """校验容器头、格式和像素预算，完整解码由浏览器完成。"""
    try:
        if (
            len(data) > 45
            and data.startswith(PNG + b"\x00\x00\x00\x0dIHDR")
            and data.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
            and b"IDAT" in data[33:-12]
        ):
            mime = "image/png"
            width = int.from_bytes(data[16:20], "big")
            height = int.from_bytes(data[20:24], "big")
        elif data.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
            width, height = _jpeg_size(data)
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP" and len(data) >= 26:
            mime = "image/webp"
            width, height = _webp_size(data)
        else:
            raise ValueError
    except (ValueError, IndexError) as exc:
        raise SubjectError("INVALID_PACKAGE", "背景图必须是有效的 PNG、JPEG 或 WebP") from exc
    if not width or not height or width * height > MAX_PIXELS:
        raise SubjectError("TOO_LARGE", "背景图尺寸超出 1600 万像素")
    return mime, width, height
