# Серверная схема WotStat

**main** обслуживает приложения и хранит данные WotStat в [ClickHouse](clickhouse).
На основных доменах запросы идут через Cloudflare, на резервных — напрямую через
**RU1** или **RU2**. Оба RU проксируют запросы к одному и тому же main.

```mermaid
flowchart TD
    client[Клиент]
    cf[Cloudflare]
    ru["RU1 или RU2 · Nginx"]
    peer["TCP relay соседнего RU"]
    main["main · Nginx"]
    meta["Frontend/meta gateway"]
    apps["API и WebSocket-сервисы"]
    db[(ClickHouse)]
    storage["Yandex Object Storage"]

    client -->|Основные домены · HTTPS 443| cf
    cf -->|HTTPS 443| main
    client -->|Резервные домены · HTTP 80 / HTTPS 443| ru
    ru -->|Обычно · HTTP 80 / HTTPS 443| main
    ru -.->|При сбое прямого соединения · TCP 18080 / 18443| peer
    peer -->|Только к main · TCP 80 / 443| main
    ru -->|Статика · HTTPS 443| storage
    main -->|HTTP 9110| meta
    main -->|Локальные HTTP / WebSocket| apps
    main -->|SQL · HTTP 8123| db
    meta -->|SQL через внутренний кеш · HTTP 8124| main
```

## Основной сервер

[Nginx на main](etc/nginx) отдаёт файлы фронтенда с диска, а HTML и изображения
для превью получает от frontend/meta gateway. Сервисы API и WebSocket работают
на том же сервере. [Docker](etc/docker/daemon.json) отправляет логи контейнеров в локальный Loki.

На [wotstat.info](etc/nginx/sites-available/wotstat.info) запросы к `/api/db/` идут
в ClickHouse, остальные запросы к `/api` — в event-saver. При blue-green деплое
скрипт event-saver переключает Nginx между контейнерами blue (9100) и green (9101).
В репозитории хранится только [образец файла с активным портом](etc/nginx/snippets/event-saver-active.conf.example).

Публичный HTTP-доступ к ClickHouse идёт через [Nginx](etc/nginx/sites-available/db.wotstat.info).
[UFW на main](ufw/setup.sh) разрешает TCP 8123 через loopback и с мостов Docker
(`br-+`, источники `172.16.0.0/12`) на `172.17.0.1`. Нативный порт 9000 доступен
через loopback и из контейнера Grafana (`172.28.0.10` → `172.17.0.1`).

### Docker и UFW

На main Nginx обращается к опубликованным портам через localhost.
Цепочка [DOCKER-USER](https://docs.docker.com/engine/network/firewall-iptables/)
передаёт трафик с мостов `br-+` и `docker0` дальше по штатным правилам Docker.
С остальных интерфейсов, включая VPN, новые подключения к этим мостам блокируются.
При смене внешнего интерфейса правила менять не нужно.

Вручную добавьте содержимое [ufw/docker.rules](ufw/docker.rules) в конец
`/etc/ufw/after.rules` (IPv4) и `/etc/ufw/after6.rules` (IPv6) после последнего `COMMIT`.
При обновлении замените ранее добавленный блок.
Проверяйте правила и счётчики через `iptables -nvL DOCKER-USER` и
`ip6tables -nvL DOCKER-USER`. В `ufw status` этот блок не отображается.

## RU1 и RU2

[Общая конфигурация Nginx](etc/nginx-ru) обслуживает `ru.wotstat.info`, `mtstat.info`
и их сервисы. Профиль каждого RU задаёт маршруты и лимиты локального кеша.

| Профиль | IP | Кеш | Дополнительные сайты |
|---|---|---|---|
| [RU1](etc/nginx-ru/profiles/ru1) | `84.38.185.243` | 150 ГиБ | `wotstat-proxy.ru`, `positions.wotstat-proxy.ru`, `shop.wotstat.info` |
| [RU2](etc/nginx-ru/profiles/ru2) | `185.221.199.41` | 32 ГиБ | [Зеркала ru2.wotstat.info и ru2.mtstat.info](etc/nginx-ru/sites-available/ru2) |

При сбое прямого соединения Nginx может [повторить запрос](etc/nginx-ru/snippets/main-failover.conf)
через соседний RU. Сосед пересылает TCP-соединение только на main, поэтому маршрут
не зацикливается. Ответ HTTP 5xx от main не вызывает переключения.

Профили используют локальное имя `wotstat-main` и предполагают запись в `/etc/hosts`.
В действующих конфигах на RU адрес main указан напрямую. [UFW](ufw/setup-ru.sh)
и Nginx разрешают доступ к TCP-портам 18080 и 18443 только соседнему RU.
На main оба RU входят в [список доверенных прокси](etc/nginx/conf.d/my-proxy-realip.conf).

## Кеширование

Каждый RU независимо кеширует страницы и файлы. Статику из Yandex Object Storage
оба RU получают напрямую, минуя main.

Публичные SQL-запросы кешируются на [main](etc/nginx/conf.d/query-cache.conf),
на [RU](etc/nginx-ru/conf.d/query-cache.conf) и в [Cloudflare Worker](cloudflare/query-cache)
для `wotstat.info/api/db/*`. Frontend/meta gateway использует тот же SQL-кеш на main
через [внутренний вход на порту 8124](etc/nginx/sites-available/internal-db).

## DNS и сертификаты

Для резервных доменов в зонах `wotstat.info` и `mtstat.info` Cloudflare обслуживает
только DNS. Каждый RU независимо продлевает сертификаты через Certbot и DNS Cloudflare.
Зона `wotstat-proxy.ru` делегирована REG.RU. Для неё Certbot на RU1 использует HTTP-01.

## Мониторинг

На всех трёх узлах [Vector](monitoring/vector.yaml) собирает метрики системы и Nginx.
На main [HTTPS-вход](monitoring/ingest.conf) принимает пакеты только от этих узлов
и пишет их в [Monitoring](monitoring/schema.sql). Grafana читает данные из ClickHouse.
Дашборды [Infrastructure](https://grafana.wotstat.info/d/wotstat-infrastructure/)
и [SQL Cache](https://grafana.wotstat.info/d/wotstat-sql-cache/) хранятся в репозитории `grafana`.

Обычный HTTP-трафик агрегируется по 15 секунд. Для SQL сохраняются статусы кешей и UUID
свежего ответа ClickHouse. Воронка учитывает только внешний вход, исключая внутренние
переходы Nginx. При попадании в кеш [Worker](cloudflare/query-cache/worker.js) пишет
категорию TTL в Analytics Engine. На main [сборщик](monitoring/cloudflare.sh) раз в минуту
обновляет `Monitoring.CloudflareHits` с учётом семплирования и задержки событий.
`SqlFunnel` сверяет UUID с завершёнными запросами из `system.query_log`. Пока запись
не поступила, результат остаётся неподтверждённым.

[wotmon-health](monitoring/health.sh) каждые пять минут читает SMART через `smartctl`
из пакета `smartmontools`. Для NVMe дашборд Infrastructure показывает износ,
число ошибок носителя и доступный резерв по каждому контроллеру.

Конфиги [службы wotmon](monitoring/wotmon.service) лежат в `/etc/wotstat-monitoring`.
Локальные `agent.json` (node, wan, password) и `hosts` задают имя узла, внешний интерфейс,
учётные данные и прямой адрес main для `loki.wotstat.info` внутри службы.
На main `agents.htpasswd` содержит хеши паролей агентов, `insert-key.conf` — ключ
`wotmon` для INSERT в `Monitoring.Http` и `Monitoring.Metrics`. У [wotmon-cloudflare](monitoring/wotmon-cloudflare.service)
два локальных файла curl. В `cloudflare.curl` — URL SQL API и токен Account Analytics Read
с ограничением по IPv4 main, в `clickhouse.curl` — заголовки авторизации `wotmon_cf`
с правом INSERT только в `Monitoring.CloudflareHits`.
