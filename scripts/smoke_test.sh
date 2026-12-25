#!/bin/sh
# Set up a copy of this folder with setup.sh and check that the dashboard answers.
# It needs Docker, and no container named illuminate. It uses port 8001 unless PORT is set.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
port=${PORT:-8001}
if docker container inspect illuminate >/dev/null 2>&1; then
    echo "a container named illuminate exists already: this test does not touch it" >&2
    exit 1
fi
tmp=$(mktemp -d "${TMPDIR:-/tmp}/illuminate-smoke.XXXXXX")
cleanup() {
    status=$?
    [ "$status" = 0 ] || docker logs illuminate 2>&1 | tail -n 50
    docker rm -f illuminate >/dev/null 2>&1 || true
    # The container writes its data as root.
    docker run --rm -v "$tmp:/tmp/smoke" --entrypoint sh "illuminate:$version" -c 'rm -rf /tmp/smoke/data' || true
    rm -rf "$tmp"
    exit "$status"
}
version=$(python3 "$root/scripts/release.py" version)
trap cleanup EXIT

# A copy, because setup.sh writes .env beside itself.
mkdir "$tmp/Illuminate" "$tmp/data"
for name in .dockerignore .env.example Dockerfile compose.yaml illuminate setup.sh; do
    cp -R "$root/$name" "$tmp/Illuminate/"
done
# Nothing listens there: the dashboard has to start without its server.
echo '[{"id": "llama", "type": "llamacpp", "url": "http://127.0.0.1:9931"}]' > "$tmp/data/servers.json"
echo "PORT=$port" > "$tmp/data/.env"

ILLUMINATE_DATA="$tmp/data" "$tmp/Illuminate/setup.sh"

docker exec illuminate python -c "
import json, urllib.request
get = lambda path: urllib.request.urlopen('http://127.0.0.1:$port' + path, timeout=10).read().decode()
assert '<title>' in get('/'), 'no page'
assert 'llama' in get('/api/servers'), 'no server list'
found = json.loads(get('/api/now'))['version']
assert found == '$version', found
"
echo "smoke test passed: Illuminate $version"
