#!/bin/bash
# Spusť na Unraidu ve složce se zdrojákem: sestaví obraz a nainstaluje šablonu.
#   bash unraid/build.sh
set -euo pipefail
cd "$(dirname "$0")/.."

docker build -t watch-scrobbler:latest .

TEMPLATES=/boot/config/plugins/dockerMan/templates-user
mkdir -p "$TEMPLATES"
cp unraid/watch-scrobbler.xml "$TEMPLATES/my-watch-scrobbler.xml"

mkdir -p /mnt/user/appdata/watch-scrobbler/state
if [ ! -f /mnt/user/appdata/watch-scrobbler/config.yaml ]; then
  cp config.example.yaml /mnt/user/appdata/watch-scrobbler/config.yaml
fi

echo "Hotovo. Docker → Add Container → Template: watch-scrobbler"
