# tg-import

**Импорт Telegram-чатов в Markdown с транскрибацией голосовых, отправка сообщений и клик-тесты ботов — из командной строки.**

Изначально это [Claude Code](https://claude.com/claude-code) skill, но скрипты самодостаточны и работают как обычные CLI-утилиты на Python. Использует вашу личную Telegram-сессию (Telethon), поэтому видит всё, что видите вы: личные чаты, группы, каналы, форум-топики.

> ⚠️ **Работает от вашего имени.** Скрипт логинится под вашим аккаунтом. Импорт и чтение безопасны (read-only), но отправка/редактирование/удаление идут от вас лично. См. раздел [Безопасность](#безопасность).

---

## Что умеет

| Скрипт | Назначение |
|---|---|
| `import_chat.py` | Скачивает историю чата в `docs/<чат>/upd_<дата>/_log.md`. Голосовые транскрибирует через Gemini (fallback — локальный faster-whisper). Опционально зеркалит в SQLite. |
| `send_msg.py` | Отправляет / редактирует / удаляет сообщения. **Dry-run по умолчанию** — реальное действие только с `--send`. Поддержка альбомов, reply, форум-топиков. |
| `drive_bot.py` | Программно гоняет вашего Telegram-бота: шлёт команды, **жмёт инлайн-кнопки**, проверяет ответы и документы. Для живого тестирования ботов. |

Ключевые фишки:
- 🎙 **Транскрибация голосовых** — Gemini или локальный Whisper, если Gemini недоступен.
- 🔒 **Авто-маскировка секретов** — токены, похожие на API-ключи (OpenAI, GitHub, AWS, Google, Slack) и логин:пароль в URL заменяются на `[REDACTED-SECRET]` ещё до записи в файлы. Случайно скинутый в чат ключ не утечёт в ваш репозиторий и не заблокирует `git push`.
- 📁 **Инкрементальный импорт** — дедуп по Markdown-логам, повторный запуск дописывает только новое.
- 🧵 **Форум-топики** — импорт и отправка в конкретную тему супергруппы.

---

## Установка

```bash
git clone https://github.com/Fugguri/claude-skill-tg-import.git
cd claude-skill-tg-import
pip install -r requirements.txt
```

`faster-whisper` нужен только как оффлайн-fallback транскрибации. Не нужен — удалите строку из `requirements.txt`.

### 1. Получите Telegram API-ключи

1. Зайдите на **https://my.telegram.org** → *API development tools*.
2. Создайте приложение — получите **`api_id`** (число) и **`api_hash`** (строка).

### 2. (Опционально) Ключ Gemini для транскрибации

Получите на **https://aistudio.google.com/apikey**. Без него голосовые расшифрует локальный Whisper.

### 3. Создайте `config.json`

Скопируйте пример и впишите свои значения:

```bash
cp config.example.json config.json
```

```json
{
  "api_id": 1234567,
  "api_hash": "ваш_api_hash",
  "gemini_api_key": "ваш_gemini_ключ_или_пусто",
  "session_path": "~/tg-import/tg.session",
  "default_tz_offset_hours": 3,
  "transcribe_model": "gemini-2.0-flash"
}
```

> 🔒 `config.json` и файл сессии `*.session` уже в `.gitignore` — они никогда не попадут в git.

### 4. Первый запуск — авторизация

При первом запуске Telethon попросит номер телефона и код из Telegram, затем создаст файл сессии. Дальше вход не потребуется.

```bash
python import_chat.py --list      # покажет список ваших диалогов = проверка входа
```

---

## Использование

### Импорт чата

```bash
# найти чат по части имени и скачать в ./docs
python import_chat.py "Название чата" --out ./docs

# по id чата, с зеркалом в SQLite
python import_chat.py --id 840788890 --out ./docs --db ./mirror.db

# только диапазон дат
python import_chat.py "Название" --from 2026-05-01 --to 2026-05-19

# форум-топик: сначала узнать topic_id, потом импортировать одну тему
python import_chat.py "Моя группа" --topics
python import_chat.py "Моя группа" --topic 1043 --out ./docs
```

### Проектный режим (`.tg-import.json`)

Чтобы не передавать аргументы каждый раз, положите в корень проекта `.tg-import.json`:

```bash
python import_chat.py --init      # создаст шаблон
python import_chat.py             # запуск по конфигу (ищется вверх от текущей папки)
```

```json
{
  "out": "./docs",
  "files_dir": "{slug}/files",
  "db": ".tg-import.db",
  "from": "2026-05-01",
  "to": null,
  "chats": [
    {"name": "часть имени чата", "alias": "Понятный_Слаг"},
    {"id": 840788890, "alias": "Другой_Чат"}
  ]
}
```

### Отправка сообщений

```bash
# превью (dry-run — ничего не уходит)
python send_msg.py "Название чата" --text "привет"

# реально отправить
python send_msg.py "Название чата" --text "привет" --send

# reply, файл, редактирование, удаление своих сообщений
python send_msg.py "Чат" --reply-to 3201 --text "ответ" --send
python send_msg.py "Чат" --file ./pic.png --text "подпись" --send
python send_msg.py "Чат" --edit 3300 --text "новый текст" --send
python send_msg.py "Чат" --delete 3300 --send
```

### Клик-тест бота

```bash
# план (dry-run)
python drive_bot.py @mybot --send "/start" --click "Кнопка" --expect "готово"

# реальный прогон
python drive_bot.py @mybot --send "/start" --click "Кнопка" --expect "готово" --go
```

Необратимые кнопки (списать/удалить/оплатить…) не нажимаются без `--allow-danger`.

---

## Безопасность

- **Файл сессии `*.session` = полный доступ к вашему аккаунту.** Не коммитьте, не пересылайте, не публикуйте. Он в `.gitignore`.
- **`config.json`** содержит `api_hash` и ключ Gemini — тоже в `.gitignore`.
- Отправка/edit/delete идут **от вашего имени** — `send_msg.py` и `drive_bot.py` по умолчанию работают в dry-run, реальное действие требует `--send` / `--go`.
- Авто-маскировка секретов защищает от случайной утечки чужих ключей из переписки в ваши файлы, но не отключает вашу ответственность за то, что вы отправляете.

---

## Требования

- Python 3.10+
- [Telethon](https://docs.telethon.dev/) ≥ 1.36
- [google-genai](https://pypi.org/project/google-genai/) ≥ 0.3 — для транскрибации через Gemini
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) ≥ 1.0 — оффлайн-fallback (опционально)

Прокси подхватывается из `HTTPS_PROXY` / `HTTP_PROXY`.

---

## Лицензия

[MIT](LICENSE)
