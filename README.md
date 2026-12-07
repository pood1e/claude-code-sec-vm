# Claude 隔离虚机

本项目在 Linux x86_64 或 Apple Silicon macOS 上创建专用于 Claude Code 的 Ubuntu 26.04 VM。宿主现有 Claude 安装与配置不参与运行。

## 架构

```text
VM agent / Claude Code → sing-box TUN → 隔离网络 → 宿主 sing-box 守卫
                                         ├─ RFC1918 私网 → 宿主直连
                                         └─ 公网 → 宿主 SOCKS5 127.0.0.1:10811
```

Linux 使用 libvirt/KVM 独立网络和 nwfilter，只允许 VM 连接宿主守卫端口。macOS 使用 QEMU/HVF 的受限用户网络，仅向 VM 开放代理转发和宿主本地 SSH 入口。VM 内的 `agent` 用户没有 sudo 权限，也不设置显式代理环境变量。macOS 后端按白名单通过 `virtio-9p` 与 `bindfs` 挂载宿主目录（`~/workspace` 读写、`~/.codex/skills` 与 `~/.codex/AGENTS.md` 只读映射为 `~/.claude/skills` 与 `~/.claude/CLAUDE.md`，`~/.local/share/claude-sandbox/auth` 只读同步 `gh`/`glab-cli` 凭据到 `~/.config`，映射属主为 `agent` 并屏蔽 macOS 扩展属性），不挂载整个宿主家目录或 `~/.codex` 凭据。VM 的 systemd-networkd 保留 sing-box 创建的策略路由规则，避免网卡重配置时清理这些规则。

私网放行范围为 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`，走宿主当前路由，包括已连接的私网 VPN。环回、链路本地、metadata、CGNAT 等地址仍被拦截。所有 53 端口 DNS 查询均在私网放行前由 guest sing-box 劫持并走代理 DoH，宿主守卫同样拦截私网 53 端口，局域网服务使用 IP 地址访问。私网访问支持单播 TCP/UDP；ICMP、广播和局域网自动发现不经过 SOCKS。

## 安装和使用

Linux 需要 KVM、libvirt、virt-install、xorriso、Python 3、curl、jq 和 SSH。宿主还需安装 Oh My Zsh 及 `zsh-autosuggestions`、`zsh-syntax-highlighting` 插件。macOS 仅支持 Apple Silicon，通过 Homebrew 安装依赖：

```bash
brew install python qemu sing-box xorriso
```

两种宿主都需要可用的 SOCKS5 `127.0.0.1:10811`。`config.local.json` 可设置实际端口、出口时区、VM 资源，以及可选的私网静态解析 `extra_hosts`（`{"hostname": "rfc1918-ip"}`）。

```bash
git clone https://github.com/pood1e/claude-code-sec-vm.git
cd claude-code-sec-vm
./claude-vm doctor
./claude-vm up
./claude-vm status
./claude-vm check
./claude-vm ssh
```

首次启动会下载并校验 Ubuntu Cloud Image 与 sing-box，在 VM 中安装 Claude Code，默认 effort 为 `max`。VM 默认 shell 为 zsh；初始化时从宿主复制 Oh My Zsh 和插件，启用 `robbyrussell` 主题及 `git`、`z`、`zsh-autosuggestions`、`zsh-syntax-highlighting`。`status` 显示 `ready` 后运行 `check`；进入 VM 后在项目目录执行 `claude`，按官方流程登录。项目代码在 VM 内通过 Git 获取。SSH 不转发宿主 SSH agent。

初始化会刷新 APT 索引、升级系统包，并安装 C/C++ 编译工具、CMake、Python pip/venv、Git LFS、ripgrep、fd、FFmpeg 和 Chromium 运行依赖。用户工具包含 Node.js LTS/npm、Go/gopls、uv、Helm、gh、glab、protoc、Buf、Protobuf/gRPC 代码生成插件，以及 Playwright Chromium headless shell。Linux x86_64 和 ARM64 的官方发行包版本及 SHA-256 固定在 `scripts/toolchains.json`；安装脚本为 `scripts/install_system_tools.sh` 和 `scripts/install_toolchains.py`。工具安装在 VM 用户目录，`npm -g` 使用 `~/.local`，Playwright 模块位于 `~/.local/share/claude-browser-tools`。系统升级后出现 `/var/run/reboot-required` 时，停止并重新启动 VM 以加载新内核。

Linux 宿主使用 `sftp -i runtime/id_ed25519 agent@10.231.71.2` 传文件；macOS 宿主使用 `sftp -P 10022 -i runtime/id_ed25519 agent@127.0.0.1`。

运行中的 VM 用 `./claude-vm stop` 关闭，再用 `./claude-vm start` 启动。macOS 宿主重启后需要运行 `start`。创建 VM 后修改 `config.local.json` 或 VM 内启动配置，需要运行 `./claude-vm rebuild --yes`；该命令会删除 VM 系统盘及工作数据，并从宿主重新打包 Oh My Zsh 和插件。`runtime/` 保存 SSH 私钥、镜像和生成配置，已被 Git 忽略。

## 隔离边界

VM 的 Claude Code 配置与全局环境（`/etc/environment`、`~/.zshenv`、`~/.claude/settings.json`）统一设置 `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`、`DISABLE_TELEMETRY=1`、`DISABLE_ERROR_REPORTING=1`、`DISABLE_AUTOUPDATER=1`、`DISABLE_FEEDBACK_COMMAND=1`、`CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1`、`CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL=1`、`ENABLE_CLAUDEAI_MCP_SERVERS=false`、`DO_NOT_TRACK=1` 与 `BUN_ENABLE_CRASH_REPORTING=0`，并禁用 Ubuntu 后台遥测与定时外联服务（`motd-news`、`apport`、`fwupd`、`ua-timer`、`snapd`、`apt-daily`、`unattended-upgrades` 等）。guest `sshd` 仅接受 `COLORTERM` 与 `NO_COLOR`，拒绝宿主透传 `LANG`/`LC_*`；系统字体不安装简体中文字体包。

macOS 后端使用 QEMU/HVF 的 ARM64 宿主 CPU，并通过 SMBIOS 对齐宿主硬件型号、使用非 QEMU MAC 与中性主机名 `workstation`，在初始化完成后移除引导 ISO（`./claude-vm stop && ./claude-vm start` 生效）。Linux 暴露虚拟 `EPYC-v4` CPU。必要的登录与模型 API 请求仍需联网，两者在内核/设备层仍可被识别为虚拟机；若通过宿主浏览器登录，浏览器不在隔离边界内。

实现依据：[Claude Code 安装](https://code.claude.com/docs/en/setup)、[数据使用](https://code.claude.com/docs/en/data-usage)、[libvirt 网络过滤](https://libvirt.org/formatnwfilter.html)、[QEMU 受限用户网络](https://www.qemu.org/docs/master/system/qemu-manpage.html)、[sing-box 路由规则](https://sing-box.sagernet.org/configuration/route/rule/)。
