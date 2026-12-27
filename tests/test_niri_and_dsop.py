import asyncio
import json
import struct
from unittest.mock import MagicMock, patch

import pytest
from evdev import ecodes as e
from niriflow_client.client.client import NiriflowClient
from niriflow_client.client.dispatcher import MessageDispatcher
from niriflow_client.client.handlers import NiriflowHandler
from niriflow_client.client.protocols import ClientState
from niriflow_client.clipboard import BaseClipboardBackend, ClipboardManager
from niriflow_client.config import Config
from niriflow_client.device.context.device_ctx_niri import NiriDeviceContext
from niriflow_protocol import (
    CInfoAckMsg,
    CResetOptionsMsg,
    DInfoMsg,
    DKeyDownMsg,
    DKeyUpMsg,
    DMouseMoveMsg,
    DSetOptionsMsg,
    KeyModifierID,
    NiriflowParser,
    OptionID,
)


class _DummyClipboardBackend(BaseClipboardBackend):
    @classmethod
    def is_available(cls) -> bool:
        return True

    async def read(self, clipboard_id):
        return None

    async def write(self, clipboard_id, data):
        return True


def _make_handler(cfg: Config | None = None, clipboard: ClipboardManager | None = None):
    cfg = cfg or Config()
    ctx = NiriDeviceContext(override_size=(2560, 1440))
    ctx.update_screen_info()
    mouse = MagicMock()
    keyboard = MagicMock()
    keyboard.pressed_keys = set()

    def _send_key(code: int, down: bool):
        if down:
            keyboard.pressed_keys.add(code)
        else:
            keyboard.pressed_keys.discard(code)

    keyboard.send_key.side_effect = _send_key
    handler = NiriflowHandler(cfg, ctx, mouse, keyboard, clipboard_manager=clipboard)
    return handler, mouse, keyboard


class TestNiriDeviceContext:
    def test_parse_niri_outputs_multi_monitor_bounding_box(self):
        sample = {
            'DP-1': {
                'name': 'DP-1',
                'logical': {'x': -1920, 'y': 0, 'width': 1920, 'height': 1080, 'scale': 1.0},
            },
            'DP-2': {
                'name': 'DP-2',
                'logical': {'x': 0, 'y': 0, 'width': 2560, 'height': 1440, 'scale': 1.5},
            },
            'HDMI-A-1': {
                'name': 'HDMI-A-1',
                'logical': None,  # disabled output
            },
        }
        parsed = NiriDeviceContext.parse_niri_outputs(json.dumps(sample))
        assert parsed == ((-1920, 0), (4480, 1440), 1.0)

    def test_update_screen_info_uses_niri_ipc_and_respects_override(self):
        fake_proc = MagicMock(
            returncode=0,
            stdout=json.dumps({
                'eDP-1': {
                    'name': 'eDP-1',
                    'logical': {'x': 0, 'y': 0, 'width': 1920, 'height': 1200, 'scale': 1.25},
                }
            }),
        )
        ctx = NiriDeviceContext()
        with patch('subprocess.run', return_value=fake_proc):
            ctx.update_screen_info()
        assert ctx.screen_origin == (0, 0)
        assert ctx.screen_size == (1920, 1200)
        assert ctx.scale == 1.25

        override_ctx = NiriDeviceContext(override_size=(3840, 2160))
        override_ctx.update_screen_info()
        assert override_ctx.screen_size == (3840, 2160)

    def test_screen_change_sends_dinf_and_gates_dmmv_until_ciak(self):
        async def scenario():
            handler, mouse, _ = _make_handler(Config(abs_mouse_move=True, mouse_move_threshold=0))
            sent: list[bytes] = []

            class DummyClient:
                state = ClientState.ACTIVE

                async def send_message(self, data: bytes):
                    sent.append(data)

            client = DummyClient()
            await handler.handle_screen_changed((-1920, 0), (4480, 1440), client)  # type: ignore[arg-type]

            mouse.reconfigure_screen.assert_called_once_with(
                screen_size=(4480, 1440), screen_origin=(-1920, 0)
            )
            assert len(sent) == 1
            parser = NiriflowParser()
            parser.feed(sent[0])
            msg = parser.next_msg()
            assert isinstance(msg, DInfoMsg)
            assert (msg.left_edge_coord, msg.top_edge_coord) == (-1920, 0)
            assert (msg.screen_width, msg.screen_height) == (4480, 1440)

            # DMMV must be ignored while awaiting CIAK
            await handler.on_dmmv(DMouseMoveMsg(100, 200), client)  # type: ignore[arg-type]
            mouse.move_absolute.assert_not_called()

            # Once CIAK arrives, DMMV resumes
            await handler.on_ciak(CInfoAckMsg(), client)
            await handler.on_dmmv(DMouseMoveMsg(100, 200), client)  # type: ignore[arg-type]
            mouse.move_absolute.assert_called_once_with(100, 200)

        asyncio.run(scenario())


class TestDSOPProtocolAndHandler:
    def test_dsop_pack_unpack_roundtrip_and_odd_length_safety(self):
        msg = DSetOptionsMsg(
            options=[
                (int(OptionID.MODIFIER_MAP_SUPER), int(KeyModifierID.CONTROL)),
                (int(OptionID.HEARTBEAT), 5000),
                (int(OptionID.CLIPBOARD_SHARING), 1),
            ]
        )
        parser = NiriflowParser()
        parser.feed(msg.pack_for_socket())
        parsed = parser.next_msg()
        assert parsed == msg

        # Odd-length element vector (3 uint32s -> 1 valid pair, trailing element ignored safely)
        odd_body = b'DSOP' + struct.pack('>4I', 3, int(OptionID.HEARTBEAT), 4000, 9999)
        odd_packet = struct.pack('>I', len(odd_body)) + odd_body
        parser.feed(odd_packet)
        parsed_odd = parser.next_msg()
        assert parsed_odd == DSetOptionsMsg(options=[(int(OptionID.HEARTBEAT), 4000)])

        # Excessively large option count rejected
        with pytest.raises(ValueError):
            DSetOptionsMsg.unpack(b'DSOP' + struct.pack('>I', 10000))

    def test_dsop_modifier_remap_heartbeat_clipboard_and_crop_reset(self):
        async def scenario():
            cfg = Config(keep_alive_timeout=9.0, clipboard_max_size=16 * 1024 * 1024)
            clip_mgr = ClipboardManager(_DummyClipboardBackend(), max_size=cfg.clipboard_max_size)
            handler, _, keyboard = _make_handler(cfg, clipboard=clip_mgr)
            dispatcher = MessageDispatcher(handler)
            client = NiriflowClient(cfg, parser=NiriflowParser(), dispatcher=dispatcher)
            client.state = ClientState.ACTIVE

            # Remap Super -> Control, Alt -> Null (disabled), heartbeat=5000ms, clipboard off, size=512 KiB
            await handler.on_dsop(
                DSetOptionsMsg(
                    options=[
                        (int(OptionID.MODIFIER_MAP_SUPER), int(KeyModifierID.CONTROL)),
                        (int(OptionID.MODIFIER_MAP_ALT), int(KeyModifierID.NULL)),
                        (int(OptionID.MODIFIER_MAP_SHIFT), 999),  # out-of-range ignored safely
                        (int(OptionID.HEARTBEAT), 5000),
                        (int(OptionID.CLIPBOARD_SHARING), 0),
                        (int(OptionID.CLIPBOARD_SHARING_SIZE), 512),
                    ]
                ),
                client,
            )

            assert client.effective_keep_alive_timeout == 15.0
            assert clip_mgr.remote_enabled is False
            assert clip_mgr.max_size == 512 * 1024

            # Pressing left Super (0xFFEB) emits KEY_LEFTCTRL
            await handler.on_dkdn(DKeyDownMsg(key_id=0xFFEB, mod_key_mask=0, key_button=55), client)
            keyboard.send_key.assert_called_with(e.KEY_LEFTCTRL, True)

            # Pressing left Alt (0xFFE9) is suppressed because mapped to NULL
            keyboard.send_key.reset_mock()
            await handler.on_dkdn(DKeyDownMsg(key_id=0xFFE9, mod_key_mask=0, key_button=58), client)
            keyboard.send_key.assert_not_called()

            # CROP resets all options back to defaults
            await handler.on_crop(CResetOptionsMsg(), client)
            assert client.effective_keep_alive_timeout == 9.0
            assert clip_mgr.remote_enabled is True
            assert clip_mgr.max_size == cfg.clipboard_max_size

            keyboard.send_key.reset_mock()
            await handler.on_dkdn(DKeyDownMsg(key_id=0xFFEB, mod_key_mask=0, key_button=55), client)
            keyboard.send_key.assert_called_with(e.KEY_LEFTMETA, True)

        asyncio.run(scenario())


class TestUnifiedNiriKeyboard:
    def test_macos_key_id_and_efxx_offset_work_natively(self):
        async def scenario():
            handler, _, keyboard = _make_handler()
            client = MagicMock(state=ClientState.ACTIVE)

            # macOS sends 's' (key_id=0x73) with Carbon key_button=1 (which in Windows table is ESC!)
            await handler.on_dkdn(DKeyDownMsg(key_id=0x0073, mod_key_mask=0, key_button=1), client)
            keyboard.send_key.assert_called_with(e.KEY_S, True)

            await handler.on_dkup(DKeyUpMsg(key_id=0x0073, mod_key_mask=0, key_button=1), client)
            keyboard.send_key.assert_called_with(e.KEY_S, False)

            # macOS special key offset 0xEF08 -> 0xFF08 (Backspace)
            await handler.on_dkdn(DKeyDownMsg(key_id=0xEF08, mod_key_mask=0, key_button=51), client)
            keyboard.send_key.assert_called_with(e.KEY_BACKSPACE, True)

        asyncio.run(scenario())

    def test_key_release_tracks_button_even_when_key_id_changes(self):
        async def scenario():
            handler, _, keyboard = _make_handler()
            client = MagicMock(state=ClientState.ACTIVE)

            # Hold Shift, press 'A' (button=30), release Shift, then release button=30 with changed key_id='a'
            await handler.on_dkdn(DKeyDownMsg(key_id=0xFFE1, mod_key_mask=0, key_button=42), client)
            await handler.on_dkdn(DKeyDownMsg(key_id=0x0041, mod_key_mask=1, key_button=30), client)
            await handler.on_dkup(DKeyUpMsg(key_id=0xFFE1, mod_key_mask=0, key_button=42), client)
            await handler.on_dkup(DKeyUpMsg(key_id=0x0061, mod_key_mask=0, key_button=30), client)

            assert e.KEY_A not in keyboard.pressed_keys
            assert e.KEY_LEFTSHIFT not in keyboard.pressed_keys

        asyncio.run(scenario())
