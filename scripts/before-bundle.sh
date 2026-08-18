#!/bin/sh
# Pre-bundle cleanup for Tauri AppImage bundling

# 1. Clean up tasks/ directory
find ../tasks -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null
find ../tasks -type d -name '*_output' -exec rm -rf {} + 2>/dev/null

# 2. Patch linuxdeploy binaries for non-FHS systems (NixOS, nix on non-NixOS, etc.)
#    On standard FHS distros (including build containers), this step is skipped.
if [ -d /nix/store ]; then
  if command -v patchelf >/dev/null 2>&1; then
    ZLIB_DIR=""
    GLIBC_DIR=""
    for lib in /nix/store/*zlib*/lib/libz.so.1; do
      if [ -f "$lib" ]; then ZLIB_DIR=$(dirname "$lib"); break; fi
    done
    for lib in /nix/store/*glibc*/lib/libc.so.6; do
      if [ -f "$lib" ]; then GLIBC_DIR=$(dirname "$lib"); break; fi
    done

    if [ -n "$ZLIB_DIR" ] && [ -n "$GLIBC_DIR" ]; then
      RPATH="$GLIBC_DIR:$ZLIB_DIR"
      for bin in \
        "$HOME/.cache/tauri/linuxdeploy-x86_64.AppImage" \
        "$HOME/.cache/tauri/linuxdeploy-plugin-appimage.AppImage"; do
        if [ -f "$bin" ]; then
          CURRENT=$(patchelf --print-rpath "$bin" 2>/dev/null || true)
          if [ "$CURRENT" != "$RPATH" ]; then
            patchelf --set-rpath "$RPATH" "$bin" 2>/dev/null && echo "[FoxBox] Patched rpath for $bin"
          fi
        fi
      done
    fi
  fi
fi

true
