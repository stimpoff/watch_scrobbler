#!/bin/bash
# Záložní cesta bez GitHubu: sestaví obraz přímo na Unraidu a nainstaluje šablonu.
# Běžně ho nepotřebuješ, obraz staví GitHub Actions (viz README → Unraid).
#   bash unraid/build.sh
# Obraz dostane stejné jméno jako v šabloně, takže kontejner se nemusí přenastavovat.
# Pozor: tlačítko Update v Unraidu ho pak přepíše obrazem z ghcr.io.
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=$(sed -n 's:.*<Repository>\(.*\)</Repository>.*:\1:p' unraid/watch-scrobbler.xml)
docker build -t "$IMAGE" .

TEMPLATES=/boot/config/plugins/dockerMan/templates-user
mkdir -p "$TEMPLATES"
cp unraid/watch-scrobbler.xml "$TEMPLATES/my-watch-scrobbler.xml"

mkdir -p /mnt/user/appdata/watch-scrobbler/state
if [ ! -f /mnt/user/appdata/watch-scrobbler/config.yaml ]; then
  cp config.example.yaml /mnt/user/appdata/watch-scrobbler/config.yaml
fi

echo "Hotovo ($IMAGE). Docker → Add Container → Template: watch-scrobbler"
