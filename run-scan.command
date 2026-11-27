#!/bin/zsh
set -e

cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

echo "Starting Facebook + Yad2 collection (unfinished runs resume automatically)"
echo "The HTML report opens when the scan finishes. Press Ctrl+C to stop."
/usr/bin/caffeinate -i .venv/bin/python -u -m apartment_monitor run
