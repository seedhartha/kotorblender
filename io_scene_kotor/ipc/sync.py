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

from logging import getLogger
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bpy.types import OperatorProperties, TOPBAR_MT_file_import, VIEW3D_MT_add, VIEW3D_MT_object_context_menu

if TYPE_CHECKING:
    from bpy.stub_internal.rna_enums import OperatorReturnItems

    # Depsgraph lives directly under bpy.types (see .venv_3.13/Lib/site-packages/bpy/types/__init__.pyi).
    from bpy.types import (
        Context,
        Depsgraph,
        EnumProperty,
        Event,
        Image,
        Material,
        Menu,
        Nodes,
        Object,
        Operator,
        Scene,
        StringProperty,
    )

    from io_scene_kotor.ipc.server import IPCServer  # type: ignore[import-not-found, note]

# Try to import bpy
try:
    import bpy

    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False
    if TYPE_CHECKING:
        import bpy


logger = getLogger(__name__)


class SceneMonitor:
    """Monitor Blender scene changes and notify connected clients."""

    def __init__(self, server: IPCServer):
        self._server: IPCServer = server
        self._last_selection: set[str] = set()
        self._last_transforms: dict[str, tuple] = {}
        self._last_properties: dict[str, dict[str, Any]] = {}
        self._last_materials: dict[str, dict[str, Any]] = {}
        self._enabled: bool = False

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
        bpy.app.handlers.frame_change_post.append(self._on_frame_change)

        logger.debug("[kotorblender IPC] Scene monitor started", exc_info=True)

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
            logger.debug("Timer may already be unregistered (e.g., Blender shutting down)", exc_info=True)

        try:
            bpy.app.timers.unregister(self._check_materials)
        except ValueError:
            # Timer may already be unregistered (e.g., Blender shutting down)
            logger.debug("Timer may already be unregistered (e.g., Blender shutting down)", exc_info=True)

        if self._on_frame_change in bpy.app.handlers.frame_change_post:
            bpy.app.handlers.frame_change_post.remove(self._on_frame_change)

        logger.debug("[kotorblender IPC] Scene monitor stopped", exc_info=True)

    def _on_depsgraph_update(self, scene: Scene, depsgraph: Depsgraph) -> None:
        """Handle depsgraph update (object changes)."""
        if not self._enabled:
            return

        # Check for transform/property changes on KotOR objects
        for update in depsgraph.updates:
            if isinstance(update.id, Object):
                obj = update.id
                if "kotor_type" not in obj:
                    continue

                current_transform: tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]] = self._snapshot_transform(obj)
                last_transform: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float, float]] | None = self._last_transforms.get(obj.name)
                if last_transform != current_transform:
                    self._last_transforms[obj.name] = current_transform
                    self._send_transform_changed(obj)

                current_props: dict[str, Any] = self._snapshot_properties(obj)
                if current_props:
                    last_props: dict[str, Any] = self._last_properties.get(obj.name, {})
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

        current_selection: set[str] = {obj.name for obj in bpy.context.selected_objects if "kotor_type" in obj}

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
            is_kotor_model: bool = "kotor_model" in obj or "kotor_type" in obj or obj.name.startswith("Room_")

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

    def _on_frame_change(self, scene: Scene) -> None:
        """Update cursor position when frame changes."""
        if not self._enabled:
            return

        cursor_obj: Object | None = bpy.data.objects.get("KotOR_Cursor")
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
                    logger.debug("Error appending runtime ID to selection list", exc_info=True)

        self._server.send_event(
            "selection_changed",
            {
                "selected": selected_names,
                "selected_runtime_ids": selected_runtime_ids,
            },
        )

    def _send_transform_changed(self, obj: Object) -> None:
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
        runtime_id = obj.get("kotor_runtime_id")
        if runtime_id is not None:
            try:
                payload["runtime_id"] = int(runtime_id)
            except (TypeError, ValueError):
                # Ignore invalid runtime id so transform event still emits
                logger.debug("Error appending runtime ID to transform event", exc_info=True)
        self._server.send_event("transform_changed", payload)

    def _send_instance_updated(
        self,
        obj: Object,
        changed_props: dict[str, Any],
    ) -> None:
        payload: dict[str, Any] = {
            "name": obj.name,
            "properties": changed_props,
        }
        runtime_id: str | None = obj.get("kotor_runtime_id")
        if runtime_id is not None:
            try:
                payload["runtime_id"] = int(runtime_id)
            except (TypeError, ValueError):
                # Ignore invalid runtime id so instance update still emits
                logger.debug("Error appending runtime ID to instance update", exc_info=True)
        self._server.send_event("instance_updated", payload)

    def _snapshot_transform(
        self,
        obj: Object,
    ) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
        return (
            tuple(round(v, 6) for v in obj.location),
            tuple(round(v, 6) for v in obj.rotation_euler),
            tuple(round(v, 6) for v in obj.rotation_quaternion),
        )

    def _snapshot_properties(self, obj: Object) -> dict[str, Any]:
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

    def _snapshot_material(self, material: Material) -> dict[str, Any]:
        """Snapshot material properties for change detection."""
        snapshot: dict[str, Any] = {
            "name": material.name,
        }

        if material.use_nodes:
            assert material.node_tree is not None, "Material node tree is None"
            nodes: Nodes = material.node_tree.nodes
            # Find texture nodes
            for node_key, node in nodes.items():
                node_image: Image | None = getattr(node, "image", None)
                if node.bl_idname == "ShaderNodeTexImage" and node_image is not None:
                    node_name_lower: str = node_key.lower()
                    if "diffuse" in node_name_lower or "base" in node_name_lower:
                        snapshot["diffuse_texture"] = node_image.name
                        if node_image.filepath:
                            snapshot["diffuse_path"] = node_image.filepath
                    elif "lightmap" in node_name_lower or "light" in node_name_lower:
                        snapshot["lightmap_texture"] = node_image.name
                        if node_image.filepath:
                            snapshot["lightmap_path"] = node_image.filepath

        return snapshot

    def _send_material_changed(
        self,
        obj: Object,
        material: Material,
        slot_idx: int,
        material_data: dict[str, Any],
    ) -> None:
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

    class KOTOR_OT_AddInstance(Operator):
        """Add a new KotOR instance at cursor location"""

        bl_idname = "kotor.add_instance"
        bl_label = "Add KotOR Instance"
        bl_options = {"REGISTER", "UNDO"}

        instance_type: EnumProperty = EnumProperty(
            name="Type",  # pyright: ignore[reportCallIssue]
            items=[  # pyright: ignore[reportCallIssue]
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
            default="GITPlaceable",  # pyright: ignore[reportCallIssue]
        )

        resref: StringProperty = StringProperty(
            default="",  # pyright: ignore[reportCallIssue]
            description="Resource reference for the instance",  # pyright: ignore[reportCallIssue]
            name="ResRef",  # pyright: ignore[reportCallIssue]
        )

        def execute(self, context: Context) -> set[OperatorReturnItems]:
            # Create placeholder
            assert context.scene is not None, "Scene is None"
            bpy.ops.object.empty_add(type="SPHERE", location=context.scene.cursor.location)
            obj = context.active_object
            obj.name = f"{self.instance_type}_{self.resref}" if self.resref else self.instance_type  # pyright: ignore[reportAttributeAccessIssue, reportOptionalMemberAccess]
            obj["kotor_type"] = self.instance_type  # pyright: ignore[reportOptionalSubscript]
            obj["kotor_resref"] = self.resref  # pyright: ignore[reportOptionalSubscript]

            # Move to instances collection
            instances_coll = None
            for coll in bpy.data.collections:
                if coll.name == "Instances":
                    instances_coll = coll
                    break

            if instances_coll:
                if obj is not None:
                    for coll in obj.users_collection:
                        coll.objects.unlink(obj)
                    instances_coll.objects.link(obj)

            # Send event to external tools
            from io_scene_kotor.ipc.server import get_server

            server = get_server()
            if server:
                server.send_event(
                    "instance_added",
                    {
                        "instance": {
                            "type": self.instance_type,
                            "resref": self.resref,
                            "position": {
                                "x": obj.location.x if obj is not None else 0.0,
                                "y": obj.location.y if obj is not None else 0.0,
                                "z": obj.location.z if obj is not None else 0.0,
                            },
                        },
                        "name": obj.name if obj is not None else "",
                    },
                )

            return {"FINISHED"}

        def invoke(self, context: Context, event: Event) -> set[OperatorReturnItems]:
            assert context.window_manager is not None, "Window manager is None"
            return context.window_manager.invoke_props_dialog(self)

    class KOTOR_OT_DeleteInstance(Operator):
        """Delete selected KotOR instances"""

        bl_idname = "kotor.delete_instance"
        bl_label = "Delete KotOR Instance"
        bl_options = {"REGISTER", "UNDO"}

        def execute(self, context: Context) -> set[OperatorReturnItems]:
            from io_scene_kotor.ipc.server import get_server

            server = get_server()

            for obj in list(context.selected_objects):
                if "kotor_type" in obj:
                    obj_name = obj.name
                    runtime_id = obj.get("kotor_runtime_id")

                    # Delete object
                    bpy.data.objects.remove(obj, do_unlink=True)

                    # Send event to external tools
                    if server:
                        server.send_event(
                            "instance_removed",
                            {
                                "name": obj_name,
                                "runtime_id": int(runtime_id) if runtime_id is not None else None,
                            },
                        )

            return {"FINISHED"}

    # Menu for adding instances
    class KOTOR_MT_AddInstanceMenu(Menu):
        bl_idname = "KOTOR_MT_add_instance_menu"
        bl_label = "KotOR Instance"

        def draw(self, context: Context) -> None:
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
                assert layout is not None, "Layout is None"
                op: OperatorProperties = layout.operator(
                    KOTOR_OT_AddInstance.bl_idname,
                    text=item[1],
                )
                op.instance_type = item[0]

    class KOTOR_OT_RequestClientContextMenu(Operator):
        """Send a context menu request to connected IPC client"""

        bl_idname = "kotor.request_client_context_menu"
        bl_label = "IPC Client Context Menu"

        def execute(self, context: Context) -> set[OperatorReturnItems]:
            selection: list[str] = [obj.name for obj in context.selected_objects if "kotor_type" in obj]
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

    class KOTOR_OT_ImportClientSession(Operator):
        """Load a serialized IPC client session (fallback JSON)."""

        bl_idname = "kotor.import_client_session"
        bl_label = "IPC Client Session (.json)"
        bl_options = {"REGISTER", "UNDO"}

        filepath = StringProperty(subtype="FILE_PATH")  # pyright: ignore[reportCallIssue]
        filter_glob = StringProperty(default="*.json", options={"HIDDEN"})  # pyright: ignore[reportCallIssue]

        def execute(self, context: Context) -> set[OperatorReturnItems]:
            path = Path(str(self.filepath))
            if not path.is_file():
                self.report({"ERROR"}, f"File not found: {path}")
                return {"CANCELLED"}

            try:
                with path.open("r", encoding="utf-8") as handle:
                    payload: dict[str, Any] = json.load(handle)
            except Exception as exc:  # noqa: BLE001
                self.report({"ERROR"}, f"Failed to read session file: {exc}")
                return {"CANCELLED"}

            lyt_data: dict[str, Any] = payload.get("lyt", {})
            git_data: dict[str, Any] = payload.get("git", {})
            installation_path: str = payload.get("installation_path", "")
            module_root: str = payload.get("module_root", path.stem)

            try:
                from io_scene_kotor.ipc.handlers import load_module_from_serialized_data

                load_module_from_serialized_data(lyt_data, git_data, installation_path, module_root)
            except Exception as exc:  # noqa: BLE001
                self.report({"ERROR"}, f"Failed to load session: {exc}")
                return {"CANCELLED"}

            self.report({"INFO"}, f"Imported IPC client session '{module_root}'")
            return {"FINISHED"}

        def invoke(self, context: Context, event: Event) -> set[OperatorReturnItems]:
            if not self.filepath:
                temp_path = Path(Path.home(), "kotor_ipc_session.json")
                self.filepath = str(temp_path)  # type: ignore[assignment]
            assert context.window_manager is not None, "Window manager is None"
            context.window_manager.fileselect_add(self)
            return {"RUNNING_MODAL"}

    def kotor_add_menu_func(self, context: Context) -> None:
        self.layout.menu(KOTOR_MT_AddInstanceMenu.bl_idname)

    def kotor_context_menu_func(self, context: Context) -> None:
        has_selection = any("kotor_type" in obj for obj in context.selected_objects)
        if not has_selection:
            return
        layout = self.layout
        layout.separator()
        layout.operator(
            KOTOR_OT_RequestClientContextMenu.bl_idname,
            icon="LINKED",
        )

    def kotor_fileselect_menu(self, context: Context) -> None:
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

        VIEW3D_MT_add.append(kotor_add_menu_func)
        VIEW3D_MT_object_context_menu.append(kotor_context_menu_func)
        TOPBAR_MT_file_import.append(kotor_fileselect_menu)

    def unregister_sync_operators():
        """Unregister sync-related operators and menus."""
        TOPBAR_MT_file_import.remove(kotor_fileselect_menu)
        VIEW3D_MT_object_context_menu.remove(kotor_context_menu_func)
        VIEW3D_MT_add.remove(kotor_add_menu_func)

        for cls in reversed(_classes):
            bpy.utils.unregister_class(cls)
