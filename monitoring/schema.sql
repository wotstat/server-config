CREATE DATABASE IF NOT EXISTS Monitoring;

-- One aggregate per active series and window. SQL and anomalies keep their own request id.
CREATE TABLE IF NOT EXISTS Monitoring.Http (
    time DateTime('UTC'),
    node LowCardinality(String),
    id String,
    site LowCardinality(String),
    route LowCardinality(String),
    method LowCardinality(String),
    code UInt16,
    path LowCardinality(String),
    cache LowCardinality(String),
    parent LowCardinality(String),
    encoding LowCardinality(String),
    source LowCardinality(String),
    ttl LowCardinality(String),
    qid String,
    requests UInt64,
    bytes UInt64,
    retries UInt64,
    timeouts UInt64,
    duration_ms UInt64,
    header_ms UInt64,
    headers UInt64,
    connect_ms UInt64,
    connects UInt64,
    slow UInt64,
    histogram Array(UInt64)
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(time)
ORDER BY (node, time, id)
TTL time + INTERVAL 90 DAY;

CREATE TABLE IF NOT EXISTS Monitoring.Metrics (
    time DateTime('UTC'),
    node LowCardinality(String),
    name LowCardinality(String),
    label LowCardinality(String),
    value Float64
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(time)
ORDER BY (node, name, time, label)
TTL time + INTERVAL 180 DAY;

-- Analytics Engine may deliver late events. Each poll replaces whole minute/policy totals.
CREATE TABLE IF NOT EXISTS Monitoring.CloudflareHits (
    time DateTime('UTC'),
    ttl LowCardinality(String),
    requests UInt64,
    updated DateTime('UTC') DEFAULT now()
) ENGINE = ReplacingMergeTree(updated)
PARTITION BY toYYYYMM(time)
ORDER BY (time, ttl)
TTL time + INTERVAL 90 DAY;

-- SQL observed at the first public hop. Discard local forwarding and verification subrequests.
CREATE VIEW IF NOT EXISTS Monitoring.SqlIngress AS
SELECT time, node, source, site, ttl, cache, parent, code, requests, bytes, qid,
    multiIf(code < 200 OR code >= 300, 'error',
        node != 'main' AND cache = 'HIT', node,
        (node = 'main' AND cache = 'HIT') OR parent = 'HIT', 'main',
        qid != '', 'clickhouse', 'unconfirmed') AS resolved
FROM Monitoring.Http FINAL
WHERE route = 'sql' AND method = 'POST' AND source NOT IN ('internal', 'forwarded') AND path != 'worker'
UNION ALL
SELECT time, 'cloudflare', 'cloudflare', 'wotstat.info', ttl, 'HIT', 'NONE',
    toUInt16(200), requests, toUInt64(0), '', 'cloudflare'
FROM Monitoring.CloudflareHits FINAL;

-- The server records only completed public queries. No SQL, parameters or client identifiers.
CREATE TABLE IF NOT EXISTS Monitoring.Queries (
    time DateTime('UTC'),
    qid String,
    result LowCardinality(String),
    fingerprint UInt64,
    elapsed_ms UInt64,
    read_bytes UInt64,
    read_rows UInt64,
    cpu_us UInt64
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(time)
ORDER BY (time, qid)
TTL time + INTERVAL 90 DAY;

CREATE MATERIALIZED VIEW IF NOT EXISTS Monitoring.QueryLog TO Monitoring.Queries AS
SELECT event_time AS time, query_id AS qid, toString(query_cache_usage) AS result,
    normalized_query_hash AS fingerprint, query_duration_ms AS elapsed_ms, read_bytes, read_rows,
    ProfileEvents['UserTimeMicroseconds'] + ProfileEvents['SystemTimeMicroseconds'] AS cpu_us
FROM system.query_log
WHERE type = 'QueryFinish' AND is_initial_query AND user IN ('public','internal-public')
  AND interface = 'HTTP' AND toUUIDOrNull(query_id) IS NOT NULL;

-- Match only a fresh response with a completed query in the same time range.
-- Reusing a cached X-ClickHouse-Query-Id must not count as another execution.
CREATE VIEW IF NOT EXISTS Monitoring.SqlFunnel AS
SELECT i.time AS time, source, site, ttl, cache, parent, code, requests, bytes,
    multiIf(resolved != 'clickhouse', resolved,
      q.result = 'Read', 'ch_cache',
      q.result IN ('Write','None'), 'executed',
      'unconfirmed') AS outcome,
    i.qid != '' AS reached_ch,
    q.fingerprint AS fingerprint, q.elapsed_ms AS elapsed_ms, q.read_bytes AS read_bytes,
    q.read_rows AS read_rows, q.cpu_us AS cpu_us
FROM (SELECT * FROM Monitoring.SqlIngress WHERE time BETWEEN toDateTime({start:UInt32}) AND toDateTime({stop:UInt32})) i
LEFT ANY JOIN (
    SELECT * FROM Monitoring.Queries FINAL
    WHERE time BETWEEN toDateTime({start:UInt32}) - INTERVAL 180 SECOND
      AND toDateTime({stop:UInt32}) + INTERVAL 180 SECOND
) q ON i.qid = q.qid;
