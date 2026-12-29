<div align="center">

# Niriflow

![License](https://img.shields.io/github/license/Painwind314/niriflow)
![Python Version](https://img.shields.io/badge/python-3.13%2B-blue)
![Compositor](https://img.shields.io/badge/wayland-niri-blueviolet)

[Home](../README.md) | **English** | [简体中文](./README-zhCN.md)

**A lightweight, pure-CLI Deskflow / Synergy (v1.8) client designed specifically for [`niri`](https://github.com/YaLTeR/niri).**

[Features](#features) • [Requirements](#requirements) • [Quick Start](#quick-start) • [Configuration](#configuration) • [Architecture](#architecture)

</div>

---

## Why Niriflow?

Desktop KVM tools such as **Deskflow** rely on `xdg-desktop-portal` (`RemoteDesktop` / `InputCapture`) on Wayland, which is often unavailable or incomplete on scrollable-tiling compositors like **niri**.

**Niriflow** solves this cleanly by speaking the standard **Deskflow / Synergy v1.8** wire protocol directly to your primary machine (macOS, Windows, or Linux running Deskflow) while integrating natively with **niri**:

- Injects keyboard and mouse input via Linux kernel **`uinput`** (no portal required).
- Queries multi-monitor logical layout, scaling, and hotplug events natively via **`niri msg -j`**.
- Syncs text, HTML, and PNG/BMP screenshots bidirectionally via **`wl-clipboard`** with zero external image library dependencies.
- Runs as a minimal **pure-CLI daemon** with graceful `systemd --user` lifecycle handling.

### Scope & Design Principles

- **niri-only**: Built directly around `niri` IPC and Wayland behavior, without legacy X11/Hyprland/portal complexity.
- **Client-only**: Acts exclusively as a controlled (secondary) machine; run Deskflow on your primary machine.
- **Protocol-pure**: Strictly follows the standard Deskflow / Synergy protocol with zero server-side plugins or sidecars.
- **Pure CLI**: No GUI, no system tray, no popup dialogs—just clean logs and JSON/CLI configuration.

---

## Features

| Area | Capabilities |
|---|---|
| **Protocol (v1.8)** | Full handshake, `TCP_NODELAY`, `DSOP`/`CROP` server options (modifier remapping, heartbeat, relative mouse, clipboard limits), `CALV` keep-alive timeout & exponential-backoff auto-reconnect |
| **Keyboard** | Unified OS-independent `KeyID` mapping (works natively with macOS Deskflow `0xEFxx`/Command keys as well as Windows/Linux servers), `KeyButton` press/release correlation to prevent stuck keys, lock-key LED sync |
| **Mouse & Scroll** | Absolute & relative cursor movement, configurable throttling, horizontal & vertical high-resolution smooth scrolling (`REL_WHEEL_HI_RES` / `REL_HWHEEL_HI_RES` + 120-unit notch accumulation) |
| **niri Display Integration** | Multi-monitor virtual desktop bounding box & scale via `niri msg -j outputs`, live monitor hotplug / resolution updates via `niri msg -j event-stream` (`DINF` + `CIAK` gating) |
| **Clipboard Sharing** | Bidirectional v1.6+ chunked streaming (`CCLP`/`DCLP`) for UTF-8 text, HTML, and images via `wl-copy`/`wl-paste`; pure-stdlib `zlib` 24/32-bit **PNG ↔ DIB** conversion for screenshots; echo-loop suppression & sensitive-entry filtering |
| **Security** | TLS / mTLS encryption with SHA-256 server certificate fingerprint verification (`known_hosts.json`) |

---

## Requirements

1. **Linux + `niri`** (Wayland) with Python **3.13+** and [`uv`](https://docs.astral.sh/uv/).
2. **`/dev/uinput` write permission** for the current user.
3. **`wl-clipboard`** (`wl-copy` and `wl-paste`) for clipboard sharing *(optional; if absent, clipboard sync is automatically disabled with a warning)*.

### Grant `/dev/uinput` Permission

Create `/etc/udev/rules.d/99-niriflow.rules`:

```udev
KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"
```

Add your user to the `input` group and load `uinput`:

```bash
sudo usermod -aG input "$USER"
sudo modprobe uinput
# Re-login for group changes to take effect
```

On **NixOS**, add to `configuration.nix`:

```nix
{
  services.udev.extraRules = ''
    KERNEL=="uinput", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput"
  '';
  users.users.<your_username>.extraGroups = [ "input" ];
  boot.kernelModules = [ "uinput" ];
}
```

Verify permissions:

```bash
ls -l /dev/uinput
# Expected: crw-rw---- 1 root input ... /dev/uinput
```

---

## Quick Start

### 1. Run from Source (`uv`)

```bash
git clone git@github.com:Painwind314/niriflow.git
cd niriflow
uv sync --all-packages

# Connect to your Deskflow server
uv run niriflow --server 192.168.10.55 --client-name Alice

# With verbose debug logs
uv run niriflow --server 192.168.10.55 --client-name Alice --log-level-stdout DEBUG
```

### 2. Run as a `systemd --user` Service

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/niriflow.service << 'EOF'
[Unit]
Description=Niriflow - Deskflow/Synergy Client for niri
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart=/path/to/niriflow/.venv/bin/niriflow --server 192.168.10.55 --client-name Alice
Restart=always
RestartSec=5
Type=simple

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now niriflow
```

> **TLS Note**: If you enable `--tls` or `--mtls` without `--tls-trust`, run `niriflow` once interactively in a terminal to verify and save the server's SHA-256 fingerprint before starting the systemd service.

### 3. Nix Flake

```nix
inputs.niriflow = {
  url = "github:Painwind314/niriflow";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

---

## Configuration

Configuration priority is **CLI flags > JSON config file > built-in defaults**.
Default config path: `~/.config/niriflow/client-config.json` (override with `--config`).

```json
{
  "server": "192.168.10.55",
  "port": 24800,
  "client_name": "Niriflow",
  "screen_width": null,
  "screen_height": null,
  "mouse_backend": "uinput",
  "keyboard_backend": "uinput",

  "abs_mouse_move": false,
  "mouse_move_threshold": 8,
  "mouse_pos_sync_freq": 2,

  "keep_alive_timeout": 9.0,
  "auto_reconnect": true,
  "reconnect_interval": 2.0,
  "reconnect_max_interval": 30.0,

  "clipboard": true,
  "clipboard_backend": null,
  "clipboard_primary": false,
  "clipboard_max_size": 16777216,

  "tls": false,
  "mtls": false,
  "tls_trust": false,
  "pem_path": "~/.config/niriflow/niriflow.pem",

  "logger_name": "Niriflow",
  "log_dir": "~/.local/state/niriflow/log",
  "log_file": "niriflow.log",
  "log_level_file": "WARNING",
  "log_level_stdout": "INFO"
}
```

Useful CLI flags:

- `--clipboard / --no-clipboard`: Enable or disable clipboard sharing (default: enabled).
- `--clipboard-primary`: Also sync Wayland primary selection (middle-click clipboard).
- `--abs-mouse-move`: Use direct absolute mouse positioning on every move.
- `--auto-reconnect / --no-auto-reconnect`: Toggle automatic reconnection with exponential backoff.
- `--keep-alive-timeout <seconds>`: Disconnect and reconnect if no server packet arrives within N seconds (default `9.0`; `<= 0` disables).
- `--tls` / `--mtls` / `--tls-trust`: TLS encryption options.

Run `uv run niriflow --help` for the complete list.

---

## Architecture

```text
niriflow/
├── main.py                                  # Convenience entry script
├── packages/
│   ├── niriflow_protocol/                   # Standalone Deskflow/Synergy v1.8 wire protocol library
│   │   └── src/niriflow_protocol/
│   │       ├── core.py                      # Struct packing/unpacking & message registry
│   │       ├── messages.py                  # Handshake, input, clipboard, DSOP/CROP messages
│   │       ├── parser.py                    # Streaming TCP packet parser
│   │       ├── clipboard.py                 # IClipboard codec, v1.6+ chunker, stdlib PNG<->DIB
│   │       ├── protocol_types.py            # MsgID, ModifierKeyMask, OptionID, Clipboard enums
│   │       └── struct_types.py              # Fixed/variable binary field annotations
│   └── niriflow_client/                     # niri Wayland client implementation
│       └── src/niriflow_client/
│           ├── app.py                       # Typer CLI & SIGINT/SIGTERM lifecycle
│           ├── config.py                    # Typed configuration dataclass
│           ├── client/                      # Async TCP/TLS client, dispatcher, handlers
│           ├── clipboard/                   # ClipboardManager + wl-clipboard backend
│           ├── device/                      # uinput virtual devices + NiriDeviceContext
│           └── keymaps/                     # Unified KeyID/keysym & DSOP modifier remapping
└── tests/                                   # Protocol, clipboard, niri context, DSOP & uinput tests
```

### Development

```bash
# Run full test suite
uv run pytest

# Format and lint
uv run ruff format packages/ tests/
uv run ruff check packages/ tests/
```

---

## Acknowledgments

- Originally forked from [GOKORURI007/pynergy](https://github.com/GOKORURI007/pynergy) — thank you for the clean Python protocol and `uinput` foundation.
- [Deskflow](https://github.com/deskflow/deskflow) & [Synergy](https://github.com/symless/synergy-core) — network KVM protocol specification.
- [niri](https://github.com/YaLTeR/niri) — scrollable-tiling Wayland compositor.
