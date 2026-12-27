"""Unified Synergy/Deskflow KeyID (keysym) -> Linux evdev keycode mapping and DSOP modifier remap."""

from evdev import ecodes as e
from niriflow_protocol import KeyModifierID

# Printable unshifted ASCII KeyIDs (US base layout) -> Linux evdev ecodes
KEY_ID_TO_ECODE: dict[int, int] = {
    0x0020: e.KEY_SPACE,
    0x0030: e.KEY_0,
    0x0031: e.KEY_1,
    0x0032: e.KEY_2,
    0x0033: e.KEY_3,
    0x0034: e.KEY_4,
    0x0035: e.KEY_5,
    0x0036: e.KEY_6,
    0x0037: e.KEY_7,
    0x0038: e.KEY_8,
    0x0039: e.KEY_9,
    0x002D: e.KEY_MINUS,
    0x003D: e.KEY_EQUAL,
    0x0060: e.KEY_GRAVE,
    0x005B: e.KEY_LEFTBRACE,
    0x005D: e.KEY_RIGHTBRACE,
    0x005C: e.KEY_BACKSLASH,
    0x003B: e.KEY_SEMICOLON,
    0x0027: e.KEY_APOSTROPHE,
    0x002C: e.KEY_COMMA,
    0x002E: e.KEY_DOT,
    0x002F: e.KEY_SLASH,
    0x0061: e.KEY_A,
    0x0062: e.KEY_B,
    0x0063: e.KEY_C,
    0x0064: e.KEY_D,
    0x0065: e.KEY_E,
    0x0066: e.KEY_F,
    0x0067: e.KEY_G,
    0x0068: e.KEY_H,
    0x0069: e.KEY_I,
    0x006A: e.KEY_J,
    0x006B: e.KEY_K,
    0x006C: e.KEY_L,
    0x006D: e.KEY_M,
    0x006E: e.KEY_N,
    0x006F: e.KEY_O,
    0x0070: e.KEY_P,
    0x0071: e.KEY_Q,
    0x0072: e.KEY_R,
    0x0073: e.KEY_S,
    0x0074: e.KEY_T,
    0x0075: e.KEY_U,
    0x0076: e.KEY_V,
    0x0077: e.KEY_W,
    0x0078: e.KEY_X,
    0x0079: e.KEY_Y,
    0x007A: e.KEY_Z,
}

# Shifted ASCII KeyIDs -> unshifted base KeyIDs
SHIFTED_TO_BASE: dict[int, int] = {
    0x0041: 0x0061,
    0x0042: 0x0062,
    0x0043: 0x0063,
    0x0044: 0x0064,
    0x0045: 0x0065,
    0x0046: 0x0066,
    0x0047: 0x0067,
    0x0048: 0x0068,
    0x0049: 0x0069,
    0x004A: 0x006A,
    0x004B: 0x006B,
    0x004C: 0x006C,
    0x004D: 0x006D,
    0x004E: 0x006E,
    0x004F: 0x006F,
    0x0050: 0x0070,
    0x0051: 0x0071,
    0x0052: 0x0072,
    0x0053: 0x0073,
    0x0054: 0x0074,
    0x0055: 0x0075,
    0x0056: 0x0076,
    0x0057: 0x0077,
    0x0058: 0x0078,
    0x0059: 0x0079,
    0x005A: 0x007A,
    0x0021: 0x0031,
    0x0040: 0x0032,
    0x0023: 0x0033,
    0x0024: 0x0034,
    0x0025: 0x0035,
    0x005E: 0x0036,
    0x0026: 0x0037,
    0x002A: 0x0038,
    0x0028: 0x0039,
    0x0029: 0x0030,
    0x005F: 0x002D,
    0x002B: 0x003D,
    0x007E: 0x0060,
    0x007B: 0x005B,
    0x007D: 0x005D,
    0x007C: 0x005C,
    0x003A: 0x003B,
    0x0022: 0x0027,
    0x003C: 0x002C,
    0x003E: 0x002E,
    0x003F: 0x002F,
}

# Standard Synergy / X11 keysyms -> Linux evdev ecodes
SYNERGY_KEY_ID_MAP: dict[int, int] = {
    0xFF08: e.KEY_BACKSPACE,
    0xFF09: e.KEY_TAB,
    0xFF0D: e.KEY_ENTER,
    0xFF13: e.KEY_PAUSE,
    0xFF14: e.KEY_SCROLLLOCK,
    0xFF1B: e.KEY_ESC,
    0xFFFF: e.KEY_DELETE,
    0xFF50: e.KEY_HOME,
    0xFF51: e.KEY_LEFT,
    0xFF52: e.KEY_UP,
    0xFF53: e.KEY_RIGHT,
    0xFF54: e.KEY_DOWN,
    0xFF55: e.KEY_PAGEUP,
    0xFF56: e.KEY_PAGEDOWN,
    0xFF57: e.KEY_END,
    0xFF61: e.KEY_SYSRQ,
    0xFF63: e.KEY_INSERT,
    0xFF67: e.KEY_COMPOSE,
    0xFF7F: e.KEY_NUMLOCK,
    # Keypad
    0xFF8D: e.KEY_KPENTER,
    0xFFAA: e.KEY_KPASTERISK,
    0xFFAB: e.KEY_KPPLUS,
    0xFFAD: e.KEY_KPMINUS,
    0xFFAE: e.KEY_KPDOT,
    0xFFAF: e.KEY_KPSLASH,
    0xFFB0: e.KEY_KP0,
    0xFFB1: e.KEY_KP1,
    0xFFB2: e.KEY_KP2,
    0xFFB3: e.KEY_KP3,
    0xFFB4: e.KEY_KP4,
    0xFFB5: e.KEY_KP5,
    0xFFB6: e.KEY_KP6,
    0xFFB7: e.KEY_KP7,
    0xFFB8: e.KEY_KP8,
    0xFFB9: e.KEY_KP9,
    # Function keys
    0xFFBE: e.KEY_F1,
    0xFFBF: e.KEY_F2,
    0xFFC0: e.KEY_F3,
    0xFFC1: e.KEY_F4,
    0xFFC2: e.KEY_F5,
    0xFFC3: e.KEY_F6,
    0xFFC4: e.KEY_F7,
    0xFFC5: e.KEY_F8,
    0xFFC6: e.KEY_F9,
    0xFFC7: e.KEY_F10,
    0xFFC8: e.KEY_F11,
    0xFFC9: e.KEY_F12,
    # Modifiers
    0xFFE1: e.KEY_LEFTSHIFT,
    0xFFE2: e.KEY_RIGHTSHIFT,
    0xFFE3: e.KEY_LEFTCTRL,
    0xFFE4: e.KEY_RIGHTCTRL,
    0xFFE5: e.KEY_CAPSLOCK,
    0xFFE7: e.KEY_LEFTMETA,
    0xFFE8: e.KEY_RIGHTMETA,
    0xFFE9: e.KEY_LEFTALT,
    0xFFEA: e.KEY_RIGHTALT,
    0xFFEB: e.KEY_LEFTMETA,  # Super_L (macOS left Command)
    0xFFEC: e.KEY_RIGHTMETA,  # Super_R (macOS right Command)
    0xFE03: e.KEY_RIGHTALT,  # ISO_Level3_Shift (AltGr)
}

SHIFT_ECODES = frozenset({e.KEY_LEFTSHIFT, e.KEY_RIGHTSHIFT})

# Modifier ecode -> (KeyModifierID, is_right_side)
_ECODE_TO_MODIFIER: dict[int, tuple[KeyModifierID, bool]] = {
    e.KEY_LEFTSHIFT: (KeyModifierID.SHIFT, False),
    e.KEY_RIGHTSHIFT: (KeyModifierID.SHIFT, True),
    e.KEY_LEFTCTRL: (KeyModifierID.CONTROL, False),
    e.KEY_RIGHTCTRL: (KeyModifierID.CONTROL, True),
    e.KEY_LEFTALT: (KeyModifierID.ALT, False),
    e.KEY_RIGHTALT: (KeyModifierID.ALTGR, True),
    e.KEY_LEFTMETA: (KeyModifierID.SUPER, False),
    e.KEY_RIGHTMETA: (KeyModifierID.SUPER, True),
}

# (KeyModifierID, is_right_side) -> Linux evdev ecode
_MODIFIER_TO_ECODE: dict[tuple[KeyModifierID, bool], int] = {
    (KeyModifierID.SHIFT, False): e.KEY_LEFTSHIFT,
    (KeyModifierID.SHIFT, True): e.KEY_RIGHTSHIFT,
    (KeyModifierID.CONTROL, False): e.KEY_LEFTCTRL,
    (KeyModifierID.CONTROL, True): e.KEY_RIGHTCTRL,
    (KeyModifierID.ALT, False): e.KEY_LEFTALT,
    (KeyModifierID.ALT, True): e.KEY_RIGHTALT,
    (KeyModifierID.META, False): e.KEY_LEFTMETA,
    (KeyModifierID.META, True): e.KEY_RIGHTMETA,
    (KeyModifierID.SUPER, False): e.KEY_LEFTMETA,
    (KeyModifierID.SUPER, True): e.KEY_RIGHTMETA,
    (KeyModifierID.ALTGR, False): e.KEY_RIGHTALT,
    (KeyModifierID.ALTGR, True): e.KEY_RIGHTALT,
}


def key_id_to_ecode(key_id: int) -> int | None:
    """Resolve an OS-independent Synergy/Deskflow KeyID (keysym) to a Linux evdev keycode."""
    if key_id in SYNERGY_KEY_ID_MAP:
        return SYNERGY_KEY_ID_MAP[key_id]
    if key_id in KEY_ID_TO_ECODE:
        return KEY_ID_TO_ECODE[key_id]
    base = SHIFTED_TO_BASE.get(key_id)
    if base is not None and base in KEY_ID_TO_ECODE:
        return KEY_ID_TO_ECODE[base]

    # macOS Deskflow sends special X11 keysyms offset by -0x1000 (0xEFxx = 0xFFxx - 0x1000)
    if 0xEF00 <= key_id <= 0xEFFF:
        adjusted = key_id + 0x1000
        if adjusted in SYNERGY_KEY_ID_MAP:
            return SYNERGY_KEY_ID_MAP[adjusted]
        adjusted_base = SHIFTED_TO_BASE.get(adjusted)
        if adjusted_base is not None and adjusted_base in KEY_ID_TO_ECODE:
            return KEY_ID_TO_ECODE[adjusted_base]

    return None


def apply_modifier_map(
    ecode: int,
    modifier_map: dict[KeyModifierID, KeyModifierID],
) -> int | None:
    """Apply DSOP modifier remapping to an evdev keycode.

    Returns None when the modifier has been mapped to KeyModifierID.NULL (disabled).
    """
    if not modifier_map:
        return ecode

    mod_info = _ECODE_TO_MODIFIER.get(ecode)
    if mod_info is None:
        return ecode

    mod_id, is_right = mod_info
    target = modifier_map.get(mod_id)
    if target is None:
        return ecode
    if target == KeyModifierID.NULL:
        return None
    return _MODIFIER_TO_ECODE.get((target, is_right), ecode)
