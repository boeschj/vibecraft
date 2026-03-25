# VibeCraft

VibeCraft is an MCP server that lets Claude Code inspect and edit Minecraft worlds in [Amulet Map Editor](https://github.com/Amulet-Team/Amulet-Map-Editor). Claude can move the camera, take screenshots, scan the blocks in a selection and make changes you can watch in the 3D editor.

## Demo

Can Claude Opus 4.6 fill in 16 floors of a curved tower without disturbing the existing columns? The tower narrows from 23 blocks wide at the bottom to 5 at the top, so each floor needs a different footprint.

![Claude Code replacing air with stone on the left as floors appear in the tower in Amulet on the right](docs/tower.gif)

Claude used `replace_blocks` to swap air for stone, placing 437 blocks in a single call on the first floor. It preserved the columns and filled all 16 floors, though most extended one block past the edge of the tower.

## Running it locally

**Use a copy of your world.** VibeCraft can save changes to disk and delete entire chunks.

The setup below was tested on macOS with a Bedrock world, Python 3.12, uv and Claude Code.

### 1. Install both projects

Amulet runs the server inside its 3D editor. Clone the two repos side by side and install them in the same virtual environment. The pinned Amulet revision matches the editor code in step 2.

```sh
git clone https://github.com/boeschj/vibecraft.git
git clone https://github.com/Amulet-Team/Amulet-Map-Editor.git
git -C Amulet-Map-Editor checkout --detach d0d2ae5e80364f7d15ab0ddba93158c084fb5570
cd vibecraft
uv venv --python 3.12 --seed
uv pip install -e . -e ../Amulet-Map-Editor 'mcp==1.26.0'
```

If you run into trouble compiling Amulet, see its [source installation guide](https://www.amuletmc.com/installing-from-source).

### 2. Give VibeCraft access to the editor

Open [edit_canvas.py](https://github.com/Amulet-Team/Amulet-Map-Editor/blob/d0d2ae5e80364f7d15ab0ddba93158c084fb5570/amulet_map_editor/programs/edit/api/canvas/edit_canvas.py#L162) in your local Amulet checkout. In `EditCanvas.__init__`, add the last two lines below, indented to match the existing lock assignment.

```python
        self._edit_lock = RLock()

        from vibecraft.server import start as start_mcp
        start_mcp(self)
```

From the VibeCraft directory, run the launcher.

```sh
./run.sh
```

Open your world copy and enter the 3D editor. That's when the server starts. Leave Amulet open.

### 3. Connect Claude Code

Open a second terminal in the VibeCraft directory. Run the first command once to register the server for this project.

```sh
claude mcp add --transport sse vibecraft http://127.0.0.1:8000/sse
claude
```

Check `/mcp` in Claude Code. Select a small building in Amulet and try this first.

> Take a screenshot with VibeCraft and read the PNG. Scan my selection. What do you think this building is? What's on each floor? Don't change anything.

Then try a single floor.

> Select the area you'd fill in for the next floor and show me a screenshot from the side. Wait for my approval. Then create an undo point, replace only air with stone and show me the result. Leave saving to me.

## A few things worth knowing

- `take_screenshot` returns a local PNG path. Claude Code needs access to that file to see the image.
- `scan_selection` reads only the first selection box. Use one box at a time when asking Claude to inspect a build.
- `get_selection` returns Amulet's exclusive upper bounds. `replace_blocks` and `scan_region` include both corners. Subtract one from each maximum coordinate when passing a selection to either tool.

All 34 tools are in [vibecraft/server.py](vibecraft/server.py).
