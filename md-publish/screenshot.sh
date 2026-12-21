#!/usr/bin/env bash
# Generic wrapper around Microsoft's playwright-cli for high-resolution
# web screenshots (product pages, GitHub, papers, posts).
#
# Install:  npm i -g @playwright/cli@latest && playwright-cli install-browser chromium
# Usage:    ./screenshot.sh -s=shot open https://example.com
#           ./screenshot.sh -s=shot screenshot --hires --filename 01_page.png
#           ./screenshot.sh -s=shot close
#
# Environment overrides:
#   PLAYWRIGHT_CLI   path to the playwright-cli binary (default: from PATH)
#   PW_CONFIG        path to a playwright-cli config JSON (optional; use it to
#                    set viewport, deviceScaleFactor, executablePath, proxy…)
set -euo pipefail
BIN="${PLAYWRIGHT_CLI:-playwright-cli}"
if [ -n "${PW_CONFIG:-}" ]; then
  # --config is only accepted by `open`; other commands reuse the session.
  if [ "${2:-}" = "open" ] || [ "${1:-}" = "open" ]; then
    exec "$BIN" "$@" --config "$PW_CONFIG"
  fi
fi
exec "$BIN" "$@"
