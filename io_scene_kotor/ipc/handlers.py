"""Command handlers for IPC server.

This module implements the handlers for all JSON-RPC commands
from external KotOR editing tools.

The handlers provide a standardized API for manipulating KotOR module data
within Blender, including instances, rooms, layout elements, and materials.
"""

from __future__ import annotations

import math
import mathutils

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from bpy.types import Collection, Object

    from io_scene_kotor.ipc.server import IPCServer  # type: ignore[import-not-found, note]

# Try to import bpy
try:
    import bpy

    from bpy import context as bpy_context, data as bpy_data

    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False
    if TYPE_CHECKING:
        import bpy

        from bpy import context as bpy_context, data as bpy_data

from logging import getLogger

logger = getLogger(__name__)


if TYPE_CHECKING:
    from typing import Any


def register_handlers(server: IPCServer):
    """Register all command handlers with the server.

    Args:
        server: IPCServer instance
    """
    # Module commands
    server.register_handler("load_module", _handle_load_module)
    server.register_handler("unload_module", _handle_unload_module)

    # Instance commands
    server.register_handler("add_instance", _handle_add_instance)
    server.register_handler("remove_instance", _handle_remove_instance)
    server.register_handler("update_instance", _handle_update_instance)
    server.register_handler("select_instances", _handle_select_instances)
    server.register_handler("get_selection", _handle_get_selection)

    # Room/LYT commands
    server.register_handler("add_room", _handle_add_room)
    server.register_handler("remove_room", _handle_remove_room)
    server.register_handler("update_room", _handle_update_room)

    # Sync commands
    server.register_handler("save_changes", _handle_save_changes)

    # Advanced commands
    server.register_handler("import_mdl", _handle_import_mdl)
    server.register_handler("export_mdl", _handle_export_mdl)

    # Visibility and Render Settings
    server.register_handler("set_visibility", _handle_set_visibility)
    server.register_handler("set_render_settings", _handle_set_render_settings)
    server.register_handler("set_camera_view", _handle_set_camera_view)

    # Layout element commands
    server.register_handler("add_door_hook", _handle_add_door_hook)
    server.register_handler("add_track", _handle_add_track)
    server.register_handler("add_obstacle", _handle_add_obstacle)
    server.register_handler("update_door_hook", _handle_update_door_hook)
    server.register_handler("update_track", _handle_update_track)
    server.register_handler("update_obstacle", _handle_update_obstacle)
    server.register_handler("remove_lyt_element", _handle_remove_lyt_element)

    # Undo/Redo commands
    server.register_handler("undo", _handle_undo)
    server.register_handler("redo", _handle_redo)
    server.register_handler("get_undo_stack", _handle_get_undo_stack)


# =============================================================================
# Module Loading
# =============================================================================


def load_module_from_serialized_data(
    lyt_data: dict,
    git_data: dict,
    installation_path: str,
    module_root: str,
) -> bool:
    """Populate the Blender scene from serialized LYT/GIT data."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    bpy.ops.object.select_all(action="SELECT")  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]
    bpy.ops.object.delete()  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]

    module_collection = _get_or_create_collection(f"Module: {module_root}")
    rooms_collection = _get_or_create_collection("Rooms", parent=module_collection)
    instances_collection = _get_or_create_collection("Instances", parent=module_collection)

    for room_data in lyt_data.get("rooms", []):
        _load_room(room_data, installation_path, rooms_collection)

    for instance_type in [
        "creatures",
        "doors",
        "placeables",
        "waypoints",
        "triggers",
        "encounters",
        "sounds",
        "stores",
        "cameras",
    ]:
        for instance_data in git_data.get(instance_type, []):
            assert instances_collection is not None, "instances collection is somehow None"
            obj_name = _load_instance(instance_data, installation_path, instances_collection)
            _notify_instance_added(obj_name, instance_data)

    bpy_context.scene["kotor_module_root"] = module_root  # pyright: ignore[reportOptionalSubscript, reportOptionalMemberAccess]
    bpy_context.scene["kotor_installation_path"] = installation_path  # pyright: ignore[reportOptionalSubscript, reportOptionalMemberAccess]
    return True


def _handle_load_module(params: dict[str, Any]) -> bool:
    """Load a module into Blender via IPC command."""
    lyt_data: dict[str, Any] = params.get("lyt", {})
    git_data: dict[str, Any] = params.get("git", {})
    installation_path: str = params.get("installation_path", "")
    module_root: str = params.get("module_root", "")
    return load_module_from_serialized_data(lyt_data, git_data, installation_path, module_root)


def _handle_unload_module(params: dict[str, Any]) -> bool:
    """Unload the current module."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete()

    # Clean up custom properties
    if "kotor_module_root" in bpy_context.scene:  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]
        del bpy_context.scene["kotor_module_root"]  # pyright: ignore[reportOptionalMemberAccess, reportOptionalSubscript]
    if "kotor_installation_path" in bpy_context.scene:  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]
        del bpy_context.scene["kotor_installation_path"]  # pyright: ignore[reportOptionalMemberAccess, reportOptionalSubscript]

    return True


def _load_room(room_data: dict, installation_path: str, collection) -> str | None:
    """Load a room model into Blender.

    Returns the Blender object name if successful.
    """
    model_name: str = room_data.get("model", "")
    position: dict[str, float] = room_data.get("position", {"x": 0, "y": 0, "z": 0})

    if not model_name:
        return None

    # Try to import MDL using kotorblender
    try:
        from io_scene_kotor.io import mdl as mdl_io

        # Find MDL file in installation
        mdl_path = _find_model_file(model_name, installation_path)
        if mdl_path and mdl_path.exists():
            # Import the model
            mdl_io.load_mdl(operator=None, options=None, filepath=str(mdl_path))

            # Position the model
            if model_name in bpy_data.objects:
                obj: Object = bpy_data.objects[model_name]
                obj.location = (position["x"], position["y"], position["z"])

                # Move to collection
                for coll in obj.users_collection:
                    coll.objects.unlink(obj)
                collection.objects.link(obj)

                # Mark as room
                obj["kotor_type"] = "room"
                obj["kotor_model"] = model_name

                return obj.name
    except Exception as e:
        print(f"[kotorblender IPC] Error loading room {model_name}: {e}")

    # Create placeholder if model not found
    return _create_placeholder(
        name=f"Room_{model_name}",
        position=(position["x"], position["y"], position["z"]),
        obj_type="room",
        collection=collection,
        extra_props={"kotor_model": model_name},
    )


def _load_instance(
    instance_data: dict[str, Any],
    installation_path: str,
    collection: Collection,
) -> str | None:
    """Load a GIT instance into Blender.

    Returns the Blender object name if successful.
    """
    instance_type: str = instance_data.get("type", "")
    position: dict[str, float] = instance_data.get("position", {"x": 0, "y": 0, "z": 0})
    resref: str = instance_data.get("resref", "")
    runtime_id: Any = instance_data.get("runtime_id")

    # Determine object name
    obj_name: str = f"{instance_type}_{resref}" if resref else instance_type

    # Try to load actual model for creatures, placeables, doors
    if instance_type in ("GITCreature", "GITPlaceable", "GITDoor") and resref:
        model_name: str | None = _get_instance_model(instance_type, resref, installation_path)
        if model_name:
            try:
                from io_scene_kotor.io import mdl as mdl_io

                mdl_path = _find_model_file(model_name, installation_path)
                if mdl_path and mdl_path.exists():
                    mdl_io.load_mdl(operator=None, options=None, filepath=str(mdl_path))

                    if model_name in bpy_data.objects:
                        obj: Object = bpy_data.objects[model_name]
                        obj.name = obj_name  # Rename to instance name
                        obj.location = (position["x"], position["y"], position["z"])

                        # Set rotation
                        bearing: float = instance_data.get("bearing", 0.0)
                        obj.rotation_euler = (0, 0, bearing)

                        # Move to collection
                        for coll in obj.users_collection:
                            coll.objects.unlink(obj)
                        collection.objects.link(obj)

                        # Store instance data
                        obj["kotor_type"] = instance_type
                        obj["kotor_resref"] = resref
                        _store_instance_properties(obj, instance_data)
                        _tag_runtime_id(obj.name, runtime_id)

                        return obj.name
            except Exception as e:
                print(f"[kotorblender IPC] Error loading instance {obj_name}: {e}")

    # Create appropriate representation based on type
    if instance_type in ("GITTrigger", "GITEncounter"):
        created: str | None = _create_geometry_object(obj_name, instance_data, collection)
        _tag_runtime_id(created, runtime_id)
        return created
    else:
        created = _create_placeholder(
            name=obj_name,
            position=(position["x"], position["y"], position["z"]),
            obj_type=instance_type,
            collection=collection,
            extra_props=instance_data,
        )
        _tag_runtime_id(created, runtime_id)
        return created


def _tag_runtime_id(obj_name: str | None, runtime_id: Any) -> None:
    """Attach a client-provided runtime ID to a Blender object for IPC callbacks.

    The runtime ID is an optional identifier provided by the client to track
    objects across IPC operations. It is stored as a custom property on the
    Blender object.
    """
    if obj_name is None or runtime_id is None or not IN_BLENDER:
        return
    try:
        obj: Object = bpy_data.objects[obj_name]
        obj["kotor_runtime_id"] = int(runtime_id)
    except (KeyError, ValueError, TypeError):
        logger.debug("Error tagging runtime ID", exc_info=True)


def _notify_instance_added(obj_name: str | None, instance_data: dict[str, Any]) -> None:
    """Emit an instance_added event so external tools can build name/runtime mappings."""
    if obj_name is None:
        return
    try:
        from io_scene_kotor.ipc.server import get_server
    except ImportError:
        logger.debug("IPC server not available", exc_info=True)
        return
    server: IPCServer | None = get_server()
    if server is None:
        logger.debug("IPC server not available", exc_info=True)
        return
    payload: dict[str, Any] = {
        "name": obj_name,
        "instance": instance_data,
    }
    if "runtime_id" in instance_data:
        payload["runtime_id"] = instance_data["runtime_id"]
    server.send_event("instance_added", payload)


# =============================================================================
# Instance Management
# =============================================================================


def _handle_add_instance(params: dict[str, Any]) -> str | None:
    """Add a GIT instance to the scene."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    instance_data: dict[str, Any] = params.get("instance", {})
    if not instance_data:
        return None

    # Get installation path from scene
    installation_path: str = bpy_context.scene.get("kotor_installation_path", "")  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]

    # Get or create instances collection
    instances_collection: Collection | None = _get_or_create_collection("Instances")
    if instances_collection is None:
        return None

    return _load_instance(instance_data, installation_path, instances_collection)


def _handle_remove_instance(params: dict[str, Any]) -> bool:
    """Remove a GIT instance from the scene."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obj_name: str = params.get("name", "")
    if not obj_name or obj_name not in bpy_data.objects:
        return False

    obj: Object = bpy_data.objects[obj_name]
    bpy_data.objects.remove(obj, do_unlink=True)
    return True


def _handle_update_instance(params: dict[str, Any]) -> bool:
    """Update instance properties."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obj_name: str = params.get("name", "")
    properties: dict[str, Any] = params.get("properties", {})

    if not obj_name or obj_name not in bpy_data.objects:
        return False

    obj: Object = bpy_data.objects[obj_name]

    # Update position
    if "position" in properties:
        pos: dict[str, float] = properties["position"]
        obj.location = (pos.get("x", obj.location.x), pos.get("y", obj.location.y), pos.get("z", obj.location.z))

    # Update rotation
    if "bearing" in properties:
        obj.rotation_euler = (0, 0, properties["bearing"])

    if "orientation" in properties:
        ori: dict[str, float] = properties["orientation"]
        obj.rotation_quaternion = mathutils.Quaternion((ori.get("w", 1), ori.get("x", 0), ori.get("y", 0), ori.get("z", 0)))

    # Update custom properties
    for key, value in properties.items():
        if key not in ("position", "bearing", "orientation"):
            obj[f"kotor_{key}"] = value

    return True


def _handle_select_instances(params: dict[str, Any]) -> bool:
    """Select instances in Blender."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    names: list[str] = params.get("names", [])

    # Deselect all
    bpy.ops.object.select_all(action="DESELECT")  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]

    # Select specified objects
    for name in names:
        if name in bpy_data.objects:
            bpy_data.objects[name].select_set(True)

    # Set active object
    if names and names[0] in bpy_data.objects and bpy_context.view_layer is not None:
        bpy_context.view_layer.objects.active = bpy_data.objects[names[0]]

    return True


def _handle_get_selection(params: dict[str, Any]) -> list[str]:
    """Get currently selected objects."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    return [obj.name for obj in bpy_context.selected_objects]


# =============================================================================
# Room/LYT Management
# =============================================================================


def _handle_add_room(params: dict[str, Any]) -> str | None:
    """Add a room to the layout."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    room_data: dict[str, Any] = params.get("room", {})
    installation_path: str = bpy_context.scene.get("kotor_installation_path", "") if bpy_context.scene is not None else ""
    rooms_collection: Collection | None = _get_or_create_collection("Rooms")
    if rooms_collection is None:
        return None

    return _load_room(room_data, installation_path, rooms_collection)


def _handle_remove_room(params: dict[str, Any]) -> bool:
    """Remove a room from the layout."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obj_name: str = params.get("name", "")
    if not obj_name or obj_name not in bpy_data.objects:
        return False

    obj: Object = bpy_data.objects[obj_name]
    bpy_data.objects.remove(obj, do_unlink=True)
    return True


def _handle_update_room(params: dict[str, Any]) -> bool:
    """Update room properties."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obj_name: str = params.get("name", "")
    properties: dict[str, Any] = params.get("properties", {})

    if not obj_name or obj_name not in bpy_data.objects:
        return False

    obj: Object = bpy_data.objects[obj_name]

    if "position" in properties:
        pos: dict[str, float] = properties["position"]
        obj.location = (pos.get("x", obj.location.x), pos.get("y", obj.location.y), pos.get("z", obj.location.z))

    return True


# =============================================================================
# Sync/Export
# =============================================================================


def _handle_save_changes(params: dict[str, Any]) -> dict[str, Any]:
    """Export modified data from Blender."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    lyt_data: dict[str, Any] = {"rooms": [], "doorhooks": [], "tracks": [], "obstacles": []}
    git_data: dict[str, Any] = {
        "creatures": [],
        "doors": [],
        "placeables": [],
        "waypoints": [],
        "triggers": [],
        "encounters": [],
        "sounds": [],
        "stores": [],
        "cameras": [],
    }

    for obj in bpy_data.objects:
        kotor_type = obj.get("kotor_type", "")

        if kotor_type == "room":
            lyt_data["rooms"].append(
                {
                    "model": obj.get("kotor_model", obj.name),
                    "position": {
                        "x": obj.location.x,
                        "y": obj.location.y,
                        "z": obj.location.z,
                    },
                }
            )

        elif kotor_type.startswith("GIT"):
            instance_data: dict[str, Any] | None = _extract_instance_data(obj)
            if instance_data:
                type_key: str = kotor_type.replace("GIT", "").lower() + "s"
                if type_key in git_data:
                    git_data[type_key].append(instance_data)

    return {"lyt": lyt_data, "git": git_data}


def _extract_instance_data(obj: Object) -> dict[str, Any] | None:
    """Extract instance data from a Blender object."""
    kotor_type: str = obj.get("kotor_type", "")
    if not kotor_type.startswith("GIT"):
        return None

    data: dict[str, Any] = {
        "type": kotor_type,
        "position": {
            "x": obj.location.x,
            "y": obj.location.y,
            "z": obj.location.z,
        },
    }

    # Extract type-specific properties
    if kotor_type == "GITCamera":
        data["camera_id"] = obj.get("kotor_camera_id", 0)
        data["orientation"] = {
            "x": obj.rotation_quaternion.x,
            "y": obj.rotation_quaternion.y,
            "z": obj.rotation_quaternion.z,
            "w": obj.rotation_quaternion.w,
        }
        data["fov"] = float(obj.get("kotor_fov", 55.0))
    else:
        # Most instances have resref and bearing
        data["resref"] = obj.get("kotor_resref", "")
        data["bearing"] = obj.rotation_euler.z

        # Extract geometry for triggers/encounters
        if kotor_type in ("GITTrigger", "GITEncounter"):
            data["geometry"] = _extract_geometry(obj)

    return data


def _extract_geometry(obj: Object) -> list[dict[str, float]]:
    """Extract geometry vertices from a mesh object."""
    geometry: list[dict[str, float]] = []

    if obj.type == "MESH" and obj.data:
        mesh = obj.data
        world_matrix = obj.matrix_world

        assert isinstance(mesh, bpy.types.Mesh), f"mesh was not a bpy.types.Mesh, instead was {mesh.__class__.__name__} ({repr(mesh)})"
        for vertex in mesh.vertices:
            world_co = world_matrix @ vertex.co
            geometry.append(
                {
                    "x": world_co.x,
                    "y": world_co.y,
                    "z": world_co.z,
                }
            )

    return geometry


# =============================================================================
# MDL Import/Export
# =============================================================================


def _handle_import_mdl(params: dict[str, Any]) -> str | None:
    """Import an MDL file."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    path = params.get("path", "")
    if not path or not Path(path).exists():
        return None

    try:
        from io_scene_kotor.io import mdl as mdl_io

        mdl_io.load_mdl(operator=None, filepath=path, options=None)

        # Return the name of the imported object
        model_name = Path(path).stem
        if model_name in bpy_data.objects:
            return model_name
    except Exception as e:
        print(f"[kotorblender IPC] Error importing MDL: {e}")

    return None


def _handle_export_mdl(params: dict) -> bool:
    """Export selected object as MDL."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    path = params.get("path", "")
    obj_name = params.get("object", "")

    if not path:
        return False

    try:
        from io_scene_kotor.io import mdl as mdl_io

        # Select the object if specified
        if obj_name and obj_name in bpy.data.objects:
            bpy.ops.object.select_all(action="DESELECT")
            bpy_data.objects[obj_name].select_set(True)
            if bpy_context.view_layer is not None:
                bpy_context.view_layer.objects.active = bpy_data.objects[obj_name]

        mdl_io.save_mdl(operator=None, filepath=path, options=None)

        return True
    except Exception as e:
        print(f"[kotorblender IPC] Error exporting MDL: {e}")

    return False


# =============================================================================
# Helper Functions
# =============================================================================


def _get_or_create_collection(name: str, parent=None):
    """Get or create a collection by name."""
    if not IN_BLENDER:
        return None

    if name in bpy.data.collections:
        return bpy.data.collections[name]

    collection = bpy.data.collections.new(name)

    if parent is not None:
        parent.children.link(collection)
    elif bpy_context.scene is not None:
        bpy_context.scene.collection.children.link(collection)

    return collection


def _find_model_file(model_name: str, installation_path: str) -> Path | None:
    """Find an MDL file in the installation."""
    if not installation_path:
        return None

    base = Path(installation_path)

    # Check common locations
    locations = [
        base / "models" / f"{model_name}.mdl",
        base / "Override" / f"{model_name}.mdl",
        base / "data" / "models.bif",  # Would need BIF extraction
    ]

    for loc in locations:
        if loc.exists():
            return loc

    return None


def _get_instance_model(instance_type: str, resref: str, installation_path: str) -> str | None:
    """Get the model name for an instance type and resref.

    This would ideally read the UTC/UTP/UTD file to get the appearance/model.
    For now, we return None and use placeholders.
    """
    # TODO: Read instance files to determine model
    return None


def _create_placeholder(
    name: str,
    position: tuple[float, float, float],
    obj_type: str,
    collection,
    extra_props: dict | None = None,
) -> str:
    """Create a placeholder object for instances without models."""
    if not IN_BLENDER:
        return name

    # Create empty with appropriate display type
    bpy.ops.object.empty_add(type="SPHERE", location=position)
    obj = bpy_context.active_object
    assert obj is not None
    obj.name = name
    obj.empty_display_size = _get_display_size_for_type(obj_type)

    # Set custom properties
    obj["kotor_type"] = obj_type
    if extra_props:
        for key, value in extra_props.items():
            if key not in ("type", "position"):
                obj[f"kotor_{key}"] = value

    # Move to collection
    for coll in obj.users_collection:
        coll.objects.unlink(obj)
    collection.objects.link(obj)

    return obj.name


def _get_display_size_for_type(obj_type: str) -> float:
    """Get appropriate display size for object type."""
    sizes = {
        "GITCreature": 0.5,
        "GITPlaceable": 0.3,
        "GITDoor": 0.4,
        "GITWaypoint": 0.2,
        "GITSound": 0.3,
        "GITStore": 0.4,
        "GITCamera": 0.5,
        "room": 1.0,
    }
    return sizes.get(obj_type, 0.3)


def _create_geometry_object(
    name: str,
    instance_data: dict,
    collection,
) -> str:
    """Create a mesh object from trigger/encounter geometry."""
    if not IN_BLENDER:
        return name

    geometry = instance_data.get("geometry", [])
    position = instance_data.get("position", {"x": 0, "y": 0, "z": 0})

    if not geometry:
        return _create_placeholder(name, (position["x"], position["y"], position["z"]), instance_data.get("type", ""), collection, instance_data)

    # Create mesh from geometry
    verts = [(g["x"], g["y"], g["z"]) for g in geometry]

    # Create faces (assuming convex polygon, create fan from first vertex)
    faces = []
    if len(verts) >= 3:
        for i in range(1, len(verts) - 1):
            faces.append((0, i, i + 1))

    mesh = bpy_data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()

    obj = bpy_data.objects.new(name, mesh)
    obj.location = (position["x"], position["y"], position["z"])

    # Set custom properties
    obj["kotor_type"] = instance_data.get("type", "")
    obj["kotor_resref"] = instance_data.get("resref", "")

    # Add to collection
    collection.objects.link(obj)

    return obj.name


def _store_instance_properties(obj, instance_data: dict[str, Any]):
    """Store instance properties as custom properties on the object."""
    for key, value in instance_data.items():
        if key not in ("type", "position", "geometry"):
            if isinstance(value, (str, int, float, bool)):
                obj[f"kotor_{key}"] = value
            elif isinstance(value, dict):
                # Store dicts as JSON string
                import json

                obj[f"kotor_{key}"] = json.dumps(value)


# =============================================================================
# Visibility and Render Settings
# =============================================================================


def _handle_set_visibility(params: dict[str, Any]) -> bool:
    """Set visibility of an instance type."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    instance_type = params.get("instance_type", "")
    visible = params.get("visible", True)

    # Map instance type names to kotor_type prefixes
    type_map = {
        "creature": "GITCreature",
        "placeable": "GITPlaceable",
        "door": "GITDoor",
        "trigger": "GITTrigger",
        "encounter": "GITEncounter",
        "waypoint": "GITWaypoint",
        "sound": "GITSound",
        "store": "GITStore",
        "camera": "GITCamera",
    }

    kotor_type = type_map.get(instance_type.lower())
    if not kotor_type:
        return False

    # Set visibility for all objects of this type
    for obj in bpy_data.objects:
        if obj.get("kotor_type") == kotor_type:
            obj.hide_viewport = not visible
            obj.hide_render = not visible

    return True


def _handle_set_render_settings(params: dict[str, Any]) -> bool:
    """Update render settings."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    # Store settings in scene custom properties
    scene = bpy_context.scene

    if "backface_culling" in params:
        scene["kotor_backface_culling"] = bool(params["backface_culling"])  # pyright: ignore[reportOptionalSubscript]
    if "use_lightmap" in params:
        scene["kotor_use_lightmap"] = bool(params["use_lightmap"])  # pyright: ignore[reportOptionalSubscript]
    if "show_cursor" in params:
        show_cursor = bool(params["show_cursor"])
        scene["kotor_show_cursor"] = show_cursor  # pyright: ignore[reportOptionalSubscript]
        _update_cursor_visibility(show_cursor)

    return True


def _update_cursor_visibility(show: bool):
    """Show or hide the cursor model in Blender."""
    if not IN_BLENDER:
        return

    cursor_obj_name = "KotOR_Cursor"
    cursor_obj = bpy_data.objects.get(cursor_obj_name)

    if show:
        if cursor_obj is None:
            # Import cursor model from predefined data
            try:
                # Try to import from PyKotorGL predefined models
                import importlib.util
                import sys

                # Find PyKotorGL path
                pykotor_gl_path = None
                for path in sys.path:
                    potential = Path(path) / "pykotor" / "gl" / "models" / "predefined_mdl.py"
                    if potential.exists():
                        pykotor_gl_path = potential
                        break

                if pykotor_gl_path:
                    spec = importlib.util.spec_from_file_location("predefined_mdl", pykotor_gl_path)
                    if spec and spec.loader:
                        predefined = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(predefined)

                        # Write cursor MDL/MDX to temp files

                        with tempfile.NamedTemporaryFile(mode="wb", suffix=".mdl", delete=False) as mdl_file:
                            mdl_file.write(predefined.CURSOR_MDL_DATA)
                            mdl_temp = mdl_file.name
                        with tempfile.NamedTemporaryFile(mode="wb", suffix=".mdx", delete=False) as mdx_file:
                            mdx_file.write(predefined.CURSOR_MDX_DATA)
                            mdx_temp = mdx_file.name

                        # Import using kotorblender
                        from io_scene_kotor.io import mdl as mdl_io

                        mdl_io.load_mdl(operator=None, options=None, filepath=mdl_temp)

                        # Find and rename the cursor object
                        for obj in bpy_data.objects:
                            if obj.name.startswith("Cursor") or "cursor" in obj.name.lower():
                                obj.name = cursor_obj_name
                                obj.location = bpy_context.scene.cursor.location  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]
                                obj["kotor_type"] = "cursor"
                                cursor_obj = obj
                                break

                        # Clean up temp files
                        try:
                            Path(mdl_temp).unlink()
                            Path(mdx_temp).unlink()
                        except Exception:
                            logger.debug("Error cleaning up temp files", exc_info=True)
            except Exception as e:
                logger.debug(f"[kotorblender IPC] Error loading cursor model: {e}", exc_info=True)
                # Fallback: create a simple cube as cursor
                bpy.ops.mesh.primitive_cube_add(size=0.5, location=bpy_context.scene.cursor.location)  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]
                cursor_obj = bpy_context.active_object
                assert cursor_obj is not None, "Cursor object is None"
                cursor_obj.name = cursor_obj_name
                cursor_obj["kotor_type"] = "cursor"  # pyright: ignore[reportOptionalSubscript]

        if cursor_obj:
            cursor_obj.hide_viewport = False
            cursor_obj.hide_render = False
            # Update cursor position to match Blender's 3D cursor
            cursor_obj.location = bpy_context.scene.cursor.location  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]
    else:
        if cursor_obj:
            cursor_obj.hide_viewport = True
            cursor_obj.hide_render = True


def _handle_set_camera_view(params: dict) -> bool:
    """Set viewport camera position and orientation."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    position = params.get("position", {})
    x = position.get("x", 0.0)
    y = position.get("y", 0.0)
    z = position.get("z", 0.0)

    # Get or create viewport camera
    if bpy_context.area and bpy_context.area.type == "VIEW_3D":
        # Set viewport camera location
        assert bpy_context.screen is not None, "Screen is None"
        assert bpy_context.screen.areas is not None, "Areas is None"
        for area in bpy_context.screen.areas:
            assert area is not None, "Area is None"
            if area.type == "VIEW_3D":
                for space in area.spaces:
                    if space.type == "VIEW_3D":
                        # Set camera location
                        space.region_3d.view_location = (x, y, z)

                        # Set rotation if provided
                        if "yaw" in params or "pitch" in params:
                            yaw = params.get("yaw", 0.0)
                            pitch = params.get("pitch", math.pi / 2)
                            # Convert to Blender's view rotation
                            quat = mathutils.Euler((pitch, 0, yaw), "XYZ").to_quaternion()
                            space.region_3d.view_rotation = quat

                        # Set distance if provided
                        if "distance" in params:
                            space.region_3d.view_distance = params["distance"]

    return True


# =============================================================================
# Layout Element Commands
# =============================================================================


def _handle_add_door_hook(params: dict[str, Any]) -> str | None:
    """Add a door hook to the layout."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    door_hook_data: dict[str, Any] = params.get("door_hook", {})
    room: str = door_hook_data.get("room", "")
    door: str = door_hook_data.get("door", "")
    position: dict[str, float] = door_hook_data.get("position", {"x": 0, "y": 0, "z": 0})
    orientation: dict[str, float] = door_hook_data.get("orientation", {"x": 0, "y": 0, "z": 0, "w": 1})

    # Create empty object for door hook
    bpy.ops.object.empty_add(
        type="ARROWS",
        location=(position["x"], position["y"], position["z"]),
    )
    obj: Object | None = bpy_context.active_object
    if obj is None:
        return None
    obj.name = f"DoorHook_{door}"
    obj["kotor_type"] = "door_hook"
    obj["kotor_room"] = room
    obj["kotor_door"] = door

    # Set orientation
    obj.rotation_quaternion = (
        orientation["w"],
        orientation["x"],
        orientation["y"],
        orientation["z"],
    )

    # Add to appropriate collection
    collection = _get_or_create_collection("Door Hooks")
    if collection:
        collection.objects.link(obj)

    return obj.name


def _handle_add_track(params: dict) -> str | None:
    """Add a track to the layout."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    track_data: dict[str, Any] = params.get("track", {})
    model: str = track_data.get("model", "")
    position: dict[str, float] = track_data.get("position", {"x": 0, "y": 0, "z": 0})

    # Create empty object for track
    bpy.ops.object.empty_add(
        type="CUBE",
        location=(position["x"], position["y"], position["z"]),
    )
    obj: Object | None = bpy_context.active_object
    if obj is None:
        return None
    obj.name = f"Track_{model}"
    obj["kotor_type"] = "track"
    obj["kotor_model"] = model

    # Add to appropriate collection
    collection = _get_or_create_collection("Tracks")
    if collection:
        collection.objects.link(obj)

    return obj.name


def _handle_add_obstacle(params: dict[str, Any]) -> str | None:
    """Add an obstacle to the layout."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obstacle_data: dict[str, Any] = params.get("obstacle", {})
    model: str = obstacle_data.get("model", "")
    position: dict[str, float] = obstacle_data.get("position", {"x": 0, "y": 0, "z": 0})

    # Create empty object for obstacle
    bpy.ops.object.empty_add(
        type="SPHERE",
        location=(position["x"], position["y"], position["z"]),
    )
    obj: Object | None = bpy_context.active_object
    if obj is None:
        return None
    obj.name = f"Obstacle_{model}"
    obj["kotor_type"] = "obstacle"
    obj["kotor_model"] = model

    # Add to appropriate collection
    collection = _get_or_create_collection("Obstacles")
    if collection:
        collection.objects.link(obj)

    return obj.name


def _handle_update_door_hook(params: dict[str, Any]) -> bool:
    """Update door hook properties."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obj_name = params.get("name", "")
    properties = params.get("properties", {})

    if not obj_name or obj_name not in bpy_data.objects:
        return False

    obj: Object = bpy_data.objects[obj_name]

    if "room" in properties:
        obj["kotor_room"] = properties["room"]
    if "door" in properties:
        obj["kotor_door"] = properties["door"]
        obj.name = f"DoorHook_{properties['door']}"
    if "position" in properties:
        pos: dict[str, float] = properties["position"]
        obj.location = (
            pos.get("x", obj.location.x),
            pos.get("y", obj.location.y),
            pos.get("z", obj.location.z),
        )

    return True


def _handle_update_track(params: dict[str, Any]) -> bool:
    """Update track properties."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obj_name: str = params.get("name", "")
    properties: dict[str, Any] = params.get("properties", {})

    if not obj_name or obj_name not in bpy_data.objects:
        return False

    obj: Object = bpy_data.objects[obj_name]

    if "model" in properties:
        obj["kotor_model"] = properties["model"]
        obj.name = f"Track_{properties['model']}"
    if "position" in properties:
        pos: dict[str, float] = properties["position"]
        obj.location = (
            pos.get("x", obj.location.x),
            pos.get("y", obj.location.y),
            pos.get("z", obj.location.z),
        )

    return True


def _handle_update_obstacle(params: dict[str, Any]) -> bool:
    """Update obstacle properties."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obj_name: str = params.get("name", "")
    properties: dict[str, Any] = params.get("properties", {})

    if not obj_name or obj_name not in bpy_data.objects:
        return False

    obj: Object = bpy_data.objects[obj_name]

    if "model" in properties:
        obj["kotor_model"] = properties["model"]
        obj.name = f"Obstacle_{properties['model']}"
    if "position" in properties:
        pos = properties["position"]
        obj.location = (
            pos.get("x", obj.location.x),
            pos.get("y", obj.location.y),
            pos.get("z", obj.location.z),
        )

    return True


def _handle_remove_lyt_element(params: dict[str, Any]) -> bool:
    """Remove a LYT element from the scene."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    obj_name: str = params.get("name", "")
    if not obj_name or obj_name not in bpy_data.objects:
        return False

    obj: Object = bpy_data.objects[obj_name]
    bpy_data.objects.remove(obj, do_unlink=True)
    return True


# =============================================================================
# Undo/Redo
# =============================================================================


def _handle_undo(params: dict[str, Any]) -> bool:
    """Handle undo command."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    # Use Blender's undo system
    try:
        bpy.ops.ed.undo()  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]
        return True
    except RuntimeError:
        return False


def _handle_redo(params: dict[str, Any]) -> bool:
    """Handle redo command."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    try:
        bpy.ops.ed.redo()  # pyright: ignore[reportOptionalMemberAccess, reportOperatorIssue]
        return True
    except RuntimeError:
        return False


def _handle_get_undo_stack(params: dict[str, Any]) -> dict[str, bool]:
    """Get info about undo/redo availability."""
    if not IN_BLENDER:
        raise RuntimeError("Not running in Blender")

    # Blender doesn't expose undo history directly, but we can report availability
    return {
        "can_undo": True,  # Blender always allows undo if there's history
        "can_redo": True,
    }
