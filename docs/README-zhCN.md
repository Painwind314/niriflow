<div align="center">

# Niriflow

![License](https://img.shields.io/github/license/Painwind314/niriflow)
![Python Version](https://img.shields.io/badge/python-3.13%2B-blue)
![Compositor](https://img.shields.io/badge/wayland-niri-blueviolet)

[Home](../README.md) | [English](./README-en.md) | **简体中文**

**专为 [`niri`](https://github.com/YaLTeR/niri)（Wayland）打造的极简、纯 CLI Deskflow / Synergy（v1.8）协议被控端客户端。**

[特性](#特性) • [环境准备](#环境准备) • [快速开始](#快速开始) • [配置说明](#配置说明) • [项目结构](#项目结构)

</div>

---

## 为什么做 Niriflow？

**Deskflow** 等主流跨平台键鼠共享软件在 Wayland 下依赖 `xdg-desktop-portal`（`RemoteDesktop` / `InputCapture`），而在 **niri** 这类滚动平铺合成器上往往不可用或不完整。

**Niriflow** 直接实现标准 **Deskflow / Synergy v1.8** 网络协议，与主控机（macOS / Windows / Linux 上的 Deskflow）无缝直连，同时在本地深度贴合 **niri**：

- 通过 Linux 内核 **`uinput`** 直接注入键鼠事件，无需 RemoteDesktop portal；
- 通过 **`niri msg -j`** 原生获取多显示器逻辑布局、缩放比与显示器热插拔事件；
- 基于 **`wl-clipboard`** 实现文本、HTML 与 PNG/BMP 截图双向同步（纯标准库转换，零第三方图像依赖）；
- 极简 **纯 CLI 守护进程**，优雅支持 `systemd --user` 常驻。

### 定位与边界

- **专注 `niri`**：只面向 `niri`（Wayland）深度打磨，不背 X11 / Hyprland / Portal 的历史包袱；
- **只做 Client（被控端）**：主控端交给 macOS / Windows / Linux 上的 Deskflow；
- **严守标准协议**：零服务端侵入，不依赖任何自定义服务端插件或伴生程序；
- **纯 CLI**：无 GUI、无托盘、无弹窗，纯日志与配置文件驱动。

---

## 特性

| 模块 | 能力 |
|---|---|
| **协议（v1.8）** | 完整握手、`TCP_NODELAY`、`DSOP`/`CROP` 服务端选项（修饰键重映射、心跳间隔、相对鼠标、剪贴板开关/上限）、KeepAlive 超时判定与指数退避自动重连 |
| **键盘** | 统一的跨 OS `KeyID` 映射（原生开箱兼容 macOS Deskflow 的 `0xEFxx`/Command 键与 Windows/Linux 服务端）、按 `KeyButton` 关联按下/释放防止卡键、锁键 LED 同步 |
| **鼠标与滚轮** | 绝对/相对移动、可配置节流、横纵双向高分辨率平滑滚动（`REL_WHEEL_HI_RES` / `REL_HWHEEL_HI_RES` + 120 单位离散刻度累加） |
| **niri 屏幕集成** | 通过 `niri msg -j outputs` 计算多屏虚拟桌面原点与范围；监听 `niri msg -j event-stream` 在显示器热插拔或缩放变化时自动重建 `uinput` 边界并上报 `DINF`（等待 `CIAK` 同步） |
| **剪贴板共享** | 双向 v1.6+ 流式分片（`CCLP`/`DCLP`），支持 UTF-8 文本、HTML 与图片；纯 Python 标准库 `zlib` 实现 24/32-bit **PNG ↔ DIB** 互转（直接打通跨系统截图粘贴），内置防回环与密码管理器敏感内容跳过 |
| **安全加密** | 支持 TLS / mTLS 加密与服务端证书 SHA-256 指纹校验（`known_hosts.json`） |

---

## 环境准备

1. **Linux + `niri`**（Wayland），Python **3.13+** 与 [`uv`](https://docs.astral.sh/uv/)。
2. 当前用户拥有 **`/dev/uinput`** 读写权限。
3. 安装 **`wl-clipboard`**（`wl-copy` / `wl-paste`）用于剪贴板同步*（可选；未安装时仅提示警告并自动禁用剪贴板，不影响键鼠控制）*。

### 配置 `/dev/uinput` 权限

创建规则文件 `/etc/udev/rules.d/99-niriflow.rules`：

```udev
KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"
```

将当前用户加入 `input` 组并加载模块：

```bash
sudo usermod -aG input "$USER"
sudo modprobe uinput
# 修改用户组后需要重新登录桌面会话生效
```

**NixOS** 可直接在 `configuration.nix` 中声明：

```nix
{
  services.udev.extraRules = ''
    KERNEL=="uinput", MODE="0660", GROUP="input", OPTIONS+="static_node=uinput"
  '';
  users.users.<你的用户名>.extraGroups = [ "input" ];
  boot.kernelModules = [ "uinput" ];
}
```

验证权限：

```bash
ls -l /dev/uinput
# 正常输出类似：crw-rw---- 1 root input ... /dev/uinput
```

---

## 快速开始

### 1. 源码运行（`uv`）

```bash
git clone git@github.com:Painwind314/niriflow.git
cd niriflow
uv sync --all-packages

# 连接你的 Deskflow 服务端
uv run niriflow --server 192.168.10.55 --client-name Alice

# 开启调试日志排查键鼠/剪贴板事件
uv run niriflow --server 192.168.10.55 --client-name Alice --log-level-stdout DEBUG
```

### 2. 配置 `systemd --user` 后台常驻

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

> **TLS 提示**：如果启用了 `--tls` 或 `--mtls` 且未传 `--tls-trust`，首次连接需要先在终端交互运行一次以确认并保存服务端指纹，之后再交给 systemd 后台运行。

### 3. Nix Flake

```nix
inputs.niriflow = {
  url = "github:Painwind314/niriflow";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

---

## 配置说明

配置优先级：**命令行参数 > JSON 配置文件 > 默认值**。
默认配置文件位于 `~/.config/niriflow/client-config.json`（可通过 `--config` 指定）。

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

常用命令行参数：

- `--clipboard / --no-clipboard`：开启或关闭剪贴板共享（默认开启）。
- `--clipboard-primary`：同时同步 Wayland 中键主选区（primary selection）。
- `--abs-mouse-move`：每次移动均使用绝对坐标。
- `--auto-reconnect / --no-auto-reconnect`：开关断线自动重连（指数退避）。
- `--keep-alive-timeout <秒>`：超过指定秒数未收到服务端消息则主动断开重连（默认 `9.0`，`<= 0` 关闭）。
- `--tls` / `--mtls` / `--tls-trust`：TLS 加密选项。

完整参数列表请执行 `uv run niriflow --help`。

---

## 项目结构

```text
niriflow/
├── main.py                                  # 便捷启动入口
├── packages/
│   ├── niriflow_protocol/                   # 独立 Deskflow/Synergy v1.8 协议库
│   │   └── src/niriflow_protocol/
│   │       ├── core.py                      # 二进制编解码与消息注册表
│   │       ├── messages.py                  # 握手、键鼠、剪贴板、DSOP/CROP 消息定义
│   │       ├── parser.py                    # TCP 流式报文解析器
│   │       ├── clipboard.py                 # IClipboard 编解码、v1.6+ 分片与纯标准库 PNG↔DIB
│   │       ├── protocol_types.py            # MsgID、ModifierKeyMask、OptionID、剪贴板枚举
│   │       └── struct_types.py              # 定长/变长二进制字段类型注解
│   └── niriflow_client/                     # niri Wayland 客户端实现
│       └── src/niriflow_client/
│           ├── app.py                       # Typer CLI 与 SIGINT/SIGTERM 生命周期管理
│           ├── config.py                    # 配置数据类
│           ├── client/                      # 异步 TCP/TLS 客户端、分发器与消息处理器
│           ├── clipboard/                   # ClipboardManager 与 wl-clipboard 后端
│           ├── device/                      # uinput 虚拟设备与 NiriDeviceContext
│           └── keymaps/                     # 统一 KeyID/keysym 映射与 DSOP 修饰键重映射
└── tests/                                   # 协议、剪贴板、niri 上下文、DSOP 与 uinput 测试
```

### 本地开发

```bash
# 运行全量测试
uv run pytest

# 代码格式化与静态检查
uv run ruff format packages/ tests/
uv run ruff check packages/ tests/
```

---

## 致谢

- 项目最初 Fork 自 [GOKORURI007/pynergy](https://github.com/GOKORURI007/pynergy)，感谢原作者打下的 Python 协议库与 `uinput` 基础。
- [Deskflow](https://github.com/deskflow/deskflow) 与 [Synergy](https://github.com/symless/synergy-core) — 网络 KVM 协议规范。
- [niri](https://github.com/YaLTeR/niri) — 滚动平铺 Wayland 合成器。
