#!/usr/bin/env python3
"""Install checksum-pinned Linux development tools in the agent's home."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
HOME = Path.home()
BIN = HOME / ".local/bin"
PREFIX = HOME / ".local/share/claude-toolchains"
CACHE = HOME / ".cache/claude-toolchains"
MACHINE = platform.machine()
GO_TOOLS = (
    "golang.org/x/tools/gopls@v0.24.0",
    "google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.12",
    "google.golang.org/grpc/cmd/protoc-gen-go-grpc@v1.6.2",
)


def run(*args: object, **kwargs: object) -> None:
    subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def link(source: Path, destination: Path) -> None:
    if destination.exists() and not destination.is_symlink():
        raise FileExistsError(f"refusing to overwrite {destination}")
    destination.unlink(missing_ok=True)
    destination.symlink_to(source)


def install(item: tuple[str, dict]) -> None:
    name, tool = item
    asset = tool["assets"][MACHINE]
    target = PREFIX / f"{name}-{tool['version']}"
    marker = target / ".sha256"
    if not marker.exists() or marker.read_text().strip() != asset["sha256"]:
        archive = CACHE / asset["url"].rsplit("/", 1)[1]
        if not archive.exists() or digest(archive) != asset["sha256"]:
            partial = archive.with_suffix(archive.suffix + ".part")
            run(
                "curl",
                "-fsSL",
                "--retry",
                "3",
                "--connect-timeout",
                "15",
                "--max-time",
                "600",
                asset["url"],
                "-o",
                partial,
            )
            if digest(partial) != asset["sha256"]:
                partial.unlink()
                raise ValueError(f"checksum mismatch: {name}")
            partial.replace(archive)
        with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=PREFIX) as temporary:
            staging = Path(temporary) / "tree"
            staging.mkdir()
            if archive.suffix == ".zip":
                with zipfile.ZipFile(archive) as package:
                    package.extractall(staging)
            else:
                with tarfile.open(archive) as package:
                    package.extractall(staging, filter="data")
            for binary in tool["binaries"]:
                executable = staging / asset["root"] / binary
                executable.chmod(executable.stat().st_mode | 0o111)
            (staging / ".sha256").write_text(asset["sha256"] + "\n")
            if target.exists():
                shutil.rmtree(target)
            staging.rename(target)
    for binary in tool["binaries"]:
        link(target / asset["root"] / binary, BIN / Path(binary).name)
    print(f"installed {name} {tool['version']}", flush=True)


def main() -> None:
    if platform.system() != "Linux" or MACHINE not in ("aarch64", "x86_64"):
        raise RuntimeError("toolchains require Linux aarch64 or x86_64")
    if os.geteuid() == 0:
        raise RuntimeError("run the toolchain installer as agent")
    for directory in (BIN, PREFIX, CACHE):
        directory.mkdir(parents=True, exist_ok=True)
    os.environ["PATH"] = str(BIN) + os.pathsep + os.environ["PATH"]
    tools = json.loads((SOURCE / "toolchains.json").read_text())
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(install, tools.items()))
    run(BIN / "npm", "config", "set", "prefix", HOME / ".local")
    for module in GO_TOOLS:
        run(BIN / "go", "install", module, env={**os.environ, "GOBIN": str(BIN)})
    run("git-lfs", "install", "--skip-repo")
    link(Path("/usr/bin/fdfind"), BIN / "fd")

    browser = HOME / ".local/share/claude-browser-tools"
    browser.mkdir(parents=True, exist_ok=True)
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(SOURCE / "browser-tools" / name, browser / name)
    run(BIN / "npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund", cwd=browser)
    playwright = browser / "node_modules/.bin/playwright"
    run(playwright, "install", "--only-shell", "--no-remove", "chromium")
    link(playwright, BIN / "playwright")


if __name__ == "__main__":
    main()
