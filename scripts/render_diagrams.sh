#!/usr/bin/env bash
# Renders docs/diagrams/*.mmd to the SVGs the site shows under "How it works" (one light, one dark each).
# The same sources are embedded in README.md, where GitHub renders them itself.
#
#   CHROME="C:/Program Files/Google/Chrome/Application/chrome.exe" scripts/render_diagrams.sh
#
# CHROME is any Chrome or Chromium binary; without it, mermaid-cli downloads its own.
set -euo pipefail
cd "$(dirname "$0")/.."
config="$(mktemp)"
if [ -n "${CHROME:-}" ]; then
  export PUPPETEER_SKIP_DOWNLOAD=1 PUPPETEER_EXECUTABLE_PATH="$CHROME"
  printf '{ "executablePath": "%s", "args": ["--no-sandbox"] }' "$CHROME" > "$config"
else
  printf '{ "args": ["--no-sandbox"] }' > "$config"
fi
mkdir -p web/diagrams
for source in docs/diagrams/*.mmd; do
  name="$(basename "$source" .mmd)"
  for theme in light dark; do
    npx -y -p @mermaid-js/mermaid-cli mmdc -q -p "$config" -c "docs/diagrams/theme.$theme.json" -b transparent \
      -I "diagram-$name-$theme" -i "$source" -o "web/diagrams/$name.$theme.svg"
    echo "web/diagrams/$name.$theme.svg"
  done
done
rm -f "$config"
