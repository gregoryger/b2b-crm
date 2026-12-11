# Инструкция по развёртыванию и администрированию

## 1. Требования

| Параметр | Старт (до 50 пользователей) | Рост (до 500 пользователей) |
|---|---|---|
| Сервер приложений | 4 vCPU, 8 ГБ RAM, 60 ГБ SSD | 2–3 сервера по 4 vCPU / 8 ГБ за балансировщиком |
| База данных | на том же сервере | отдельный сервер 4 vCPU / 16 ГБ, SSD, реплика для отчётов |
| ОС | Linux (Ubuntu 22.04+, Debian 12, Astra Linux) с Docker 24+ и Compose v2 | |
| Сеть | домен, TLS-сертификат, исходящий доступ к SMTP/IMAP, api.telegram.org, АТС | |

## 2. Установка

```bash
git clone <репозиторий> /opt/crm && cd /opt/crm
cp .env.example .env
```

Заполните `.env`:

| Переменная | Описание |
|---|---|
| `SECRET_KEY` | Случайная строка 48+ символов: `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `FIELD_ENCRYPTION_KEY` | Ключ шифрования телефонов: `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. **Храните резервную копию ключа отдельно от бэкапов БД — без него зашифрованные поля не восстановить.** |
| `BLIND_INDEX_KEY` | Ключ индекса для поиска по телефонам — случайная строка 48+ символов (как `SECRET_KEY`, но другая). Если система уже работала без него — после задания ключа выполните `docker compose exec backend python -m app.rehash_phones` |
| `PUBLIC_BASE_URL` | Внешний адрес, например `https://crm.company.ru` (для ссылок в письмах, трекинга, КП). При `https://` cookie сессии получает флаг `Secure` |
| `CORS_ORIGINS` | Тот же адрес |
| `POSTGRES_PASSWORD`, `S3_SECRET_KEY` | Надёжные пароли |
| `SMTP_*`, `MAIL_FROM` | Почтовый сервер для отправки писем |
| `IMAP_*` | Ящик для приёма заявок (например, sales@company.ru), `IMAP_ENABLED=true` |
| `TELEGRAM_BOT_TOKEN` | Токен бота от @BotFather |
| `TELEPHONY_*` | Параметры АТС, `TELEPHONY_WEBHOOK_SECRET` — секрет вебхука (не короче 16 символов; иначе в продуктиве вебхук отключён) |

При `ENV=production` система не запустится, если `SECRET_KEY`, `FIELD_ENCRYPTION_KEY` или `BLIND_INDEX_KEY`
остались заглушками из `.env.example`, а `SECRET_KEY` короче 32 символов. О слабых `S3_SECRET_KEY` и
`TELEPHONY_WEBHOOK_SECRET` сервер предупреждает в логе при старте.
| `STORAGE_BACKEND`, `S3_*` | Для Yandex Object Storage: `S3_ENDPOINT_URL=https://storage.yandexcloud.net`, ключи сервисного аккаунта |

Запуск:

```bash
docker compose up -d --build
docker compose exec backend python -m app.seed      # справочники и администратор admin@crm.local / admin12345
```

При первом входе администратор обязан сменить пароль. Дальше: «Администрирование → Компания и настройки»
(реквизиты, логотип), «Пользователи» (сотрудники получат доступ на email).

Демо-стенд с тестовыми данными: `python -m app.seed --demo` (на пустой базе).

## 3. HTTPS

**Самый простой вариант — Caddy в составе Docker Compose** (сертификат Let's Encrypt выпускается и продлевается
автоматически). Нужны DNS-запись домена на сервер, открытые порты 80 и 443 и Docker Compose 2.24+. В `.env`:

```bash
DOMAIN=crm.company.ru
PUBLIC_BASE_URL=https://crm.company.ru
CORS_ORIGINS=https://crm.company.ru
```

```bash
docker compose -f docker-compose.yml -f docker-compose.https.yml up -d
```

Порт фронтенда при этом наружу не публикуется, HTTP перенаправляется на HTTPS, HSTS включается сам.
Настройки прокси — в `deploy/Caddyfile`.

**Свой TLS-прокси на хосте.** Порт `HTTP_PORT` (по умолчанию 8080) закрывается обратным прокси с TLS 1.2+.
Пример для nginx на хосте:

```nginx
server {
    listen 443 ssl http2;
    server_name crm.company.ru;
    ssl_certificate     /etc/letsencrypt/live/crm.company.ru/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/crm.company.ru/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header Strict-Transport-Security "max-age=31536000" always;
    client_max_body_size 30m;
    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }
}
server { listen 80; server_name crm.company.ru; return 301 https://$host$request_uri; }
```

API наружу не публикуется: запросы идут только через nginx, который выставляет реальный IP клиента
(`X-Real-IP`) и перезаписывает клиентские `X-Forwarded-For`. Если перед системой стоит свой прокси или балансировщик
с публичным адресом, добавьте его подсеть в `set_real_ip_from` в `frontend/nginx.conf`. Внешний прокси должен
дописывать адрес клиента (`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for`), а не пересылать заголовок
клиента как есть — тогда подставить чужой IP для обхода лимитов входа нельзя. Без внешнего прокси публикуйте порт
фронтенда напрямую (на Linux Docker сохраняет исходный IP клиента). Для продуктива задайте
`HTTP_PORT=127.0.0.1:8080`, чтобы фронтенд слушал только локальный интерфейс за TLS-прокси. Mailpit (тестовая почта)
в продуктиве не нужен — укажите реальный SMTP и удалите сервис `mailpit`.

## 4. Резервное копирование и восстановление

- Сервис `backup` ежедневно в `BACKUP_HOUR` (UTC) делает `pg_dump` в `./backups`, архивы старше
  `BACKUP_KEEP_DAYS` (30) удаляются. Первый архив создаётся сразу после запуска.
- Каталог `./backups` и бакет S3 копируйте на внешнее хранилище (rsync / `rclone` / снапшоты диска).
- Ручной бэкап: `./scripts/backup.sh`.
- Восстановление: `./scripts/restore.sh backups/crm_YYYYMMDD_HHMMSS.dump`. Скрипт останавливает приложение,
  пересоздаёт БД, восстанавливает и запускает приложение, выводит длительность. Для БД в несколько ГБ — минуты,
  что укладывается в RTO < 1 часа (ТЗ п. 4.2) и критерий < 30 минут (п. 8.2).
- Раз в квартал проверяйте восстановление на тестовом стенде.

## 5. Обновление версии

```bash
git pull
docker compose up -d --build     # миграции БД применяются автоматически при старте backend
```

Перед обновлением сделайте `./scripts/backup.sh`. Откат: предыдущий тег образа + восстановление архива.

## 6. Мониторинг

| Что | Как |
|---|---|
| Доступность | `GET /api/health` → `{"api":"ok","database":"ok","redis":"ok","encryption":"ok"}`, код 503 при недоступной БД. `encryption: error: N` — поля не расшифровываются (неверный `FIELD_ENCRYPTION_KEY`, см. раздел 9). Подключите к Zabbix / Uptime Kuma / Prometheus blackbox |
| Логи | `docker compose logs -f backend worker beat`; в продуктиве — драйвер логов `json-file` с ротацией или Loki. `LOG_FORMAT=json` — одна строка JSON на событие |
| Поиск запроса | У каждого запроса есть `X-Request-ID` (назначает nginx). Он есть в журнале nginx (`rid=…`), в каждой строке лога backend и в ответе об ошибке 500 («Код обращения: …»). Пользователь сообщает код — `docker compose logs backend \| grep <код>`. В логах worker на его месте — идентификатор задачи Celery |
| Метрики | Prometheus: `GET http://backend:8000/api/metrics` с заголовком `Authorization: Bearer <METRICS_TOKEN>` (без токена эндпоинт выключен; через nginx наружу не отдаётся). `crm_http_requests_total{method,route,status}` и `crm_http_request_duration_seconds` по шаблонам маршрутов, со всех процессов uvicorn |
| Ошибки | `SENTRY_DSN` — необработанные исключения backend и worker уходят в Sentry или GlitchTip. IP, email, cookie, тела запросов и локальные переменные не передаются |
| Фоновые задачи | Логи `worker`, `beat`: письма, напоминания, IMAP, отчёты |
| Действия пользователей | «Администрирование → Журнал аудита» |
| Контейнеры | Healthcheck backend встроен в образ; `restart: unless-stopped` для всех сервисов |

Пример задания для Prometheus (Prometheus в той же сети Docker, токен — в файле):

```yaml
scrape_configs:
  - job_name: crm
    authorization:
      credentials_file: /etc/prometheus/crm_metrics_token
    static_configs:
      - targets: ["backend:8000"]
    metrics_path: /api/metrics
```

Полезные запросы: доля ошибок `sum(rate(crm_http_requests_total{status=~"5.."}[5m])) / sum(rate(crm_http_requests_total[5m]))`,
95-й перцентиль времени ответа `histogram_quantile(0.95, sum by (le) (rate(crm_http_request_duration_seconds_bucket[5m])))`.
При `--scale backend=N` Prometheus должен опрашивать каждую реплику (`dns_sd_configs` по имени `backend`).

## 7. Масштабирование

```bash
docker compose up -d --scale backend=3 --scale worker=2
```

При нескольких репликах backend поставьте балансировщик (nginx upstream / облачный LB) и выставьте одинаковый
`.env` на всех узлах. Beat запускайте **в одном экземпляре**. Для Kubernetes: Deployment для backend и worker,
single-replica Deployment для beat, управляемый PostgreSQL и Redis, S3-хранилище.

Управляемый PostgreSQL должен поддерживать расширение `pg_trgm` (индексы для поиска; есть в Yandex Managed
PostgreSQL, Amazon RDS, Cloud SQL). Миграция подключает его сама: это «доверенное» расширение PostgreSQL 13+,
права суперпользователя не нужны.

## 8. Интеграции

- **Сайт**: «Администрирование → Интеграции» → создать API-ключ → вставить готовый код формы на сайт. Заявки
  отправляются на `POST /api/v1/public/leads`.
- **Телефония**: АТС отправляет события (`incoming`, `completed`, `missed`) на
  `POST /api/v1/integrations/telephony/events` с заголовком `X-Webhook-Secret`. Формат — в Swagger (`TelephonyEvent`).
  Для click-to-call укажите `TELEPHONY_PROVIDER=generic_http` и URL адаптера АТС, принимающего `{"from": "<внутр. номер>", "to": "<телефон>"}`.
  Внутренние номера сотрудников задаются в карточке пользователя.
- **1С**: «Счета и оплаты → Выгрузка в 1С» — XML со счетами, актами и контрагентами.
- **Google Calendar / Outlook**: каждый сотрудник берёт персональную ссылку в «Календарь → Синхронизация».

## 9. Безопасность эксплуатации

- Регулярно обновляйте образы (`docker compose pull && docker compose up -d --build`).
- Ограничьте доступ к серверу по SSH-ключам, закройте все порты, кроме 443.
- Включите 2FA для администраторов и руководителей.
- **Капча при входе (рекомендуется).** Без неё после 5 неверных паролей учётная запись блокируется на 15 минут —
  и этим может воспользоваться любой, кто знает email сотрудника. С капчей учётная запись не блокируется: после
  `CAPTCHA_AFTER_FAILURES` (по умолчанию 3) неудачных попыток вход с этим email требует пройти проверку
  «Я не робот», без неё пароль даже не проверяется. Подключение:
  1. В консоли Yandex Cloud создайте капчу SmartCaptcha и укажите в списке хостов домен CRM.
  2. Задайте в `.env` ключи `SMARTCAPTCHA_SITE_KEY` (клиента) и `SMARTCAPTCHA_SERVER_KEY` (сервера), перезапустите
     backend.
  3. Сервер должен обращаться к `https://smartcaptcha.cloud.yandex.ru`, браузеры — к `smartcaptcha.cloud.yandex.ru`
     и `captcha-api.yandex.ru` (разрешены в CSP, `frontend/security-headers.conf`).

  Если сервис капчи недоступен, вход с капчей не пропускается: затрагивает только тех, кто уже ошибся паролем,
  и снимается через 15 минут после последней ошибки. Неверные коды 2FA по-прежнему блокируют учётную запись —
  их может вводить только тот, кто знает пароль.
- Ключи `SECRET_KEY`, `FIELD_ENCRYPTION_KEY` и `BLIND_INDEX_KEY` храните в менеджере секретов; смена `SECRET_KEY`
  разлогинит всех пользователей. Если `BLIND_INDEX_KEY` не задан, индекс телефонов построен на `SECRET_KEY` —
  перед сменой `SECRET_KEY` задайте `BLIND_INDEX_KEY` и выполните `python -m app.rehash_phones`.
- Смена `FIELD_ENCRYPTION_KEY` без потери данных: укажите в `.env` оба ключа через запятую, новый первым
  (`FIELD_ENCRYPTION_KEY=<новый>,<старый>`), перезапустите систему, выполните
  `docker compose exec backend python -m app.reencrypt_fields`, затем уберите старый ключ и перезапустите ещё раз.
  Если указать только новый ключ, старые телефоны и секреты 2FA перестанут читаться (`/api/health` покажет
  `encryption: error`) — верните старый ключ вторым через запятую, данные не теряются.
- Заголовки безопасности интерфейса (CSP, `X-Frame-Options`, HSTS) задаёт `frontend/security-headers.conf`.
  HSTS отправляется, когда TLS-прокси передаёт `X-Forwarded-Proto: https`.
- Проводите пентест по OWASP Top 10 перед вводом в эксплуатацию (ТЗ п. 8.2) и после крупных изменений.

## 10. Нагрузочное тестирование (ТЗ п. 8.2)

```bash
docker compose run --rm backend sh -c "pip install --user -q locust && \
  python -m locust -f tests/load/locustfile.py --host http://frontend --users 50 --spawn-rate 5 \
  --run-time 5m --headless --csv /tmp/load"
```

На время теста увеличьте `RATE_LIMIT_PER_MINUTE`: шесть демо-учёток при 50 виртуальных пользователях упираются в лимит.
Критерий приёмки: 95-й перцентиль времени ответа < 2000 мс.
