"""VibeCraft MCP Server — exposes Amulet Map Editor operations to Claude Code."""

import threading
import logging
import tempfile
import math
import os
from collections import Counter

import numpy as np
import wx
from OpenGL.GL import glReadPixels, GL_RGBA, GL_UNSIGNED_BYTE
from PIL import Image as PILImage

from mcp.server.fastmcp import FastMCP

import amulet
from amulet.api.block import Block
from amulet.api.selection import SelectionGroup, SelectionBox
from amulet.api.errors import ChunkDoesNotExist, ChunkLoadError
from amulet.api.structure import structure_cache

log = logging.getLogger(__name__)

mcp = FastMCP("vibecraft", host="127.0.0.1", port=8000)

MAX_SCAN_VOLUME = 1_000_000_000

_canvas = None

UNIVERSAL_AIR = Block("universal_minecraft", "air")


def start(canvas):
    global _canvas
    _canvas = canvas

    server_thread = threading.Thread(target=_run_server, daemon=True)
    server_thread.start()
    log.info("VibeCraft MCP server starting on http://127.0.0.1:8000/sse")


def _run_server():
    mcp.run(transport="sse")


def _rebuild():
    wx.CallAfter(_canvas.renderer.render_world.rebuild_changed)


def _make_selection(x1, y1, z1, x2, y2, z2):
    return SelectionGroup(SelectionBox(
        (min(x1, x2), min(y1, y2), min(z1, z2)),
        (max(x1, x2) + 1, max(y1, y2) + 1, max(z1, z2) + 1),
    ))


def _get_selection_or_error():
    boxes = _canvas.selection.selection_group.selection_boxes
    if not boxes:
        return None, "Nothing is selected. Use the Select tool in the editor first."
    return _canvas.selection.selection_group, None


def _fill(selection, block_type):
    world = _canvas.world
    dimension = _canvas.dimension
    fill_block = Block("universal_minecraft", block_type)
    internal_id = world.block_palette.get_add_block(fill_block)

    count = 0
    with _canvas._edit_lock:
        for chunk, slices, _ in world.get_chunk_slice_box(dimension, selection, True):
            chunk.blocks[slices] = internal_id

            cx, cz = chunk.coordinates
            x_min = cx * 16 + slices[0].start
            y_min = slices[1].start
            z_min = cz * 16 + slices[2].start
            x_max = cx * 16 + slices[0].stop
            y_max = slices[1].stop
            z_max = cz * 16 + slices[2].stop

            for x, y, z in list(chunk.block_entities.keys()):
                if x_min <= x < x_max and y_min <= y < y_max and z_min <= z < z_max:
                    chunk.block_entities.pop((x, y, z))

            chunk.changed = True
            count += 1

    _rebuild()
    return count


def _replace(selection, from_block_type, to_block_type):
    world = _canvas.world
    dimension = _canvas.dimension
    from_block = Block("universal_minecraft", from_block_type)
    to_block = Block("universal_minecraft", to_block_type)
    from_id = world.block_palette.get_add_block(from_block)
    to_id = world.block_palette.get_add_block(to_block)

    replaced = 0
    with _canvas._edit_lock:
        for chunk, slices, _ in world.get_chunk_slice_box(dimension, selection, False):
            blocks = chunk.blocks[slices]
            mask = blocks == from_id
            match_count = int(np.sum(mask))
            if match_count > 0:
                blocks[mask] = to_id
                chunk.blocks[slices] = blocks
                chunk.changed = True
                replaced += match_count

    _rebuild()
    return replaced


def _delete(selection):
    return _fill(selection, "air")


def _copy(selection):
    world = _canvas.world
    dimension = _canvas.dimension
    with _canvas._edit_lock:
        structure = world.extract_structure(selection, dimension)
    structure_cache.add_structure(structure, dimension)
    return len(structure_cache) - 1


def _paste(x, y, z, rotation_y=0, scale_x=1.0, scale_y=1.0, scale_z=1.0):
    world = _canvas.world
    dimension = _canvas.dimension
    structure, src_dim = structure_cache.get_structure()
    src_selection = structure.bounds(src_dim)

    with _canvas._edit_lock:
        generator = world.paste_iter(
            structure, src_dim, src_selection,
            dimension, (x, y, z),
            scale=(float(scale_x), float(scale_y), float(scale_z)),
            rotation=(0.0, float(rotation_y), 0.0),
        )
        for _ in generator:
            pass

    _rebuild()


def _dispatch_to_main(func):
    result = {}
    done = threading.Event()

    def _on_main():
        try:
            func()
            result["ok"] = True
        except Exception as e:
            result["error"] = str(e)
        finally:
            done.set()

    wx.CallAfter(_on_main)
    done.wait(timeout=30.0)
    return result


# ============================================================
# READ TOOLS
# ============================================================


@mcp.tool()
def get_camera() -> dict:
    """Get the current camera position, rotation, and dimension in the editor."""
    if _canvas is None:
        return {"error": "No world is open in the editor"}

    x, y, z = _canvas.camera.location
    yaw, pitch = _canvas.camera.rotation

    return {
        "x": round(x, 1),
        "y": round(y, 1),
        "z": round(z, 1),
        "yaw": round(yaw, 1),
        "pitch": round(pitch, 1),
        "dimension": _canvas.dimension,
    }


@mcp.tool()
def get_selection() -> dict:
    """Get the current selection in the editor. Returns the bounding boxes the user has selected."""
    if _canvas is None:
        return {"error": "No world is open in the editor"}

    boxes = _canvas.selection.selection_group.selection_boxes

    if not boxes:
        return {"selected": False, "boxes": []}

    return {
        "selected": True,
        "boxes": [
            {"min": list(box.min), "max": list(box.max)}
            for box in boxes
        ],
    }


@mcp.tool()
def get_block(x: int, y: int, z: int) -> dict:
    """Get the block at a specific coordinate.

    Args:
        x: X coordinate
        y: Y coordinate (height)
        z: Z coordinate
    """
    if _canvas is None:
        return {"error": "No world is open in the editor"}

    try:
        with _canvas._edit_lock:
            block = _canvas.world.get_block(x, y, z, _canvas.dimension)
    except (ChunkDoesNotExist, ChunkLoadError):
        return {"error": f"Chunk at ({x}, {z}) does not exist or failed to load"}

    return {
        "name": block.namespaced_name,
        "base_name": block.base_name,
        "properties": {k: str(v) for k, v in block.properties.items()},
        "x": x,
        "y": y,
        "z": z,
    }


@mcp.tool()
def move_camera(x: float, y: float, z: float) -> str:
    """Move the editor camera to specific coordinates.

    Args:
        x: X coordinate
        y: Y coordinate (height)
        z: Z coordinate
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    result = _dispatch_to_main(lambda: setattr(_canvas.camera, "location", (float(x), float(y), float(z))))
    if result.get("ok"):
        return f"Camera moved to ({x}, {y}, {z})"
    return f"Error: {result.get('error', 'Unknown error')}"


@mcp.tool()
def switch_dimension(dimension: str) -> str:
    """Switch the active dimension in the editor.

    Args:
        dimension: One of 'minecraft:overworld', 'minecraft:the_nether', 'minecraft:the_end'
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    result = _dispatch_to_main(lambda: setattr(_canvas, "dimension", dimension))
    if result.get("ok"):
        return f"Switched to {dimension}"
    return f"Error: {result.get('error', 'Unknown error')}"


@mcp.tool()
def add_selection_box(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int) -> str:
    """Add another selection box to the existing selection (like Ctrl+click in the editor).

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    current = _canvas.selection.selection_corners
    new_box = ((min(x1, x2), min(y1, y2), min(z1, z2)), (max(x1, x2) + 1, max(y1, y2) + 1, max(z1, z2) + 1))
    updated = current + (new_box,)

    result = _dispatch_to_main(lambda: setattr(_canvas.selection, "selection_corners", updated))
    if result.get("ok"):
        return f"Added selection box ({x1},{y1},{z1}) → ({x2},{y2},{z2}). Total boxes: {len(updated)}"
    return f"Error: {result.get('error', 'Unknown error')}"


@mcp.tool()
def deselect() -> str:
    """Clear all selections in the editor."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    result = _dispatch_to_main(lambda: setattr(_canvas.selection, "selection_corners", ()))
    if result.get("ok"):
        return "All selections cleared"
    return f"Error: {result.get('error', 'Unknown error')}"


@mcp.tool()
def scan_region(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int) -> dict:
    """Scan a region and return block counts and a layer-by-layer summary.

    Args:
        x1: First X coordinate
        y1: First Y coordinate
        z1: First Z coordinate
        x2: Second X coordinate
        y2: Second Y coordinate
        z2: Second Z coordinate
    """
    if _canvas is None:
        return {"error": "No world is open in the editor"}

    min_x, max_x = min(x1, x2), max(x1, x2)
    min_y, max_y = min(y1, y2), max(y1, y2)
    min_z, max_z = min(z1, z2), max(z1, z2)

    volume = (max_x - min_x + 1) * (max_y - min_y + 1) * (max_z - min_z + 1)
    if volume > MAX_SCAN_VOLUME:
        return {"error": f"Region too large ({volume} blocks). Max is {MAX_SCAN_VOLUME}."}

    return _scan_bounds(min_x, min_y, min_z, max_x, max_y, max_z)


@mcp.tool()
def scan_selection() -> dict:
    """Scan the blocks in the current editor selection and return block counts and a layer-by-layer summary."""
    if _canvas is None:
        return {"error": "No world is open in the editor"}

    selection, err = _get_selection_or_error()
    if err:
        return {"error": err}

    box = selection.selection_boxes[0]
    min_x, min_y, min_z = box.min
    max_x, max_y, max_z = box.max

    volume = (max_x - min_x) * (max_y - min_y) * (max_z - min_z)
    if volume > MAX_SCAN_VOLUME:
        return {"error": f"Selection too large ({volume} blocks). Max is {MAX_SCAN_VOLUME}."}

    return _scan_bounds(min_x, min_y, min_z, max_x - 1, max_y - 1, max_z - 1)


def _scan_bounds(min_x, min_y, min_z, max_x, max_y, max_z):
    world = _canvas.world
    dimension = _canvas.dimension

    total_counts: Counter = Counter()
    layers = {}

    with _canvas._edit_lock:
        for y in range(min_y, max_y + 1):
            layer_counts: Counter = Counter()
            for x in range(min_x, max_x + 1):
                for z in range(min_z, max_z + 1):
                    try:
                        block = world.get_block(x, y, z, dimension)
                        name = block.namespaced_name
                    except (ChunkDoesNotExist, ChunkLoadError):
                        name = "minecraft:void"

                    if name != "minecraft:air":
                        layer_counts[name] += 1
                        total_counts[name] += 1

            if layer_counts:
                layers[str(y)] = dict(layer_counts.most_common(10))

    return {
        "bounds": {"min": [min_x, min_y, min_z], "max": [max_x, max_y, max_z]},
        "dimension": dimension,
        "block_counts": dict(total_counts.most_common(20)),
        "layers": layers,
    }


# ============================================================
# SCREENSHOT
# ============================================================


SCREENSHOT_PATH = os.path.join(tempfile.gettempdir(), "vibecraft_screenshot.png")


def _capture_viewport() -> str | None:
    result = {}
    done = threading.Event()

    def _on_main_thread():
        try:
            canvas = _canvas
            canvas.SetCurrent(canvas._context)
            width, height = canvas.GetClientSize()
            scale = canvas.GetContentScaleFactor()
            px_w = int(width * scale)
            px_h = int(height * scale)
            raw = glReadPixels(0, 0, px_w, px_h, GL_RGBA, GL_UNSIGNED_BYTE)
            img = PILImage.frombytes("RGBA", (px_w, px_h), raw)
            img = img.transpose(PILImage.FLIP_TOP_BOTTOM)
            img.save(SCREENSHOT_PATH, format="PNG")
            result["path"] = SCREENSHOT_PATH
        except Exception as e:
            result["error"] = str(e)
        finally:
            done.set()

    wx.CallAfter(_on_main_thread)
    done.wait(timeout=10.0)
    return result.get("path") or result.get("error")


@mcp.tool()
def take_screenshot() -> str:
    """Take a screenshot of the current Amulet editor viewport. Returns a file path that Claude can read with the Read tool to see the image."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    result = _capture_viewport()
    if result is None:
        return "Error: Screenshot capture timed out"

    if result == SCREENSHOT_PATH:
        return f"Screenshot saved to {SCREENSHOT_PATH} — use the Read tool to view it."

    return f"Error: {result}"


# ============================================================
# SINGLE BLOCK WRITE
# ============================================================


@mcp.tool()
def place_block(x: int, y: int, z: int, block_type: str) -> str:
    """Place a single Minecraft block at the given coordinates.

    Args:
        x: X coordinate in the world
        y: Y coordinate (height)
        z: Z coordinate in the world
        block_type: Block name like 'diamond_block', 'stone', 'oak_planks'
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    world = _canvas.world
    dimension = _canvas.dimension
    platform = world.level_wrapper.platform
    version = world.level_wrapper.version

    block = Block("minecraft", block_type)

    with _canvas._edit_lock:
        world.set_version_block(
            x, y, z, dimension,
            (platform, version),
            block,
        )

    _rebuild()
    return f"Placed minecraft:{block_type} at ({x}, {y}, {z})"


# ============================================================
# BULK COORDINATE-BASED OPERATIONS
# ============================================================


@mcp.tool()
def fill_region(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, block_type: str) -> str:
    """Fill a cuboid region with a single block type. Fast bulk operation using numpy.

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
        block_type: Block name like 'stone', 'diamond_block', 'air'
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection = _make_selection(x1, y1, z1, x2, y2, z2)
    chunks_modified = _fill(selection, block_type)
    return f"Filled region ({x1},{y1},{z1}) to ({x2},{y2},{z2}) with {block_type} ({chunks_modified} chunks modified)"


@mcp.tool()
def replace_blocks(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, from_block: str, to_block: str) -> str:
    """Replace all instances of one block type with another in a region.

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
        from_block: Block to find (e.g. 'stone')
        to_block: Block to replace with (e.g. 'diamond_block')
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection = _make_selection(x1, y1, z1, x2, y2, z2)
    replaced = _replace(selection, from_block, to_block)
    return f"Replaced {replaced} blocks of {from_block} with {to_block}"


@mcp.tool()
def delete_region(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int) -> str:
    """Delete all blocks in a region (fill with air).

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection = _make_selection(x1, y1, z1, x2, y2, z2)
    chunks_modified = _delete(selection)
    return f"Deleted region ({x1},{y1},{z1}) to ({x2},{y2},{z2}) ({chunks_modified} chunks modified)"


@mcp.tool()
def copy_region(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int) -> str:
    """Copy a region to the clipboard for later pasting.

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection = _make_selection(x1, y1, z1, x2, y2, z2)
    index = _copy(selection)
    return f"Copied region to clipboard (index {index})"


@mcp.tool()
def clone_region(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, dest_x: int, dest_y: int, dest_z: int, rotation_y: int = 0, scale_x: float = 1.0, scale_y: float = 1.0, scale_z: float = 1.0) -> str:
    """Copy a region and paste it at a new location with optional rotation/scale/mirror.

    Args:
        x1: Source first corner X
        y1: Source first corner Y
        z1: Source first corner Z
        x2: Source second corner X
        y2: Source second corner Y
        z2: Source second corner Z
        dest_x: Destination X
        dest_y: Destination Y
        dest_z: Destination Z
        rotation_y: Rotation in degrees around Y axis (0, 90, 180, 270)
        scale_x: X scale (-1.0 to mirror)
        scale_y: Y scale (-1.0 to mirror)
        scale_z: Z scale (-1.0 to mirror)
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection = _make_selection(x1, y1, z1, x2, y2, z2)
    _copy(selection)
    _paste(dest_x, dest_y, dest_z, rotation_y, scale_x, scale_y, scale_z)
    return f"Cloned region to ({dest_x},{dest_y},{dest_z}) rot={rotation_y}° scale=({scale_x},{scale_y},{scale_z})"


# ============================================================
# SELECTION-BASED OPERATIONS
# ============================================================


@mcp.tool()
def fill_selection(block_type: str) -> str:
    """Fill the current editor selection with a block type.

    Args:
        block_type: Block name like 'stone', 'glass', 'oak_planks'
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection, err = _get_selection_or_error()
    if err:
        return f"Error: {err}"

    chunks_modified = _fill(selection, block_type)
    return f"Filled selection with {block_type} ({chunks_modified} chunks modified)"


@mcp.tool()
def replace_in_selection(from_block: str, to_block: str) -> str:
    """Replace all instances of one block with another in the current editor selection.

    Args:
        from_block: Block to find (e.g. 'stone')
        to_block: Block to replace with (e.g. 'diamond_block')
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection, err = _get_selection_or_error()
    if err:
        return f"Error: {err}"

    replaced = _replace(selection, from_block, to_block)
    return f"Replaced {replaced} blocks of {from_block} with {to_block} in selection"


@mcp.tool()
def delete_selection() -> str:
    """Delete all blocks in the current editor selection (fill with air)."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection, err = _get_selection_or_error()
    if err:
        return f"Error: {err}"

    chunks_modified = _delete(selection)
    return f"Deleted selection ({chunks_modified} chunks modified)"


@mcp.tool()
def copy_selection() -> str:
    """Copy the current editor selection to the clipboard."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection, err = _get_selection_or_error()
    if err:
        return f"Error: {err}"

    index = _copy(selection)
    return f"Copied selection to clipboard (index {index})"


@mcp.tool()
def cut_selection() -> str:
    """Cut the current editor selection (copy to clipboard then delete)."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection, err = _get_selection_or_error()
    if err:
        return f"Error: {err}"

    index = _copy(selection)
    _delete(selection)
    return f"Cut selection to clipboard (index {index})"


@mcp.tool()
def paste_clipboard(x: int, y: int, z: int, rotation_y: int = 0, scale_x: float = 1.0, scale_y: float = 1.0, scale_z: float = 1.0) -> str:
    """Paste the clipboard contents at a location with optional rotation and scale. Use negative scale to mirror.

    Args:
        x: Destination X
        y: Destination Y
        z: Destination Z
        rotation_y: Rotation in degrees around Y axis (0, 90, 180, 270)
        scale_x: X scale factor (use -1.0 to mirror on X axis)
        scale_y: Y scale factor (use -1.0 to mirror on Y axis)
        scale_z: Z scale factor (use -1.0 to mirror on Z axis)
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    if len(structure_cache) == 0:
        return "Error: Clipboard is empty. Copy or cut something first."

    _paste(x, y, z, rotation_y, scale_x, scale_y, scale_z)
    return f"Pasted clipboard at ({x},{y},{z}) rot={rotation_y}° scale=({scale_x},{scale_y},{scale_z})"


@mcp.tool()
def clone_selection(dest_x: int, dest_y: int, dest_z: int, rotation_y: int = 0, scale_x: float = 1.0, scale_y: float = 1.0, scale_z: float = 1.0) -> str:
    """Copy the current selection and paste it at a new location with optional rotation/scale/mirror.

    Args:
        dest_x: Destination X
        dest_y: Destination Y
        dest_z: Destination Z
        rotation_y: Rotation in degrees around Y axis (0, 90, 180, 270)
        scale_x: X scale (-1.0 to mirror)
        scale_y: Y scale (-1.0 to mirror)
        scale_z: Z scale (-1.0 to mirror)
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection, err = _get_selection_or_error()
    if err:
        return f"Error: {err}"

    _copy(selection)
    _paste(dest_x, dest_y, dest_z, rotation_y, scale_x, scale_y, scale_z)
    return f"Cloned selection to ({dest_x},{dest_y},{dest_z}) rot={rotation_y}° scale=({scale_x},{scale_y},{scale_z})"


# ============================================================
# IMPORT / EXPORT
# ============================================================


@mcp.tool()
def import_structure(file_path: str, x: int, y: int, z: int, rotation_y: int = 0, scale_x: float = 1.0, scale_y: float = 1.0, scale_z: float = 1.0) -> str:
    """Import a structure file (.schematic, .construction, .mcstructure) and paste it at coordinates.

    Args:
        file_path: Path to the structure file
        x: Destination X
        y: Destination Y
        z: Destination Z
        rotation_y: Rotation in degrees around Y axis
        scale_x: X scale (-1.0 to mirror)
        scale_y: Y scale (-1.0 to mirror)
        scale_z: Z scale (-1.0 to mirror)
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    if not os.path.exists(file_path):
        return f"Error: File not found: {file_path}"

    try:
        structure = amulet.load_level(file_path)
        src_dim = structure.dimensions[0]
        src_selection = structure.bounds(src_dim)

        world = _canvas.world
        dimension = _canvas.dimension

        with _canvas._edit_lock:
            for _ in world.paste_iter(
                structure, src_dim, src_selection,
                dimension, (x, y, z),
                scale=(float(scale_x), float(scale_y), float(scale_z)),
                rotation=(0.0, float(rotation_y), 0.0),
            ):
                pass

        structure.close()
        _rebuild()
        return f"Imported {file_path} at ({x},{y},{z})"
    except Exception as e:
        return f"Error importing structure: {e}"


@mcp.tool()
def export_structure(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, file_path: str) -> str:
    """Export a region to a structure file. Format detected from extension (.construction, .schematic, .mcstructure).

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
        file_path: Output file path (extension determines format)
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection = _make_selection(x1, y1, z1, x2, y2, z2)
    world = _canvas.world
    dimension = _canvas.dimension

    try:
        with _canvas._edit_lock:
            structure = world.extract_structure(selection, dimension)

        wrapper = amulet.load_format(file_path)
        structure.save(wrapper)
        structure.close()
        return f"Exported region to {file_path}"
    except Exception as e:
        return f"Error exporting structure: {e}"


# ============================================================
# BIOME
# ============================================================


@mcp.tool()
def set_biome(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, biome: str, mode: str = "box") -> str:
    """Set the biome in a region.

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
        biome: Biome name like 'plains', 'desert', 'forest'
        mode: 'box' (only selection volume) or 'column' (full height)
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection = _make_selection(x1, y1, z1, x2, y2, z2)
    world = _canvas.world
    dimension = _canvas.dimension
    universal_biome = f"universal_minecraft:{biome}"

    chunks_modified = 0
    with _canvas._edit_lock:
        for chunk, slices, _ in world.get_chunk_slice_box(dimension, selection, False):
            new_biome = chunk.biome_palette.get_add_biome(universal_biome)

            if hasattr(chunk.biomes, 'dimension'):
                biome_slices = tuple(
                    slice(s.start // 4, math.ceil(s.stop / 4)) for s in slices
                )
                chunk.biomes[biome_slices] = new_biome
            else:
                biome_slices = (slices[0], slices[2])
                chunk.biomes[biome_slices] = new_biome

            chunk.changed = True
            chunks_modified += 1

    _rebuild()
    return f"Set biome to {biome} ({mode} mode, {chunks_modified} chunks modified)"


# ============================================================
# CHUNK OPERATIONS
# ============================================================


@mcp.tool()
def delete_chunks(x1: int, z1: int, x2: int, z2: int) -> str:
    """Delete all chunks in a region. The game will regenerate them on next visit.

    Args:
        x1: First corner chunk X (block coordinate / 16)
        z1: First corner chunk Z (block coordinate / 16)
        x2: Second corner chunk X (block coordinate / 16)
        z2: Second corner chunk Z (block coordinate / 16)
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    world = _canvas.world
    dimension = _canvas.dimension
    min_cx, max_cx = min(x1, x2), max(x1, x2)
    min_cz, max_cz = min(z1, z2), max(z1, z2)

    deleted = 0
    with _canvas._edit_lock:
        for cx in range(min_cx, max_cx + 1):
            for cz in range(min_cz, max_cz + 1):
                try:
                    world.delete_chunk(cx, cz, dimension)
                    deleted += 1
                except Exception:
                    pass

    _rebuild()
    return f"Deleted {deleted} chunks from ({min_cx},{min_cz}) to ({max_cx},{max_cz})"


@mcp.tool()
def delete_unselected_chunks(x1: int, z1: int, x2: int, z2: int) -> str:
    """Delete all chunks OUTSIDE the specified region. Keeps only chunks in the region.

    Args:
        x1: First corner chunk X to KEEP
        z1: First corner chunk Z to KEEP
        x2: Second corner chunk X to KEEP
        z2: Second corner chunk Z to KEEP
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    world = _canvas.world
    dimension = _canvas.dimension
    min_cx, max_cx = min(x1, x2), max(x1, x2)
    min_cz, max_cz = min(z1, z2), max(z1, z2)

    keep = set()
    for cx in range(min_cx, max_cx + 1):
        for cz in range(min_cz, max_cz + 1):
            keep.add((cx, cz))

    all_chunks = world.all_chunk_coords(dimension)
    to_delete = all_chunks.difference(keep)

    deleted = 0
    with _canvas._edit_lock:
        for cx, cz in to_delete:
            try:
                world.delete_chunk(cx, cz, dimension)
                deleted += 1
            except Exception:
                pass

    _rebuild()
    return f"Deleted {deleted} chunks outside region ({min_cx},{min_cz}) to ({max_cx},{max_cz})"


# ============================================================
# WATERLOG
# ============================================================


@mcp.tool()
def waterlog(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int, block_type: str, mode: str = "overlay") -> str:
    """Add a secondary block layer (waterlogging) in a region.

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
        block_type: Block to waterlog with (e.g. 'water')
        mode: 'overlay' (place on top), 'underlay' (place below), 'normal_fill', 'game_fill', 'set_first', 'set_second'
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    selection = _make_selection(x1, y1, z1, x2, y2, z2)
    world = _canvas.world
    dimension = _canvas.dimension
    waterlog_block = Block("universal_minecraft", block_type)
    air_block = Block("universal_minecraft", "air")

    chunks_modified = 0
    with _canvas._edit_lock:
        for chunk, slices, _ in world.get_chunk_slice_box(dimension, selection, True):
            original_blocks = chunk.blocks[slices]
            unique_ids = np.unique(original_blocks)

            lut = np.zeros(max(unique_ids) + 1, dtype=np.uint32) if len(unique_ids) > 0 else np.array([], dtype=np.uint32)

            for block_id in unique_ids:
                block_id = int(block_id)
                existing = world.block_palette[block_id]

                if mode == "overlay":
                    if existing.namespaced_name == "universal_minecraft:air":
                        new_block = waterlog_block
                    else:
                        new_block = existing + waterlog_block
                elif mode == "underlay":
                    if existing.namespaced_name == "universal_minecraft:air":
                        new_block = waterlog_block
                    else:
                        new_block = waterlog_block + existing.base_block
                elif mode == "normal_fill":
                    new_block = waterlog_block
                elif mode == "game_fill":
                    if "water" in existing.namespaced_name:
                        new_block = waterlog_block + existing
                    else:
                        new_block = waterlog_block
                elif mode == "set_first":
                    if existing.extra_blocks:
                        new_block = waterlog_block + existing.extra_blocks[0]
                    else:
                        new_block = waterlog_block
                elif mode == "set_second":
                    new_block = existing.base_block + waterlog_block
                else:
                    new_block = existing + waterlog_block

                if block_id < len(lut):
                    lut[block_id] = world.block_palette.get_add_block(new_block)

            chunk.blocks[slices] = lut[original_blocks]
            chunk.changed = True
            chunks_modified += 1

    _rebuild()
    return f"Waterlogged region with {block_type} ({mode} mode, {chunks_modified} chunks modified)"


# ============================================================
# SELECTION MANAGEMENT
# ============================================================


@mcp.tool()
def set_selection(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int) -> str:
    """Set the editor selection to a cuboid region. This visually selects the area in the editor.

    Args:
        x1: First corner X
        y1: First corner Y
        z1: First corner Z
        x2: Second corner X
        y2: Second corner Y
        z2: Second corner Z
    """
    if _canvas is None:
        return "Error: No world is open in the editor"

    corners = (((min(x1, x2), min(y1, y2), min(z1, z2)), (max(x1, x2) + 1, max(y1, y2) + 1, max(z1, z2) + 1)),)
    result = _dispatch_to_main(lambda: setattr(_canvas.selection, "selection_corners", corners))

    if result.get("ok"):
        return f"Selection set to ({x1},{y1},{z1}) → ({x2},{y2},{z2})"
    return f"Error: {result.get('error', 'Unknown error')}"


# ============================================================
# SAFETY & PERSISTENCE
# ============================================================


@mcp.tool()
def create_undo_point() -> str:
    """Create an undo point. Call this before making changes you might want to revert."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    result = _dispatch_to_main(lambda: _canvas.create_undo_point())
    if result.get("ok"):
        return "Undo point created"
    return f"Error: {result.get('error', 'Unknown error')}"


@mcp.tool()
def undo() -> str:
    """Undo the last operation."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    result = _dispatch_to_main(lambda: _canvas.undo())
    if result.get("ok"):
        return "Undo successful"
    return f"Error: {result.get('error', 'Unknown error')}"


@mcp.tool()
def redo() -> str:
    """Redo the last undone operation."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    result = _dispatch_to_main(lambda: _canvas.redo())
    if result.get("ok"):
        return "Redo successful"
    return f"Error: {result.get('error', 'Unknown error')}"


@mcp.tool()
def save_world() -> str:
    """Save the world to disk."""
    if _canvas is None:
        return "Error: No world is open in the editor"

    result = _dispatch_to_main(lambda: _canvas.save())
    if result.get("ok"):
        return "World saved"
    return f"Error: {result.get('error', 'Unknown error')}"
