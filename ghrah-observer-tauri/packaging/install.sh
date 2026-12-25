#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
set -eu
umask 077
data=${XDG_DATA_HOME:-"$HOME/.local/share"}
case "$data" in
    /*) ;;
    *) echo '需要绝对路径 XDG_DATA_HOME' >&2; exit 1 ;;
esac
base="$data/ghrah-observer-desktop"
mkdir -p "$base" "$data/applications"
stage=$(mktemp -d "$base/unpack.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
expected=@SHA256@
# 从本文件末尾提取二进制归档。
tail -n +@OFFSET@ -- "$0" > "$stage/payload.tar.gz"
test "$(sha256sum < "$stage/payload.tar.gz" | cut -d' ' -f1)" = "$expected" || {
    echo '安装包校验失败' >&2; exit 1
}
target="$base/$expected"
if [ ! -d "$target" ]; then
    mkdir "$stage/app"
    tar -xzf "$stage/payload.tar.gz" -C "$stage/app" --no-same-owner --same-permissions
    mv -T "$stage/app" "$target"
fi
"$target/ghrah-desktop" --install > /dev/null
"$target/bin/python" -I -B "$target/register.py" "$target" "$data/applications"
rm -f -- "$stage/payload.tar.gz"
printf '已安装 ghrah Desktop 到 %s\n' "$target"
if [ "${1:-}" != "--install-only" ]; then
    "$target/ghrah-desktop"
fi
exit 0
