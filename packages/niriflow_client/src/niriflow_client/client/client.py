"""
Main client module

Implements the main logic of the Niriflow client, including network connection,
message processing loop, and command-line argument parsing.
"""

import asyncio
import contextlib
import inspect
import socket
from collections.abc import Sequence
from typing import TYPE_CHECKING

from loguru import logger
from niriflow_protocol import (
    HelloBackMsg,
    HelloMsg,
    MsgID,
    NiriflowParser,
)

from .. import config
from ..utils import setup_ssl_context, validate_cert
from .protocols import ClientProtocol, ClientState, DispatcherProtocol

if TYPE_CHECKING:
    from .dispatcher import MessageDispatcher


class NiriflowClient(ClientProtocol):
    """Deskflow client class

    Responsible for connecting to the server, receiving messages,
    and injecting input events into the system.
    """

    def __init__(
        self,
        cfg: config.Config,
        *,
        parser: NiriflowParser,
        dispatcher: 'MessageDispatcher',
    ):
        """Initialize the client"""
        self.cfg = cfg

        self.state: ClientState = ClientState.DISCONNECTED
        self.listen_task = None
        self.running = False
        self.should_reconnect = True
        self.protocol_version: tuple[int, int] = (1, 6)
        self._keep_alive_timeout_override: float | None = None
        self._screen_watch_task: asyncio.Task | None = None
        self._devices_closed = False

        self.reader = None
        self.writer = None
        self._send_lock = asyncio.Lock()

        self.parser: NiriflowParser = parser
        self.dispatcher: DispatcherProtocol = dispatcher

    async def _connect(self) -> None:
        """Connect to Deskflow server and perform handshake"""
        self.state = ClientState.CONNECTING
        logger.info(f'Connecting to {self.cfg.server}:{self.cfg.port}...')
        # 1. Establish async connection
        context = setup_ssl_context(self.cfg)
        self.reader, self.writer = await asyncio.open_connection(
            self.cfg.server, self.cfg.port, ssl=context
        )
        sock = self.writer.get_extra_info('socket')
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        await validate_cert(self.writer, self.cfg)
        # 2. Wait for server Hello (async read)
        logger.debug('Waiting for server Hello message...')
        data = await asyncio.wait_for(self.reader.read(1024), timeout=10.0)
        self.parser.feed(data)
        msg: HelloMsg | None = self.parser.next_handshake_msg(MsgID.Hello)
        assert msg, 'Did not receive server Hello message'
        logger.debug(f'Server protocol: {msg.protocol_name} {msg.major}.{msg.minor}')
        self.protocol_version = (msg.major, msg.minor)

        # 3. Send HelloBack (async write)
        logger.debug(f'Sending HelloBack, client name: {self.cfg.client_name}')
        back_msg: HelloBackMsg = HelloBackMsg(
            msg.protocol_name, msg.major, msg.minor, self.cfg.client_name
        )
        self.writer.write(back_msg.pack_for_socket())
        await self.writer.drain()  # Ensure data is actually sent

        self.state = ClientState.CONNECTED
        logger.success(
            f'Connected to Server {msg.protocol_name} {msg.major}.{msg.minor} successfully'
        )

    @property
    def effective_keep_alive_timeout(self) -> float | None:
        val = (
            self._keep_alive_timeout_override
            if self._keep_alive_timeout_override is not None
            else self.cfg.keep_alive_timeout
        )
        return val if val > 0 else None

    def set_keep_alive_timeout(self, timeout: float | None) -> None:
        """Update runtime keep-alive read timeout (e.g. from DSOP HBRT or CROP)."""
        self._keep_alive_timeout_override = timeout

    async def run_once(self) -> bool:
        """Run a single connection lifecycle.

        Returns True if the handshake succeeded before disconnection, False otherwise.
        """
        connected = False
        self.parser.clear()
        try:
            await self._connect()
            connected = True
            self.running = True
            await self.dispatcher.handler.start_clipboard(self)
            watch_screen = getattr(self.dispatcher.handler.ctx, 'watch_screen_changes', None)
            if inspect.iscoroutinefunction(watch_screen):
                self._screen_watch_task = asyncio.create_task(
                    watch_screen(
                        lambda origin, size: self.dispatcher.handler.handle_screen_changed(
                            origin, size, self
                        )
                    ),
                    name='niri-screen-watch',
                )

            assert self.reader, 'Reader not initialized'
            while self.running:
                timeout = self.effective_keep_alive_timeout
                if timeout is not None:
                    data = await asyncio.wait_for(self.reader.read(4096), timeout=timeout)
                else:
                    data = await self.reader.read(4096)
                if not data:
                    logger.warning('Server closed connection (EOF)')
                    break
                self.parser.feed(data)
                while True:
                    msg = self.parser.next_msg()
                    if msg is None:
                        break
                    await self.dispatcher.enqueue(msg, self)
        except TimeoutError:
            if connected:
                logger.warning(
                    f'Keep-alive timeout: no message received for '
                    f'{self.effective_keep_alive_timeout}s, disconnecting...'
                )
            else:
                logger.warning(
                    f'Connection/handshake to {self.cfg.server}:{self.cfg.port} timed out'
                )
        except (ConnectionError, OSError) as e:
            logger.warning(f'Connection lost: {e}')
        except asyncio.CancelledError:
            logger.info('Client task cancelled')
            raise
        except Exception as e:
            logger.error(f'Error processing message: {e}')
            raise
        finally:
            await self.close()

        return connected

    async def run(self) -> None:
        """Run the main event loop with optional exponential-backoff auto-reconnect."""
        delay = max(0.1, self.cfg.reconnect_interval)
        max_delay = max(delay, self.cfg.reconnect_max_interval)

        while self.should_reconnect:
            connected = await self.run_once()
            if not self.cfg.auto_reconnect or not self.should_reconnect:
                break

            if connected:
                delay = max(0.1, self.cfg.reconnect_interval)

            logger.info(f'Reconnecting to {self.cfg.server}:{self.cfg.port} in {delay:.1f}s...')
            await asyncio.sleep(delay)
            delay = min(delay * 2, max_delay)

    async def send_message(self, data: bytes):
        """Callback method for handlers to send messages back"""
        async with self._send_lock:
            if self.writer:
                self.writer.write(data)
                await self.writer.drain()

    async def send_messages(self, payloads: Sequence[bytes]) -> None:
        """Atomically send a sequence of protocol packets without interleaving"""
        async with self._send_lock:
            if self.writer:
                for data in payloads:
                    self.writer.write(data)
                await self.writer.drain()

    async def close(self):
        """Release per-connection network/clipboard state while keeping virtual devices open."""
        # 1. Stop flags
        self.running = False
        self.state = ClientState.DISCONNECTED

        await self.dispatcher.handler.stop_clipboard()

        if self._screen_watch_task is not None:
            self._screen_watch_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._screen_watch_task
            self._screen_watch_task = None

        # 2. Disconnect network stream first, stop "production"
        if self.writer:
            try:
                self.writer.close()
                await self.writer.wait_closed()
            except Exception as e:
                logger.error(f'Error closing network stream: {e}')
            self.writer = None
            self.reader = None

        self.parser.clear()
        self._keep_alive_timeout_override = None

        if not self._devices_closed:
            self.dispatcher.handler.keyboard.release_all_key()
            self.dispatcher.handler.mouse.release_all_button()
            self.dispatcher.handler.keyboard.syn()
            self.dispatcher.handler.mouse.syn()
            self.dispatcher.handler._logically_held.clear()
            self.dispatcher.handler._button_to_ecode.clear()
            self.dispatcher.handler._synthetic_shift_buttons.clear()
            self.dispatcher.handler._awaiting_info_ack = False

        logger.info('Connection resources released')

    async def shutdown(self):
        """Final shutdown: stop reconnecting, close network, and destroy virtual input devices."""
        await self.stop()
        await self.close()
        if not self._devices_closed:
            self._devices_closed = True
            self.dispatcher.handler.mouse.close()
            self.dispatcher.handler.keyboard.close()
            logger.info('Virtual input devices closed')

    async def stop(self):
        """Gracefully stop the client and disable auto-reconnect"""
        logger.info('Stopping client...')
        self.should_reconnect = False
        self.running = False

        # Key: closing writer causes reader.read to immediately return from blocking with b''
        if self.writer:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except ConnectionError:
                pass

        # If you want to kill the task immediately without waiting for read to return:
        if self.listen_task and not self.listen_task.done():
            self.listen_task.cancel()
