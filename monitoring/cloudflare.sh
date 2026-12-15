#!/bin/sh
set -eu

# Read complete UTC minutes. Revisit 15 minutes for late arrivals, and catch
# up after outages in bounded chunks (at most 13 TTL labels per minute).
cd "$STATE_DIRECTORY"
end=$(( $(date +%s) / 60 * 60 ))
start=$((end - 900))
if [ -f cursor ]; then read -r start < cursor; fi
[ "$start" -lt "$end" ] || exit 0
if [ $((end - start)) -gt 21600 ]; then end=$((start + 21600)); fi

curl -4fsS --max-time 25 --config "$CREDENTIALS_DIRECTORY/cloudflare" \
  --output "$RUNTIME_DIRECTORY/hits" --data-binary @- <<SQL
SELECT toStartOfMinute(timestamp) AS time, index1 AS ttl, sum(_sample_interval) AS requests
FROM wotstat_sql_cache_hits
WHERE timestamp >= toDateTime($start) AND timestamp < toDateTime($end)
GROUP BY time, ttl LIMIT 10000 FORMAT JSONEachRow
SQL

if [ -s "$RUNTIME_DIRECTORY/hits" ]; then
  curl -fsS --max-time 15 --config "$CREDENTIALS_DIRECTORY/clickhouse" \
    --data-binary "@$RUNTIME_DIRECTORY/hits" \
    'http://127.0.0.1:8123/?query=INSERT%20INTO%20Monitoring.CloudflareHits%20(time,ttl,requests)%20FORMAT%20JSONEachRow'
fi

if [ $((end - 900)) -gt "$start" ]; then start=$((end - 900)); fi
echo "$start" > cursor.new
mv cursor.new cursor
