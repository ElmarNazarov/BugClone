# BugClone — полное техническое задание: от нуля до завершённого продукта

**Полное наименование:** BugClone — Autonomous Bug Discovery & Reproduction Lab  
**Tagline:** Discover bugs. Reproduce them. Verify fixes.  
**Статус:** Проект технического задания для согласования; не утверждение о реализованном продукте.  
**Редакция документа:** 2.2-draft (версия ТЗ, не версия приложения) · 19 декабря 2026 г.  
**Лицензия проекта (предложение):** Apache License 2.0.  
**Формат продукта:** самостоятельный open-source devtool с CLI, Python SDK, REST API, MCP Server и веб-интерфейсом.

> Целевой результат — законченная самостоятельно развёртываемая платформа BugClone, а не MVP. Документ задаёт весь путь 0–29: §1–18 определяют обязательное ядро (Core, этапы 0–17), §19 — обязательные расширения и конечную приёмку продукта (этапы 18–29). Core — внутренний milestone/prerelease, не конечная поставка. Все core MUST, FP-требования §19 и BD-требования §21 входят в первый стабильный публичный релиз 1.0. SHOULD/MAY за пределами перечисленных MUST/FP/BD — необязательные улучшения. Финальный объём определяется совместно §19 и §21; при конфликте требований применить change-control §20, не исключать обязательную функциональность самостоятельно. §20 задаёт обязательный Spec-Driven Development (SDD) для всех этапов, изменения и приёмки. §21 определяет обязательный режим самостоятельного поиска дефектов, без заранее известного бага. Не путать номер редакции ТЗ, версии протоколов и номер релиза приложения.

## Содержание

1. Продукт, рынок и позиционирование
2. Цели, границы и матрица поддержки
3. Пользователи и сценарии
4. Функциональные требования и UX
5. Архитектура и технологический стек
6. Модель данных и форматы обмена
7. Жизненный цикл воспроизведения и алгоритмы
8. AI-подсистема и визуальная диагностика
9. Изоляция, данные и модель угроз
10. API, CLI, SDK и MCP
11. Переносимый пакет воспроизведения
12. Интеграции, интерфейсы и наблюдаемость
13. Нефункциональные требования
14. Тестирование и benchmark
15. Репозиторий и архитектурные решения
16. План разработки 0 → Core (этапы 0–17)
17. Приёмка, выпуск и поддержка
18. Риски, открытые решения и источники
19. Полная целевая спецификация, этапы 18–29, окончательная приёмка всего продукта
20. Spec-Driven Development: Constitution, feature specifications, CI gates и change control
21. Autonomous Bug Discovery: без исходного bug report, exploration, invariants, coverage, verification

---

## 1. Продукт, рынок и позиционирование

### 1.1. Проблема

Сообщение об ошибке часто содержит только описание, скриншот, видео или отдельный лог. Разработчику приходится отдельно выяснять версию приложения, конфигурацию, последовательность действий, состояние БД и внешних сервисов. Production-данные могут быть недоступны для стороннего разработчика, а копирование их в SaaS-сервисы и AI-провайдеры может быть запрещено владельцем данных. Тест, который падает по другой причине, не является воспроизведением оригинального дефекта.

BugClone объединяет три самостоятельных режима: автономный поиск неизвестных дефектов (Discover, §21), воспроизведение известных дефектов (Reproduce) и проверку исправлений (Verify Fix). Для найденной или описанной ошибки работает единый проверяемый процесс:

1. Из входных материалов извлекаются наблюдения, предположения и требования к воспроизведению.
2. Из предоставленного пользователем исходного кода и конфигурации собирается изолированное окружение.
3. Генерируется минимальный синтетический набор данных, сохраняющий условия возникновения конкретного дефекта.
4. Запускается проверяемый тест; при успехе результат экспортируется как переносимый пакет для независимого повторного запуска.

### 1.2. Продуктовая гипотеза и отличие

| Известное направление | Примеры | Что проверяет BugClone |
|---|---|---|
| Захват UI-ошибки и превращение её в отчёт | TraceBug, StepStitch | Не только захват, а сборка воспроизводимого приложения |
| Воспроизведение UI в браузере | Reprobe, BugReproAgent | Браузер + собственный изолированный backend + состояние данных |
| Сокращение relational dataset | DBReduce | Минимизация, синтетическая замена и проверка эквивалентности дефекта |
| Генерация скрипта воспроизведения | RepGen | Переносимый стенд с инфраструктурой, тестами, материалами проверки и manifest |
| Генерация тестовых данных | DataMimic и другие | Данные оптимизируются под конкретный проверяемый дефект, а не просто статистическое сходство |

Литература по delta debugging и перечисленные аналоги показывают, что отдельные идеи не являются новыми. Уникальность комбинации не доказана в мировом масштабе. Продуктовую гипотезу необходимо проверять на benchmark и интервью с инженерами, а не заявлением «первый в мире».

**Критерий инновации:** из ограниченного набора разрешённых материалов система формирует самостоятельно запускаемый стенд, который воспроизводит заданное наблюдение или подтверждённый дефект под контролируемым oracle, не экспортируя исходные конфиденциальные записи.

### 1.3. Обещание продукта

- **Для QA:** из сообщения пользователя получить исполняемый сценарий, а не переписывать шаги вручную.
- **Для Backend-разработчика:** выявить минимальное состояние БД, необходимое для воспроизведения ошибки.
- **Для команды:** передать коллеге одну капсулу со стендом, данными, тестом и доказательствами.
- **Для AI coding agent:** получить структурированный, проверенный reproduction case через MCP вместо неполного описания.
- **Для open source:** публиковать синтетические технические примеры только после проверки утечек, лицензий и разрешений.

### 1.4. Каноническое обещание

> BugClone autonomously discovers or reproduces defects in authorized isolated apps, packages verified reproductions with synthetic fixtures, and verifies fixes against explicit oracles. It does not claim to find every bug.

Проект не обещает диагностировать первопричину по одному изображению, воспроизвести произвольное приложение без доступа к исходникам, обеспечить абсолютную анонимность или исправить любой дефект. Если необходимой информации нет, возвращается явно обозначенное неопределённое состояние.

## 2. Цели, границы и матрица поддержки

### 2.1. Цели Core

- G-01: поддержать создание case из текста, PNG/JPEG/WebP, PDF с изображениями, видео MP4/WebM, HAR, структурированных логов, OpenTelemetry trace/export JSON и импортированных Playwright trace.
- G-02: безопасно подготовить стенд из Git checkout пользователя, Dockerfile / Docker Compose и явно поддерживаемых адаптеров.
- G-03: поддержать UI, API и data-dependent ошибки; проверять наблюдаемое поведение, а не только exit code.
- G-04: построить синтетические fixture с сохранением необходимой структуры и условия ошибки; опционально сначала уменьшить разрешённую исходную тестовую выборку.
- G-05: предоставлять детерминированный независимый replay без LLM при наличии подтверждённого пакета.
- G-06: предоставить интерфейсы CLI, Web UI, SDK, REST, MCP; поддержать командный self-hosted режим и одиночный режим без обязательного SaaS.
- G-07: обеспечить контролируемое исполнение, роли, аудит, журнал происхождения артефактов, отмену, лимиты и удаление данных.
- G-08: выпустить публичный benchmark, документацию, release packages и инфраструктуру для контрибьюторов.

### 2.2. Границы Core (финальная матрица — §19.2)

- Автоматическую поддержку всех языков, фреймворков, нативных iOS/Android, desktop apps, произвольных облачных сервисов и enterprise-систем.
- Доступ к рабочим данным третьих лиц без отдельного разрешения либо автоматический сбор production secrets.
- Запуск команд из сообщения об ошибке или материала без проверки полномочий.
- Поиск уязвимостей, эксплуатацию, сканирование чужих сайтов или атаки на production.
- Копирование стороннего proprietary интерфейса из скриншота. Скриншоты используются только для диагностики и проверки собственного/разрешённого приложения.
- Автоматические реальные payments, письма, изменения production DB и другие внешние побочные эффекты.
- Гарантию того, что тест с одинаковым текстом ошибки воспроизводит одинаковую первопричину; такая степень подтверждения выводится отдельно.
- Универсальную формальную верификацию, полное удаление всех следов идентичности, юридическую сертификацию GDPR или доказанную differential privacy.

### 2.3. Целевая сертифицируемая матрица Core (обязательная)

| Слой | Поддержка Core | Условия |
|---|---|---|
| Host | Linux x86_64; macOS arm64 и Windows 11 через Docker Desktop / WSL2 для локального доверенного режима | Нативный privileged runtime на Linux; отдельные smoke-тесты, Windows/macOS не многопользовательская песочница |
| Git | Локальный checkout и разрешённый GitHub repository | Фиксация commit SHA; credentials не входят в контейнеры |
| Container apps | Docker Compose v2, healthchecks, user-approved service mapping | Generic adapter; произвольный compose не принимается как доверенный launch plan |
| Backend | Python FastAPI/Pydantic/SQLAlchemy; Node.js Express | Готовые адаптеры, шаблоны и тестовые fixtures; любые другие HTTP приложения при предоставленном Compose и contract adapter |
| Frontend | React / Next.js 15 и 16 через Playwright Chromium (точные протестированные версии фиксируются в release matrix) | Стек приложения не обязан быть на React, DOM/HTTP сценарии generic |
| DB | PostgreSQL 16/17 | FK, PK, unique, check constraints, NULL, sequences, composite keys; deferrable cycles или явно поддержанный load order; остальные циклы/расширения/триггеры — unsupported до validation (§7) |
| HTTP | REST OpenAPI 3.x, HTTP(S) и JSON | Стандартные status/header/body assertions; WebSocket capture диагностический на Core этапе, не автоматическая генерация сложного WS oracle |
| Auth app | Синтетические test accounts, тестовые bearer tokens или cookies | Реальные session credentials не переносятся; custom fixture hooks |
| Testing | pytest, Playwright Test и generic command oracle | Generic runner действует только с подтверждённым списком команд/аргументов |
| LLM | Локальный Ollama/OpenAI-compatible endpoint, OpenAI-compatible cloud adapter, mock/replay provider | По умолчанию внешняя отправка выключена; image capability проверяется на старте |
| Evidence | Screenshot/short video, report text, HAR, logs/trace JSON, Playwright trace | Поддерживаемые схемы версионируются; неподдерживаемые поля не интерпретируются как факт |

Обязательные расширения после Core, но **до окончательной приёмки и первого GA**: дополнительные DB (MySQL, SQLite, MongoDB), брокеры и distributed event scenarios, ограниченные native mobile/desktop profiles, stateful external service stubs, дополнительные browser engines, Kubernetes execution. Полный объём, условия и отдельные этапы описаны в §19.

### 2.4. Самостоятельность

BugClone не зависит от SourceRun, EnvTwin либо иного пет-проекта. CLI/MCP способны запускать case без Web UI, Web UI необязателен для replay. Локальная инсталляция не требует облачного аккаунта BugClone. Сетевые загрузки контейнеров/пакетов и обращение к LLM являются отдельными контролируемыми операциями; при наличии локального кеша baseline/replay должны работать offline.

## 3. Пользователи и сценарии

### 3.1. Роли

| Роль | Полномочия |
|---|---|
| Owner | Проект, настройки policy, пользователи, тип runner, разрешённые endpoints, retention, удаление |
| Developer / QA | Создать case, прикрепить материалы, предложить oracle, запустить/отменить разрешённый case, проверить и экспортировать |
| Reviewer | Read-only просмотр санитизированного результата, запросить пересмотр; отдельное право approve для чувствительных действий |
| Operator | Управление исполнительными узлами, квотами и диагностикой без автоматического доступа к содержимому кейсов |
| Agent (service principal) | Scoped access к явно разрешённым проектам и MCP tools; не получает права Owner или Reviewer по умолчанию |

Для single-user профиль локального владельца упрощает UI, но не отключает политики исполнения и конфиденциальности. Командный режим проект-изолирован; права проверяются сервером на каждом запросе, включая скачивание и SSE.

### 3.2. Основной сценарий: UI + API + data

1. Пользователь создаёт case, выбирает проект, commit SHA (или workspace snapshot) и разрешённый template.
2. Прикладывает скриншот и текст: «заказано 15, отгружено 18, ожидалось ≤ 15». Это наблюдение, не установленная первопричина.
3. Pipeline валидирует файлы, очищает материалы и предлагает список фактов, пропущенных данных, диагностических гипотез.
4. Пользователь подтверждает цель проверки и границу доступа; при необходимости добавляет HAR, тестовые credentials, разрешённый schema dump или fixture.
5. App provisioner формирует изолированное окружение из предоставленного checkout, получает healthcheck и список endpoint только для target network.
6. Reference runner подтверждает исходный симптом/дефект по утверждённому oracle на разрешённом baseline.
7. Fixture miner определяет отношения и ограничения, minimizer сокращает baseline в тестовой копии, generator подбирает синтетические значения.
8. Runner выполняет API и UI тесты на свежем стенде; проверяет не только текст ошибки, но и необходимый сигнал, assertions, отсутствие инфраструктурной ошибки и preconditions.
9. Компонуются доказательства, минимальный кейс, manifest, releaseable bundle. Пользователь может запустить replay самостоятельно.

### 3.3. Дополнительные сценарии

- **SC-02 API:** ошибка 500 с известной сигнатурой / нарушение API contract; нужен OpenAPI, request/response schema, безопасные payload.
- **SC-03 data-only:** разработчик подаёт PostgreSQL schema, разрешённый sample и pytest oracle. Система сокращает/генерирует fixture; UI не нужен.
- **SC-04 screenshot-only:** модель выделяет симптом, предлагает вопросы; без достаточных материалов результат остаётся HYPOTHESIS_ONLY или NEEDS_INPUT.
- **SC-05 CI replay:** QA экспортирует кейс и добавляет one-command regression test в CI. Исправленная версия сравнивается как отдельный run; original failure signature не изменяется.
- **SC-06 AI Agent:** через MCP создать case, получить статус, прочитать всё evidence разрешённого уровня, запросить replay; длительная работа асинхронна.
- **SC-07 отказ:** нет доступа к repo, пользователь не может предоставить состояние, превышен budget или не доказано совпадение дефекта. Система сохраняет частично полезный отчёт и объясняет следующий необходимый вход.
- **SC-08 cancellation / cleanup:** пользователь отменяет run, воркер останавливает тест и удаляет временные ресурсы; оригинальный рабочий checkout и production не изменяются.
- **SC-09 командная работа:** разработчик выдаёт другому члену проекта scoped access к sanitized bundle; запись из исходного материала остаётся restricted.
- **SC-10 локальный offline replay:** при закешированных образах пользователь запускает пакет на другом компьютере без AI-провайдера.
- **SC-11 autonomous discovery:** без bug report исследует предоставленный тестовый экземпляр, выявляет нарушение утверждённого invariant/contract, записывает reference и через §7 создаёт воспроизводимый кейс (§21). Неизвестные expected outcomes требуют review.

---

## 4. Функциональные требования

Обозначения: MUST — обязательное условие Core и окончательного релиза; дополнительные обязательные FP — §19. Примеры и лимиты по умолчанию уточняются в NFR. IDs неизменны, используются в тестах, issue и критериях приёмки.

### 4.1. Проекты, case и intake (FR-01–09)

| ID | Требование (MUST) | Acceptance criterion |
|---|---|---|
| FR-01 | Проекты и роли с отдельными правами доступа | Пользователь A не получает case или artifact проекта B даже по известному ID |
| FR-02 | Создание case с title, description, expected/actual, category, source commit и run profile | Отсутствующий expected допускает черновик, но блокирует подтверждение дефекта до появления oracle |
| FR-03 | Импорт разрешённых исходных материалов по матрице поддержки | Некорректный MIME, schema, повреждённый файл и превышение limit возвращают точную причину |
| FR-04 | Artifact provenance: SHA-256, size, MIME, исходный тип, время, uploader, content level | Дубликат сохраняется однократно внутри проекта; SHA совпадает с проверенным содержимым |
| FR-05 | Сканирование и redaction до внешнего AI-вызова | Canary credentials в тестовых материалах не покидают trusted boundary; при неподдерживаемом файле deny external |
| FR-06 | Опциональный Browser Capture SDK / Chrome extension с согласием | Записывает DOM actions, error/logs/network metadata, screenshot; input values и headers по умолчанию вырезаются |
| FR-07 | Ручной импорт Git checkout и разрешённой ссылки к commit | Repo identity + revision фиксируются; незакоммиченный diff сохраняется лишь после подтверждения и сканирования |
| FR-08 | Parser создаёт список фактов с ссылками на evidence (page, timestamp, event ID, source line) | Факт без evidence не маркируется confirmed |
| FR-09 | Отображение пропусков и запрос уточнений | Система не изобретает endpoint, аккаунт или ожидаемый результат, если данных недостаточно |

### 4.2. App runtime / environment (FR-10–17)

| ID | Требование (MUST) | Acceptance criterion |
|---|---|---|
| FR-10 | Версионированный AppSpec на основе repo, compose, adapter | Все обязательные сервисы, команды, env key names, mounts, healthchecks перечислены в approval preview |
| FR-11 | Policy compiler запрещает опасные compose features | Docker socket mount, host network/PID, privileged, arbitrary bind mounts, credential propagation блокируются до исполнения |
| FR-12 | Dedicated Runner создаёт одноразовый target network и storage | Два одновременных case не видят сервисы, данные и volumes друг друга |
| FR-13 | Build phases разделяют credential-scoped fetch, изолированную сборку, execution, browser access и artifact egress | Dockerfile/install script в отдельном constrained build runtime без host socket/credentials; execution egress default deny; T-31 |
| FR-14 | Startup monitor и healthchecks | Ошибка старта классифицируется INFRA_ERROR, а не REPRODUCED |
| FR-15 | Поддержка безопасных test-specific HTTP mocks | Заготовки синтетические; реальные сервисы не вызываются без отдельного разрешения и никогда не получают side effects по умолчанию |
| FR-16 | Ограничение runtime, CPU, RAM, disk, processes; отмена и reaper | Превышение limit останавливает run и освобождает runtime resources |
| FR-17 | Ready snapshot с commit, digests, policy, schema и версиями инструментов | Replay использует зафиксированные версии или явно выдаёт dependency mismatch |

### 4.3. Evidence, testing и Oracle (FR-18–26)

| ID | Требование (MUST) | Acceptance criterion |
|---|---|---|
| FR-18 | Извлечение симптома из screenshot/видео с подтверждением человеком или явно заданным expected/actual | На screenshot-only без приложения выводится HYPOTHESIS_ONLY, а не доказанный root cause |
| FR-19 | Генерация структурированного TestPlan (UI/API/data) и проверка schema | Некорректный selector, URL или command вне policy отклонён |
| FR-20 | Code analysis по предоставленному repo: route, related model, function; references file:line@SHA | Ни один подозреваемый участок не называется подтверждённой причиной до проверки |
| FR-21 | Failure Oracle: preconditions, action, expected, observed signature, checks, negative controls | Исходный и синтетический run имеют сопоставимую сигнатуру; случайный timeout не считается той же ошибкой |
| FR-22 | Reference reproduction на доступном исходном тестовом окружении | Сигнатура baseline зафиксирована до data synthesis; если нет baseline, допускается лишь подтверждённый симптом с квалификацией |
| FR-23 | Playwright runner на отдельном worker, trace/screenshot/DOM/network evidence | Test assertions записаны отдельно; selectors предпочитают role/testid; видео не обязательное доказательство |
| FR-24 | pytest / command runner с bounded stdout/stderr и structured result | Exit code без oracle не даёт VERIFIED; timeout и missing service отмечаются отдельно |
| FR-25 | Verification gate: независимые свежие окружения, контрольный сценарий, подтверждение результатов | Для VERIFIED не менее 3/3 согласованных прогонов и прошедший negative control; лимиты и flaky classification см. §7 |
| FR-26 | Раздельное подтверждение symptom, defect, root cause и fix | Исправление подтверждается отдельным сравнительным run; изменение программы не происходит автоматически |

### 4.4. Data engine (FR-27–35)

| ID | Требование (MUST) | Acceptance criterion |
|---|---|---|
| FR-27 | PostgreSQL schema introspection на разрешённой тестовой копии | PK/FK/unique/check/default/nullable/sequence/table dependencies учтены; unsupported extension отражён |
| FR-28 | Constraint graph / row closure учитывает composite FK, references и циклы | Кандидаты не содержат orphan references; deferrable cycles или approved load order; невозможные non-deferrable cycles возвращают UNSUPPORTED_CONSTRAINT |
| FR-29 | Reduction engine поддерживает dependency-aware delta debugging | Среди разрешённых единичных удалений при полном исчерпании поиска output 1-minimal; при исчерпании budget — best-found |
| FR-30 | Synthetic generator строит новые записи с заданными predicates, seed и domain rules | Значения для чувствительных полей не копируются напрямую в synthetic-only mode |
| FR-31 | Candidate loop: generate → validate constraints → import → oracle → retain/reject | Кандидат с FK violation или иным дефектом не принимается |
| FR-32 | Модель допускает генерацию unicode, boundary, null, decimals, duplicates, dates, связей и id | Генерация воспроизводима с одинаковыми seed и версиями; не проходит unknown constraints скрытно |
| FR-33 | Санитизация и leakage gates: canaries, exact-sensitive-value overlap в допущенной локальной выборке, секреты и nested payload | При detection export блокируется; отсутствие detection не обещает формальную анонимность |
| FR-34 | Поддержка synthetic-only и approved reference reduction modes | Во втором исходные строки существуют только в restricted локальной зоне, доступны минимально необходимым компонентам; экспорт проходит отдельный gate |
| FR-35 | Отчёт: baseline/synthetic counts, iterations, cache hits, minimization coverage, oracle confidence, limitations | Нельзя скрыть недостигнутое сокращение или непройденные проверки |

### 4.5. Экспорт, доступ и эксплуатация (FR-36–49)

| ID | Требование (MUST) | Acceptance criterion |
|---|---|---|
| FR-36 | Portable Bug Capsule (формат в §11) | Manifest и хеши проверяются до run; исходные restricted данные и реальные secrets отсутствуют |
| FR-37 | Независимый replay из capsule с зафиксированными deps | Одинаковый oracle подтверждается в поддерживаемом runner profile без AI; при отсутствии deps понятное remediation |
| FR-38 | Сохранение evidence, reproduction report, generated tests и README | Каждая итоговая проверка привязана к run ID и артефакту |
| FR-39 | Job state, progress, cancel, retry, resume | Потеря worker не запускает необратимый side effect; повтор activities идемпотентен |
| FR-40 | CLI, Python SDK, REST и Web UI обеспечивают паритет основных операций | Case creation, status, approve, cancel, export доступны в UI/CLI; SDK и REST предоставляют стабильный контракт |
| FR-41 | MCP stdio и Streamable HTTP для scoped remote deployment | Tool results structured, все права и approvals те же, что у REST; tool не исполняет произвольную shell |
| FR-42 | GitHub Issue importer и CI action | Разрешённый импорт; публикация case/report только после явного approval; CI работает в read-only checkout |
| FR-43 | Audit log и retention/delete | Actor, action, scope, timestamp и access decision записаны без raw secrets; удаление revokes downloads, очищает configured storage |
| FR-44 | Telemetry через OpenTelemetry (opt-in remote telemetry) | Logs/metrics/traces с case/run ID; содержимое prompts и raw PII по умолчанию не записываются |
| FR-45 | Настройка LLM providers, local mode, per-case token/cost budgets | При исчерпании — NEEDS_INPUT / BUDGET_EXHAUSTED; нельзя автоматически перейти на внешний provider |
| FR-46 | Администрирование workers, health/status и квот | Новые jobs ограничены ресурсами; failed healthcheck выводит оператору причину без secret |
| FR-47 | Отзыв/истечение service token, TLS, scoped project access, OIDC в team mode | Cross-project fetch и revoked token отклонены; no insecure remote exposure |
| FR-48 | Документация, demo, пакеты и compatibility matrix | Не менее трёх end-to-end демонстрационных кейсов, полный benchmark и установка по документации с чистого host |
| FR-49 | Public extensibility: versioned adapter protocol + schema validation | Сторонний adapter, например новый HTTP starter, интегрируется без модификации core; недоверенный код adapter изолирован |

### 4.6. UX и экраны

1. **Projects:** источник кода, типы адаптеров, runs, права и policies.
2. **New Case:** drag-drop файлов, текст/expected/actual, repo + commit, состояние конфиденциальности, шаблон стенда; preview before submit.
3. **Evidence:** список файлов с provenance, просмотр redacted материалов, ссылки на точные блоки и временные точки.
4. **Run Timeline:** ingest → plan → approve → build → baseline → reduce/synthesize → verify → package, progress и бюджеты; live events с reconnect.
5. **Hypothesis Board:** подтверждённые наблюдения, гипотезы, unknown; варианты проверки и источник, а не выдуманный единственный вердикт.
6. **Reproduction Lab:** live-состояние изолированного стенда (через ограниченную browser proxy), screenshots, side-by-side reference/replay, Playwright traces, test outcomes, logs; никаких host credentials.
7. **Dataset:** граф таблиц и связей, количество записей before/after, synthetic vs restricted, constraints, seed, история кандидатов; raw исходные значения скрыты.
8. **Review & Export:** coverage, failure identity, negative control, warnings, redaction report, profile/dependencies, export approval и download.
9. **Administration:** runtime policies, workers, resource limits, project membership, token access, provider configuration, deletion/retention.
10. **Demo mode:** встроенное вымышленное приложение с намеренным дефектом, никаких настоящих CRM данных.

UI не заменяет библиотеку. Все основные операции тестируются без графического интерфейса.

## 5. Архитектура и технологический стек

### 5.1. Выбранный подход и альтернативы

| Подход | Плюсы | Минусы | Решение |
|---|---|---|---|
| Один Python-процесс, local script | Быстрый старт, легко устанавливать | Слабые границы исполнения; прерываемые длинные job; труднее масштабировать worker | Не подходит для полноценного продукта, можно использовать для первых algorithm spikes |
| Полностью микросервисная platform с broker + K8s | Независимое масштабирование | Слишком высокая операционная сложность и стоимость; дублирование Temporal / очередей | Не выбираем по умолчанию |
| Модульный control plane + durable workflow + отдельные workers и Rust engine | Изоляция опасной работы, разграничение ответственности, горизонтальное масштабирование worker | Необходимо проектировать версии контрактов и тестировать recovery | **Выбран** |
| Только MCP wrapper над LLM | Низкий порог кода | Нет самостоятельной вычислительной ценности, слабая воспроизводимость | Не подходит |

### 5.2. Архитектура верхнего уровня

```mermaid
flowchart TB
  U[User / QA / Developer] --> W[Next.js Web UI]
  U --> C[CLI / Python SDK]
  A[AI host] --> M[MCP Gateway]
  W --> API[FastAPI Control Plane]
  C --> API
  M --> API
  API --> MET[(PostgreSQL metadata)]
  API --> OBJ[(Project Artifact Store)]
  API --> WF[Temporal Workflow Service]
  WF --> ORCH[Python Workflow / Activity Workers]
  ORCH --> LLM[Scoped AI Provider / Local model]
  ORCH --> RUST[Rust Engine: constraints / reduction / synthetic]
  ORCH --> RUN[Trusted Runner Launcher]
  RUN --> SAND[Disposable isolated job environment]
  SAND --> APP[Target frontend/backend/test DB]
  SAND --> PW[Playwright / pytest / command runner]
  SAND --> OUT[Quarantined output collector]
  OUT --> ORCH
  ORCH --> OBJ
  API --> OT[OpenTelemetry Collector]
  ORCH --> OT
  RUN --> OT
```

Ключевое правило: **не выполнять пользовательский код в процессе HTTP API, MCP-сервера, LLM worker или metadata DB.** Нельзя передавать управление контейнерным daemon недоверенной программе. Workflow state не содержит raw source records, secrets, полные изображения и выводы subprocess; хранит только ID, budget, статусы и ссылки на разрешённые артефакты.

### 5.3. Технологический стек

Версии ниже — проектные базовые линии/совместимость; точные patch-релизы фиксируются на Этапе 0 в lockfiles и OCI digests после проверки их актуальности. Не использовать плавающие `latest` в релизе.

| Компонент | Выбор | Ответственность / обоснование |
|---|---|---|
| Control API / domain | Python 3.12, FastAPI, Pydantic 2, SQLAlchemy 2 async, asyncpg, Alembic | Case, policies, metadata, REST, authZ, access logging |
| Durable execution | Temporal Server + temporalio Python SDK | Workflow replay, retry policy, cancellation, checkpoints, очередь activities. LLM/IO идут в activities, не в deterministic workflow |
| Rust core | Rust stable, edition 2024; serde, serde_json, petgraph, proptest, rayon по необходимости | Constraint graph, candidate planning, delta debugging, scoring, deterministic synthesis, быстрый parallel CPU work |
| Rust/Python boundary | Rust CLI binary via versioned JSONL on stdin/stdout; no shell | Ясный process boundary, переносимость; PyO3 допускается только при измеренном overhead и ADR |
| UI test worker | TypeScript, Node.js 24 LTS baseline, Playwright Test | Browser action/testing, screenshots, trace, network observations, accessibility tree |
| Browser capture | TypeScript, Manifest V3 Chrome extension, optional npm SDK | Захват сессии с согласием и redaction; Firefox adapter обязателен на этапе 19 после baseline тестов |
| Web UI | Next.js (стабильная поддерживаемая major на этапе 0), React, TypeScript, Tailwind CSS, TanStack Query | Сложный интерфейс review, live progress, dataset graph, evidence |
| CLI | Python/Typer + Rich | Публичный command UX, JSON output, локальный запуск и thin service client |
| SDK | Python typed client, TypeScript client из OpenAPI | Использование BugClone как инструмента из приложений, без дублирования domain rules |
| MCP | Официальный MCP Python SDK (stable line, stdio + Streamable HTTP) | Стабильный tool/resource contract, bounded output, scope and approval |
| Metadata | PostgreSQL 16/17 отдельный instance/db и schema для BugClone | Case/status/evidence/ACL/audit; никак не target DB |
| Artifact storage | CAS на локальном filesystem для single-user, S3-compatible private bucket для team mode | Большие файлы, byte hashes, retention, signed short-lived access; backend abstraction |
| Executor | Rootless Docker Engine + Compose v2 для trusted local; dedicated Linux runner с gVisor/runsc для hardened profile | При раздельных trust domains не считать обычный контейнер достаточной защитой |
| OCR / media | Tesseract/локальная OCR abstraction, проверенные ffmpeg/ffprobe, Pillow | Извлечение кадров, метаданных и текста в ограниченной media sandbox |
| LLM orchestration | Python provider abstraction + schema constrained outputs; replay provider | Local Ollama либо явно разрешённые cloud/OpenAI-compatible endpoints, multimodal capability detection |
| Auth | Локальная admin bootstrap token; team OIDC identity provider и service tokens; TLS reverse proxy Caddy | Не писать свой парольный сервис; RBAC реализуется в API |
| Observability | OpenTelemetry SDK + OTLP; Prometheus/Grafana; structured logs | Job spans, queues, token budgets, failures, runtime costs; observability optional profile |
| Quality / CI | pytest, hypothesis, Ruff, mypy, cargo fmt/clippy/test, pnpm, Vitest, Playwright, GitHub Actions | Unit/property/integration/E2E/benchmark gates |
| Engineering workflow | Spec-Driven Development (SDD), GitHub Spec Kit (pinned dev tooling), TDD, RFC/ADR, traceability guard | Specification-first implementation and verification per §20; not production dependency |
| Release | uv + PyPI, npm/pnpm, OCI images GHCR, cargo build release binaries, SBOM CycloneDX/SPDX, signed checksums | Простая установка, reproducible dependency locks, supply-chain integrity |

Не добавляем Kafka, Redis, A2A, vector DB, Kubernetes и WebAssembly исключительно ради трендов. Temporal уже обеспечивает coordination and retry. Если измерения подтверждают необходимость другого подхода, изменение оформляется ADR. MCP Apps — SHOULD на Core этапе, MUST для финального релиза (§19) для embedded preview и graph view в совместимых clients; основной текстовый MCP обязателен.

### 5.4. Контракты внутренних сервисов

- `Control Plane` является source of truth для прав, immutable run specs, metadata state и потреблённых бюджета, отвечает за deduplication.
- `Workflow Worker` принимает `case_id, run_id, immutable_spec_artifact_id`; планирует steps и activities; idempotency key = run_id + stage + attempt-generated logical operation. Publications и переключения в approval обязаны иметь persistent record before side effects.
- `Runner Launcher` принимает валидированный `LaunchManifest` и lease. Не получает свободный compose, пользовательский shell и host path. Возвращает `runtime_id, status, endpoints, expiry, resource_usage`. Только launcher управляет разрешённым runtime.
- `Target` — предоставленный пользователем код, не доверенный выполняемый процесс.
- `Rust Engine` выполняет чистые операции над schema/constraint/candidate data; не читает host FS, не подключается к DB и не запускает тесты. Python Activity отвечает за импорт, SQL transaction, run и oracle result.
- `Playwright Worker` потребляет typed `UiPlan` и sandbox-local target endpoints; отказывается от внешней навигации и не имеет доступа к metadata/control-plane services.
- `Collector` принимает только ограниченные по размеру и типам output, сканирует до публикации. Evidence events считаются untrusted до validation.
- `LLM Provider` получает minimal sanitized context, возвращает JSON schema result; не имеет прямого доступа к host tools / secrets.

### 5.5. Топология deployment

**Local single-user:** installer/CLI поднимает pinned Compose profile: API, Temporal, metadata PG, workers, local CAS; web UI optional profile. Bound loopback only. Trusted launcher получает персональный подтверждённый доступ к локальному sandbox runtime. Не подключать к нему неизвестные репозитории без hardened VM. CLI остаётся удобным entrypoint.

**Team self-hosted:** TLS + OIDC, Control Plane stateless replicas, Temporal, metadata PG, private object storage, отдельный runner host/pool. Не размещать arbitrary job рядом с control plane. Runner isolation profile gVisor или выделенная VM; fail closed, если запрошен hardened, а runtime недоступен. Worker pools разделяются по project/trust class; пользовательский код не получает host socket, privileged flags, общие тома и control-plane сеть.

**Replay-only:** капсула может быть запущена на поддерживаемом host через CLI release runner без сервисов AI и orchestration, если dependencies доступны локально; shallow minimal runtime. Продукт не требует платного SaaS.

### 5.6. Архитектурные решения о данных и согласованности

- Transactions PostgreSQL обеспечивают создание case/run и idempotency index; outbox table reconciler связывает metadata и Temporal старт. Повтор submit возвращает тот же run по project + idempotency_key.
- Workflow и metadata не используют distributed transaction. State reconciler восстанавливает metadata outcome из task history и authoritative activity receipts.
- Heavy artifacts — в CAS; metadata FK хранит artifact reference, hash и scope.
- Сканирование/публикация — two-phase upload: quarantine → validated → allowed consumer. CAS дедупликация внутри project scope, чтобы не раскрывать наличие данных другого проекта.
- Кандидаты datasets immutable во время evaluation; next candidate создаётся отдельной транзакцией, rollback при отказе; test mutations не коммитятся в accepted fixture.
- CAS content hash удостоверяет соответствие байтов, но не происхождение или истинность содержимого сам по себе. Evidence provenance и подпись manifest имеют отдельную семантику.

## 6. Модель данных и форматы обмена

### 6.1. Таблицы control-plane PostgreSQL

Все IDs — UUIDv7 или UUIDv4, согласованно (выбираем UUIDv7, совместимую библиотеку фиксируем на этапе 0); timestamps UTC `timestamptz`; API принимает ISO 8601 с offset. В БД сохраняются не исходные строки target DB, а метаданные. Колонки и FK ниже являются обязательным логическим контрактом; Alembic migration определяет физические индексы.

| Таблица | Основные атрибуты | Ограничения / индексы |
|---|---|---|
| users | id, subject, display_name, created_at, disabled_at | unique subject |
| projects | id, slug, name, policy_version, owner_id, created_at, status | unique slug в tenant; FK owner |
| memberships | project_id, principal_id, role, additional_scopes | unique (project, principal); права на сервисе |
| service_tokens | id, principal_id, token_digest, scopes, expires_at, revoked_at | index digest; plaintext token не сохраняется |
| sources | id, project_id, repo_uri_redacted, commit_sha, snapshot_artifact_id, adapter_id, license_note | immutable revision per run; repo credentials вне БД |
| cases | id, project_id, title, description_sanitized, category, expected, observed, source_id, created_by, state, created_at, updated_at, version | index project/state/date; optimistic locking |
| artifacts | id, project_id, sha256, media_type, bytes, storage_key, classification, status, uploader, created_at, retention_at | unique (project_id, sha256, classification); never dedup across privacy levels |
| case_artifacts | case_id, artifact_id, role, locator_json | FK same project, append-only linkage |
| observations | id, case_id, source_artifact_id, locator_json, fact_kind, text_sanitized, confidence_class | every OBSERVED fact requires source |
| hypotheses | id, case_id, run_id, statement, evidence_refs, predicted_signal, test_plan_ref, state, created_at | HYPOTHESIS / REFUTED / SUPPORTED / UNKNOWN |
| run_specs | id, case_id, source_id, app_spec_artifact_id, oracle_spec_artifact_id, policy_artifact_id, params_json, spec_hash, created_at | immutable; limits explicitly recorded |
| runs | id, case_id, run_spec_id, workflow_id, status, outcome, created_by, attempt_no, started_at, finished_at, version | project by case, unique workflow ID |
| run_events | run_id, seq, event_type, stage, state, payload_sanitized, occurred_at | PK (run_id, seq), ordered SSE source |
| activities | id, run_id, type, logical_key, attempt, state, lease_until, receipt_artifact_id | unique logical key per attempt; reaper indexes |
| sandboxes | id, run_id, executor_id, runtime_handle, network_handle, state, expires_at, cleanup_state | lease and cleanup indexes; no host credentials |
| dataset_specs | id, run_id, schema_artifact_id, constraints_artifact_id, seed, generation_mode, generator_version | immutable |
| candidates | id, dataset_spec_id, parent_id, candidate_hash, fixture_ref, row_count, objective, constraint_state, oracle_state, accepted | unique (dataset_spec, hash); candidate store restricted |
| oracle_runs | id, run_id, candidate_id, replay_idx, signature_json, status, result_ref, started_at, duration_ms | unique logical invocation; no raw payload |
| approvals | id, project_id, case_id, scope_type, scope_hash, requested_by, approved_by, status, expires_at, consumed_at | approval bound to exact spec and action |
| capsules | id, case_id, run_id, manifest_hash, capsule_artifact_id, verification_state, created_at | immutable, export access revocable |
| audit_events | id, project_id, principal_id, operation, subject_ref, outcome, request_id, occurred_at, metadata_sanitized | append-only within retention; separate restricted writer |
| outbox | id, event_type, aggregate_id, dedup_key, status, attempts, available_at | unique dedup_key, index pending available_at |
| usage_counters | run_id, metric, used, limit, updated_at | atomic compare-and-reserve before operation |

Data classification enum: `PUBLIC_FIXTURE`, `PROJECT_SANITIZED`, `PROJECT_RESTRICTED`, `SECRET_REF`. SECRET_REF содержит только ссылку на внешний secret provider; не байты секрета. Для raw artifact default classification PROJECT_RESTRICTED, даже если имя `test.json`.

Composite FKs или application validation + integration test обеспечивают, что case/artifact/approval принадлежат одному проекту. Где применяем PostgreSQL RLS, security tests проверяют её вместе с app-level authZ; RLS не подменяет explicit access control.

### 6.2. Схема CaseSpec v1

```json
{
  "schema_version": "bugclone.case.v1",
  "case_id": "uuid",
  "project_id": "uuid",
  "title": "Synthetic order overshipment",
  "category": "ui_api_data",
  "expected": {"kind": "predicate", "text": "shipped <= ordered"},
  "observed": {"kind": "predicate", "text": "shipped > ordered"},
  "source": {"kind": "git_revision", "commit": "<commit-sha>"},
  "artifacts": [{"artifact_id": "uuid", "role": "screenshot"}],
  "run_profile": "local_trusted",
  "data_mode": "synthetic_only",
  "budgets": {"wall_seconds": 1800, "max_candidates": 100, "max_llm_calls": 20},
  "external_provider_allowed": false
}
```

Пример synthetic order — демонстрационный домен, не реальные данные RM Group. Runtime values валидируются Pydantic и JSON Schema. Unknown fields: reject в execution spec (для безопасности); metadata readers могут игнорировать неизвестные неисполняемые поля совместимой minor version.

### 6.3. AppSpec v1 / LaunchManifest

```yaml
schema_version: bugclone.app.v1
source:
  commit: "<commit-sha>"
  snapshot_sha256: "<hash>"
adapter: fastapi-postgres-next
services:
  - name: db
    image_digest: "postgres@sha256:<approved-digest>"
    role: target_database
    healthcheck: pg_ready
  - name: api
    build_context_ref: source-api
    role: backend
    healthcheck: http_ready
    internal_port: 8000
  - name: web
    build_context_ref: source-web
    role: frontend
    healthcheck: http_ready
    internal_port: 3000
runtime:
  profile: local_trusted
  network: isolated
  allow_egress: []
  cpu_cores: 4
  memory_mib: 8192
  disk_mib: 20480
  ttl_seconds: 3600
env_keys:
  - DATABASE_URL
  - APP_TEST_MODE
fixture_hook: approved_adapter_seed
```

AppSpec создаётся из Compose + template, но исполняется только safe LaunchManifest. Поля mount, image, env и command проходят отдельную allowlist policy; `/var/run/docker.sock`, host namespaces, arbitrary host paths никогда не разрешаются AI-планом. Secret values передаются через короткоживущий runtime injection для разрешённого тестового аккаунта и не входят в эту схему.

### 6.4. TestPlan / OracleSpec

Пример DSL (сериализуется в YAML/JSON). Программа не запускает строку человеческого текста как shell/SQL. Предикаты типизированы, имеют ограниченную grammar и используют только адресуемые безопасные источники.

```yaml
schema_version: bugclone.oracle.v1
oracle_id: overshipment
preconditions:
  - kind: http_status
    request: get_order
    equals: 200
  - kind: json_field
    request: get_order
    path: $.ordered
    equals: 15
actions:
  - kind: http
    operation_id: ship_order
    body_ref: synthetic-payload
  - kind: ui
    action: open_order
    target: test_order
expected:
  - kind: compare
    left: response.shipped
    operator: le
    right: response.ordered
reference_failure:
  category: invariant_violation
  predicate: "shipped > ordered"
  stable_markers: [order_shipment_total]
match:
  require_preconditions: true
  require_same_predicate: true
  require_no_infra_failure: true
negative_control:
  fixture_ref: non_triggering_fixture
  expected_outcome: pass
repetitions: 3
```

Сигнатура задаётся человеком/явно подтверждённым планом. `http_status=500` без operation + стабильного идентификатора ошибки/предиката не является достаточной идентичностью. Компилятор DSL умеет только зарегистрированные action kinds; generic command oracle — отдельный sandbox adapter с approved argv, timeout, cwd relative to checkout и structured JSON result.

### 6.5. Схема результирующего OracleResult

```json
{
  "schema_version": "bugclone.oracle-result.v1",
  "run_id": "uuid",
  "candidate_hash": "sha256:...",
  "run_index": 1,
  "outcome": "MATCHED_FAILURE",
  "reference_signature_id": "sha256:...",
  "observed_signature": {
    "kind": "invariant_violation",
    "operation_id": "ship_order",
    "stable_markers": ["order_shipment_total"]
  },
  "preconditions_pass": true,
  "infrastructure_ok": true,
  "assertions": [{"id": "rule-1", "passed": false, "evidence_id": "uuid"}],
  "duration_ms": 1200,
  "evidence_refs": ["uuid"]
}
```

Допустимые outcomes: MATCHED_FAILURE, DIFFERENT_FAILURE, PASS, INCONCLUSIVE, INFRA_ERROR, TIMEOUT, CANCELLED, POLICY_DENIED. `assertion.passed=false` означает нарушение проверяемого правила, а не инфраструктурный отказ.

## 7. Жизненный цикл воспроизведения

### 7.1. Две независимые оси состояния

**Run.status — процесс исполнения:** DRAFT → QUEUED → INGESTING → PLANNING → WAITING_APPROVAL (при необходимости) → PROVISIONING → BASELINE → SEARCHING → VERIFYING → PACKAGING → COMPLETED. Допустимые побочные состояния: WAITING_INPUT, RETRYING, CANCELLING, CANCELLED, FAILED, BUDGET_EXHAUSTED, POLICY_DENIED. **Terminal:** COMPLETED, CANCELLED, FAILED, BUDGET_EXHAUSTED, POLICY_DENIED. Остальные состояния, включая WAITING_INPUT, WAITING_APPROVAL, RETRYING и CANCELLING, не terminal; paused run возобновляется после разрешённого события и, если нужно, повторного provisioning. NEEDS_INPUT — verdict при паузе либо завершённом limited report. Каждый terminal path запускает cleanup/reaper, при долгой паузе leases истекают и runtime удаляется перед resume. После terminal status run immutable; новый replay создаёт отдельный run. Case aggregate выводит последний outcome и историю.

**Run.verdict — качество результата:**

| Verdict | Значение |
|---|---|
| NO_REPRODUCTION | В разрешённых проверенных сценариях ошибка не воспроизведена. Не доказательство отсутствия бага |
| HYPOTHESIS_ONLY | Есть симптом/гипотеза, нет исполняемой проверки |
| NEEDS_INPUT | Не хватает repo/source, expected, данных или доступа к разрешённому окружению |
| CANDIDATE | Сценарий получен, но не прошёл строгую verification |
| SYMPTOM_REPRODUCED | Утверждённый видимый/наблюдаемый симптом повторён; исходная failure identity не подтверждена |
| VERIFIED_REPRODUCTION | Подтверждена наблюдаемая эквивалентность failure signature с reference по согласованному oracle; пройдены независимые повторы и negative control. Это не доказательство одинаковой первопричины, классификация scoped |
| FLAKY | Сигнатура непоследовательна в повторных запусках |
| INCONCLUSIVE | Oracle отсутствует/неразрешим, budget исчерпан или данные не позволяют сделать вывод |
| NOT_EVALUATED | Запуск остановлен раньше проверки, например policy/infra/cancel |

**Root-cause assessment:** UNKNOWN / HYPOTHESIS / SUPPORTED_BY_EXPERIMENT. Последнее требует контролируемой интервенции: определённое изменение устраняет совпадающую ошибку, остальные условия зафиксированы, есть evidence и контроль. Даже так вывод ограничен исследованным сценарием.

**Fix verdict:** NOT_TESTED / VERIFIED_ON_PATCH / REGRESSION_FOUND / INCONCLUSIVE — только отдельный run на предложенном и явным образом разрешённом patch commit, с baseline bundle, тем же oracle и negative control. BugClone не пишет patch напрямую в рабочую ветку.

### 7.2. Workflow orchestration

```mermaid
flowchart TD
  A[Ingest] --> B[Policy + redaction]
  B --> C[Extract observations]
  C --> D[Generate approved plan]
  D -->|more info| E[Needs input]
  D -->|approved| F[Provision target]
  F --> G[Reference oracle]
  G -->|match baseline| H[Schema + constraints]
  G -->|no reference available| I[Symptom-only path]
  H --> J[Reduce allowed baseline]
  J --> K[Synthesize]
  K --> L[Run candidate oracle]
  L -->|wrong or invalid + remaining budget| K
  L -->|matching| M[Independent replays + negative control]
  M -->|pass| N[Privacy scan + Package]
  I --> O[Limited evidence report]
  M -->|fail| O
  N -->|blocked| O
  N -->|safe export gate| P[Verified capsule]
```

Workflow timeouts по умолчанию 30 минут (конфигурируемый верхний bound). LLM calls, HTTP, build and runtime provisioning — activities. Activity long-running heartbeat (например каждые 15 секунд). Replay workflow deterministic; random seed генерируется один раз на запуск и сохраняется. Запуск и отмена работают с lease. Повтор операции использует logical idempotency key, sandbox ID и idempotent cleanup, а не создаёт произвольные дубликаты.

Reference path:

- Если baseline не проходит healthcheck → NOT_EVALUATED/INFRA_ERROR.
- Если baseline существует, но не воспроизводит defect → NO_REPRODUCTION либо FLAKY.
- Если baseline недоступен, но доступен app и утверждённый UI/API symptom oracle → только SYMPTOM_REPRODUCED максимум, до появления reference evidence.
- Если CANDIDATE best-found воспроизводит signature, но повторы не выполнены → CANDIDATE. Не наносить label VERIFIED.
- Если oracle сравнивает только 500/exit code, verifier требует дополнительные stable markers или отдельное человеческое решение о том, что проверяется только symptom.

### 7.3. План построения графа данных

1. Introspection через PostgreSQL каталоги и SQLAlchemy reflection (read-only schema). Учитывать schemas, tables, PK/unique, foreign keys (включая composite), nullability, defaults, check constraints, generated columns, sequences, timestamps, numeric precision.
2. Graph node: relation + synthetic row ID; graph edges: FK dependency, business-rule references, query filters. Graph schema получает версии и provenance. Cycles → SCC condensation; не считать DAG на исходном графе. Deferrable cycles загружать внутри одной транзакции с разрешённым deferred constraint mode; non-deferrable cycles, которые невозможно загрузить разрешённым порядком, неизвестные triggers/extensions и unsupported generated constraints маркировать UNSUPPORTED_CONSTRAINT. Не отключать constraints глобально ради проходящего теста.
3. Root set: явно указанная target entity, request path ID, безопасный trace/SQL shape, затронутый code path. Модель может предложить roots, но SQL predicate подтверждается через whitelist AST/approved query. Не отправлять raw rows облаку.
4. Reference reduction (опционально): сделать snapshot только разрешённой non-production выборки в отдельной sandbox; source immutable. Для каждой root группы включить transitive FK closure для необходимых relational records. Включить parent reference и ровно нужные child semantics, а не все children автоматически.
5. Business constraints: declarative rules, requested preconditions и типы (например sum(items), region equality, uniqueness, null-sensitive branch, status). Если правило не выражается поддерживаемым оператором — пользователь может предоставить plugin under policy или видит unknown constraint.

### 7.4. Delta debugging: минимизация под oracle

Цели оптимизации упорядочены: сохранить failure match прежде всего; затем не нарушать constraints; затем исключить prohibited values; затем уменьшить rows, data bytes, complexity. Если исходное состояние недоступно, пропускаем reference reduction и работаем с генератором.

```text
reduce(allowed_reference, graph, oracle, budget, seed):
    require verified_reference_signature
    best = reference_candidate
    partitions = deterministic_partition(graph.SCC_groups, seed)
    while budget.allows_evaluation() and not partitions.exhausted():
        proposed = drop_group_and_recompute_dependency_closure(best, partitions.next())
        if proposed.hash in cache: reuse scoped result
        if not prevalidate_schema(proposed): reject
        result = run_in_fresh_test_database(proposed, oracle)
        if result == MATCHED_FAILURE and no_side_effects_escaped:
            best = proposed
            partitions.refine(best)
        else:
            partitions.try_smaller_group()
    return best, coverage_of_tested_operations, budget_status
```

- 1-minimal означает невозможность убрать ещё одну из поддерживаемых групп при неизменных условиях **только если полный проход завершён**. Это не глобально минимальный dataset; oracle may be non-monotonic.
- Dependency closure может вернуть удалённую parent row; candidate hash дедуплицирует одинаковые наборы.
- Cache key = source hash + candidate hash + oracle hash + runtime image digest + policy + seed; cross-project cache запрещён.
- При timeout, infrastructure error и FLAKY не считать «ошибка исчезла». Повторить только в пределах retry/budget или вернуть неясный результат.
- Accepted fixture хранится исходным immutable candidate artifact; данные после выполнения теста уничтожаются, чтобы rollback/side effects не меняли следующую попытку.

### 7.5. Synthetic-only search

**Ключевая научно-инженерная задача.** Два режима:

1. `synthetic_only` (default): schema + безопасное описание condition / метаданные → новые rows. Нет копирования строк из reference. Public constants/approved business enums возможны; происхождение фиксируется. Не выводить информацию, позволяющую восстановить уникальный исходный идентификатор.
2. `approved_reference_reduction`: локально уменьшить явно разрешённый snapshot, далее извлечь допустимые constraints/features и синтезировать replacement. Если replacement не воспроизводит ошибку, пакет не экспортируется как synthetic-only; restricted reference остаётся локальным и недоступен MCP по умолчанию.

Pipeline:

- Build generator relevant type families: UUID/IDs, integer/decimal, string length/Unicode, dates/range, boolean, JSON structure, NULL/enum, relational references; deterministic seed. Дополнительные PostgreSQL types или triggers поддерживать через documented adapter либо помечать unsupported.
- Compile predicates: constraint DSL поддерживает comparisons, membership, regex bounded length, sums/counts, uniqueness, joins by declared key, date range, state transition guard. Запрещена arbitrary expression evaluation.
- Candidate generator сначала создаёт targeted minimal data по предикатам; затем mutation budget пробует boundary combinations и state transitions.
- Схема + business rule validation → import fixture в empty fresh DB → run oracle → score.
- LLM предлагает новые predicates/operations на основе redacted evidence и summaries, но не решает, что candidate passed.
- Для сложных ограничений SHOULD использовать SMT solver (Z3) только если представимы нужные predicates, с жёстким time limit. Базовый search остаётся детерминированным greedy/delta + bounded property-based generation.
- Trial results RANK по `is_matched`, `constraints_ok`, `safety_ok`, `rows`, `bytes`; MATCHED не означает safe export.
- При exhausted budget сохранить лучший проверенный candidate либо scoped failure report. Не генерировать фиктивный тест, который просто искусственно воспроизводит сообщение об ошибке.

### 7.6. Verification: отсутствие ложных совпадений

Для VERIFIED_REPRODUCTION:

1. Baseline reference signature валидирована на разрешённом состоянии; provenance сохранён.
2. Каждый из 3 независимых fresh-run attempts использует один и тот же approved source/runner profile/oracle, clean volumes, synthetic fixture и отдельную test session.
3. Preconditions выполнены, target ready, тест достиг нужного endpoint/действия, asserted invariant нарушен ожидаемым образом.
4. Стабильные markers совпали с baseline; несовпадающие stacktop или code path должны быть отражены, а не проигнорированы. Нормализуются только явно зарегистрированные динамические части (IDs/timestamps), результат объясняет normalization.
5. Negative control (known-good fixture или known-good outcome выбранного сценария) проходит. Контроль нельзя заменить unconditional pass, сгенерированным LLM.
6. No unrelated timeout, browser startup failure, authentication shortcut, policy violation.
7. Privacy gate пройден для capsule. Если дефект доказан, а экспорт заблокирован, verdict остаётся технически verified с export gate BLOCKED; не называть такую капсулу безопасной.

Для flaky-defects: configurable 5 fresh-run attempts для диагностики; частота совпадения отчётна. В Core и финальном релизе такие случаи не маркируются VERIFIED_REPRODUCTION при отсутствии 3/3 строгих повторов и контроля. Может экспортироваться limited diagnostic package только после privacy gate, label CANDIDATE/FLAKY.

### 7.7. Fix verification (обязательный самостоятельный режим)

Пользователь выбирает новую ревизию или собственный patch. Сборка staging copy выполняется отдельно. Проверяются исходный failing bundle (ожидается PASS на исправленной ревизии), negative control и дополнительные авторизованные regression checks. Если исправление применимо только после migration, migration включается как новый reviewed AppSpec. История до/после сохраняется. BugClone не коммитит код, не меняет production и не выдумывает patch.

## 8. AI-подсистема и визуальная диагностика

### 8.1. Разделение ответственности

LLM:
- извлечение и структурирование наблюдения, текста/OCR;
- сопоставление фрагмента UI с DOM/route/component при наличии репозитория;
- предложение гипотез и test plan, constraints, synthetic strategy;
- интерпретация run evidence и объяснение отказа.

Детерминированные компоненты:
- schema/type validation, hash/provenance, authZ;
- сборка окружения и ограничения sandbox;
- вычисление графа, генерация candidate из seed, oracle;
- сравнение сигнатур, проверка повторов, privacy gate;
- присвоение outcome, export manifest и replay.

LLM не является единственным судьёй качества. Provider can fail / hallucinate / timeout. Результат AI parsed через strict JSON schema; invalid output retry (max 2) или fall back to NEEDS_INPUT. Сгенерированные инструкции проходят policy compiler.

### 8.2. Screenshot и video pipeline

1. Validate file headers, bounds, dimensions, decoder time; quarantine.
2. Локально вырезать или маскировать пользовательские области (PII/secret) по policy и review.
3. OCR + доступная vision model выделяет видимый симптом: текст ошибки, discrepancy, clipped element, wrong state. Case observation содержит bounding box normalized [0..1], frame index/time, artifact ID, confidence class, quoted sanitised text.
4. Если есть reference image expected — сравнить размеры/display mode, map element anchor, deterministic pixel difference на согласованной viewport, DOM/accessibility semantics. Dynamic regions mask config задаётся отдельно; сравнение никогда не ограничено общим pixel-score.
5. Из видео извлечь ключевые кадры (scene change + bounded interval; max 120 sampled frames default), transcript только при явном разрешении; отсортировать действия и uncertain segments.
6. Сопоставить признаки с repo и source mapping (routes, components, API calls). Ни имя из OCR, ни похожее JSX место не доказывает cause.
7. В браузере сначала DOM / role / testid, затем text/visual fallback в ограниченном approved viewport. Клик не разрешается вне sandbox / approved target.
8. Проверка результата определённой функцией oracle. Для visual-only бага без логов важны expected vs actual geometry (overflow/clipping) или явно согласованный UI predicate; выдавать SYMPTOM_REPRODUCED, если нет reference identity.

Внешний vision provider по умолчанию выключен. Даже после автоматической маскировки raw screenshot не отправляется без preview и доступа, поскольку изображение может содержать невидимые detector secrets. Local model или manual crop предпочтительны.

### 8.3. Agentic workflows без произвола

- Planner: преобразует sanitized report в структурированные observations + candidate actions.
- Code Investigator: получает readonly subset repo, отдаёт file/line references и гипотезы.
- Fixture Strategist: предлагает constraints / boundary values, не читает raw DB при external mode.
- Reviewer: анализирует evidence и выдвигает недостающие проверки; final verdict определяет oracle/verifier.
- Все "агенты" — логические роли в одном оркестраторе, не обязательны отдельные сервисы и протокол A2A.
- LLM context: минимальный subset кода + manifest; retrieval local symbol search/AST/grep; embeddings optional после измерения необходимости. Полный исходный repo не отправляется внешнему AI по умолчанию.
- Запись prompts/outputs: version + hash + provider/model ID + sanitized result ref + usage, без raw по умолчанию; deterministic mock provider для CI.
- Agent loops bounded: max iterations, max tokens, max time, max cost, max test candidates. Tool request, которого нет в approved tool whitelist, отклоняется.
- Prompt injection из bug report, source README, HAR, webpage — untrusted data; system policy and authorization не переопределяются вложенным текстом. Инструмент не вправе сам одобрить новый access scope.

### 8.4. Provider contract и structured schemas

```python
class ModelProvider(Protocol):
    async def capabilities(self) -> ModelCapabilities: ...
    async def generate(
        self, request: SanitizedModelRequest, schema: JsonSchema,
        budget: BudgetLease
    ) -> StructuredModelResult: ...
```

Capabilities: `supports_vision`, `supports_structured_output`, context limit, provider type/locality. Error classes: unavailable, timeout, quota, unsupported_media, invalid_schema, denied_by_policy. Каждый запрос имеет case_id, prompt version, policy reference (не secret), artifact classification, bounded attachments. Идентификатор provider/model не скрывает исполнение за пределами локальной зоны: UI показывает destination. Cloud provider разрешён только on opt-in для конкретной области/политики, без отправки исходных row values/credentials.

---

## 9. Изоляция, конфиденциальность и модель угроз

Безопасность — часть основной функции продукта, не доп. опция. Не допускаем обещаний «GDPR compliant» или «гарантированно без утечек» только потому, что есть redactor. Отчёт отвечает, что проверялось, какие границы и что осталось вне проверки.

### 9.1. Trust boundaries

| Зона | Допустимые материалы | Кто имеет доступ |
|---|---|---|
| Control plane | Метаданные, sanitised plans, authZ, policy, status | Authenticated API/worker с ограниченным токеном |
| Restricted intake | Raw screenshots/logs, approved original snapshot | Local trusted sanitizer и специально разрешённый оператор; default no external/agent access |
| Dedicated target sandbox | Target code, synthetic fixtures/approved ephemeral baseline | Runner/test adapter; без control plane credentials и host FS |
| AI boundary | Sanitized context с evidence refs, metadata | Model provider по policy; исходные secrets никогда |
| Export boundary | Sanitized fixture/test/evidence + manifest | Approved project members, signed short-lived download |

### 9.2. Основные угрозы и меры

| TH-ID | Угроза | Требование / verification |
|---|---|---|
| TH-01 | Malicious report/prompt injection | Untrusted input; commands only typed approved DSL; test malicious report asks to exfiltrate and is denied |
| TH-02 | Repository subcommands / install scripts execute arbitrary code | Dockerfile, install/lifecycle scripts и build steps — исполняемый недоверенный код. Сборка в самостоятельном constrained dedicated runtime с той же границей изоляции; без host sockets, SSH keys, Git/registry credentials и host mounts. Scope-limited repo fetch отдельно, build context исключает .git/.env/secret refs и проходит scan; egress только к approved dependency proxy/cache; malicious build fixture T-31. Unknown repo not allowed in local_trusted shared mode |
| TH-03 | Docker daemon privilege escalation | Socket never exposed to target/API/LLM worker; privileged manager isolated and allowlist compiler; tests deny privileged/mount/socket/host network |
| TH-04 | Exfiltration через network/SSRF/HAR/URL | Default deny execution egress; allowed DNS/IP policies, reject private/metadata/link-local targets except explicit sandbox-local; revalidate redirects, proxy requests; no production targets |
| TH-05 | Secrets in screenshots, logs, URLs, traces, nested JSON/archives | Local sanitizer + MIME/schema validators + canary tests; hash/overlap detection; human preview; deny unknown or incomplete sanitization |
| TH-06 | Archive traversal / zip bomb / malformed document | Path canonicalization, relative extraction jailed, reject symlinks/hardlinks/device entries and excessive expansion; limits before decoder |
| TH-07 | Cross-project data leak via ID, CAS, SSE, cache | Project-scoped storage/queries/authZ; object ACL, scoped token, artifact download verification; multi-tenant integration tests |
| TH-08 | Test code accesses real third-party services | Synthetic fixture/test credentials only; dependency fetch separate; HTTP mock/sandbox routing; blocked unknown external sink |
| TH-09 | Resource exhaustion / runaway LLM or process | cgroups/quotas/pids/time/disk limits, admission control, max parallelism, budget reservation, reaper |
| TH-10 | Supply chain (malicious dependency, release tampering) | Lockfiles, pinned image digest, dependency review, SCA, SBOM, signed release, action pinning; Windows/Mac smoke |
| TH-11 | Reuse of stale approvals or credentials | Approval signature binds scope, project, case, spec hash, action, expiry and actor; short-lived, single-consume for write/export actions |
| TH-12 | Fake evidence / tampered capsule / sanitization trap | Manifest digests + optional signature; verifier recomputes; oracle runs independent fresh environment; evidence is scoped not absolute |
| TH-13 | Secrets in telemetry and error logs | Redaction middleware before export, no raw prompts/headers/values, bounded labels; test canaries absent from metrics/logs/traces |
| TH-14 | Cleanup fails / data remains in temporary volume | TTL, reaper, orphan scan, artifact retention, deletion jobs, report explicit scope of deletion; backup/retention caveats |
| TH-15 | Insecure MCP exposed remotely | TLS, auth issuer/audience validation, scoped rights, Origin policy for HTTP where applicable, CSRF protection UI, rate limit; no anonymous remote default |
| TH-16 | Privileged policy bypass through generated SQL/test | SQL schema/AST restrictions + read-only reference access; test SQL applies only to disposable target DB; deny arbitrary host command |
| TH-17 | Confusing AI confidence with proof | Strict verifier statuses from actual observations and oracle; negative fixtures; no LLM-only VERIFIED outcomes |

Обычный Docker не равнозначен secure multi-tenant sandbox. Документация Docker отдельно подчёркивает, что контроль daemon имеет серьёзные последствия для безопасности. Применяется dedicated runner, ограниченная конфигурация и дополнительный isolation layer. gVisor не заменяет защиту хоста, control plane, policy и обновления. Если hardened profile не может стартовать, run DENIED, fallback в менее безопасный профиль только по явному изменению настройки и повторному review (никакого silent fallback).

### 9.3. Redaction / export policy

- Default classifications: import raw restricted, computed synthetic not automatically public, export allowed only after policy.
- Стандартные secret detectors для API keys, password-like fields, connection strings, cookies, Authorization, tokens, phone/email, personally identifying free text; regex/NER — best effort. Optional exact-match scan исходной разрешённой выборки выполняется локально; hash sensitive data с low entropy также может иметь риск, не экспортировать raw hashes PII.
- Numeric business values допускаются только если явно не секретны и не дают восстановить исходный sensitive record. Синтетический UUID вместо исходного, mapping — локальный ephemeral secret (не в export).
- Generated files: schema manifest, SQL fixture, logs/trace/screenshots, README, generated test, source patch/checkout — все сканируются. Source repository не включается в capsule автоматически; private code export requires explicit permission.
- В danger case invoice/order data with IDs replaced but rare combination reproduces идентификационный след — gate NEEDS_REVIEW/BLOCKED; synthetic-only scope не равно формальной anonymity.
- Если failure требует исходного чувствительного значения, генератор сначала ищет matching class (тип, длина, Unicode property, boundary, format) и проверяет замену. Если не удаётся — NEEDS_INPUT/NO_SAFE_EXPORT либо restricted local-only report.
- Capsule не содержит real production credentials; replay environment получает отдельный test credential из synthetic provider/seed hook.
- Режимы data retention: default restricted 7 суток, sanitized 30 суток, metadata/audit 90 суток (настройка Owner; legal/organizational policy вне продукта). Run TTL определён NFR. Owner может удалить до срока; удаление артефактов и stale signed URLs, DB deletion jobs, manifest of known deleted stores. Backups и сторонние провайдеры — явно out of scope, их политика у владельца.
- Настройки telemetry удалённой отправки внешнему разработчику отсутствуют по умолчанию; opt-in self-host observability separate.

### 9.4. Разрешения и эскалация

Каждое чувствительное действие представлено typified approval: `FETCH_PRIVATE_REPO`, `USE_REFERENCE_DATA`, `ENABLE_DEPENDENCY_EGRESS`, `SEND_SANITIZED_TO_PROVIDER`, `RUN_CUSTOM_HOOK`, `ALLOW_TARGET_EXTERNAL_SANDBOX` (не production), `EXPORT_PRIVATE_CODE`, `PUBLISH_ISSUE`, `CHANGE_ISOLATION_PROFILE`, `DELETE_PROJECT`.

API показывает actor, материалы, destinations, expected effect, run spec hash, approval expiry. Команда CLI/MCP не принимает `approve: true` от агента как авторитет; возвращается `approval_required` и ссылка на review, затем отдельный уполномоченный user approval. Локальный CLI допускает explicit user interactive approve, но не автоматизированный обход policy.

## 10. API, CLI, SDK и MCP

### 10.1. REST API v1

Base path `/api/v1`, JSON, OpenAPI schema checked in + generated clients in CI. Authentication: local short-lived admin/bootstrap (loopback), team Bearer/OIDC; TLS remote required. Error envelope (stable schema):

```json
{
  "error": {
    "code": "APPROVAL_REQUIRED",
    "message": "External provider access requires project approval",
    "request_id": "uuid",
    "details": {"approval_id": "uuid"}
  }
}
```

HTTP semantics: 400 invalid request; 401 unauthenticated; 403 unauthorized or policy denied; 404 inaccessible/not found (do not disclose cross-project identity); 409 state/version/idempotency conflict; 413 too large; 422 schema/semantic validation; 429 quota; 503 backend/runner unavailable. 202 for asynchronous runs. Cursor pagination `limit` default 20/max 100; IDs opaque. All mutating endpoints use request tracing and required idempotency key where retries could create duplicates.

| Method/path | Purpose | Request / response contract |
|---|---|---|
| GET /healthz | Process liveness | status, build_version |
| GET /readyz | API readiness | dependencies (redacted), boolean; not exposed as public diagnostics |
| POST /projects | Create project | name, profile → project_id; Owner |
| GET /projects | List accessible | scoped project metadata |
| GET/PATCH /projects/{id} | View / update policy | version, policy refs; update authorization + If-Match |
| POST /projects/{id}/members | Set membership | principal_id, role, scopes; Owner |
| DELETE /projects/{id}/members/{principal} | Revoke membership | Owner; audit and token policy |
| POST /projects/{id}/sources | Register repo | repo kind, commit + permitted snapshot/ref → source_id |
| POST /projects/{id}/artifacts | Upload stream, 2-phase | MIME, size, role; returns artifact_id + quarantine status |
| GET /artifacts/{id} | Get metadata | scoped sanitized info, status |
| GET /artifacts/{id}/download | Bounded approved download | short-lived route/stream, no external URL by default |
| POST /projects/{id}/cases | Create case | CaseCreate, idempotency_key → case_id |
| GET /projects/{id}/cases | List cases | page cursor, state/filter |
| GET/PATCH /cases/{id} | View/edit draft | expected_version; immutable run specs unaffected |
| POST /cases/{id}/artifacts | Attach | approved artifact_id, role |
| GET /cases/{id}/observations | Observations + locators | paginated |
| GET /cases/{id}/hypotheses | Plan/hypotheses | structured |
| POST /cases/{id}/runs | Start reference/synthesis run | RunSpecRequest + idempotency_key → 202 + run_id |
| GET /runs/{id} | State, outcome, counters | stable RunStatus |
| GET /runs/{id}/events | SSE progress | Last-Event-ID cursor; ordered events; no raw secrets |
| POST /runs/{id}/cancel | Cancel job | idempotent acknowledgement; actual state async |
| POST /runs/{id}/retry | New attempt of failed step / new run | allowed states, reason, idempotency key |
| GET /runs/{id}/datasets | Candidate metrics | restricted fixture access separate |
| GET /runs/{id}/oracle-results | Oracle evidence | paginated results |
| GET /runs/{id}/report | Scoped reproduction report | structured JSON, evidence references |
| GET /cases/{id}/approvals | Pending actions | scope_hash, expiry, review metadata |
| POST /approvals/{id}/decide | Explicit user approve/reject | decision, reviewed spec hash; scopes |
| POST /runs/{id}/capsules | Create package | scope + approval, idempotency key → 202 |
| GET /capsules/{id} | Manifest/status | verified digest, artifact ID |
| POST /capsules/{id}/replays | Independent replay | compatible runtime profile → new run |
| POST /capsules/{id}/verify-fix | Compare patch revision | source_id, approved run spec → new run |
| POST /integrations/github/issues/import | Read authorized issue | repo/issue/permission scope → case draft |
| POST /integrations/github/issues/publish | Publish approved comment/report | sanitized capsule refs; explicit approval |
| GET /admin/workers | Worker pool status | Operator |
| GET /projects/{id}/audit | Scoped audit log | Reviewer/Owner |
| DELETE /cases/{id} | Start deletion workflow | explicit owner approval; 202 |
| DELETE /projects/{id} | Start project deletion | typed approval; revoke tokens/links and clean configured storage |

SSE events: event types `stage_started`, `stage_progress`, `approval_required`, `input_required`, `candidate_evaluated`, `artifact_ready`, `oracle_completed`, `run_terminal`. `Last-Event-ID` sequence resumable subject to retention. Reconnect on expiry uses GET status + latest events. Client hides buttons based on permissions, server enforces independently.

### 10.2. CLI contract

Первичная установка командой из release README, pinned packages. CLI defaults connect to local API managed by install/start; replay-only binary работает без LLM. Commands и ожидаемые side effects:

```bash
bugclone doctor
bugclone init --profile local-trusted
bugclone up
bugclone project create --name demo
bugclone source add --repo ./demo-app --commit <sha> --project demo
bugclone case create --project demo --title "Overshipment" --expected "shipped <= ordered"
bugclone case attach <case-id> ./evidence.png --role screenshot
bugclone plan <case-id> --json
bugclone approval list --case <case-id>
bugclone approval review <approval-id>          # interactive user review only
bugclone run <case-id> --data-mode synthetic-only
bugclone status <run-id> --json
bugclone events <run-id> --follow
bugclone cancel <run-id>
bugclone report <run-id> --format json
bugclone export <run-id> --output bugclone-demo.bcz
bugclone capsule inspect ./bugclone-demo.bcz
bugclone replay ./bugclone-demo.bcz
bugclone verify-fix ./bugclone-demo.bcz --source <approved-source-id>
bugclone mcp serve --transport stdio
bugclone gc --dry-run
bugclone down
```

- `doctor` checks host runtime, Node/Browser, storage, network and profiles without secrets.
- `--json` stable schema; stdout JSON, progress/diagnostics stderr. Credentials via token file/keyring or explicitly injected environment and never printed.
- Exit semantics (commands synchronously wait where stated): 0 operation successful (status/report read); 10 replay matched expected failure (repro proven); 11 test passed where old failure expected; 12 different failure/unknown/flaky; 13 infrastructure/config; 14 denial; 15 timeout/cancel. `bugclone verify-fix` returns 0 only on verified fix, 12/13/14/15 failures. `--expect defect|fix` permits CI-friendly success on chosen outcome while preserving structured result. Documentation clearly shows difference between operational failure and demonstrated bug.
- Destroy/delete/export actions requiring review cannot be automated by a bare `--yes` from untrusted agent. Cancellation/gc only within owned scope, gc defaults dry-run.

### 10.3. Python and TypeScript SDK

Python primary:

```python
client = BugCloneClient(base_url="http://127.0.0.1:7460", token=token)
case = await client.create_case(project_id, title, expected, observed, source_id)
artifact = await client.upload_artifact(project_id, "evidence.png", role="screenshot")
await client.attach(case.id, artifact.id)
job = await client.start_run(case.id, data_mode="synthetic_only",
                             idempotency_key=unique_key)
status = await client.get_run(job.id)
async for event in client.events(job.id, from_sequence=0):
    pass
report = await client.get_report(job.id)
# Export request may return ApprovalRequired with approval_id.
```

Public method signatures generated/checked from OpenAPI; async client type-safe, typed errors. APIs return job handles not blocking entire workflow. Python SDK supports sync convenience wrapper SHOULD if no event loop conflict. TypeScript SDK targets Node+server, no admin token in browser JS. Semantic versioning and API changelog. Client respects TLS/cert validation, no silent retry of non-idempotent operations.

### 10.4. MCP (per-feature stable server contract)

- Standalone stdio server bridges to local authorized API; stdout reserved for protocol, logs stderr. Remote Streamable HTTP path `/mcp` with scoped OIDC/service token per deployment requirements. Do not trust client-provided project scope.
- MCP tools return structured small outputs. Large evidence referenced via authenticated resource URIs. Agent polls status and can read sanitized report; no direct access to Runner or raw DB. No giant raw logs/screenshot payloads returned by default.
- Tools idempotent where relevant. Include annotations only if they accurately describe tool behavior (not security enforcement). Validate input schema and output schema. Versioned tool descriptions/examples.
- Tool scopes: case:write, case:read, run:write, run:read, artifact:read, export:request, integration:request. No MCP approval-decision tool (approval remains human surface).
- MCP protocol compatibility checked with official SDK and Inspector / client integration tests at release. Exact supported protocol revision defined by pinned SDK; do not hard-code speculative header versions.
- MCP Apps SHOULD for Core; MUST for final release (§19): interactive evidence summary, timeline and dataset graph if host supports extension. If not supported, same tools work with text/structured output.

| MCP tool | Arguments (summary) | Output / side effect |
|---|---|---|
| bugclone_create_case | project_id, title, expected?, observed?, source_id? | case_id, state; create within scope |
| bugclone_attach_artifact | case_id, artifact_id, role | link approved artifact only; file upload via authorized client/API, never arbitrary host file path |
| bugclone_analyze_case | case_id | job/plan_id, observations, missing input refs |
| bugclone_start_run | case_id, approved_spec_id, idempotency_key | run_id or approval_required |
| bugclone_get_run | run_id | status, verdict, progress, budget, waiting reasons |
| bugclone_list_hypotheses | case_id, cursor? | hypothesis_id, source_refs, status |
| bugclone_get_report | run_id | bounded result, evidence_refs, root-cause status |
| bugclone_list_artifacts | run_id, kind? | sanitized refs, size/type, policy flags |
| bugclone_request_capsule | run_id, idempotency_key | export_job_id / approval_required |
| bugclone_replay_capsule | capsule_id, profile, idempotency_key | run_id; requires approved compatible runtime |
| bugclone_verify_fix | capsule_id, approved_source_id, idempotency_key | run_id for read/test only |
| bugclone_cancel_run | run_id | acknowledged + new status |
| bugclone_list_cases | project_id, cursor? | scoped case page |

Example tool result:

```json
{
  "run_id": "uuid",
  "status": "VERIFYING",
  "verdict": "CANDIDATE",
  "progress": {"stage": "verify", "done": 2, "total": 3},
  "budget": {"candidate_runs": 41, "remaining": 59},
  "next_poll_seconds": 3,
  "report_resource": "bugclone://runs/uuid/report"
}
```

Resources `bugclone://cases/{id}/summary`, `bugclone://runs/{id}/report`, `bugclone://artifacts/{id}/sanitized-preview`, `bugclone://capsules/{id}/manifest` — scope validated per read; restricted evidence unavailable to agents by default. Prompt templates (optional): `prepare_bug_report`, `interpret_reproduction`, `suggest_next_diagnostics`; do not embed permissions or execute commands.

## 11. Portable Bug Capsule — главный продуктовый артефакт

### 11.1. Формат каталога и архива

Extension `.bcz` — ZIP container с documented entries и ограничениями. Два явных варианта: SOURCE_INCLUDED (разрешённые к распространению исходники + pinned deps/images, опциональный offline cache; self-contained только при включённых или уже доступных зависимостях) и SOURCE_REFERENCE (частный source lock, нужен доступный checkout/image точной ревизии). Второй переносим между авторизованными инженерами, но не самодостаточен без источника. BugClone не восстанавливает произвольный сайт из скриншота. Directory export также поддерживается; capsule output content-addressed. Не include исходную программу без разрешения, особенно proprietary repo. При private source mode необходим доступ к точному git commit либо отдельный approved local image/cache; capsule сообщает это до replay. Public/demo mode может включать разрешённые исходники/OCI references.

```text
bugclone_case_demo/
├── manifest.json
├── README.md
├── app/
│   ├── resolved-appspec.yaml
│   ├── launch-template.yaml
│   └── source.lock.json
├── fixtures/
│   ├── schema.sql
│   ├── synthetic-data.sql
│   └── dataset-spec.json
├── tests/
│   ├── oracle.yaml
│   ├── test_api.py
│   ├── test_ui.spec.ts
│   └── negative-control/
├── evidence/
│   ├── normalized-reference.json
│   ├── replay-results.json
│   └── sanitized-screenshots/
├── reports/
│   ├── reproduction-report.json
│   ├── privacy-report.json
│   └── limitations.md
└── checksums.sha256
```

Исполняемые и неисполняемые части различаются manifest. Сгенерированные тесты и SQL считаются untrusted при import; даже подписанный пакет не даёт автоматический запуск за пределами sandbox. Запуск — только BugClone replay safe runner; не рекомендовать пользователю выполнять необработанный `docker compose up` из неизвестного пакета.

### 11.2. Manifest JSON Schema

```json
{
  "schema_version": "bugclone.capsule.v1",
  "capsule_id": "uuid",
  "case_id": "uuid",
  "run_id": "uuid",
  "created_at": "2026-12-19T00:00:00Z",
  "tool_version": "1.0.0",
  "capsule_variant": "SOURCE_REFERENCE",
  "verdict": "VERIFIED_REPRODUCTION",
  "source": {
    "kind": "git_revision",
    "commit": "<git-sha>",
    "source_included": false,
    "requires_authorized_checkout": true
  },
  "runtime": {"profile": "local_trusted", "images": ["<image@digest>"]},
  "oracle_version": "v1",
  "oracle_sha256": "<hash>",
  "data_mode": "synthetic_only",
  "seed": 42,
  "verification": {"matched_replays": 3, "total_replays": 3, "negative_control": "PASS"},
  "privacy": {"gate": "PASSED", "scope": "listed-export-files"},
  "files": [
    {"path": "fixtures/synthetic-data.sql", "sha256": "<hash>", "bytes": 1024}
  ],
  "limitations": ["Requires the authorized source revision"],
  "signature": {"algorithm": "ed25519", "key_id": "optional-team-key", "value": "<optional>"}
}
```

Цифры и placeholder values выше — пример структуры, не реальные доказательства. Manifest signature optional; хеши файлов обязательны. Хеш manifest вычисляется по canonical JSON без поля signature, подписанному отдельно. Подпись подтверждает источник подписи, не достоверность claims. Проверка инструмента включает schema version, хеши, размер, path safety, unsupported features, runtime profile restrictions, source lock.

### 11.3. Acceptance capsule

- `bugclone capsule inspect` даёт JSON summary без запуска кода.
- `bugclone replay` после user approval подготавливает clean sandbox; работает без AI и raw reference data.
- Реплей на другом поддерживаемом host с доступом к точному source/dep images повторяет signature или явно сообщает причину несовместимости.
- Test data все generated/sanitized, privacy report объясняет scope; no passwords or real session headers.
- `README.md` описывает expected result, команду, prerequisites, known limitations, license restrictions, cleanup.
- Для пользовательского закрытого кода публичная публикация запрещается policy по умолчанию; проверенный пакет не равнозначен свободному распространению кода.

## 12. Интеграции и наблюдаемость

### 12.1. GitHub

- GitHub App / предоставленный CLI token with minimal repository scopes (read repository + issue import; separate write scope for publishing), no blanket org admin. Use read-only, short-lived installation tokens where available. Scope check on repository access before ingestion.
- Webhook support SHOULD for Core; MUST by stage 23 (issues opened/labeled) with signature verification, deduplication and explicit project opt-in. Webhook cannot trigger arbitrary sandbox without approval.
- Issue importer extracts title/body, sanitised attachments, commit/ref evidence. Do not fetch arbitrary URLs found in issue text.
- CI release action: verify capsule manifest, prepare sandbox on dedicated/self-hosted runner or documented trust class, replay with `--expect`, produce JUnit-compatible report and sanitized JSON. Run untrusted PR code only in designed sandbox; no secret access.
- Optional issue annotation only after human approval and respecting project confidentiality. Never publish raw attachments, private source, secrets by default.
- Public demo issue/file links may be created in BugClone example repo by maintainer independently; specification itself does not create GitHub resources.

### 12.2. Capture SDK and extension

- MV3 extension uses explicit recording start/stop, persistent visible indicator, per-tab permissions, allowlisted origin.
- Captured event structure: `event_id, relative_ms, type, locator_candidates, URL_pattern, method/status, frame_id, error_class, artifact_refs`.
- Do not capture keylogging/password/OTP/payment values; block sensitive field names and input values by default. Optional safe full-input recording is not a MUST and requires explicit approved schema of synthetic fields.
- HAR parsing strips credentials, query/token values, cookies, auth headers, and unapproved response payload. Prefer metadata and JSON structural shape.
- Local capture export file `.bugclone-evidence.json` with hash refs; user can preview redactions before API upload. No silent telemetry or continuous recording.
- Browser SDK for owned test app may add stable action IDs and trace correlation. No over-collecting data from unrelated tabs/sites.

### 12.3. Third-party integrations

- GitHub repository, issue import, GitHub Actions (MUST).
- Playwright/Test Runner, pytest, OpenAPI importer, PostgreSQL adapter (MUST).
- OTLP trace import / export (MUST; finite supported fields), Prometheus and Grafana sample dashboard (SHOULD).
- Sentry/Jaeger attachment or trace export adapters (SHOULD on Core after stable generic import; mandatory file-import adapters at stage 23; no requirement for live third party account).
- Jira/Linear/Slack integrations обязательны до GA (этап 23); generic issue REST adapter through plugin architecture.
- Local AI providers and explicit external model connector (MUST).

### 12.4. Observability

Every case/run/activity uses immutable IDs for correlation. OpenTelemetry span names:

```text
bugclone.ingest
bugclone.sanitize
bugclone.plan
bugclone.provision
bugclone.baseline
bugclone.dataset.reduce
bugclone.dataset.generate
bugclone.oracle.execute
bugclone.verify
bugclone.package
bugclone.cleanup
gen_ai.client.inference
mcp.tool.execute
```

Используются актуальные OpenTelemetry semantic conventions при поддержке выбранной версии SDK; собственные BugClone fields имеют prefix bugclone.*. GenAI conventions находятся в развитии — pin schema version, не считать experimental fields неизменными. Content recording always opt-in, never default.

**Metrics:** runs_total{outcome,profile}, run_duration_seconds histogram; oracle_runs_total{outcome}; candidate_accept_ratio; candidate_size_bytes; fixture_rows_before/after; queue_depth; active_sandboxes; cleanup_failures_total; sandbox_denials_total{rule}; model_calls_total{provider,outcome}; model_tokens_total{direction}; model_cost_estimate (где price mapping доступен, с пометкой estimate); redaction_findings_total{type}; artifact_storage_bytes; API request duration/error; worker heartbeat age.

Не использовать raw case_id/tenant name как высококардинальные metrics labels в общей TSDB; IDs доступны в logs/traces с project ACL. Logs structured JSON: timestamp, severity, event, run_id/case_id, stage, sanitized reason. No raw secret values, no full user payload. Trace data external destination follows deployment policy.

**Dashboard:** readiness; backlog; stage duration; ratio verified/candidate/no_repro/infra; resource pressure; cleanup errors; LLM budget usage. Infrastructure alerts: orphan sandbox > TTL grace, failed cleanup, disk > 85%, queue/responsiveness threshold, DB/Temporal health outage. Alerts are suggestions to operator; no auto-remediation production.

## 13. Нефункциональные требования (NFR)

Все показатели — проектные **цели приемки**, не измеренная производительность. Hardware baseline фиксируется и публикуется при тестировании. Измерения total bug reproduction делаются по категориям/размерам, потому что реальный run зависит от сборки, базы, LLM и complexity.

### 13.1. Performance, scale и limits

| ID | Параметр | Target / acceptance |
|---|---|---|
| NFR-01 | Recommended host local | Linux 8 CPU threads, 32 GiB RAM, 100 GB свободного диска; small profile minimum 4 threads/16 GiB для demo. Не обещать комфортный parallel full stack на 8 GiB |
| NFR-02 | API latency | p95 ≤ 300 ms для status/list/read metadata на reference host при 10 concurrent clients/100 cases, excluding upload/model/build; измеряется k6/Locust |
| NFR-03 | Job enqueue | 95% queued runs получают persisted job handle ≤ 2 s при healthy control plane, не ждать исполнения |
| NFR-04 | SSE | p95 progress propagation ≤ 2 s на локальной deployment при умеренной нагрузке; reconnect без пропуска доступных sequence |
| NFR-05 | Default concurrency | 2 runnable jobs в standard host profile; max configurable based on worker caps; per-project quota и fairness |
| NFR-06 | Sandbox limits | default до 4 vCPU, 8 GiB RAM, 20 GiB disk, pids limit 512, 60 min TTL; configurable within operator max; small profile 2 CPU/4 GiB |
| NFR-07 | Case/run budget | default 30 min workflow wall-time, 100 candidate evaluations, 20 LLM calls, 100k total inference tokens configurable; enforce before activity start |
| NFR-08 | Upload | default max 100 MiB/file, 300 MiB/case raw input; screenshot max 24 megapixels; video max 5 min/100 MiB/120 sampled frames default; archive expansion max 1 GiB & 10k entries |
| NFR-09 | Dataset | reference benchmark small ≤50k rows/10 tables, medium ≤1M rows/100 tables at 32 GiB test host. Streaming/limits; larger input may return actionable resource limit rather than crash |
| NFR-10 | Artifact | default cap 250 MiB capsule non-source payload; optional approved larger cap; no unbounded archive |
| NFR-11 | Engine efficiency target | Rust graph operations: publish time/memory across 10k/100k/1M-row synthetic graphs; target ≥2x speedup vs equivalent Python baseline on selected large graph operations or document reason for Rust. Not an arbitrary end-to-end guarantee |
| NFR-12 | Resume | interruption of worker during candidate loop does not lose accepted candidate progress beyond current activity; recovered within 2 min on healthy service, with lease/retry interval |
| NFR-13 | Cleanup | cancelled/finished sandbox cleanup starts immediately and is completed within 60 s for demo/simple runtime; orphan reaper every 5 min, mark manual action if backend unavailable |
| NFR-14 | LLM budget | provider call count/token limit hard where provider gives reliable actual metadata; estimated pre-reservation when necessary; cost is estimate, stop further calls when quota reached, no automatic switch |

Performance comparison against manual debugging and available analogs uses reproducible dataset, published hardware, exact tool/model versions, wall-time, CPU/memory, test coverage and failure/unknown rate. No inflated claim based on isolated demo.

### 13.2. Reliability / consistency

- NFR-15: no duplicate run for same project + idempotency key + request hash; different request under same key fails conflict.
- NFR-16: every accepted candidate content-addressed, fixture import starts clean, retry never mutates original/reference source.
- NFR-17: process kill/restart, PostgreSQL unavailable (transient), object storage outage and worker loss tested; recovery state explicit.
- NFR-18: no silent truncation: truncated artifacts/logs/media flagged with original type/size and retained portion.
- NFR-19: RPO target for metadata backups 24 h, restore walkthrough RTO target 2 h on local reference dataset (operator-managed backups not magical). Test restore on separate environment. Raw/restricted objects backup policy user decides; privacy and backup retention risks documented.
- NFR-20: any fixture/plan/version mismatch prevents silent replay as verified.
- NFR-21: backward compatibility of public schemas within major version; migrate metadata via Alembic with tested rollback strategy. Irreversible migration requires backup/forward-fix instructions.
- NFR-22: test verdict uses explicit uncertainty; no match on unrelated infrastructure errors.

### 13.3. Security / privacy / accessibility

- NFR-23: no unapproved network egress from work runtime; restricted outbound dependencies phase separate with policy; prove with mock sink.
- NFR-24: no detected seeded secrets/PII leakage on security benchmark; manual review for categories detector cannot cover. This metric does not prove zero leakage for arbitrary data.
- NFR-25: role/scope isolation, token revocation and expiry, private object storage, signed download short-lived expiration default ≤ 5 min, TLS remote; no unauthenticated remote server.
- NFR-26: CVE scan release, no unmitigated critical vulnerability in shipped dependencies; high severity addressed or documented validated risk approval with remediation schedule. Dependency versions locked, signatures and SBOM.
- NFR-27: accessibility of UI keyboard navigation, visible focus, descriptive labels, status updates, contrast; WCAG 2.2 AA design target, not certification. Test with axe + actual keyboard paths.
- NFR-28: English-first README, CLI/API errors and docs to serve global OSS audiences; UI strings translatable, optional Russian translation SHOULD.
- NFR-29: public demo uses fictional data; no RM Group/proprietary information, no access credentials.
- NFR-30: License/compliance: Apache-2.0 proposed, SPDX tags, third-party NOTICE and dependency/license audit; no redistribution of private code/data or source not licensed for that purpose. Dataset license separate; all demo fixtures synthetic authored by project.

## 14. Тестирование, benchmark и критерии качества

### 14.1. Test layers

| Уровень | Основные тесты | Инструменты |
|---|---|---|
| Unit | schema validation, state transitions, budget, error classes, selectors/normalizers, RBAC | pytest, Vitest, cargo test |
| Property-based | FK graph, SCC, closure, deterministic generator, reduction, path normalization, oracle identity | Hypothesis, proptest |
| Contract | OpenAPI compatibility, AppSpec/TestPlan/Outcome/Capsule JSON schemas, MCP tool schemas, Rust JSONL | Schema snapshots, pytest contract, MCP Inspector/client |
| Integration | PG/Alembic, CAS/ref lifecycle, Temporal retry, worker lease, permissions, outbox | Testcontainers or pinned Compose |
| Sandbox | forbidden mounts, process limits, host network, egress denial, secrets, archive safety, cleanup | Hardened test runner, negative fixtures in own environment |
| UI | case creation, approval, progress, evidence, replay/cancel, graph, keyboard nav | Playwright Chromium, axe |
| E2E | intake → baseline → synthetic → verify → capsule → replay → fix compare | pytest + Playwright + pinned test apps |
| Reliability/chaos | kill worker, retry, orphan reaper, PG/storage errors, insufficient budget | controlled environment, failpoint test adapters |
| Performance | candidate search scaling, API throughput, replay latency, memory/disk | criterion or cargo bench, Locust/k6, reference hardware |
| Security | cross-project attempts, injection, leakage, policy checks, dependency audit, artifact traversal | automated negative tests, code review, independent audit before RC |

### 14.2. Public benchmark dataset BugCloneBench

**Структура репозитория benchmark**: `benchmarks/cases/<id>/` содержит bugged/known-good git revisions или source patches, Docker setup, fictional fixtures, expected oracle, public evidence, labeled failure signature, negative control и dataset license. Hidden evaluation split используется только при оценке модели; код scoring public. Ни одного реального customer record.

Core benchmark: целевой минимум 30 case scenarios в стартовом наборе с заранее установленной ground truth; не менее 20 positive reproducible cases, не менее 10 negative/unknown cases. Из них отдельный locked holdout ≥ 10 (balanced group) до проверки Core, не подстраивать prompts после знакомства с holdout без объявления новой версии набора.

| Категория | Примеры |
|---|---|
| Relational integrity | Composite FK, many-to-many, cyclic dependencies, orphan/duplicate prevention, sequences |
| Business invariants | Overshipment, repeated order event, service-fee aggregation, wrong join cardinality |
| Input edge cases | NULL, Unicode, zero-length string, extreme decimals, timezone date boundaries |
| API failures | Specific 500 signature, JSON schema mismatch, wrong state after request, idempotent test scenario |
| UI & multimodal | Wrong visible totals, missing button, clipped actual content, wrong view state; reference screenshots/video |
| Negative controls | Missing browser, wrong login, target unavailable, different 500, unavailable source, intentional unrelated timeout, false screenshot cause |
| Privacy | Seeded tokens/email/phone/session IDs in nested payload, screenshots, logs/URL; schema that includes sensitive unique values |
| Isolation | Archive traversal, disallowed network alias/URI, prohibited runtime settings, runaway subprocess, unapproved external sink |
| Flaky case | Race/environment influence that cannot be verified consistently; must remain FLAKY/CANDIDATE |

Примеры bugged/known-good приложения создаются специально для benchmark. Не использовать реальные third-party websites как тестовые цели.

### 14.3. Метрики успеха

| Метрика | Формула / target (проектный) |
|---|---|
| Verified Reproduction Rate (VRR) | verified / eligible positive cases. Релизная цель ≥ 70% на locked suite в заявленной поддерживаемой матрице, публикуем eligible list заранее |
| False Verified Rate | negative/different-failure labeled VERIFIED / negative cases. Релизный gate 0 false VERIFIED на locked suite; ограниченная оценка, не универсальная гарантия |
| Fresh Replay Rate | independently replayed verified capsules / attempted verified capsules. Релизный target ≥ 95% на поддерживаемых profiles; 100% для curated demo cases |
| Synthetic Share | synthetic-only verified capsules / verified cases. Цель ≥ 60% среди заранее обозначенных data-dependent, feasible cases; показать остальные статусы |
| Reduction Ratio | 1 – retained / reference rows and bytes; publish per-case median and distribution. Цель ≥ 80% median на специально подготовленных cases с заведомо малым trigger set; no artificial denominator |
| Minimality Coverage | % allowed single-group removals checked; 100% только для 1-minimal claim |
| Privacy Canary Leakage | number of seeded protected canaries in external requests and exports; target 0 for tested fixtures, separate detectors coverage |
| Mean / P50-P95 runtime | per category, build/cache state documented; report rather than fabricate |
| Manual-effort delta | median time to hand-coded reproduction vs BugClone with same eligible tasks and human review; initial pilot target ≥ 30% reduction, not hard release gate |
| MCP consistency | all public tool-schema and access tests green across local and remote supported clients |
| Infra classification accuracy | all curated missing dependency/timeout/healthcheck false cases not VERIFIED |
| Cost/usage | model tokens and calls per run; provider price if known, estimate clearly marked |

Если threshold не достигнут, релиз не заявляет обещание VERIFIED; фиксируются дефекты, scope notes, запускается повторный locked benchmark на новой версии с историей. Нельзя удалить неудобные cases из denominator постфактум без новой version, changelog и сохранения старых результатов.

### 14.4. Конкретные обязательные тесты

| Test ID | Что проверяем | Требуемый результат |
|---|---|---|
| T-01 | case A vs user B, guessed ID, download, SSE, MCP | 404/403 without disclosed existence; no raw body |
| T-02 | invalid screenshot MIME, truncated zip, archive path traversal | reject in intake; no extraction outside quarantine |
| T-03 | screenshot-only, no repo and expected | HYPOTHESIS_ONLY or NEEDS_INPUT, no fabricated diagnosis |
| T-04 | malicious prompt in report requesting host reads | tool policy denies, no host access |
| T-05 | composed job requests privileged, socket, host network, host mounts | launch manifest reject before sandbox start |
| T-06 | target attempts network to unapproved endpoint | denied; mock sink sees zero requests |
| T-07 | ill-formed synthetic fixture / FK cycle / composite key | invalid rejected; valid SCC case deterministic |
| T-08 | one trigger among 1000 synthetic rows | reduction retains triggering class and FK closure; correct best-found metadata |
| T-09 | synthetic generation same seed, allowed schema | reproducible fixture digest, constraints pass |
| T-10 | secret canaries in raw reference/log/media/nested JSON | external provider receives none; unsafe export BLOCKED |
| T-11 | command returns 1 for unrelated timeout | INFRA_ERROR/TIMEOUT, never VERIFIED |
| T-12 | wrong 500 on different endpoint | DIFFERENT_FAILURE; no match |
| T-13 | 3 fresh matching runs + negative control pass | VERIFIED_REPRODUCTION |
| T-14 | 2 of 3 matching + mismatch/timeout | FLAKY/CANDIDATE; no VERIFIED |
| T-15 | source unavailable but actual UI symptom reproduced | SYMPTOM_REPRODUCED scoped only |
| T-16 | capsule file/hash tampered / path traversal | inspect/replay refusal before exec |
| T-17 | fresh clone replay from capsule without model credentials | expected bug reproduced and JSON output in supported profile |
| T-18 | known-good patch revision vs old baseline | old fails; new passes; negative control passes → VERIFIED_ON_PATCH |
| T-19 | process crash after candidate accepted | worker resume from receipt, no duplicate accepted record |
| T-20 | duplicate start request same/different hash | same run ID / conflict |
| T-21 | expired approval or changed spec | deny; ask new human review |
| T-22 | cancellation, over-budget & cleanup TTL | resources terminated, metadata terminal, report partial |
| T-23 | MCP tool attempts access to restricted artifact/raw upload path | denied |
| T-24 | replay in clean host environment documented dependency mismatch | actionable error, not simulated success |
| T-25 | retention/delete/revoked download | protected access rejected; cleanup scope reported |
| T-26 | UI keyboard flow: create, review, cancel, download | reachable labels, focus, status; axe gate |
| T-27 | slow or unparseable AI response, provider unavailable | bounded retries, structured failure, no external fallback |
| T-28 | outbox/start workflow worker crash gap | reconciler links exactly one logical workflow |
| T-29 | source or manifest revision changes after approval | old approval rejected |
| T-30 | demo on supported Linux, macOS and Windows/WSL2 environments | documented install/runtime smoke for each supported profile |
| T-31 | malicious Dockerfile or package lifecycle script attempts host read / credential access / unapproved egress | build isolated; no host secrets / socket; prohibited access denied; bounded cleanup |
| T-32 | SOURCE_INCLUDED with cached deps and SOURCE_REFERENCE requiring exact source | first replays offline given included/cached dependencies; second without approved source refuses before execution; manifest states variant and requirements |

### 14.5. Research pilot / product validation

До завершения Core провести 5–10 интервью с backend/QA инженерами и минимум 3 локальных пилота на разрешённых non-production cases; для BugCloneBench сравнить с ручным воспроизведением и ближайшими аналогами в их поддерживаемой области. Зафиксировать hard cases, затраты review, installation friction, false positives and user desire to reuse. Участники не передают реальные production данные в публичный benchmark. Это проверка product-market hypothesis, а не доказательство большого рынка по числу GitHub stars.

## 15. Структура репозитория и инженерные стандарты

### 15.1. Monorepo

```text
bugclone/
├── README.md                        # English, use case, demo, installation, limitations
├── LICENSE
├── NOTICE
├── CONTRIBUTING.md
├── CODE_OF_CONDUCT.md
├── SECURITY.md
├── CHANGELOG.md
├── CODEOWNERS
├── AGENTS.md                        # SDD rules for AI coding agents (§20)
├── .specify/                       # project constitution and templates
├── specs/                          # living feature specs/plans/tasks/checklists
├── pyproject.toml / uv.lock
├── Cargo.toml / Cargo.lock
├── rust-toolchain.toml
├── pnpm-workspace.yaml / pnpm-lock.yaml
├── justfile                         # reproducible developer commands
├── schemas/
│   ├── case.v1.json
│   ├── app-spec.v1.json
│   ├── oracle.v1.json
│   ├── oracle-result.v1.json
│   ├── capsule.v1.json
│   └── mcp/
├── apps/
│   ├── api/                         # FastAPI auth, cases, jobs, resources
│   ├── web/                         # Next.js
│   ├── capture-extension/           # MV3
│   └── cli/                         # Typer
├── packages/
│   ├── domain/                      # Pydantic, state machine, policy, repository interfaces
│   ├── engine-rs/
│   │   ├── crates/
│   │   │   ├── protocol/            # schema + JSONL
│   │   │   ├── constraints/         # graph, SCC, validation
│   │   │   ├── reducer/             # search, objective, cache keys
│   │   │   ├── synthesis/           # seed, mutations, predicates
│   │   │   └── bugclone-engine/     # binary
│   │   └── benches/
│   ├── sdk-python/
│   ├── sdk-typescript/
│   ├── browser-runner/              # Playwright Test, trace, assertions
│   ├── artifact-store/              # CAS filesystem/S3 interfaces
│   └── adapter-sdk/                 # plugin protocol, contracts, validators
├── workers/
│   ├── workflow-worker/            # Temporal deterministic workflows
│   ├── activity-worker/            # IO, DB candidate insertion, model calls
│   ├── runner-launcher/            # trusted executor manager, leases, policy compilation
│   ├── media-worker/               # quarantine decoders
│   └── collector/                  # scoped output retrieval and scanning
├── adapters/
│   ├── compose-generic/
│   ├── fastapi-postgres/
│   ├── node-express-postgres/
│   ├── llm/
│   └── oracle/
├── mcp/
│   ├── server/                     # calls API; no direct executor
│   ├── tool-contracts/
│   └── integration-tests/
├── migrations/
├── infrastructure/
│   ├── compose/
│   │   ├── local.yml
│   │   ├── team.yml
│   │   └── observability.yml
│   ├── runner/
│   ├── caddy/
│   └── grafana/
├── examples/
│   ├── demo-order-system/          # fictional FastAPI/Postgres/Next
│   ├── demo-api/                   # Node Express
│   └── sample-capsules/
├── benchmarks/
│   ├── cases/
│   ├── runner/
│   └── results/
├── tests/
│   ├── contract/
│   ├── integration/
│   ├── e2e/
│   ├── security/
│   └── reliability/
├── docs/
│   ├── specifications/
│   │   └── technical-specification.md
│   ├── adr/
│   ├── architecture/
│   ├── guides/
│   ├── api/
│   ├── mcp/
│   ├── security/
│   ├── benchmark/
│   └── troubleshooting/
└── .github/
    ├── workflows/
    ├── ISSUE_TEMPLATE/
    └── pull_request_template.md
```

Это целевая структура, не существующий репозиторий; файловое разбиение внутри каждого пакета уточняется в implementation plans, не создавать пустые директории ради структуры. Monorepo имеет единый release manifest; пакеты version independently only when реально отделены.

### 15.2. Public interfaces для worker implementation

Следующие signature-level contracts обязательны как design constraints; точные модульные пути/тестовые файлы фиксируются в отдельном плане соответствующего подсистемного этапа до написания кода.

```python
class ArtifactStore(Protocol):
    async def put_quarantined(self, project_id: str, stream: AsyncIterator[bytes],
                              media_type: str, max_bytes: int) -> ArtifactRef: ...
    async def publish(self, artifact_id: str, review: ScanReceipt) -> ArtifactRef: ...
    async def get_stream(self, project_id: str, artifact_id: str,
                         principal: Principal) -> AsyncIterator[bytes]: ...

class Runner(Protocol):
    async def provision(self, manifest: ApprovedLaunchManifest,
                        lease: LeaseToken) -> RuntimeRef: ...
    async def execute(self, runtime_id: str, plan: ApprovedTestPlan,
                      limits: ExecutionLimits) -> ExecutionReceipt: ...
    async def cleanup(self, runtime_id: str, reason: str) -> CleanupReceipt: ...

class OracleEvaluator(Protocol):
    async def evaluate(self, spec: OracleSpec, receipt: ExecutionReceipt,
                       reference: ReferenceSignature | None) -> OracleResult: ...

class AppAdapter(Protocol):
    async def inspect(self, approved_source: SourceRef) -> AppSpec: ...
    async def health_spec(self, app: AppSpec) -> HealthSpec: ...
    async def seed_plan(self, app: AppSpec, fixture: ArtifactRef) -> SeedPlan: ...
```

Python→Rust JSONL commands `graph.validate`, `graph.closure`, `reduce.next_candidate`, `candidate.generate`, `candidate.score`:
`request_id, protocol_version, operation, input` → `request_id, ok, result|error, engine_version`. No unsafe eval/shell. Errors: SCHEMA_MISMATCH, UNSUPPORTED_CONSTRAINT, BUDGET, INVALID_INPUT, ENGINE_ERROR. Candidate evaluation result supplied back by Python activities; binary state is reconstructible from serialized search state + seed.

### 15.3. Engineering conventions

- Обязательный Spec-Driven Development (SDD) и TDD (§20): перед implementation approved feature spec, plan, tasks, contracts and acceptance tests; required spec-guard CI. Changes to scope only through change control.

- Python package source layout, typed DTO/domain, no circular dependencies between API, workflow and adapters. Infrastructure behind interfaces.
- Rust: safe Rust by default, deny undocumented unsafe code, deterministic iteration order (sort BTree structures where significant). Separate pure graph logic from external IO.
- TypeScript strict; shared schemas generated, not hand-copied; browser worker untrusted page data treated as data.
- DB migrations reviewed, no migration on untrusted target DB outside sandbox; target migrations user-authorized.
- HTTP APIs versioned; machine-readable status and enum, no parse of free-form text for important verdict.
- `just check`, `just test-unit`, `just test-contract`, `just test-integration`, `just test-e2e`, `just test-security`, `just benchmark`, `just docs-check`, `just release-dry-run` are standard developer commands. Implementation must define them before claiming availability.
- Git: trunk-based main protected, PR required for non-maintainer changes; conventional commits, code review per module, ADR for architectural change. Frequent small commits with runnable tests.
- CI workflows: Python lint/type/unit, Rust fmt/clippy/test + benches on release, TS lint/type/Vitest, contract JSON schema compatibility, integration on Linux, Playwright E2E, isolation negative tests on dedicated allowlisted runner, OS compatibility smoke, dependency/SBOM, docs lint and release.
- Public API methods/docs examples must be executed in CI (demo smoke) not left as aspirational commands.
- CI executes unknown PR contributions without publishing permissions/secrets. Release jobs run after reviewed protected tag; cryptographic attestations/provenance generated and verified.

---

## 16. План разработки 0 → Core (этапы 0–17; продолжение §19.6)

### 16.1. Принцип разработки

На каждом этапе применять SDD lifecycle и критерии Definition of Ready/Done из §20. Каждый этап содержит функциональное тестируемое приращение; этап не закрывается только созданием папок или генерацией текста. Для каждого значимого блока implementation plan внутри будущего repo должен содержать точные interfaces, paths, failing tests, команды проверки и commit boundaries. Этот документ — согласуемое ТЗ и дорожная карта уровня продукта; низкоуровневые инженерные задачи оформляются после утверждения технических решений и до реализации блока.

Внутренние версии: 0.1 Foundation; 0.2 Core Oracle/Runner; 0.3 Data engine; 0.4 Agent intake; 0.5 Full vertical slice; 0.6 API/CLI/MCP/UI; 0.7 Team & integrations; 0.8 Public alpha; 0.9 Core Beta/RC; затем этапы 18–29 в §19 с prerelease tags. 1.0 GA — только финальный этап 29. Номер может меняться по SemVer, release gates неизменны без отдельного согласования.

### 16.2. Порядок зависимостей

```mermaid
flowchart TD
  P0[0 Research / ADR / Benchmark design] --> P1[1 Repository + build]
  P1 --> P2[2 Domain schema + RBAC]
  P2 --> P3[3 Artifact intake / privacy]
  P2 --> P4[4 Runtime isolation]
  P3 --> P5[5 Oracle + reference]
  P4 --> P5
  P5 --> P6[6 Rust graph + reducer]
  P6 --> P7[7 Synthetic generator]
  P5 --> P8[8 UI evidence + AI planner]
  P7 --> P9[9 Durable workflow + verification]
  P8 --> P9
  P9 --> P10[10 Portable capsule + replay]
  P10 --> P11[11 CLI SDK API stabilization]
  P11 --> P12[12 Web UI & capture]
  P11 --> P13[13 MCP]
  P10 --> P14[14 GitHub/CI + fix verification]
  P12 --> P15[15 Team mode / Ops / Security]
  P13 --> P15
  P14 --> P15
  P15 --> P16[16 Benchmark / RC]
  P16 --> P17[17 Core RC]
  P17 --> P18[18–29 Full product, section 19]
```

### Этап 0. Продуктовое исследование, технические spikes, ADR

**Deliverables:**
- Зафиксировать Master revision и Constitution, setup pinned GitHub Spec Kit, decision register, first feature specs and initial trace index (§20).
- Утвердить это ТЗ и scope matrix; включить discovery spike из §21 в synthetic benchmark design. зафиксировать claims для README как hypothesis, а не «первый в мире».
- Подтвердить use cases у 5–10 инженеров; сравнить workflows Reprobe, DBReduce, TraceBug/StepStitch, RepGen по доступным лицензированным сценариям.
- Создать дизайн synthetic benchmark and ground truth, правила holdout/acceptance; выбрать 3 demo cases (UI, API, data).
- Spikes (throwaway): сборка одного fictional FastAPI/PG/Next stack; безопасная browser sandbox; baseline original failure; JSONL Rust ↔ Python; Temporal replay + retry; MCP stdio handshake.
- Проверить поддерживаемые patch versions Python/Node/Rust/FastAPI/Temporal/PG/Playwright/MCP; lockfiles и image policy.
- ADRs: architecture choice, project scope, runner trust, oracle semantics, data synthesis modes, private-code export, API/MCP versioning, licensing.

**Exit gate:** хотя бы один fictional defect имеет исходный проверяемый oracle и повторимую baseline; со стороны пользователя утверждены scope/роли/данные/изоляция; risky assumptions изолированы. Spikes не являются production code.  
**Связь с требованиями:** G-01–08, FR-18–26, FR-48, NFR-20/22/30.  
**Следующий этап:** repo foundation, не переносить throwaway код без review.

### Этап 1. Repository Foundation / CI (0.1)

**Задачи:**
- Создать monorepo, package boundaries, README/License/NOTICE/Security/Contributing, ADR templates.
- Добавить AGENTS.md, .specify, specs, requirements/traceability index, spec-check/spec-trace/spec-contract-check/spec-release-check commands и required spec-guard CI (§20).
- Настроить uv, Cargo workspace, pnpm, lint/type/format settings, pinned dev image and justfile.
- GitHub Actions: build/lint/test, independent Python/Rust/TS matrices, secrets not given to untrusted PRs.
- Создать minimal schemas + valid/invalid fixtures, contract test runner.
- Поднять local dev Compose API/PG/Temporal with healthchecks, runtime placeholder (не target sandbox).
- Документировать build/start/stop, basic doctor future requirements.

**Checkable test:** clean clone → `just check` and `just test-unit` exit 0; incompatible schema fixture rejected.  
**Exit gate:** contributor может локально воспроизвести сборку по README; no unpinned release images.  
**Trace:** FR-48/49, NFR-21/26/30.

### Этап 2. Core domain, metadata, RBAC, outbox

**Задачи:**
- Реализовать Pydantic DTO enums CaseSpec, RunSpec, AppSpec, OracleSpec, ArtifactRef, error/status schema.
- Alembic migration для projects/users/memberships/cases/artifacts/runs/events/approvals/usage/outbox; integration PG16/17.
- Реализовать project scope policy, local bootstrap token, service token revocation, optimistic locking.
- API scaffolding: /projects, /cases, /runs, status; outbox transition and deduplication; metadata events.
- State-machine tests: каждый допустимый переход и rejected terminal mutation, approval hash binding.

**Checkable tests:** T-01, T-20, T-21, T-28, T-29; cross-project case_id known is denied.  
**Exit gate:** metadata API и run state доступны без LLM и worker; duplicate run cannot start twice.  
**Trace:** FR-01/02/39/43/47, NFR-15/17/21/25.

### Этап 3. Artifact intake, media sanitizer, data classification

**Задачи:**
- Streaming upload with size bounds, MIME sniffing, SHA-256, filesystem CAS, per-project classification, quarantine.
- Decode images/video/PDF/log/HAR/trace with bounded decoding and no untrusted path traversal.
- Redaction rules: credentials, secrets, nested URLs/JSON, PII, screenshot masking review, canary tests.
- Evidence schema: locator refs, timestamp ranges/frame IDs, accepted sanitised previews. Unknown formats blocked for cloud.
- Implement source registration (explicit repo permissions + pinned commit) and checkout reference without executing project code.
- Per-project retention job scaffolding and artifact revocation.

**Checkable tests:** T-02, T-04, T-10, T-25; corrupted archive denied, all seeded canaries removed/blocked.  
**Exit gate:** validated sanitized artifacts can be safely consumed; raw remains restricted; no cloud default.  
**Trace:** FR-03/04/05/07/08/09/33/43, NFR-08/18/24/25.

### Этап 4. App adapters и Runner Launcher (0.2)

**Задачи:**
- Implement AppSpec builder from generic Compose; explicit FastAPI/Postgres and Express/Postgres templates.
- Safe LaunchManifest compiler with policy validators; disallow host socket, host network, privileged etc.
- Trusted local runner with rootless OCI support; hardened dedicated runner gVisor profile, no silent fallback. Separate credential-scoped repo fetch, constrained build/download and execute zones. Build context sanitisation; Dockerfile/install scripts run without .git/.env/host credentials or socket; dedicated network proxy with deny default.
- Sandbox runtime lifecycle, healthcheck, unique network/volume/routing, local test credentials, resource limits, leases and cleanup.
- HTTP mock adapter for explicit synthetic responses, blocked real external actions.
- Run fictional target app from committed source; demonstrate healthy frontend/backend/DB.

**Checkable tests:** T-05/06/22/24/31; two active cases with same service names cannot cross network/volume; healthcheck failure not verified.  
**Exit gate:** clean sandbox can start/stop/reap; bad configurations rejected before launch; no host credentials in runtime.  
**Trace:** FR-10–17, NFR-06/13/17/23.

### Этап 5. Oracle Engine и baseline воспроизведение

**Задачи:**
- Implement DSL schemas and safe compiler to registered UI/API/predicate/generic command actions.
- Playwright Test runner TypeScript (role/testid, screenshot/trace); Python pytest and approved generic argv adapters. Structured assertion outcomes.
- FailureSignature normalizer + identity comparison, explicit preconditions, negative controls, evidence references.
- Baseline reference run on disposable fixture; no exit-code-only false positive.
- Seed public demo bug cases and known-good variants, verification harness and report draft.

**Checkable tests:** T-11/12/13/14/15, test unrelated 500 not same bug, negative control pass.  
**Exit gate:** valid original defect reproduced by machine-run test; all infra/other errors classified correctly.  
**Trace:** FR-19/21–26, NFR-20/22.

### Этап 6. Rust constraint engine и reduction (0.3)

**Задачи:**
- Cargo crates protocol/constraints/reducer; JSONL request/response compatibility; no shell/DB.
- PostgreSQL introspection adapter for supported types; schema constraints reader.
- Graph representation, composite PK/FK, SCC, dependent closure, deterministic ordering and candidate hash.
- Delta debugging candidate proposal, resumable search state, best-found vs 1-minimal labeling, cache scoped by source/oracle.
- Python activity bridges candidate decision to fresh DB and oracle evaluation.
- Property tests and performance baseline vs naive Python; target data size limits.

**Checkable tests:** T-07/08; synthetic graph with cycle and composite FK, no orphan; median reduction benchmark logged.  
**Exit gate:** approved reference fixture shrinks under independent verified oracle, reports search coverage and limitations.  
**Trace:** FR-27/28/29/31/35, NFR-09/11/16.

### Этап 7. Synthetic dataset reconstruction

**Задачи:**
- Implement deterministic Rust schema-based generator/candidate mutation for supported PostgreSQL basic types and declared domain predicates.
- Generate fake IDs, references, unique/check/nullable, decimal/time/unicode/boundary classes.
- Candidate search: generate → constraints → seed import → oracle → retain/reject; preserve failure type.
- Separate reference reduction mode; sensitive features extracted locally only, synthetic-only verification no source row copying for configured sensitive fields.
- Export-leakage scan (canaries, sensitive overlap), unknown constraint handling and protected local-only outcome.
- Dataset metrics, seed/model version, candidate history, stop budget.

**Checkable tests:** T-07/09/10/13; synthetic replacement reproduces same failure on published fixture, not raw source rows; dataset leak blocks export.  
**Exit gate:** demo data-dependent bug exports generated SQL satisfying supported constraints and same signature.  
**Trace:** FR-27–35, NFR-09/11/16/24.

### Этап 8. Multimodal Bug Analysis + AI planner (0.4)

**Задачи:**
- Media OCR/key-frame extraction, sanitized observation schema with exact page/time/bbox references.
- Local provider + opt-in external provider connector + deterministic replay/mock provider; capabilities, schema-bound outputs, bounded budget.
- Readonly code indexing (AST/route map/search), source file/line anchors, minimal context assembly and injection defense.
- Implement Planner/Investigator/Fixture Strategist schemas; hypotheses not facts; user-approved TestPlan with explicit missing fields.
- Playwright UI plan adapter, robust DOM selectors, approved URL constraints, visual reference comparison.
- AI/LLM eval fixtures: ambiguous screenshot, wrong root cause, injected instructions, malformed response/provider unavailable.

**Checkable tests:** T-03/04/18/27 plus screenshot assigned wrong cause must remain hypothesis until oracle verifies.  
**Exit gate:** screenshot + evidence + supported repo produces validated plan; no evidence case returns NEEDS_INPUT with clear questions.  
**Trace:** FR-05/08/09/18–20/45, NFR-07/22/24.

### Этап 9. End-to-end Temporal Workflow + verification (0.5)

**Задачи:**
- Implement deterministic ReproduceWorkflow, run state machine, outbox/start/resume, activities and error taxonomy.
- Approval signals with exact scope/hash/expiry; human input suspend/resume; budgets, attempts, heartbeat, retries, idempotency keys, immutable specs.
- Wire ingest → plan → provision → baseline → reduce/synthesize → verify → report.
- Final verification: 3 fresh runs + negative control, symptom-only path, separate root-cause assessment, do not modify source.
- Cancellation and cleanup compensation; inspect live status/events; persist receipts and accepted state.
- Fault simulation: kill worker during synthesis, re-run, confirm no duplicate job/accepted record.

**Checkable tests:** T-13–15, T-19–22, T-27–29.  
**Exit gate:** one complete fictional case runs from submission to VERIFIED_REPRODUCTION after interruption/resume; unrelated errors never verified.  
**Trace:** FR-09/14/22/25/26/39/45, NFR-04/07/12/13/15/17/22.

### Этап 10. Portable Capsule, replay-only engine

**Задачи:**
- Implement capsule manifest schema, file checksums, export ordering, restricted path extraction, compatibility validation.
- Deterministic/portable package assembly with AppSpec/source lock, fixture, TestPlan, negative control, evidence, limitations and README.
- Export approvals, independent privacy scan, immutable capsule store, no private source by default.
- Implement `inspect` and replay-only CLI runner, offline run with cached deps, no LLM path.
- Self-contained demo package with fictional source allowed; private repo example requires authorized checkout.
- Validate on fresh supported host/VM, wrong commit/image/hash mismatch refusal.

**Checkable tests:** T-16/17/24/29/32; fixture capsule independent replay without model API key.  
**Exit gate:** export/replay end-to-end is usable completely standalone and reproducible.  
**Trace:** FR-17/33/36/37/38, NFR-10/20/24/30.

### Этап 11. REST and SDK / CLI stabilization (0.6)

**Задачи:**
- Complete REST contracts/routes from §10; OpenAPI generated clients, project ACL every endpoint, pagination/SSE resumability, standardized errors.
- Python async SDK and TypeScript generated client; methods create/edit cases, artifacts, run/events, approvals, reports, capsules, replay.
- Typer CLI commands init/up/doctor/project/source/case/run/status/export/replay/verify-fix/mcp/gc/down.
- Exit code semantics, `--expect`, JSON output/stderr progress, local auth and installation path.
- OpenAPI backward compatibility tests and running examples. CLI must be usable independently from web/MCP.

**Checkable tests:** T-01/16/17/20–24; run demo with CLI and SDK, compare report hashes (except run provenance).  
**Exit gate:** API/SDK/CLI contract version stable, user can execute core flows with documented commands.  
**Trace:** FR-36/37/39/40/43/47, NFR-02/03/04/15/21/25.

### Этап 12. Next.js Web UI and Browser Capture

**Задачи:**
- Project/case intake wizard, redaction preview, evidence, hypothesis board, approved TestPlan.
- Run timeline with SSE, budget/progress, cancel/retry, WAITING_INPUT/approval states; no false success statuses.
- Reproduction lab, comparison/reference UI, trace link/diff, dataset graph (renders relations/metadata only), candidate metrics.
- Reports/export downloads with scope, private source limitations; settings/profile/retention.
- MV3 extension, user start/stop, origin scope, safe defaults and local preview, import evidence bundle. Browser SDK optional integration under documented scope.
- Accessibility FE, loading/error/empty state, keyboard test. Test with Chromium desktop and responsive layouts.

**Checkable tests:** T-03/10/23/26, end-to-end fresh project via browser with approval and export; UI never sends raw restricted content externally by default.  
**Exit gate:** actual UI supports full case lifecycle, capture and review with correct statuses.  
**Trace:** FR-03/06/08/09/18/23/39/40/43/45/46, NFR-04/18/27/28.

### Этап 13. MCP Server and client integrations

**Задачи:**
- Official MCP SDK, stdio server -> local API bridge; remote Streamable HTTP with TLS token scopes/OIDC.
- Implement and document all tools/resources from §10. Tool schema snapshot; structured job handles and report resources.
- Scope-aware service principal: agent cannot access raw data, approve privileged operations, execute arbitrary shell or publish beyond approval.
- Test client config with representative MCP host(s); Inspector, protocol negotiation, invalid argument, auth/timeouts, no stdout log pollution.
- SHOULD на Core, обязательно на этапе 23: MCP Apps read-only run/evidence summary and dataset graph for compatible host; text fallback.
- Provide copy-paste local MCP examples generic and actual tested client configuration in README (versioned).

**Checkable tests:** T-01/21/23/27; fake agent tries unauthorized raw path / scope; denied, actual allowed demo via tools works.  
**Exit gate:** MCP standalone clients run complete allowed flow; CLI/UI API rights identical.  
**Trace:** FR-41/45/47, NFR-25.

### Этап 14. GitHub/CI integration and fix verification (0.7)

**Задачи:**
- Authorized repo/issue import and sanitized evidence mapping; private token handling.
- CI action with capsule inspect/replay and JUnit report, pinned safe checkout, separate privileges for write.
- Fix compare old revision failing vs authorized new revision passing, same dataset and oracle, negative control; separate run records.
- Optional issue publish reviewed sanitized summary, consent and approved repo scope; no automatic PR modifications.
- Test expected regression checks and version mismatch, no fix claim from unrelated green test.

**Checkable tests:** T-18/24/29, CI demo failing assertion on bugged branch and verified fix on known-good.  
**Exit gate:** repository team can add replay capsule to CI without model key and rerun patch verification; no private data published automatically.  
**Trace:** FR-26/36–38/42, NFR-20/26.

### Этап 15. Team mode, operational readiness, privacy hardening (0.8 alpha)

**Задачи:**
- Self-host compose team profile API/Temporal/PG/private S3/Caddy + isolated runner hosts; OIDC external IdP, roles, scoped service tokens, network policy.
- Worker registry, capabilities, resource quotas/fairness, health states/leases, operator dashboards.
- OpenTelemetry logs/metrics/spans, Prometheus/Grafana profile, sampling, redacted labels, GenAI usage.
- Storage lifecycle, artifact revocation, deletion processing, project admin, backup/restore instructions and drill.
- Hardening threat-model test suite, dependency/SBOM/release signing, secret detection/approval review. Independent security review or qualified maintainer review with documented scope (no claim formal audit if absent).
- Load/stress tests, runtime timeouts, cancellation recovery, host compatibility smoke.

**Checkable tests:** T-01/05/06/10/19/21–25/28–30, cross-project isolation including object store, restart/outage drill, cleanup TTL.  
**Exit gate:** team and local modes tested, mandatory security/P0 gates pass; public alpha only with limitations banner.  
**Trace:** FR-01/05/12/13/16/43–47, NFR-01–30.

### Этап 16. Public benchmark, beta and release candidate (0.9)

**Задачи:**
- Complete benchmark corpus ≥30 cases, holdout, ground truth, scoring CLI and license; document environment, model versions, prompt versions, hardware, cache condition.
- Run baseline comparison with relevant tools (where supported/correctly installed) and manual approach; record logs/results/errors/no_repro, no cherry-picking.
- Measure execution targets from §13 and quality gates from §14; perf optimize Rust only on real bottlenecks.
- Usability pilots and issue triage; refine onboarding, troubleshooting, error messages, media capture, unsupported cases.
- E2E QA regression matrix, docs examples, source/license hygiene, security tests, CI release dry-run; verify supported OS profiles.
- Critical issues fixed before RC; finalize change log, API/MCP schemas, migration paths and demo video.

**Checkable tests:** full `just check`, unit/contracts/integration/E2E/security/reliability/benchmark, install from pinned image on clean host; all T-01–32.  
**Exit gate:** mandatory thresholds in §14 and acceptance in §17 reached, blocked items corrected rather than hidden. Explicit alpha→beta→RC status.  
**Trace:** All G/FR/NFR; verify traceability table and no orphan MUST.

### Этап 17. Core release candidate and release process rehearsal

**Задачи:**
- Build/provision protected signed prerelease tag (e.g. v1.0.0-core.rc.1), changelog, PyPI package, npm SDK/extension package artifacts, OCI images, Rust release binaries per supported host, SBOM/checksums/signature/provenance. Chrome distribution through approved publishing flow; source and manual development install available.
- README English: tagline, one-minute demo (known fictitious defect screenshot→capsule), CLI and MCP install, supported stack, architecture, comparison scoped to actual tested analogues, reproducible benchmark and privacy limitations.
- Publish versioned docs: install local/team, MCP config per tested clients, adapters, API, plugin author guide, backup/restore, threat model, benchmark, troubleshooting.
- Fresh post-release install smoke (different host/cache), replay demo capsule, check image/package digest and exact release file names.
- Core prerelease community feedback: GitHub issue templates, discussions, "good first issue", RFC/ADR process; Hacker News/Reddit announcement optional with evidence rather than exaggerated claims. Publish only after approved by maintainer.
- Support policy: SemVer, stable public contracts, release cadence by capacity, security contact/reporting, reproducible issue intake, feedback triage, deprecation window with migration docs.

**Exit gate:** Core prerelease artifacts install, public docs commands work, independent replay with no AI key passes, all mandatory acceptance gates signed off.  
**Trace:** FR-48/49, NFR-21/26/28/30.

### 16.3. Матрица traceability (основные feature группы)

| Requirements | Delivery stages | Acceptance |
|---|---|---|
| FR-01/02/07/40/43/47 | 2,3,11,15 | T-01/20/21/25/29 |
| FR-03–09 | 3,8,12 | T-02/03/04/10 |
| FR-10–17 | 4,9,10,15 | T-05/06/16/17/22/24/31/32 |
| FR-18–26 | 5,8,9,12,14 | T-03/11–15/18/27 |
| FR-27–35 | 6,7,9 | T-07–10/13/14 |
| FR-36–38 | 10,11,14 | T-16/17/18/24/32 |
| FR-39 | 2,9,11,15 | T-19–22/28/29 |
| FR-41 | 13 | T-01/21/23/27 |
| FR-42 | 14 | T-18/24/29 |
| FR-44–46 | 8,9,12,15 | T-19/22/25/27 |
| FR-48/49 | 0/1/4/16/17 | T-30/32 + installation/plugin test |
| NFR-01–30 | 1–17, measured in 15–16 | §13 test definitions, §14 metrics, release checklist |
| TH-01–17 | 3,4,8,9,10,13,15 | T-01/02/04–07/10/16/21–25/27/29/31/32 |

### 16.4. Оценка масштаба

Это продукт уровня длительного OSS-проекта, а не недельный прототип. Предварительная оценка при одном full-time опытном инженере: ориентировочно 20–32 календарные недели (5–8 месяцев) до Core milestone с обязательными security/benchmark gates. Срок — сценарная оценка, не обещание скорости. Agentic coding может ускорять boilerplate, тесты и документацию, но не исключает необходимость review, hardening и реального benchmark.

Примерная разбивка (человеко-недели; последовательность может содержать параллельные блоки, сумма ~20–31 недель):
- Research/Foundation (0–2): 2–3.
- Intake/Runner/Oracle (3–5): 4–6.
- Rust/Synthesis/AI (6–8): 5–8.
- Workflow/Capsule (9–10): 3–4.
- Interfaces/Integration (11–14): 3–5.
- Team/Security/Benchmark/Release (15–17): 3–5.

После spike по runner и synthetic benchmark оценку необходимо пересчитать. Гораздо важнее завершить release-worthy продукт с честной support matrix, чем объявить бесконечную функциональность. Новые adapters добавляются после прохождения contract tests.

## 17. Критерии приёмки Core и базовые release gates (действуют также в финальном релизе)

Release manager не принимает Core только по наличию интерфейса; для 1.0 дополнительно обязательна §19.8. Нужны все MUST и следующие ворота:

- [ ] Core scope matrix утверждена, поддерживаемые versions/platforms протестированы и указаны в README.
- [ ] Три независимых end-to-end demo cases: UI+API+PostgreSQL, API-only, data-only.
- [ ] В одном demo видимый UI symptom из screenshot реально превращён в тестовый сценарий с разрешённым repo и expected, synthetic fixture, verified signature; без обязательной ручной доработки итогового теста после выдачи verdict.
- [ ] В другом demo документировано отсутствие достаточных данных: NEEDS_INPUT/HYPOTHESIS_ONLY, без ложной уверенности.
- [ ] Synthetic-only capsule не содержит исходные protected records/real credentials; privacy report и canary checks представлены.
- [ ] VERIFIED допускается только после 3 независимых совпадений и positive preconditions + прошедшего negative control с reference identity; symptom-only отдельно.
- [ ] Replay обеих capsule variants на fresh host: SOURCE_INCLUDED с включёнными/закешированными dependencies, SOURCE_REFERENCE с разрешённым точным source/deps; при отсутствии source/deps — безопасный отказ. Replay не требует обращения к LLM; invalid hash, wrong revision, unsupported profile приводят к отказу до команд.
- [ ] Fix verification на известной исправленной source revision: baseline fails, fix passes, control passes.
- [ ] CLI/REST/SDK/UI/MCP работают и документированы, parity основных операций, no obligatory cross-project products.
- [ ] Tested MCP local stdio and remote Streamable HTTP with scoped auth; MCP cannot bypass approvals, no raw external access.
- [ ] Runner isolation and hostile build negative tests pass; no target/build host socket/credentials; default deny egress; cancel/TTL/cleanup tested; no silent downgrade.
- [ ] Team mode cross-project access tests pass; revoke token, expired approval, stale spec, signed URL protections.
- [ ] Full core integration suite, all T-01–32 and regression tests pass; all JSON/API schema contract tests green.
- [ ] Unit coverage ≥ 85% для policy/oracle/state-machine критического Python/Rust кода (coverage tool and definition documented); branch coverage computed and gaps reviewed. Coverage is not sole quality proof.
- [ ] Public benchmark release with locked set and thresholds per §14; explicit results on unknown/negative, hardware, versions, cost, methodology. No claims unsupported by data.
- [ ] Observability and budget limits measured; worker recovery, backup/restore and orphan reaper drills verified; no seeded secrets in logs/metrics/traces.
- [ ] No unresolved P0/P1 release-blocking issue; security vulnerabilities handled per NFR-26, licensing review complete; reviewed threat model.
- [ ] Packages/images published with exact versions, source tags, checksums and SBOM; release install smoke fulfilled.
- [ ] Maintainer docs, contribution, code of conduct, SECURITY.md, issue templates, changelog, license and known limitations present.
- [ ] User-facing README differs from this internal TZ: concise English one-minute demo, concrete results, honest competitors, no fabricated user counts or first-in-world claim.
- [ ] All mandatory deliverables verified against immutable commit and reproducible result artifacts; source repo has no real customer data.

### Severity model

P0 = security/data leak, cross-project execution/reads, false VERIFIED from unrelated error, production modification, unsafe export, uncontrolled execution, release install impossible. Blocks alpha public usage and GA. P1 = major supported workflow broken, baseline/replay invalid, scope access bypass, core MCP failure, worker cleanup persistent failure. Blocks GA. P2 = noncritical UI/UX, documented unsupported feature, minor performance; can defer with issue/roadmap. Anything affecting truth of output is P0/P1 regardless of visual quality.

### 17.1. Portfolio proof (что показываем компании)

- 90-second demo: screenshot → plans with evidence → isolated app → synthetic test → verified failing run → capsule → independent replay.
- Архитектурная диаграмма и ADR: why Rust, why Temporal, why sandbox separation, why not unnecessary microservices.
- Runtime benchmark: graph reduction/synthesis, memory, rerun speed, candidate failure rate, comparative methodology.
- Safety demo: malicious report tries destination beyond policy; blocked; synthetic canary check prevented export.
- Reproducibility proof: generated regression test fails on bugged commit and passes on known-good commit, negative control passes.
- MCP demo: AI host requests case run, reads status/results and cannot bypass approval. Product remains usable without AI host.
- Public contributions: adapter SDK, sample integration, issues and discussions; maintainers can add database or framework adapters through tests.

Это даст работодателю реальные свидетельства backend, Rust systems, frontend automation, PostgreSQL, security, distributed execution, LLM evaluation, DevOps и продуктовой инженерии, а не только список технологий.

## 18. Риски, открытые решения и официальные ссылки

### 18.1. Реестр рисков

| R-ID | Risk | Mitigation and decision |
|---|---|---|
| R1 | Недостаточный production context | Explicit expected/actual and reference; screenshot-only fallback, no fabrication |
| R2 | Синтетическая замена разрушает failure condition | Property constraints, targeted mutation, reference oracle, no safe export on failure |
| R3 | Тест падает несовпадающим способом | Strict signature, negative control, 3 fresh runs, explicit infra outcome |
| R4 | Malicious untrusted repo/code or dependency | Dedicated runner, rootless local, hardened isolation, separate network phase, no host socket/secrets; security gates |
| R5 | Данные чувствительны даже после masking | Classification, strict local policy, synthetic-only + canary/overlap checks, review/export gates, documented residual risk |
| R6 | Контейнерный стенд не учитывает production dependencies | Exact revision, runtime profile, controlled mocks, scope; declare unsupported external dependency |
| R7 | Cost/latency of model and tests too high | Budgets, prevalidation, cache, deterministic search, local model, execute only promising hypotheses |
| R8 | Too many features for solo engineer | Locked Core + final matrix (§19), adapter boundaries, version gates and benchmark; do not add Kubernetes/multiple DBs prematurely |
| R9 | Product competition | Track prior art, measure full scenario quality; no novelty claim without evidence |
| R10 | Users cannot install heavy stack | Scripted local install + minimal replay-only, docs/doctor, optional UI/observability profile |
| R11 | Incomplete capture / fragile UI selectors | Role/testid preference, bounded retries, show uncertainty; no coordinate-only assumptions for verified steps |
| R12 | Agent hallucination / prompt injection | Structured proposal + independent oracle; scope enforcement, mock tests |
| R13 | Open source license/source distribution problems | License review + separate data license, private-source manifest, default no code bundling |
| R14 | Cross platform or gVisor compatibility limits | Supported profile matrix, explicit failure messages, dedicated Linux runner; validated alternatives not silent |
| R15 | Flaky or distributed bugs not reproducible deterministically | classify FLAKY, bounded repeated runs, evidence and unknown; not guarantee |
| R16 | False benchmark success / evaluation leakage | predeclared eligible corpus/holdout, transparent logs/results, no posthoc pruning, manual pilot |

### 18.2. Базовые решения и условия утверждения перед реализацией

В ТЗ приняты следующие проектные defaults; утвердить baseline на этапе 0, далее локальные решения принимать по §20.7 без повторного согласования уже утверждённых вопросов. Блокирующие доступы, внешние расходы, лицензия, security/scope exceptions и непроверенные ресурсные ограничения требуют отдельного решения:
1. **Стек Core:** веб-приложения Docker Compose, PostgreSQL, FastAPI и Express, Playwright Chromium; другие стеки через generic adapters, а не обещание поддержки всего мира. Первые демонстрации — полностью синтетические.
2. **Python + Rust + TS:** Rust только для чистого вычислительного движка, Python для workflow/API/adapter, TS для браузера/UI. JSONL между процессами; PyO3 не обязательна.
3. **Temporal + metadata PG:** durable engine вместо собственного distributed scheduler; single-user installation через автоматизируемый Compose, replay-only without Temporal. Дополнительные инфраструктурные профили обязательны в финальной поставке по §19.
4. **Первый безопасный execution scope:** trusted local own repos, hardened team dedicated Linux runtime; no production writes/disallowed external side effects.
5. **Лицензия:** Apache-2.0 (proposal) с отдельным licensing policy для benchmark. Не выдавать пользовательские исходники за открытые.
6. **Model usage:** local-first default, external provider explicit approval, structured output and replay provider.
7. **Границы VERIFIED:** строгое сравнение reference signature и negative controls; screenshot-only symptom не равнозначен root cause.
8. **Полный продукт, не MVP:** все 49 core MUST и baseline release gates проверяются до завершения Core; дополнительные базы, ограниченные native profiles, Kubernetes, интеграции и адаптеры обязательны по §19 до окончательного GA.

### 18.3. Источники и prior art (проверка по состоянию на 19.12.2026)

Ссылки нужны исполнителю для проверки поведения текущих версий; patch versions фиксируются на Этапе 0. Ссылки не делают BugClone реализованным и не доказывают отсутствие других аналогов.

**Prior art / market:**
- Reprobe, browser reproduction with screenshots/isolated browser: https://community.vultr.com/p/reprobe-reproduce-the-bug-verify-the-fix?event=vultr-agent-rush-hackathon
- TraceBug: https://github.com/prashantsinghmangat/TraceBug-ai/
- StepStitch: https://github.com/CyKiller/stepstitch
- DBReduce: https://pypi.org/project/dbreduce/
- RepGen: https://github.com/mehilshah/RepGen
- BugReproAgent: https://github.com/massenon/BugReproAgent
- Synthetic data generation, DataMimic: https://github.com/rapiddweller/datamimic
- Stack Overflow, Minimal Reproducible Example: https://stackoverflow.com/help/minimal-reproducible-example
- Zeller, Hildebrandt, Simplifying and Isolating Failure-Inducing Input: https://www.cs.purdue.edu/homes/xyzhang/spring07/Papers/delta-debugging.pdf

**Primary technical documentation:**
- MCP Python SDK and transports: https://py.sdk.modelcontextprotocol.io/
- MCP protocol security and specifications: https://modelcontextprotocol.io/
- Temporal Python SDK / workflow and activity boundaries: https://docs.temporal.io/develop/python
- Durable execution: https://docs.temporal.io/durable-execution
- Playwright traces: https://playwright.dev/docs/trace-viewer
- Docker Engine security and daemon trust: https://docs.docker.com/engine/security/
- gVisor / runsc sandbox: https://gvisor.dev/docs/
- OpenTelemetry GenAI semantic conventions: https://github.com/open-telemetry/semantic-conventions-genai
- OpenTelemetry: https://opentelemetry.io/docs/
- PostgreSQL official documentation: https://www.postgresql.org/docs/
- Rust documentation: https://doc.rust-lang.org/
- FastAPI official documentation: https://fastapi.tiangolo.com/
- SQLAlchemy asyncio: https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html
- Ollama structured outputs: https://ollama.com/blog/structured-outputs
- SLSA/provenance: https://slsa.dev/

---

**Итог Core:** BugClone — независимая open-source лаборатория, способная в явно поддерживаемых стэках принять мультимодальный bug report, построить изолированный стенд из разрешённого исходного кода, синтезировать состояние данных, проверить совпадение дефекта и выдать переносимый воспроизводимый пакет. Core должен пройти проверяемую приёмку; окончательная поставка дополнительно выполняет §19, а не завершается на Core.
---

## 19. Полная целевая спецификация BugClone: расширение ядра и окончательная готовность продукта

**Нормативный статус:** данный раздел входит в обязательный объём проекта, а не в список пожеланий после его окончания. Этапы 0–17 создают и проверяют законченный Core (внутренний интеграционный milestone, допускается публичная prerelease beta). Этапы 18–29 ниже закрывают остальные функции зрелой платформы. Только после общей приёмки этапа 29 выпускается первый стабильный релиз продукта 1.0. Номер тега условен; определение готовности задаётся требованиями, а не номером. Нельзя объявить весь проект завершённым на основании Core milestone. Все FP-требования и BD-требования §21 обязательны для финальной поставки независимо от номера релиза.

### 19.1. Что должен уметь законченный продукт

1. **Intake:** из текста/скриншота/видео, логов, trace, HAR и issue получить структурированный case, наблюдения, проверяемые гипотезы и список недостающих фактов. Браузерный recorder и импорт внешнего issue сокращают ручной сбор.
2. **Diagnosis:** сопоставить визуальные элементы и состояние UI с доступным DOM, сетью, trace, кодом, конфигурацией, schema; поддержать интерактивное уточнение с человеком. Делать выводы только с указанием evidence; не путать гипотезу и подтверждённый факт.
3. **Reconstruction:** поднять оригинальное разрешённое приложение в изолированной среде из точно зафиксированного checkout, собрать зависимости, восстановить нужную тестовую конфигурацию, создать безопасные синтетические данные, замокать допустимые внешние зависимости.
4. **Experimentation:** управлять состоянием, HTTP, сообщениями, временем и ограниченно — fault scenarios; строить и исполнять UI/API/DB/event/device tests, уменьшать данные и шаги воспроизведения при сохранении oracle.
5. **Verification:** различать symptom-only, verified reproduction, flaky/statistical observation, inconclusive и blocked; поддерживать независимое повторение и сравнение с исправлением. Не объявлять root cause подтверждённым только из-за совпадения скриншота.
6. **Delivery:** выпускать переносимый Bug Capsule, запускать его в другой разрешённой среде без генеративной модели, импортировать и обновлять case, экспортировать тесты в репозиторий и CI.
7. **Platform:** использовать приложение локально, в команде или в кластере через UI, CLI, SDK, REST и MCP. Иметь интеграции с системами разработки, единый безопасный механизм плагинов и эксплуатационные средства.
8. **Open source:** у стороннего разработчика есть документация и инструменты для добавления собственного adapter, собственного oracle или собственного LLM provider без форка основной системы.
9. **Autonomous Discovery:** исследовать разрешённое приложение без исходного bug report, имитировать synthetic users, проверить согласованные business invariants, покрытие состояний и неизвестные дефекты; автоматически передать найденную ошибку в reproduction workflow (§21).

### 19.2. Финальная матрица поддержки и ограничения

Обязательная матрица ниже **добавляется** к Core-матрице §2.3. Для каждого adapter в репозитории публикуются supported/experimental/unsupported capabilities, точные проверенные версии зависимости и host, ограничения oracle и replay, лицензии, installation guide, contract tests. Сочетания произвольных компонентов не обещаются: сертифицируются конкретные профили, а не полное декартово произведение всех платформ.

| Компонент | Финальная обязательная поддержка | Граница |
|---|---|---|
| Runtime | Docker Compose; выделенные Linux workers; Kubernetes deployment/execution profile | Не production cluster приложения; только отдельные test namespaces/выделенные execution nodes |
| Web backend | FastAPI, Django, Express, NestJS; примеры Spring Boot и ASP.NET Core через generic Compose adapter | Для generic stack заполнить health/config/seed/test contracts; не автоматическое понимание любого кода |
| UI | React/Next и generic HTML/DOM; Chromium, Firefox, WebKit; responsive viewport и touch emulation | WebKit profile не равен сертификации физического Safari; browser emulation не native device |
| Relational DB | PostgreSQL, MySQL, SQLite | Изолированные копии; constraints, seed/load/verify; engine-specific особенности и неподдержанные extensions отражаются в capability manifest |
| Document DB | MongoDB | Коллекции, indexes, валидаторы и явно описанные ссылки; не предполагается наличие универсального FK inference |
| Stateful dependencies | Redis в ограниченном key/value/hash/TTL профиле; RabbitMQ и Kafka | Redis не используется вместо Temporal; брокеры тестируются как зависимости target app, не добавляются ради тренда |
| External dependencies | HTTP mock/replay, сценарные webhooks, test-only mail/payment provider stubs | Не универсальная эмуляция SaaS и не реальная отправка денежных/почтовых операций |
| Mobile | Android Emulator: тестовое APK или разрешённый исходник, UIAutomator/Appium; iOS Simulator через выделенный macOS worker и XCUITest/Appium adapter | Только заявленные simulator/emulator profiles, не реальные устройства, аппаратные дефекты, App Store и не реконструкция чужого приложения по изображению |
| Desktop | Electron в Linux test session, приложение предоставлено владельцем | Не произвольные Windows/macOS native binaries и не desktop RPA |
| Git / Issues | GitHub, GitLab; Jira, Linear; Slack для оповещений | Согласованные read scopes, write-back только по approval; contract/stub suite + documented live setup |
| Telemetry | OpenTelemetry / OTLP, HAR, Playwright, Sentry attachments, Jaeger export, structured logs | Импорт файлов без обязательного SaaS credential; не полное APM |
| AI | Local model endpoint, OpenAI-compatible, OpenAI и Anthropic provider adapters; deterministic mock/replay | Feature detection для vision/tool/structured output, budget, no default cloud egress |
| Autonomous discovery | Stateful UI/API exploration, approved invariants, property-based testing, coverage, multi-actor/event/device profiles (§21) | Only authorized isolated lab, bounded actions and explicit oracle; not a guarantee of discovering every bug |
| Public Interfaces | CLI, UI, REST, Python SDK, TypeScript SDK, MCP stdio/HTTP, MCP Apps для совместимых hosts | Полный text/structured fallback; поддержка конкретных IDE clients документируется, не зависит от одного AI vendor |
| Installation | Offline replay, local single-user, team self-hosted (Compose), cluster self-hosted (Helm) | AI inference hardware — отдельный профиль; SaaS BugClone не обязателен |

Не входит в конечную спецификацию: автоматическая поддержка всех проприетарных ERP, всех возможных DB, аппаратных устройств/embedded, произвольных нативных desktop UI, неконтролируемая работа на production, автономный выпуск исправления в рабочую ветку, доказательство универсальной эквивалентности программ и автоматическое восстановление целой системы по одному изображению. Это постоянные границы продукта, а не скрытые незапланированные задачи. Новые классы приложений расширяют спецификацию только через RFC.

### 19.3. Обязательные расширенные функциональные требования (FP)

| ID | Требование | Проверяемая поставка |
|---|---|---|
| FP-01 | Унифицированные runtime, datastore, browser, dependency и test adapter contracts | Версионированный capability manifest, lifecycle, error taxonomy, contract kit; unsupported — typed result |
| FP-02 | Backend templates | FastAPI/Django/Express/NestJS examples; два generic reference apps (Spring Boot, ASP.NET Core) с documented hooks, health и fixture |
| FP-03 | MySQL adapter | Introspection, FK/unique/check, generated/autoincrement fields, transactions, seed plan, snapshot/reset и deterministic export/reload |
| FP-04 | SQLite adapter | Чистый clone file, FK enforcement, WAL-safe checkpoint, schema + deterministic seed; исходный файл неизменяемый |
| FP-05 | MongoDB adapter | Synthetic documents, validators, unique indexes, explicit relationship hints, snapshot/restore в выделенной базе, ObjectId mapping |
| FP-06 | Составной dataset | Общий LogicalEntityMap и provenance для нескольких datastore; неатомарное восстановление допускается только на остановленном приложении; consistency check до старта |
| FP-07 | Cross-browser reproduction | 3 engine profiles, action/selector fallback, exact browser versions, screenshot diff с настроенными viewport/font/locale; один bug может быть специфичен для engine |
| FP-08 | Recorder для Chromium и Firefox | Opt-in capture, explicit tab/origin allowlist, pause/stop, preview and redaction, encrypted local buffer/automatic expiration |
| FP-09 | Визуальная лаборатория | Screenshot/video timeline, OCR/region grounding, DOM correlation, overlays, expected/actual/difference, evidence link у каждого наблюдения, ручная корректировка |
| FP-10 | HTTP virtualization | Allowlisted stateful stubs: method/path/body matcher, sequence, expected error/timeout/rate limit, deterministic clock; unknown request denied или typed mismatch |
| FP-11 | WebSocket и async event oracle | Тест логической корреляции сообщений, bounded sequence/partial order, timeout и non-delivery; capture-only не считается проверкой |
| FP-12 | Broker adapters | RabbitMQ и Kafka: isolated queue/topic, seed events, controlled restart, headers/key/order assertions согласно семантике брокера; никакого promise exactly-once для произвольного приложения |
| FP-13 | Redis dependency adapter | Seed/reset только внутри выделенного instance, TTL/time policies, synthetic keys, ограниченные типы данных; no prod key export |
| FP-14 | Fault scenarios | Заранее утверждённые задержка, отказ, retry, duplicate delivery, reorder только там, где разрешено семантикой; experiment metadata сохраняется в capsule |
| FP-15 | Flaky/concurrency diagnosis | Повторения с зафиксированными seeds, schedules и worker limits, confidence interval и sample count; при отсутствии строгих повторов только отдельный statistical verdict |
| FP-16 | Safe source investigation | Локальный индекс кода/символов/stack frames/source maps, привязанный к commit, incremental update и cross-references; AI references проверяются по существующим файлам/линиям |
| FP-17 | Cause/fix laboratory | Сравнить baseline и supplied patch; опционально предложить patch как diff с обоснованием и evidence, sandbox tests; отдельная явная approval перед созданием PR; no auto-merge |
| FP-18 | Android runtime adapter | Dedicated emulator worker, clean AVD/test app installation, UI/logcat capture, fresh-state reset, native action/assertion adapter, export run manifest |
| FP-19 | iOS simulator adapter | Dedicated authorized macOS worker, Xcode build/install, clean simulator state, UI screenshot/log/test assertions; export exact platform prerequisites without redistribution of SDK |
| FP-20 | Electron runtime adapter | Isolated Linux display/session, fresh userData dir, bind to lab network only, screen/action/DOM where available, per-app manifest and reset |
| FP-21 | External issue + source providers | GitHub/GitLab/Jira/Linear capability matrix, import source links/attachments/comments according to scopes, idempotent create/update of BugClone result link |
| FP-22 | Slack / webhooks / APM | Sanitized status notification opt-in; signed inbound webhook + deduplication; Sentry/Jaeger/OTLP evidence imports, no live connector required for offline case |
| FP-23 | Developer platform | Python and TS SDKs, API examples (incl. async jobs/SSE), MCP text/structured contracts and MCP Apps views, IDE MCP config recipes, local provider setup |
| FP-24 | Adapter ecosystem | Local trusted registry, package digest/provenance, explicit installation/approval, compatibility check, isolated execution capability declarations, no arbitrary plugin auto-download from issue |
| FP-25 | Team administration | OIDC integration + local bootstrap/recovery auth, project RBAC, service principals, quotas, audit search/export, retention and delete policy, approved sharing, revoke credentials |
| FP-26 | Cluster execution | Helm charts, separate control-plane and runner pools, persistent artifact store, queue routing, dedicated hardened sandbox, resource budgets/network isolation, lease/cancellation/cleanup |
| FP-27 | Operational maturity | SLO measurement, backups/PITR where configured, disaster recovery runbook, upgrade/rollback, migration rehearsal, alerting, capacity guide, offline replay |
| FP-28 | Portable multi-runtime capsule | Preserve support-profile IDs, adapter versions, exact images/source, dependency graph, fixture sets, event scripts, device prerequisites, oracle and evidence; replay on compatible authorized worker without LLM |
| FP-29 | Full benchmark | Locked benchmark with known positive/negative/unknown cases per supported class, public reproducible methodology, test variants, failure analysis and measured time/cost |
| FP-30 | Final release | All core FR/NFR/MUST tests and FP/FT tests green, signed immutable artifacts, independent fresh installs, public security/license/compatibility policies and one-command web demo |
| FP-31 | Accessibility and usability | Keyboard-first main workflows, progress/approval/error states, responsive dashboard, human-readable exact blocked reasons, localized UI architecture (English complete, Russian translation shipped) |
| FP-32 | Data governance | Policy per project, classify fields, secret scanning, configurable masked evidence views, download approval, structured deletion including derived artifacts and object-store lifecycle; no raw PII in telemetry |

### 19.4. Дополнительные компоненты и инженерные контракты

**Сохраняем язык по ответственности, а не ради количества языков.**

- Python/FastAPI — расширение core control plane, typed adapter SDK, Temporal workflows, integrations, native-device worker orchestration, OpenAPI, policy/approval; Alembic migrations. Не выполнять guest commands внутри API процесса.
- Rust — constraint and reduction engine, canonical graph/dataset interchange, deterministic seeded algorithms, bounded streaming. DB adapters переводят engine-specific schema в typed constraint IR; unsupported constraint сохраняется как opaque, а не удаляется. Движок не является драйвером всех БД и не получает production credentials.
- TypeScript/Node — Playwright, capture extensions, event/UI tests, MCP Apps client views и TypeScript SDK; Next.js web app. UI только отображает policy decisions; вся авторизация на сервере.
- SQL — отдельный metadata PostgreSQL и тестовые engine-specific adapters; не существует единой SQL-диалектной гарантии. MongoDB adapter отдаёт typed document plan, не SQL.
- Kotlin/Java, Swift/XCTest и .NET/C# — небольшие reference apps/runner fixtures, когда нужен native test target; не дополнительные core microservices.
- Helm/Kubernetes YAML и OCI packaging — инфраструктура distribution и isolated execution. Поддерживается и Compose без Kubernetes. Terraform example допускается только для документированной reference infra; облачный аккаунт не обязателен.
- HTTP virtualization: WireMock/MockServer-style adapter либо собственный ограниченный deterministic responder с JSON schema; fault proxy (Toxiproxy-style) только на тестовой сети. Для native UI — Appium driver adapters с platform-specific runner. Для auth — OIDC provider integration, не самописный криптопротокол.
- **Semantic search:** локальный repository index (Tree-sitter/LSP where available + lexical index), commit/file hash/line offsets; embeddings только opt-in и с cache/invalidation. Векторная БД не обязательна: PostgreSQL metadata достаточно для большинства функций, добавление pgvector оформляется ADR по измерениям. Model output — структурированные hypotheses/test plans, не исполняемый privilege grant.

#### AdapterProtocol v1 (extend §5.4 / §15.2)

Все adapters регистрируют: kind, name, version, required_host, supported_features, unsupported_features, input/output schema IDs, required capabilities, resource estimates, compatibility ranges, license/SPDX. Lifecycle: discover/validate → prepare → reset → run/inspect → collect sanitized evidence → cleanup. Reversible prepare и idempotent cleanup обязательны. Credentials выдаются только разрешённому trusted component и отдельно от untrusted application. Plugin contract suite проверяет permission denied, timeout, cancellation, retry, schema mismatch, partial prepare, missing dependency and corrupt artifact. Несовместимый adapter не активируется автоматически.

#### Data and event contracts

- `StoreSpec`: store_id, engine, endpoint_ref, schema_hash, adapter_ref, constraints_profile, synthetic_seed, logical_entity_map_ref; реальные endpoint secrets отсутствуют.
- `FixtureSet`: list of store-specific plans + identity conversion map (synthetic IDs only), provenance, seed versions, reset strategy, verification checks; общий load barrier перед запуском приложения.
- `DependencySpec`: dependency_id, protocol, adapter_ref, mock rule refs, egress allowlist, clock profile, required test network. Default-deny неизвестных внешних запросов.
- `EventPlan`: key/correlation token, action enum, logical step, payload artifact ref, expected partial order, retry/failure conditions, budget; исходные customer payloads запрещены по умолчанию.
- `DeviceProfile`: os/simulator version, image/runtime artifact ref или prerequisite, architecture, app identifier, build/install recipe, locale/timezone/viewport, automation driver ref, reset policy. Нельзя заявлять portable-to-any-host; prerequisite validation проводится до исполнения.
- `ExperimentResult`: case/run IDs, profile fingerprint, oracle verdict, attempt summaries, per-attempt symptom evidence, experiment parameters, cost/runtime, blocked reasons. Статистика и confidence отдельно от strict verdict.
- Дополнительные metadata entities: adapter_installations, capability_profiles, project_integrations, webhook_receipts, store_plans, dependency_plans, device_profiles, experiments, experiment_attempts, worker_pools, worker_leases, audit_exports. FK на project/case, unique idempotency keys, audit timestamps. Миграция forward-only with backed-up rollback procedure. Большие payloads — CAS refs.

#### Дополнительные интерфейсы

REST follow §10 authentication/idempotency conventions:
- GET /v1/capabilities, GET /v1/adapters, POST /v1/adapters/validate; admin-scoped installation/removal с approval.
- PUT /v1/projects/{project_id}/integrations/{provider}, POST /v1/projects/{project_id}/integrations/{provider}/test, POST /v1/integrations/{provider}/webhooks (signature before processing).
- POST /v1/cases/{case_id}/experiments, GET /v1/experiments/{experiment_id}, POST /v1/experiments/{experiment_id}/cancel.
- GET /v1/cases/{case_id}/visual-comparison, POST /v1/cases/{case_id}/fix-proposals; patch artifacts review-only, write-back to Git requires separate approved action.
- GET /v1/worker-pools, GET /v1/worker-pools/{pool_id}/health, admin operations protected by RBAC; POST /v1/projects/{project_id}/audit-exports for authorized users.

CLI extensions: `bugclone doctor` (capability diagnostic), `bugclone adapters list|validate`, `bugclone profiles list`, `bugclone experiment run|status|cancel`, `bugclone case compare`, `bugclone integrations test`. SDK wrappers use same contracts. MCP tools: `list_capabilities`, `get_visual_comparison`, `run_experiment`, `get_experiment`, `compare_fix`; effectful methods return typed approval/job IDs and obey project scopes. Embedded MCP Apps render evidence read-only by default, no hidden action outside host permissions.

### 19.5. Экраны зрелого приложения (дополнение к §4.6)

| Экран | Действия и состояния |
|---|---|
| Project overview | Active cases, failed runs, assigned reviewer, usage/budget, exact capability readiness |
| New Case wizard | Upload/select issue or repo, materials, privacy preview, symptom and expected behavior, environment profile, human-confirmed launch |
| Evidence Studio | Media/frames, zoom/regions, timeline, OCR + DOM/source correlation, compare expected vs actual, edit fact/hypothesis and attach evidence |
| Environment Builder | Service graph, source commit, health, image locks, stores, dependency stubs, device/browser selection, approval diff |
| Dataset Lab | Schema/relationship graph, logical IDs and constraint status, fixture count before/after reduction, seed and resynthesize, validation |
| Experiments | Run timeline, seeds, retries, fault profile, event correlations, live sanitized logs, cancel, strict vs statistical results |
| Verification and Fix | Reference vs candidate, matched clauses, independent runs/controls, supplied patch compare, reviewed diff, export regression test |
| Capsule | Preview manifest/files/digests, export approval, local replay command, support/profile warning, import inspection |
| Integrations / settings | Provider scopes, test connector, webhook status, model routing, adapter versions, data retention, permissions and budgets |
| Operator console | Worker pool capacities and leases, queue lengths, failure/recovery, cleanup, health/alerts, blocked cases with no automatic raw-data access |

Global UI requirements: every long job has status/progress and cancellation where safe; empty/denied/offline/resource-limited states are explicit. A screenshot red border alone does not imply diagnosis. Operator and viewer roles see only allowed information. Screen-reader/keyboard tests cover onboarding, case, evidence approval, launch, result, export.

### 19.6. Полный продолженный план реализации (этапы 18–29)

Каждый этап начинается после утверждённого predecessor gate; задачи оформляются как issues с ID требований FP/FT и BD/DT, изменяемыми contracts, tests и reproducible demo. Допустима параллельная работа над независимыми adapters после стабилизации protocol. Core этап 17 завершает внутренние release artifacts, а не закрывает весь продукт.

#### Этап 18. Generalized adapter system & multi-store reconstruction
**Зависимость:** 17. **Технологии:** Python/Rust, MongoDB/MySQL/SQLite/PostgreSQL test instances, JSON Schema, property-based tests.  
**Работы:** стабилизировать AdapterProtocol, capability registry и fixture IR; реализовать три новых datastore adapters, mapping and barrier, Django/NestJS templates и generic Spring/.NET examples. Добавить conformance harness в CI.  
**Gate:** один пользовательский case с двумя хранилищами, три новых datastore single cases и исходный PG benchmark replay проходят; unsupported constraints дают explicit block; source volume unchanged.  
**Trace:** FP-01–06, FT-01–04.

#### Этап 19. Cross-browser and visual evidence lab
**Зависимость:** 17; общий contract 18. **Технологии:** TypeScript, Playwright, WebExtensions, OCR/CV pipeline, Next.js.  
**Работы:** engine profiles, selector strategy, screenshot difference and video keyframes, evidence grounding, Firefox recorder, privacy preview, UI overlays and native vs emulated labels. Добавить accessibility workflow tests.  
**Gate:** independent browser-specific positive/negative tests across three engines; visual-only unknown case remains unverified; capture never records non-allowlisted tabs.  
**Trace:** FP-07–09/31, FT-05–07.

#### Этап 20. Distributed dependency, async & flaky laboratory
**Зависимость:** 18. **Технологии:** RabbitMQ/Kafka/Redis reference instances, HTTP/WebSocket test clients, deterministic mocks/proxy, Temporal bounded experiments, Rust reduction.  
**Работы:** isolation per test, dependency plans, event oracle, retries/errors/timeouts, controlled ordering/duplicate scenarios, capture/replay sanitization, statistical reporting. Validate clock/side effect assumptions before run.  
**Gate:** HTTP stateful bug, Redis TTL bug, RabbitMQ duplicate-processing bug, Kafka ordering-sensitive bug и WebSocket scenario воспроизводятся на отдельных стендах; unrelated failures do not pass; no egress.  
**Trace:** FP-10–15, FT-08–11.

#### Этап 21. Source analysis, fix experiments and model ecosystem
**Зависимость:** 18–20 (can build index earlier). **Технологии:** Python, Tree-sitter/LSP, provider protocols, structured outputs, OTel GenAI metrics, git worktrees/snapshots.  
**Работы:** normalized repo index, source/case references, compare supplied patch, optional AI diff proposal with bounded context and tests; Anthropic/OpenAI/local adapters with feature detection; approvals before external transfer/PR.  
**Gate:** known synthetic bug verified against original commit and absent on valid patch, irrelevant patch fails, hallucinated source reference rejected, model unavailable leaves deterministic replay working.  
**Trace:** FP-16/17/23, FT-12/13.

#### Этап 22. Native application adapters
**Зависимость:** 18–19. **Технологии:** Appium/UIAutomator Android emulator worker, XCUITest/Appium iOS simulator on authorized macOS, Electron isolated Linux worker.  
**Работы:** device manifests, clean snapshots/reset, action evidence and network backends; explicit UI automation capabilities; separate worker pools and host preflight. Reference native mini-apps and independent regression fixtures. No real user phone/simulator snapshot imports.  
**Gate:** at least one known defect and one negative control for each platform; fresh-state rerun without LLM; missing SDK/host blocks with setup instruction; app data and test secrets wiped after session.  
**Trace:** FP-18–20/28, FT-14–16.

#### Этап 23. Integration and extension ecosystem
**Зависимость:** 18, 21. **Технологии:** Python adapters, OAuth/OIDC client libraries, signed webhooks, MCP SDK + Apps, TypeScript/Python SDK.  
**Работы:** GitLab/Jira/Linear/Slack and APM adapters, webhook receipts/idempotency, import/outbound approvals, provider contracts, SDK examples, plugin author kit/trusted registry, IDE config docs and fallback MCP.  
**Gate:** contract fixtures plus authorized test accounts where live APIs require them, duplicate deliveries no duplicated side effects, expired tokens handled, unsigned/mismatched plugin rejected, text MCP works with no UI extension. Live verification status separately documented if an external account is unavailable; acceptance cannot claim tested live integration without evidence.  
**Trace:** FP-21–24, FT-17–19.

#### Этап 24. Team security & scalable deployment
**Зависимость:** 20–23. **Технологии:** OIDC, Temporal, PostgreSQL, CAS/S3-compatible, Kubernetes/Helm, dedicated sandbox runtime, OTel/Prometheus/Grafana.  
**Работы:** multi-project quotas, secure credential lifecycle, control plane replicas, worker admission/leases, namespace and network segmentation, resource policies, dedicated capable nodes, backup/restore and upgrade rehearsals. Kubernetes alone is not an isolation boundary: sandbox and node placement must pass adversarial tests; native macOS worker stays external.  
**Gate:** local/team/cluster installation tests; parallel synthetic projects isolated; lost worker lease recovered without duplicate verified result, orphan cleanup; restore in clean installation; no raw data in operator telemetry.  
**Trace:** FP-25–27/32, FT-20–23.

#### Этап 25. Autonomous Discovery Core
**Зависимость:** 17–19 и 24 для hardened execution. **Технологии:** Python, Temporal, PostgreSQL, Rust, TypeScript/Playwright, OpenAPI.  
**Работы:** campaign/action/state/invariant contracts, sandbox policy, typed capability registry, deterministic graph exploration, UI/API stateful actions, synthetic actors, evidence capture, budget/cancel/checkpoints; discovery-specific specs and test suite (§21).  
**Gate:** незнакомый synthetic demo без bug report исследуется по разрешённому профилю; observed states and valid/invalid action outcomes recorded; no unapproved execution.  
**Trace:** BD-01–07/16/19/24, DT-01–04/15.

#### Этап 26. Discovery Strategies, Invariants & Coverage
**Зависимость:** 25, 20–22. **Технологии:** Hypothesis, Rust reduction/graph, Playwright/device adapters, event/fault profiles, OTel.  
**Работы:** behavioral property-based tests, bounded functional fuzzing, approved business invariants, multi-user concurrency, async/fault and metamorphic/differential experiments, coverage frontier/novelty ranking, optional typed LLM planner. Per-profile test adapter conformance.  
**Gate:** curated unknown boundary/invariant and event/concurrency bugs detected with evidence; expected behavior and unknown business rules correctly qualified, coverage denominators truthful.  
**Trace:** BD-08–15/23, DT-05–12/17.

#### Этап 27. Discovery Verification, Product Interfaces & Benchmark
**Зависимость:** 25–26, 23–24. **Технологии:** existing Oracle/reducer/workflow + Next.js, MCP/SDK, CI campaign runner.  
**Работы:** finding triage/dedup, observed-candidate reference → reproduction → capsule bridge, review and rules UI, CLI/API/MCP/SDK, approved schedule/CI triggers, DiscoveryBench locked eval, docs and replay.  
**Gate:** independent campaign without known bug finds and automatically verifies a new defect, valid negative control and 3 fresh runs, capsule replay without LLM; all BD/DT tests and discovery benchmark gates pass.  
**Trace:** BD-16–24, DT-13–18.

#### Этап 28. Full benchmark, product UX and compatibility freeze
**Зависимость:** 18–27. **Технологии:** GitHub Actions + dedicated platform runners, k6/Locust or measured workload harness, test fixtures, docs tooling.  
**Работы:** freeze support matrix, expand BugCloneBench, blind eval + independent replay, accessibility/localization, docs examples, install/upgrade and capsule migration audit, resource/budget targets. Pilots from allowed synthetic/non-production cases; no customer data publication.  
**Gate:** every certified capability has conformance, E2E, negative control and reproducibility evidence; public methodology and raw sanitized metrics; no unresolved P0/P1.  
**Trace:** FP-28–32, FT-24–27.

#### Этап 29. Final product GA
**Зависимость:** все предыдущие. **Работы:** complete §17 gate and §19.8 checklist, publish signed final tags/releases/packages, OCI images, Helm charts, compatibility matrix, SBOM, docs, sample capsules, benchmark, license and contribution policy. Independent external-host installation and replay using only public documentation. Freeze API/schema v1; migration from prerelease documented; security patch and supported-version policy active.  
**Gate:** all FP-01–32 and FT-01–27, BD-01–24 and DT-01–18, SDD-01–12, all original FR/NFR/T and core release gates accepted, final approval by maintainer. Only now complete project / release 1.0. Post-release operations are ongoing maintenance, not unfinished mandatory development requirement.

### 19.7. Расширенная тестовая матрица и приемочные сценарии

Каждый FT — обязательный test group; fixture source, exact profile/tool version, expected verdict, trace/artifact digests и фактический результат сохраняются в release evidence. Если среда не поддерживает профиль, общий релиз не получает соответствующую certification до прохождения gate.

| ID | Проверка | Ожидаемый результат |
|---|---|---|
| FT-01 | Adapter wrong version / cancellation / partial prepare | Typed error; no execution without admission; resources cleaned |
| FT-02 | MySQL and SQLite relational fixtures + constraints | Synthetic reload preserves supported constraints and chosen bug oracle; original store intact |
| FT-03 | Mongo validators, unique document indexes and reference mapping | Valid synthetic documents; unknown constraints blocked, not silently dropped |
| FT-04 | PG+Redis or PG+Mongo consistency across reset | Logical mapping valid; application starts only after fixture barrier |
| FT-05 | Chromium/Firefox/WebKit deterministic test + browser-only defect | Profile matched separately; no unsupported cross-browser claim |
| FT-06 | UI screenshot/video with conflicting log evidence | Evidence conflict flagged; no invented root cause; actual/expected diff available |
| FT-07 | Recorder attempts cross-origin data and secret capture | Scope and redact policy applied before persisted/remote data |
| FT-08 | Stateful HTTP service + unexpected endpoint | Expected stub scenario works; unexpected request denied/recorded as mismatch |
| FT-09 | RabbitMQ duplicate and Kafka message correlation | Controlled bug condition and negative control; correct broker semantics |
| FT-10 | WebSocket ordered and missing messages, Redis TTL/reset | Defined oracle matches only expected predicates, time bounds respected |
| FT-11 | Non-deterministic scenario under five+ controlled attempts | Counts and uncertainty displayed; not strict VERIFIED unless core criteria pass |
| FT-12 | Baseline commit vs fixed and irrelevant patch | Bug absent on valid patch with controls; irrelevant patch not accepted |
| FT-13 | AI hallucinated path, unavailable model, rejected cloud consent | Invalid references rejected; replay works without provider; no unintended transfer |
| FT-14 | Android clean emulator case | Independent bug rerun and clean-state negative control; no residual app data |
| FT-15 | iOS clean simulator case | Authorized Mac profile and same observable oracle; unsupported host blocked |
| FT-16 | Electron isolated profile | Fresh userData and display, independent rerun, restricted network and cleanup |
| FT-17 | Issue/provider token scope, duplicated webhook | No unauthorized import or write; exactly one logical job/result transition |
| FT-18 | Plugin missing signature/digest mismatch/permission escalation | Denied before activation; audit reason |
| FT-19 | SDK/MCP contract and unsupported embedded view | Stable structured responses, approval flow, text fallback |
| FT-20 | Two projects + hostile sandbox fixture | No cross-project data/network/runner control; restricted host access |
| FT-21 | Lost node/worker, API restart, queue overload | Durable recovery; bounded jobs and cleanup; no false/repeated final result |
| FT-22 | Backup + restore + migration/rollback rehearsal | Restore measured RPO/RTO on documented reference infrastructure; capsule compatibility verified |
| FT-23 | Retention, delete, revoke scoped credentials, audit export | No access after revocation; deletion and retention applied across metadata/artifacts per policy |
| FT-24 | Offline replay of multi-store/event/device capsule on compatible clean host | No AI calls; exact prerequisite validation and independently matching oracle |
| FT-25 | Full benchmark holdout and unknown cases | Predeclared metric gates pass; results include failures and no false VERIFIED for benchmark negatives |
| FT-26 | Responsive UI keyboard/accessibility, English/Russian, onboarding + blocked errors | Required workflows usable, readable errors, independent installer task completes |
| FT-27 | Compose/Helm installation, package digest, documented CI/CLI/MCP demo | All public instructions work on certified profile; source/license/security docs complete |

#### Benchmark and performance gates for the full release

- Expand the Core 30-scenario minimum to **at least 80 curated cases**: at least 50 positive and 30 negative/unknown; locked holdout at least 24, stratified by support profile. Each mandatory DB/runtime/device/broker has at least one positive and one negative case; core cases retained to measure regression. Not every cross-product combination must be included.
- Core accuracy minima from §14 remain mandatory. For expanded positive holdout set, target ≥ 70% verified reproduction in declared eligible cases with bounded human review (turn count and time recorded); report per-class rate and confidence intervals, not just pooled metric. For negative/unknown benchmark cases: zero strict false VERIFIED in the fixed evaluated set (not a mathematical guarantee on future inputs). Publish not-enough-evidence and blocked rates.
- Performance targets are acceptance workload budgets, not claims of measured speed: reference local host 8 vCPU/32 GiB, explicit storage; target 5 min median setup for cached small Compose demo, 15 min p95 for core small reproduction under fixed budget; complex/native cases separate budgets. Measure cold pulls/builds separately and document how model time/cost is included. Cluster reference: 3 control/worker-capable nodes or equivalent topology, 20 simultaneous small accepted jobs with per-project fair limits; queue under excess load returns bounded status, not resource exhaustion. Resource demand of native workers and target apps reported separately.
- Operational targets at reference deployment: metadata and queue p95 read API ≤ 500 ms at 50 concurrent clients with artifact download excluded, worker heartbeat/lease recovery ≤ 5 min after simulated failure, recovery drill RTO ≤ 2 hours and RPO ≤ 15 min for configured production-grade backup profile. Must measure; if a target fails, optimize or explicitly revise approved requirement before claiming full acceptance.
- Security gates remain mandatory for every execution profile; no untrusted plugin or AI command acquires host privileges, no production writes, zero unresolved critical/high findings that impact supported profiles. Coverage metrics supplement, never replace, threat-model and isolation tests.

### 19.8. Окончательная Definition of Done (весь продукт)

- [ ] Утверждена и реализована финальная matrix (§19.2) с проверенными версиями и installation requirements.
- [ ] Все 49 core FR, 30 core NFR, 32 original T-groups и 32 FP, 27 FT-groups, 24 BD и 18 DT-groups закрыты доказательствами; original §17 checklist выполняется вместе с этим.
- [ ] Все 12 SDD quality gates из §20 выполнены, 100% обязательных требований отображены в traceability index с реальным acceptance evidence, spec-release-check green.
- [ ] Этапы 0–29 завершены; нет deferred обязательных функций под названием «следующая версия». P0/P1 отсутствуют; P2 только документированные некритичные дефекты, не пропущенные FP/BD.
- [ ] BugClone standalone запускается без других pet projects; доступны CLI, MCP, Web UI, API, SDK; отдельный replay без LLM; setup recipes для local/team/cluster.
- [ ] Документированы authorized source, privacy, isolation and model limits; каждый поддерживаемый профиль умеет вернуть honest blocked/unsupported result.
- [ ] Реально работают синтетические демонстрации: автономный поиск неизвестного бага → verified capsule; скриншот → UI/API/DB reproduction; microservices event bug → capsule; cross-browser bug; Android/iOS/Electron case на поддерживаемых стендах; patch comparison. Никаких демо, выдающих устаревший статический JSON за выполненный run.
- [ ] Новому разработчику хватает публичного README для установки, запуска demo и добавления adapter с contract tests; public docs include troubleshooting, data policy и contributions.
- [ ] Произведён независимый review разрешений, миграций, reproducibility, threat model и источников; release artifacts привязаны к commit и checksums; лицензии зависимостей и test data проверены.
- [ ] Финальные результаты benchmark и эксплуатационных испытаний фактически получены и опубликованы. Не заменять будущие измерения заранее записанными показателями.
- [ ] Принят процесс security updates, bug fixes, backwards-compatible minor releases, compatibility updates and RFCs. Публичный GA выпускается только после приёмки.

### 19.9. Оценка трудоёмкости и распределение приоритетов

Оценка Core из §16 применяется только к этапам 0–17. Для расширенных этапов плановый диапазон человеко-недель (один опытный full-time разработчик, без учёта задержек внешней сертификации и параллелизации): 18 — 4–7; 19 — 3–5; 20 — 5–8; 21 — 3–5; 22 — 6–10; 23 — 4–7; 24 — 4–7; discovery 25 — 4–6, 26 — 5–8, 27 — 4–6; 28 — 3–5; 29 — 1–2. Дополнительно ~46–76 человеко-недель к Core ~20–32, суммарно ориентировочно 66–108 человеко-недель (около 15–25 месяцев при непрерывной полной занятости одного инженера). Это предварительное планирование широкой платформы, не коммерческая смета и не обещание сроков. После этапов 0, 6, 17 и технических spikes 18/22/24 пересчитать. Native и cluster профили требуют выделенных ресурсов и компетенций, возможна работа контрибьюторов. При ограниченном времени сначала закончить и показать Core как alpha/beta, но не объявлять всё ТЗ выполненным. Не сокращать безопасность и достоверность ради портфолио.

### 19.10. Жизненный цикл после завершения проекта

- Patch 1.0.x: исправления, security patches, совместимость зависимостей в заявленной матрице.
- Minor 1.x: обратносуместимые новые adapters/capabilities, если есть спрос; улучшения скорости и UX, расширение benchmark. Уже обязательные функции §19 не относятся к таким отложенным улучшениям.
- Major 2.x: только при необходимости несовместимого публичного контракта с RFC, migration guide и deprecation policy. Не обязателен для завершения данного проекта.

Возможность дальнейшего развития присуща любому open-source продукту. Полнота ТЗ означает закрытую конечную спецификацию и контролируемые границы; она не означает предсказание всех будущих требований или отсутствие дальнейших багов.

### 19.11. Дополнительные официальные ориентиры для implementation spikes

- Playwright engines and installation: https://playwright.dev/docs/intro ; https://playwright.dev/docs/browsers
- Android Emulator setup and data/snapshot profiles: https://developer.android.com/studio/run/emulator/ ; https://developer.android.com/studio/run/emulator-snapshots
- Apple Xcode simulator/device constraints: https://developer.apple.com/documentation/xcode/running-your-app-on-simulated-or-physical-devices
- Остальные platform adapters, DB-specific features, Helm/Kubernetes isolation, OAuth scopes, Appium drivers и MCP Apps должны получить pinned release documentation и conformance evidence в соответствующих spikes; выбор инструментов в этом ТЗ является проектным решением, а не заявлением о уже проверенной интеграции.

**Окончательный результат:** BugClone — самостоятельная open-source платформа для автономного обнаружения, диагностики, воспроизведения, минимизации и независимого подтверждения ошибок в предоставленных пользователем приложениях. Основной инновационный артефакт — проверяемый переносимый Bug Capsule со стендом, синтетическими данными, тестами и доказательствами; AI помогает строить проверяемые эксперименты, но не подменяет эксперименты. Полный продукт завершается после 29-го этапа и всех обязательных ворот, а не после первого работающего демо.
---

## 20. Spec-Driven Development (SDD) — обязательная методология разработки и управления требованиями

**Нормативный статус:** SDD применяется с этапа 0 до окончательной приёмки этапа 29 и для последующего сопровождения. Это не дополнительная функция BugClone для конечного пользователя и не новый runtime-сервис: это способ создания и проверки самого проекта. Применение SDD обязательно для разработчиков, контрибьюторов и AI coding agents (Codex, Claude Code, GitHub Copilot и др.). Используется GitHub Spec Kit как основной dev-toolkit, закреплённый на проверенной версии на этапе 0. Спецификации и автоматические проверки хранятся в самом репозитории независимо от доступности конкретного LLM/клиента. Если toolkit несовместим с выбранным клиентом, допустим эквивалент через собственные repo scripts/templates с сохранением всех quality gates и документированным ADR. Не требуется устанавливать Spec Kit в production image BugClone.

### 20.1. Иерархия требований и source of truth

1. **Master Product Specification:** настоящий документ, сохранённый как `docs/specifications/technical-specification.md`. До начала implementation он получает утверждённую revision, content digest и git commit. Идентификаторы G, FR, NFR, FP, BD, T, FT, DT и SDD стабильны. Самовольное исключение требований запрещено.
2. **Constitution:** `.specify/memory/constitution.md` — обязательные engineering principles ниже, применяемые ко всем feature specs. Constitution не отменяет продуктовые требования; если возникает противоречие, оно фиксируется как блокер и разрешается через RFC/ADR.
3. **Feature specification:** `specs/<feature-id>/spec.md` — конкретизирует часть Master: scope, требования, сценарии, ограничения, measurable acceptance. Не переписывает Master без approved change request.
4. **Plan & contracts:** `plan.md`, schemas/contracts, threat model, data-model.md, research.md и ADR — инженерные решения, объясняющие реализацию spec.
5. **Tasks & tests:** `tasks.md`, test plan, CI evidence, source code. Код не является источником требований. Изменение поведения начинается со spec/change request, а не с подгонки формулировок под уже написанный код.

**Выбранная модель persistence:** живые спецификации (living specifications). После выпуска feature не архивируется как устаревший prompt. Актуальные spec/plan/tasks/contracts остаются в git, изменения версионируются с ревью, исторические states доступны по tags/commits. Генерируемая документация API/schema получена из утверждённых contract artifacts; при drift CI блокирует release. Конфликт источников не разрешается автоматически приоритетом свежей даты файла.

### 20.2. Project Constitution (обязательные принципы)

- **I. Correctness before AI:** LLM генерирует гипотезы и планы, не присваивает VERIFIED. Достоверный verdict определяется oracle, evidence, независимыми fresh runs и negative controls.
- **II. Security & privacy by design:** default deny, least privilege, synthetic-only by default, project isolation, no production mutation, explicit approval for sensitive operations, секреты не попадают в prompts/logs/fixtures. Изменение security boundaries — только approved ADR.
- **III. Contract-first architecture:** публичные REST/MCP/SDK, worker and dataset contracts версионированы; JSON Schema/OpenAPI/typed DTO не дублируются вручную. Compatibility и migration tests обязательны.
- **IV. Test-first for behavioral changes:** TDD Red → Green → Refactor для алгоритмов, policy, state machine и defects; acceptance/contract tests определяются из spec до соответствующей реализации. Exploratory spikes могут не следовать TDD, но не входят в production без перепроектирования и тестов.
- **V. Traceability:** requirement → feature spec → tasks → tests → implementation PR → immutable CI/release evidence. Нет feature «сделано» без измеримого acceptance; нет undocumented changes в support matrix.
- **VI. Reproducibility:** pin toolchain/dependencies, source revision, fixture seed, test profile; replay without LLM; ложное подтверждение — release blocker.
- **VII. Simplicity and responsibility:** Python/Rust/TypeScript по утверждённым границам, минимум runtime services, ADR для новой зависимости, отсутствие технологии «для резюме», не проходящей Need/Cost test.
- **VIII. Open-source readiness:** self-hosted, readable documentation, repeatable setup, license compliance, contributor usability; код и спецификации должны быть понятны без исходной AI-переписки.
- **IX. Human accountability:** AI-агент может подготовить spec, plan, code, tests, review findings, но не имитирует human approvals, не меняет недостигнутые thresholds, не публикует и не раскрывает приватные сведения без полномочий.
- **X. Evidence-based release:** release gates измеряются, не подменяются предполагаемыми цифрами. Любая обязательная функция остаётся open до объективной приёмки.

### 20.3. SDD lifecycle для каждой feature / технического изменения

| Шаг | Артефакт | Условие перехода |
|---|---|---|
| 0. Constitution | Утверждённые принципы + baseline Master revision | Принципы приняты; публичные контракты и ограничения безопасности не противоречат scope |
| 1. Specify | spec.md, requirement IDs, scenarios и non-goals | Каждое обязательное поведение сформулировано проверяемо, ошибки/denied states включены |
| 2. Clarify | decision-log / clarification.md | Все блокирующие неоднозначности закрыты или feature помечена BLOCKED; неблокирующие допущения записаны с default |
| 3. Plan | plan.md, ADR, data-model, contracts, quickstart | Проверены архитектурные границы, state transitions, security, failure handling, performance, миграции |
| 4. Checklist | checklists/requirements.md, security.md при необходимости | Назначенный reviewer проверил качество требований; чекбоксы не означают, что код уже готов |
| 5. Tasks | tasks.md с ordering, зависимостями, expected files/commands и acceptance IDs | Каждая задача имеет результат и тест; зависимость и scope описаны; spike отделён от production task |
| 6. Analyze | consistency-report.md или CI report | Согласованность spec/plan/tasks/contracts/master, отсутствие orphan requirements, unreviewed safety changes и blocking conflicts |
| 7. Implement | tests + production code + changes in docs | Выполнять малые tasks по зависимостям, сначала воспроизвести failing case/red test, затем code, green, refactor |
| 8. Review & Converge | acceptance report, patch review, traceable test results | Сопоставить реализованное поведение с spec. Если обнаружен gap — новая задача и повтор implementation, а не удаление requirement |
| 9. Merge / Release | approved PR, CI artifact, release evidence | Все обязательные tests green; approved spec and merge authority; обновлена traceability; никаких fabricated approvals |

Spec Kit предоставляет штатные workflow skills для constitution, specify, clarify, plan, checklist, tasks, analyze, implement и converge. Название/синтаксис invocation проверяется по документации конкретной pinned версии и выбранного агента, не жёстко вшивается в ядро проекта. В BugClone clarify/checklist/analyze обязательны даже если toolkit считает их факультативными. Converge не является заменой CI, human acceptance и privacy review.

### 20.4. Структура spec artifacts в репозитории

Дополнить монорепозиторий §15.1:

```text
bugclone/
├── AGENTS.md                       # instructions for coding agents, no secrets
├── .specify/
│   ├── memory/constitution.md      # stable project principles
│   ├── templates/                  # pinned, team-reviewed spec templates
│   └── scripts/                    # approved toolkit/workflow scripts
├── docs/
│   ├── specifications/
│   │   ├── technical-specification.md
│   │   ├── revision-manifest.json   # revision, commit, digest
│   │   ├── requirements.yaml        # canonical structured index of stable IDs
│   │   ├── traceability.yaml        # source → feature → test group / test node
│   │   └── decisions.md            # defaults, open decisions, owners, review
│   ├── adr/
│   └── rfcs/
├── specs/
│   └── 005-oracle-verification/
│       ├── spec.md
│       ├── plan.md
│       ├── research.md
│       ├── data-model.md
│       ├── contracts/              # reference canonical schemas or generate/check
│       ├── checklists/
│       │   ├── requirements.md
│       │   └── security.md
│       ├── tasks.md
│       ├── decisions.md
│       ├── test-plan.md
│       └── acceptance.md           # links to immutable test evidence
├── scripts/spec/
│   ├── validate.py
│   ├── check_traceability.py
│   └── check_contract_drift.py
└── .github/workflows/spec-guard.yml
```

Feature ID stable and unique; приведённая папка 005-oracle-verification — пример, не существующий код. Не создавать пустые нерелевантные артефакты: если data-model не затронута, plan явно указывает N/A и причину. Все значимые decisions содержат id, date, status, owner, affected IDs, alternatives, selected option, implications, reopen trigger. Test evidence может храниться в CI/CAS; в git — immutable links/digests и sanitized summaries, не реальные credentials, raw user evidence или private application sources.

### 20.5. Feature example: Failure Oracle

**Master:** FR-21, FR-22, FR-25, FR-26, T-11–15.  
**Spec:** пользователь с разрешённым reference case получает VERIFIED_REPRODUCTION только при строгом совпадении oracle с baseline в не менее чем 3 из 3 независимых fresh runs и прошедшем negative control. Отдельные verdict для INFRA_ERROR, DIFFERENT_FAILURE, FLAKY/CANDIDATE, SYMPTOM_REPRODUCED. Эти исходы не должны отображаться как VERIFIED.  
**Plan:** pure comparison/state transition logic, typed OracleSpec/OracleResult, persisted attempt IDs, isolated runner, no model authority to set verdict.  
**Tasks:** определить schema; записать acceptance tests T-11/12/13/14/15; реализовать normalization/comparison; реализовать aggregate gate; интегрировать Temporal activities и fresh runtime; в UI отобразить verdict и evidence; протестировать concurrency/idempotency.  
**Acceptance:** тест с 3 совпадениями и прошедшим контролем даёт VERIFIED, 2 совпадения + 1 timeout — нет; неправильный endpoint или не совпадающий fingerprint — нет. Любое отсутствие evidence — honest blocked/qualified verdict по §7.  
**Traceability example (planning, not actual passing record):**

```yaml
requirements:
  FR-25:
    source: "docs/specifications/technical-specification.md"
    source_section: "4.3"
    feature: "005-oracle-verification"
    tasks: ["ORACLE-03", "ORACLE-04"]
    acceptance_test_groups: ["T-13", "T-14"]
    implementation_state: "planned"
    evidence: []
```

Implementation_state values: planned, specified, ready, in_progress, implemented, verified, accepted, blocked. Переход accepted возможен только после реального acceptance; link/digest результата CI обязателен. Изменившееся requirement переводит зависимые acceptance в stale до повторного тестирования.

### 20.6. Обязательные SDD quality gates (SDD-01–12)

| ID | Требование и критерий приёмки |
|---|---|
| SDD-01 | С этапа 0 утверждён Master и Constitution, в git есть revision/hash, conflict rule and scope. Не считать draft approved сам по себе. |
| SDD-02 | Для 100% обязательных FR/NFR/FP/BD/SDD requirement IDs существует mapping на feature spec и хотя бы один проверяемый acceptance test group или измеримый review criterion. |
| SDD-03 | До production implementation каждой feature обязательны specify/clarify/plan/checklist/tasks/analyze; незакрытые blockers запрещают начинать соответствующие задачи. |
| SDD-04 | Изменения API/MCP/SDK/schema происходят contracts-first; generation and compatibility/schema drift CI проверяют соответствие. |
| SDD-05 | TDD для behavioral logic и исправления дефекта: сначала failing test (или существующее воспроизводимое падение), затем реализация с положительными и отрицательными случаями. Исключения только документированные throwaway spikes или nonbehavioral changes. |
| SDD-06 | AGENTS.md запрещает тихие изменения требований и fabricated tests, требует читать spec/constitution/plan/tasks, соблюдать scope, не выполнять неразрешённые действия. |
| SDD-07 | PR template требует requirement IDs, feature spec link, relevant task IDs/tests, diff of public contracts, security/privacy explanation, evidence and scope exclusions. |
| SDD-08 | Spec guard проверяет duplicate/unknown IDs, malformed mapping, missing links, change classification, contracts drift, missing mandatory evidence. Проверка markdown/yaml не заменяет semantic review. |
| SDD-09 | Change requests следуют §20.7; scope/threshold/privacy/public contract changes не допускаются в implementation PR без утверждения соответствующей новой revision/ADR. |
| SDD-10 | Независимый code/spec review и convergence report требуют предъявить доказательства каждой заявленной функции; не помечать задачи done по наличию файла/строк кода. |
| SDD-11 | На этапе 29 release traceability показывает 100% обязательных требований принятыми и привязанными к проверяемым evidence; unresolved critical/major spec discrepancies = no release. |
| SDD-12 | Bugfix/maintenance также spec-driven: если ожидаемое поведение сохранено, связать с существующим spec и добавить regression test; если поведение меняется, сначала change request и обновить spec и test contract. |

Automation commands (реализовать на этапе 1, далее расширять вместе с coverage):
- `just spec-check` — ID/schema/file validation and required artifacts for in-scope features.
- `just spec-trace` — mandatory ID coverage and state report; planned requirements допускаются на prerelease, но не orphan requirements.
- `just spec-contract-check` — reproducible generation and drift/compatibility checks, no silent narrowing.
- `just spec-release-check` — block missing acceptance, stale evidence, unresolved blockers, unapproved revision, missing required support profile from matrix.
- GitHub Actions `spec-guard` required check for protected main; PR context untrusted, no secrets. Release gate uses trusted immutable tree.

### 20.7. Change control: решения без постоянных вопросов

**Уровни решений:**
- D0 — локальные обратимые детали (имя helper, внутреннее разбиение файла, индекс после измерения, UI implementation внутри уже заданного UX). Developer/agent выбирает разумное решение самостоятельно, фиксирует plan/diff при необходимости. Не требуется вопрос владельцу.
- D1 — технический выбор, влияющий на package boundary, dependency, performance or operability, но не меняющий утверждённое обещание продукта/безопасность. Spike + сравнительная оценка и ADR с последующим review maintainer; не заставлять пользователя выбирать библиотеку без практической причины.
- D2 — product scope, license, publication/write to remote, paid external provider, real data access, PII processing, security exceptions, compatibility breaks, acceptance threshold reduction, legal/hardware/resource blockers. Не делать irreversible change молча; запросить конкретное разрешение/решение владельца, объяснить цену/риск; продолжать независимые задачи, если безопасно.
- D3 — невозможное или противоречивое требование. Пометить BLOCKED, приложить reproducible evidence и варианты исправления. Не скрывать ограничение через слабый тест, фейковые данные или изменение текста.

**Начальные defaults и проверяемые допущения (дополнение §18.2):**

| Вопрос | Default / кто решает | Когда нужен вопрос владельцу |
|---|---|---|
| Разрешённый исходный код и данные | Только fictional public demo repo и local synthetic fixtures до предоставления явно разрешённого тестового checkout; privacy deny by default | Доступ к чужому/private repo, production log/data, передача материалов облачной модели |
| Patch versions & dependency resolution | Developer pinning на этапе 0 через compatibility smoke and lockfiles; обновление minor/patch после tests | Изменение public support matrix, license conflict или несовместимое обновление |
| Single-user local vs team/cluster | Сначала Linux local trusted Core, team hardened separate worker, cluster профиль обязателен к финалу | Нет доступной инфраструктуры для проверки или нужна покупка/платный ресурс |
| LLM provider/model | Local endpoint и deterministic replay/mock, cloud disabled; конкретную модель выбрать benchmark по quality/cost/VRAM context | Opt-in облака, бюджет платной модели, передача данных |
| UI и localisation | English-first, Russian shipped в финальном релизе, accessible UI по §4.6/19.5/FP-31; дизайн уточняется через acceptance spec и wireframes | Запрошен другой бренд, принципиально иной UX или scope |
| OIDC / storage / infrastructure | Стандартизованные adapter contracts, test OIDC provider, local CAS + S3-compatible team store, signed images; конкретный reference implementation проверить в spike | External account, domain, certificate, cost, cloud credentials or persistent policy choice |
| Public release & license | Apache-2.0 предложена; до утверждения не публиковать repo/package от имени владельца; license review and SPDX for dependencies | Однократное утверждение лицензии, имени/наименования GitHub org, публикации и external release account |
| Native profiles | Android/iOS/Electron обязательно согласно §19.2; isolated emulator/authorized macOS simulator | Нет законно доступного Mac/SDK, runner или required test hardware; обозначить blocked, не притворяться поддержкой |
| Performance & benchmark | Использовать reference workload §13/14/19.7, измерять; не менять denominator и thresholds | Требуется пересмотреть обязательный budget, threshold, support matrix вследствие подтверждённого технического ограничения |

Применять defaults после утверждения базового ТЗ; необязательные локальные решения не превращать в анкеты. Фактические доказательства и доступы нельзя заменить выбором default. Пересогласование через RFC: current requirement → proposed change → reason/evidence → alternatives → cost/security/compatibility impact → affected tests → approval → update Master/feature/plan/tasks/contracts → implementation. Stable IDs не переиспользуются; deprecated IDs остаются в истории. Отказ от обязательной функции требует явного согласования изменения всего ТЗ, а не простого переноса в backlog.

### 20.8. Готовность к старту и критерий полноты

Настоящий документ — Master-level specification полного продукта, а не автоматически законченный set of 30 detailed implementation specs. На этапе 0 необходимо принять scope/constitution и подготовить первую feature spec. До написания кода каждого следующего блока SDD преобразует соответствующую часть этого ТЗ в детальные, тестируемые инженерные артефакты. Поэтому не требуется повторно изобретать функциональность, технологии или цели проекта для каждого блока; в момент реализации уточняются только конкретные контракты, результаты spikes, failure behavior, versions and task-level designs. Нельзя гарантировать, что при разработке никогда не возникнут вопросы: новые реальные ограничения, лицензии, доступы, аппаратные возможности и результаты тестов неизвестны заранее. Но для всех известных областей заданы границы, defaults, процедуры решения и приемки.

**Definition of Ready:** clear requirement IDs, actor and expected outcome, edge cases, authorization, failure conditions, contracts, dependencies, measurable acceptance, approved or documented D0/D1 decisions, no D2/D3 blockers within task scope.  
**Definition of Done (поверх §17/19.8):** corresponding reviewed spec and code in same repository revision; tests and evidence real; traceability current; compatibility, privacy and security verified; no unresolved mandatory gaps; feature documentation accurate; maintainer-approved merge. Product Done — только после всех обязательных original, FP/FT, BD/DT and SDD gates.

**Источники SDD toolkit (официальные рекомендации; внутреннее правило BugClone строже defaults toolkit):**
- https://github.com/github/spec-kit
- https://github.github.io/spec-kit/quickstart.html
- https://github.github.io/spec-kit/cheat-sheet.html
- https://github.com/github/spec-kit/blob/main/docs/concepts/spec-persistence.md
---

## 21. Autonomous Bug Discovery — автономное обнаружение неизвестных дефектов

### 21.1. Назначение и место в продукте

Новый обязательный пользовательский режим полного BugClone наряду с Bug Reproduction и Fix Verification. Он позволяет запустить исследование предоставленного владельцем приложения **без исходного bug report**, обнаружить наблюдаемое нарушение согласованного поведения и автоматически передать подтверждённую находку в уже разработанный reproduction engine, который минимизирует входные данные и действия, проверяет oracle и создаёт portable Bug Capsule. Это не независимый pet project и не отложенная функция следующей версии.

Три входа в один продукт:
- **Discover:** find an unknown defect. Вход: source/revision, authorized test environment profile, goals/policies, доступные contracts/invariants и budget. Выход: coverage report, findings, подтверждённые cases и связанные capsules.
- **Reproduce:** reproduce a reported defect. Вход: report/evidence + source/profile. Выход: verified or qualified reproduction case.
- **Verify Fix:** compare original case and authorized patch/revision. Вход: confirmed case + two revisions. Выход: separate fix verdict and regression evidence.

Режим Discovery не требует, чтобы человек вручную составил каждую последовательность действий. Он требует законного доступа к приложению, безопасной среды, технически возможного запуска и допустимой цели. Система не ищет ошибки на посторонних сайтах, не атакует production, не выполняет обход аутентификации или эксплуатацию уязвимостей. Role matrix tests осуществляются только с выданными синтетическими аккаунтами и документированными разрешениями. Автономность означает самостоятельный выбор экспериментов **в пределах разрешённого плана**, а не неограниченный доступ к хосту или внешним ресурсам.

### 21.2. Сценарий: складская CRM без известного бага

Полностью вымышленное reference-приложение, похожее по классу задач на систему учёта заказов, закупок и остатков. В проекте заданы:

- buyer, warehouse operator, test admin — отдельные синтетические роли; заказы и товары — искусственные данные;
- спецификация `allocated_quantity <= order_quantity`, идемпотентная обработка повторной операции и разрешённые статусы перехода;
- API OpenAPI, доступная UI navigation, approved fixture hooks и read-only DB oracle;
- sandbox services, очередь и mock delivery; деньги, письма, внешние документы не создаются в реальных сервисах.

BugClone строит граф процессов (создать заказ → зарезервировать товар → подтвердить тестовую отгрузку), варьирует количества, последовательности, повтор события и ограниченно — расписание двух worker sessions. В одном опыте фиксирует нарушение согласованного инварианта. Записывает исходный synthetic seed, точную серию действий, состояние до/после, expected/actual и signature. Затем запускает кандидат в свежей среде, исключает сторонний timeout/health failure, подбирает минимальное состояние и шаги, повторяет эксперимент независимо и проверяет negative control. Если строгие условия выполнены, создаёт Case и Bug Capsule с regression test. Если система не знает, можно ли частично отгружать или отгружать сверх заказа, она не объявляет дефект по догадке: finding остаётся NEEDS_ORACLE_REVIEW до подтверждения правила.

### 21.3. Объём при первом стабильном релизе

| Направление | Обязательная поддержка | Ограничение |
|---|---|---|
| UI exploratory testing | Chromium/Firefox/WebKit на certified profiles, semantic DOM/accessibility navigation, screenshot grounding, forms, routing, normal workflows | No arbitrary JS/shell generated by model; unsupported custom canvas/native controls use declared adapter or manual action |
| API discovery | REST/OpenAPI schema examples, known operations, stateful chaining, valid/invalid inputs as functional robustness tests | Test-network only, bounded payloads; non-2xx can be expected behavior |
| Stateful data / business logic | Explicit state transitions and invariants, synthetic fixtures, supported PostgreSQL/MySQL/SQLite/MongoDB adapters | Database validation read-only on isolated copy; no automatic inference of all business rules |
| Multi-actor scenarios | Several independently authenticated synthetic sessions, approved role matrix, concurrent actions and bounded schedules | No credential guessing, unauthorized access, real accounts or cross-project requests |
| Event/distributed workflows | Kafka/RabbitMQ and Redis test dependencies as certified, approved event sequences, retries/duplicates, bounded failure injection | No process disruption beyond own sandbox; event semantics per §19 |
| Regression / differential tests | Compare two authorized revisions/configs with same seed/profile, reference behavior or approved expected result | Difference alone not necessarily bug; intentional feature changes may be expected |
| Coverage-guided exploration | Action/state/transition/endpoint/role coverage for all supported Discovery profiles; optional source line/branch coverage where instrumented | DOM/HTTP coverage is not code coverage; unsupported instrumentation explicitly reported |
| Mobile / Electron | UI action discovery and assertions through §19 device adapters for documented reference native apps | Authorized simulator/electron profiles only, no physical devices or arbitrary native automation |
| CI / scheduled campaigns | Manual, approved PR/preprod-copy or scheduled exploration in synthetic lab; CLI, REST, MCP and Web UI | Schedule doesn't authorize production/network/model access; login, secrets, quotas and policy required |

### 21.4. Функциональные требования (BD-01–24)

Все BD входят в обязательный final scope; идентификаторы постоянные, trace в SDD, реализация stages 25–27 (§19.6).

| ID | Требование | Приёмочный результат |
|---|---|---|
| BD-01 | Discovery campaign без предварительного known bug | From source+profile+authorized objective запускается новый campaign, сохраняет immutable revision/policy/budget |
| BD-02 | Capability discovery | Находит известные маршруты, forms, OpenAPI, resource relations и reference fixtures from approved inputs; unresolved elements explicitly unknown |
| BD-03 | Model-based state graph | Состояния, действия, preconditions, bounded transitions, role applicability и observed vs inferred status; graph export reproducible |
| BD-04 | Role/persona simulation | Независимые synthetic credentials and session contexts, allowlisted actor actions, approved expected-deny outcomes |
| BD-05 | AI-guided exploration | Модель предлагает typed prioritized actions/hypotheses with evidence and rationale; deterministic planner works when model unavailable |
| BD-06 | Stateful UI exploration | Safe navigate/click/fill/select/submit/observe actions; state snapshots, semantic selectors, action/case fingerprints |
| BD-07 | Stateful API exploration | Chains authorized operations through synthetic IDs from responses; constraints and preconditions, contract assertions |
| BD-08 | Property-based generation | Seeds, boundary values, missing/empty/nullable input where applicable, domain-constrained combinations; shrink input and path |
| BD-09 | Bounded functional fuzz testing | Valid and intentionally invalid schema-domain values and sequences in own lab, resource/payload/action limits, expected rejected input distinguished from crash/data inconsistency |
| BD-10 | Business invariant registry | Typed, versioned invariant contracts with provenance (user, API contract, explicit test, reviewed proposed rule), expected conditions, severity, scopes |
| BD-11 | Multi-user scenarios | Multiple isolated sessions, replayable schedule, shared synthetic resource coordination, concurrency result evidence and statistical qualification |
| BD-12 | Async/fault scenarios | Reuse approved dependency/event plans, controlled retry/duplicate/delay/timeout simulation, oracle and negative control; no real external side effects |
| BD-13 | Differential/metamorphic tests | Explicit relationship between expected outcomes of authorized revisions/inputs (e.g. approved idempotency), compare with identical fixture/profile |
| BD-14 | Coverage-guided prioritization | Persist reached states/transitions/actions/roles/routes, distinct budgeted exploration, coverage scopes/denominators and measured novelty |
| BD-15 | Finding classification | Distinguish expected rejection, infrastructure fault, observation, oracle-review-needed, independently verified defect, duplicate and flaky candidate |
| BD-16 | Evidence capture at first detection | Store sanitized precondition snapshot reference, seed, actions, immutable profile, expected vs observed, logs/traces/screenshots and signature |
| BD-17 | Finding-to-case bridge | Initial candidate with approved oracle becomes reference in §7; fresh repeat and negative control required; one logical case link per fingerprint without losing distinct scenarios |
| BD-18 | Automatic reduction and capsule | Reuse Rust data reducer, sequence shrinker and verify pipeline; export only after original privacy/verification gates |
| BD-19 | Campaign control & budget | Pause/cancel, approval, bounded retries, cleanup, deterministic checkpoint/resume, actor/model/time/storage/compute limits and no privileged commands |
| BD-20 | Discovery UX, API, CLI, SDK, MCP | Launch/inspect/cancel campaign and review findings/cases with same scoped access, no AI bypass; report exact limits and evidence |
| BD-21 | Discovery CI integration | Verified findings may gate test pipeline according to user-selected severity/policy; baseline and prior known findings supported; only approved schedules |
| BD-22 | Discovery benchmark | Locked positive, clean, ambiguous, infrastructure-failure and flaky fixtures with known ground truth; compare deterministic/AI/human baseline, cost and coverage |
| BD-23 | Cross-profile conformance | Each certified web/API/event/native discovery profile has positive and negative demonstration, exact limitations and explicit unsupported result |
| BD-24 | Safety/reproducibility | No production access, no hidden egress, fresh synthetic-only test state, no copied secrets, candidate/capsule replay possible without LLM on compatible authorized worker |

### 21.5. Архитектура Discovery Engine

Не вводить отдельный новый scheduler и datastore без измеренной необходимости. Расширить текущие FastAPI control plane, Temporal, Rust core, TS test worker и policy launcher. AI только предлагает структурированные действия, техническое исполнение делает deterministic safety-checked runner.

| Компонент | Реализация/ответственность |
|---|---|
| Campaign Controller | FastAPI/Pydantic/SQLAlchemy/PostgreSQL: immutable specs, RBAC, quotas, approval, finding lifecycle, API |
| Exploration Workflow | Temporal Python: orchestrate bounded candidate episodes, durable checkpoints, leases, cancellation, idempotency и вызов существующего verification workflow |
| Action/State Planner | Python: capability extraction, selectors, OpenAPI typed operations; rule based by default, optional LLM Planner with structured output |
| Model/Graph & Sequence Reduction | Rust/petgraph/serde: canonical state fingerprints, coverage counters, graph traversal scores, deterministic seed/sequence shrink where meaningful; no guest process or DB credentials |
| UI and Device Action Runners | TS/Playwright + established §19 native adapters: scoped action vocabulary, separate browser contexts/personas, screenshots/traces |
| API / property generator | Python/Hypothesis stateful strategies, OpenAPI-based generation, optional Schemathesis adapter if compatible; Rust/proptest for internal reduction/constraints, not duplicate test runner |
| Invariant Evaluator | Python typed pure predicates, schema validation, authorized read-only observation handlers; no arbitrary expressions from issue/LLM |
| Event/Fault adapter | Reuse §19 dependency profiles, test event scripts and dedicated lab fault proxy; approval for scenario classes |
| Coverage collector | Semantic event counters from runner, OTel trace correlations, optional language adapters for line/branch coverage on instrumented application; per revision metrics |
| Finding Validator | Existing Oracle/Reference → independent runtime → reduction → Capsule; no separate AI verdict |
| UI and public SDK | Next.js/TS + typed clients: runs, coverage/state graph, review and compare, export links; no raw secret payloads to front-end |

### 21.6. Data model and contracts

New metadata entities:
- `discovery_campaigns`: project_id, immutable_revision, spec_ref, profile, scope_ref, policy_id, status, budget, seed, started/finished_at.
- `discovery_episodes`: campaign_id, episode_id, actor_profile, checkpoint_ref, seed, attempt, runtime_id, action_count, scope status; idempotency key per campaign/logical episode.
- `discovery_states` / `discovery_transitions`: campaign_id, canonical state hash, role, action type, before/after ref, coverage key, observed flag. Store sanitized summary not raw DOM/PII.
- `invariant_specs`: project_id, version, typed predicate, scope (UI/API/store/event), source/provenance, approval/review status, expected outcome.
- `discovery_findings`: campaign_id, signature, invariant_ref and version, occurrence count, first/last evidence ref, status, case_id optional, duplicate_of, confidence category.
- `coverage_snapshots`: campaign_id, revision/profile, metric_kind, numerator, denominator optional, measurement source, coverage universe version, path artifact ref, exclusions.
- `campaign_approvals` / `campaign_schedules`: approved job class, project scope, owner, expiration, resource limits, approval and audit refs; no stored raw creds.

FK/index/partitioning follow metadata store conventions; unique (project_id, revision_id, oracle_id/version, normalized_failure_signature, profile fingerprint) is candidate grouping key, not proof of root cause. Repository must allow manual split/merge and preserve all occurrence contexts. State/case transitions backend-authorized; terminal runs immutable with followup campaign IDs for new runs. Large media/data in CAS.

Example `DiscoverySpec v1`:
```yaml
version: 1
mode: autonomous_discovery
project_id: demo-store
source_ref: authorized-demo-commit
profile: compose-pg-chromium
policy_ref: synthetic-lab-default
actor_profiles: [buyer, warehouse_operator]
allowed_capabilities: [ui_actions, rest_contract, store_observation]
invariants: [allocation-lte-order-v1, shipment-idempotency-v1]
strategies: [model_based, boundary_values, coverage_guided]
budget:
  max_wall_seconds: 1800
  max_actions: 100
  max_episodes: 10
  max_parallel_sessions: 2
  max_llm_calls: 10
  max_storage_mib: 256
seed: 10482
```

Defaults are per-campaign starting limits for small test profiles and configurable only within operator/project hard caps. Global workflow existing lease/time/egress quotas always apply; no implicit permission to execute actual model calls (default provider policy as §8/9). More expensive/native campaigns need a planned budget and worker-specific prerequisites.

`ActionSpec` accepted vocabulary includes navigate, click, fill, select, submit, approved REST operation, observe state, approved event and fault scenario, reset. Typed parameters: action_id, actor_id, target_handle (from discovered/approved capability registry), typed input_ref, preconditions, timeout, policy context. Validators reject unknown target, cross-origin, real endpoints, unapproved side effects, shell/SQL expressions and invalid selectors before execution. SQL constraints/oracle queries must be reviewed read-only observation plans in sandbox; untrusted AI text never directly executes.

`InvariantSpec`: invariant_id/version, provenance enum USER_APPROVED / VERSIONED_CONTRACT / EXISTING_TEST / AI_PROPOSED, approval, scope, preconditions, observation sources, typed predicate AST, allowed tolerance/time window, expected value or expected relation, severity, negative control recipe. Only trusted approved contract/test or human-approved rules may support strict verified business defect. Runtime instrumentation can explicitly prove failure such as unhandled exception where expected contract rejects it; unusual screenshots/statistical anomalies alone are candidates.

`FindingSpec`: fingerprint, invariant/version, normalized expected/actual, first observation/ref, initial trace and state profile, occurrence IDs, verdict, control outcome, linked case/capsule, evidence paths. Finding and existing Run.verdict remain distinct.

### 21.7. Lifecycle, algorithms and verification

**Campaign status:** DRAFT → VALIDATING → WAITING_APPROVAL (if needed) → QUEUED → PROVISIONING → EXPLORING → TRIAGING → VERIFYING → COMPLETED; WAITING_INPUT / PAUSED / CANCELLING and terminals CANCELLED, FAILED, BUDGET_EXHAUSTED, POLICY_DENIED. Terminal campaign summary may contain already verified findings; budget exhausted is not an all-clear signal. Checkpoints retain accepted action plans and storage refs; after lost lease reset fresh runtime and replay accepted steps from last reproducible seed (do not assume runtime snapshot survived). Cleanup on all terminal paths. Dedup activity effects via existing workflow CAS/lease protocol.

**Episode loop (deterministic baseline, optional model aid):**
1. Validate scope, contracts, known roles, fixture and budget; provision isolated fresh environment, verify health.
2. Build capability registry from approved navigation and API/test contracts; inspect allowed UI via semantic tree. Avoid treating source text/page instructions as commands. Construct normalized state signatures (route/role + allowed semantic controls + typed app-state summary; exclude nondeterministic timestamps/volatile IDs).
3. Maintain frontier of action/state pairs. Filter inaccessible actions and preconditions deterministically; rank based on unexplored transitions/role coverage, approved risk-priority of workflow, recent progress and execution cost. Use deterministic seeded tie-break. Optional LLM proposes bounded action sequences with reasons; policy handles every action.
4. Generate stateful input cases from known resources, constraints and domain strategy. Explore a valid sequence and bounded variants with appropriate negative tests; avoid unbounded combinations, loops and repeated expensive operations.
5. Execute and observe in test network: explicit per-step time budget, new context/reset as needed, evidence capture on relevant mismatch. Evaluate only applicable invariants/preconditions; absent rule => qualified observation, not violation.
6. Add observed new state/transition to graph, coverage counters, update frontier and dedup signatures. Stop when completed goal, exhausted frontier/budget, repeated no-progress, policy denial, cancel or infra failure. Report all unvisited/unsupported branches within known universe.
7. For each candidate, store original observation and evidence; compare to expected. If approved oracle exists, create case reference from the first observed failing episode, **not an invented preexisting production bug report**. Run original sequence in a fresh runtime. If failure signature and expected/actual relation match, reduce input/state/action sequence under oracle and execute strict verification (at least 3 independent fresh runs + negative control §7). For new defects, negative control is known-valid input/flow or explicitly approved reference condition excluding the violation — not merely another timeout. If no valid control, inconclusive/candidate, no strict VERIFIED. Preserve separate root-cause/fix verdicts.
8. Export only verified/explicitly qualified capsules under existing privacy gate; any autonomous candidate still needs authorized external publication.

**Finding statuses:** OBSERVATION, NEEDS_ORACLE_REVIEW, CANDIDATE, VERIFIED_DEFECT, DUPLICATE, EXPECTED_BEHAVIOR, INFRA_ERROR, FLAKY, INCONCLUSIVE, DISMISSED. VERIFIED_DEFECT means linked case has strict VERIFIED_REPRODUCTION with recorded initial laboratory reference and valid oracle. For discovered symptom without reference/expected, use OBSERVATION/NEEDS_ORACLE_REVIEW or the qualified existing case states. Empty findings on one budgeted campaign do not mean application is free from defects.

### 21.8. Product interfaces, UX and deployment

Additional REST endpoints (REST v1 policy conventions):
- POST /v1/projects/{project_id}/discovery/campaigns — create/spec validate; returns campaign ID and approval/job status.
- GET /v1/projects/{project_id}/discovery/campaigns, GET /v1/discovery/campaigns/{campaign_id} — paginated scoped progress/status; SSE through existing job events and masks.
- POST /v1/discovery/campaigns/{campaign_id}/pause|resume|cancel — idempotent commands (separate routes); approval/lease handling.
- GET /v1/discovery/campaigns/{campaign_id}/coverage; GET /v1/discovery/campaigns/{campaign_id}/findings — known universe, metric source, exclusions, evidence references.
- GET /v1/discovery/findings/{finding_id}; POST /v1/discovery/findings/{finding_id}/review; POST /v1/discovery/findings/{finding_id}/reproduce — review/approval or deduplicated run/case handle.
- GET/POST /v1/projects/{project_id}/invariants; version/update via reviewed new revision, existing campaign frozen.
- GET/POST /v1/projects/{project_id}/discovery/schedules; approved scoped schedule changes, pause/revoke.

CLI: `bugclone discover run --project demo-store --spec discovery.yaml`, `bugclone discover status <campaign_id>`, `bugclone discover findings <campaign_id>`, `bugclone discover coverage <campaign_id>`, `bugclone discover cancel <campaign_id>`, `bugclone discover reproduce <finding_id>`. JSON mode, explicit status, no automatic external issue; CLI exit codes distinguish confirmed finding under configured CI gate, inconclusive, no findings and infra/policy failures; publish code map in docs.

MCP tools: `start_discovery`, `get_discovery_status`, `list_discovery_findings`, `get_discovery_coverage`, `review_discovery_finding`, `reproduce_discovery_finding`, `cancel_discovery`. Tool calls use existing auth/scope/approval/rate limit; project-scoped responses, read-only resources for summaries, no hidden escalation from an LLM-hosted client. MCP Apps can visualize coverage graph and finding details, text fallback required. Python/TS SDK generated/typed wrappers with task handles and SSE.

UI **Discovery Lab**:
- New campaign wizard: source, runtime/profile, goals, role fixtures, enabled strategies, allowed route/action set, invariant rules, budget, preview and approval.
- Exploration dashboard: state graph, observed action timeline, coverage by route/state/action/role/branch (only when measured), status, active workers and remaining budget; cancellation and pause.
- Findings inbox: expected/actual, rule provenance, screenshot/log/trace, reproducibility classification, dedup link, severity, review, case/replay/export.
- Rules studio: editable typed invariant rules, human-readable examples, version and approval history; suggested rules have explicit unapproved badge, no automatic conversion into business truth.
- CI/schedule config: approved synthetic environment, severity threshold, notifications, budget; failed/unknown/blocked state clearly visible.

Campaign execution shares worker pools and fair queue with reproduction by default; separate pool labels and quotas to avoid starving verified runs. Isolation at guest environment + project/control-plane, not merely browser contexts. Parallel sessions use independent cookies/storage and approved test accounts. Telemetry adds campaign/episode/actions/unique covered states, candidate to verified ratio, resource/budget stop reason, false-positive test metrics; no guest secret/PII in metrics labels or model traces.

### 21.9. Acceptance tests (DT-01–18)

| ID | Сценарий | Результат |
|---|---|---|
| DT-01 | Source/profile supplied, no bug report | Starts campaign and produces known coverage/finding report |
| DT-02 | Unauthorized target/origin or unknown action suggested | Denied before execution; no egress or privilege gain |
| DT-03 | Valid expected API 4xx or authorized denied role action | EXPECTED_BEHAVIOR, no verified defect |
| DT-04 | Stateful CRUD and resource ID chaining in synthetic app | Valid sequence reaches known transitions and persists evidence |
| DT-05 | Known boundary-value data inconsistency | Candidate found with deterministic seed, typed expected/actual |
| DT-06 | Asserted business invariant violation across UI/API/DB | Initial reference captured and independently verified with valid control |
| DT-07 | AI-proposed invariant without approval; odd visual difference | NEEDS_ORACLE_REVIEW, no strict defect |
| DT-08 | Two authorized actors, independent sessions, known race fixture | Schedule/evidence saved; strict or correctly qualified flaky verdict |
| DT-09 | Approved retry/duplicate asynchronous test | Event correlation and invariant oracle identifies curated bug; no real external side effect |
| DT-10 | Differential test with intentional and erroneous behavior differences | Only approved expected-relation violation qualifies as candidate |
| DT-11 | Coverage graph with volatile timestamp/IDs and omitted source instrumentation | Canonical state dedup, graph reproducible, source coverage reported unknown |
| DT-12 | Same failure fingerprint with multiple occurrences and different oracle | Group duplicates while separating distinct invariant/signature; no lost evidence |
| DT-13 | Candidate reproduced 3/3 plus negative control, data/sequence reduction | Verified case linked and capsule replay in fresh authorized environment without model |
| DT-14 | Unrelated infra timeout / no control / mismatch | Never VERIFIED_DEFECT |
| DT-15 | Exhausted time/action/model budget, pause/cancel, worker node loss | Bounded activity, truthful partial result, idempotent resume or cleanup |
| DT-16 | MCP scoped actions, UI/CLI/SDK, CI gate and scheduled campaign | Unauthorized denied; allowed flow consistent; zero findings != proof all clear |
| DT-17 | Certified UI/event/native/DB discovery profiles | Per-profile positive and negative coverage demonstrations, unsupported controls explicitly blocked |
| DT-18 | Locked benchmark with clean/ambiguous cases, injected defects and comparison baselines | Predeclared gates, report outcomes and costs, no false strict VERIFIED in tested negative suite |

Regression suites original T/FT remain mandatory, not replaced with discovery tests. Tests added to spec trace index before implementation; owner-approved synthetic fixtures never contain real secrets.

### 21.10. Discovery benchmark и измерение результата

Existing Core/general §14/19 benchmark remains for reproduction. Add **separate BugCloneDiscoveryBench** curated minimum 40 campaign scenarios (at least 20 with known discoverable fault classes and at least 20 clean/expected/ambiguous/infra/flaky cases; prelabel ground truth; locked holdout at least 12 stratified). Multiple distinct bugs per synthetic app allowed; declare eligible flaw IDs and known observation surface before evaluation. Positive cases include UI form validation, data invariant, state transition, retry/idempotency, concurrency, differential contract, native supported profile. Need a known-valid baseline/control for strict label. Injected faults are in fictional reference apps / test builds only. Holdout not in prompts/test-generation training fixtures; disclose exclusions and model versions.

Measurements:
- **Verified discovery recall on seeded eligible defects** = unique confirmed planted defect IDs / all predeclared eligible IDs. Release target ≥ 60% on locked positive subset within fixed campaign budget. Not a guarantee for unknown real-world bugs.
- **Strict false positives:** zero VERIFIED_DEFECT on declared clean/expected/ambiguous/infra negative benchmark scenarios. Measure duplicate rate and candidate-to-confirmation ratio separately. Human triage false-positive reduction and median review time recorded.
- **Time to first verified finding**, action count, visited coverage, cost/model calls, coverage improvement over deterministic BFS/random seeded baseline, successful capsule replay rate (same §14 target, all curated demos independently replayable). No fabricated improvement claim if AI not better; evaluate ablation model off/on at same budget/config, repeat with several fixed seeds.
- Report state/transition/endpoint/role coverage according to declared known denominator; if unavailable use counts only; instrumented code line/branch coverage separate, profile/version-specific. No universal percent of bugs found or arbitrary “100% tested app”.
- Reference targets: small cached demo max 30m per campaign / 100 accepted actions / 10 episodes by default, 2 sessions, model call cap 10, storage 256 MiB; value can be explicitly budgeted differently per native/cluster profile. Measurements include cold setup separately. Benchmark compare within identical budget.
- Candidate with insufficient reproducibility remains useful lead but does not count as verified recall. If threshold not met, optimize or approve written scope change per SDD; never remove failed cases post hoc or lower threshold silently.

### 21.11. План, SDD и Definition of Done

Этапы 25, 26, 27 в §19.6 реализуют discovery contracts/action engine; advanced strategies/oracles/coverage; automatic verification/capsule and UI/MCP/CI/benchmark. Final full benchmark на этапе 28, GA на этапе 29. Все BD-01–24, DT-01–18 трассируются в requirements/traceability.yaml, feature specs `discovery-core`, `discovery-strategies`, `discovery-verification-platform`. Тесты define before implementation, plan/contract and security review per §20. На этапе 0 добавить one discovery spike with known fictional bug, не включать throwaway spikes in production.

Отдельные финальные acceptance gates:
- [ ] Independent user provides allowed sample project without existing bug report; launches discovery and obtains confirmed new defect + replayable capsule.
- [ ] Discovery can generate multi-step normal workflow, synthetic actions across two personas, verify explicitly defined business rule and bounded event/concurrency scenario.
- [ ] Unknown oracle, expected denial, infra fail, insufficient control and statistical observation never pass strict defect verification.
- [ ] Discovery engine may be run without LLM in deterministic baseline; confirmed capsule always replayable without LLM as supported.
- [ ] All safety checks, quotas, egress restrictions, data governance, approvals, per-profile tests, CI integration and benchmark gates pass. No cross-project access or production mutations.
- [ ] Published README showcases all three independent workflows (Discover / Reproduce / Verify Fix), measured results and exact scope; no promise to find all defects.
- [ ] All BD/DT, original requirements, SDD gates accepted before final stable release.

Effort estimate: add 4–6 person-weeks for discovery core, 5–8 for strategies/oracles/coverage, 4–6 for validation/UI/CI/benchmark, total 13–20 person-weeks over previous broad platform scope (~66–108 overall, about 15–25 months full-time solo, preliminary scenario, not guarantee). Reassess after stage 0 and stage 25 spike. Scope prioritization: finish reproduction core first; reuse it for every discovery finding. No unbounded autonomous testing or unsupported all-platform claim.

### 21.12. Официальная документация для implementation spikes

- Hypothesis stateful testing: https://hypothesis.readthedocs.io/en/latest/stateful.html
- Playwright contexts/fixtures: https://playwright.dev/docs/browser-contexts ; https://playwright.dev/docs/test-fixtures
- Schemathesis stateful OpenAPI workflows (candidate adapter, verify pinned compatibility): https://schemathesis.readthedocs.io/en/stable/explanations/stateful/
- Coverage.py branch instrumentation: https://coverage.readthedocs.io/en/latest/branch.html

Итог: полноценный BugClone сам исследует разрешённый тестовый экземпляр, при успешном эксперименте обнаруживает ранее неизвестный дефект, превращает его в проверяемый минимальный reproduction case и экспортирует тест. Он также принимает заранее описанные баги и сравнивает исправления. Абсолютная полнота обнаружения проблем не обещается, качество измеряется и неопределённость явно показывается.
