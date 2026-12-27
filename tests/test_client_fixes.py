import asyncio
from unittest.mock import AsyncMock, MagicMock

from niriflow_client.client.client import NiriflowClient
from niriflow_client.client.dispatcher import MessageDispatcher
from niriflow_client.client.handlers import NiriflowHandler
from niriflow_client.client.protocols import ClientState
from niriflow_client.config import Config
from niriflow_client.niri_compat import patch_handler
from niriflow_protocol import (
    CEnterMsg,
    CLeaveMsg,
    DMouseMoveMsg,
    DMouseWheelMsg,
    NiriflowParser,
)


def _make_handler(cfg: Config | None = None) -> tuple[NiriflowHandler, MagicMock, MagicMock]:
    cfg = cfg or Config(abs_mouse_move=True, mouse_move_threshold=50)
    ctx = MagicMock()
    mouse = MagicMock()
    keyboard = MagicMock()
    return NiriflowHandler(cfg, ctx, mouse, keyboard), mouse, keyboard


class TestWheelAndMouseFixes:
    def test_horizontal_wheel_uses_dx_not_dy(self):
        async def scenario():
            handler, mouse, _ = _make_handler()
            client = MagicMock(state=ClientState.ACTIVE)

            await handler.on_dmwm(DMouseWheelMsg(x_delta=120, y_delta=0), client)
            mouse.wheel_relative.assert_called_once_with(dy=0, dx=1)

            mouse.wheel_relative.reset_mock()
            await handler.on_dmwm(DMouseWheelMsg(x_delta=-240, y_delta=120), client)
            mouse.wheel_relative.assert_called_once_with(dy=1, dx=-2)

        asyncio.run(scenario())

    def test_smooth_scroll_accumulates_and_resets_on_reverse_or_leave(self):
        async def scenario():
            handler, mouse, _ = _make_handler()
            client = MagicMock(state=ClientState.ACTIVE)

            # Two +60 deltas emit hi-res immediately and accumulate to 1 discrete vertical tick
            await handler.on_dmwm(DMouseWheelMsg(x_delta=0, y_delta=60), client)
            mouse.wheel_hires.assert_called_once_with(dy_120=60, dx_120=0)
            mouse.wheel_relative.assert_not_called()

            await handler.on_dmwm(DMouseWheelMsg(x_delta=0, y_delta=60), client)
            mouse.wheel_relative.assert_called_once_with(dy=1, dx=0)

            # Reversing direction resets partial accumulator
            mouse.wheel_relative.reset_mock()
            await handler.on_dmwm(DMouseWheelMsg(x_delta=0, y_delta=60), client)
            await handler.on_dmwm(DMouseWheelMsg(x_delta=0, y_delta=-120), client)
            mouse.wheel_relative.assert_called_once_with(dy=-1, dx=0)

            # COUT resets accumulators
            await handler.on_dmwm(DMouseWheelMsg(x_delta=60, y_delta=60), client)
            await handler.on_cout(CLeaveMsg(), client)
            assert handler._wheel_accum_x == 0
            assert handler._wheel_accum_y == 0

        asyncio.run(scenario())

    def test_mouse_move_respects_active_state_and_throttling(self):
        async def scenario():
            handler, mouse, _ = _make_handler(Config(abs_mouse_move=True, mouse_move_threshold=100))
            client = MagicMock(state=ClientState.CONNECTED)

            # Ignored when not ACTIVE
            await handler.on_dmmv(DMouseMoveMsg(10, 20), client)
            mouse.move_absolute.assert_not_called()

            # Enter screen -> first move succeeds and updates last_mouse_time
            await handler.on_cinn(CEnterMsg(0, 0, 1, 0), client)
            mouse.move_absolute.reset_mock()

            await handler.on_dmmv(DMouseMoveMsg(50, 60), client)
            assert mouse.move_absolute.call_count == 1
            assert handler.last_mouse_time > 0

            # Immediate second move within 100ms is throttled
            await handler.on_dmmv(DMouseMoveMsg(55, 65), client)
            assert mouse.move_absolute.call_count == 1

        asyncio.run(scenario())

    def test_niri_compat_patch_is_idempotent(self):
        class DummyHandler:
            async def on_dkdn(self, msg, client): ...
            async def on_dkdl(self, msg, client): ...
            async def on_dkrp(self, msg, client): ...
            async def on_dkup(self, msg, client): ...
            async def on_cinn(self, msg, client): ...
            async def on_dmmv(self, msg, client): ...

        patch_handler(DummyHandler)
        first_dkdn = DummyHandler.on_dkdn
        patch_handler(DummyHandler)
        assert DummyHandler.on_dkdn is first_dkdn


class TestKeepAliveAndReconnect:
    def test_keep_alive_timeout_disconnects_and_keeps_virtual_devices_open(self):
        async def scenario():
            cfg = Config(keep_alive_timeout=0.05, auto_reconnect=False)
            handler, mouse, keyboard = _make_handler(cfg)
            dispatcher = MessageDispatcher(handler)
            client = NiriflowClient(cfg, parser=NiriflowParser(), dispatcher=dispatcher)

            stalled_reader = MagicMock()

            async def stall(_n):
                await asyncio.sleep(5)
                return b''

            stalled_reader.read = stall
            fake_writer = MagicMock()
            fake_writer.close = MagicMock()
            fake_writer.wait_closed = AsyncMock()

            async def fake_connect():
                client.reader = stalled_reader
                client.writer = fake_writer
                client.state = ClientState.CONNECTED

            client._connect = fake_connect  # type: ignore[method-assign]

            connected = await client.run_once()
            assert connected is True
            assert client.state == ClientState.DISCONNECTED
            # Per-connection close releases keys/buttons but does NOT destroy uinput devices
            keyboard.release_all_key.assert_called_once()
            mouse.release_all_button.assert_called_once()
            mouse.close.assert_not_called()
            keyboard.close.assert_not_called()

            # Final shutdown destroys virtual devices once
            await client.shutdown()
            await client.shutdown()
            mouse.close.assert_called_once()
            keyboard.close.assert_called_once()

        asyncio.run(scenario())

    def test_auto_reconnect_retries_until_stopped(self):
        async def scenario():
            cfg = Config(
                keep_alive_timeout=0.05,
                auto_reconnect=True,
                reconnect_interval=0.01,
                reconnect_max_interval=0.05,
            )
            handler, _, _ = _make_handler(cfg)
            dispatcher = MessageDispatcher(handler)
            client = NiriflowClient(cfg, parser=NiriflowParser(), dispatcher=dispatcher)

            attempts = 0

            async def fake_run_once() -> bool:
                nonlocal attempts
                attempts += 1
                if attempts >= 3:
                    client.should_reconnect = False
                return attempts == 2

            client.run_once = fake_run_once  # type: ignore[method-assign]

            await client.run()
            assert attempts == 3

        asyncio.run(scenario())
