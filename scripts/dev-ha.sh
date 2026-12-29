#!/usr/bin/env bash
# Starts the Home Assistant of uv.lock with this integration, to try things by hand.
#
#   scripts/dev-ha.sh            http://127.0.0.1:8124, user "dev", password "dev". Ctrl+C stops it.
#   scripts/dev-ha.sh --fresh    the same, but forgets what was set up before
#
# LUMICORE_HA_PORT is another port. After a change of the code, start it again.
#
# Everything is in .dev-ha, which git ignores, also an own Python environment: Home Assistant installs
# more packages while it runs, and .venv can lose modules when uv sync removes those again.
set -euo pipefail
cd "$(dirname "$0")/.."

config=$PWD/.dev-ha/config
venv=$PWD/.dev-ha/venv
port=${LUMICORE_HA_PORT:-8124}

case ${1:-} in
  "") ;;
  --fresh) rm -rf .dev-ha ;;
  *) sed -n '2,10s/^# \{0,1\}//p' "$0" >&2; exit 2 ;;
esac

# Inexact: it keeps what Home Assistant has installed.
UV_PROJECT_ENVIRONMENT=$venv uv sync --locked --inexact --quiet

mkdir -p "$config/.storage"
ln -sfn "$PWD/custom_components" "$config/custom_components"
touch "$config"/{automations,scripts,scenes}.yaml

# No default_config: it would also bring Bluetooth, the cloud, and more to install.
cat > "$config/configuration.yaml" <<'YAML'
homeassistant:
  name: Lumicore dev
config:
frontend:
history:
logbook:
zeroconf:
automation: !include automations.yaml
script: !include scripts.yaml
scene: !include scenes.yaml
logger:
  default: warning
  logs:
    custom_components.lumicore: debug
    # It complains if a library for camera pictures is missing.
    homeassistant.components.camera.img_util: critical
YAML

# Skips the first steps of a new installation. Only this computer can connect, because everybody
# knows the password.
"$venv/bin/python" - "$config/.storage" "$port" <<'PY'
import json
import socket
import sys
from pathlib import Path

from homeassistant.components.http import config as http
from homeassistant.components.onboarding import STORAGE_KEY, STORAGE_VERSION
from homeassistant.components.onboarding.const import STEPS

storage, port = Path(sys.argv[1]), int(sys.argv[2])

with socket.socket() as probe:
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind(("127.0.0.1", port))
    except OSError as err:
        sys.exit(f"Port {port} cannot be used ({err.strerror}). LUMICORE_HA_PORT is another one.")


def store(key: str, version: int, minor_version: int, data: object) -> None:
    content = {"version": version, "minor_version": minor_version, "key": key, "data": data}
    (storage / key).write_text(json.dumps(content))


store(STORAGE_KEY, STORAGE_VERSION, 1, {"done": STEPS})
server = http.HTTP_STORAGE_SCHEMA({"server_host": ["127.0.0.1"], "server_port": port})
meta = {"created_at": "2026-01-01T00:00:00+00:00", "error": None, "error_message": None}
store(
    http.STORAGE_KEY,
    http.STORAGE_VERSION,
    http.STORAGE_MINOR_VERSION,
    {"stable": server | meta, "pending": None, "yaml_migration_done": True},
)
PY

if [[ ! -e $config/.storage/auth_provider.homeassistant ]]; then
  "$venv/bin/hass" --script auth --config "$config" add dev dev
fi

echo "Home Assistant: http://127.0.0.1:$port, user dev, password dev"
# If the port is lost after all, Home Assistant falls back to its default configuration, which would
# listen in the whole network. So that one gets the same address.
exec "$venv/bin/python" -c '
import sys
from homeassistant.__main__ import main
from homeassistant.components.http import config as http

for default in (http._DEFAULT_CONFIG, http._DEFAULT_CONFIG_LEGACY_PORT):
    default["server_host"] = ["127.0.0.1"]
sys.exit(main())
' --config "$config"
