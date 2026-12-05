#!/usr/bin/env bash
# Publish shakefree-mouse to the AUR — first release or an update.
# Prereq: your SSH public key is registered at aur.archlinux.org (My Account).
set -euo pipefail
SRC="$HOME/src/shakefree-mouse/packaging/aur"
PKGVER="$(sed -n 's/^pkgver=//p' "$SRC/PKGBUILD")"
WORK="$(mktemp -d)"
cd "$WORK"

echo ":: cloning AUR package repo (empty on first publish is normal)"
git clone ssh://aur@aur.archlinux.org/shakefree-mouse.git
cd shakefree-mouse

cp "$SRC/PKGBUILD" "$SRC/.SRCINFO" "$SRC/shakefree-mouse.install" .
git add PKGBUILD .SRCINFO shakefree-mouse.install
if git rev-parse --verify -q HEAD >/dev/null; then
  git commit -m "shakefree-mouse $PKGVER"
else
  git commit -m "shakefree-mouse $PKGVER: initial release"
fi
git push

echo ":: done — https://aur.archlinux.org/packages/shakefree-mouse"
