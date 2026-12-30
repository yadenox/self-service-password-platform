#!/usr/bin/env bash
set -euo pipefail

package=$(cd -- "$(dirname -- "$(readlink -f -- "$0")")" && pwd -P)
exec bash "$package/deploy/linux/sspp" install --package "$package" "$@"
