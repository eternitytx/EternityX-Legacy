#!/bin/zsh -f
# Only pass the Beta settings. Do not inherit credentials or other Recall instances.
set -eu
cd "${0:A:h}"
exec /usr/bin/env -i HOME="$HOME" LANG=en_US.UTF-8 PATH=/usr/bin:/bin:/usr/sbin:/sbin \
  RECALL_PROFILE="${RECALL_PROFILE:-$HOME/Library/Application Support/Recall Beta}" \
  RECALL_BUILD_CACHE="${RECALL_BUILD_CACHE:-$HOME/Downloads/Cache/Recall-Beta}" \
  RECALL_FLASH_URL="${RECALL_FLASH_URL:-}" \
  RECALL_FLASH_MODEL="${RECALL_FLASH_MODEL:-}" \
  RECALL_ASTRA_URL="${RECALL_ASTRA_URL:-}" \
  RECALL_ASTRA_MODEL="${RECALL_ASTRA_MODEL:-}" \
  RECALL_REDACT_NAMES="${RECALL_REDACT_NAMES:-}" \
  RECALL_OWNER="${RECALL_OWNER:-}" \
  RECALL_PROJECT="${RECALL_PROJECT:-}" \
  RECALL_PORT="${RECALL_BETA_PORT:-19745}" /bin/zsh -f scripts/mac.sh
