#!/usr/bin/env bash
# Compatibility entry point; the packaged implementation lives in afxx/resources.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
exec bash "$HERE/../afxx/resources/install_tf115_env.sh" "$@"
