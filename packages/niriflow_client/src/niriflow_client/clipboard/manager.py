"""Bidirectional Synergy/Deskflow clipboard synchronization manager."""

import asyncio
import contextlib
import struct
from typing import TYPE_CHECKING

from loguru import logger
from niriflow_protocol import (
    DEFAULT_CLIPBOARD_CHUNK_SIZE,
    DEFAULT_MAX_CLIPBOARD_SIZE,
    CClipboardMsg,
    ClipboardChunkAssembler,
    ClipboardID,
    DClipboardMsg,
    chunk_clipboard_data,
    hash_clipboard_data,
    marshall_clipboard,
    unmarshall_clipboard,
)

from .base import BaseClipboardBackend

if TYPE_CHECKING:
    from ..client.protocols import ClientProtocol


def _pack_legacy_dclp(clipboard_id: int, sequence: int, payload: bytes) -> bytes:
    """Pack legacy Protocol v1.0-v1.5 DCLP packet ('DCLP%1i%4i%s') with 4-byte length prefix."""
    body = b'DCLP' + struct.pack('>BII', clipboard_id, sequence, len(payload)) + payload
    return struct.pack('>I', len(body)) + body


class ClipboardManager:
    """Coordinates protocol messages (CCLP/DCLP/CINN/COUT) with a local clipboard backend."""

    def __init__(
        self,
        backend: BaseClipboardBackend,
        *,
        sync_primary: bool = False,
        max_size: int = DEFAULT_MAX_CLIPBOARD_SIZE,
        chunk_size: int = DEFAULT_CLIPBOARD_CHUNK_SIZE,
    ):
        self.backend = backend
        self.sync_primary = sync_primary
        self.base_max_size = max_size
        self.max_size = max_size
        self.chunk_size = chunk_size
        self.remote_enabled: bool = True

        self.assembler = ClipboardChunkAssembler(max_size=max_size)
        self.last_enter_seq: int = 0

        self._active: bool = False
        self._client: 'ClientProtocol | None' = None
        self._watch_tasks: list[asyncio.Task] = []
        self._op_lock = asyncio.Lock()

        # Echo suppression & change deduplication per clipboard ID
        self._last_remote_hashes: dict[ClipboardID, set[bytes]] = {}
        self._last_sent_hash: dict[ClipboardID, bytes] = {}
        self._grabbed_seq: dict[ClipboardID, int | None] = {}

    @property
    def tracked_ids(self) -> tuple[ClipboardID, ...]:
        if self.sync_primary:
            return (ClipboardID.CLIPBOARD, ClipboardID.SELECTION)
        return (ClipboardID.CLIPBOARD,)

    def _resolve_clipboard_id(self, raw_id: int) -> ClipboardID | None:
        try:
            cid = ClipboardID(raw_id)
        except ValueError:
            logger.opt(lazy=True).debug(
                '{log}', log=lambda: f'Ignoring unknown clipboard ID: {raw_id}'
            )
            return None

        if cid not in self.tracked_ids:
            logger.opt(lazy=True).trace(
                '{log}', log=lambda: f'Ignoring untracked clipboard ID: {cid.name}'
            )
            return None
        return cid

    async def start(self, client: 'ClientProtocol') -> None:
        """Start watching local clipboards for changes."""
        await self.stop()
        self._client = client
        self.assembler.reset()

        for cid in self.tracked_ids:
            task = asyncio.create_task(
                self.backend.watch(cid, self._on_local_change),
                name=f'clipboard-watch-{cid.name.lower()}',
            )
            self._watch_tasks.append(task)

        logger.info(
            f'Clipboard sharing started ({self.backend.__class__.__name__}, '
            f'primary_selection={self.sync_primary})'
        )

    async def stop(self) -> None:
        """Stop all watcher tasks and release backend resources."""
        tasks = list(self._watch_tasks)
        self._watch_tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

        await self.backend.close()
        self.assembler.reset()
        self._active = False
        self._client = None

    def set_remote_options(
        self,
        *,
        enabled: bool | None = None,
        max_size: int | None = None,
    ) -> None:
        """Apply DSOP clipboard options received from the server."""
        if enabled is not None:
            self.remote_enabled = enabled
        if max_size is not None and max_size > 0:
            effective = min(self.base_max_size, max_size)
            self.max_size = effective
            self.assembler.max_size = effective

    def reset_remote_options(self) -> None:
        """Reset DSOP clipboard overrides back to local config defaults (CROP)."""
        self.remote_enabled = True
        self.max_size = self.base_max_size
        self.assembler.max_size = self.base_max_size

    def on_enter(self, sequence_number: int) -> None:
        """Called on CINN (cursor enters client screen)."""
        self.last_enter_seq = sequence_number
        self._active = True
        self._grabbed_seq.clear()

    async def on_leave(self, client: 'ClientProtocol') -> None:
        """Called on COUT (cursor leaves client screen back to server).

        Reads any changed tracked local clipboards and sends CCLP (if needed) + DCLP data.
        """
        self._active = False
        if not self.remote_enabled:
            return
        async with self._op_lock:
            for cid in self.tracked_ids:
                await self._sync_local_to_remote(cid, client)

    async def on_remote_grab(self, msg: CClipboardMsg) -> None:
        """Called on CCLP from server (server grabbed clipboard ownership)."""
        if not self.remote_enabled:
            return
        cid = self._resolve_clipboard_id(msg.identifier)
        if cid is None:
            return

        async with self._op_lock:
            self._grabbed_seq.pop(cid, None)
            self.assembler.reset(int(cid))
            logger.opt(lazy=True).debug(
                '{log}',
                log=lambda: f'Remote grabbed clipboard {cid.name} (seq={msg.sequence})',
            )

    async def on_remote_data(self, msg: DClipboardMsg) -> None:
        """Called on DCLP from server (assemble chunks and apply to local clipboard)."""
        if not self.remote_enabled:
            return
        cid = self._resolve_clipboard_id(msg.identifier)
        if cid is None:
            return

        payload = self.assembler.feed(msg)
        if payload is None:
            return

        try:
            clip_data = unmarshall_clipboard(payload)
        except ValueError as exc:
            logger.warning(f'Failed to unmarshall clipboard {cid.name}: {exc}')
            return

        async with self._op_lock:
            written_preview = self.backend.select_write_data(clip_data)
            full_hash = hash_clipboard_data(clip_data)
            written_hash = hash_clipboard_data(written_preview)

            # Pre-register both full and written-subset hashes BEFORE writing so
            # event-driven watchers cannot echo our own write back to the server.
            self._last_remote_hashes[cid] = {full_hash, written_hash}
            self._last_sent_hash[cid] = written_hash
            self._grabbed_seq.pop(cid, None)

            ok = await self.backend.write(cid, clip_data)
            if ok:
                logger.opt(lazy=True).debug(
                    '{log}',
                    log=lambda: (
                        f'Updated local clipboard {cid.name} '
                        f'(formats={[f.name for f in clip_data.formats]}, {len(payload)} bytes)'
                    ),
                )
            else:
                logger.warning(f'Failed to write local clipboard {cid.name}')

    async def _on_local_change(self, cid: ClipboardID) -> None:
        """Callback fired by backend.watch() when local clipboard content changes."""
        if not self.remote_enabled:
            return
        async with self._op_lock:
            if not self._active or self._client is None:
                return

            clip_data = await self.backend.read(cid)
            if clip_data is None or clip_data.is_empty():
                return

            local_hash = hash_clipboard_data(clip_data)
            if local_hash in self._last_remote_hashes.get(cid, set()):
                logger.opt(lazy=True).trace(
                    '{log}', log=lambda: f'Suppressed clipboard echo for {cid.name}'
                )
                return

            if local_hash == self._last_sent_hash.get(cid):
                return

            if self._grabbed_seq.get(cid) != self.last_enter_seq:
                grab_packet = CClipboardMsg(int(cid), self.last_enter_seq).pack_for_socket()
                await self._send_packets(self._client, [grab_packet])
                self._grabbed_seq[cid] = self.last_enter_seq
                logger.opt(lazy=True).debug(
                    '{log}',
                    log=lambda: (
                        f'Sent CCLP for local clipboard {cid.name} (seq={self.last_enter_seq})'
                    ),
                )

    async def _sync_local_to_remote(self, cid: ClipboardID, client: 'ClientProtocol') -> None:
        clip_data = await self.backend.read(cid)
        if clip_data is None or clip_data.is_empty():
            return

        local_hash = hash_clipboard_data(clip_data)
        if local_hash in self._last_remote_hashes.get(cid, set()):
            return
        if local_hash == self._last_sent_hash.get(cid):
            return

        payload = marshall_clipboard(clip_data)
        if len(payload) > self.max_size:
            logger.warning(
                f'Skipping local clipboard {cid.name}: '
                f'{len(payload)} bytes exceeds max_size {self.max_size}'
            )
            return

        packets: list[bytes] = []
        seq = self.last_enter_seq
        if self._grabbed_seq.get(cid) != seq:
            packets.append(CClipboardMsg(int(cid), seq).pack_for_socket())
            self._grabbed_seq[cid] = seq

        protocol_version = getattr(client, 'protocol_version', (1, 6))
        if protocol_version < (1, 6):
            packets.append(_pack_legacy_dclp(int(cid), seq, payload))
        else:
            chunks = chunk_clipboard_data(
                int(cid),
                seq,
                payload,
                chunk_size=self.chunk_size,
            )
            packets.extend(chunk.pack_for_socket() for chunk in chunks)

        await self._send_packets(client, packets)
        self._last_sent_hash[cid] = local_hash
        self._last_remote_hashes.pop(cid, None)
        logger.opt(lazy=True).debug(
            '{log}',
            log=lambda: (
                f'Sent local clipboard {cid.name} to server '
                f'(seq={seq}, formats={[f.name for f in clip_data.formats]}, {len(payload)} bytes)'
            ),
        )

    @staticmethod
    async def _send_packets(client: 'ClientProtocol', packets: list[bytes]) -> None:
        send_batch = getattr(client, 'send_messages', None)
        if callable(send_batch):
            await send_batch(packets)
        else:
            for packet in packets:
                await client.send_message(packet)
