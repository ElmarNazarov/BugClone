# BugClone: быстрый старт

BugClone превращает баг-репорт — скриншоты, логи, трассы, описание и авторизованную ревизию
исходного кода — в **проверенную, минимальную и воспроизводимую Bug Capsule**: изолированное
окружение, синтетический набор данных, исполняемый тест и oracle, который доказывает, что та же
ошибка повторяется. Вердикт выносит только oracle в свежих песочницах с негативным контролем,
а не языковая модель.

Подробная документация на английском: [Getting started](../getting-started.md),
[Concepts](../concepts.md), [CLI](../cli.md), [Security model](../security-model.md).
Нормативная спецификация — [Master spec](../specifications/technical-specification.md).

## 1. Что нужно

* Хост (NFR-01): рекомендуется 8 потоков CPU, 32 GiB RAM и 100 GB свободного диска; минимальный
  профиль для демо — 4 потока и 16 GiB (один запуск за раз). На 8 GiB полный стек с параллельными
  запусками не поддерживается. В Docker Desktop отдайте виртуальной машине большую часть этой памяти.
* Docker Desktop 4.30+ (Windows через WSL 2, macOS) или Docker Engine 24+ с Compose v2.24+ (Linux).
* [uv](https://docs.astral.sh/uv/) 0.11+ (Python 3.12 он установит сам), Git 2.40+.
* Node.js 24+ и pnpm 10 — только для сборки Web UI и browser runner из исходников.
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
pnpm install
uv run python scripts/dev/build_images.py
uv run bugclone --version
```

В Windows используйте PowerShell или Windows Terminal. Если Python падает с ошибкой
`DLL load failed ... Application Control policy`, см.
[Troubleshooting](../troubleshooting.md#windows-application-control) (кратко: запускайте
`uv run python -m pytest` вместо `uv run pytest`).

## 3. Проверка и запуск

```sh
uv run bugclone doctor
uv run bugclone init --profile local-trusted
uv run bugclone up
```

`doctor` проверяет Docker, диск, порты 7460–7462, образы, движок и провайдера модели и для каждой
проверки сообщает `ok`, `warning` или `blocked` с подсказкой. `init` создаёт `~/.bugclone`
с хранилищем артефактов, ключом подписи и bootstrap-токеном. `up` поднимает API
(<http://127.0.0.1:7460>), worker и Web UI (<http://127.0.0.1:7461>).

По умолчанию используется провайдер модели `mock`: ни один запрос не покидает машину.

## 4. Демо: перегрузка заказа

В демо-системе заказов заказ на 15 единиц отгружается как «Shipped 18 / Ordered 15». Скрипт
создаёт локальный Git-репозиторий с двумя коммитами (с ошибкой и с исправлением) и печатает их SHA:

```sh
uv run python scripts/demo/setup_demo_repos.py
```

```sh
uv run bugclone project create --name demo
uv run bugclone source add --project demo --repo ~/.bugclone/demo-repos/demo-order-system --commit <bugged-sha>
uv run bugclone case create --project demo --title "Overshipment" --expected "shipped <= ordered"
uv run bugclone case attach <case-id> ./evidence.png --role screenshot
uv run bugclone plan <case-id> --json
uv run bugclone approval list --case <case-id>
uv run bugclone approval review <approval-id>
uv run bugclone run <case-id> --data-mode synthetic-only
uv run bugclone events <run-id> --follow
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
uv run bugclone gc --dry-run
uv run bugclone down
```

`gc` по умолчанию только показывает, что будет удалено. `down` останавливает стек, данные
в `~/.bugclone` сохраняются.
