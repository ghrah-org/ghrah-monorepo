#!/bin/sh
set -eu
pnpm --filter "$1" run build
cp -R "$2/dist" "$GHRAH_BUILD_OUTPUT/assets"
