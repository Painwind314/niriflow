import asyncio
import struct
from collections.abc import Awaitable, Callable, Sequence
from unittest.mock import AsyncMock, MagicMock, patch

from niriflow_client.client.dispatcher import MessageDispatcher
from niriflow_client.client.handlers import NiriflowHandler
from niriflow_client.client.protocols import ClientState
from niriflow_client.clipboard import (
    BaseClipboardBackend,
    ClipboardManager,
    WaylandClipboardBackend,
)
from niriflow_client.config import Config
from niriflow_protocol import (
    CClipboardMsg,
    CEnterMsg,
    CLeaveMsg,
    ClipboardChunkAssembler,
    ClipboardChunkMark,
    ClipboardData,
    ClipboardFormat,
    ClipboardID,
    DClipboardMsg,
    NiriflowParser,
    chunk_clipboard_data,
    marshall_clipboard,
    unmarshall_clipboard,
)


class FakeClipboardBackend(BaseClipboardBackend):
    """In-memory clipboard backend simulating wl-copy single-format write and watch events."""

    def __init__(self, *, single_format_write: bool = True):
        self.storage: dict[ClipboardID, ClipboardData] = {}
        self.single_format_write = single_format_write
        self._callbacks: dict[ClipboardID, Callable[[ClipboardID], Awaitable[None]]] = {}
        self.write_count: int = 0
        self.closed: bool = False

    @classmethod
    def is_available(cls) -> bool:
        return True

    def select_write_data(self, data: ClipboardData) -> ClipboardData:
        if not self.single_format_write or data.is_empty():
            return data
        if ClipboardFormat.TEXT in data.formats:
            return ClipboardData(formats={ClipboardFormat.TEXT: data.formats[ClipboardFormat.TEXT]})
        if ClipboardFormat.BITMAP in data.formats:
            return ClipboardData(
                formats={ClipboardFormat.BITMAP: data.formats[ClipboardFormat.BITMAP]}
            )
        if ClipboardFormat.HTML in data.formats:
            return ClipboardData(formats={ClipboardFormat.HTML: data.formats[ClipboardFormat.HTML]})
        return ClipboardData()

    async def read(self, clipboard_id: ClipboardID) -> ClipboardData | None:
        return self.storage.get(clipboard_id)

    async def write(self, clipboard_id: ClipboardID, data: ClipboardData) -> bool:
        self.write_count += 1
        selected = self.select_write_data(data)
        self.storage[clipboard_id] = selected
        # Simulate wl-paste --watch firing upon write
        cb = self._callbacks.get(clipboard_id)
        if cb is not None:
            asyncio.create_task(cb(clipboard_id))
        return True

    async def watch(
        self,
        clipboard_id: ClipboardID,
        on_change: Callable[[ClipboardID], Awaitable[None]],
    ) -> None:
        self._callbacks[clipboard_id] = on_change
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self._callbacks.pop(clipboard_id, None)
            raise

    async def trigger_local_copy(self, clipboard_id: ClipboardID, data: ClipboardData) -> None:
        self.storage[clipboard_id] = data
        cb = self._callbacks.get(clipboard_id)
        if cb is not None:
            await cb(clipboard_id)

    async def close(self) -> None:
        self.closed = True


class FakeClient:
    def __init__(self, protocol_version: tuple[int, int] = (1, 8)):
        self.state = ClientState.CONNECTED
        self.protocol_version = protocol_version
        self.sent_raw: list[bytes] = []
        self.writer = object()

    async def send_message(self, data: bytes) -> None:
        self.sent_raw.append(data)

    async def send_messages(self, payloads: Sequence[bytes]) -> None:
        self.sent_raw.extend(payloads)

    def parse_sent_messages(self):
        parser = NiriflowParser()
        for raw in self.sent_raw:
            parser.feed(raw)
        msgs = []
        while (msg := parser.next_msg()) is not None:
            msgs.append(msg)
        return msgs


def _make_handler(manager: ClipboardManager) -> NiriflowHandler:
    cfg = Config()
    ctx = MagicMock()
    mouse = MagicMock()
    keyboard = MagicMock()
    return NiriflowHandler(cfg, ctx, mouse, keyboard, clipboard_manager=manager)


class TestClipboardManager:
    def test_server_to_client_works_while_connected_and_suppresses_echo(self):
        async def scenario():
            backend = FakeClipboardBackend(single_format_write=True)
            manager = ClipboardManager(backend, sync_primary=False, chunk_size=16)
            client = FakeClient()
            handler = _make_handler(manager)
            dispatcher = MessageDispatcher(handler)
            worker_task = asyncio.create_task(dispatcher.worker(0))

            await manager.start(client)
            await asyncio.sleep(0)  # let watch task register callback

            # Server grabs & sends multi-format clipboard while client is CONNECTED (not ACTIVE!)
            server_clip = ClipboardData(
                formats={
                    ClipboardFormat.TEXT: b'Hello from macOS server',
                    ClipboardFormat.HTML: b'<b>Hello from macOS server</b>',
                }
            )
            payload = marshall_clipboard(server_clip)
            packets = [CClipboardMsg(0, 0).pack_for_socket()] + [
                m.pack_for_socket() for m in chunk_clipboard_data(0, 0, payload, chunk_size=12)
            ]

            parser = NiriflowParser()
            for pkt in packets:
                parser.feed(pkt)
            while (msg := parser.next_msg()) is not None:
                await dispatcher.enqueue(msg, client)

            await dispatcher.queue.join()
            # Let any watcher task triggered by backend.write run
            await asyncio.sleep(0.02)

            assert backend.storage[ClipboardID.CLIPBOARD].text == 'Hello from macOS server'
            assert backend.write_count == 1

            # Enter and immediately leave WITHOUT changing local clipboard: must NOT echo back!
            await handler.on_cinn(CEnterMsg(10, 20, 5, 0), client)
            await asyncio.sleep(0.02)
            await handler.on_cout(CLeaveMsg(), client)

            assert client.sent_raw == []

            await manager.stop()
            worker_task.cancel()

        asyncio.run(scenario())

    def test_client_to_server_grab_on_watch_and_data_on_leave(self):
        async def scenario():
            backend = FakeClipboardBackend()
            manager = ClipboardManager(backend, sync_primary=False, chunk_size=10)
            client = FakeClient(protocol_version=(1, 8))
            handler = _make_handler(manager)

            await manager.start(client)
            await asyncio.sleep(0)

            # Cursor enters client screen with seq=42
            await handler.on_cinn(CEnterMsg(100, 100, 42, 0), client)
            assert client.state == ClientState.ACTIVE

            # User copies text locally while active -> watcher sends CCLP(0, 42) immediately
            await backend.trigger_local_copy(
                ClipboardID.CLIPBOARD, ClipboardData.from_text('Copied on Wayland client')
            )
            sent_after_copy = client.parse_sent_messages()
            assert len(sent_after_copy) == 1
            assert sent_after_copy[0] == CClipboardMsg(0, 42)

            # Cursor leaves client screen -> sends chunked DCLP with seq=42 (no duplicate CCLP)
            await handler.on_cout(CLeaveMsg(), client)
            all_sent = client.parse_sent_messages()
            assert all_sent[0] == CClipboardMsg(0, 42)
            dclp_msgs = all_sent[1:]
            assert all(isinstance(m, DClipboardMsg) for m in dclp_msgs)
            assert all(m.sequence == 42 and m.identifier == 0 for m in dclp_msgs)
            assert dclp_msgs[0].flag == ClipboardChunkMark.DATA_START
            assert dclp_msgs[-1].flag == ClipboardChunkMark.DATA_END

            # Reassemble on "server" side and verify exact payload
            server_assembler = ClipboardChunkAssembler()
            reassembled = None
            for m in dclp_msgs:
                out = server_assembler.feed(m)
                if out is not None:
                    reassembled = out
            assert reassembled is not None
            assert unmarshall_clipboard(reassembled).text == 'Copied on Wayland client'

            # Re-enter & leave without changing clipboard -> nothing resent
            client.sent_raw.clear()
            await handler.on_cinn(CEnterMsg(100, 100, 43, 0), client)
            await handler.on_cout(CLeaveMsg(), client)
            assert client.sent_raw == []

            await manager.stop()
            assert backend.closed

        asyncio.run(scenario())

    def test_sync_on_leave_even_without_watcher_notification(self):
        async def scenario():
            backend = FakeClipboardBackend()
            manager = ClipboardManager(backend, sync_primary=False)
            client = FakeClient()
            handler = _make_handler(manager)

            # Do NOT call manager.start (simulates compositor without wl-paste --watch)
            await handler.on_cinn(CEnterMsg(0, 0, 9, 0), client)
            backend.storage[ClipboardID.CLIPBOARD] = ClipboardData.from_text('fast copy')
            await handler.on_cout(CLeaveMsg(), client)

            msgs = client.parse_sent_messages()
            assert msgs[0] == CClipboardMsg(0, 9)
            assert isinstance(msgs[1], DClipboardMsg)
            assert msgs[1].flag == ClipboardChunkMark.DATA_START
            assert msgs[-1].flag == ClipboardChunkMark.DATA_END

        asyncio.run(scenario())

    def test_primary_selection_opt_in(self):
        async def scenario():
            backend = FakeClipboardBackend()
            manager_no_primary = ClipboardManager(backend, sync_primary=False)
            payload = marshall_clipboard(ClipboardData.from_text('sel'))
            for m in chunk_clipboard_data(int(ClipboardID.SELECTION), 0, payload):
                await manager_no_primary.on_remote_data(m)
            assert ClipboardID.SELECTION not in backend.storage

            manager_with_primary = ClipboardManager(backend, sync_primary=True)
            for m in chunk_clipboard_data(int(ClipboardID.SELECTION), 0, payload):
                await manager_with_primary.on_remote_data(m)
            assert backend.storage[ClipboardID.SELECTION].text == 'sel'

        asyncio.run(scenario())

    def test_legacy_v15_client_to_server_format(self):
        async def scenario():
            backend = FakeClipboardBackend()
            manager = ClipboardManager(backend, sync_primary=False)
            client = FakeClient(protocol_version=(1, 5))

            manager.on_enter(3)
            backend.storage[ClipboardID.CLIPBOARD] = ClipboardData.from_text('v15 text')
            await manager.on_leave(client)

            assert len(client.sent_raw) == 2
            # Second packet should be legacy DCLP without flag byte: length + "DCLP" + B + I + I + data
            raw_dclp = client.sent_raw[1]
            body = raw_dclp[4:]
            assert body[:4] == b'DCLP'
            cid, seq, data_len = struct.unpack_from('>BII', body, 4)
            assert cid == 0
            assert seq == 3
            assert data_len == len(body) - 13
            assert unmarshall_clipboard(body[13:]).text == 'v15 text'

        asyncio.run(scenario())


class TestWaylandClipboardBackend:
    def test_read_parses_text_html_and_bmp(self):
        dib_header = struct.pack('<IiiHHIIiiII', 40, 1, 1, 1, 24, 0, 4, 0, 0, 0, 0)
        dib = dib_header + b'\x00\xff\x00\x00'
        bmp = struct.pack('<2sIHHI', b'BM', 14 + len(dib), 0, 0, 54) + dib

        responses = {
            ('--list-types',): (0, b'text/plain;charset=utf-8\ntext/html\nimage/bmp\n'),
            ('--no-newline', '--type', 'text/plain;charset=utf-8'): (0, b'line1\r\nline2'),
            ('--no-newline', '--type', 'text/html'): (0, b'<p>hi</p>'),
            ('--no-newline', '--type', 'image/bmp'): (0, bmp),
        }

        async def fake_exec(exe, *args, **kwargs):
            assert exe == 'wl-paste'
            rc, out = responses[args]
            proc = MagicMock()
            proc.returncode = rc
            proc.communicate = AsyncMock(return_value=(out, b''))
            return proc

        async def scenario():
            backend = WaylandClipboardBackend()
            with patch('asyncio.create_subprocess_exec', side_effect=fake_exec):
                data = await backend.read(ClipboardID.CLIPBOARD)
            assert data is not None
            assert data.formats[ClipboardFormat.TEXT] == b'line1\nline2'
            assert data.formats[ClipboardFormat.HTML] == b'<p>hi</p>'
            assert data.formats[ClipboardFormat.BITMAP] == dib

        asyncio.run(scenario())

    def test_read_skips_sensitive_clipboard(self):
        async def fake_exec(exe, *args, **kwargs):
            proc = MagicMock()
            proc.returncode = 0
            proc.communicate = AsyncMock(
                return_value=(b'text/plain;charset=utf-8\nx-kde-passwordManagerHint\n', b'')
            )
            return proc

        async def scenario():
            backend = WaylandClipboardBackend()
            with patch('asyncio.create_subprocess_exec', side_effect=fake_exec):
                assert await backend.read(ClipboardID.CLIPBOARD) is None

        asyncio.run(scenario())

    def test_write_uses_devnull_and_prefers_text_over_html(self):
        captured: dict = {}

        async def fake_exec(exe, *args, **kwargs):
            captured['exe'] = exe
            captured['args'] = args
            captured['kwargs'] = kwargs
            proc = MagicMock()
            proc.returncode = 0
            written = bytearray()
            stdin = MagicMock()
            stdin.write = lambda b: written.extend(b)
            stdin.drain = AsyncMock()
            stdin.close = MagicMock()
            stdin.wait_closed = AsyncMock()
            proc.stdin = stdin
            proc.wait = AsyncMock(return_value=0)
            captured['written'] = written
            return proc

        async def scenario():
            backend = WaylandClipboardBackend()
            clip = ClipboardData(
                formats={
                    ClipboardFormat.TEXT: b'plain text',
                    ClipboardFormat.HTML: b'<b>plain text</b>',
                }
            )
            with patch('asyncio.create_subprocess_exec', side_effect=fake_exec):
                ok = await backend.write(ClipboardID.SELECTION, clip)

            assert ok is True
            assert captured['exe'] == 'wl-copy'
            assert captured['args'] == ('--primary', '--type', 'text/plain;charset=utf-8')
            assert captured['kwargs']['stdout'] == asyncio.subprocess.DEVNULL
            assert captured['kwargs']['stderr'] == asyncio.subprocess.DEVNULL
            assert bytes(captured['written']) == b'plain text'

        asyncio.run(scenario())

    def test_write_bitmap_emits_png_and_readback_matches_original_dib(self):
        # 2x1 32-bit BGRX (alpha=0) DIB from macOS/Windows server
        dib_header = struct.pack('<IiiHHIIiiII', 40, 2, 1, 1, 32, 0, 8, 0, 0, 0, 0)
        bgrx_dib = dib_header + bytes([30, 20, 10, 0, 60, 50, 40, 0])
        written_png = bytearray()
        written_args: dict = {}

        async def fake_exec(exe, *args, **kwargs):
            proc = MagicMock()
            proc.returncode = 0
            if exe == 'wl-copy':
                written_args['args'] = args
                stdin = MagicMock()
                stdin.write = lambda b: written_png.extend(b)
                stdin.drain = AsyncMock()
                stdin.close = MagicMock()
                stdin.wait_closed = AsyncMock()
                proc.stdin = stdin
                proc.wait = AsyncMock(return_value=0)
            else:
                assert exe == 'wl-paste'
                if args == ('--list-types',):
                    proc.communicate = AsyncMock(return_value=(b'image/png\n', b''))
                else:
                    assert args == ('--no-newline', '--type', 'image/png')
                    proc.communicate = AsyncMock(return_value=(bytes(written_png), b''))
            return proc

        async def scenario():
            backend = WaylandClipboardBackend()
            with patch('asyncio.create_subprocess_exec', side_effect=fake_exec):
                ok = await backend.write(
                    ClipboardID.CLIPBOARD, ClipboardData(formats={ClipboardFormat.BITMAP: bgrx_dib})
                )
                assert ok is True
                assert written_args['args'] == ('--type', 'image/png')
                assert bytes(written_png[:8]) == b'\x89PNG\r\n\x1a\n'

                # Reading back the PNG we just wrote returns exact original DIB for echo suppression
                readback = await backend.read(ClipboardID.CLIPBOARD)
                assert readback is not None
                assert readback.formats[ClipboardFormat.BITMAP] == bgrx_dib

        asyncio.run(scenario())
