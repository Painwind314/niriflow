import struct
import time
from functools import wraps
from typing import TYPE_CHECKING

from evdev import ecodes as ev_ecodes
from loguru import logger

from .. import config
from ..device import BaseDeviceContext, BaseKeyboardVirtualDevice, BaseMouseVirtualDevice

if TYPE_CHECKING:
    from ..clipboard import ClipboardManager
    from .client import NiriflowClient

from niriflow_protocol import (
    CClipboardMsg,
    CEnterMsg,
    CInfoAckMsg,
    CKeepAliveMsg,
    CScreenSaverMsg,
    DClipboardMsg,
    DInfoMsg,
    DKeyDownLangMsg,
    DKeyDownMsg,
    DKeyRepeatMsg,
    DKeyUpMsg,
    DLanguageSynchronisationMsg,
    DMouseDownMsg,
    DMouseMoveMsg,
    DMouseRelMoveMsg,
    DMouseUpMsg,
    DMouseWheelMsg,
    DSecureInputNotificationMsg,
    DSetOptionsMsg,
    EIncompatibleMsg,
    KeyModifierID,
    MsgBase,
    OptionID,
)

from ..keymaps import hid_to_ecode, synergy_to_hid
from ..keymaps.keysym_map import (
    SHIFT_ECODES,
    SHIFTED_TO_BASE,
    apply_modifier_map,
    key_id_to_ecode,
)
from .protocols import ClientState

_OPTION_TO_MODIFIER: dict[int, KeyModifierID] = {
    int(OptionID.MODIFIER_MAP_SHIFT): KeyModifierID.SHIFT,
    int(OptionID.MODIFIER_MAP_CONTROL): KeyModifierID.CONTROL,
    int(OptionID.MODIFIER_MAP_ALT): KeyModifierID.ALT,
    int(OptionID.MODIFIER_MAP_ALTGR): KeyModifierID.ALTGR,
    int(OptionID.MODIFIER_MAP_META): KeyModifierID.META,
    int(OptionID.MODIFIER_MAP_SUPER): KeyModifierID.SUPER,
}


def device_check(func):
    @wraps(func)
    async def wrapper(self, msg, client):
        # 1. State check (here self refers to the caller, i.e., Handler or Client instance)
        if client.state != ClientState.ACTIVE:
            logger.opt(lazy=True).warning(
                '{log}', log=lambda: f'Ignored message {msg}, current state: {client.state}'
            )
            return None

        # 2. Execute core business logic
        result = await func(self, msg, client)

        # 3. Unified device synchronization
        self.mouse.syn()
        self.keyboard.syn()

        return result

    return wrapper


class NiriflowHandler:
    """专门负责处理解析后的业务逻辑"""

    def __init__(
        self,
        cfg: config.Config,
        context: BaseDeviceContext,
        mouse_device: BaseMouseVirtualDevice,
        keyboard_device: BaseKeyboardVirtualDevice,
        clipboard_manager: 'ClipboardManager | None' = None,
    ):
        self.cfg = cfg
        self.ctx = context
        self.mouse = mouse_device
        self.keyboard = keyboard_device
        self.clipboard = clipboard_manager
        self._logically_held: set[int] = set()  # ecodes currently held by server
        self._button_to_ecode: dict[int, int] = {}  # key_button -> pressed local ecode
        self._synthetic_shift_buttons: set[int] = set()
        self._modifier_map: dict[KeyModifierID, KeyModifierID] = {}
        self._relative_mouse_override: bool | None = None
        self._awaiting_info_ack: bool = False

        self.last_mouse_time = 0.0
        self.interval = (
            cfg.mouse_move_threshold / 1000
        )  # ~125Hz, can balance smoothness and performance
        self.mouse_pos_sync_freq = cfg.mouse_pos_sync_freq
        self.move_count = 0
        self._pending_pos = None
        self._wheel_accum_x = 0
        self._wheel_accum_y = 0

    async def start_clipboard(self, client: 'NiriflowClient') -> None:
        if self.clipboard is not None:
            await self.clipboard.start(client)

    async def stop_clipboard(self) -> None:
        if self.clipboard is not None:
            await self.clipboard.stop()

    @staticmethod
    async def default_handler(msg, client=None):
        logger.opt(lazy=True).warning('{log}', log=lambda: f'Ignored message: {msg.CODE}')

    @staticmethod
    async def on_hello(msg: MsgBase, client=None):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        logger.opt(lazy=True).warning('{log}', log=lambda: f'Handler {msg.CODE} is unimplement')

    @staticmethod
    async def on_helloback(msg: MsgBase, client=None):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        logger.opt(lazy=True).warning('{log}', log=lambda: f'Handler {msg.CODE} is unimplement')

    async def on_cclp(self, msg: CClipboardMsg, client=None):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        if self.clipboard is not None:
            await self.clipboard.on_remote_grab(msg)

    @staticmethod
    async def on_cbye(msg: MsgBase, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        logger.opt(lazy=True).info('{log}', log=lambda: 'Received connection close message')
        client.running = False

    async def on_cinn(self, msg: CEnterMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        logger.opt(lazy=True).info(
            '{log}', log=lambda: f'Entered screen at position: ({msg.entry_x}, {msg.entry_y})'
        )
        self.mouse.move_absolute(msg.entry_x, msg.entry_y)
        self.mouse.syn()  # commit initial position immediately
        self.ctx.logical_pos = (msg.entry_x, msg.entry_y)
        self.last_mouse_time = 0.0
        self._wheel_accum_x = 0
        self._wheel_accum_y = 0
        client.state = ClientState.ACTIVE

        modifiers = msg.mod_key_mask
        self.keyboard.sync_modifiers(modifiers)
        self.keyboard.syn()
        if self.clipboard is not None:
            self.clipboard.on_enter(msg.sequence_number)

    async def on_ciak(self, msg: MsgBase, client=None):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        self._awaiting_info_ack = False

    async def handle_screen_changed(
        self,
        origin: tuple[int, int],
        size: tuple[int, int],
        client: 'NiriflowClient',
    ) -> None:
        """Notify server of updated niri display geometry and wait for CIAK."""
        logger.info(
            f'niri display geometry changed: origin={origin}, size={size[0]}x{size[1]}; sending DINF'
        )
        self.mouse.reconfigure_screen(screen_size=size, screen_origin=origin)
        self._awaiting_info_ack = True
        dinf_msg = DInfoMsg(
            origin[0],
            origin[1],
            size[0],
            size[1],
            0,
            self.ctx.logical_pos[0],
            self.ctx.logical_pos[1],
        )
        await client.send_message(dinf_msg.pack_for_socket())

    @staticmethod
    async def on_calv(msg: CKeepAliveMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).trace('{log}', log=lambda: f'Handle {msg}')
        await client.send_message(msg.pack_for_socket())

    async def on_cout(self, msg: MsgBase, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        client.state = ClientState.CONNECTED
        self.keyboard.release_all_key()
        self.mouse.release_all_button()
        self.keyboard.syn()
        self.mouse.syn()
        self._logically_held.clear()
        self._button_to_ecode.clear()
        self._synthetic_shift_buttons.clear()
        self._wheel_accum_x = 0
        self._wheel_accum_y = 0
        if self.clipboard is not None:
            await self.clipboard.on_leave(client)

    @staticmethod
    async def on_cnop(msg: MsgBase, client=None):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        logger.opt(lazy=True).warning('{log}', log=lambda: f'Handler {msg.CODE} is unimplement')

    async def on_crop(self, msg: MsgBase, client: 'NiriflowClient | None' = None):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}, resetting options')
        self._modifier_map.clear()
        self._relative_mouse_override = None
        if self.clipboard is not None:
            self.clipboard.reset_remote_options()
        if client is not None and hasattr(client, 'set_keep_alive_timeout'):
            client.set_keep_alive_timeout(None)

    @staticmethod
    async def on_csec(msg: CScreenSaverMsg, client=None):
        logger.opt(lazy=True).info(
            '{log}',
            log=lambda: f'Server screensaver {"started" if msg.state else "stopped"}',
        )

    def _resolve_key_ecode(self, key_id: int, key_button: int) -> int | None:
        """Resolve a Synergy key event to a Linux evdev ecode using KeyID first, then KeyButton."""
        ecode = key_id_to_ecode(key_id)
        if ecode is None and key_button:
            hid = synergy_to_hid(key_button)
            ecode = hid_to_ecode(hid) or None
        if ecode is None:
            return None
        return apply_modifier_map(ecode, self._modifier_map)

    def _handle_key_press(self, key_id: int, key_button: int) -> None:
        ecode = self._resolve_key_ecode(key_id, key_button)
        if ecode is None:
            logger.opt(lazy=True).debug(
                '{log}',
                log=lambda: f'Unmapped key press: key_id={hex(key_id)}, key_button={key_button}',
            )
            return

        # Only synthesize Shift when a shifted KeyID arrives without Shift already held
        if key_id in SHIFTED_TO_BASE and not (self.keyboard.pressed_keys & SHIFT_ECODES):
            self.keyboard.send_key(ev_ecodes.KEY_LEFTSHIFT, True)
            self._logically_held.add(ev_ecodes.KEY_LEFTSHIFT)
            self._synthetic_shift_buttons.add(key_button)

        if key_button:
            self._button_to_ecode[key_button] = ecode
        self._logically_held.add(ecode)
        self.keyboard.send_key(ecode, True)

    @device_check
    async def on_dkdn(self, msg: DKeyDownMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        self._handle_key_press(msg.key_id, msg.key_button)

    @device_check
    async def on_dkdl(self, msg: DKeyDownLangMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        self._handle_key_press(msg.key_id, msg.key_button)

    @device_check
    async def on_dkrp(self, msg: DKeyRepeatMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        ecode = self._button_to_ecode.get(msg.key_button)
        if ecode is None:
            ecode = self._resolve_key_ecode(msg.key_id, msg.key_button)
        if (
            ecode is not None
            and ecode not in self.keyboard.pressed_keys
            and ecode not in self._logically_held
        ):
            if msg.key_button:
                self._button_to_ecode[msg.key_button] = ecode
            self._logically_held.add(ecode)
            self.keyboard.send_key(ecode, True)

    @device_check
    async def on_dkup(self, msg: DKeyUpMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        ecode = self._button_to_ecode.pop(msg.key_button, None) if msg.key_button else None
        if ecode is None:
            ecode = self._resolve_key_ecode(msg.key_id, msg.key_button)
        if ecode is not None:
            self._logically_held.discard(ecode)
            self.keyboard.send_key(ecode, False)

        if msg.key_button in self._synthetic_shift_buttons:
            self._synthetic_shift_buttons.discard(msg.key_button)
            self._logically_held.discard(ev_ecodes.KEY_LEFTSHIFT)
            self.keyboard.send_key(ev_ecodes.KEY_LEFTSHIFT, False)

    @device_check
    async def on_dmdn(self, msg: DMouseDownMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        button = msg.button
        self.mouse.send_button(hid_to_ecode(synergy_to_hid((button << 8) + 0xAA)), True)

    async def on_dmmv(self, msg: DMouseMoveMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).trace('{log}', log=lambda: f'Handle {msg}')
        if client.state != ClientState.ACTIVE or self._awaiting_info_ack:
            return

        now = time.perf_counter()
        if self.interval > 0 and now - self.last_mouse_time < self.interval:
            return
        self.last_mouse_time = now

        use_abs = (
            not self._relative_mouse_override
            if self._relative_mouse_override is not None
            else self.cfg.abs_mouse_move
        )
        if use_abs:
            self.mouse.move_absolute(msg.x, msg.y)
            self.mouse.syn()
        else:
            self.move_count += 1
            if self.move_count >= self.mouse_pos_sync_freq:
                self.mouse.move_absolute(msg.x, msg.y)
                self.mouse.syn()
                self.move_count = 0
                return
            dx, dy = self.ctx.calculate_relative_move(msg.x, msg.y)
            if dx != 0 or dy != 0:
                self.mouse.move_relative(dx, dy)
                self.mouse.syn()

    @device_check
    async def on_dmrm(self, msg: DMouseRelMoveMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).trace('{log}', log=lambda: f'Handle {msg}')
        self.mouse.move_relative(msg.dx, msg.dy)

    @device_check
    async def on_dmup(self, msg: DMouseUpMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        button = msg.button
        self.mouse.send_button(hid_to_ecode(synergy_to_hid((button << 8) + 0xAA)), False)

    @staticmethod
    def _consume_wheel_ticks(accum: int, delta: int) -> tuple[int, int]:
        """Accumulate Synergy 120-unit wheel deltas into discrete scroll ticks."""
        if delta == 0:
            return accum, 0
        if accum != 0 and (accum > 0) != (delta > 0):
            accum = 0
        accum += delta
        ticks = int(accum / 120)
        accum -= ticks * 120
        return accum, ticks

    @device_check
    async def on_dmwm(self, msg: DMouseWheelMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).trace('{log}', log=lambda: f'Handle {msg}')

        if msg.y_delta != 0 or msg.x_delta != 0:
            self.mouse.wheel_hires(dy_120=msg.y_delta, dx_120=msg.x_delta)

        self._wheel_accum_x, dx_ticks = self._consume_wheel_ticks(self._wheel_accum_x, msg.x_delta)
        self._wheel_accum_y, dy_ticks = self._consume_wheel_ticks(self._wheel_accum_y, msg.y_delta)
        if dy_ticks != 0 or dx_ticks != 0:
            self.mouse.wheel_relative(dy=dy_ticks, dx=dx_ticks)

    async def on_dclp(self, msg: DClipboardMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug(
            '{log}',
            log=lambda: (
                f'Handle DCLP(id={msg.identifier}, seq={msg.sequence}, '
                f'flag={msg.flag}, len={len(msg.data)})'
            ),
        )
        if self.clipboard is not None:
            await self.clipboard.on_remote_data(msg)

    @staticmethod
    async def on_dinf(msg: MsgBase, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}, send CIAK')
        await client.send_message(CInfoAckMsg().pack_for_socket())

    async def on_dsop(self, msg: DSetOptionsMsg, client: 'NiriflowClient | None' = None):
        logger.opt(lazy=True).debug(
            '{log}', log=lambda: f'Handle DSOP: {len(msg.options)} option(s)'
        )
        for opt_id, opt_val in msg.options:
            if opt_id in _OPTION_TO_MODIFIER:
                src_mod = _OPTION_TO_MODIFIER[opt_id]
                try:
                    dst_mod = KeyModifierID(opt_val)
                except ValueError:
                    logger.warning(
                        f'Ignoring out-of-range DSOP modifier value {opt_val} for {src_mod.name}'
                    )
                    continue
                self._modifier_map[src_mod] = dst_mod
                logger.info(f'DSOP modifier remap: {src_mod.name} -> {dst_mod.name}')
            elif opt_id == OptionID.HEARTBEAT:
                if opt_val > 0 and client is not None and hasattr(client, 'set_keep_alive_timeout'):
                    timeout = max(3.0, (opt_val / 1000.0) * 3.0)
                    client.set_keep_alive_timeout(timeout)
                    logger.info(f'DSOP heartbeat={opt_val}ms -> keep_alive_timeout={timeout:.1f}s')
            elif opt_id == OptionID.CLIPBOARD_SHARING:
                if self.clipboard is not None:
                    self.clipboard.set_remote_options(enabled=bool(opt_val))
                    logger.info(f'DSOP clipboard_sharing={bool(opt_val)}')
            elif opt_id == OptionID.CLIPBOARD_SHARING_SIZE:
                if self.clipboard is not None and opt_val > 0:
                    self.clipboard.set_remote_options(max_size=opt_val * 1024)
                    logger.info(f'DSOP clipboard_sharing_size={opt_val} KiB')
            elif opt_id == OptionID.RELATIVE_MOUSE_MOVES:
                self._relative_mouse_override = bool(opt_val)
                logger.info(f'DSOP relative_mouse_moves={self._relative_mouse_override}')
            else:
                tag = struct.pack('>I', opt_id & 0xFFFFFFFF).decode('ascii', errors='replace')
                logger.opt(lazy=True).debug(
                    '{log}',
                    log=lambda t=tag, v=opt_val: f'Ignoring unhandled DSOP option {t!r}={v}',
                )

    @staticmethod
    async def on_ddrg(msg: MsgBase, client=None):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        logger.opt(lazy=True).warning('{log}', log=lambda: f'Handler {msg.CODE} is unimplement')

    @staticmethod
    async def on_dftr(msg: MsgBase, client=None):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        logger.opt(lazy=True).warning('{log}', log=lambda: f'Handler {msg.CODE} is unimplement')

    @staticmethod
    async def on_lsyn(msg: DLanguageSynchronisationMsg, client=None):
        logger.opt(lazy=True).info('{log}', log=lambda: f'Server keyboard layouts: {msg.lang_list}')

    @staticmethod
    async def on_secn(msg: DSecureInputNotificationMsg, client=None):
        logger.opt(lazy=True).warning(
            '{log}', log=lambda: f'Server secure input active ({msg.app_name})'
        )

    async def on_qinf(self, msg: MsgBase, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}, send DINF')
        try:
            self.ctx.update_screen_info()
            self.ctx.sync_logical_to_real()
        except Exception as exc:
            logger.opt(lazy=True).warning(
                '{log}', log=lambda err=exc: f'Failed to get mouse position: {err}'
            )
        dinf_msg = DInfoMsg(
            self.ctx.screen_origin[0],
            self.ctx.screen_origin[1],
            self.ctx.screen_size[0],
            self.ctx.screen_size[1],
            0,
            self.ctx.logical_pos[0],
            self.ctx.logical_pos[1],
        )
        assert client.writer is not None
        await client.send_message(dinf_msg.pack_for_socket())

    @staticmethod
    async def on_ebad(msg: MsgBase, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        await client.stop()

    @staticmethod
    async def on_ebsy(msg: MsgBase, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        await client.stop()

    @staticmethod
    async def on_eicv(msg: EIncompatibleMsg, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        logger.opt(lazy=True).error(
            '{log}', log=lambda: f'Version incompatible error: {msg.major}.{msg.minor}'
        )
        await client.stop()

    @staticmethod
    async def on_eunk(msg: MsgBase, client: 'NiriflowClient'):
        logger.opt(lazy=True).debug('{log}', log=lambda: f'Handle {msg}')
        await client.stop()
