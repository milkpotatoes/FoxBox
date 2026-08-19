# FoxBox Windows Build Script with Compilation Cache
# Usage: powershell -File win-build.ps1
#
# Caches:
#   sccache           -> Global Rust compilation cache (cross-project)
#   CARGO_TARGET_DIR  -> C:\Users\milkp\.cache\foxbox\target (incremental)
#   node_modules      -> C:\Users\milkp\.cache\foxbox\node_modules (symlinked)

$ErrorActionPreference = "Continue"
$ProjectDir = "C:\Users\milkp\FoxBox"
$CacheDir = "C:\Users\milkp\.cache\foxbox"
$TargetCache = "$CacheDir\target"
$NodeCache = "$CacheDir\node_modules"

# Ensure cache directories exist
New-Item -ItemType Directory -Path $TargetCache -Force | Out-Null
New-Item -ItemType Directory -Path $NodeCache -Force | Out-Null

# Clean project source (preserve target/ and node_modules symlink)
if (Test-Path $ProjectDir) {
    Get-ChildItem $ProjectDir -Exclude "target","node_modules" | Remove-Item -Recurse -Force
} else {
    New-Item -ItemType Directory -Path $ProjectDir | Out-Null
}

# Extract source
tar -xzf C:\Users\milkp\foxbox.tar.gz -C $ProjectDir

# Symlink node_modules to cache
$NmLink = "$ProjectDir\node_modules"
if (Test-Path $NmLink) { Remove-Item $NmLink -Force -Recurse -ErrorAction SilentlyContinue }
if (-not (Test-Path $NmLink)) {
    New-Item -ItemType SymbolicLink -Path $NmLink -Target $NodeCache | Out-Null
}

# npm install (incremental — only adds missing packages)
cd $ProjectDir
npm install 2>&1 | Out-Null

# Configure sccache as Rust compiler wrapper
$env:RUSTC_WRAPPER = "sccache"
$env:SCCACHE_DIR = "$CacheDir\sccache"

# Build with persistent target directory
$env:CARGO_TARGET_DIR = $TargetCache
npm run tauri build 2>&1 | Tee-Object -FilePath C:\Users\milkp\build.log

# Show sccache stats
sccache --show-stats
