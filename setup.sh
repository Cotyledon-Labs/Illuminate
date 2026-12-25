#!/bin/sh
# Set up and start Illuminate in Docker. Run from this folder: ./setup.sh
#   --no-start   write .env and the data folder's compose.override.yaml, but do not start the container
# It asks for sudo only when the current user cannot talk to Docker.
set -eu

cd "$(dirname "$0")"
START=1
[ "${1:-}" = "--no-start" ] && START=0

fail() { echo "setup: $*" >&2; exit 1; }
say() { echo "setup: $*"; }

command -v docker >/dev/null 2>&1 || fail "docker is not installed"

# Docker needs root when the user is not in the docker group.
DOCKER=docker
if ! docker info >/dev/null 2>&1; then
    command -v sudo >/dev/null 2>&1 || fail "cannot reach the Docker daemon, and sudo is not available"
    DOCKER="sudo docker"
    say "the Docker daemon needs root for this user, so docker runs through sudo"
fi
$DOCKER compose version >/dev/null 2>&1 || fail "the Docker Compose plugin is missing"

[ "$(uname -s)" = Linux ] || say "this is not Linux, so Illuminate cannot read the host's CPU, GPU or BMC here"

# Read one value from .env. The file is data, so it is parsed, never sourced.
env_get() { [ ! -f .env ] || sed -n "s/^$1=//p" .env | tail -n 1 | sed "s/^'\(.*\)'\$/\1/"; }
env_set() {
    # grep -v and echo keep any character in the value, which sed would not.
    { grep -v "^$1=" .env || true; echo "$1=$2"; } > .env.tmp && mv .env.tmp .env
    chmod 600 .env
}

# Data folder: ILLUMINATE_DATA from the shell, else from .env, else ./data when an install already keeps its data
# there, else illuminate-data in the home folder, where a new copy of this project folder does not touch it.
# Under sudo, the home folder is the one of the user who ran sudo. Relative paths count from this folder.
home=$HOME
[ -z "${SUDO_USER:-}" ] || home=$(getent passwd "$SUDO_USER" | cut -d: -f6)
data=${ILLUMINATE_DATA:-$(env_get ILLUMINATE_DATA)}
if [ -z "$data" ]; then
    if [ -f data/history.db ] || [ -f data/servers.json ]; then data=./data; else data=$home/illuminate-data; fi
fi
# shellcheck disable=SC2088 # a "~/" that .env holds, which no shell expanded
case $data in "~/"*) data=$home/${data#??} ;; esac
say "data folder: $data"
if [ ! -d "$data" ]; then
    mkdir -p "$data" 2>/dev/null || { say "creating $data needs root"; sudo mkdir -p "$data"; }
fi

# .env: start from the template, then take from the data folder's copy every value that this one does not set.
# That brings the keys and settings back into a new copy of the project folder.
[ -f .env ] || { cp .env.example .env; say "created .env from .env.example"; }
chmod 600 .env
if [ -f "$data/.env" ]; then
    saved=$(cat "$data/.env" 2>/dev/null || sudo cat "$data/.env")
    while IFS= read -r line; do
        name=${line%%=*}
        case $line in [A-Za-z_]*=*) ;; *) continue ;; esac
        grep -q "^$name=" .env || env_set "$name" "${line#*=}"
    done <<SAVED
$saved
SAVED
fi
env_set ILLUMINATE_DATA "$data"  # docker compose reads it from here

# Servers: servers.json in the data folder lists what Illuminate reads. Without one, ask for the servers.
# Types: radiance, llamacpp, ollama, strata, basalt (see servers.example.json). The URL defaults are each
# server's own default port. The model is not asked: the servers report which models they hold.
if [ ! -f "$data/servers.json" ]; then
    [ -t 0 ] || fail "no $data/servers.json. Copy servers.example.json there and edit it."
    say "no servers.json yet: name the servers that Illuminate should read"
    entries="" ids=" "
    while :; do
        printf 'Server type (radiance, llamacpp, ollama, strata, basalt): '
        read -r type
        case $type in radiance|llamacpp|ollama|strata|basalt) ;; *) say "unknown type"; continue ;; esac
        case $type in
            radiance) dflt=http://127.0.0.1:8000 ;;
            ollama) dflt=http://127.0.0.1:11434 ;;
            strata) dflt=http://127.0.0.1:8095 ;;
            llamacpp) dflt=http://127.0.0.1:9931 ;;
            basalt) dflt=http://127.0.0.1:8080 ;;
        esac
        printf 'URL%s: ' "${dflt:+ [$dflt]}"
        read -r url
        url=${url:-$dflt}
        [ -n "$url" ] || { say "a URL is required"; continue; }
        printf 'Name [%s]: ' "$type"
        read -r id
        id=${id:-$type}
        case $id in ''|-*|*[!a-z0-9-]*) say "a name has lower-case letters, digits and - only"; continue ;; esac
        case $ids in *" $id "*) say "the name $id is used already"; continue ;; esac
        case $url in *\"*|*\\*) say "the URL cannot hold quotes or backslashes"; continue ;; esac
        entry="{\"id\": \"$id\", \"type\": \"$type\", \"url\": \"$url\""
        printf 'Does it need an API key? [y/N]: '
        read -r needs
        case $needs in y|Y) entry="$entry, \"api_key_env\": \"$(echo "$id" | tr 'a-z-' 'A-Z_')_API_KEY\"" ;; esac
        entries="${entries:+$entries,
}  $entry}"
        ids="$ids$id "
        printf 'Add another server? [y/N]: '
        read -r more
        case $more in y|Y) ;; *) break ;; esac
    done
    tmp=$(mktemp)
    printf '[\n%s\n]\n' "$entries" > "$tmp"
    cp "$tmp" "$data/servers.json" 2>/dev/null || { say "writing $data/servers.json needs root"; sudo cp "$tmp" "$data/servers.json"; }
    rm -f "$tmp"
    say "wrote $data/servers.json (more options: see servers.example.json)"
fi

# Each server's key is a variable of .env, named by the entry's api_key_env. Ask for the ones that are missing.
for name in $(grep -o '"api_key_env"[[:space:]]*:[[:space:]]*"[A-Za-z0-9_]*"' "$data/servers.json" | sed 's/.*"\([A-Za-z0-9_]*\)"$/\1/'); do
    [ -z "$(env_get "$name")" ] || continue
    [ -t 0 ] || fail "$name is empty in .env"
    printf '%s: ' "$name"
    stty -echo 2>/dev/null || true
    read -r key
    stty echo 2>/dev/null || true
    echo
    [ -n "$key" ] || fail "$name needs a value"
    env_set "$name" "$key"
done

# Keep the keys and settings with the data, without the path of the folder itself.
tmp=$(mktemp)
grep -v '^ILLUMINATE_DATA=' .env > "$tmp" || true
cp "$tmp" "$data/.env" 2>/dev/null || { say "writing $data/.env needs root"; sudo cp "$tmp" "$data/.env"; }
rm -f "$tmp"

# compose.override.yaml: only the hardware this host has. This script owns the file. It lives in the data folder,
# which compose.yaml includes, so a new copy of this project folder keeps it.
OVERRIDE=$data/compose.override.yaml
MARK="# Written by setup.sh. Run it again after the hardware or .env changes."
if [ -f "$OVERRIDE" ] && ! head -n 1 "$OVERRIDE" | grep -q "^# Written by setup.sh"; then
    fail "$OVERRIDE exists and was not written by setup.sh. Move it away or edit it by hand."
fi
devices="" volumes="" gpus=""
if [ -e /dev/ipmi0 ]; then
    devices="    devices:
      - /dev/ipmi0:/dev/ipmi0"
    say "found /dev/ipmi0: board sensors on"
else
    say "no /dev/ipmi0: board sensors off"
fi
if command -v nvidia-smi >/dev/null 2>&1; then
    gpus="    gpus: all"
    say "found nvidia-smi: NVIDIA GPU power on (needs the NVIDIA Container Toolkit)"
fi
# Optional: a folder with config files that Illuminate cannot reach through /proc by itself.
compose_dir=$(env_get SETTINGS_LOG_DIR)
if [ -n "$compose_dir" ]; then
    [ -d "$compose_dir" ] || fail "SETTINGS_LOG_DIR is not a folder: $compose_dir"
    volumes="    volumes:
      - $compose_dir:$compose_dir:ro"
    say "settings log reads $compose_dir"
else
    say "SETTINGS_LOG_DIR is empty: the settings log finds config files through /proc"
fi
# Docker's default AppArmor profile blocks reads of the RAPL counters, and reads of the files of processes
# outside the container (settings log), even for root. Where AppArmor is active, drop it for this container
# (it already runs as root with the host's process list).
secopt=""
if $DOCKER info --format '{{.SecurityOptions}}' 2>/dev/null | grep -q apparmor; then
    secopt="    security_opt:
      - apparmor=unconfined"
    say "AppArmor is active: running without Docker's AppArmor profile so the CPU counters and the servers' files can be read"
fi
tmp=$(mktemp)
{
    echo "$MARK"
    echo "services:"
    echo "  illuminate:"
    [ -n "$devices$volumes$gpus$secopt" ] || echo "    {}"
    [ -z "$devices" ] || echo "$devices"
    [ -z "$gpus" ] || echo "$gpus"
    [ -z "$secopt" ] || echo "$secopt"
    [ -z "$volumes" ] || echo "$volumes"
} > "$tmp"
cp "$tmp" "$OVERRIDE" 2>/dev/null || { say "writing $OVERRIDE needs root"; sudo cp "$tmp" "$OVERRIDE"; }
rm -f "$tmp"
# An earlier version wrote the file beside compose.yaml, where Compose would merge it a second time.
if [ -f compose.override.yaml ] && head -n 1 compose.override.yaml | grep -q "^# Written by setup.sh"; then
    rm compose.override.yaml
    say "removed the old compose.override.yaml: it now lives in $data"
fi

if [ "$START" = 0 ]; then
    say "wrote $OVERRIDE and .env. Start with: docker compose up -d --build"
    exit 0
fi

$DOCKER compose up -d --build

say "waiting for the dashboard"
i=0
while [ "$i" -lt 30 ]; do
    status=$($DOCKER inspect -f '{{.State.Health.Status}}' illuminate 2>/dev/null || echo none)
    [ "$status" = healthy ] && break
    i=$((i + 1)); sleep 2
done
[ "$status" = healthy ] || fail "the container is not healthy. See: docker logs illuminate"

# CPU power: say why it does not work, instead of leaving a silent gap on the dashboard.
if [ "$(uname -s)" = Linux ]; then
    if ! ls /sys/class/powercap/*/energy_uj >/dev/null 2>&1; then
        say "CPU power: this host has no RAPL counters in /sys/class/powercap (virtual machine, or the intel_rapl or amd_energy driver is not loaded)"
    elif $DOCKER exec illuminate sh -c 'cat /sys/class/powercap/*/energy_uj >/dev/null' 2>/dev/null; then
        say "CPU power: the container reads the RAPL counters"
    else
        say "CPU power: the host has RAPL counters, but the container cannot read them."
        say "  host:      $(ls -l /sys/class/powercap/*/energy_uj 2>/dev/null | head -n 1 | cut -c1-10) $(ls /sys/class/powercap | head -n 1)"
        say "  container: $($DOCKER exec illuminate sh -c 'ls /sys/class/powercap 2>&1 | head -n 3; cat /sys/class/powercap/*/energy_uj 2>&1 | head -n 1' | tr '\n' ' ')"
        say "  See \"CPU power permission\" in docs/guide.md."
    fi
fi

bind=$(env_get BIND); port=$(env_get PORT); lan=$(env_get LAN_ONLY)
host=${bind:-0.0.0.0}
if [ "$host" = 0.0.0.0 ]; then host=$(hostname -I 2>/dev/null | awk '{print $1}'); host=${host:-127.0.0.1}; fi
if [ "${lan:-1}" = 0 ]; then who="any address"; else who="local network only"; fi
case $(env_get HTTPS) in
    "") scheme=http; [ -z "$(env_get TLS_CERT)" ] || scheme=https ;;
    0|false|no|off) scheme=http ;;
    *) scheme=https ;;
esac
say "running at $scheme://$host:${port:-8001} ($who)"
