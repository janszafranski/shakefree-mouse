#!/usr/bin/env bash
# build-local-package.sh — build a pacman package from *this checkout*, so the
# installed app can be brought up to the committed code without hand-copying
# files into /usr/bin.
#
# Run as `make package`. It builds; it does not install, because installing
# needs root and this script deliberately never asks for it. It prints the one
# `sudo pacman -U …` command to finish the job.
#
# Why this exists (JAN-66 / JAN-79 / JAN-84)
# -----------------------------------------
# packaging/aur/PKGBUILD is the AUR recipe, and its source is the GitHub
# release tarball for the `v$pkgver` tag — by design, since that is what an AUR
# user must get. The side effect is that `makepkg` in that directory does not
# build the code you are looking at; it builds the last tagged release. Twice
# now a fix has been committed, reported as landed, and left not running,
# because "rebuild the package" and "install what I just wrote" quietly turned
# out to be different operations.
#
# So this takes the AUR PKGBUILD as it stands — same depends, same .install,
# same build() and package() — and redirects only its *source* at a tarball of
# this repository, versioned after the commit it came from. Everything that
# decides what lands in $pkgdir stays in one file, upstream of here.
#
# The tarball comes from `git archive HEAD`, not from the working directory, so
# the package is exactly one commit and "installed == committed" is a claim that
# can be checked (`make check`). An uncommitted edit is refused rather than
# silently shipped.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AUR="$REPO/packaging/aur"
cd "$REPO"

die() { printf 'build-local-package: %s\n' "$1" >&2; exit 1; }

[ -f "$AUR/PKGBUILD" ] || die "no $AUR/PKGBUILD"
command -v makepkg >/dev/null || die "makepkg not found (pacman -S base-devel)"

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    git status --short --untracked-files=no >&2
    die "the working tree has uncommitted changes; commit them first.
    This builds from HEAD on purpose: a package built from a dirty tree
    matches no commit, so nothing can later verify what is installed."
fi

# 1.0.0 with two commits since the v1.0.0 tag -> 1.0.0.r2.g4b13fbd, the usual
# Arch convention for "after a tag". Sorts above 1.0.0, so pacman treats
# installing it as the upgrade it is.
TAG="$(git describe --tags --abbrev=0 2>/dev/null || echo v0.0.0)"
COUNT="$(git rev-list --count "$TAG..HEAD")"
SHA="$(git rev-parse --short HEAD)"
PKGVER="${TAG#v}.r${COUNT}.g${SHA}"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
TARBALL="shakefree-mouse-$PKGVER.tar.gz"

echo ":: shakefree-mouse $PKGVER  (HEAD = $SHA on $BRANCH)"
git archive --format=tar.gz --prefix="shakefree-mouse-$PKGVER/" \
    -o "$WORK/$TARBALL" HEAD

# The AUR PKGBUILD, with only pkgver and the source redirected. Each
# substitution is checked: a silent no-op here would build the tagged release
# instead of this checkout, which is the exact confusion the script exists to
# end.
sed -e "s|^pkgver=.*|pkgver=$PKGVER|" \
    -e "s|^source=.*|source=(\"$TARBALL\")|" \
    -e "s|^sha256sums=.*|sha256sums=('SKIP')  # built here from git archive HEAD|" \
    "$AUR/PKGBUILD" > "$WORK/PKGBUILD"
for want in "pkgver=$PKGVER" "source=(\"$TARBALL\")" "sha256sums=('SKIP')"; do
    # -F, not a regex: these lines are full of parentheses and quotes.
    grep -qF "$want" "$WORK/PKGBUILD" || die "PKGBUILD substitution failed: $want
    packaging/aur/PKGBUILD has changed shape; update this script."
done
cp "$AUR/shakefree-mouse.install" "$WORK/"

# --nodeps: the build only needs python-markdown for `make help`, and resolving
# runtime depends is pacman's job at install time. It also keeps makepkg from
# reaching for sudo, which this script must never do.
( cd "$WORK" && makepkg --force --noconfirm --nodeps )

PKG="$(ls "$WORK"/shakefree-mouse-"$PKGVER"-*.pkg.tar.* 2>/dev/null | head -1)"
[ -n "$PKG" ] || die "makepkg produced no package"
OUT="$REPO/packaging/aur/$(basename "$PKG")"
mv "$PKG" "$OUT"

# Report anything pacman will insist on, without being able to install it.
# pacman -T exits non-zero when something is unsatisfied, hence the `|| true`.
MISSING="$( ( set +u; . "$WORK/PKGBUILD"; pacman -T "${depends[@]}" ) 2>/dev/null || true )"

echo
echo ":: built $OUT"
if [ -n "$MISSING" ]; then
    echo ":: NOTE unsatisfied depends, pacman will want these too: $MISSING"
fi
cat <<EOF

To install it (this script does not, and will not, ask for root):

    sudo pacman -U $OUT

Then verify what is actually in place:

    make check
EOF
