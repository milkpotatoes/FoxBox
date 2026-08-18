{
  description = "狐狸工具箱 - FoxBox: OpenHarmony device test workbench";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    flake-utils.url = "github:numtide/flake-utils";
    rust-overlay = {
      url = "github:oxalica/rust-overlay";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { self, nixpkgs, flake-utils, rust-overlay }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        overlays = [ (import rust-overlay) ];
        pkgs = import nixpkgs { inherit system overlays; };
        rustToolchain = pkgs.rust-bin.stable.latest.default;
        mesa-lib = "${pkgs.mesa}/lib";
        mesa-egl-vendor = "${pkgs.mesa}/share/glvnd/egl_vendor.d";
      in
      {
        devShells.default = pkgs.mkShell {
          name = "foxbox-dev";

          buildInputs = with pkgs; [
            rustToolchain
            nodejs_22
            webkitgtk_4_1
            gtk3
            libayatana-appindicator
            librsvg
            gobject-introspection
            pkg-config
            cmake
            ninja
            curl
            git
          ];

          nativeBuildInputs = with pkgs; [
            wrapGAppsHook3
          ];

          RUSTUP_HOME = "${toString ./.cache/rustup}";
          CARGO_HOME = "${toString ./.cache/cargo}";

          shellHook = ''
            # Fix EGL/OpenGL rendering for webkit2gtk in Nix environment.
            export __EGL_VENDOR_LIBRARY_DIRS="${mesa-egl-vendor}"

            # Nix mesa's libEGL_mesa.so looks for DRI/GBM drivers at /run/opengl-driver/lib/.
            # On non-NixOS, create symlinks pointing to Nix mesa's own drivers (requires sudo once):
            #   sudo mkdir -p /run/opengl-driver/lib
            #   sudo ln -sf ${mesa-lib}/dri /run/opengl-driver/lib/dri
            #   sudo ln -sf ${mesa-lib}/gbm /run/opengl-driver/lib/gbm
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

            # Preserve host XDG dirs so WebKitGTK can find font configs, icon themes,
            # settings schemas, etc. Under --pure these are stripped, causing layout breakage.
            export XDG_DATA_DIRS="${builtins.getEnv "XDG_DATA_DIRS"}"
            export XDG_CONFIG_DIRS="${builtins.getEnv "XDG_CONFIG_DIRS"}"

            echo "🦊 FoxBox Development Environment"
            echo "  Rust:  $(rustc --version)"
            echo "  Node:  $(node --version)"
            echo "  npm:   $(npm --version)"
            echo ""
            echo "Run 'npm run tauri dev' to start development server"
          '';
        };
      }
    );
}
