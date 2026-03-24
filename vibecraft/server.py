"""VibeCraft MCP Server — exposes Amulet Map Editor operations to Claude Code."""

import threading
import logging
import wx

from mcp.server.fastmcp import FastMCP

from amulet.api.block import Block

log = logging.getLogger(__name__)

mcp = FastMCP("vibecraft", host="127.0.0.1", port=8000)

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
