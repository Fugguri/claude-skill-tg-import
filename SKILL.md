---
name: tg-import
description: Импорт Telegram чатов (DM/группы/каналы) в docs/<slug>/upd_YYYY-MM-DD/_log.md с транскрибацией голоса (Gemini + faster-whisper). Поддержка project-config .tg-import.json и SQLite-зеркала. Также умеет ОТПРАВЛЯТЬ/edit/delete через send_msg.py (dry-run по умолчанию). Триггер для запросов "собери сообщения из tg чата X", "импортируй tg чат", "/tg-import", "отправь в tg".
trigger: /tg-import
---

# /tg-import — импорт Telegram в проект

Сессия и креды лежат в `~/.claude/skills/tg-import/` — скилл работает из любой папки.

## ⚠️ Уровни действий (подтверждение перед работой от имени пользователя)

Скилл использует **личную Telegram-сессию пользователя** — отправка идёт от его имени.
Классификация (агент обязан соблюдать):

- 🟢 **AUTO (молча)** — read-only, ничего не уходит от имени юзера:
  импорт/чтение чатов, `--list`, чтение диалогов и сообщений (get_messages).
- 🟡 **CONFIRM (предупредить строкой и выполнить)** — отправка от имени юзера:
  `send_msg.py --send` (отправка/reply/album), `--edit`. Перед запуском написать
  «сейчас отправлю … в …», затем выполнить.
- 🔴 **ASK (явное согласие)** — деструктивное/чувствительное:
  `--delete`, действия с **@BotFather** (аватар/имя/токены/настройки бота),
  массовая рассылка, отправка в новый/незнакомый чат. Спросить прямо и дождаться «да».

Без `--send` (dry-run) — всегда 🟢. Чтение логов/контейнеров (не сессия) — всегда 🟢.

## Когда использовать

- "собери сообщения из чата X"
- "импортируй tg чат в текущий проект"
- "/tg-import"

## Быстрый старт в проекте

```bash
cd ~/Документы/CURRENT/MyProject
python ~/.claude/skills/tg-import/import_chat.py --init   # создать .tg-import.json
# отредактировать chats: либо name (часть имени), либо id
python ~/.claude/skills/tg-import/import_chat.py          # запуск (читает .tg-import.json)
```

## Project config — `.tg-import.json`

Кладётся в корень проекта (ищется вверх от cwd):

```json
{
  "out": "./docs",
  "files_dir": "{slug}/files",
  "db": ".tg-import.db",
  "from": "2026-05-01",
  "to": null,
  "chats": [
    {"name": "часть имени чата", "alias": "Хороший_Слаг"},
    {"id": 840788890, "alias": "СекретОС"}
  ]
}
```

- `out` — корень для логов (`<out>/<alias_или_имя_чата>/upd_*/_log.md`)
- `files_dir` — куда складывать медиа (поддерживает `{slug}`, `{out}`). По умолчанию `<out>/<slug>/files`. Можно централизовать: `"~/tg-archive/files/{slug}"`. ⚠ Относительный путь резолвится ОТ `out`, а не от cwd — не начинай его с имени `out`-папки (напр. при `out: "./docs"` пиши `"{slug}/files"`, а не `"./docs/{slug}/files"`, иначе получишь `docs/docs/...`). Скрипт предупредит при таком нестинге.
- `db` — SQLite зеркало сообщений (опционально). Таблица `messages(chat_id, msg_id, date_local, author, text, kind, media_path, transcript, edit_date)`
- `chats[].name` — поиск по подстроке имени диалога (не нужен id)
- `chats[].id` — peer_id если знаешь
- `chats[].alias` — переопределяет slug папки

## Find chat без id

```bash
python ~/.claude/skills/tg-import/import_chat.py --list                # все диалоги
python ~/.claude/skills/tg-import/import_chat.py --list секрет         # фильтр по подстроке
```

## Find topic id (форум-группы)

Для forum-групп нужен `topic_id` (id корневого сообщения темы) — его отдаёт `--topics`:

```bash
python ~/.claude/skills/tg-import/import_chat.py "Mind" --topics                       # все топики чата
python ~/.claude/skills/tg-import/import_chat.py "Mind" --topics --topic-filter ассист  # фильтр по названию
python ~/.claude/skills/tg-import/import_chat.py --id 3759202592 --topics               # по id чата
```

Вывод: `TOPIC_ID  TITLE`. Полученный id передаётся в `--topic` при импорте
или кладётся в `.tg-import.json` как `chats[].topic` / `topic_id`.

## CLI режимы

```bash
# project mode (по .tg-import.json)
python ~/.claude/skills/tg-import/import_chat.py
python ~/.claude/skills/tg-import/import_chat.py --project
python ~/.claude/skills/tg-import/import_chat.py --config /path/to/.tg-import.json

# ad-hoc по имени
python ~/.claude/skills/tg-import/import_chat.py "часть имени" --out ./docs

# ad-hoc по id
python ~/.claude/skills/tg-import/import_chat.py --id 840788890 --out ./docs --db ./mirror.db

# только один форум-топик (id берётся из --topics)
python ~/.claude/skills/tg-import/import_chat.py "Mind" --topic 1043 --out ./docs

# диапазон дат (везде)
... --from 2026-05-01 --to 2026-05-19
```

## Хранилище

**Файлы.** По умолчанию `<out>/<slug>/files/`. Через `files_dir` можно вынести в один центральный архив:
```json
"files_dir": "~/tg-archive/{slug}"
```
Ссылки в `_log.md` всегда относительные (вычисляются от каждого `_log.md`).

**SQLite.** Опциональное зеркало. Полезно для:
- поиска по сообщениям (`SELECT ... WHERE text LIKE '%...%'`)
- автоматизации (Hermes/Obsidian indexer может тянуть отсюда)
- edited-detection (поле `edit_date`)

MD-логи остаются source of truth для дедупа — DB только дополняет.

## Маскировка секретов (авто)

При импорте текст сообщений и транскрипты прогоняются через `redact_secrets()`:
похожие на API-ключи токены (OpenAI `sk-`/`sk-proj-`/`sk-ant-`, GitHub `ghp_`/`github_pat_`,
AWS `AKIA…`, Google `AIza…`, Slack `xox…`) заменяются на `[REDACTED-SECRET]` — и в `_log.md`,
и в SQLite. Это чтобы случайно скинутый в чат ключ не попал в `docs/` и не блокировал
`git push` (GitHub push-protection). Обычный текст, @ник, телефоны не трогаются.

Креды внутри URL вида `scheme://user:pass@host:port` (`http`/`https`/`socks5`/`socks5h`/`socks4`/`proxy`)
маскируются как `scheme://[REDACTED-CREDS]@host:port` — пара логин:пароль вырезается, схема и
`host:port` остаются для контекста (типичный кейс — прокся кидается в чат). Добавлено 2026-06-30
после того как креды прокси попали в `docs/` открытым текстом.
Причина: 2026-06-09 чужой OpenAI-ключ из чата заблокировал push, чистили историю filter-repo
(см. `~/.claude/BUGS.md` → tg-import-leaked-key-blocks-push).

## Зависимости

```bash
pip install -r ~/.claude/skills/tg-import/requirements.txt
```

`faster-whisper` — fallback при недоступности Gemini API. Если не нужен — удали строку из requirements.

## Сессия

`~/.claude/skills/tg-import/tg.session` — Telethon-сессия. Если её нет — Telethon при первом запуске запросит номер и код. Можно скопировать рабочую сессию:
```bash
cp /path/to/working.session ~/.claude/skills/tg-import/tg.session
```

⚠ Если та же сессия параллельно используется другим процессом (например Hermes-бот) — возможен SQLite lock. Сделай копию.

## Отправка сообщений — `send_msg.py`

Отдельный скрипт, использует ту же сессию. **Dry-run по умолчанию**, реальное действие через `--send`.

```bash
# превью отправки в топик чата Mind
python ~/.claude/skills/tg-import/send_msg.py "Mind" --topic 112 --text "привет"

# реально отправить
python ~/.claude/skills/tg-import/send_msg.py "Mind" --topic 112 --text "привет" --send

# через alias из .tg-import.json проекта
python ~/.claude/skills/tg-import/send_msg.py --chat-alias docs --topic 112 --text-file ./draft.md --send

# из stdin
cat msg.md | python ~/.claude/skills/tg-import/send_msg.py "Mind" --topic 112 --text - --send

# reply на конкретный msg
python ~/.claude/skills/tg-import/send_msg.py "Mind" --reply-to 3201 --text "ответ" --send

# с файлом
python ~/.claude/skills/tg-import/send_msg.py "Mind" --topic 112 --file ./pic.png --text "подпись" --send

# edit (только свои сообщения)
python ~/.claude/skills/tg-import/send_msg.py "Mind" --edit 3300 --text "новый текст" --send

# delete (только свои, можно несколько --delete)
python ~/.claude/skills/tg-import/send_msg.py "Mind" --delete 3300 --delete 3301 --send
```

Опции:
- `chat` / `--id ID` / `--chat-alias ALIAS` — выбор чата (alias берётся из `.tg-import.json`)
- `--text TEXT` / `--text-file PATH` / `--text -` (stdin)
- `--file PATH` (можно несколько раз для альбома)
- `--topic ID` — отправка в forum-топик
- `--reply-to MSG_ID` — ответ на конкретное сообщение (перебивает `--topic`)
- `--edit MSG_ID` / `--delete MSG_ID` — операции над своими сообщениями
- `--send` — выполнить (без него dry-run/превью)

## Живой клик-тест бота — `drive_bot.py`

Гоняет Telegram-бота программно (та же сессия): шлёт текст, **жмёт инлайн-кнопки**,
читает ответы, проверяет документы. Для проверки своих ботов вживую (см. скилл `ship-cycle`).

```bash
# план (dry-run, ничего не шлёт)
python ~/.claude/skills/tg-import/drive_bot.py @mybot --send "/newhaus" --click "Боров" --click "Скрыть"

# реальный прогон
python ~/.claude/skills/tg-import/drive_bot.py @mybot \
  --send "/newhaus" --send "Боровая 3" --click "Боров" --expect "ЗданиеГАР" \
  --expect-doc --click "Скрыть" --expect "отменено" --go
```

Шаги (порядок сохраняется): `--send TEXT`, `--click ПОДСТРОКА`, `--expect TEXT`,
`--expect-doc`, `--sleep N`. Флаги: `--go` (выполнить; без него — план),
`--allow-danger` (разрешить необратимые кнопки), `--pause N`, `--session PATH`.

⚠ Безопасность: необратимые кнопки (списать/удалить/charge/оплат…) не жмёт без `--allow-danger`.
Отправка идёт от имени юзера (🟡) — предупредить перед `--go`.

## Что НЕ делает

- Не подхватывает edited-сообщения автоматом в MD (DB фиксирует `edit_date`)
- Не транскрибирует видео-кружки (только voice notes)
- Не real-time (только pull по запросу)
- `send_msg.py`: не редактирует и не удаляет чужие сообщения (Telegram API не даст)
