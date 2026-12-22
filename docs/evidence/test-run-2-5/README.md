# Проверки для подраздела 2.5

Фактический запуск 11.10.2026, 19:01:48–19:02:29 UTC. Версия исходников:
`d7a5f95e3140dd692de025dc45fe353b4a8ebcc1`. Приложение, его конфигурация и тесты
не изменялись. Подключались текущие файлы рабочего каталога, а не сохранённая
в образе копия исходников. Новое средство регистрации находится в
[run-tests-2-5.py](../run-tests-2-5.py) и относится к доказательствам документации.

## Сохранённые результаты

- [tests.log](tests.log) — полный вывод подготовки, выполнения и удаления тестовых баз.
- [tests.json](tests.json) — 164 индивидуальных результата с идентификаторами и длительностью.
- [environment.json](environment.json) — фактические версии и параметры среды.
- [execution.json](execution.json) — изоляция, образы, аргументы запуска и завершение окружения.
- [summary.json](summary.json) — группировка результатов и сопоставление с журналом.
- [experiment.json](experiment.json) — JSON из строки SYNTHETIC_EXPERIMENT без пересчёта.
- [code-snapshot-2-5.json](../code-snapshot-2-5.json) — контрольные суммы исходников, данных и средства регистрации.

Итог: 164 выполнено, 164 успешно, 0 ошибок, 0 провалов, 0 пропусков.
Набор выполнялся 34,773 с по журналу unittest; 39,459 с включают создание,
миграции и удаление баз. Это один функциональный запуск без оценки пропускной
способности. Базы и файлы размещались в одноразовом окружении, PostgreSQL и
основное файловое хранилище тестового контейнера — в tmpfs. Работа с реальным
дисковым носителем при восстановлении не проверялась. Аппаратная модель и
выделенная память хоста не фиксировались; контейнер видел 24 логических CPU.

## Порядок воспроизведения

Нужны доступный Docker и локальные образы с зависимостями из requirements.txt.
Ниже приведены фактические команды запуска. Использовать незанятые имена сети
и контейнеров; не подключать рабочие тома или сеть приложения. Для нового
запуска выбрать другой каталог результатов, чтобы сохранить этот протокол.
Рабочий каталог команд — корень проекта. Пароль ниже относится только к
одноразовой синтетической базе, не к действующему приложению.

```powershell
$taskDocker = 'C:\Program Files\Docker\Docker\resources\bin\docker.exe'
& $taskDocker network create --internal --label coursework.section=2.5 coursework25-20261011
& $taskDocker run -d --pull never --name coursework25-db-20261011 --label coursework.section=2.5 --network coursework25-20261011 --tmpfs /var/lib/postgresql/data:rw,size=1073741824 -e POSTGRES_DB=coursework25_synthetic -e POSTGRES_USER=coursework25 -e POSTGRES_PASSWORD=synthetic-test-only postgres:17-alpine
& $taskDocker exec coursework25-db-20261011 pg_isready -U coursework25 -d coursework25_synthetic
```

Продолжать после сообщения о готовности PostgreSQL. Каталог результатов
должен существовать. Абсолютные пути заменить на пути своего проекта.

```powershell
& $taskDocker run --rm --pull never --name coursework25-tests-20261011 --label coursework.section=2.5 --network coursework25-20261011 --mount 'type=bind,source=C:\Users\Denis\Desktop\Univer_all\masterdata,target=/app,readonly' --mount 'type=bind,source=C:\Users\Denis\Desktop\Univer_all\masterdata\docs\evidence\test-run-2-5,target=/evidence' --tmpfs /test-run:rw,size=1073741824 --workdir /test-run -e POSTGRES_HOST=coursework25-db-20261011 -e POSTGRES_DB=coursework25_synthetic -e POSTGRES_USER=coursework25 -e POSTGRES_PASSWORD=synthetic-test-only -e DJANGO_SECRET_KEY=synthetic-test-only -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python sha256:3436a7d80b940cd0f5968bbc88fbf2bd4f69f21522f6ddee9d5f9c5150225a6f /app/docs/evidence/run-tests-2-5.py
```

Средство регистрации запускает стандартный DiscoverRunner с
`config.test_settings`, `parallel=1`, `interactive=False`, `verbosity=2` для
`apps.sources apps.suppliers apps.quality apps.audit`; сначала выполняется
collectstatic в отдельный временный каталог. В tests.log сохраняется
стандартный вывод. JSON эксперимента извлечён из единственной строки журнала,
summary.json рассчитан по индивидуальным статусам; это обработка результатов,
а не дополнительный прогон приложения.

После сохранения результатов удалены только созданные здесь ресурсы:

```powershell
& $taskDocker stop coursework25-db-20261011
& $taskDocker rm coursework25-db-20261011
& $taskDocker network rm coursework25-20261011
```

## Пределы подтверждения

Функциональные тесты используют созданные ими синтетические объекты. Сценарий
восстановления исполнялся в двух отдельных тестовых базах PostgreSQL 17.11.
Сервисы вызываются синхронно; реальный Redis/Celery/beat и внешние API не
испытывались. Тестовый клиент не выполняет JavaScript. Нет измерения нагрузки,
реального энергопотребления, дисковой экономии или шифрованного восстановления.
Прямой SQL-подмене аудита тест не запрещает исполнение, а выявляет нарушение
цепочки. Шесть строк эксперимента относятся к одному условному источнику;
обобщение на три корпоративных источника и промышленный объём не подтверждено.
Времена отдельных тестов включают их подготовку и утверждения; они не равны
времени резервирования или восстановления как самостоятельной операции.
