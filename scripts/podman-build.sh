#!/bin/sh
# Build FoxBox using Podman container (solves NixOS linuxdeploy/AppImage bundling issues)
#
# Usage:
#   ./scripts/podman-build.sh          # Build AppImage
#   ./scripts/podman-build.sh dev      # Start dev server (requires X11 forwarding)
#   ./scripts/podman-build.sh shell    # Enter container shell

set -e

IMAGE="foxbox-build"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

# Build the container image if it doesn't exist
if ! podman image exists "$IMAGE" 2>/dev/null; then
  echo "🔨 Building container image '$IMAGE'..."
  podman build -t "$IMAGE" "$PROJECT_DIR"
fi

MODE="${1:-build}"

# Mount the project source code.
# Podman's writable layer preserves cargo/rustup cache within the container.
# For persistent caching across builds, use a named volume on CARGO_HOME:
#   -v foxbox-cargo:/usr/local/cargo:Z -v foxbox-rustup:/usr/local/rustup:Z
MOUNTS="-v $PROJECT_DIR:/workspace:Z"

# For GUI (dev mode), forward X11 + Wayland
if [ "$MODE" = "dev" ]; then
  MOUNTS="$MOUNTS -v /tmp/.X11-unix:/tmp/.X11-unix:Z"
  MOUNTS="$MOUNTS -e DISPLAY=$DISPLAY"
  # Wayland support
  if [ -n "$WAYLAND_DISPLAY" ] && [ -n "$XDG_RUNTIME_DIR" ]; then
    MOUNTS="$MOUNTS -v $XDG_RUNTIME_DIR/$WAYLAND_DISPLAY:/tmp/$WAYLAND_DISPLAY:Z"
    MOUNTS="$MOUNTS -e WAYLAND_DISPLAY=/tmp/$WAYLAND_DISPLAY"
    MOUNTS="$MOUNTS -e XDG_RUNTIME_DIR=/tmp"
  fi
  # Allow container connections to X
  xhost +local: 2>/dev/null || true
  exec podman run --rm $MOUNTS "$IMAGE" npm run tauri dev

elif [ "$MODE" = "shell" ]; then
  exec podman run --rm -it $MOUNTS "$IMAGE" bash

else
  # Build mode — produce AppImage
  exec podman run --rm $MOUNTS "$IMAGE" npm run tauri build
fi
