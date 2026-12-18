#!/bin/sh
set -eu

# Основной сервер wotstat, состояние на 2026-12-18.
# Разрешаем SSH до изменения политик и включения firewall.
ufw allow OpenSSH
ufw allow 'Nginx Full'
ufw allow in on br-+ proto tcp from 172.28.0.10 to 172.17.0.1 port 9000 comment 'Grafana to ClickHouse native'
ufw allow in on br-+ proto tcp from 172.16.0.0/12 to 172.17.0.1 port 8123 comment 'Docker to ClickHouse HTTP'
ufw allow in proto tcp from 172.31.0.0/16 to 172.17.0.1 port 8124 comment 'og-meta to nginx'

ufw default deny incoming
ufw default allow outgoing
ufw default deny routed
ufw logging low
ufw app default skip

ufw enable
ufw status verbose
