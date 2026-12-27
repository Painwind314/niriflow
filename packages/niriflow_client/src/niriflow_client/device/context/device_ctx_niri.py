"""Native niri Wayland device context using `niri msg -j outputs`."""

import asyncio
import contextlib
import json
import subprocess
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from niriflow_client.device.base import BaseDeviceContext

_SCREEN_CHANGE_EVENTS = frozenset({'OutputsChanged', 'ConfigLoaded'})


class NiriDeviceContext(BaseDeviceContext):
    """Device context tailored for the niri Wayland compositor."""

    def __init__(self, override_size: tuple[int, int] | None = None):
        super().__init__()
        self._override_size = override_size

    @staticmethod
    def parse_niri_outputs(raw_json: str) -> tuple[tuple[int, int], tuple[int, int], float] | None:
        """Parse `niri msg -j outputs` JSON into ((origin_x, origin_y), (width, height), scale)."""
        data: Any = json.loads(raw_json)
        outputs = list(data.values()) if isinstance(data, dict) else list(data)

        rects: list[tuple[int, int, int, int, float]] = []
        for out in outputs:
            if not isinstance(out, dict):
                continue
            logical = out.get('logical')
            if not isinstance(logical, dict):
                continue
            width = int(logical.get('width', 0))
            height = int(logical.get('height', 0))
            if width <= 0 or height <= 0:
                continue
            x = int(logical.get('x', 0))
            y = int(logical.get('y', 0))
            scale = float(logical.get('scale', 1.0))
            rects.append((x, y, x + width, y + height, scale))

        if not rects:
            return None

        min_x = min(r[0] for r in rects)
        min_y = min(r[1] for r in rects)
        max_x = max(r[2] for r in rects)
        max_y = max(r[3] for r in rects)
        return (min_x, min_y), (max_x - min_x, max_y - min_y), rects[0][4]

    def update_screen_info(self) -> None:
        if self._override_size is not None:
            self.screen_origin = (0, 0)
            self.screen_size = self._override_size
            return

        # 1. Native niri IPC (`niri msg -j outputs`)
        try:
            result = subprocess.run(
                ['niri', 'msg', '-j', 'outputs'],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if result.returncode == 0 and result.stdout.strip():
                parsed = self.parse_niri_outputs(result.stdout)
                if parsed is not None:
                    self.screen_origin, self.screen_size, self.scale = parsed
                    return
        except Exception as exc:
            logger.opt(lazy=True).debug(
                '{log}',
                log=lambda err=exc: f'Failed to query niri outputs via IPC: {err}',
            )

        # 2. Fallback: kernel DRM modes
        try:
            res = self.get_active_screen_resolution_by_kernel()
            match res:
                case (int(x), int(y)):
                    self.screen_origin = (0, 0)
                    self.screen_size = (x, y)
                    return
                case _:
                    raise ValueError('Failed to get active screen resolution by kernel')
        except Exception as exc:
            logger.opt(lazy=True).warning(
                '{log}', log=lambda err=exc: f'Kernel DRM screen detection failed: {err}'
            )

        self.screen_origin = (0, 0)
        self.screen_size = (1920, 1080)
        logger.opt(lazy=True).warning(
            '{log}', log=lambda: f'Using default screen size: {self.screen_size}'
        )

    def get_real_cursor_pos(self) -> tuple[int, int] | None:
        # niri does not expose global pointer polling over IPC; return the center fallback.
        if self.screen_size[0] > 0 and self.screen_size[1] > 0:
            ox, oy = self.screen_origin
            return ox + self.screen_size[0] // 2, oy + self.screen_size[1] // 2
        return None

    async def watch_screen_changes(
        self,
        on_change: Callable[[tuple[int, int], tuple[int, int]], Awaitable[None]],
    ) -> None:
        """Listen to `niri msg -j event-stream` and notify when display geometry changes."""
        if self._override_size is not None:
            return

        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                'niri',
                'msg',
                '-j',
                'event-stream',
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            assert proc.stdout is not None
            last_geometry = (self.screen_origin, self.screen_size)

            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    event = json.loads(line.decode('utf-8', errors='ignore'))
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                if not (_SCREEN_CHANGE_EVENTS & event.keys()):
                    continue

                self.update_screen_info()
                new_geometry = (self.screen_origin, self.screen_size)
                if new_geometry != last_geometry:
                    last_geometry = new_geometry
                    await on_change(self.screen_origin, self.screen_size)
        except asyncio.CancelledError:
            raise
        except FileNotFoundError:
            logger.debug('niri executable not found; dynamic screen watching disabled')
        except Exception as exc:
            logger.opt(lazy=True).debug(
                '{log}', log=lambda err=exc: f'niri event-stream stopped: {err}'
            )
        finally:
            if proc is not None and proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except TimeoutError:
                    proc.kill()
                    with contextlib.suppress(Exception):
                        await proc.wait()
