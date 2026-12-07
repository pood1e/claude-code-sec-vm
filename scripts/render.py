"""Render the VM and proxy configuration from one validated local config."""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import shutil
import sys
from pathlib import Path
from zoneinfo import available_timezones

from shell_assets import shell_source, stage_shell

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
GATEWAY = "10.231.71.1"
GUEST = "10.231.71.2"
MACOS_PROXY = "10.0.2.100"
MAC_BY_PLATFORM = {
    "linux": "d4:5d:64:71:00:02",
    "macos": "a4:83:e7:71:00:02",
}
HOSTNAME = "workstation"
INSTANCE_ID = "workstation-001"
GECOS = "Developer"
PROXY_PORT = 10980
TELEMETRY_ENV = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_FEEDBACK_COMMAND": "1",
    "CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY": "1",
    "CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL": "1",
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    "DO_NOT_TRACK": "1",
    "BUN_ENABLE_CRASH_REPORTING": "0",
}
PRIVATE = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
BLOCKED = [
    "0.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "192.0.0.0/24",
    "192.0.2.0/24",
    "198.18.0.0/15",
    "198.51.100.0/24",
    "203.0.113.0/24",
    "224.0.0.0/4",
    "240.0.0.0/4",
]

PRIVATE_NETS = [ipaddress.IPv4Network(cidr) for cidr in PRIVATE]
HOSTNAME_RE = re.compile(
    r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$"
)


def config() -> dict[str, object]:
    path = ROOT / "config.local.json"
    data = json.loads(
        path.read_text() if path.exists() else (ROOT / "config.example.json").read_text()
    )
    required = {"upstream_socks_port", "timezone", "memory_mib", "vcpus", "disk_gib"}
    allowed = required | {"extra_hosts"}
    if not required.issubset(data) or not set(data).issubset(allowed):
        raise ValueError(
            f"config keys must be {', '.join(sorted(required))} (optional: extra_hosts)"
        )
    for key, low, high in (
        ("upstream_socks_port", 1, 65535),
        ("memory_mib", 4096, 32768),
        ("vcpus", 1, 16),
        ("disk_gib", 20, 256),
    ):
        if type(data[key]) is not int or not low <= data[key] <= high:
            raise ValueError(f"{key} must be an integer in [{low}, {high}]")
    if not isinstance(data["timezone"], str) or data["timezone"] not in available_timezones():
        raise ValueError("timezone must be an IANA timezone")
    extra_hosts = data.get("extra_hosts", {})
    if not isinstance(extra_hosts, dict):
        raise ValueError("extra_hosts must be an object mapping hostname to RFC1918 IPv4")
    for host, ip in extra_hosts.items():
        if not isinstance(host, str) or not HOSTNAME_RE.match(host) or len(host) > 253:
            raise ValueError(f"invalid extra_hosts hostname: {host!r}")
        if not isinstance(ip, str):
            raise ValueError(f"invalid extra_hosts IP for {host}: {ip!r}")
        try:
            addr = ipaddress.IPv4Address(ip)
        except ipaddress.AddressValueError as exc:
            raise ValueError(f"invalid IPv4 address for {host}: {ip!r}") from exc
        if not any(addr in net for net in PRIVATE_NETS):
            raise ValueError(f"extra_hosts IP for {host} must be RFC1918 private: {ip}")
    data["extra_hosts"] = extra_hosts
    return data


def put(path: Path, content: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(mode)


def json_file(path: Path, value: dict) -> None:
    put(path, json.dumps(value, indent=2) + "\n")


def host_proxy(port: int, listen: str) -> dict:
    return {
        "log": {"level": "warn"},
        "dns": {
            "servers": [
                {
                    "type": "https",
                    "tag": "doh",
                    "server": "1.1.1.1",
                    "detour": "upstream",
                }
            ],
            "final": "doh",
            "strategy": "ipv4_only",
        },
        "inbounds": [
            {
                "type": "socks",
                "tag": "guest",
                "listen": listen,
                "listen_port": PROXY_PORT,
            }
        ],
        "outbounds": [
            {
                "type": "socks",
                "tag": "upstream",
                "server": "127.0.0.1",
                "server_port": port,
                "version": "5",
            },
            {"type": "direct", "tag": "private"},
            {"type": "block", "tag": "block"},
        ],
        "route": {
            "rules": [
                {
                    "domain_suffix": [
                        ".localhost",
                        ".local",
                        ".internal",
                        ".home.arpa",
                    ],
                    "outbound": "block",
                },
                {"action": "resolve", "strategy": "ipv4_only"},
                {"ip_version": 6, "outbound": "block"},
                {"ip_cidr": BLOCKED, "outbound": "block"},
                {"ip_cidr": PRIVATE, "port": 53, "outbound": "block"},
                {"ip_cidr": PRIVATE, "outbound": "private"},
            ],
            "final": "upstream",
        },
    }


def guest_proxy(proxy: str, udp_over_tcp: bool = False) -> dict:
    outbound = {
        "type": "socks",
        "tag": "host",
        "server": proxy,
        "server_port": PROXY_PORT,
        "version": "5",
    }
    if udp_over_tcp:
        outbound["udp_over_tcp"] = True
    return {
        "log": {"level": "warn"},
        "dns": {
            "servers": [{"type": "https", "tag": "doh", "server": "1.1.1.1", "detour": "host"}],
            "final": "doh",
            "strategy": "ipv4_only",
        },
        "inbounds": [
            {
                "type": "tun",
                "tag": "tun",
                "interface_name": "tun0",
                "address": ["172.19.0.1/30"],
                "dns_address": ["172.19.0.2"],
                "auto_route": True,
                "auto_redirect": True,
                "strict_route": True,
                "route_exclude_address": [f"{proxy}/32"],
            }
        ],
        "outbounds": [outbound],
        "route": {
            "auto_detect_interface": True,
            "rules": [
                {"port": 53, "action": "hijack-dns"},
                {"ip_cidr": PRIVATE, "outbound": "host"},
                {"ip_version": 6, "action": "reject"},
                {"ip_cidr": BLOCKED, "action": "reject"},
            ],
            "final": "host",
        },
    }


def render_network(mac: str) -> str:
    return f"""<network>
  <name>claude-sandbox-net</name>
  <bridge name='virbr-claude' stp='on' delay='0'/>
  <ip address='{GATEWAY}' netmask='255.255.255.0'>
    <dhcp><host mac='{mac}' name='{HOSTNAME}' ip='{GUEST}'/></dhcp>
  </ip>
</network>
"""


def render_filter() -> str:
    return f"""<filter name='claude-sandbox-egress' chain='root'>
  <filterref filter='clean-traffic'/>
  <rule action='accept' direction='out' priority='-400'>
    <udp srcportstart='68' dstportstart='67'/>
  </rule>
  <rule action='accept' direction='in' priority='-400'>
    <udp srcportstart='67' dstportstart='68'/>
  </rule>
  <rule action='accept' direction='inout' priority='-300'>
    <all state='ESTABLISHED,RELATED'/>
  </rule>
  <rule action='accept' direction='out' priority='-200'>
    <tcp dstipaddr='{GATEWAY}' dstportstart='{PROXY_PORT}' state='NEW'/>
  </rule>
  <rule action='accept' direction='out' priority='-200'>
    <udp dstipaddr='{GATEWAY}' dstportstart='{PROXY_PORT}' state='NEW'/>
  </rule>
  <rule action='accept' direction='in' priority='-200'>
    <tcp srcipaddr='{GATEWAY}' dstportstart='22' state='NEW'/>
  </rule>
  <rule action='drop' direction='inout' priority='1000'><all/></rule>
</filter>
"""


def render_user_data(key: str) -> str:
    if not key.startswith("ssh-ed25519 ") or "\n" in key:
        raise ValueError("runtime/id_ed25519.pub must contain one Ed25519 key")
    return f"""#cloud-config
hostname: {HOSTNAME}
manage_etc_hosts: true
ssh_pwauth: false
disable_root: true
users:
  - name: agent
    gecos: {GECOS}
    shell: /bin/bash
    lock_passwd: true
    ssh_authorized_keys:
      - {json.dumps(key)}
runcmd:
  - [bash, -lc, "mkdir -p /mnt/claude-tools && mount -L CLAUDETOOLS /mnt/claude-tools && bash /mnt/claude-tools/bootstrap.sh && (umount /mnt/claude-tools || umount -l /mnt/claude-tools) && rmdir /mnt/claude-tools 2>/dev/null || true; rm -f /tmp/claude-install.sh"]
"""


def render_bootstrap(timezone: str, extra_hosts: dict[str, str] | None = None) -> str:
    settings_json = json.dumps(
        {
            "autoUpdatesChannel": "stable",
            "env": {
                "CLAUDE_CODE_EFFORT_LEVEL": "max",
                **TELEMETRY_ENV,
            },
            "skipWebFetchPreflight": True,
        },
        indent=2,
    )
    env_lines = "\n".join(f"{key}={value}" for key, value in TELEMETRY_ENV.items())
    hosts_block = ""
    if extra_hosts:
        host_lines = "\n".join(f"{ip} {host}" for host, ip in sorted(extra_hosts.items()))
        hosts_block = (
            "for hosts_file in /etc/hosts /etc/cloud/templates/hosts.debian.tmpl; do\n"
            "  if [[ -f \"$hosts_file\" ]]; then\n"
            "    cat >>\"$hosts_file\" <<'HOSTS'\n"
            f"{host_lines}\n"
            "HOSTS\n"
            "  fi\n"
            "done\n"
        )
    return f"""#!/usr/bin/env bash
set -euo pipefail
{hosts_block}install -m 0755 /mnt/claude-tools/sing-box /usr/local/bin/sing-box
install -D -m 0644 /mnt/claude-tools/guest.json /etc/claude-sandbox/sing-box.json
install -D -m 0644 /mnt/claude-tools/guest.service /etc/systemd/system/claude-sandbox-net.service
install -D -m 0755 /mnt/claude-tools/host_mounts.sh /usr/local/libexec/claude-sandbox-mounts.sh
install -D -m 0644 /mnt/claude-tools/host-mounts.service /etc/systemd/system/claude-sandbox-mounts.service
install -d -m 0755 /etc/systemd/networkd.conf.d
cat >/etc/systemd/networkd.conf.d/90-claude-sandbox.conf <<'CONF'
[Network]
ManageForeignRoutingPolicyRules=no
CONF
systemctl restart systemd-networkd
timedatectl set-timezone {timezone}
systemctl disable --now systemd-resolved
rm -f /etc/resolv.conf
printf 'nameserver 172.19.0.2\\noptions timeout:2 attempts:2\\n' >/etc/resolv.conf
systemctl daemon-reload
sing-box check -c /etc/claude-sandbox/sing-box.json
systemctl enable --now claude-sandbox-net.service
bash /mnt/claude-tools/install_system_tools.sh
sed -i '/^[[:space:]]*AcceptEnv[[:space:]]/d' /etc/ssh/sshd_config
install -d -m 0755 /etc/ssh/sshd_config.d
cat >/etc/ssh/sshd_config.d/90-claude-sandbox.conf <<'CONF'
AcceptEnv COLORTERM NO_COLOR
CONF
sshd -t
systemctl enable --now ssh
systemctl reload-or-restart ssh
cp -a /mnt/claude-tools/oh-my-zsh /home/agent/.oh-my-zsh
install -m 0644 -o agent -g agent /mnt/claude-tools/zshrc /home/agent/.zshrc
install -m 0644 -o agent -g agent /mnt/claude-tools/zshenv /home/agent/.zshenv
chown -R agent:agent /home/agent/.oh-my-zsh
for rc in /home/agent/.profile /home/agent/.bashrc; do
  printf '\\nexport PATH="$HOME/.local/bin:$PATH"\\n' >>"$rc"
  chown agent:agent "$rc"
done
runuser -u agent -- env HOME=/home/agent PATH=/home/agent/.local/bin:$PATH python3 /mnt/claude-tools/install_toolchains.py
install -d -m 0700 -o agent -g agent /home/agent/.claude
cat >/home/agent/.claude/settings.json <<'JSON'
{settings_json}
JSON
chown agent:agent /home/agent/.claude/settings.json
chmod 0600 /home/agent/.claude/settings.json
systemctl daemon-reload
systemctl enable --now claude-sandbox-mounts.service
curl -fsSL https://claude.ai/install.sh -o /tmp/claude-install.sh
chmod 0755 /tmp/claude-install.sh
runuser -u agent -- bash -lc 'bash /tmp/claude-install.sh stable'
runuser -u agent -- /home/agent/.local/bin/claude --version
cat >>/etc/environment <<'ENV'
{env_lines}
ENV
usermod --shell /usr/bin/zsh agent
touch /var/lib/claude-sandbox-ready
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--platform", choices=("linux", "macos"), default="linux")
    parser.add_argument("--validate", action="store_true")
    args = parser.parse_args()
    cfg = config()
    source = shell_source()
    if args.validate:
        return
    key = (RUNTIME / "id_ed25519.pub").read_text().strip()
    mac = MAC_BY_PLATFORM[args.platform]
    if args.platform == "linux":
        put(RUNTIME / "network.xml", render_network(mac))
        put(RUNTIME / "filter.xml", render_filter())
    else:
        json_file(
            RUNTIME / "seed" / "network-config",
            {
                "version": 2,
                "ethernets": {
                    "isolated": {
                        "match": {"macaddress": mac},
                        "dhcp4": True,
                        "dhcp6": False,
                        "optional": True,
                    }
                },
            },
        )
    listen, proxy = (GATEWAY, GATEWAY) if args.platform == "linux" else ("127.0.0.1", MACOS_PROXY)
    json_file(RUNTIME / "host.json", host_proxy(cfg["upstream_socks_port"], listen))
    json_file(RUNTIME / "iso" / "guest.json", guest_proxy(proxy, args.platform == "macos"))
    put(RUNTIME / "user-data", render_user_data(key), 0o600)
    put(RUNTIME / "seed" / "user-data", render_user_data(key), 0o600)
    put(
        RUNTIME / "seed" / "meta-data",
        f"instance-id: {INSTANCE_ID}\nlocal-hostname: {HOSTNAME}\n",
    )
    put(
        RUNTIME / "iso" / "bootstrap.sh",
        render_bootstrap(cfg["timezone"], cfg.get("extra_hosts")),
        0o755,
    )
    for name in ("install_system_tools.sh", "install_toolchains.py", "toolchains.json", "host_mounts.sh"):
        shutil.copyfile(ROOT / "scripts" / name, RUNTIME / "iso" / name)
    (RUNTIME / "iso" / "host_mounts.sh").chmod(0o755)
    shutil.copytree(
        ROOT / "scripts" / "browser-tools",
        RUNTIME / "iso" / "browser-tools",
        ignore=shutil.ignore_patterns("node_modules"),
        dirs_exist_ok=True,
    )
    stage_shell(source, RUNTIME / "iso", TELEMETRY_ENV)
    put(
        RUNTIME / "iso" / "host-mounts.service",
        """[Unit]
Description=Claude sandbox host 9p mounts
After=local-fs.target
Before=ssh.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/libexec/claude-sandbox-mounts.sh start
ExecStop=/usr/local/libexec/claude-sandbox-mounts.sh stop

[Install]
WantedBy=multi-user.target
""",
    )
    put(
        RUNTIME / "iso" / "guest.service",
        """[Unit]
Description=Claude sandbox guest tunnel
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/sing-box run -c /etc/claude-sandbox/sing-box.json
Restart=always
RestartSec=3
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW

[Install]
WantedBy=multi-user.target
""",
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.exit(str(exc))
