# MasterData — эталонные записи поставщиков

Первая рабочая итерация курсового проекта: модульный Django-монолит для инвентаризации источников, загрузки CSV/XLSX, нормализации, проверки качества, поиска кандидатов на слияние, подтверждения Data Steward, хранения версий, аудита и расчёта индекса экологичности.

## Быстрый запуск

```bash
cp .env.example .env
docker compose up --build -d
docker compose exec web python manage.py createsuperuser
```

Открыть `http://localhost:8000/`. Через `/admin/` создать три источника с кодами `erp`, `procurement`, `accounting`, назначить владельцев и пользователей в группы. Роли автоматически создаются командой `seed_roles`.

Для разработки без Docker допускается SQLite:

```bash
python -m venv .venv
.venv/Scripts/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_roles
python manage.py createsuperuser
python manage.py runserver
```

Celery отдельно: `celery -A config worker -l INFO`; Redis должен быть доступен по `REDIS_URL`.

## Реализовано

- Разделение `DataSource` → `ImportBatch` → `SourceRecord` и `GoldenSupplier`.
- SHA-256 инвентаризация файлов и запрет повторной загрузки одной выгрузки в источник.
- CSV/XLSX импорт в Celery, сохранение исходного JSON и нормализованного представления.
- Проверка ИНН, КПП, ОГРН, email, телефона и обязательных полей.
- Поиск совпадений по ИНН/email/телефону и похожести названия.
- Только ручное подтверждение/отклонение слияния Data Steward.
- Версии золотой записи и append-only аудит с SHA-256 хеш-цепочкой.
- Четыре группы экологических метрик, интегральный индекс и рекомендации.
- Роли: Администратор, Data Steward, Владелец данных, Аудитор.
- Авторизованный read-only REST API `/api/suppliers/`.
- Адаптивный дашборд с Chart.js и тёмной темой.

## Индекс экологичности

Нормализованные частные показатели лежат в диапазоне от 0 до 1, где 1 — лучшее состояние:

`E = 100 × (0.15 × V + 0.25 × R + 0.20 × A + 0.40 × Q)`

- `V` — соответствие установленному бюджету объёма.
- `R` — отсутствие избыточных записей.
- `A` — актуальность по порогу `STALE_DAYS`.
- `Q` — качество: 40% полнота, 30% валидность, 20% отсутствие противоречий, 10% отсутствие аномалий.

Веса — проектное допущение первой итерации. Приоритет качества объясняется тем, что ошибочная эталонная запись влияет на все потребляющие системы. Это согласованная проектная методика, а не коэффициенты кафедры или монографии. Веса, пороги и оценочные тарифы версионируются; [словарь метрик](docs/metrics-dictionary.md) и [проверки в Docker](docs/metrics-checks.md) описывают определения и ограничения. При отсутствии записей индекс неизвестен; неизвестные даты не дают вклада в актуальность.

## Ограничения первой итерации

- Нечёткое сравнение пока использует `SequenceMatcher`; следующий шаг — PostgreSQL `pg_trgm` и блокировка кандидатов для масштабирования.
- Банковские реквизиты импортируются как исходное значение; нужна структурная валидация БИК/счёта.
- API-источник защищён от простых SSRF-сценариев, но UI настройки API и секреты ещё не реализованы.
- Полное/инкрементальное резервное копирование, восстановление, retention и безопасное удаление запланированы на следующую итерацию.
- Для строго неизменяемого аудита в production нужно дополнительно запретить UPDATE/DELETE на уровне PostgreSQL ролью и триггером.

## Проверка

```bash
python manage.py check
python manage.py test
python manage.py verify_audit
```

## Git-план

1. `chore: bootstrap django and docker infrastructure`
2. `feat: add source inventory and supplier import`
3. `feat: validate and normalize supplier data`
4. `feat: add matching and steward merge workflow`
5. `feat: add ecology metrics dashboard`
6. `test: cover validation import merge and audit chain`
7. `docs: document architecture and methodology`

