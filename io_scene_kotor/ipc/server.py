"""TCP socket server for IPC with external KotOR editing tools.

This server runs in a background thread and handles JSON-RPC 2.0 requests
from external clients. Commands are executed on the main thread via Blender's
timer mechanism to ensure thread safety.

The IPC server provides a standardized API for:
- Loading and managing KotOR module data (LYT, GIT, walkmeshes)
- Manipulating instances, rooms, and layout elements
- Synchronizing scene state and changes
- Importing/exporting MDL files
- Real-time event notifications
"""

from __future__ import annotations

import json
import queue
import socket
import threading

from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    pass

# Try to import bpy - this module should only work inside Blender
try:
    import bpy
    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False
    if not TYPE_CHECKING:
        bpy = None
    else:
        import bpy

from logging import getLogger

logger = getLogger(__name__)


class IPCServer:
    """JSON-RPC 2.0 server for external KotOR editing tool communication.

    The server runs a TCP socket listener in a background thread and
    processes commands on the main thread using Blender's timer system.

    This server implements a generic IPC protocol that any KotOR editing tool
    can use to interact with Blender for real-time level editing.
    """

    DEFAULT_PORT: int = 7531
    BUFFER_SIZE: int = 65536

    def __init__(
        self,
        port: int = DEFAULT_PORT,
    ):
        """Initialize the IPC server.

        Args:
            port: TCP port to listen on
        """
        self._port: int = port
        self._socket: socket.socket | None = None
        self._client: socket.socket | None = None
        self._running = False
        self._thread: threading.Thread | None = None

        # Command queue for main thread execution
        self._command_queue: queue.Queue = queue.Queue()
        self._response_queue: queue.Queue = queue.Queue()

        # Installation path for resource lookup
        self._installation_path: str | None = None

        # Command handlers
        self._handlers: dict[str, Callable] = {}
        self._register_default_handlers()

    @property
    def is_running(self) -> bool:
        """Check if the server is running."""
        return self._running

    @property
    def port(self) -> int:
        """Get the server port."""
        return self._port

    @property
    def installation_path(self) -> str | None:
        """Get the KotOR installation path."""
        return self._installation_path

    @installation_path.setter
    def installation_path(self, value: str | None):
        """Set the KotOR installation path."""
        self._installation_path = value

    def register_handler(self, method: str, handler: Callable):
        """Register a command handler.

        Args:
            method: RPC method name
            handler: Handler function (params: dict) -> Any
        """
        self._handlers[method] = handler

    def start(self):
        """Start the IPC server."""
        if self._running:
            return

        self._running = True

        # Create server socket
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", self._port))
        self._socket.listen(1)
        self._socket.settimeout(1.0)  # Allow periodic shutdown checks

        # Start listener thread
        self._thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._thread.start()

        # Register Blender timer for main thread command processing
        if IN_BLENDER:
            bpy.app.timers.register(self._process_commands, first_interval=0.1)

        print(f"[kotorblender IPC] Server started on port {self._port}")

    def stop(self):
        """Stop the IPC server."""
        self._running = False

        # Close client connection
        if self._client:
            try:
                self._client.close()
            except OSError:
                logger.debug("Error closing client socket", exc_info=True)
            self._client = None

        # Close server socket
        if self._socket:
            try:
                self._socket.close()
            except OSError:
                logger.debug("Error closing server socket", exc_info=True)
            self._socket = None

        # Unregister timer
        if IN_BLENDER:
            try:
                bpy.app.timers.unregister(self._process_commands)
            except ValueError:
                logger.debug("Timer not registered", exc_info=True)

        print("[kotorblender IPC] Server stopped")

    def send_event(self, method: str, params: dict[str, Any] | None = None):
        """Send an event notification to connected clients.

        Args:
            method: Event method name
            params: Event parameters
        """
        if not self._client:
            return

        notification = {
            "jsonrpc": "2.0",
            "method": method,
        }
        if params:
            notification["params"] = params  # pyright: ignore[reportArgumentType]

        try:
            data = json.dumps(notification) + "\n"
            self._client.sendall(data.encode("utf-8"))
        except (socket.error, OSError) as e:
            logger.debug(f"[kotorblender IPC] Error sending event: {e}", exc_info=True)

    def _listen_loop(self):
        """Background thread for accepting connections and receiving data."""
        while self._running:
            # Accept new connection
            if self._client is None:
                try:
                    assert self._socket is not None, "Socket was not set before listen loop was started."
                    self._client, addr = self._socket.accept()
                    self._client.settimeout(1.0)
                    logger.debug(f"[kotorblender IPC] Client connected from {addr}", exc_info=True)
                except socket.timeout:
                    continue
                except (socket.error, OSError) as e:
                    if self._running:
                        logger.debug(f"[kotorblender IPC] Accept error: {e}", exc_info=True)
                    continue

            # Receive data from client
            buffer = ""
            while self._running and self._client:
                try:
                    data = self._client.recv(self.BUFFER_SIZE)
                    if not data:
                        logger.debug("[kotorblender IPC] Client disconnected", exc_info=True)
                        self._client.close()
                        self._client = None
                        break

                    buffer += data.decode("utf-8")

                    # Process complete messages
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        if line.strip():
                            self._handle_message(line)

                except socket.timeout:
                    continue
                except (socket.error, OSError) as e:
                    if self._running:
                        logger.debug(f"[kotorblender IPC] Receive error: {e}", exc_info=True)
                    if self._client:
                        self._client.close()
                        self._client = None
                    break

    def _handle_message(self, message: str):
        """Handle an incoming JSON-RPC message.

        This queues the command for execution on the main thread.
        """
        try:
            data = json.loads(message)
        except json.JSONDecodeError as e:
            logger.debug(f"[kotorblender IPC] Invalid JSON: {e}", exc_info=True)
            return

        request_id = data.get("id")
        method = data.get("method", "")
        params = data.get("params", {})

        if request_id is not None:
            # It's a request - queue for main thread execution
            self._command_queue.put((request_id, method, params))
        else:
            # It's a notification - also queue but no response needed
            self._command_queue.put((None, method, params))

    def _process_commands(self) -> float | None:
        """Process queued commands on the main thread.

        This is called by Blender's timer system.

        Returns:
            Timer interval for next call, or None to unregister
        """
        if not self._running:
            return None

        # Process up to 10 commands per tick
        for _ in range(10):
            try:
                request_id, method, params = self._command_queue.get_nowait()
            except queue.Empty:
                break

            response = self._execute_command(method, params)

            if request_id is not None:
                self._send_response(request_id, response)

        return 0.05  # 20 times per second

    def _execute_command(self, method: str, params: dict) -> dict[str, Any]:
        """Execute a command and return the result.

        Args:
            method: RPC method name
            params: Method parameters

        Returns:
            Result dict with either "result" or "error" key
        """
        handler = self._handlers.get(method)
        if handler is None:
            return {
                "error": {
                    "code": -32601,
                    "message": f"Method not found: {method}",
                }
            }

        try:
            result = handler(params)
            return {"result": result}
        except Exception as e:
            logger.debug(f"[kotorblender IPC] Error executing command: {e}", exc_info=True)
            return {
                "error": {
                    "code": -32603,
                    "message": str(e),
                }
            }

    def _send_response(self, request_id: int, response: dict):
        """Send a response to the client."""
        if not self._client:
            return

        rpc_response = {
            "jsonrpc": "2.0",
            "id": request_id,
        }
        rpc_response.update(response)

        try:
            data = json.dumps(rpc_response) + "\n"
            self._client.sendall(data.encode("utf-8"))
        except (socket.error, OSError) as e:
            logger.debug(f"[kotorblender IPC] Error sending response: {e}", exc_info=True)

    def _register_default_handlers(self):
        """Register default command handlers."""
        self._handlers["ping"] = self._handle_ping
        self._handlers["get_version"] = self._handle_get_version
        self._handlers["set_installation_path"] = self._handle_set_installation_path

    def _handle_ping(self, params: dict) -> str:
        """Handle ping command."""
        return "pong"

    def _handle_get_version(self, params: dict) -> dict:
        """Handle get_version command."""
        if IN_BLENDER:
            # Get kotorblender version from bl_info
            try:
                from io_scene_kotor import bl_info  # type: ignore[import-not-found]
                version = bl_info.get("version", (0, 0, 0))
                return {
                    "kotorblender": f"{version[0]}.{version[1]}.{version[2]}",
                    "blender": ".".join(str(v) for v in bpy.app.version),
                }
            except ImportError:
                pass

        return {"kotorblender": "unknown", "blender": "unknown"}

    def _handle_set_installation_path(self, params: dict) -> bool:
        """Handle set_installation_path command."""
        self._installation_path = params.get("path")
        return True


# Global server instance
_server: IPCServer | None = None


def get_server() -> IPCServer | None:
    """Get the global server instance."""
    return _server


def is_server_running() -> bool:
    """Check if the IPC server is running."""
    return _server is not None and _server.is_running


def start_ipc_server(
    port: int = IPCServer.DEFAULT_PORT,
    installation_path: str | None = None,
) -> IPCServer:
    """Start the global IPC server.

    Args:
        port: TCP port to listen on
        installation_path: Optional KotOR installation path

    Returns:
        The server instance
    """
    global _server

    if _server is not None and _server.is_running:
        return _server

    _server = IPCServer(port)

    if installation_path:
        _server.installation_path = installation_path

    # Import and register handlers
    from io_scene_kotor.ipc.handlers import register_handlers  # type: ignore[import-not-found, note]
    register_handlers(_server)

    _server.start()
    try:
        from io_scene_kotor.ipc.sync import start_scene_monitor  # type: ignore[import-not-found, note]

        start_scene_monitor(_server)
    except Exception as exc:  # noqa: BLE001
        print(f"[kotorblender IPC] Failed to start scene monitor: {exc}")
    return _server


def stop_ipc_server():
    """Stop the global IPC server."""
    global _server

    if _server is not None:
        try:
            from io_scene_kotor.ipc.sync import stop_scene_monitor

            stop_scene_monitor()
        except Exception as exc:  # noqa: BLE001
            print(f"[kotorblender IPC] Failed to stop scene monitor: {exc}")
        _server.stop()
        _server = None

