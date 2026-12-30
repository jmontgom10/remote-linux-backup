#!/bin/bash
set -eu
cd "$(dirname "$(readlink -f "$0")")/.."
exec python3 scripts/backup.py preview
