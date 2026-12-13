#!/bin/bash
set -euo pipefail
instance="${1:-office01}"
[[ "$instance" =~ ^[A-Za-z][A-Za-z0-9_-]{0,31}$ ]] || { echo 'Invalid instance name'; exit 1; }
[[ "$(id -u)" == 0 ]] || { echo 'Run as root'; exit 1; }
unit="/etc/systemd/system/multiagent-robot-${instance}.service"
[[ ! -L "$unit" ]] || { echo 'Symlink unit rejected'; exit 1; }
systemctl --no-ask-password disable --now "multiagent-robot-${instance}.service"
if [[ -f "$unit" ]]; then rm -- "$unit"; fi
systemctl daemon-reload
echo 'Service removed. Configuration, identity, task history and program releases are retained.'
