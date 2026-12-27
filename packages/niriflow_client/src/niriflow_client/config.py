"""
Global project configuration file.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from niriflow_protocol import DEFAULT_MAX_CLIPBOARD_SIZE
from platformdirs import user_config_path, user_log_path

LogLevel = Literal['TRACE', 'DEBUG', 'INFO', 'SUCCESS', 'WARNING', 'ERROR', 'CRITICAL']
Available_Backends = Literal['uinput']
Available_Clipboard_Backends = Literal[
    'wl-clipboard',
    'none',
]


@dataclass
class Config:
    server: str = 'localhost'
    port: int = 24800
    client_name: str = 'Niriflow'
    screen_width: int | None = None
    screen_height: int | None = None
    mouse_backend: Available_Backends | None = None
    keyboard_backend: Available_Backends | None = None

    # --- Handler ---
    abs_mouse_move: bool = False
    mouse_move_threshold: int = 8  # Unit: ms, approx 125Hz, balances smoothness and performance
    mouse_pos_sync_freq: int = (
        2  # Sync frequency, sync actual mouse position with system every n moves
    )

    # --- Connection ---
    keep_alive_timeout: float = (
        9.0  # Seconds without server traffic before disconnecting (<=0 disables)
    )
    auto_reconnect: bool = True
    reconnect_interval: float = 2.0
    reconnect_max_interval: float = 30.0

    # --- Clipboard ---
    clipboard: bool = True
    clipboard_backend: Available_Clipboard_Backends | None = None
    clipboard_primary: bool = False
    clipboard_max_size: int = DEFAULT_MAX_CLIPBOARD_SIZE

    tls: bool = False
    mtls: bool = False
    tls_trust: bool = False
    pem_path: Path = user_config_path(appname='niriflow', appauthor=False) / 'niriflow.pem'

    # --- Logger ---
    logger_name: str = 'Niriflow'
    log_dir: Path = user_log_path(appname='niriflow', appauthor=False)  # Log directory
    log_file: str = 'niriflow.log'  # Log file name
    log_level_file: LogLevel = 'WARNING'  # File output log level
    log_level_stdout: LogLevel = 'INFO'  # Stdout log level

    def __post_init__(self):
        if isinstance(self.pem_path, str):
            if self.pem_path.startswith('~'):
                self.pem_path = Path(self.pem_path).expanduser()
            self.pem_path = Path(self.pem_path)
        if isinstance(self.log_dir, str):
            if self.log_dir.startswith('~'):
                self.log_dir = Path(self.log_dir).expanduser()
            self.log_dir = Path(self.log_dir)
