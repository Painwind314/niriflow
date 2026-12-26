"""Clipboard data marshalling, chunking, and bitmap helpers for the Synergy/Deskflow protocol."""

import hashlib
import struct
import zlib
from dataclasses import dataclass, field

from loguru import logger

from .messages import DClipboardMsg
from .protocol_types import ClipboardChunkMark, ClipboardFormat

DEFAULT_CLIPBOARD_CHUNK_SIZE = 32 * 1024  # 32 KiB (Deskflow/Synergy standard)
DEFAULT_MAX_CLIPBOARD_SIZE = 16 * 1024 * 1024  # 16 MiB
MAX_CLIPBOARD_FORMATS = 32

_BMP_FILE_HEADER_SIZE = 14
_BMP_MAGIC = b'BM'
_BI_RGB = 0
_BI_BITFIELDS = 3
_PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
_MAX_IMAGE_PIXELS = 64_000_000  # 64 MP safety cap (~256 MiB RGBA)


@dataclass(slots=True)
class ClipboardData:
    """Multi-format clipboard container matching Deskflow/Synergy IClipboard."""

    formats: dict[ClipboardFormat, bytes] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return not self.formats

    @property
    def text(self) -> str | None:
        raw = self.formats.get(ClipboardFormat.TEXT)
        if raw is None:
            return None
        return raw.decode('utf-8', errors='replace')

    @property
    def html(self) -> str | None:
        raw = self.formats.get(ClipboardFormat.HTML)
        if raw is None:
            return None
        return raw.decode('utf-8', errors='replace')

    @property
    def bitmap(self) -> bytes | None:
        return self.formats.get(ClipboardFormat.BITMAP)

    @classmethod
    def from_text(cls, text: str) -> 'ClipboardData':
        normalized = text.replace('\r\n', '\n')
        return cls(formats={ClipboardFormat.TEXT: normalized.encode('utf-8')})


def marshall_clipboard(data: ClipboardData) -> bytes:
    """Serialize ClipboardData into Synergy/Deskflow IClipboard binary wire format.

    Layout (big-endian):
        uint32 num_formats
        for each format:
            uint32 format_id   (ClipboardFormat)
            uint32 data_size
            bytes[data_size]
    """
    ordered_items = [
        (fmt, data.formats[fmt])
        for fmt in (ClipboardFormat.TEXT, ClipboardFormat.BITMAP, ClipboardFormat.HTML)
        if fmt in data.formats
    ]
    out = bytearray(struct.pack('>I', len(ordered_items)))
    for fmt, raw in ordered_items:
        out.extend(struct.pack('>II', int(fmt), len(raw)))
        out.extend(raw)
    return bytes(out)


def unmarshall_clipboard(
    payload: bytes,
    *,
    max_formats: int = MAX_CLIPBOARD_FORMATS,
) -> ClipboardData:
    """Deserialize Synergy/Deskflow IClipboard binary wire format with strict bounds validation."""
    if not payload:
        return ClipboardData()

    total_len = len(payload)
    if total_len < 4:
        raise ValueError(f'Clipboard payload too short for format count: {total_len} bytes')

    (num_formats,) = struct.unpack_from('>I', payload, 0)
    if num_formats > max_formats:
        raise ValueError(f'Too many clipboard formats: {num_formats} (max {max_formats})')

    offset = 4
    formats: dict[ClipboardFormat, bytes] = {}
    for idx in range(num_formats):
        if offset + 8 > total_len:
            raise ValueError(
                f'Clipboard payload truncated at format {idx} header '
                f'(offset={offset}, total={total_len})'
            )
        fmt_id, size = struct.unpack_from('>II', payload, offset)
        offset += 8

        if size > total_len - offset:
            raise ValueError(
                f'Clipboard format {fmt_id} declares size={size}, '
                f'but only {total_len - offset} bytes remain'
            )

        raw = payload[offset : offset + size]
        offset += size

        try:
            fmt = ClipboardFormat(fmt_id)
        except ValueError:
            logger.opt(lazy=True).debug(
                '{log}', log=lambda fid=fmt_id: f'Ignoring unknown clipboard format ID: {fid}'
            )
            continue

        formats[fmt] = raw

    return ClipboardData(formats=formats)


def hash_clipboard_data(data: ClipboardData) -> bytes:
    """Return a deterministic SHA-256 digest of ClipboardData for change/echo detection."""
    return hashlib.sha256(marshall_clipboard(data)).digest()


def chunk_clipboard_data(
    clipboard_id: int,
    sequence: int,
    payload: bytes,
    *,
    chunk_size: int = DEFAULT_CLIPBOARD_CHUNK_SIZE,
) -> list[DClipboardMsg]:
    """Split marshalled clipboard payload into Protocol v1.6+ DCLP streaming messages."""
    if chunk_size <= 0:
        raise ValueError(f'chunk_size must be positive, got {chunk_size}')

    messages: list[DClipboardMsg] = [
        DClipboardMsg(
            identifier=clipboard_id,
            sequence=sequence,
            flag=int(ClipboardChunkMark.DATA_START),
            data=str(len(payload)).encode('ascii'),
        )
    ]

    for start in range(0, len(payload), chunk_size):
        messages.append(
            DClipboardMsg(
                identifier=clipboard_id,
                sequence=sequence,
                flag=int(ClipboardChunkMark.DATA_CHUNK),
                data=payload[start : start + chunk_size],
            )
        )

    messages.append(
        DClipboardMsg(
            identifier=clipboard_id,
            sequence=sequence,
            flag=int(ClipboardChunkMark.DATA_END),
            data=b'',
        )
    )
    return messages


@dataclass(slots=True)
class _TransferBuffer:
    sequence: int
    expected_size: int
    buffer: bytearray = field(default_factory=bytearray)


class ClipboardChunkAssembler:
    """Reassembles incoming DCLP chunks per clipboard ID with strict size limits."""

    def __init__(self, max_size: int = DEFAULT_MAX_CLIPBOARD_SIZE):
        self.max_size = max_size
        self._transfers: dict[int, _TransferBuffer] = {}

    def reset(self, clipboard_id: int | None = None) -> None:
        if clipboard_id is None:
            self._transfers.clear()
        else:
            self._transfers.pop(clipboard_id, None)

    def feed(self, msg: DClipboardMsg) -> bytes | None:
        """Process one incoming DClipboardMsg.

        Returns the complete reassembled marshalled bytes when a transfer finishes,
        or None while still assembling or if a malformed/oversized transfer is dropped.
        """
        cid = msg.identifier
        flag = msg.flag
        data = msg.data

        if flag == ClipboardChunkMark.SINGLE:
            self._transfers.pop(cid, None)
            if len(data) > self.max_size:
                logger.warning(
                    f'Dropping oversized single clipboard payload for id={cid}: '
                    f'{len(data)} > {self.max_size}'
                )
                return None
            return data

        if flag == ClipboardChunkMark.DATA_START:
            try:
                expected_size = int(data.decode('ascii').strip())
            except (UnicodeDecodeError, ValueError) as exc:
                logger.warning(f'Invalid clipboard DATA_START size for id={cid}: {exc}')
                self._transfers.pop(cid, None)
                return None

            if expected_size < 0 or expected_size > self.max_size:
                logger.warning(
                    f'Rejecting clipboard transfer for id={cid}: '
                    f'declared size={expected_size} exceeds limit {self.max_size}'
                )
                self._transfers.pop(cid, None)
                return None

            self._transfers[cid] = _TransferBuffer(
                sequence=msg.sequence,
                expected_size=expected_size,
            )
            return None

        if flag == ClipboardChunkMark.DATA_CHUNK:
            transfer = self._transfers.get(cid)
            if transfer is None:
                logger.warning(f'Received clipboard DATA_CHUNK without DATA_START for id={cid}')
                return None

            if msg.sequence != transfer.sequence:
                logger.warning(
                    f'Clipboard sequence mismatch for id={cid}: '
                    f'expected {transfer.sequence}, got {msg.sequence}'
                )
                self._transfers.pop(cid, None)
                return None

            new_size = len(transfer.buffer) + len(data)
            if new_size > transfer.expected_size or new_size > self.max_size:
                logger.warning(
                    f'Clipboard DATA_CHUNK overflow for id={cid}: '
                    f'{new_size} > expected {transfer.expected_size} (max {self.max_size})'
                )
                self._transfers.pop(cid, None)
                return None

            transfer.buffer.extend(data)
            return None

        if flag == ClipboardChunkMark.DATA_END:
            transfer = self._transfers.pop(cid, None)
            if transfer is None:
                logger.warning(f'Received clipboard DATA_END without DATA_START for id={cid}')
                return None

            if msg.sequence != transfer.sequence:
                logger.warning(
                    f'Clipboard DATA_END sequence mismatch for id={cid}: '
                    f'expected {transfer.sequence}, got {msg.sequence}'
                )
                return None

            if len(transfer.buffer) != transfer.expected_size:
                logger.warning(
                    f'Corrupted clipboard transfer for id={cid}: '
                    f'expected {transfer.expected_size} bytes, got {len(transfer.buffer)}'
                )
                return None

            return bytes(transfer.buffer)

        logger.warning(f'Unknown clipboard chunk flag {flag} for id={cid}')
        self._transfers.pop(cid, None)
        return None


def dib_to_bmp(dib: bytes) -> bytes:
    """Prepend a 14-byte BITMAPFILEHEADER to raw Windows DIB bytes (Synergy kBitmap)."""
    if not dib:
        raise ValueError('Empty DIB data')
    if dib[:2] == _BMP_MAGIC:
        return dib
    if len(dib) < 40:
        raise ValueError(f'DIB header too small: {len(dib)} bytes')

    (bi_size,) = struct.unpack_from('<I', dib, 0)
    if bi_size < 40 or bi_size > len(dib):
        raise ValueError(f'Invalid BITMAPINFOHEADER size: {bi_size}')

    (bi_bit_count,) = struct.unpack_from('<H', dib, 14)
    (bi_compression,) = struct.unpack_from('<I', dib, 16)
    (bi_clr_used,) = struct.unpack_from('<I', dib, 32)

    if bi_compression == _BI_BITFIELDS and bi_size == 40:
        extra_bytes = 12
    elif bi_clr_used > 0:
        extra_bytes = bi_clr_used * 4
    elif bi_bit_count <= 8:
        extra_bytes = (1 << bi_bit_count) * 4
    else:
        extra_bytes = 0

    pixel_offset = _BMP_FILE_HEADER_SIZE + bi_size + extra_bytes
    file_size = _BMP_FILE_HEADER_SIZE + len(dib)
    if pixel_offset > file_size:
        pixel_offset = _BMP_FILE_HEADER_SIZE + bi_size

    header = struct.pack('<2sIHHI', _BMP_MAGIC, file_size, 0, 0, pixel_offset)
    return header + dib


def bmp_to_dib(bmp: bytes) -> bytes:
    """Strip the 14-byte BITMAPFILEHEADER from a BMP file to produce Synergy kBitmap DIB bytes."""
    if len(bmp) <= _BMP_FILE_HEADER_SIZE or bmp[:2] != _BMP_MAGIC:
        raise ValueError('Invalid BMP file data')
    return bmp[_BMP_FILE_HEADER_SIZE:]


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack('>I', len(data)) + chunk_type + data + struct.pack('>I', crc)


def _mask_byte_index(mask: int) -> int:
    """Return byte index (0..3) in a little-endian 32-bit pixel for a single-byte bitmask."""
    mapping = {
        0x000000FF: 0,
        0x0000FF00: 1,
        0x00FF0000: 2,
        0xFF000000: 3,
    }
    if mask not in mapping:
        raise ValueError(f'Unsupported 32-bit DIB channel mask: {hex(mask)}')
    return mapping[mask]


def dib_to_png(dib: bytes) -> bytes:
    """Convert 24-bit or 32-bit Windows DIB bytes (Synergy kBitmap) into PNG bytes using stdlib."""
    if not dib:
        raise ValueError('Empty DIB data')
    if dib[:2] == _BMP_MAGIC:
        dib = bmp_to_dib(dib)
    if len(dib) < 40:
        raise ValueError(f'DIB header too small: {len(dib)} bytes')

    (
        bi_size,
        width,
        height,
        _planes,
        bit_count,
        compression,
        _size_image,
        _x_ppm,
        _y_ppm,
        clr_used,
        _clr_important,
    ) = struct.unpack_from('<IiiHHIIiiII', dib, 0)

    if bi_size < 40 or bi_size > len(dib):
        raise ValueError(f'Invalid BITMAPINFOHEADER size: {bi_size}')
    if width <= 0 or height == 0:
        raise ValueError(f'Invalid DIB dimensions: {width}x{height}')
    abs_height = abs(height)
    if width * abs_height > _MAX_IMAGE_PIXELS:
        raise ValueError(f'DIB image too large: {width}x{abs_height}')
    if bit_count not in (24, 32):
        raise ValueError(f'Unsupported DIB bit depth for PNG conversion: {bit_count}')
    if compression not in (_BI_RGB, _BI_BITFIELDS):
        raise ValueError(f'Unsupported DIB compression: {compression}')

    # Determine channel byte offsets and pixel start
    pixel_offset = bi_size
    r_idx, g_idx, b_idx, a_idx = 2, 1, 0, 3
    if compression == _BI_BITFIELDS:
        if bit_count != 32:
            raise ValueError('BI_BITFIELDS is only supported for 32-bit DIB')
        mask_offset = 40
        if len(dib) < mask_offset + 12:
            raise ValueError('DIB truncated before BI_BITFIELDS masks')
        r_mask, g_mask, b_mask = struct.unpack_from('<III', dib, mask_offset)
        r_idx = _mask_byte_index(r_mask)
        g_idx = _mask_byte_index(g_mask)
        b_idx = _mask_byte_index(b_mask)
        if bi_size >= 56:
            (a_mask,) = struct.unpack_from('<I', dib, 52)
            a_idx = _mask_byte_index(a_mask) if a_mask else -1
        else:
            a_idx = -1
        if bi_size == 40:
            pixel_offset = 52
    elif clr_used > 0:
        pixel_offset += clr_used * 4

    bpp = bit_count // 8
    row_bytes = width * bpp
    row_stride = (row_bytes + 3) & ~3
    required_size = pixel_offset + row_stride * abs_height
    if required_size > len(dib):
        raise ValueError(f'DIB pixel buffer truncated: need {required_size} bytes, got {len(dib)}')

    # Bottom-up if height > 0, top-down if height < 0
    row_indices = range(abs_height - 1, -1, -1) if height > 0 else range(abs_height)

    if bit_count == 24:
        color_type = 2  # RGB
        raw = bytearray((1 + width * 3) * abs_height)
        dst_stride = 1 + width * 3
        for out_y, src_y in enumerate(row_indices):
            src_start = pixel_offset + src_y * row_stride
            src_row = dib[src_start : src_start + row_bytes]
            dst_start = out_y * dst_stride
            raw[dst_start] = 0  # Filter None
            p = dst_start + 1
            raw[p : p + row_bytes : 3] = src_row[2::3]
            raw[p + 1 : p + row_bytes : 3] = src_row[1::3]
            raw[p + 2 : p + row_bytes : 3] = src_row[0::3]
    else:
        # Check whether 32-bit DIB carries meaningful alpha (Windows/macOS often leaves alpha=0)
        has_alpha = False
        if a_idx >= 0:
            for src_y in range(abs_height):
                src_start = pixel_offset + src_y * row_stride
                src_row = dib[src_start : src_start + row_bytes]
                if any(src_row[a_idx::4]):
                    has_alpha = True
                    break

        if has_alpha:
            color_type = 6  # RGBA
            raw = bytearray((1 + width * 4) * abs_height)
            dst_stride = 1 + width * 4
            for out_y, src_y in enumerate(row_indices):
                src_start = pixel_offset + src_y * row_stride
                src_row = dib[src_start : src_start + row_bytes]
                dst_start = out_y * dst_stride
                raw[dst_start] = 0
                p = dst_start + 1
                raw[p : p + row_bytes : 4] = src_row[r_idx::4]
                raw[p + 1 : p + row_bytes : 4] = src_row[g_idx::4]
                raw[p + 2 : p + row_bytes : 4] = src_row[b_idx::4]
                raw[p + 3 : p + row_bytes : 4] = src_row[a_idx::4]
        else:
            color_type = 2  # RGB (opaque)
            dst_row_bytes = width * 3
            dst_stride = 1 + dst_row_bytes
            raw = bytearray(dst_stride * abs_height)
            for out_y, src_y in enumerate(row_indices):
                src_start = pixel_offset + src_y * row_stride
                src_row = dib[src_start : src_start + row_bytes]
                dst_start = out_y * dst_stride
                raw[dst_start] = 0
                p = dst_start + 1
                raw[p : p + dst_row_bytes : 3] = src_row[r_idx::4]
                raw[p + 1 : p + dst_row_bytes : 3] = src_row[g_idx::4]
                raw[p + 2 : p + dst_row_bytes : 3] = src_row[b_idx::4]

    ihdr = struct.pack('>IIBBBBB', width, abs_height, 8, color_type, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return (
        _PNG_SIGNATURE
        + _png_chunk(b'IHDR', ihdr)
        + _png_chunk(b'IDAT', idat)
        + _png_chunk(b'IEND', b'')
    )


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter_png_scanlines(raw: bytes, width: int, height: int, bpp: int) -> list[bytes]:
    row_bytes = width * bpp
    expected = (1 + row_bytes) * height
    if len(raw) < expected:
        raise ValueError(f'PNG image data truncated: need {expected} bytes, got {len(raw)}')

    rows: list[bytes] = []
    prev = bytes(row_bytes)
    offset = 0
    for _ in range(height):
        filt = raw[offset]
        offset += 1
        scan = raw[offset : offset + row_bytes]
        offset += row_bytes

        if filt == 0:
            cur = bytes(scan)
        elif filt == 1:
            buf = bytearray(scan)
            for i in range(bpp, row_bytes):
                buf[i] = (buf[i] + buf[i - bpp]) & 0xFF
            cur = bytes(buf)
        elif filt == 2:
            buf = bytearray(row_bytes)
            for i in range(row_bytes):
                buf[i] = (scan[i] + prev[i]) & 0xFF
            cur = bytes(buf)
        elif filt == 3:
            buf = bytearray(row_bytes)
            for i in range(row_bytes):
                left = buf[i - bpp] if i >= bpp else 0
                buf[i] = (scan[i] + ((left + prev[i]) >> 1)) & 0xFF
            cur = bytes(buf)
        elif filt == 4:
            buf = bytearray(row_bytes)
            for i in range(row_bytes):
                a = buf[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                buf[i] = (scan[i] + _paeth_predictor(a, b, c)) & 0xFF
            cur = bytes(buf)
        else:
            raise ValueError(f'Unsupported PNG scanline filter type: {filt}')

        rows.append(cur)
        prev = cur

    return rows


def png_to_dib(png: bytes) -> bytes:
    """Convert 8-bit non-interlaced RGB/RGBA/Grayscale PNG bytes into Windows DIB (Synergy kBitmap)."""
    if len(png) < 33 or png[:8] != _PNG_SIGNATURE:
        raise ValueError('Invalid PNG signature')

    offset = 8
    ihdr_data: bytes | None = None
    idat_parts: list[bytes] = []
    total_len = len(png)

    while offset + 12 <= total_len:
        (chunk_len,) = struct.unpack_from('>I', png, offset)
        chunk_type = png[offset + 4 : offset + 8]
        data_start = offset + 8
        data_end = data_start + chunk_len
        if data_end + 4 > total_len:
            raise ValueError(f'Truncated PNG chunk {chunk_type!r}')
        chunk_data = png[data_start:data_end]
        offset = data_end + 4

        if chunk_type == b'IHDR':
            ihdr_data = chunk_data
        elif chunk_type == b'IDAT':
            idat_parts.append(chunk_data)
        elif chunk_type == b'IEND':
            break

    if ihdr_data is None or len(ihdr_data) != 13:
        raise ValueError('Missing or invalid PNG IHDR chunk')

    width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
        '>IIBBBBB', ihdr_data
    )
    if width <= 0 or height <= 0:
        raise ValueError(f'Invalid PNG dimensions: {width}x{height}')
    if width * height > _MAX_IMAGE_PIXELS:
        raise ValueError(f'PNG image too large: {width}x{height}')
    if bit_depth != 8 or comp != 0 or filt != 0 or interlace != 0:
        raise ValueError(
            f'Unsupported PNG format (depth={bit_depth}, comp={comp}, '
            f'filter={filt}, interlace={interlace})'
        )

    bpp_map = {0: 1, 2: 3, 4: 2, 6: 4}
    if color_type not in bpp_map:
        raise ValueError(f'Unsupported PNG color type: {color_type}')
    bpp = bpp_map[color_type]

    max_raw = (1 + width * bpp) * height
    decompressor = zlib.decompressobj()
    try:
        raw = decompressor.decompress(b''.join(idat_parts), max_raw + 1)
    except zlib.error as exc:
        raise ValueError(f'Failed to decompress PNG IDAT: {exc}') from exc

    rows = _unfilter_png_scanlines(raw, width, height, bpp)

    # Emit bottom-up 32-bit BGRA for alpha formats (4, 6) and 24-bit BGR for opaque formats (0, 2)
    if color_type in (4, 6):
        out_bpp = 4
        dib_bit_count = 32
        row_stride = width * 4
        pixels = bytearray(row_stride * height)
        for dst_y, src_row in enumerate(reversed(rows)):
            p = dst_y * row_stride
            if color_type == 6:  # RGBA -> BGRA
                pixels[p : p + row_stride : 4] = src_row[2::4]
                pixels[p + 1 : p + row_stride : 4] = src_row[1::4]
                pixels[p + 2 : p + row_stride : 4] = src_row[0::4]
                pixels[p + 3 : p + row_stride : 4] = src_row[3::4]
            else:  # Grayscale + Alpha -> BGRA
                gray = src_row[0::2]
                alpha = src_row[1::2]
                pixels[p : p + row_stride : 4] = gray
                pixels[p + 1 : p + row_stride : 4] = gray
                pixels[p + 2 : p + row_stride : 4] = gray
                pixels[p + 3 : p + row_stride : 4] = alpha
    else:
        out_bpp = 3
        dib_bit_count = 24
        row_bytes = width * out_bpp
        row_stride = (row_bytes + 3) & ~3
        pixels = bytearray(row_stride * height)
        for dst_y, src_row in enumerate(reversed(rows)):
            p = dst_y * row_stride
            if color_type == 2:  # RGB -> BGR
                pixels[p : p + row_bytes : 3] = src_row[2::3]
                pixels[p + 1 : p + row_bytes : 3] = src_row[1::3]
                pixels[p + 2 : p + row_bytes : 3] = src_row[0::3]
            else:  # Grayscale -> BGR
                pixels[p : p + row_bytes : 3] = src_row
                pixels[p + 1 : p + row_bytes : 3] = src_row
                pixels[p + 2 : p + row_bytes : 3] = src_row

    header = struct.pack(
        '<IiiHHIIiiII',
        40,
        width,
        height,
        1,
        dib_bit_count,
        _BI_RGB,
        len(pixels),
        0,
        0,
        0,
        0,
    )
    return header + bytes(pixels)
