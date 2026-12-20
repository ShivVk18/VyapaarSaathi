#!/usr/bin/env bash
# Start n8n and load the VyapaarSaathi workflow into it. Safe to run again:
# it replaces the two workflows and the two credentials, and nothing else.
#
#   ENV_FILE      settings with both secrets  (default: ../backend/.env)
#   BACKEND_URL   the API as seen from Docker (default: http://host.docker.internal:8001)
#   N8N_PORT      n8n's local port            (default: 5678)
set -euo pipefail
cd "$(dirname "$0")"
export ENV_FILE="${ENV_FILE:-../backend/.env}"
export BACKEND_URL="${BACKEND_URL:-http://host.docker.internal:8001}"

# Secrets go through stdin and a file removed at once: never on a command line or in the output.
bundle=$(python3 - <<'PY'
import json, os, re, sys

values = {}
with open(os.environ["ENV_FILE"]) as f:
    for line in f:
        m = re.match(r"\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$", line)
        if m:
            values[m[1]] = m[2].strip("'\"")
missing = [k for k in ("AUTOMATION_SERVICE_KEY", "N8N_WEBHOOK_SECRET") if len(values.get(k, "")) < 32]
if missing:
    sys.exit(f"{os.environ['ENV_FILE']}: set {' and '.join(missing)} (32+ characters, see backend/.env.example)")

def credential(id, name, header, value):
    return {"id": id, "name": name, "type": "httpHeaderAuth", "data": {"name": header, "value": value}}

flows = []
for name in ("error-workflow.json", "quotation-workflow.json"):
    with open(name) as f:
        flows.append(json.loads(f.read().replace("http://host.docker.internal:8001", os.environ["BACKEND_URL"].rstrip("/"))))
print(json.dumps({"credentials": [
    credential("vyapaarApiKey001", "VyapaarSaathi API key", "X-Automation-Key", values["AUTOMATION_SERVICE_KEY"]),
    credential("vyapaarTrigger01", "VyapaarSaathi trigger secret", "X-VyapaarSaathi-Key", values["N8N_WEBHOOK_SECRET"]),
], "workflows": flows}))
PY
)

docker compose up -d --wait --quiet-pull
load() {  # $1 = credentials | workflows, $2 = import command
    BUNDLE_PART=$1 python3 -c 'import json, os, sys; json.dump(json.load(sys.stdin)[os.environ["BUNDLE_PART"]], sys.stdout)' <<<"$bundle" |
        docker compose exec -T n8n sh -c "umask 077; trap 'rm -f /tmp/import.json' EXIT; cat > /tmp/import.json; n8n $2 --input=/tmp/import.json"
}
load credentials import:credentials
load workflows import:workflow
for id in vyapaarErrors0001 vyapaarQuotation; do
    docker compose exec -T n8n n8n publish:workflow --id="$id"
done
docker compose restart n8n  # published workflows are picked up at start
docker compose up -d --wait
echo "n8n is ready: http://localhost:${N8N_PORT:-5678}"
