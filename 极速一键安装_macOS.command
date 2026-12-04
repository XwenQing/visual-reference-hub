#!/bin/bash
set -euo pipefail
desk_root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec /bin/bash "$desk_root/scripts/bootstrap.sh"
