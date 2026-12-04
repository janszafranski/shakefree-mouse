# Shakefree Mouse — install layout for packaging (used by the PKGBUILD).
PREFIX  ?= /usr
DESTDIR ?=

BIN     = $(DESTDIR)$(PREFIX)/bin
SHARE   = $(DESTDIR)$(PREFIX)/share
APPDIR  = $(SHARE)/shakefree-mouse
APPS    = $(SHARE)/applications
DOCDIR  = $(SHARE)/doc/shakefree-mouse
LICDIR  = $(SHARE)/licenses/shakefree-mouse
ICONS   = $(SHARE)/icons/hicolor
UDEV    = $(DESTDIR)$(PREFIX)/lib/udev/rules.d
MODLOAD = $(DESTDIR)$(PREFIX)/lib/modules-load.d
UNIT    = $(DESTDIR)$(PREFIX)/lib/systemd/user

.PHONY: all help install clean test check package

all: help

# Unit tests. The Python suite also re-derives rust/bench/golden.json and checks
# it still matches the committed copy, which is what keeps the Python daemon and
# the Rust port from drifting apart unnoticed.
#
# test_paths.py is the same idea for the config root: it asks both daemons where
# their config lives and fails if they disagree, because the pidfile they share
# is the only thing stopping both of them owning a virtual mouse.
#
# test_freeze.py needs a writable /dev/uinput for its end-to-end half (it reads
# a real event timestamp back and checks which clock it is on); it skips that
# part, and only that part, when uinput is not available.
test:
	python3 tests/test_derive.py
	python3 tests/test_paths.py
	python3 tests/test_freeze.py
	@if [ -f rust/Cargo.toml ] && command -v cargo >/dev/null 2>&1; then \
	  echo "--- cargo test (Rust port parity) ---"; \
	  cd rust && cargo test --release; \
	else \
	  echo "--- skipping cargo test (no rust/ dir or no cargo on PATH) ---"; \
	fi

# Is the *installed* app the code in this checkout, and does every part of it
# agree about where the config lives? `test` answers neither: this is a packaged
# app, so a commit is not an install, and the config root is a property of the
# live session rather than of the source. Read-only.
check:
	@bash tools/check-install.sh

# Build a pacman package from HEAD, so `make check` can go green without
# hand-copying files into /usr/bin. Does not install (that needs root); prints
# the one command that does. Not the same thing as the AUR package, which
# builds the last *tagged release* rather than this checkout.
package:
	@bash tools/build-local-package.sh

# Build the offline HTML help from DOCUMENTATION.md (best-effort — needs pandoc
# or python-markdown; if neither is present the app falls back to the online doc).
help:
	-@bash build-help.sh help.html || echo "help: no markdown converter, skipping help.html"

install: help
	# executables
	install -Dm755 src/shakefree-mouse          $(BIN)/shakefree-mouse
	install -Dm755 src/shakefree-mouse-daemon   $(BIN)/shakefree-mouse-daemon
	install -Dm755 src/shakefree-mouse-tray     $(BIN)/shakefree-mouse-tray
	install -Dm755 src/shakefree-mouse-autostart $(BIN)/shakefree-mouse-autostart
	install -Dm755 src/shakefree-mouse-toggle   $(BIN)/shakefree-mouse-toggle
	# the config-root resolver, shared by all four Python components. It goes in
	# the app's data directory, not $(BIN): /usr/bin is not on sys.path and is
	# not a place to put an importable module.
	install -Dm644 src/shakefree_paths.py       $(APPDIR)/shakefree_paths.py
	# desktop entry
	install -Dm644 data/shakefree-mouse.desktop $(APPS)/shakefree-mouse.desktop
	# tray icon set (filled/outline mouse)
	install -dm755 $(APPDIR)/icons
	install -m644 data/icons/shakefree-mouse-*.png data/icons/shakefree-mouse-*.svg $(APPDIR)/icons/
	# default config (reference; the app writes its own on first change)
	install -Dm644 data/config.json             $(APPDIR)/config.json
	# app icon (hicolor) for the .desktop entry
	install -Dm644 data/icons/shakefree-mouse-on.svg    $(ICONS)/scalable/apps/shakefree-mouse.svg
	install -Dm644 data/icons/shakefree-mouse-on-48.png $(ICONS)/48x48/apps/shakefree-mouse.png
	# offline help (only if it was built)
	[ -f help.html ] && install -Dm644 help.html $(APPDIR)/help.html || true
	# docs + license
	install -Dm644 DOCUMENTATION.md             $(DOCDIR)/DOCUMENTATION.md
	install -Dm644 README.md                    $(DOCDIR)/README.md
	install -Dm644 LICENSE                       $(LICDIR)/LICENSE
	# system integration: uinput permissions + module + user service
	install -Dm644 data/udev/99-shakefree-mouse-uinput.rules $(UDEV)/99-shakefree-mouse-uinput.rules
	install -Dm644 data/modules-load/shakefree-mouse.conf    $(MODLOAD)/shakefree-mouse.conf
	install -Dm644 data/systemd/shakefree-mouse.service      $(UNIT)/shakefree-mouse.service

clean:
	rm -f help.html
