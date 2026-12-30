#!/bin/bash
# Compatibility entry point for the original hyphenated command.
exec bash "$(dirname "$0")/run_tests.sh" "$@"
