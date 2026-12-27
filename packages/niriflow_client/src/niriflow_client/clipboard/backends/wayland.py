"""Wayland clipboard backend using wl-clipboard (`wl-copy` / `wl-paste`)."""

import asyncio
import contextlib
import hashlib
import shutil
from collections.abc import Awaitable, Callable

from loguru import logger
from niriflow_protocol import (
    DEFAULT_MAX_CLIPBOARD_SIZE,
    ClipboardData,
    ClipboardFormat,
    ClipboardID,
    bmp_to_dib,
    dib_to_bmp,
    dib_to_png,
    png_to_dib,
)

from ..base import BaseClipboardBackend

_TEXT_MIME_PRIORITY = (
    'text/plain;charset=utf-8',
    'UTF8_STRING',
    'text/plain',
)
_BMP_MIME_PRIORITY = (
    'image/bmp',
    'image/x-bmp',
)
_SENSITIVE_MIME_HINTS = ('x-kde-passwordManagerHint',)


class WaylandClipboardBackend(BaseClipboardBackend):
    """Clipboard backend for Wayland sessions powered by `wl-copy` and `wl-paste`."""

    def __init__(
        self,
        *,
        max_size: int = DEFAULT_MAX_CLIPBOARD_SIZE,
        timeout: float = 3.0,
    ):
        self.max_size = max_size
        self.timeout = timeout
        self._watch_procs: dict[ClipboardID, asyncio.subprocess.Process] = {}
        # Maps clipboard_id -> (sha256(written_png), original_dib) for fast exact echo suppression
        self._last_written_png: dict[ClipboardID, tuple[bytes, bytes]] = {}

    @classmethod
    def is_available(cls) -> bool:
        return shutil.which('wl-copy') is not None and shutil.which('wl-paste') is not None

    @staticmethod
    def _primary_args(clipboard_id: ClipboardID) -> list[str]:
        return ['--primary'] if clipboard_id == ClipboardID.SELECTION else []

    def select_write_data(self, data: ClipboardData) -> ClipboardData:
        """wl-copy advertises a single MIME type per invocation.

        Prefer plain text when available so pasting works in terminals, editors,
        and GUI apps alike; fall back to bitmap, then HTML.
        """
        if data.is_empty():
            return ClipboardData()

        if ClipboardFormat.TEXT in data.formats:
            normalized = data.formats[ClipboardFormat.TEXT].replace(b'\r\n', b'\n')
            return ClipboardData(formats={ClipboardFormat.TEXT: normalized})

        if ClipboardFormat.BITMAP in data.formats:
            return ClipboardData(
                formats={ClipboardFormat.BITMAP: data.formats[ClipboardFormat.BITMAP]}
            )

        if ClipboardFormat.HTML in data.formats:
            return ClipboardData(formats={ClipboardFormat.HTML: data.formats[ClipboardFormat.HTML]})

        return ClipboardData()

    async def _run_paste(self, args: list[str]) -> bytes | None:
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                'wl-paste',
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=self.timeout)
        except TimeoutError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
            logger.opt(lazy=True).warning(
                '{log}', log=lambda: f'wl-paste timed out with args={args}'
            )
            return None
        except FileNotFoundError:
            logger.warning('wl-paste executable not found')
            return None
        except Exception as exc:
            logger.opt(lazy=True).warning('{log}', log=lambda err=exc: f'wl-paste failed: {err}')
            return None

        if proc.returncode != 0:
            return None
        return stdout

    async def read(self, clipboard_id: ClipboardID) -> ClipboardData | None:
        primary = self._primary_args(clipboard_id)
        raw_types = await self._run_paste([*primary, '--list-types'])
        if not raw_types:
            return None

        available_types = {
            line.strip()
            for line in raw_types.decode('utf-8', errors='ignore').splitlines()
            if line.strip()
        }
        if not available_types:
            return None

        if any(hint in available_types for hint in _SENSITIVE_MIME_HINTS):
            logger.opt(lazy=True).debug(
                '{log}', log=lambda: f'Skipping sensitive clipboard id={clipboard_id.name}'
            )
            return None

        formats: dict[ClipboardFormat, bytes] = {}
        remaining_budget = self.max_size

        # 1. Plain text
        text_mime = next((m for m in _TEXT_MIME_PRIORITY if m in available_types), None)
        if text_mime is not None:
            raw_text = await self._run_paste([*primary, '--no-newline', '--type', text_mime])
            if raw_text is not None:
                normalized = raw_text.replace(b'\r\n', b'\n')
                if len(normalized) <= remaining_budget:
                    formats[ClipboardFormat.TEXT] = normalized
                    remaining_budget -= len(normalized)

        # 2. HTML
        if 'text/html' in available_types and remaining_budget > 0:
            raw_html = await self._run_paste([*primary, '--no-newline', '--type', 'text/html'])
            if raw_html is not None and len(raw_html) <= remaining_budget:
                formats[ClipboardFormat.HTML] = raw_html
                remaining_budget -= len(raw_html)

        # 3. Bitmap (prefer native BMP -> DIB, fallback to PNG -> DIB for Wayland screenshots)
        bmp_mime = next((m for m in _BMP_MIME_PRIORITY if m in available_types), None)
        if bmp_mime is not None and remaining_budget > 0:
            raw_bmp = await self._run_paste([*primary, '--no-newline', '--type', bmp_mime])
            if raw_bmp is not None and len(raw_bmp) <= remaining_budget:
                try:
                    dib = bmp_to_dib(raw_bmp)
                    formats[ClipboardFormat.BITMAP] = dib
                    remaining_budget -= len(dib)
                except ValueError as exc:
                    logger.opt(lazy=True).debug(
                        '{log}', log=lambda err=exc: f'Ignoring invalid BMP clipboard data: {err}'
                    )
        elif 'image/png' in available_types and remaining_budget > 0:
            raw_png = await self._run_paste([*primary, '--no-newline', '--type', 'image/png'])
            if raw_png is not None and len(raw_png) <= remaining_budget:
                cached = self._last_written_png.get(clipboard_id)
                if cached is not None and hashlib.sha256(raw_png).digest() == cached[0]:
                    formats[ClipboardFormat.BITMAP] = cached[1]
                    remaining_budget -= len(cached[1])
                else:
                    try:
                        dib = png_to_dib(raw_png)
                        if len(dib) <= remaining_budget:
                            formats[ClipboardFormat.BITMAP] = dib
                            remaining_budget -= len(dib)
                    except ValueError as exc:
                        logger.opt(lazy=True).debug(
                            '{log}',
                            log=lambda err=exc: f'Ignoring invalid PNG clipboard data: {err}',
                        )

        if not formats:
            return None
        return ClipboardData(formats=formats)

    async def write(self, clipboard_id: ClipboardID, data: ClipboardData) -> bool:
        primary = self._primary_args(clipboard_id)
        selected = self.select_write_data(data)

        if selected.is_empty():
            cmd = ['wl-copy', *primary, '--clear']
            payload: bytes | None = None
        elif ClipboardFormat.TEXT in selected.formats:
            cmd = ['wl-copy', *primary, '--type', 'text/plain;charset=utf-8']
            payload = selected.formats[ClipboardFormat.TEXT]
        elif ClipboardFormat.BITMAP in selected.formats:
            dib_data = selected.formats[ClipboardFormat.BITMAP]
            try:
                payload = dib_to_png(dib_data)
                self._last_written_png[clipboard_id] = (
                    hashlib.sha256(payload).digest(),
                    dib_data,
                )
                cmd = ['wl-copy', *primary, '--type', 'image/png']
            except ValueError:
                self._last_written_png.pop(clipboard_id, None)
                try:
                    payload = dib_to_bmp(dib_data)
                    cmd = ['wl-copy', *primary, '--type', 'image/bmp']
                except ValueError as exc:
                    logger.opt(lazy=True).warning(
                        '{log}', log=lambda err=exc: f'Failed to convert DIB to PNG/BMP: {err}'
                    )
                    return False
        elif ClipboardFormat.HTML in selected.formats:
            cmd = ['wl-copy', *primary, '--type', 'text/html']
            payload = selected.formats[ClipboardFormat.HTML]
        else:
            return False

        proc: asyncio.subprocess.Process | None = None
        try:
            # IMPORTANT: stdout/stderr MUST be DEVNULL (not PIPE) because wl-copy forks
            # a background daemon that inherits open pipes and would hang communicate().
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE
                if payload is not None
                else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            if payload is not None and proc.stdin is not None:
                proc.stdin.write(payload)
                await proc.stdin.drain()
                proc.stdin.close()
                with contextlib.suppress(Exception):
                    await proc.stdin.wait_closed()

            await asyncio.wait_for(proc.wait(), timeout=self.timeout)
            return proc.returncode == 0
        except TimeoutError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
            logger.opt(lazy=True).warning(
                '{log}', log=lambda: f'wl-copy timed out for clipboard id={clipboard_id.name}'
            )
            return False
        except FileNotFoundError:
            logger.warning('wl-copy executable not found')
            return False
        except Exception as exc:
            logger.opt(lazy=True).warning('{log}', log=lambda err=exc: f'wl-copy failed: {err}')
            return False

    async def watch(
        self,
        clipboard_id: ClipboardID,
        on_change: Callable[[ClipboardID], Awaitable[None]],
    ) -> None:
        primary = self._primary_args(clipboard_id)
        cmd = [
            'wl-paste',
            *primary,
            '--watch',
            'sh',
            '-c',
            'printf "%s\\n" "${CLIPBOARD_STATE:-data}"',
        ]

        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._watch_procs[clipboard_id] = proc
            assert proc.stdout is not None

            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                state = line.decode('utf-8', errors='ignore').strip()
                if state in ('nil', 'clear', 'sensitive'):
                    continue
                try:
                    await on_change(clipboard_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.opt(lazy=True).warning(
                        '{log}',
                        log=lambda err=exc: f'Error handling clipboard watch event: {err}',
                    )

            rc = await proc.wait()
            if rc != 0:
                stderr_text = ''
                if proc.stderr is not None:
                    raw_err = await proc.stderr.read()
                    stderr_text = raw_err.decode('utf-8', errors='ignore').strip()
                logger.warning(
                    f'wl-paste --watch exited (code={rc}) for {clipboard_id.name}'
                    f'{": " + stderr_text if stderr_text else ""}; '
                    'falling back to sync-on-leave'
                )
        except asyncio.CancelledError:
            raise
        except FileNotFoundError:
            logger.warning('wl-paste executable not found; clipboard watching disabled')
        finally:
            self._watch_procs.pop(clipboard_id, None)
            if proc is not None and proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except TimeoutError:
                    proc.kill()
                    with contextlib.suppress(Exception):
                        await proc.wait()

    async def close(self) -> None:
        procs = list(self._watch_procs.values())
        self._watch_procs.clear()
        for proc in procs:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except TimeoutError:
                    proc.kill()
                    with contextlib.suppress(Exception):
                        await proc.wait()
