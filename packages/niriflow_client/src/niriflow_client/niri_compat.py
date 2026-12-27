"""Backward-compatible shim for legacy niri_compat imports.

niri + macOS/Windows/Linux Deskflow keyboard mapping is now built directly into
`NiriflowHandler` and `niriflow_client.keymaps.keysym_map`.
"""

from loguru import logger

from .keymaps.keysym_map import (
    KEY_ID_TO_ECODE,
    SHIFTED_TO_BASE,
    SYNERGY_KEY_ID_MAP,
    key_id_to_ecode,
)


def patch_handler(handler_class):
    """No-op retained for backward compatibility; NiriflowHandler natively supports niri."""
    logger.debug(
        f'patch_handler({handler_class.__name__}) is now a no-op: '
        'niri + Deskflow key handling is integrated natively in NiriflowHandler'
    )


__all__ = [
    'KEY_ID_TO_ECODE',
    'SHIFTED_TO_BASE',
    'SYNERGY_KEY_ID_MAP',
    'key_id_to_ecode',
    'patch_handler',
]
