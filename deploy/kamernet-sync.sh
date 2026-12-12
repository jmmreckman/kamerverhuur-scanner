#!/bin/sh
# Kamernet-reacties ophalen (zie scripts/kamernet_sync.py). Aangeroepen door
# /etc/cron.d/kamernet-sync. Met "--als-gevraagd" alleen draaien als iemand in
# Steenhub op "Nu ophalen" drukte (data/kamernet/ververs bestaat).
cd /opt/kamerverhuur-scanner/deploy || exit 1
if [ "$1" = "--als-gevraagd" ] && [ ! -f data/kamernet/ververs ]; then exit 0; fi
exec flock -n /tmp/kamernet-sync.lock \
  docker compose --profile kamernet run --rm -T kamernet python3 -m scripts.kamernet_sync
