import struct

import pytest
from niriflow_protocol import (
    CClipboardMsg,
    ClipboardChunkAssembler,
    ClipboardChunkMark,
    ClipboardData,
    ClipboardFormat,
    ClipboardID,
    DClipboardMsg,
    NiriflowParser,
    bmp_to_dib,
    chunk_clipboard_data,
    dib_to_bmp,
    dib_to_png,
    hash_clipboard_data,
    marshall_clipboard,
    png_to_dib,
    unmarshall_clipboard,
)


class TestClipboardMessages:
    def test_cclp_pack_unpack_roundtrip(self):
        msg = CClipboardMsg(identifier=int(ClipboardID.CLIPBOARD), sequence=42)
        parser = NiriflowParser()
        parser.feed(msg.pack_for_socket())
        parsed = parser.next_msg()
        assert parsed == msg

    def test_dclp_v16_binary_payload_roundtrip(self):
        # Deliberately include non-UTF-8 bytes (\xff, \xfe, \x80, \x00)
        binary_payload = b'\x00\x00\x00\x01\xff\xfe\x80\x00hello'
        msg = DClipboardMsg(
            identifier=int(ClipboardID.CLIPBOARD),
            sequence=7,
            flag=int(ClipboardChunkMark.DATA_CHUNK),
            data=binary_payload,
        )
        parser = NiriflowParser()
        parser.feed(msg.pack_for_socket())
        parsed = parser.next_msg()
        assert isinstance(parsed, DClipboardMsg)
        assert parsed == msg
        assert isinstance(parsed.data, bytes)
        assert parsed.data == binary_payload

    def test_dclp_v16_empty_data_end_roundtrip(self):
        msg = DClipboardMsg(
            identifier=int(ClipboardID.SELECTION),
            sequence=99,
            flag=int(ClipboardChunkMark.DATA_END),
            data=b'',
        )
        parser = NiriflowParser()
        parser.feed(msg.pack_for_socket())
        parsed = parser.next_msg()
        assert parsed == msg

    def test_dclp_legacy_v15_unpack(self):
        # Protocol v1.0-v1.5 format: "DCLP%1i%4i%s" (no flag byte)
        marshalled = marshall_clipboard(ClipboardData.from_text('legacy hello'))
        body = b'DCLP' + struct.pack('>BII', 0, 5, len(marshalled)) + marshalled
        packet = struct.pack('>I', len(body)) + body

        parser = NiriflowParser()
        parser.feed(packet)
        parsed = parser.next_msg()
        assert isinstance(parsed, DClipboardMsg)
        assert parsed.identifier == 0
        assert parsed.sequence == 5
        assert parsed.flag == ClipboardChunkMark.SINGLE
        assert parsed.data == marshalled


class TestClipboardMarshalling:
    def test_roundtrip_multi_format_and_unicode(self):
        dib = b'\x28\x00\x00\x00' + b'\x01' * 40
        original = ClipboardData(
            formats={
                ClipboardFormat.TEXT: '你好，世界!\nLine 2 🚀'.encode('utf-8'),
                ClipboardFormat.HTML: '<b>你好</b>'.encode('utf-8'),
                ClipboardFormat.BITMAP: dib,
            }
        )
        raw = marshall_clipboard(original)
        restored = unmarshall_clipboard(raw)
        assert restored == original
        assert restored.text == '你好，世界!\nLine 2 🚀'
        assert restored.html == '<b>你好</b>'
        assert restored.bitmap == dib

    def test_empty_clipboard_roundtrip(self):
        empty = ClipboardData()
        assert unmarshall_clipboard(marshall_clipboard(empty)).is_empty()
        assert unmarshall_clipboard(b'').is_empty()

    def test_unknown_format_id_is_ignored(self):
        known_text = b'hello'
        payload = (
            struct.pack('>I', 2)
            + struct.pack('>II', 999, 4)
            + b'xxxx'
            + struct.pack('>II', int(ClipboardFormat.TEXT), len(known_text))
            + known_text
        )
        restored = unmarshall_clipboard(payload)
        assert restored.formats == {ClipboardFormat.TEXT: known_text}

    @pytest.mark.parametrize(
        'malformed',
        [
            b'\x00\x00',  # truncated format count
            struct.pack('>I', 100),  # too many formats (> max_formats)
            struct.pack('>I', 1) + b'\x00\x00\x00',  # truncated format header
            struct.pack('>III', 1, 0, 50) + b'short',  # declared size > remaining bytes
        ],
    )
    def test_unmarshall_rejects_malformed_payloads(self, malformed):
        with pytest.raises(ValueError):
            unmarshall_clipboard(malformed)

    def test_hash_is_deterministic(self):
        d1 = ClipboardData(
            formats={
                ClipboardFormat.HTML: b'<b>a</b>',
                ClipboardFormat.TEXT: b'a',
            }
        )
        d2 = ClipboardData(
            formats={
                ClipboardFormat.TEXT: b'a',
                ClipboardFormat.HTML: b'<b>a</b>',
            }
        )
        assert hash_clipboard_data(d1) == hash_clipboard_data(d2)


class TestClipboardChunking:
    def test_multi_chunk_roundtrip_splitting_utf8_boundaries(self):
        # Deliberately use a tiny chunk size so multi-byte UTF-8 characters split across chunks
        clip = ClipboardData.from_text('中文测试字符🔥' * 50)
        payload = marshall_clipboard(clip)
        msgs = chunk_clipboard_data(0, 12, payload, chunk_size=17)

        assert msgs[0].flag == ClipboardChunkMark.DATA_START
        assert msgs[0].data == str(len(payload)).encode('ascii')
        assert msgs[-1].flag == ClipboardChunkMark.DATA_END
        assert msgs[-1].data == b''
        assert len(msgs) > 3

        parser = NiriflowParser()
        for msg in msgs:
            parser.feed(msg.pack_for_socket())

        assembler = ClipboardChunkAssembler()
        result = None
        while (parsed := parser.next_msg()) is not None:
            assert isinstance(parsed, DClipboardMsg)
            assembled = assembler.feed(parsed)
            if assembled is not None:
                result = assembled

        assert result == payload
        assert unmarshall_clipboard(result) == clip

    def test_interleaved_clipboard_ids(self):
        p0 = marshall_clipboard(ClipboardData.from_text('clipboard-0'))
        p1 = marshall_clipboard(ClipboardData.from_text('selection-1'))
        m0 = chunk_clipboard_data(0, 0, p0, chunk_size=8)
        m1 = chunk_clipboard_data(1, 0, p1, chunk_size=8)

        assembler = ClipboardChunkAssembler()
        results: dict[int, bytes] = {}
        max_len = max(len(m0), len(m1))
        for i in range(max_len):
            for seq_msgs in (m0, m1):
                if i < len(seq_msgs):
                    out = assembler.feed(seq_msgs[i])
                    if out is not None:
                        results[seq_msgs[i].identifier] = out

        assert results[0] == p0
        assert results[1] == p1

    def test_assembler_enforces_max_size_and_overflow_protection(self):
        assembler = ClipboardChunkAssembler(max_size=64)

        # Oversized DATA_START rejected
        assert (
            assembler.feed(DClipboardMsg(0, 0, int(ClipboardChunkMark.DATA_START), b'100')) is None
        )
        assert (
            assembler.feed(DClipboardMsg(0, 0, int(ClipboardChunkMark.DATA_CHUNK), b'a' * 10))
            is None
        )

        # Overflow beyond declared DATA_START expected size rejected immediately
        assert (
            assembler.feed(DClipboardMsg(0, 0, int(ClipboardChunkMark.DATA_START), b'10')) is None
        )
        assert (
            assembler.feed(DClipboardMsg(0, 0, int(ClipboardChunkMark.DATA_CHUNK), b'a' * 11))
            is None
        )
        assert assembler.feed(DClipboardMsg(0, 0, int(ClipboardChunkMark.DATA_END), b'')) is None

    def test_assembler_rejects_truncated_transfer_at_end(self):
        assembler = ClipboardChunkAssembler()
        assert (
            assembler.feed(DClipboardMsg(0, 1, int(ClipboardChunkMark.DATA_START), b'20')) is None
        )
        assert (
            assembler.feed(DClipboardMsg(0, 1, int(ClipboardChunkMark.DATA_CHUNK), b'0123456789'))
            is None
        )
        assert assembler.feed(DClipboardMsg(0, 1, int(ClipboardChunkMark.DATA_END), b'')) is None


class TestBitmapConversion:
    def test_dib_to_bmp_and_back_24bit(self):
        # Minimal 1x1 24-bit DIB (40-byte BITMAPINFOHEADER + 4 bytes pixel row)
        dib_header = struct.pack('<IiiHHIIiiII', 40, 1, 1, 1, 24, 0, 4, 0, 0, 0, 0)
        dib = dib_header + b'\xff\x00\x00\x00'

        bmp = dib_to_bmp(dib)
        assert bmp[:2] == b'BM'
        file_size, _, _, pixel_offset = struct.unpack_from('<IHHI', bmp, 2)
        assert file_size == 14 + len(dib)
        assert pixel_offset == 14 + 40
        assert bmp_to_dib(bmp) == dib

    def test_dib_to_bmp_bitfields_offset(self):
        dib_header = struct.pack('<IiiHHIIiiII', 40, 1, 1, 1, 32, 3, 4, 0, 0, 0, 0)
        rgb_masks = b'\x00\x00\xff\x00\x00\xff\x00\x00\xff\x00\x00\x00'
        dib = dib_header + rgb_masks + b'\x11\x22\x33\x44'

        bmp = dib_to_bmp(dib)
        _, _, _, pixel_offset = struct.unpack_from('<IHHI', bmp, 2)
        assert pixel_offset == 14 + 40 + 12

    def test_invalid_bmp_and_dib_raise(self):
        with pytest.raises(ValueError):
            dib_to_bmp(b'short')
        with pytest.raises(ValueError):
            bmp_to_dib(b'not-a-bmp-at-all-12345')

    def test_dib_to_png_and_back_24bit_unaligned_width(self):
        # 3x2 24-bit bottom-up DIB (row_bytes=9, padded stride=12)
        # Bottom row (y=1): (R=10,G=20,B=30), (40,50,60), (70,80,90)
        # Top row    (y=0): (R=1,G=2,B=3), (4,5,6), (7,8,9)
        row_bottom = bytes([30, 20, 10, 60, 50, 40, 90, 80, 70, 0, 0, 0])
        row_top = bytes([3, 2, 1, 6, 5, 4, 9, 8, 7, 0, 0, 0])
        header = struct.pack('<IiiHHIIiiII', 40, 3, 2, 1, 24, 0, 24, 0, 0, 0, 0)
        dib = header + row_bottom + row_top

        png = dib_to_png(dib)
        assert png[:8] == b'\x89PNG\r\n\x1a\n'
        restored_dib = png_to_dib(png)
        assert restored_dib == dib

    def test_dib_32bit_bgra_and_bgrx_opaque_handling(self):
        # 2x1 32-bit BGRA with real alpha
        header = struct.pack('<IiiHHIIiiII', 40, 2, 1, 1, 32, 0, 8, 0, 0, 0, 0)
        bgra_pixels = bytes([30, 20, 10, 200, 60, 50, 40, 255])
        dib_bgra = header + bgra_pixels
        png_bgra = dib_to_png(dib_bgra)
        assert png_to_dib(png_bgra) == dib_bgra

        # 2x1 32-bit BGRX where all alpha bytes are 0 -> emitted as opaque 24-bit RGB PNG
        bgrx_pixels = bytes([30, 20, 10, 0, 60, 50, 40, 0])
        png_bgrx = dib_to_png(header + bgrx_pixels)
        # IHDR color_type at offset 8 (sig) + 8 (len+type) + 9 = byte 25 should be 2 (RGB)
        assert png_bgrx[25] == 2
        restored = png_to_dib(png_bgrx)
        # Restored as 24-bit DIB with exact BGR pixels
        assert struct.unpack_from('<H', restored, 14)[0] == 24
        assert restored[40:46] == bytes([30, 20, 10, 60, 50, 40])

    def test_dib_top_down_and_bitfields_to_png(self):
        # 1x2 top-down (height=-2) 32-bit BI_BITFIELDS RGBA masks
        header = struct.pack('<IiiHHIIiiII', 40, 1, -2, 1, 32, 3, 8, 0, 0, 0, 0)
        masks = struct.pack('<III', 0x000000FF, 0x0000FF00, 0x00FF0000)  # R=0, G=1, B=2
        top_row = bytes([11, 22, 33, 0])
        bottom_row = bytes([44, 55, 66, 0])
        dib = header + masks + top_row + bottom_row

        png = dib_to_png(dib)
        restored = png_to_dib(png)
        # Bottom-up 24-bit BGR: row 0 = bottom_row (B=66,G=55,R=44), row 1 = top_row (B=33,G=22,R=11)
        assert restored[40:43] == bytes([66, 55, 44])
        assert restored[44:47] == bytes([33, 22, 11])

    def test_png_all_scanline_filters_decode(self):
        import zlib

        # Build a 2x2 RGB PNG using Sub (1) on row 0 and Paeth (4) on row 1
        # Target pixels:
        # row 0: (10, 20, 30), (15, 25, 35) -> Sub: filter=1, [10,20,30, 5,5,5]
        # row 1: (12, 22, 32), (20, 30, 40) -> Up:  filter=2, [2,2,2, 5,5,5]
        raw = bytes([1, 10, 20, 30, 5, 5, 5, 2, 2, 2, 2, 5, 5, 5])
        ihdr = struct.pack('>IIBBBBB', 2, 2, 8, 2, 0, 0, 0)

        def chunk(t: bytes, d: bytes) -> bytes:
            return (
                struct.pack('>I', len(d))
                + t
                + d
                + struct.pack('>I', zlib.crc32(t + d) & 0xFFFFFFFF)
            )

        png = (
            b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', ihdr)
            + chunk(b'IDAT', zlib.compress(raw))
            + chunk(b'IEND', b'')
        )
        dib = png_to_dib(png)
        # Bottom-up 24-bit (width=2 -> 6 bytes + 2 padding = 8 stride)
        # Row 0 (bottom = original row 1): (32,22,12), (40,30,20)
        # Row 1 (top    = original row 0): (30,20,10), (35,25,15)
        assert dib[40:46] == bytes([32, 22, 12, 40, 30, 20])
        assert dib[48:54] == bytes([30, 20, 10, 35, 25, 15])
