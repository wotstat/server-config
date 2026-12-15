#!/bin/bash
# Real HTTPS paths, measured from each datacenter with normal DNS and certificate checks.
set -eu
for site in wotstat.info ru.wotstat.info ru2.wotstat.info mtstat.info ru2.mtstat.info wotstat-proxy.ru; do
    (
        sample=$(curl -q --noproxy '*' -s --connect-timeout 4 --max-time 8 \
            -A 'WotStat-Monitor/1' -o /dev/null -w '%{response_code} %{time_total}' "https://$site/api") || sample='000 0'
        time=$(date +%s)
        printf '{"time":%s,"name":"probe_code","label":"%s","value":%d}\n' "$time" "$site" "${sample% *}"
        printf '{"time":%s,"name":"probe_seconds","label":"%s","value":%s}\n' "$time" "$site" "${sample#* }"
    ) &
done
wait
