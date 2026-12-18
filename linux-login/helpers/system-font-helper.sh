#!/bin/sh
# Read-only Linux compatibility helper for the desktop startup queries.
# The host's protocol spells "physical" as "phyical" and takes bytes.
case "${1:-}" in
    --system|--system0|--system1|--system2)
        printf 'PLATFORM NAME: linux\nPLATFORM ARCHITECTURE: %s\nOS VERSION: %s\n' "$(uname -m)" "$(uname -r)"
        awk '/^MemTotal:/ {printf "PHYICAL MEMORY: %.0f\n", $2*1024}
             /^MemAvailable:/ {printf "PHYICAL MEMORY FREE: %.0f\n", $2*1024}' /proc/meminfo
        ;;
    *) exit 1 ;;
esac
