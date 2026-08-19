{ pkgs ? import <nixpkgs> {}, lib ? pkgs.lib }:

let
  # Nix mesa's EGL vendor ICD directory - needed for webkit2gtk rendering
  mesa-egl-vendor = "${pkgs.mesa}/share/glvnd/egl_vendor.d";
  mesa-lib = "${pkgs.mesa}/lib";
  libglvnd-lib = "${pkgs.libglvnd}/lib";
in

pkgs.mkShell {
  name = "foxbox-dev";

  buildInputs = with pkgs; [
    # Rust
    rustc
    cargo
    rustfmt
    clippy

    # Node.js
    nodejs_22

    # Tauri / webkit2gtk-4.1 dependencies
    webkitgtk_4_1
    gtk3
    libayatana-appindicator
    librsvg
    gobject-introspection

    # Build tools
    pkg-config
    cmake
    ninja
    sccache

    # Misc
    curl
    git
  ];

  nativeBuildInputs = with pkgs; [
    wrapGAppsHook3
  ];

  RUSTUP_HOME = "${toString ./.cache/rustup}";
  CARGO_HOME = "${toString ./.cache/cargo}";

  RUSTC_WRAPPER = "sccache";

  # NOTE: AppImage bundling (linuxdeploy) does not work on NixOS due to non-FHS layout.
  # Use the Podman container for builds instead: ./scripts/podman-build.sh

  shellHook = ''
    # Fix EGL/OpenGL rendering for webkit2gtk in Nix environment.
    #
    # 1. Nix's libglvnd needs to find the EGL ICD (libEGL_mesa.so) to initialize EGL.
    #    Point it to Nix mesa's EGL vendor directory which contains the ICD JSON file.
    export __EGL_VENDOR_LIBRARY_DIRS="${mesa-egl-vendor}"

    # 2. Nix mesa's libEGL_mesa.so looks for DRI/GBM drivers at /run/opengl-driver/lib/.
    #    On non-NixOS, we need to create symlinks there pointing to Nix mesa's own drivers.
    #    Run this once (requires sudo):
    #      sudo mkdir -p /run/opengl-driver/lib
    #      sudo ln -sf ${mesa-lib}/dri /run/opengl-driver/lib/dri
    #      sudo ln -sf ${mesa-lib}/gbm /run/opengl-driver/lib/gbm
    if [ ! -e /run/opengl-driver/lib/dri ] || [ ! -e /run/opengl-driver/lib/gbm ]; then
      echo ""
      echo "⚠️  /run/opengl-driver symlinks not found! GPU rendering will fail."
      echo "   Fix it by running these commands once:"
      echo ""
      echo "   sudo mkdir -p /run/opengl-driver/lib"
      echo "   sudo ln -sf ${mesa-lib}/dri /run/opengl-driver/lib/dri"
      echo "   sudo ln -sf ${mesa-lib}/gbm /run/opengl-driver/lib/gbm"
      echo ""
    fi

    # 3. Preserve host XDG dirs so WebKitGTK can find font configs, icon themes,
    #    settings schemas, etc. Under --pure these are stripped, causing layout breakage.
    #    Prepend host dirs to the nix-set XDG dirs so both are available.
    HOST_XDG_DATA="${builtins.getEnv "XDG_DATA_DIRS"}"
    HOST_XDG_CONFIG="${builtins.getEnv "XDG_CONFIG_DIRS"}"
    if [ -n "$HOST_XDG_DATA" ]; then
      export XDG_DATA_DIRS="$HOST_XDG_DATA:''${XDG_DATA_DIRS:-}"
    fi
    if [ -n "$HOST_XDG_CONFIG" ]; then
      export XDG_CONFIG_DIRS="$HOST_XDG_CONFIG:''${XDG_CONFIG_DIRS:-}"
    fi

    echo "🦊 FoxBox Development Environment"
    echo "  Rust:  $(rustc --version)"
    echo "  Node:  $(node --version)"
    echo "  npm:   $(npm --version)"
    echo ""
    echo "Run 'npm run tauri dev' to start development server"
    echo "Run './scripts/podman-build.sh' to build AppImage via container"
  '';
}
