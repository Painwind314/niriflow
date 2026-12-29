# Niriflow

![License](https://img.shields.io/github/license/Painwind314/niriflow)
![Python](https://img.shields.io/badge/python-3.13%2B-blue)
![Wayland](https://img.shields.io/badge/wayland-niri-blueviolet)

**A pure-CLI Deskflow / Synergy (v1.8) client built for [`niri`](https://github.com/YaLTeR/niri).**

- **Zero portal required** — injects keyboard & mouse via Linux `uinput` (with high-res smooth scroll).
- **niri-native** — reads multi-monitor layout & hotplug changes directly from `niri msg -j`.
- **Full clipboard sync** — bidirectional text, HTML, and PNG screenshot sync via `wl-clipboard` (zero image library deps).
- **Protocol-complete** — Deskflow v1.8, TLS/mTLS, `DSOP` modifier remapping, keep-alive timeout & auto-reconnect.

## Install

贴给你的 Agent：

> 帮我安装并配置 https://github.com/Painwind314/niriflow ：按仓库 `docs/README-zhCN.md` 检查 `/dev/uinput` 权限与 `wl-clipboard`，用 `uv sync --all-packages` 安装依赖，并帮我配置好连接 Deskflow 服务端的启动命令（或 `systemd --user` 服务）。

Or run manually:

```bash
git clone https://github.com/Painwind314/niriflow.git
cd niriflow
uv sync --all-packages
uv run niriflow --server <DESKFLOW_SERVER_IP> --client-name <CLIENT_NAME>
```

> Requires `/dev/uinput` write permission (`input` group + udev rule) and `wl-clipboard` for clipboard sharing.

## Docs

- Detailed Guide: [English](./docs/README-en.md) | [简体中文](./docs/README-zhCN.md)

## Credits

Forked from [GOKORURI007/pynergy](https://github.com/GOKORURI007/pynergy). Built for [Deskflow](https://github.com/deskflow/deskflow) & [niri](https://github.com/YaLTeR/niri).
