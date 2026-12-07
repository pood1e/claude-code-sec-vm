#!/usr/bin/env bash
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=l

apt-get -o APT::Update::Error-Mode=any update
apt-get install -y --no-install-recommends \
  ca-certificates curl git git-lfs jq openssh-server zsh bindfs \
  build-essential cmake ninja-build pkgconf python3-pip python3-venv \
  ripgrep fd-find fzf zip unzip xz-utils zstd rsync tmux tree file less \
  lsof psmisc dnsutils iputils-ping ffmpeg \
  xvfb fonts-noto-color-emoji fonts-unifont libfontconfig1 libfreetype6 \
  xfonts-cyrillic xfonts-scalable fonts-liberation fonts-ipafont-gothic \
  fonts-tlwg-loma-otf fonts-freefont-ttf \
  libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 \
  libcairo2 libcups2t64 libdbus-1-3 libdrm2 libgbm1 libglib2.0-0t64 \
  libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 libxcomposite1 \
  libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2
apt-get -y --no-remove \
  -o Dpkg::Options::=--force-confold \
  -o APT::Get::Always-Include-Phased-Updates=true full-upgrade
apt-get clean

if [[ -f /etc/default/motd-news ]]; then
  sed -i 's/^ENABLED=.*/ENABLED=0/' /etc/default/motd-news
fi
if [[ -f /etc/default/apport ]]; then
  sed -i 's/^enabled=.*/enabled=0/' /etc/default/apport
fi
cat >/etc/apt/apt.conf.d/20auto-upgrades <<'CONF'
APT::Periodic::Update-Package-Lists "0";
APT::Periodic::Unattended-Upgrade "0";
CONF
chmod -x \
  /etc/update-motd.d/50-motd-news \
  /etc/update-motd.d/85-fwupd \
  /etc/update-motd.d/91-contract-ua-esm-status 2>/dev/null || true
if command -v pro >/dev/null 2>&1; then
  pro config set apt_news=false >/dev/null 2>&1 || true
fi
for unit in \
  motd-news.timer motd-news.service \
  apport.service apport-autoreport.timer apport-autoreport.service \
  fwupd-refresh.timer fwupd-refresh.service fwupd.service \
  ua-timer.timer ua-timer.service esm-cache.service apt-news.service \
  snapd.socket snapd.service snapd.snap-repair.timer snapd.snap-repair.service snapd.seeded.service \
  update-notifier-download.timer update-notifier-motd.timer \
  apt-daily.timer apt-daily.service apt-daily-upgrade.timer apt-daily-upgrade.service \
  unattended-upgrades.service \
  ModemManager.service; do
  if systemctl cat "$unit" >/dev/null 2>&1; then
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
    systemctl mask "$unit" >/dev/null 2>&1 || true
  fi
done

systemctl disable --now systemd-resolved
rm -f /etc/resolv.conf
printf 'nameserver 172.19.0.2\noptions timeout:2 attempts:2\n' >/etc/resolv.conf
systemctl is-active --quiet claude-sandbox-net.service
dpkg --audit
touch /var/lib/claude-sandbox-system-tools-ready
