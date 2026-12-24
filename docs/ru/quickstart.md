# BugClone: быстрый старт

BugClone превращает баг-репорт — скриншоты, логи, трассы, описание и авторизованную ревизию
исходного кода — в **проверенную, минимальную и воспроизводимую Bug Capsule**: изолированное
окружение, синтетический набор данных, исполняемый тест и oracle, который доказывает, что та же
ошибка повторяется. Вердикт выносит только oracle в свежих песочницах с негативным контролем,
а не языковая модель.

Подробная документация на английском: [Getting started](../getting-started.md),
[Concepts](../concepts.md), [CLI](../cli.md), [Security model](../security-model.md).
Нормативная спецификация (Master spec) ведётся внутренне и не публикуется; индекс требований —
[specs/requirements.yaml](../../specs/requirements.yaml).

## 1. Что нужно

* Хост (NFR-01): рекомендуется 8 потоков CPU, 32 GiB RAM и 100 GB свободного диска; минимальный
  профиль для демо — 4 потока и 16 GiB (один запуск за раз, `just up --small`). На 8 GiB полный стек
  с параллельными запусками не поддерживается. В Docker Desktop отдайте виртуальной машине большую
  часть этой памяти.
* Docker Desktop 4.30+ (Windows через WSL 2, macOS) или Docker Engine 24+ с Compose v2.24+ (Linux).
* [uv](https://docs.astral.sh/uv/) 0.11+ (Python 3.12 он установит сам), [just](https://just.systems/)
  1.20+, Git 2.40+.
* Node.js 24+ и pnpm 10 — только для разработки Web UI и TypeScript SDK; образы собирают их внутри
  Docker.
* Не меньше 20 GB свободного места на диске для демо (100 GB для полного стека).

Локальный профиль предназначен для **вашего собственного кода на вашей машине**: все порты
слушают только 127.0.0.1, а worker управляет вашим Docker daemon. Не запускайте в нём незнакомые
репозитории — см. [Security model](../security-model.md#local-trusted-profile).

## 2. Установка из исходников

У проекта пока нет публичного адреса репозитория: клонируйте его из места, которое укажет
мейнтейнер (ниже — `<repository-url>`), или распакуйте архив исходников.

```sh
git clone <repository-url> bugclone
cd bugclone
uv sync --all-packages
just build-images
```

`just build-images` собирает образы `bugclone/*:dev`; первая сборка занимает несколько минут,
следующие используют кэш слоёв. В Windows используйте PowerShell или Windows Terminal (рецепты
`justfile` выполняются в PowerShell). Если Python падает с ошибкой
`DLL load failed ... Application Control policy` или `Failed to query Python interpreter ... (os error
4551)`, см. [Troubleshooting](../troubleshooting.md#windows-application-control).

## 3. Быстрый старт: Docker-стек и демо

```sh
just up              # стек healthy, адреса сервисов, операторский токен в {BUGCLONE_HOME}/token
just demo --yes      # демо от баг-репорта до проверенного исправления
just down --volumes  # остановить стек и удалить его тома и оставшиеся песочницы
```

`just up` запускает `docker compose up --wait` для `infrastructure/compose/compose.local.yaml`:
API (<http://127.0.0.1:7460>), worker, Web UI (<http://127.0.0.1:7461>) и MCP
(<http://127.0.0.1:7462/mcp>). Токен записывается в файл и никогда не печатается.

`just demo` регистрирует синтетический баг-репорт, анализирует его, воспроизводит ошибку в
песочницах, экспортирует и проверяет капсулу, повторяет её офлайн и проверяет исправление. Каждое
подтверждение (запуск плана, загрузка зависимостей при сборке образа, экспорт капсулы) печатается со
своим scope и scope hash до решения. Без `--yes` скрипт спрашивает в терминале; `--yes` — ваше
решение подтвердить ровно напечатанные scope. В итоге печатаются вердикты (`VERIFIED_REPRODUCTION`,
`VERIFIED_ON_PATCH`), минимальный набор данных, капсула и время каждого шага.

| Команда | Что делает |
|---|---|
| `just demo --list-cases` | Список демо-приложений. |
| `just demo --yes --case demo-api` | Только API (Node.js): `GET /invoices/2077/total` отвечает 500 `TOTAL_OVERFLOW`. |
| `just demo --yes --case demo-data-only` | Только данные: отчёт о выручке дважды учитывает раздельные платежи. |
| `just demo --yes --case warehouse-crm` | API с синтетическими ролями: вторая резервация перераспределяет заказ. |
| `just demo-fix-compare --yes` | Сравнение исправлений: одна капсула демо заказов, четыре кандидата исправления, по отдельному запуску `VERIFY_FIX` на каждый; итог с вердиктами и причинами в `build/fix-compare/comparison.md`. |
| `just up --observability` | Добавляет OpenTelemetry Collector, Prometheus (127.0.0.1:9090) и Grafana (127.0.0.1:3000); сначала задайте `GF_ADMIN_PASSWORD`. |
| `just up --small` | Малый профиль хоста: 4 потока CPU, лимиты памяти, один запуск за раз. |
| `just e2e` | Сквозные тесты на одноразовых стеках (`bctest-*`, эфемерные порты); около часа. |
| `just evidence` | Сквозной тест демо с записью фактов о хосте, времени и результатов в `build/evidence/`. |
| `just up-lite` / `just down-lite` | API и worker как локальные процессы, без Docker-стека (песочницы всё равно в Docker). |

Все рецепты учитывают `BUGCLONE_STACK_PROJECT` (compose-проект, по умолчанию `bugclone`) и
`BUGCLONE_HOME`. Если порты 7460–7462 заняты, задайте `BUGCLONE_API_PORT`, `BUGCLONE_WEB_PORT`,
`BUGCLONE_MCP_PORT` (пустое значение — эфемерный порт).

По умолчанию используется провайдер модели `mock`: ни один запрос не покидает машину.

## 4. По шагам через CLI

Тот же сценарий можно пройти вручную через `bugclone` CLI против запущенного стека. Скрипт
создаёт локальный Git-репозиторий с двумя коммитами (с ошибкой и с исправлением) и печатает их SHA:

```sh
uv run bugclone doctor
uv run python scripts/demo/setup_demo_repos.py --demo demo-order-system
```

```sh
uv run bugclone project create --name demo
uv run bugclone source add --project demo --repo ~/.bugclone/demo-repos/demo-order-system --commit <bugged-sha>
uv run bugclone case create --project demo --title "Overshipment" --expected "shipped <= ordered"
uv run bugclone case attach <case-id> ./order-service.log --role log
uv run bugclone plan <case-id> --json
uv run bugclone approval list --case <case-id>
uv run bugclone approval review <approval-id>
uv run bugclone run <case-id>
uv run bugclone events <run-id>
uv run bugclone status <run-id> --json
uv run bugclone export <run-id> --output bugclone-demo.bcz
```

Запуск плана и экспорт капсулы требуют вашего явного подтверждения (`approval review`) —
агенты и сервисные токены подтверждать не могут. Ожидаемый вердикт — `VERIFIED_REPRODUCTION`:
три независимых свежих запуска совпали с эталонной сигнатурой ошибки, негативный контроль прошёл.

## 5. Replay и проверка исправления

```sh
uv run bugclone capsule inspect ./bugclone-demo.bcz
uv run bugclone replay ./bugclone-demo.bcz
uv run bugclone source add --project demo --repo ~/.bugclone/demo-repos/demo-order-system --commit <fixed-sha>
uv run bugclone verify-fix ./bugclone-demo.bcz --source <fixed-source-id>
```

`inspect` ничего не исполняет. `replay` работает без API, без модели и без исходных данных.

| Код выхода | Значение |
|---|---|
| 0 | Операция успешна (для `verify-fix` — исправление подтверждено) |
| 10 | Replay воспроизвёл ожидаемую ошибку — баг доказан |
| 11 | Тест прошёл там, где ожидалась ошибка |
| 12 | Другая ошибка, неизвестный или нестабильный результат |
| 13 | Проблема инфраструктуры или конфигурации |
| 14 | Отказ политики, прав или отсутствует подтверждение |
| 15 | Таймаут или отмена |

Коды 13–15 — операционные сбои, они ничего не говорят о самом баге.

## 6. Остановка

```sh
just down            # остановить стек; тома с данными сохраняются
just down --volumes  # также удалить базу, хранилище артефактов и оставшиеся песочницы
```

`just down` удаляет только контейнеры, сети и тома своего compose-проекта и песочницы с меткой его
worker id; другие нагрузки Docker на хосте не затрагиваются. Резервное копирование, обновление и
разбор инцидентов описаны в [операционных runbook](../operations/README.md) (на английском).
