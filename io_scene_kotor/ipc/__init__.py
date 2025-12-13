"""IPC server module for kotorblender.

This module provides real-time communication between external KotOR editing tools
and Blender for integrated level editing.

The IPC server implements a JSON-RPC 2.0 protocol over TCP sockets, allowing
external tools to:
- Load and manipulate KotOR module data (LYT, GIT, walkmeshes)
- Synchronize scene state in real-time
- Import/export MDL files
- Receive event notifications for scene changes

Usage:
    from io_scene_kotor.ipc import start_ipc_server, stop_ipc_server, is_server_running

    # Start server on default port
    start_ipc_server()

    # Start server on custom port with installation path
    start_ipc_server(port=7531, installation_path="/path/to/kotor")

    # Stop server
    stop_ipc_server()

See docs/IPC_API.md for the complete API documentation.
"""

from __future__ import annotations

from io_scene_kotor.ipc.server import (  # type: ignore[import-not-found, note]
    IPCServer,
    get_server,
    is_server_running,
    start_ipc_server,
    stop_ipc_server,
)

__all__ = [
    "IPCServer",
    "get_server",
    "is_server_running",
    "start_ipc_server",
    "stop_ipc_server",
]

