"""QEMU process and monitor operations for the Apple Silicon backend."""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import socket
import subprocess
import time
from pathlib import Path

from render import MAC_BY_PLATFORM

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "runtime"
CACHE = RUN / "cache"
DISK = RUN / "claude-sandbox.qcow2"
SSH_PORT = 10022
PROXY_PORT = 10980
MAC = MAC_BY_PLATFORM["macos"]


def running() -> bool:
    try:
        pid = int((RUN / "qemu.pid").read_text())
        os.kill(pid, 0)
    except (ValueError, FileNotFoundError, ProcessLookupError):
        return False
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(1)
            connection.connect(str(RUN / "qmp.sock"))
            return bool(connection.recv(1))
    except OSError as exc:
        raise RuntimeError(f"QEMU PID {pid} exists but QMP is unavailable") from exc


def host_model() -> str:
    result = subprocess.run(
        ["sysctl", "-n", "hw.model"],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    model = result.stdout.strip() if result.returncode == 0 else ""
    return model or "Mac16,1"


def host_firmware_version() -> str:
    result = subprocess.run(
        ["ioreg", "-l", "-p", "IODeviceTree", "-r", "-n", "chosen", "-a"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode == 0:
        try:
            entries = plistlib.loads(result.stdout)
            if entries and isinstance(entries[0], dict):
                raw = entries[0].get("system-firmware-version")
                if isinstance(raw, bytes):
                    text = raw.decode("ascii", errors="ignore").strip("\x00 ").strip()
                    if "-" in text:
                        text = text.split("-", 1)[1]
                    if text:
                        return text
        except Exception:
            pass
    return "20457.41.3"


def sync_host_shares() -> list[tuple[str, Path, bool]]:
    home = Path.home()
    shares: list[tuple[str, Path, bool]] = []
    workspace = home / "workspace"
    if workspace.is_dir():
        shares.append(("host-workspace", workspace, False))
    skills = home / ".codex" / "skills"
    if skills.is_dir():
        shares.append(("host-skills", skills, True))
    agents = home / ".codex" / "AGENTS.md"
    if agents.is_file():
        stage_dir = RUN / "host-agents"
        stage_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        staged = stage_dir / "AGENTS.md"
        src_stat = agents.stat()
        need_refresh = True
        if staged.is_file():
            dst_stat = staged.stat()
            if dst_stat.st_dev == src_stat.st_dev and dst_stat.st_ino == src_stat.st_ino:
                need_refresh = False
        if need_refresh:
            tmp = stage_dir / ".AGENTS.md.tmp"
            tmp.unlink(missing_ok=True)
            try:
                os.link(agents, tmp)
            except OSError:
                shutil.copy2(agents, tmp)
            tmp.replace(staged)
        shares.append(("host-agents", stage_dir, True))
    auth = home / ".local" / "share" / "claude-sandbox" / "auth"
    if auth.is_dir():
        shares.append(("host-auth", auth, True))
    return shares


def smbios_escape(value: str) -> str:
    return value.replace(",", ",,")


def command(cfg: dict, code: Path, attach_bootstrap: bool = True) -> list[str]:
    model = smbios_escape(host_model())
    firmware_version = smbios_escape(host_firmware_version())
    shares = sync_host_shares()
    args = [
        "qemu-system-aarch64",
        "-name",
        "claude-sandbox",
        "-M",
        "virt,accel=hvf",
        "-cpu",
        "host",
        "-nodefaults",
        "-smp",
        str(cfg["vcpus"]),
        "-m",
        str(cfg["memory_mib"]),
        "-smbios",
        f"type=0,vendor=Apple Inc.,version={firmware_version},date=10/12/2026",
        "-smbios",
        f"type=1,manufacturer=Apple Inc.,product={model},version=1.0,family=Mac",
        "-smbios",
        f"type=2,manufacturer=Apple Inc.,product={model},version=1.0",
        "-smbios",
        "type=3,manufacturer=Apple Inc.,version=1.0",
        "-display",
        "none",
        "-serial",
        f"file:{RUN / 'console.log'}",
        "-monitor",
        "none",
        "-qmp",
        f"unix:{RUN / 'qmp.sock'},server=on,wait=off",
        "-daemonize",
        "-pidfile",
        str(RUN / "qemu.pid"),
        "-drive",
        f"if=pflash,format=raw,readonly=on,file={code}",
        "-drive",
        f"if=pflash,format=raw,file={RUN / 'uefi-vars.fd'}",
        "-drive",
        f"if=none,id=disk,format=qcow2,file={DISK}",
        "-device",
        "virtio-blk-pci,drive=disk",
    ]
    if attach_bootstrap:
        args.extend(
            [
                "-drive",
                f"if=none,id=tools,format=raw,readonly=on,file={CACHE / 'tools.iso'}",
                "-device",
                "virtio-blk-pci,drive=tools",
                "-drive",
                f"if=none,id=seed,format=raw,readonly=on,file={CACHE / 'seed.iso'}",
                "-device",
                "virtio-blk-pci,drive=seed",
            ]
        )
    for tag, path, readonly in shares:
        fsdev_id = tag.replace("-", "_")
        fsdev = f"local,id={fsdev_id},path={smbios_escape(str(path))},security_model=none"
        if readonly:
            fsdev += ",readonly=on"
        args.extend(
            [
                "-fsdev",
                fsdev,
                "-device",
                f"virtio-9p-pci,fsdev={fsdev_id},mount_tag={tag}",
            ]
        )
    args.extend(
        [
            "-netdev",
            (
                "user,id=net0,restrict=on,ipv6=off,"
                f"hostfwd=tcp:127.0.0.1:{SSH_PORT}-10.0.2.15:22,"
                f"guestfwd=tcp:10.0.2.100:{PROXY_PORT}-cmd:nc 127.0.0.1 {PROXY_PORT}"
            ),
            "-device",
            f"virtio-net-pci,netdev=net0,mac={MAC}",
        ]
    )
    return args


def qmp(command_name: str) -> None:
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(5)
        connection.connect(str(RUN / "qmp.sock"))
        with connection.makefile("rwb") as channel:
            channel.readline()
            for request in ("qmp_capabilities", command_name):
                channel.write(json.dumps({"execute": request}).encode() + b"\n")
                channel.flush()
                while True:
                    response = json.loads(channel.readline())
                    if "error" in response:
                        raise RuntimeError(str(response["error"]))
                    if "return" in response:
                        break


def stop() -> None:
    if not running():
        print("VM already stopped")
        return
    qmp("system_powerdown")
    for _ in range(60):
        if not running():
            print("VM stopped")
            return
        time.sleep(1)
    raise RuntimeError("VM did not shut down; inspect the guest before retrying")
