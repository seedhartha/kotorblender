# kotorblender IPC API Documentation

## Overview

The kotorblender IPC (Inter-Process Communication) server provides a standardized JSON-RPC 2.0 API for external KotOR editing tools to interact with Blender in real-time. This allows tools to leverage Blender's powerful 3D editing capabilities while maintaining their own UI and workflow.

## Architecture

- **Protocol**: JSON-RPC 2.0 over TCP sockets
- **Default Port**: 7531
- **Threading**: Server runs in background thread, commands execute on Blender's main thread
- **Event Model**: Bidirectional - clients can send commands and receive event notifications

## Connection

### Starting the Server

The IPC server can be started from within Blender:

```python
from io_scene_kotor.ipc import start_ipc_server

# Start on default port (7531)
server = start_ipc_server()

# Start on custom port with installation path
server = start_ipc_server(
    port=7531,
    installation_path="/path/to/kotor/installation"
)
```

### Client Connection

Clients connect via TCP socket to `localhost:7531` (or custom port). All messages are newline-delimited JSON.

## JSON-RPC 2.0 Format

### Requests

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "load_module",
  "params": {
    "lyt": {...},
    "git": {...},
    "module_root": "m01aa",
    "installation_path": "/path/to/kotor"
  }
}
```

### Responses

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": true
}
```

### Notifications (Events from Server)

```json
{
  "jsonrpc": "2.0",
  "method": "selection_changed",
  "params": {
    "selected": ["Instance_001", "Instance_002"],
    "selected_runtime_ids": [123, 456]
  }
}
```

## Commands

### Module Management

#### `load_module`

Load a KotOR module into Blender.

**Parameters:**
- `lyt` (dict): Layout data (rooms, door hooks, tracks, obstacles)
- `git` (dict): Game Instance Template data (creatures, placeables, doors, etc.)
- `walkmeshes` (list[dict]): Walkmesh data
- `module_root` (str): Module root name (e.g., "m01aa")
- `installation_path` (str): Path to KotOR installation

**Returns:** `true` if successful

#### `unload_module`

Clear the current module from Blender.

**Parameters:** None

**Returns:** `true` if successful

### Instance Management

#### `add_instance`

Add a new instance to the scene.

**Parameters:**
- `instance` (dict): Serialized instance data
  - `type` (str): Instance type (GITCreature, GITPlaceable, etc.)
  - `position` (dict): `{x, y, z}` position
  - `runtime_id` (int, optional): Client-provided identifier for tracking
  - Additional type-specific properties

**Returns:** Blender object name (str) if successful

#### `remove_instance`

Remove an instance from the scene.

**Parameters:**
- `name` (str): Blender object name

**Returns:** `true` if successful

#### `update_instance`

Update instance properties.

**Parameters:**
- `name` (str): Blender object name
- `properties` (dict): Properties to update (position, rotation, etc.)

**Returns:** `true` if successful

#### `select_instances`

Select instances in Blender.

**Parameters:**
- `names` (list[str]): List of Blender object names to select

**Returns:** `true` if successful

#### `get_selection`

Get currently selected instances.

**Parameters:** None

**Returns:** List of selected object names

### Room/Layout Management

#### `add_room`

Add a room to the layout.

**Parameters:**
- `model` (str): Room model name
- `position` (dict): `{x, y, z}` position

**Returns:** Blender object name

#### `remove_room`

Remove a room from the layout.

**Parameters:**
- `name` (str): Blender object name

**Returns:** `true` if successful

#### `update_room`

Update room properties.

**Parameters:**
- `name` (str): Blender object name
- `properties` (dict): Properties to update

**Returns:** `true` if successful

### Layout Elements

#### `add_door_hook`

Add a door hook to the layout.

**Parameters:**
- `door_hook` (dict):
  - `room` (str): Room model name
  - `door` (str): Door name
  - `position` (dict): `{x, y, z}` position
  - `orientation` (dict, optional): `{x, y, z, w}` quaternion

**Returns:** Blender object name

#### `add_track`

Add a track to the layout.

**Parameters:**
- `track` (dict):
  - `model` (str): Track model name
  - `position` (dict): `{x, y, z}` position

**Returns:** Blender object name

#### `add_obstacle`

Add an obstacle to the layout.

**Parameters:**
- `obstacle` (dict):
  - `model` (str): Obstacle model name
  - `position` (dict): `{x, y, z}` position

**Returns:** Blender object name

#### `update_door_hook`, `update_track`, `update_obstacle`

Update layout element properties.

**Parameters:**
- `name` (str): Blender object name
- `properties` (dict): Properties to update

**Returns:** `true` if successful

#### `remove_lyt_element`

Remove a layout element.

**Parameters:**
- `name` (str): Blender object name
- `element_type` (str): Type of element ("room", "door_hook", "track", "obstacle")

**Returns:** `true` if successful

### Visibility and Render Settings

#### `set_visibility`

Set visibility of an instance type.

**Parameters:**
- `instance_type` (str): Type name ("creature", "placeable", "door", etc.)
- `visible` (bool): Whether instances should be visible

**Returns:** `true` if successful

#### `set_render_settings`

Update render settings.

**Parameters:**
- `backface_culling` (bool, optional): Enable/disable backface culling
- `use_lightmap` (bool, optional): Enable/disable lightmap usage
- `show_cursor` (bool, optional): Show/hide 3D cursor

**Returns:** `true` if successful

#### `set_camera_view`

Set viewport camera position and orientation.

**Parameters:**
- `position` (dict): `{x, y, z}` camera position
- `yaw` (float, optional): Camera yaw angle (radians)
- `pitch` (float, optional): Camera pitch angle (radians)
- `distance` (float, optional): Camera distance (for orbit mode)

**Returns:** `true` if successful

### MDL Import/Export

#### `import_mdl`

Import an MDL file into Blender.

**Parameters:**
- `path` (str): Path to MDL file

**Returns:** Blender object name if successful

#### `export_mdl`

Export selected object as MDL.

**Parameters:**
- `path` (str): Output path for MDL file
- `object` (str, optional): Specific object name to export

**Returns:** `true` if successful

### Undo/Redo

#### `undo`

Trigger undo in Blender.

**Parameters:** None

**Returns:** `true` if successful

#### `redo`

Trigger redo in Blender.

**Parameters:** None

**Returns:** `true` if successful

#### `get_undo_stack`

Get undo stack information.

**Parameters:** None

**Returns:** Dict with undo stack state

### Data Synchronization

#### `save_changes`

Export modified data from Blender.

**Parameters:** None

**Returns:** Dict with `lyt` and `git` data containing all modified objects

## Events

The server sends event notifications to connected clients when scene changes occur.

### `selection_changed`

Fired when selection changes in Blender.

**Parameters:**
- `selected` (list[str]): List of selected object names
- `selected_runtime_ids` (list[int]): List of runtime IDs for selected objects

### `transform_changed`

Fired when an object's transform changes.

**Parameters:**
- `name` (str): Object name
- `runtime_id` (int, optional): Runtime ID if available
- `position` (dict): `{x, y, z}` new position
- `rotation` (dict): Contains `euler` and `quaternion` rotation data

### `instance_updated`

Fired when instance properties change.

**Parameters:**
- `name` (str): Object name
- `runtime_id` (int, optional): Runtime ID if available
- `properties` (dict): Changed properties

### `material_changed`

Fired when material/texture changes are detected.

**Parameters:**
- `object_name` (str): Blender object name
- `material_slot` (int): Material slot index
- `material` (dict): Material data
  - `name` (str): Material name
  - `diffuse_texture` (str, optional): Diffuse texture name
  - `lightmap_texture` (str, optional): Lightmap texture name
  - `diffuse_path` (str, optional): Path to diffuse texture file
  - `lightmap_path` (str, optional): Path to lightmap texture file
- `model_name` (str, optional): KotOR model name if applicable

### `instance_added`

Fired when an instance is added via Blender UI.

**Parameters:**
- `name` (str): Blender object name
- `instance` (dict): Instance data

### `instance_removed`

Fired when an instance is removed via Blender UI.

**Parameters:**
- `name` (str): Blender object name
- `runtime_id` (int, optional): Runtime ID if available

### `context_menu_requested`

Fired when user requests context menu from Blender.

**Parameters:**
- `selected` (list[str]): Selected object names
- `runtime_ids` (list[int]): Runtime IDs for selected objects

## Runtime IDs

Clients can provide optional `runtime_id` values when creating instances. These IDs are stored as custom properties (`kotor_runtime_id`) on Blender objects and are included in event notifications to help clients track objects across IPC operations.

## Error Handling

Errors are returned in JSON-RPC error format:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "error": {
    "code": -32000,
    "message": "Object not found"
  }
}
```

## Best Practices

1. **Connection Management**: Always handle connection failures gracefully. The server may restart or become unavailable.

2. **Event Handling**: Process events asynchronously to avoid blocking the main thread.

3. **Runtime IDs**: Use runtime IDs to maintain object mappings between your tool and Blender.

4. **Batch Operations**: When possible, batch multiple operations to reduce IPC overhead.

5. **Error Recovery**: Implement retry logic for transient failures.

## Example Client Implementation

```python
import socket
import json

class KotORIPCClient:
    def __init__(self, host="localhost", port=7531):
        self.host = host
        self.port = port
        self.socket = None
        self.request_id = 0
        
    def connect(self):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.connect((self.host, self.port))
        
    def send_command(self, method, params=None):
        self.request_id += 1
        request = {
            "jsonrpc": "2.0",
            "id": self.request_id,
            "method": method,
            "params": params or {}
        }
        data = json.dumps(request) + "\n"
        self.socket.sendall(data.encode("utf-8"))
        
        # Read response
        response_data = self.socket.recv(4096).decode("utf-8")
        response = json.loads(response_data)
        return response.get("result")
        
    def load_module(self, lyt_data, git_data, module_root, installation_path):
        return self.send_command("load_module", {
            "lyt": lyt_data,
            "git": git_data,
            "module_root": module_root,
            "installation_path": installation_path
        })
```

## License

This API is part of the kotorblender addon and follows the same license terms.


