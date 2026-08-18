# Nix 代理配置指南

## 问题

`nix-daemon` 以 systemd 服务运行，不继承用户环境变量中的代理设置。
导致 `nix-shell` 下载大包（如 webkitgtk）时超时。

## 解决方案

### 方案一：为 nix-daemon 配置代理（推荐）

```bash
sudo mkdir -p /etc/systemd/system/nix-daemon.service.d
sudo tee /etc/systemd/system/nix-daemon.service.d/proxy.conf <<'EOF'
[Service]
Environment="http_proxy=http://localhost:7897"
Environment="https_proxy=http://localhost:7897"
EOF
sudo systemctl daemon-reload
sudo systemctl restart nix-daemon
```

### 方案二：使用国内镜像

编辑 `/etc/nix/nix.conf`，确保 substituters 指向国内镜像：

```
substituters = https://mirrors.tuna.tsinghua.edu.cn/nix-channels/store https://cache.nixos.org/
trusted-public-keys = cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY=
```

### 方案三：不使用 nix-daemon（单用户模式）

```bash
# 如果不需要多用户构建，可以关闭 daemon
sudo systemctl stop nix-daemon
sudo systemctl disable nix-daemon

# 使用单用户模式（会继承用户代理环境变量）
nix-shell --pure --run 'pkg-config --modversion javascriptcoregtk-4.1'
```

## 验证

配置完成后运行：

```bash
nix-shell --pure --run 'pkg-config --modversion javascriptcoregtk-4.1'
# 预期输出: 2.52.3
```
