#!/usr/bin/env sh
# Noteweave terminal installer (Python + pipx).
#
# Usage:
#   curl -sSL https://noteweave.io/download/cli | sh
#   curl -sSL https://noteweave.io/install.sh | sh
#
# What it does:
#   1. Verifies python3 (>= 3.10) is on PATH. If not, prints how to install it
#      for the user's package manager and exits.
#   2. Ensures pipx is available — installs via `python3 -m pip install --user pipx`
#      if missing, then runs `pipx ensurepath`.
#   3. Pulls the latest noteweave-cli sdist tarball from noteweave.io and installs
#      it into an isolated pipx venv. Re-runs upgrade it in place.
#
# Re-run any time to upgrade.

set -eu

NW_BASE_URL="${NW_BASE_URL:-https://noteweave.io}"
TARBALL_URL="${NW_BASE_URL}/downloads/cli/noteweave-cli-latest.tar.gz"

say() { printf 'noteweave: %s\n' "$1"; }
die() { printf 'noteweave: error: %s\n' "$1" >&2; exit 1; }

# ── 1. python ──
PY=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then
    # Verify version >= 3.10
    if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' >/dev/null 2>&1; then
      PY="$candidate"
      break
    fi
  fi
done
if [ -z "$PY" ]; then
  cat >&2 <<EOF
noteweave: Python 3.10+ is required but was not found.

Install it via your package manager, then re-run this installer:
  Ubuntu/Debian : sudo apt install python3 python3-pip python3-venv
  Fedora        : sudo dnf install python3 python3-pip
  Arch          : sudo pacman -S python python-pip
  macOS         : brew install python@3.12   (or download from python.org)
EOF
  exit 1
fi
PY_VERSION="$("$PY" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"
say "found python $PY_VERSION ($PY)"

# ── 2. pipx ──
if ! command -v pipx >/dev/null 2>&1; then
  say "installing pipx (one-time)"
  if ! "$PY" -m pip install --user --quiet --upgrade pipx 2>/dev/null; then
    # Some distros ship pip externally-managed; try --break-system-packages with
    # --user to keep it user-scoped and not actually touch system packages.
    "$PY" -m pip install --user --quiet --upgrade --break-system-packages pipx \
      || die "could not install pipx. install it manually: $PY -m pip install --user pipx"
  fi
  # ensurepath edits the user's shell rc files so pipx + its installed CLIs
  # land on PATH. Re-source $HOME/.local/bin into the current PATH for this
  # session so `noteweave` works without restart.
  "$PY" -m pipx ensurepath >/dev/null 2>&1 || true
  PIPX_BIN="$("$PY" -c 'import site, os; print(os.path.join(site.getuserbase(), "bin"))')"
  export PATH="$PIPX_BIN:$HOME/.local/bin:$PATH"
fi

# Use `python -m pipx` rather than `pipx` directly — fresh installs may not
# have pipx on PATH yet for this shell session.
PIPX_CMD="$PY -m pipx"

# ── 3. install / upgrade noteweave-cli ──
say "fetching noteweave-cli from $TARBALL_URL"
if $PIPX_CMD list 2>/dev/null | grep -q '^\s*package noteweave-cli '; then
  say "upgrading existing install"
  $PIPX_CMD install --force "$TARBALL_URL" >/dev/null
else
  $PIPX_CMD install "$TARBALL_URL" >/dev/null
fi

# Resolve where pipx put the entry point so we can print an absolute path.
NW_BIN="$(command -v noteweave 2>/dev/null || true)"
if [ -z "$NW_BIN" ]; then
  # pipx default: ~/.local/bin/noteweave
  NW_BIN="$HOME/.local/bin/noteweave"
fi

cat <<EOF

✓ installed noteweave → $NW_BIN

  run \`noteweave\` to start.
  on first run, paste a token from https://apps.noteweave.io/dashboard/tokens
EOF

case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *)
    cat <<EOF

  note: \$HOME/.local/bin is not on your PATH. add this to your shell config:
    export PATH="\$HOME/.local/bin:\$PATH"
  then restart your shell, or run: source ~/.bashrc  (or ~/.zshrc)
EOF
    ;;
esac
