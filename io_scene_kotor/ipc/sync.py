"""Real-time synchronization between Blender and external KotOR editing tools.

This module monitors Blender scene changes and sends events to connected clients
via the IPC server. It tracks:
- Selection changes
- Transform changes (position, rotation)
- Property updates
- Material/texture changes
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from io_scene_kotor.ipc.server import IPCServer

# Try to import bpy
try:
    import bpy
    from bpy.app.handlers import persistent
    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False


class SceneMonitor:
    """Monitor Blender scene changes and notify connected clients."""

    def __init__(self, server: IPCServer):
        self._server = server
        self._last_selection: set[str] = set()
        self._last_transforms: dict[str, tuple] = {}
        self._last_properties: dict[str, dict[str, Any]] = {}
        self._last_materials: dict[str, dict[str, Any]] = {}
        self._last_textures: dict[str, Any] = {}
        self._enabled = False

    def start(self):
        """Start monitoring scene changes."""
        if not IN_BLENDER or self._enabled:
            return

        self._enabled = True

        # Register depsgraph handler for transform changes
        bpy.app.handlers.depsgraph_update_post.append(self._on_depsgraph_update)

        # Register timer for selection polling (no direct selection callback in Blender)
        bpy.app.timers.register(self._check_selection, first_interval=0.2)

        # Register timer for material/texture changes
        bpy.app.timers.register(self._check_materials, first_interval=0.5)

        # Register handler for cursor location changes
        if IN_BLENDER:
            bpy.app.handlers.frame_change_post.append(self._on_frame_change)

        print("[kotorblender IPC] Scene monitor started")

    def stop(self):
        """Stop monitoring scene changes."""
        if not IN_BLENDER or not self._enabled:
            return

        self._enabled = False

        # Unregister handlers
        if self._on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
            bpy.app.handlers.depsgraph_update_post.remove(self._on_depsgraph_update)

        try:
            bpy.app.timers.unregister(self._check_selection)
        except ValueError:
            # Timer may already be unregistered (e.g., Blender shutting down)
            pass

        try:
            bpy.app.timers.unregister(self._check_materials)
        except ValueError:
            # Timer may already be unregistered (e.g., Blender shutting down)
            pass

        if IN_BLENDER:
            if self._on_frame_change in bpy.app.handlers.frame_change_post:
                bpy.app.handlers.frame_change_post.remove(self._on_frame_change)

        print("[kotorblender IPC] Scene monitor stopped")

    def _on_depsgraph_update(self, scene, depsgraph):
        """Handle depsgraph update (object changes)."""
        if not self._enabled:
            return

        # Check for transform/property changes on KotOR objects
        for update in depsgraph.updates:
            if isinstance(update.id, bpy.types.Object):
                obj = update.id
                if "kotor_type" not in obj:
                    continue

                current_transform = self._snapshot_transform(obj)
                last_transform = self._last_transforms.get(obj.name)
                if last_transform != current_transform:
                    self._last_transforms[obj.name] = current_transform
                    self._send_transform_changed(obj)

                current_props = self._snapshot_properties(obj)
                if current_props:
                    last_props = self._last_properties.get(obj.name, {})
                    changed: dict[str, Any] = {}
                    for key, value in current_props.items():
                        if last_props.get(key) != value:
                            changed[key] = value
                    if changed:
                        self._last_properties[obj.name] = current_props
                        self._send_instance_updated(obj, changed)

    def _check_selection(self) -> float | None:
        """Check for selection changes (called by timer)."""
        if not self._enabled:
            return None

        current_selection = {
            obj.name for obj in bpy.context.selected_objects if "kotor_type" in obj
        }

        if current_selection != self._last_selection:
            self._last_selection = current_selection
            self._send_selection_changed()

        return 0.2  # Check every 200ms

    def _check_materials(self) -> float | None:
        """Check for material/texture changes (called by timer)."""
        if not self._enabled:
            return None

        # Check all objects with materials
        for obj in bpy.data.objects:
            if not obj.data or not hasattr(obj.data, "materials"):
                continue

            # Check if this is a KotOR model (has kotor_model property or is a room/instance)
            is_kotor_model = (
                "kotor_model" in obj
                or "kotor_type" in obj
                or obj.name.startswith("Room_")
            )

            if not is_kotor_model:
                continue

            # Check material changes
            for slot_idx, slot in enumerate(obj.material_slots):
                if not slot.material:
                    continue

                mat_key = f"{obj.name}:{slot_idx}:{slot.material.name}"
                current_mat = self._snapshot_material(slot.material)
                last_mat = self._last_materials.get(mat_key)

                if last_mat != current_mat:
                    self._last_materials[mat_key] = current_mat
                    self._send_material_changed(obj, slot.material, slot_idx, current_mat)

        return 0.5  # Check every 500ms

    def _on_frame_change(self, scene, depsgraph):
        """Update cursor position when frame changes."""
        if not self._enabled:
            return

        cursor_obj = bpy.data.objects.get("KotOR_Cursor")
        if cursor_obj and not cursor_obj.hide_viewport:
            # Update cursor position to match Blender's 3D cursor
            cursor_obj.location = scene.cursor.location

    def _send_selection_changed(self):
        """Send selection_changed event to connected clients."""
        selected_names: list[str] = []
        selected_runtime_ids: list[int] = []
        for obj in bpy.context.selected_objects:
            if "kotor_type" not in obj:
                continue
            selected_names.append(obj.name)
            runtime_id = obj.get("kotor_runtime_id")
            if runtime_id is not None:
                try:
                    selected_runtime_ids.append(int(runtime_id))
                except (TypeError, ValueError):
                    # Ignore objects with malformed runtime ids; selection list still valid
                    pass

        self._server.send_event(
            "selection_changed",
            {
                "selected": selected_names,
                "selected_runtime_ids": selected_runtime_ids,
            },
        )

    def _send_transform_changed(self, obj):
        """Send transform_changed event to connected clients."""
        payload = {
            "name": obj.name,
            "position": {
                "x": obj.location.x,
                "y": obj.location.y,
                "z": obj.location.z,
            },
            "rotation": {
                "euler": {
                    "x": obj.rotation_euler.x,
                    "y": obj.rotation_euler.y,
                    "z": obj.rotation_euler.z,
                },
                "quaternion": {
                    "x": obj.rotation_quaternion.x,
                    "y": obj.rotation_quaternion.y,
                    "z": obj.rotation_quaternion.z,
                    "w": obj.rotation_quaternion.w,
                },
            },
        }
        runtime_id = obj.get("holoruntime_id")
        if runtime_id is not None:
            try:
                payload["runtime_id"] = int(runtime_id)
            except (TypeError, ValueError):
                # Ignore invalid runtime id so transform event still emits
                pass
        self._server.send_event("transform_changed", payload)

    def _send_instance_updated(self, obj, changed_props: dict[str, Any]):
        payload: dict[str, Any] = {
            "name": obj.name,
            "properties": changed_props,
        }
        runtime_id = obj.get("holoruntime_id")
        if runtime_id is not None:
            try:
                payload["runtime_id"] = int(runtime_id)
            except (TypeError, ValueError):
                # Ignore invalid runtime id so instance update still emits
                pass
        self._server.send_event("instance_updated", payload)

    def _snapshot_transform(self, obj) -> tuple:
        return (
            tuple(round(v, 6) for v in obj.location),
            tuple(round(v, 6) for v in obj.rotation_euler),
            tuple(round(v, 6) for v in obj.rotation_quaternion),
        )

    def _snapshot_properties(self, obj) -> dict[str, Any]:
        if "kotor_type" not in obj:
            return {}
        props: dict[str, Any] = {}
        for key in ["resref", "tag", "palette_id", "appearance", "tweak_color"]:
            blender_key = f"kotor_{key}"
            if blender_key in obj:
                props[key] = obj[blender_key]
        props["visible"] = not obj.hide_viewport
        props["scale"] = tuple(round(value, 6) for value in obj.scale)
        return props

    def _snapshot_material(self, material) -> dict[str, Any]:
        """Snapshot material properties for change detection."""
        snapshot: dict[str, Any] = {
            "name": material.name,
        }

        if material.use_nodes:
            nodes = material.node_tree.nodes

            # Find texture nodes
            for node in nodes:
                if node.type == "TEX_IMAGE" and node.image:
                    node_name = node.name.lower()
                    if "diffuse" in node_name or "base" in node_name:
                        snapshot["diffuse_texture"] = node.image.name
                        if node.image.filepath:
                            snapshot["diffuse_path"] = node.image.filepath
                    elif "lightmap" in node_name or "light" in node_name:
                        snapshot["lightmap_texture"] = node.image.name
                        if node.image.filepath:
                            snapshot["lightmap_path"] = node.image.filepath

        return snapshot

    def _send_material_changed(
        self,
        obj,
        material,
        slot_idx: int,
        material_data: dict[str, Any],
    ):
        """Send material_changed event to connected clients."""
        payload: dict[str, Any] = {
            "object_name": obj.name,
            "material_slot": slot_idx,
            "material": material_data,
        }

        # If this is a KotOR model, include model info
        if "kotor_model" in obj:
            payload["model_name"] = obj["kotor_model"]
        elif obj.name.startswith("Room_"):
            payload["model_name"] = obj.name.replace("Room_", "")

        self._server.send_event("material_changed", payload)


# Global monitor instance
_monitor: SceneMonitor | None = None


def start_scene_monitor(server: IPCServer):
    """Start the global scene monitor."""
    global _monitor

    if _monitor is not None:
        _monitor.stop()

    _monitor = SceneMonitor(server)
    _monitor.start()


def stop_scene_monitor():
    """Stop the global scene monitor."""
    global _monitor

    if _monitor is not None:
        _monitor.stop()
        _monitor = None


# =============================================================================
# Blender Operators for User Actions
# =============================================================================

if IN_BLENDER:

    class KOTOR_OT_AddInstance(bpy.types.Operator):
        """Add a new KotOR instance at cursor location"""
        bl_idname = "kotor.add_instance"
        bl_label = "Add KotOR Instance"
        bl_options = {"REGISTER", "UNDO"}

        instance_type: bpy.props.EnumProperty(
            name="Type",
            items=[
                ("GITCreature", "Creature", "Add a creature"),
                ("GITPlaceable", "Placeable", "Add a placeable"),
                ("GITDoor", "Door", "Add a door"),
                ("GITWaypoint", "Waypoint", "Add a waypoint"),
                ("GITTrigger", "Trigger", "Add a trigger"),
                ("GITEncounter", "Encounter", "Add an encounter"),
                ("GITSound", "Sound", "Add a sound"),
                ("GITStore", "Store", "Add a store"),
                ("GITCamera", "Camera", "Add a camera"),
            ],
            default="GITPlaceable",
        )

        resref: bpy.props.StringProperty(
            name="ResRef",
            description="Resource reference for the instance",
            default="",
        )

        def execute(self, context):
            # Create placeholder
            bpy.ops.object.empty_add(type="SPHERE", location=context.scene.cursor.location)
            obj = context.active_object
            obj.name = f"{self.instance_type}_{self.resref}" if self.resref else self.instance_type
            obj["kotor_type"] = self.instance_type
            obj["kotor_resref"] = self.resref

            # Move to instances collection
            instances_coll = None
            for coll in bpy.data.collections:
                if coll.name == "Instances":
                    instances_coll = coll
                    break

            if instances_coll:
                for coll in obj.users_collection:
                    coll.objects.unlink(obj)
                instances_coll.objects.link(obj)

            # Send event to external tools
            from io_scene_kotor.ipc.server import get_server
            server = get_server()
            if server:
                server.send_event("instance_added", {
                    "instance": {
                        "type": self.instance_type,
                        "resref": self.resref,
                        "position": {
                            "x": obj.location.x,
                            "y": obj.location.y,
                            "z": obj.location.z,
                        },
                    },
                    "name": obj.name,
                })

            return {"FINISHED"}

        def invoke(self, context, event):
            return context.window_manager.invoke_props_dialog(self)


    class KOTOR_OT_DeleteInstance(bpy.types.Operator):
        """Delete selected KotOR instances"""
        bl_idname = "kotor.delete_instance"
        bl_label = "Delete KotOR Instance"
        bl_options = {"REGISTER", "UNDO"}

        def execute(self, context):
            from io_scene_kotor.ipc.server import get_server
            server = get_server()

            for obj in list(context.selected_objects):
                if "kotor_type" in obj:
                    obj_name = obj.name

                    # Delete object
                    bpy.data.objects.remove(obj, do_unlink=True)

                    # Send event to external tools
                    if server:
                        runtime_id = obj.get("kotor_runtime_id")
                        server.send_event("instance_removed", {
                            "name": obj_name,
                            "runtime_id": int(runtime_id) if runtime_id is not None else None,
                        })

            return {"FINISHED"}


    # Menu for adding instances
    class KOTOR_MT_AddInstanceMenu(bpy.types.Menu):
        bl_idname = "KOTOR_MT_add_instance_menu"
        bl_label = "KotOR Instance"

        def draw(self, context):
            layout = self.layout

            for item in [
                ("GITCreature", "Creature"),
                ("GITPlaceable", "Placeable"),
                ("GITDoor", "Door"),
                ("GITWaypoint", "Waypoint"),
                ("GITTrigger", "Trigger"),
                ("GITEncounter", "Encounter"),
                ("GITSound", "Sound"),
                ("GITStore", "Store"),
                ("GITCamera", "Camera"),
            ]:
                op = layout.operator(
                    KOTOR_OT_AddInstance.bl_idname,
                    text=item[1],
                )
                op.instance_type = item[0]


    class KOTOR_OT_RequestClientContextMenu(bpy.types.Operator):
        """Send a context menu request to connected IPC client"""

        bl_idname = "kotor.request_client_context_menu"
        bl_label = "IPC Client Context Menu"

        def execute(self, context):
            selection = [obj.name for obj in context.selected_objects if "kotor_type" in obj]
            if not selection:
                self.report({"WARNING"}, "Select at least one KotOR object first")
                return {"CANCELLED"}

            from io_scene_kotor.ipc.server import get_server

            server = get_server()
            if server is None:
                self.report({"WARNING"}, "IPC server is not active")
                return {"CANCELLED"}
            runtime_ids: list[int] = []
            for name in selection:
                obj = bpy.data.objects.get(name)
                if obj is None:
                    continue
                runtime_id = obj.get("kotor_runtime_id")
                if runtime_id is not None:
                    try:
                        runtime_ids.append(int(runtime_id))
                    except (TypeError, ValueError):
                        # Surface invalid runtime ids to the user but continue building payload
                        self.report({"WARNING"}, f"Object '{name}' has invalid kotor_runtime_id: {runtime_id!r}")

            server.send_event(
                "context_menu_requested",
                {"selected": selection, "runtime_ids": runtime_ids},
            )
            return {"FINISHED"}


    class KOTOR_OT_ImportClientSession(bpy.types.Operator):
        """Load a serialized IPC client session (fallback JSON)."""

        bl_idname = "kotor.import_client_session"
        bl_label = "IPC Client Session (.json)"
        bl_options = {"REGISTER", "UNDO"}

        filepath: bpy.props.StringProperty(subtype="FILE_PATH")
        filter_glob: bpy.props.StringProperty(default="*.json", options={"HIDDEN"})

        def execute(self, context):
            path = Path(self.filepath)
            if not path.is_file():
                self.report({"ERROR"}, f"File not found: {path}")
                return {"CANCELLED"}

            try:
                with path.open("r", encoding="utf-8") as handle:
                    payload = json.load(handle)
            except Exception as exc:  # noqa: BLE001
                self.report({"ERROR"}, f"Failed to read session file: {exc}")
                return {"CANCELLED"}

            lyt_data = payload.get("lyt", {})
            git_data = payload.get("git", {})
            installation_path = payload.get("installation_path", "")
            module_root = payload.get("module_root", path.stem)

            try:
                from io_scene_kotor.ipc.handlers import load_module_from_serialized_data

                load_module_from_serialized_data(lyt_data, git_data, installation_path, module_root)
            except Exception as exc:  # noqa: BLE001
                self.report({"ERROR"}, f"Failed to load session: {exc}")
                return {"CANCELLED"}

            self.report({"INFO"}, f"Imported IPC client session '{module_root}'")
            return {"FINISHED"}

        def invoke(self, context, event):
            if not self.filepath:
                temp_path = Path(Path.home(), "kotor_ipc_session.json")
                self.filepath = str(temp_path)
            context.window_manager.fileselect_add(self)
            return {"RUNNING_MODAL"}


    def kotor_add_menu_func(self, context):
        self.layout.menu(KOTOR_MT_AddInstanceMenu.bl_idname)


    def kotor_context_menu_func(self, context):
        has_selection = any("kotor_type" in obj for obj in context.selected_objects)
        if not has_selection:
            return
        layout = self.layout
        layout.separator()
        layout.operator(
            KOTOR_OT_RequestClientContextMenu.bl_idname,
            icon="LINKED",
        )


    def kotor_fileselect_menu(self, context):
        self.layout.operator(
            KOTOR_OT_ImportClientSession.bl_idname,
            text="IPC Client Session (.json)",
            icon="FILE_SCRIPT",
        )


    # Registration
    _classes = [
        KOTOR_OT_AddInstance,
        KOTOR_OT_DeleteInstance,
        KOTOR_MT_AddInstanceMenu,
        KOTOR_OT_RequestClientContextMenu,
        KOTOR_OT_ImportClientSession,
    ]


    def register_sync_operators():
        """Register sync-related operators and menus."""
        for cls in _classes:
            bpy.utils.register_class(cls)

        bpy.types.VIEW3D_MT_add.append(kotor_add_menu_func)
        bpy.types.VIEW3D_MT_object_context_menu.append(kotor_context_menu_func)
        bpy.types.TOPBAR_MT_file_import.append(kotor_fileselect_menu)


    def unregister_sync_operators():
        """Unregister sync-related operators and menus."""
        bpy.types.TOPBAR_MT_file_import.remove(kotor_fileselect_menu)
        bpy.types.VIEW3D_MT_object_context_menu.remove(kotor_context_menu_func)
        bpy.types.VIEW3D_MT_add.remove(kotor_add_menu_func)

        for cls in reversed(_classes):
            bpy.utils.unregister_class(cls)

