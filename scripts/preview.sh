#!/bin/bash
set -eu

# --- Preview the copy plan from the configured checkout ---
# Use the same pair selection and remote credentials as a live copy. The preview
# acquires the run lock but asks rclone for a dry run. It cannot predict sync
# deletions or prove that the file contents match. Replacing the shell passes
# the Python exit status back to the caller.
cd "$(dirname "$(readlink -f "$0")")/.."
exec python3 scripts/backup.py preview
