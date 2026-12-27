#!/usr/bin/env bash
# Graveblood — DAWN Music Editor
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1

PAT="^python[0-9.]* (${DIR}/)?server\.py"
old=$(pgrep -f "$PAT" || true)
if [ -n "$old" ]; then
    echo "Останавливаю старый экземпляр редактора (pid: $(echo $old | tr '\n' ' '))"
    kill $old 2>/dev/null || true
    for _ in $(seq 1 20); do
        pgrep -f "$PAT" >/dev/null || break
        sleep 0.1
    done
    pkill -9 -f "$PAT" 2>/dev/null || true
fi

exec python3 server.py "$@"
