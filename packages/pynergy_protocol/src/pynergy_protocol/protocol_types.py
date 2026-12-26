"""
协议类型定义模块

定义 Deskflow 协议中使用的消息类型和类型别名。
"""

from enum import Enum


class MsgID(str, Enum):
    """Deskflow message type enum"""

    # --- handshake ---
    Hello = 'Hello'
    HelloBack = 'HelloBack'

    # --- command ---
    CCLP = 'CCLP'
    """Clipboard grab notification"""
    CBYE = 'CBYE'
    """Close connection command"""
    CINN = 'CINN'
    """Enter screen command"""
    CIAK = 'CIAK'
    """Screen information acknowledgment"""
    CALV = 'CALV'
    """Keep-alive message"""
    COUT = 'COUT'
    """Leave screen command"""
    CNOP = 'CNOP'
    """No operation command"""
    CROP = 'CROP'
    """Reset options command"""
    CSEC = 'CSEC'
    """Screensaver state change"""

    # --- data ---
    DKDN = 'DKDN'
    """Key press event"""
    DKDL = 'DKDL'
    """Key press with language code"""
    DKRP = 'DKRP'
    """Key auto-repeat event"""
    DKUP = 'DKUP'
    """Key release event"""
    DMDN = 'DMDN'
    """Mouse press event"""
    DMMV = 'DMMV'
    """Mouse move event"""
    DMRM = 'DMRM'
    """Relative mouse movement"""
    DMUP = 'DMUP'
    """Mouse release event"""
    DMWM = 'DMWM'
    """Mouse wheel scroll event"""
    DCLP = 'DCLP'
    """Clipboard data transfer"""
    DINF = 'DINF'
    """Client screen information"""
    DSOP = 'DSOP'
    """Set client options"""
    DDRG = 'DDRG'
    """Drag and drop information"""
    DFTR = 'DFTR'
    """File transfer data"""
    LSYN = 'LSYN'
    """Language synchronization"""
    SECN = 'SECN'
    """Secure input notification (macOS)"""

    # --- query ---
    QINF = 'QINF'
    """Query screen information"""

    # --- error ---
    EBAD = 'EBAD'
    """Protocol violation"""
    EBSY = 'EBSY'
    """Client name already in use"""
    EICV = 'EICV'
    """Incompatible pynergy_protocol versions"""
    EUNK = 'EUNK'
    """Unknown client name"""


class ModifierKeyMask(int, Enum):
    """Modifier key mask"""

    Shift = 0x0001
    Control = 0x0002
    Alt = 0x0004
    Meta = 0x0008
    Super = 0x0010
    AltGr = 0x0020
    Level5Lock = 0x0040
    CapsLock = 0x1000
    NumLock = 0x2000
    ScrollLock = 0x4000


class ClipboardID(int, Enum):
    """Synergy/Deskflow clipboard identifiers"""

    CLIPBOARD = 0
    """Main clipboard (Ctrl+C / Ctrl+V)"""
    SELECTION = 1
    """Primary selection (X11/Wayland middle-click selection)"""


class ClipboardFormat(int, Enum):
    """IClipboard::Format values used inside marshalled clipboard payloads"""

    TEXT = 0
    """UTF-8 plain text with LF newlines"""
    BITMAP = 1
    """Windows DIB bitmap (BMP without the 14-byte BITMAPFILEHEADER)"""
    HTML = 2
    """UTF-8 HTML fragment"""


class ClipboardChunkMark(int, Enum):
    """Chunk markers used in DCLP (Protocol v1.6+)"""

    SINGLE = 0
    """Single complete chunk (unchunked / legacy compatibility)"""
    DATA_START = 1
    """Start of chunked transfer; data contains ASCII decimal total byte size"""
    DATA_CHUNK = 2
    """Payload chunk containing raw bytes"""
    DATA_END = 3
    """End of chunked transfer; data is empty"""


class OptionID(int, Enum):
    """Synergy/Deskflow DSOP option identifiers (4-char ASCII FourCC packed big-endian)."""

    HALF_DUPLEX_CAPS_LOCK = 0x4844434C  # 'HDCL'
    HALF_DUPLEX_NUM_LOCK = 0x48444E4C  # 'HDNL'
    HALF_DUPLEX_SCROLL_LOCK = 0x4844534C  # 'HDSL'
    MODIFIER_MAP_SHIFT = 0x4D4F4453  # 'MODS'
    MODIFIER_MAP_CONTROL = 0x4D4F4443  # 'MODC'
    MODIFIER_MAP_ALT = 0x4D4F4441  # 'MODA'
    MODIFIER_MAP_ALTGR = 0x4D4F4447  # 'MODG'
    MODIFIER_MAP_META = 0x4D4F444D  # 'MODM'
    MODIFIER_MAP_SUPER = 0x4D4F4455  # 'MODU'
    HEARTBEAT = 0x48425254  # 'HBRT' (milliseconds)
    RELATIVE_MOUSE_MOVES = 0x4D444C54  # 'MDLT'
    CLIPBOARD_SHARING = 0x434C5053  # 'CLPS'
    CLIPBOARD_SHARING_SIZE = 0x434C505A  # 'CLPZ' (KiB)


class KeyModifierID(int, Enum):
    """Synergy/Deskflow KeyModifierID values used by DSOP modifier remapping."""

    NULL = 0
    SHIFT = 1
    CONTROL = 2
    ALT = 3
    META = 4
    SUPER = 5
    ALTGR = 6
