#!/usr/bin/env bash
# Makes the PNG files of the integration from the symbols in docs/brand, which are copies of those in lumicore-spec
# (product/logo/svg). The symbol is in the middle of a transparent square. Needs rsvg-convert (librsvg).
set -euo pipefail
cd "$(dirname "$0")/.."

brand=custom_components/lumicore/brand
mkdir -p "$brand"

# icon <svg> <png> <size>. The symbol is as high as the square, and 36 wide for a height of 49.
icon() {
  local left
  left=$(awk -v size="$3" 'BEGIN { printf "%.3f", size * (1 - 36 / 49) / 2 }')
  rsvg-convert --page-width "$3" --page-height "$3" --left "$left" --height "$3" --keep-aspect-ratio "$1" -o "$2"
}

icon docs/brand/lumicore-symbol.svg "$brand/icon.png" 256
icon docs/brand/lumicore-symbol.svg "$brand/icon@2x.png" 512
icon docs/brand/lumicore-symbol-dark.svg "$brand/dark_icon.png" 256
icon docs/brand/lumicore-symbol-dark.svg "$brand/dark_icon@2x.png" 512
