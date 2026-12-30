#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
docker compose up --build --wait memory
endpoint=$(docker compose port memory 8080)
case "$endpoint" in
  0.0.0.0:*) endpoint="127.0.0.1:${endpoint##*:}" ;;
esac
credentials=.quickstart.env
if [ -e "$credentials" ]; then
  # Never evaluate the local credentials file as shell code.
  sed -n 's/^export SURREAL_MEMORY_API_KEY=//p' "$credentials" |
    docker compose exec -T memory python demo.py --reuse > /dev/null
else
  tmp=$(mktemp .quickstart.env.XXXXXXXX)
  trap 'rm -f "$tmp"' EXIT
  docker compose exec -T memory python demo.py --url "http://$endpoint" > "$tmp"
  ln "$tmp" "$credentials"
fi
echo "REST http://$endpoint/api/v1/quickstart  MCP http://$endpoint/mcp"
echo "Load demo credentials (demo / quickstart) with: . ./.quickstart.env"
echo "OAuth uses your web account (default), separate from the demo."
echo "Connection examples: https://open-context-memory.github.io/guide.html#connect"
