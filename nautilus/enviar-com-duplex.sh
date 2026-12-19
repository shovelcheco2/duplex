#!/bin/sh
# Fallback for systems without nautilus-python: shows up under Scripts in the context menu.
[ -n "$NAUTILUS_SCRIPT_SELECTED_FILE_PATHS" ] || exit 0
printf '%s' "$NAUTILUS_SCRIPT_SELECTED_FILE_PATHS" | tr '\n' '\0' | xargs -0 "$HOME/.local/bin/duplex-service" send
