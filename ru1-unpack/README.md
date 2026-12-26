# Одноразовая VM для game-unpack-pipeline на RU1

Хост обслуживает Nginx и одну временную KVM VM. Публичный workflow запускает только
`create`, `status` и `delete` через отдельного пользователя `gup-control`. GitHub Actions
не получает административный ключ хоста. Все четыре JIT runner работают внутри VM.
Никакие каталоги хоста, сокеты libvirt или Docker в гостевую систему не передаются.

## Установка на RU1

Конфигурация рассчитана на Ubuntu 24.04, libvirt с системным QEMU, внешний интерфейс
`eth0` и пары SMT `0,6` … `5,11`. Перед переносом на другой сервер сверить топологию CPU,
сетевые адреса, адреса доверенных узлов в guard.nft и отсутствие конфликта сети.
Файлы на хосте и каталог SSH принадлежат root. Рабочий пользователь не вправе их менять.

1. Установить `libvirt-daemon-system qemu-system-x86 qemu-utils cloud-image-utils
   python3-jwt ubuntu-cloudimage-keyring dnsmasq-base nftables`. Проверить `/dev/kvm`.
2. В `/var/lib/libvirt/images/gup` (root:libvirt-qemu, 0750) загрузить
   `noble-server-cloudimg-amd64.img`, `SHA256SUMS`, `SHA256SUMS.gpg` из
   [Ubuntu Cloud Images](https://cloud-images.ubuntu.com/noble/current/).
   Проверить подпись через `gpgv --keyring /usr/share/keyrings/ubuntu-cloudimage-keyring.gpg SHA256SUMS.gpg SHA256SUMS`,
   затем сверить SHA-256 файла по подписанному списку и формат qcow2 через `qemu-img info`.
   Держать проверенную базу доступной только на чтение. Обновлять только при пустом слоте.
3. Скопировать XML, netplan.yaml, guard.nft в `/etc/gup`, а числовой результат
   `gh api repos/wotstat/game-unpack-pipeline --jq .id` записать в `/etc/gup/repo-id`.
   Установить control.py как `/usr/local/sbin/gup-control` (0755).
   Скопировать службы и таймер в `/etc/systemd/system`, выполнить `systemctl daemon-reload`.
4. Проверить `nft -c -f /etc/gup/guard.nft`. Включить `systemctl enable --now gup-guard.service`,
   затем `virsh net-define /etc/gup/network.xml`, `virsh net-start gup` и
   `virsh net-autostart gup`. Включить `systemctl enable --now gup-reaper.timer`.
   Правила затрагивают только `virbr-gup`. Гостю доступны публичные HTTP(S) и DNS.
   Единственный новый вход с моста на хост идёт на публичный HTTPS для db.mtstat.info.
   При смене адресов main, RU2 или RU1 одновременно обновить правила изоляции.
5. Системному пользователю `gup-control` назначить отдельный, недоступный для записи
   домашний каталог и /bin/sh. Для его единственного публичного ключа задать
   `restrict,command="/usr/bin/sudo -n /usr/local/sbin/gup-control"`.
   Правило sudoers, проверенное через visudo, допускает только запуск без аргументов
   `gup-control ALL=(root) NOPASSWD: /usr/local/sbin/gup-control ""`.
   Приватный ключ хранить только в Environment ru1, разрешённом для ветки main.
   Настройка GitHub описана в [setup.md](https://github.com/wotstat/game-unpack-pipeline/blob/main/docs/setup.md).
6. Запустить `python3 -m unittest -q test_control` из каталога с control.py и тестами,
   затем ручной `benchmark` в Actions. После cleanup проверить отсутствие гостя,
   каталога active и регистраций runner этой попытки.

## Контроль ресурсов и восстановление

- VM использует 8 vCPU в пределах четырёх физических ядер, 24 ГиБ RAM и одноразовый
  диск 200 ГиБ. Лимиты чтения и записи равны 200 и 120 МиБ/с. На интерфейсе VM
  установлены 500 Мбит/с на приём и 150 Мбит/с на передачу.
- Для старта нужны 255 ГиБ свободного места, 26 ГиБ MemAvailable, активный таймер
  и таблица фильтрации. При заполнении кеша Nginx возможен отказ `low_disk`.
  В этом случае использовать Aeza, без очистки кеша ради запуска.
- Блокировка и запись о владельце слота находятся вне временного диска. Обработчик
  сверяет идентификаторы запуска и попытки, имя домена и UUID. Просроченный запрос
  удаления предыдущей VM не затрагивает новую. Встроенный в гостя timer выключает
  ОС по дедлайну. Независимая проверка на RU1 выполняется каждые 15 секунд и
  удаляет VM по дедлайну, при остатке менее 45 ГиБ или утрате сетевого фильтра.
  После перезагрузки хоста временная VM не восстанавливается, остатки удаляются.
- Диагностика через `virsh list --all`, `virsh net-info gup`, `nft list table inet gup_guard`,
  `systemctl status gup-reaper.timer`, `journalctl -u gup-reaper.service`,
  `df -h /` и `free -h`. При расхождении UUID или неизвестном домене сначала
  сверить активный run с записью lease. Не удалять диск работающей VM.
- Для остановки использовать отмену конкретного run в Actions. Если cleanup не
  завершился, вызвать Reconcile release resources с исходными Run ID и attempt.
  Для возврата расписания на Aeza задать repository variable `UNPACK_PROVIDER=aeza`.

## Кеш публичных инструментов

Контроллер хранит в `/var/cache/gup` (root, 0700) только публичные архивы. При смене версии
Runner он скачивает соответствующий архив из GitHub Releases, сверяет SHA-256, полученный
из workflow, и атомарно заменяет `runner.tar.gz`. Архивы никогда не распаковываются на хосте.
Опциональный `ffdec.zip` загружается администратором из официального релиза FFDec.
Перед установкой его нужно проверить по `FFDEC_SHA256` из шага Install system tools.

Bootstrap копирует архивы в новую VM через временное SSH-соединение до установки JIT runner.
Гость повторно проверяет оба digest. При устаревшем или отсутствующем кеше используется
прямая загрузка из официального релиза с той же проверкой. Открытые ключи GitHub OIDC
запрашиваются отдельно для каждой операции. Повторяется только получение ключей после
сетевой ошибки, проверка подписи остаётся обязательной.
