#!/bin/sh
# Installs cmdhlp as a symlink in ~/.local/bin (REQ-INSTALL-1, REQ-INSTALL-2).
set -eu

SRC="$(cd "$(dirname "$0")" && pwd -P)/cmdhlp.py"
BIN_DIR="${CMDHLP_BIN_DIR:-$HOME/.local/bin}"
LINK="$BIN_DIR/cmdhlp"

if [ "${1:-}" = "--uninstall" ]; then
    if [ -L "$LINK" ] && [ "$(readlink "$LINK")" = "$SRC" ]; then
        rm "$LINK"
        echo "Removed: $LINK"
    else
        echo "Nothing to remove: $LINK does not point to $SRC"
    fi
    exit 0
fi

if [ -e "$LINK" ] || [ -L "$LINK" ]; then
    if [ -L "$LINK" ] && [ "$(readlink "$LINK")" = "$SRC" ]; then
        echo "Already installed: $LINK"
        exit 0
    fi
    echo "Error: $LINK already exists and points elsewhere; remove it manually." >&2
    exit 1
fi

chmod +x "$SRC"
mkdir -p "$BIN_DIR"
ln -s "$SRC" "$LINK"
echo "Installed: $LINK -> $SRC"

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Add $BIN_DIR to PATH, for example: echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.zshrc && exec zsh" ;;
esac
echo "If tab completion does not find cmdhlp yet, run: rehash"
echo "Next: cmdhlp --setup"
