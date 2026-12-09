#!/usr/bin/env bash
set -euo pipefail

export TZ=Asia/Ho_Chi_Minh
if [ -f /usr/share/zoneinfo/Asia/Ho_Chi_Minh ]; then
  ln -snf /usr/share/zoneinfo/Asia/Ho_Chi_Minh /etc/localtime
  echo "Asia/Ho_Chi_Minh" > /etc/timezone
fi

mkdir -p /root/.codex /opt/spoofoogle/runtime /opt/spoofoogle/models/piper

if [ -n "${BLACKLION_API_KEY:-}" ]; then
  cat > /root/.codex/config.toml <<EOF
model_provider = "blacklion"
model = "gpt-6-luna"
model_reasoning_effort = "low"
approval_policy = "never"
sandbox_mode = "read-only"

[model_providers.blacklion]
name = "BlackLion Shop API"
base_url = "https://api.blacklionshop.com/v1"
wire_api = "responses"
requires_openai_auth = false
experimental_bearer_token = "${BLACKLION_API_KEY}"
EOF
  chmod 600 /root/.codex/config.toml
fi

if [ ! -f /opt/spoofoogle/app/deployment.json ]; then
  echo '{"codex_executable":"/usr/local/bin/codex","legacy_primary":false}' > /opt/spoofoogle/app/deployment.json
fi

if [ ! -f /opt/spoofoogle/app/assistant_backend.json ]; then
  echo '{"backend":"codex"}' > /opt/spoofoogle/app/assistant_backend.json
fi

if [ ! -f /opt/spoofoogle/app/ha_local_assist.json ]; then
  echo '{"enabled":false}' > /opt/spoofoogle/app/ha_local_assist.json
fi

if [ ! -f /opt/spoofoogle/app/agent_preferences.json ]; then
  cat > /opt/spoofoogle/app/agent_preferences.json <<'EOF'
{"reasoning_effort":"low","reply_style":"concise","cli_model":"gpt-6-luna"}
EOF
fi

if [ ! -f /opt/spoofoogle/app/speech_preferences.json ]; then
  cat > /opt/spoofoogle/app/speech_preferences.json <<'EOF'
{
  "speech_language": "vi",
  "whisper_language": "vi",
  "whisper_model": "tiny",
  "piper_voice": "vi_VN-hoaimy-edge",
  "piper_speed": 1.0
}
EOF
fi

if [ ! -f /opt/spoofoogle/runtime/panel_auth.json ] && [ -n "${PANEL_PASSWORD:-}" ]; then
  python3 -B - <<'PY'
import os, sys
sys.path.insert(0, '/opt/spoofoogle/app')
from pathlib import Path
from panel_data import atomic_json
from panel_server import password_record
auth = Path('/opt/spoofoogle/runtime/panel_auth.json')
atomic_json(auth, password_record(os.environ['PANEL_PASSWORD']))
auth.chmod(0o600)
PY
fi

if [ ! -f /opt/spoofoogle/app/linux_network.json ]; then
  python3 -B - <<'PY'
import json, socket, subprocess, sys
sys.path.insert(0, '/opt/spoofoogle/app')
from pathlib import Path
from panel_data import atomic_json
import network_environment
try:
    routes = json.loads(subprocess.check_output(['ip', '-j', '-4', 'route', 'show', 'default'], text=True, timeout=4))
    gw = next((r.get('gateway') for r in routes if r.get('gateway')), None)
    if gw:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.sendto(b'\x00', (gw, 9))
        except OSError:
            pass
        finally:
            s.close()
    c = network_environment.detect()
    c['panel_hosts'] = ['mido', '100.87.139.99']
    atomic_json(Path('/opt/spoofoogle/app/linux_network.json'), c)
    print('Detected network:', c)
except Exception as e:
    print('WARNING: network_environment.detect() failed:', e, file=sys.stderr)
PY
fi

# Clean incomplete whisper-tiny dir if model.bin is missing, then download PhoWhisper-tiny
if [ -d /opt/spoofoogle/models/whisper-tiny ] && [ ! -f /opt/spoofoogle/models/whisper-tiny/model.bin ]; then
  rm -rf /opt/spoofoogle/models/whisper-tiny
fi
if [ ! -f /opt/spoofoogle/models/whisper-tiny/model.bin ]; then
  python3 -B /opt/spoofoogle/app/speech_models.py --whisper tiny || echo "WARNING: PhoWhisper-tiny download failed" >&2
fi

cd /opt/spoofoogle/app
python3 -B device_manager.py &
DM_PID=$!
python3 -B panel_server.py --port 8088 &
PANEL_PID=$!

trap 'kill -TERM $DM_PID $PANEL_PID 2>/dev/null || true; wait' TERM INT
wait -n $DM_PID $PANEL_PID
