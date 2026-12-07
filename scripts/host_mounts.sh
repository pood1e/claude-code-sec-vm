#!/usr/bin/env bash
set -euo pipefail

has_tag() {
  local tag=$1 file
  for file in /sys/bus/virtio/drivers/9pnet_virtio/*/mount_tag; do
    [[ -r "$file" ]] || continue
    if [[ "$(tr -d '\0' <"$file")" == "$tag" ]]; then
      return 0
    fi
  done
  return 1
}

mount_share() {
  local tag=$1 raw=$2 target=$3 mode=$4
  has_tag "$tag" || return 0
  if ! mountpoint -q "$raw"; then
    install -d -m 0700 -o root -g root /run/host-mounts "$raw"
    if [[ "$mode" == ro ]]; then
      mount -t 9p -o trans=virtio,version=9p2000.L,msize=1048576,ro,cache=mmap "$tag" "$raw"
    else
      mount -t 9p -o trans=virtio,version=9p2000.L,msize=1048576,cache=mmap "$tag" "$raw"
    fi
  fi
  if ! mountpoint -q "$target"; then
    install -d -m 0755 -o agent -g agent "$target"
    if [[ "$mode" == ro ]]; then
      bindfs --force-user=agent --force-group=agent --chown-ignore --chgrp-ignore --xattr-none \
        -o ro,allow_other "$raw" "$target"
    else
      bindfs --force-user=agent --force-group=agent --chown-ignore --chgrp-ignore --xattr-none \
        -o allow_other "$raw" "$target"
    fi
  fi
}

unmount_path() {
  local target=$1
  if mountpoint -q "$target"; then
    umount "$target" || umount -l "$target"
  fi
}

sync_auth_dir() {
  local src=$1 dst=$2
  [[ -d "$src" ]] || return 0
  install -d -m 0700 -o agent -g agent "$dst"
  cp -a "$src"/. "$dst"/
  chown -R agent:agent "$dst"
  chmod 0700 "$dst"
  find "$dst" -type f -exec chmod 0600 {} +
}

case "${1:-start}" in
  start)
    modprobe 9pnet_virtio 2>/dev/null || true
    modprobe 9p 2>/dev/null || true
    udevadm settle --timeout=5 2>/dev/null || true
    install -d -m 0700 -o agent -g agent /home/agent/.claude
    install -d -m 0755 -o agent -g agent /home/agent/.config /home/agent/.local /home/agent/.local/share
    mount_share host-workspace /run/host-mounts/workspace /home/agent/workspace rw
    mount_share host-skills /run/host-mounts/skills /home/agent/.claude/skills ro
    mount_share host-agents /run/host-mounts/agents /home/agent/.local/share/host-agents ro
    if has_tag host-auth; then
      if ! mountpoint -q /run/host-mounts/auth; then
        install -d -m 0700 -o root -g root /run/host-mounts /run/host-mounts/auth
        mount -t 9p -o trans=virtio,version=9p2000.L,msize=1048576,ro,cache=mmap host-auth /run/host-mounts/auth
      fi
      sync_auth_dir /run/host-mounts/auth/gh /home/agent/.config/gh
      sync_auth_dir /run/host-mounts/auth/glab-cli /home/agent/.config/glab-cli
    fi
    if [[ -f /home/agent/.local/share/host-agents/AGENTS.md ]]; then
      ln -sfn /home/agent/.local/share/host-agents/AGENTS.md /home/agent/.claude/CLAUDE.md
      chown -h agent:agent /home/agent/.claude/CLAUDE.md
    fi
    ;;
  stop)
    unmount_path /home/agent/workspace
    unmount_path /home/agent/.claude/skills
    unmount_path /home/agent/.local/share/host-agents
    unmount_path /run/host-mounts/workspace
    unmount_path /run/host-mounts/skills
    unmount_path /run/host-mounts/agents
    unmount_path /run/host-mounts/auth
    ;;
  *)
    printf 'usage: %s {start|stop}\n' "$0" >&2
    exit 2
    ;;
esac
