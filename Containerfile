# FoxBox Build Container
# Based on Ubuntu 22.04 (FHS layout, compatible with linuxdeploy/AppImage bundling)
# Usage: podman build -t foxbox-build .
#        podman run --rm -v .:/workspace foxbox-build

FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive

# System dependencies for Tauri 2 (webkit2gtk-4.1) + build tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    # Build essentials
    build-essential \
    curl \
    pkg-config \
    cmake \
    ninja-build \
    git \
    # Tauri / webkit2gtk-4.1 dependencies
    libwebkit2gtk-4.1-dev \
    libgtk-3-dev \
    libayatana-appindicator3-dev \
    librsvg2-dev \
    libglib2.0-dev \
    libssl-dev \
    libsoup-3.0-dev \
    libjavascriptcoregtk-4.1-dev \
    # AppImage bundling
    file \
    libfile-mimeinfo-perl \
    # Misc / runtime deps needed by AppImage bundling
    ca-certificates \
    xdg-utils \
    && rm -rf /var/lib/apt/lists/*

# Install Node.js 22
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/*

# Install Rust (stable)
ENV RUSTUP_HOME=/usr/local/rustup
ENV CARGO_HOME=/usr/local/cargo
ENV PATH="/usr/local/cargo/bin:${PATH}"
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y \
    && rustup default stable

# Install Tauri CLI
RUN cargo install tauri-cli --version "^2"

WORKDIR /workspace

# Default: build the AppImage
CMD ["npm", "run", "tauri", "build"]
