#!/bin/bash
# CC Usage Monitor — macOS launcher
# Run without a terminal window staying open
cd "$(dirname "$0")"
nohup python3 claude_widget.py > /dev/null 2>&1 &
