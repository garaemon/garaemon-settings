#!/bin/bash
# Exposes the babeldoc assets baked into /opt/babeldoc-assets under the
# writable babeldoc cache in $HOME. babeldoc writes its translation cache
# next to the assets, so the cache directory itself must stay writable;
# only the individual asset files are symlinked to the read-only copy.

set -euo pipefail

readonly BAKED_ASSETS_DIR="/opt/babeldoc-assets"
readonly CACHE_DIR="${HOME}/.cache/babeldoc"

link_baked_assets() {
  local source_file
  local relative_path
  while IFS= read -r -d '' source_file; do
    relative_path="${source_file#"${BAKED_ASSETS_DIR}/"}"
    mkdir -p "$(dirname "${CACHE_DIR}/${relative_path}")"
    ln -sf "${source_file}" "${CACHE_DIR}/${relative_path}"
  done < <(find "${BAKED_ASSETS_DIR}" -type f -print0)
}

link_baked_assets
