#!/bin/bash
# Keep privileged SMART and certificate access outside Vector.
set -eu
shopt -s nullglob
now=$(date +%s)
exec >> /var/log/wotstat/health.json
metric() {
    printf '{"time":%s,"name":"%s","label":"%s","value":%s}\n' "$now" "$1" "$2" "$3"
}
for f in /sys/block/md*/md/degraded; do
    metric raid_degraded "$(basename "$(dirname "$(dirname "$f")")")" "$(cat "$f")"
done
for f in /etc/letsencrypt/live/*/cert.pem; do
    expiry=$(openssl x509 -in "$f" -enddate -noout) || continue
    metric cert_expires "$(basename "$(dirname "$f")")" "$(date -d "${expiry#*=}" +%s)"
done
if command -v smartctl >/dev/null; then
    for dev in /dev/sd? /dev/nvme[0-9]; do
        report=$(smartctl -j -H -A "$dev" 2>/dev/null || :)
        python3 -c '
import json,sys
d=json.load(sys.stdin)
nvme=d.get("nvme_smart_health_information_log",{})
for name,value in (
    ("smart_ok", d.get("smart_status",{}).get("passed")),
    ("temperature_c", d.get("temperature",{}).get("current")),
    ("nvme_percentage_used", nvme.get("percentage_used")),
    ("nvme_media_errors", nvme.get("media_errors")),
    ("nvme_available_spare", nvme.get("available_spare")),
):
    if value is not None: print(json.dumps(dict(time=int(sys.argv[1]),name=name,label=sys.argv[2],value=int(value))))
' "$now" "${dev##*/}" <<<"$report" || continue
    done
fi
# du can be expensive on a cold filesystem. Poll at most twice an hour.
stamp=/var/log/wotstat/.cache-scan
if [[ ! -e $stamp ]] || (( now - $(stat -c %Y "$stamp") >= 1800 )); then
    for dir in /var/cache/nginx/wotstat/* /var/cache/nginx/wotstat-query /data/nginx-cache/wotstat-*; do
        [[ -d $dir ]] || continue
        bytes=$(du -sB1 "$dir" 2>/dev/null | cut -f1)
        [[ $bytes =~ ^[0-9]+$ ]] && metric cache_bytes "${dir##*/}" "$bytes"
    done
    touch "$stamp"
fi
