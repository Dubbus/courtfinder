#!/bin/sh
# Push courtfinder to chumbusdev and restart it. First run also installs the user unit.
set -e
cd "$(dirname "$0")/.."
rsync -a --delete --exclude cache.sqlite3 --exclude __pycache__ --exclude .git \
  server.py model.py sources.py puddles.py static deploy chumbus@chumbusdev:courtfinder/
ssh chumbus@chumbusdev 'mkdir -p ~/.config/systemd/user && cp ~/courtfinder/deploy/courtfinder.service ~/.config/systemd/user/ \
  && systemctl --user daemon-reload && systemctl --user enable --now courtfinder && systemctl --user restart courtfinder \
  && sleep 1 && systemctl --user is-active courtfinder && curl -sf -o /dev/null -w "local %{http_code}\n" http://127.0.0.1:8095/'
echo "deployed: https://courtfinder.dubbus.com"
