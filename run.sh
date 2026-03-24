#!/bin/bash
cd "$(dirname "$0")"
source .venv/bin/activate
VIBECRAFT_DEV=1 python -m amulet_map_editor
