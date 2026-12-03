# DIOS Knowledge — backend

Корпоративная база знаний: пространства, коллекции, статьи с историей редакций, ACL и гибридный поиск (dense + BM25) по опубликованным материалам.

- Продукт: [`docs/product/vision.md`](docs/product/vision.md)
- Архитектура: [`.agents/architecture.md`](.agents/architecture.md), решения — [`docs/architecture/decisions.md`](docs/architecture/decisions.md), поиск — [`docs/architecture/search.md`](docs/architecture/search.md)

## Запуск для разработки

Нужны Python 3.14, [uv](https://docs.astral.sh/uv/), Docker и запущенный DIOS (IAM и Media Service, по умолчанию `http://localhost:8001`).

```bash
cp .env.example .env            # заполнить AITUNNEL_API_KEY и SRV_MEDIA_CLIENT_SECRET
docker compose up -d            # PostgreSQL 18, Qdrant, RabbitMQ (docker/*.docker-compose.yml)
uv sync
uv run alembic upgrade head
```

Процессы (каждый в своём терминале):

```bash
uv run uvicorn src.main:app --port 8010                               # API, Swagger: http://localhost:8010/docs
uv run taskiq worker src.infra.broker.worker:broker                   # индексация статей
uv run python -m src.infra.outbox.relay                               # outbox → очередь индексации
```

Проверки:

```bash
uv run ruff check src tests migrations
uv run pytest
```

Интеграционные тесты PostgreSQL и Qdrant запускаются при заданных `TEST_DATABASE_URL` (asyncpg URL базы с применёнными миграциями) и `TEST_QDRANT_URL` соответственно. Используйте отдельные тестовые инстансы.

## Быстрый сценарий

1. Получить токен DIOS: `POST http://localhost:8001/api/v1/auth/login` (`admin@admin.com` / `admin`).
2. Админ создаёт пространство: `POST /api/admin/v1/spaces` (`organizationWide: true` — READ для всей организации).
3. Админ выдаёт права роли: `POST /api/admin/v1/access/grants`
   `{"resource": {"type": "space", "id": "..."}, "subject": {"type": "role", "id": "support_agent"}, "permissions": ["READ", "WRITE", "PUBLISH"]}`.
4. Пользователь создаёт статью `POST /api/user/v1/spaces/{spaceId}/articles` и публикует `POST /api/user/v1/articles/{id}/publish {"revisionId": ...}`.
5. Через пару секунд статья ищется: `POST /api/user/v1/search {"query": "..."}`.

## Индексация и service API

Worker получает команды через outbox и Taskiq; состояние публикации повторно проверяется перед записью в Qdrant. PostgreSQL хранит checkpoints по поколениям индекса и кеши результатов анализа изображений и embeddings. Для повторной индексации доступны `POST /api/admin/v1/search/articles/{article_id}/sync` и `POST /api/admin/v1/search/reconcile?rebuild=true`.

Service API предоставляет поиск, превью ссылок и чтение опубликованных статей, пространств и коллекций под `/api/service/v1`. Пока Legacy IAM не поддерживает делегированную identity сервиса, эти маршруты требуют проверенную учётную запись администратора и применяют её обычные ACL; доступ от имени произвольного пользователя не поддерживается.

## MCP

Streamable HTTP доступен по `/api/mcp/`. `search_knowledge` ищет доступные опубликованные статьи, `get_article` возвращает их Markdown, `get_spaces` перечисляет пространства с правом `READ`.

Передавайте пользовательский JWT DIOS в `Authorization: Bearer …`. IAM должен подтвердить токен, его `aud` должен содержать `MCP_RESOURCE_URL`, а срок `exp` должен быть действующим. По умолчанию `MCP_RESOURCE_URL=https://kb.dios.cloud/api/mcp` и `MCP_ISSUER_URL=https://iam.dios.cloud`. При локальном запуске задайте `MCP_RESOURCE_URL=http://localhost:8010/api/mcp` и запросите токен с этим `aud`.

## Сканирование сетевого источника

Административный `POST /api/admin/v1/source-import/scan` принимает `{"sourceId": "petin-rd"}`, читает только метаданные файлов и сохраняет отчёт в PostgreSQL. Источник задаётся через `KB_IMPORT_ROOT` (родительский каталог) и фиксированную подпапку `ПетинРД`; `KB_IMPORT_ORGANIZATION_ID` ограничивает доступ организацией администратора. У подключения источника должны быть только права чтения.

Ответ содержит прежние поля отчёта, а также `scanId`, `createdBy` и `createdAt`. `GET /api/admin/v1/source-import/scans/{scan_id}` возвращает сохранённый отчёт без повторного обхода источника; доступ есть только у администраторов разрешённой организации. Неизвестный или чужой идентификатор сканирования возвращает 404.

Для сохранения отчётов нужна таблица из миграции `source_import_scans`. Её применение — отдельный шаг: `uv run alembic upgrade head`. Статьи и вложения на этапе сканирования не создаются; отчёты `partial` и `failed` тоже сохраняются.

### Предпросмотр текста PDF

`POST /api/admin/v1/source-import/scans/{scan_id}/preview` принимает `{"relativePath": "имя.pdf"}` и возвращает `title`, `markdown`, `pageCount`, `pagesWithoutText`, `sha256` и `warnings`. Доступ ограничен администраторами разрешённой организации; файл должен присутствовать в полностью завершённом сохранённом отчёте. В текущей конфигурации разрешён только источник `petin-rd`.

Исходный PDF открывается только в режиме `rb`. Проверяются размер и время изменения относительно отчёта, а также замена или изменение файла при чтении; ссылки и Windows reparse points отклоняются. При изменении метаданных или исчезновении файла требуется новое сканирование (`409`). Предпросмотр не создаёт статьи и не записывает данные в сетевую папку.

Извлечение выполняется локально через pypdf в отдельном процессе. По умолчанию ограничения: 20 МиБ (`PDF_PREVIEW_MAX_BYTES`), 100 страниц (`PDF_PREVIEW_MAX_PAGES`), 200000 символов (`PDF_PREVIEW_MAX_CHARACTERS`), 30 секунд обработки (`PDF_PREVIEW_TIMEOUT_SECONDS`); одновременно выполняется один процесс предпросмотра на экземпляр API. Результат ограничен текстовым слоем: изображения, структура таблиц и оформление не восстанавливаются, OCR не выполняется. Номера страниц без извлечённого текста возвращаются отдельно для проверки. Предпросмотр пока хранится только в HTTP-ответе; миграция БД для него не требуется.

Если у домашнего ПК нет доступа к Public, API для работы с реальными документами запускают на удалённой машине с доступом к ресурсу. Swagger открывают в браузере внутри RDP-сеанса: `127.0.0.1` в этом браузере относится к удалённой машине. Для локальных unit-тестов доступ к Public не нужен: используются временные PDF.
