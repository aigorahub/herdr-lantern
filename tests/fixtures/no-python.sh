#!/bin/sh
set -eu
mkdir -p "$1"
for interpreter in python3 python py; do
    printf '%s\n' '#!/bin/sh' 'exit 1' >"$1/$interpreter"
    chmod +x "$1/$interpreter"
done
