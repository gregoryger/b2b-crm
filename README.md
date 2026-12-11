# B2B CRM

[![CI](https://github.com/gregoryger/b2b-crm/actions/workflows/ci.yml/badge.svg)](https://github.com/gregoryger/b2b-crm/actions/workflows/ci.yml)

CRM-система для управления продажами корпоративным клиентам: лиды, клиентская база, воронка сделок,
коммерческие предложения, счета и оплаты, задачи и напоминания, аналитика. Разработана по техническому
заданию «Разработка собственной CRM-системы (B2B)», версия 1.0.

| Документ | Назначение |
|---|---|
| [docs/tz-compliance.md](docs/tz-compliance.md) | Соответствие требованиям ТЗ (по пунктам) |
| [docs/demo-script.md](docs/demo-script.md) | Сценарий демонстрации заказчику |
| [docs/load-test.md](docs/load-test.md) | Результаты нагрузочного тестирования (ТЗ п. 8.2) |
| [docs/user-guide.md](docs/user-guide.md) / [PDF](docs/user-guide.pdf) | Руководство пользователя (онлайн-версия — раздел «Помощь» в системе) |
| [docs/deployment.md](docs/deployment.md) / [PDF](docs/deployment.pdf) | Инструкция по развёртыванию и администрированию (для DevOps) |
| [docs/architecture.md](docs/architecture.md) | Архитектура, модель данных, безопасность, масштабирование |
| `/api/docs` | Документация REST API (OpenAPI 3, Swagger UI) |

## Быстрый старт

Нужен Docker (Docker Desktop или Docker Engine + Compose v2).

```bash
cp .env.example .env          # задайте SECRET_KEY, FIELD_ENCRYPTION_KEY, BLIND_INDEX_KEY и пароли
docker compose up -d --build
docker compose exec backend python -m app.seed --demo   # демо-данные (или без --demo — только справочники и admin)
```

| Сервис | Адрес |
|---|---|
| Система | http://localhost:8080 |
| API и Swagger | http://localhost:8080/api/docs |
| Тестовая почта (все письма CRM) | http://localhost:8025 |
| Хранилище файлов MinIO | http://localhost:9001 |

### Демо-доступ

Пароль для всех: `demo12345`

| Роль | Логин | Что показать |
|---|---|---|
| Руководитель | head@demo.ru | Дашборд отдела, отчёты, все сделки, журнал аудита |
| Менеджер | petrov@demo.ru | Свои клиенты и сделки, канбан, КП, задачи |
| Маркетолог | marketer@demo.ru | Лиды, источники, бюджеты, выгрузка сегментов |
| Администратор | admin@demo.ru | Пользователи, справочники, поля, интеграции |

API-ключ для демо-формы сайта: `crm_demo_website_key_2026`.

## Возможности

- **Клиенты**: компании с реквизитами (проверка ИНН, защита от дублей), контакты с ролями ЛПР/влияющий/технический,
  хронологическая лента взаимодействий, фильтры и сегменты, глобальный поиск по названию/ИНН/телефону/ФИО,
  импорт из CSV/Excel с сопоставлением колонок, выгрузка сегментов.
- **Лиды и сделки**: приём заявок с сайта (REST + API-ключи), из почты (IMAP-парсер), с телефонии, вручную;
  автораспределение (по очереди / наименее загруженному); конвертация «лид → сделка + компания + контакт»
  в один клик; настраиваемая воронка с вероятностями; канбан с drag-and-drop; товары, участники, файлы.
- **Задачи**: звонки, встречи, письма, КП; календарь день/неделя/месяц с переносом мышью; подписка в
  Google Calendar / Outlook (ICS); напоминания за 15 мин / 1 час / 1 день в интерфейс, на email и в Telegram.
- **Коммерческие предложения**: шаблоны под отрасли, переменные, каталог с ценами и скидками, PDF в фирменном
  стиле, отправка с отслеживанием открытия, онлайн-версия с согласованием клиентом.
- **Финансы**: счета и акты в PDF (сумма прописью), оплаты и частичные оплаты, дебиторская задолженность по
  срокам, выгрузка в 1С (XML).
- **Аналитика**: дашборд руководителя, воронка, эффективность менеджеров, источники лидов (CPL, CAC, ROI),
  продукты и маржа, конструктор отчётов, экспорт в PDF/Excel/CSV, рассылка по расписанию.
- **Администрирование**: пользователи и роли, справочники, этапы воронки, каталог, пользовательские поля,
  шаблоны КП, интеграции, журнал аудита.
- **Безопасность**: JWT (access + refresh с ротацией в HttpOnly-cookie), 2FA (TOTP), защита от перебора паролей (проверка «Я не робот» ALTCHA без внешних сервисов) и кодов 2FA,
  шифрование телефонов в БД, разграничение данных по ролям, rate limiting, аудит.

## Стек

Python 3.12 · FastAPI · SQLAlchemy 2 · Alembic · PostgreSQL 16 · Redis · Celery · MinIO (S3) · WeasyPrint ·
React 18 · TypeScript · Mantine · TanStack Query · Docker Compose.

## Структура

```
backend/
  app/api/v1/        REST-эндпоинты по модулям
  app/models/        модели БД
  app/services/      бизнес-логика: доступ, аналитика, документы, почта, телефония
  app/worker/        фоновые задачи Celery (напоминания, отчёты, IMAP, Telegram)
  app/templates/     шаблоны PDF (КП, счёт, акт, отчёт)
  alembic/           миграции БД
  tests/             автотесты API и нагрузочный сценарий (tests/load)
frontend/src/
  pages/             экраны системы
  components/        общие компоненты (формы, лента, задачи, файлы, поиск)
scripts/             резервное копирование и восстановление
docs/                документация
```

## Разработка

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d   # бэкенд с автоперезагрузкой
cd frontend && npm ci && npx vite build                                 # nginx отдаёт свежую сборку
```

Интеграционные тесты API на отдельной БД:

```bash
docker compose run --rm backend sh -c "pip install --user -q pytest && python -m pytest -q"
```

Линтер: `docker compose run --rm backend sh -c "pip install --user -q ruff && ruff check ."`

Интерфейс: `cd frontend && npm run lint && npm test` (ESLint и тесты Vitest).

### CI

На каждый pull request и push в `main` GitHub Actions (`.github/workflows/ci.yml`) запускает:

- **backend** — линтер `ruff`, миграции (применение, `alembic check`, откат до нуля и повторное применение)
  и тесты API на PostgreSQL 16 и Redis 7;
- **frontend** — ESLint, тесты Vitest, проверку типов TypeScript и сборку;
- **docker** — `docker compose config`, сборку образов backend и frontend, импорт приложения в образе и
  `nginx -t` для конфигурации интерфейса.
