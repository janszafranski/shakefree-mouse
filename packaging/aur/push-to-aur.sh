#!/usr/bin/env bash
# One-time publish of shakefree-mouse to the AUR.
# Prereq: your SSH public key is registered at aur.archlinux.org (My Account).
set -euo pipefail
SRC="$HOME/src/shakefree-mouse/packaging/aur"
WORK="$(mktemp -d)"
cd "$WORK"

echo ":: cloning AUR package repo (empty on first publish is normal)"
git clone ssh://aur@aur.archlinux.org/shakefree-mouse.git
cd shakefree-mouse

cp "$SRC/PKGBUILD" "$SRC/.SRCINFO" "$SRC/shakefree-mouse.install" .
git add PKGBUILD .SRCINFO shakefree-mouse.install
git commit -m "shakefree-mouse 1.0.0: initial release"
git push

echo ":: done — https://aur.archlinux.org/packages/shakefree-mouse"
