"""VibeCraft MCP Server — exposes Amulet Map Editor operations to Claude Code."""

import threading
import logging
import tempfile
import os
from collections import Counter

import wx
from OpenGL.GL import glReadPixels, GL_RGBA, GL_UNSIGNED_BYTE
from PIL import Image as PILImage

from mcp.server.fastmcp import FastMCP

from amulet.api.block import Block
from amulet.api.selection import SelectionGroup, SelectionBox
from amulet.api.errors import ChunkDoesNotExist, ChunkLoadError

log = logging.getLogger(__name__)

mcp = FastMCP("vibecraft", host="127.0.0.1", port=8000)

MAX_SCAN_VOLUME = 1000000000 #set a sensible defaul later

_canvas = None


def start(canvas):
    global _canvas
    _canvas = canvas

    server_thread = threading.Thread(target=_run_server, daemon=True)
    server_thread.start()
    log.info("VibeCraft MCP server starting on http://127.0.0.1:8000/sse")


def _run_server():
    mcp.run(transport="sse")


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
def scan_region(x1: int, y1: int, z1: int, x2: int, y2: int, z2: int) -> dict:
    """Scan a region and return block counts and a layer-by-layer summary.

    Args:
        x1: Min X coordinate
        y1: Min Y coordinate
        z1: Min Z coordinate
        x2: Max X coordinate
        y2: Max Y coordinate
        z2: Max Z coordinate
    """
    if _canvas is None:
        return {"error": "No world is open in the editor"}

    min_x, max_x = min(x1, x2), max(x1, x2)
    min_y, max_y = min(y1, y2), max(y1, y2)
    min_z, max_z = min(z1, z2), max(z1, z2)

    volume = (max_x - min_x + 1) * (max_y - min_y + 1) * (max_z - min_z + 1)
    if volume > MAX_SCAN_VOLUME:
        return {
            "error": f"Region too large ({volume} blocks). Max is {MAX_SCAN_VOLUME}. Narrow your selection.",
        }

    return _scan_bounds(min_x, min_y, min_z, max_x, max_y, max_z)


@mcp.tool()
def scan_selection() -> dict:
    """Scan the blocks in the current editor selection and return block counts and a layer-by-layer summary."""
    if _canvas is None:
        return {"error": "No world is open in the editor"}

    boxes = _canvas.selection.selection_group.selection_boxes

    if not boxes:
        return {"error": "Nothing is selected. Use the Select tool in the editor first."}

    box = boxes[0]
    min_x, min_y, min_z = box.min
    max_x, max_y, max_z = box.max

    volume = (max_x - min_x) * (max_y - min_y) * (max_z - min_z)
    if volume > MAX_SCAN_VOLUME:
        return {
            "error": f"Selection too large ({volume} blocks). Max is {MAX_SCAN_VOLUME}. Narrow your selection.",
        }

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
        "bounds": {
            "min": [min_x, min_y, min_z],
            "max": [max_x, max_y, max_z],
        },
        "dimension": dimension,
        "block_counts": dict(total_counts.most_common(20)),
        "layers": layers,
    }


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


@mcp.tool()
def place_block(x: int, y: int, z: int, block_type: str) -> str:
    """Place a Minecraft block at the given coordinates.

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
            x, y, z,
            dimension,
            (platform, version),
            block,
        )

    wx.CallAfter(_canvas.renderer.render_world.rebuild_changed)

    return f"Placed minecraft:{block_type} at ({x}, {y}, {z}) in {dimension}"
