"""
Импорт Telegram чата (DM, group, channel) в docs/<slug>/upd_YYYY-MM-DD/_log.md.

Формат лога идентичен Hermes (msg:id, ## HH:MM — @user (Name), ---).

Использование:
    python import_chat.py "имя чата"
    python import_chat.py "имя чата" --out /path/to/docs --from 2026-01-01 --to 2026-05-13
    python import_chat.py --list                     # перечислить диалоги
    python import_chat.py --id 840788890             # импорт по id чата

Транскрибация голосовых: Gemini Files API + faster-whisper fallback.
Поддержка edited: если msg.edit_date свежее, заменяем секцию.
Фильтр: сервисные сообщения, /команды.
"""
import argparse
import asyncio
import json
import logging
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telethon import TelegramClient
from telethon.tl.functions.messages import GetForumTopicsRequest
from telethon.tl.types import (
    User, Chat, Channel,
    MessageService, MessageMediaDocument,
    DocumentAttributeAudio, DocumentAttributeVideo, DocumentAttributeFilename,
)

SKILL_DIR = Path(__file__).resolve().parent
CONFIG = json.loads((SKILL_DIR / "config.json").read_text(encoding="utf-8"))

API_ID = CONFIG["api_id"]
API_HASH = CONFIG["api_hash"]
GEMINI_API_KEY = CONFIG["gemini_api_key"]
SESSION = Path(os.path.expanduser(CONFIG["session_path"]))
LOCAL_TZ = timezone(timedelta(hours=CONFIG.get("default_tz_offset_hours", 3)))
TRANSCRIBE_MODEL = CONFIG.get("transcribe_model", "gemini-2.5-flash")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("tg-import")

# ── транскрибация ─────────────────────────────────────────────────────────────

_LOCAL_MODEL = None


def transcribe(audio_path: Path, model_name: str = TRANSCRIBE_MODEL) -> str:
    try:
        import google.genai as genai
        from google.genai import types

        client = genai.Client(api_key=GEMINI_API_KEY)
        uploaded = client.files.upload(file=str(audio_path))
        response = client.models.generate_content(
            model=model_name,
            contents=[
                types.Part.from_uri(file_uri=uploaded.uri, mime_type="audio/ogg"),
                "Транскрибируй это голосовое сообщение дословно на русском. "
                "Верни только текст без пояснений.",
            ],
        )
        try:
            client.files.delete(name=uploaded.name)
        except Exception:
            pass
        text = response.text.strip() if response.text else ""
        return text or "(тишина)"
    except Exception as e:
        log.warning("Gemini transcribe fail %s: %s — пробую faster-whisper", audio_path.name, e)
        local = _transcribe_local(audio_path)
        if local:
            return local
        msg = str(e).split('.')[0][:120]
        return f"(транскрипция недоступна: {msg})"


def _transcribe_local(audio_path: Path) -> str | None:
    global _LOCAL_MODEL
    try:
        from faster_whisper import WhisperModel
        if _LOCAL_MODEL is None:
            _LOCAL_MODEL = WhisperModel("small", device="cpu", compute_type="int8")
            log.info("Loaded faster-whisper small/cpu/int8")
        segments, _ = _LOCAL_MODEL.transcribe(str(audio_path), language="ru")
        text = " ".join(s.text.strip() for s in segments).strip()
        return text or None
    except Exception as e:
        log.warning("Local whisper fail: %s", e)
        return None


# ── утилиты ───────────────────────────────────────────────────────────────────

# Маскировка секретов в импортируемых сообщениях, чтобы случайно скинутый
# в чат API-ключ не попал в docs/ и не заблокировал git push (push-protection).
_SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),        # Anthropic
    re.compile(r"sk-proj-[A-Za-z0-9_-]{20,}"),       # OpenAI project
    re.compile(r"sk-[A-Za-z0-9]{20,}"),              # OpenAI / generic
    re.compile(r"(?:ghp|gho|ghs|ghr)_[A-Za-z0-9]{20,}"),  # GitHub token
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),     # GitHub fine-grained PAT
    re.compile(r"AKIA[0-9A-Z]{16}"),                 # AWS access key id
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),            # Google API key
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),     # Slack token
]

# Креды внутри URL вида scheme://user:pass@host:port — маскируем только user:pass,
# оставляя scheme и host:port для контекста (типичный кейс — проксю кидают в чат).
_URL_CRED_PATTERN = re.compile(
    r"((?:https?|socks5h?|socks4a?|proxy)://)[^\s:/@]+:[^\s:/@]+@",
    re.IGNORECASE,
)


def redact_secrets(text: str | None) -> str | None:
    """Заменить похожие на секреты токены на [REDACTED-SECRET]. None/'' — без изменений."""
    if not text:
        return text
    for pat in _SECRET_PATTERNS:
        text = pat.sub("[REDACTED-SECRET]", text)
    text = _URL_CRED_PATTERN.sub(r"\1[REDACTED-CREDS]@", text)
    return text


def slugify(name: str) -> str:
    s = re.sub(r"\s+", "_", name.strip())
    return re.sub(r"[^\w\-]+", "", s, flags=re.UNICODE)


def has_voice(msg) -> bool:
    if not isinstance(msg.media, MessageMediaDocument):
        return False
    return any(
        isinstance(a, DocumentAttributeAudio) and a.voice
        for a in msg.media.document.attributes
    )


def has_video(msg) -> bool:
    if not isinstance(msg.media, MessageMediaDocument):
        return False
    return any(isinstance(a, DocumentAttributeVideo) for a in msg.media.document.attributes)


def is_round_video(msg) -> bool:
    if not isinstance(msg.media, MessageMediaDocument):
        return False
    for a in msg.media.document.attributes:
        if isinstance(a, DocumentAttributeVideo) and getattr(a, "round_message", False):
            return True
    return False


def doc_filename(msg) -> str:
    fname = next(
        (getattr(a, "file_name", None) for a in msg.document.attributes
         if isinstance(a, DocumentAttributeFilename)),
        None,
    )
    if fname:
        return fname
    mime = getattr(msg.document, "mime_type", "") or ""
    ext_map = {
        "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
        "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
        "application/pdf": ".pdf", "audio/mpeg": ".mp3", "audio/ogg": ".ogg",
    }
    return f"doc_{msg.id}{ext_map.get(mime, '')}"


def format_author(sender) -> str:
    if isinstance(sender, User):
        parts = [p for p in [sender.first_name, sender.last_name] if p]
        display = " ".join(parts) or "Unknown"
        return f"@{sender.username} ({display})" if sender.username else display
    if isinstance(sender, (Chat, Channel)):
        return getattr(sender, "title", "Unknown chat")
    return "Unknown"


def is_skippable(msg, include_bots: bool = False) -> bool:
    if isinstance(msg, MessageService):
        return True
    if not msg.message and not msg.media:
        return True
    if msg.message and msg.message.startswith("/"):
        return True
    sender = msg.sender
    if not include_bots and isinstance(sender, User) and sender.bot:
        return True
    return False


# ── хранилище ────────────────────────────────────────────────────────────────

@dataclass
class Storage:
    log_root: Path        # docs/<slug>/   (где лежат upd_*)
    files_dir: Path       # куда качать медиа
    db_path: Path | None  # SQLite зеркало, опционально

    def rel_link(self, file_path: Path, log_file: Path) -> str:
        return os.path.relpath(file_path, start=log_file.parent)


def db_init(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS messages (
        chat_id     INTEGER NOT NULL,
        msg_id      INTEGER NOT NULL,
        date_utc    TEXT NOT NULL,
        date_local  TEXT NOT NULL,
        author      TEXT,
        text        TEXT,
        kind        TEXT,           -- text|photo|voice|video|video_note|document
        media_path  TEXT,
        transcript  TEXT,
        edit_date   TEXT,
        chat_name   TEXT,
        reply_to    INTEGER,         -- msg_id сообщения, на которое это ответ (reply)
        PRIMARY KEY (chat_id, msg_id)
    );
    CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date_local);
    CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id);
    """)
    # Миграция старых БД, созданных без колонки reply_to.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
    if "reply_to" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN reply_to INTEGER")
    conn.commit()
    return conn


def db_upsert(conn, row: dict):
    conn.execute("""
        INSERT INTO messages (chat_id, msg_id, date_utc, date_local, author, text,
                              kind, media_path, transcript, edit_date, chat_name, reply_to)
        VALUES (:chat_id, :msg_id, :date_utc, :date_local, :author, :text,
                :kind, :media_path, :transcript, :edit_date, :chat_name, :reply_to)
        ON CONFLICT(chat_id, msg_id) DO UPDATE SET
            text=excluded.text,
            transcript=COALESCE(excluded.transcript, messages.transcript),
            edit_date=excluded.edit_date,
            media_path=COALESCE(excluded.media_path, messages.media_path),
            reply_to=excluded.reply_to
    """, row)


# ── секция лога ───────────────────────────────────────────────────────────────

def _preview(msg, n: int = 60) -> str:
    """Короткое превью сообщения (для строки reply-связи)."""
    t = redact_secrets((msg.message or "").strip().replace("\n", " "))
    if t:
        return (t[: n - 1] + "…") if len(t) > n else t
    if msg.photo:
        return "[фото]"
    if has_voice(msg):
        return "[голосовое]"
    if msg.document:
        return "[документ]"
    return "[без текста]"


def _reply_id(msg) -> int | None:
    """msg_id сообщения, на которое это ответ. Корень форум-топика не считаем."""
    rt = getattr(msg, "reply_to", None)
    if rt is None or not getattr(rt, "reply_to_msg_id", None):
        return None
    if getattr(rt, "forum_topic", False):
        return None
    return rt.reply_to_msg_id


async def build_section(msg, client, storage: Storage, log_file: Path,
                        chat_id: int, chat_name: str, db_conn=None,
                        id_preview: dict | None = None) -> str:
    msg_dt = msg.date.astimezone(LOCAL_TZ).replace(tzinfo=None)
    time_label = msg_dt.strftime("%H:%M")
    author = format_author(msg.sender)
    text = redact_secrets(msg.message or "")
    files_dir = storage.files_dir

    # reply-связь: Никита часто отвечает реплаями (👆 = «на сообщение выше»).
    reply_id = _reply_id(msg)
    reply_line = ""
    if reply_id:
        prev = (id_preview or {}).get(reply_id)
        reply_line = (f"↩ в ответ на msg:{reply_id} — «{prev}»\n\n"
                      if prev else f"↩ в ответ на msg:{reply_id}\n\n")

    kind = "text"
    media_path: Path | None = None
    transcript_text: str | None = None

    voice_line = ""
    if has_voice(msg):
        kind = "voice"
        files_dir.mkdir(parents=True, exist_ok=True)
        audio_path = files_dir / f"voice_{msg.id}.ogg"
        try:
            if not audio_path.exists():
                await client.download_media(msg, file=str(audio_path))
        except Exception as e:
            voice_line = f"\n🎤 (ошибка скачивания: {e})"
        else:
            media_path = audio_path
            link = f"[🔊 {audio_path.name}]({storage.rel_link(audio_path, log_file)})"
            transcript_text = redact_secrets(transcribe(audio_path))
            voice_line = f"\n🎤 {transcript_text}\n{link}"
            log.info("    🎤 транскрибировано: %d символов", len(transcript_text))

    media_line = ""
    if msg.photo:
        kind = "photo"
        files_dir.mkdir(parents=True, exist_ok=True)
        img = files_dir / f"photo_{msg.id}.jpg"
        try:
            if not img.exists():
                await client.download_media(msg, file=str(img))
            media_path = img
            media_line = f"\n![фото]({storage.rel_link(img, log_file)})"
        except Exception as e:
            media_line = f"\n📷 (ошибка: {e})"
    elif msg.document and not has_voice(msg):
        if is_round_video(msg):
            fname = f"video_note_{msg.id}.mp4"
            emoji = "⭕"
            kind = "video_note"
        elif has_video(msg):
            fname = f"video_{msg.id}.mp4"
            emoji = "🎥"
            kind = "video"
        else:
            fname = doc_filename(msg)
            emoji = "📎"
            kind = "document"
        files_dir.mkdir(parents=True, exist_ok=True)
        path = files_dir / fname
        try:
            if not path.exists():
                await client.download_media(msg, file=str(path))
            media_path = path
            media_line = f"\n{emoji} [{fname}]({storage.rel_link(path, log_file)})"
        except Exception as e:
            media_line = f"\n{emoji} (ошибка: {e})"

    if db_conn is not None:
        db_upsert(db_conn, {
            "chat_id": chat_id,
            "msg_id": msg.id,
            "date_utc": msg.date.astimezone(timezone.utc).isoformat(),
            "date_local": msg_dt.isoformat(),
            "author": author,
            "text": text or None,
            "kind": kind,
            "media_path": str(media_path) if media_path else None,
            "transcript": transcript_text,
            "edit_date": msg.edit_date.isoformat() if msg.edit_date else None,
            "chat_name": chat_name,
            "reply_to": reply_id,
        })

    return (
        f"<!-- msg:{msg.id} -->\n"
        f"## {time_label} — {author}\n\n"
        f"{reply_line}"
        f"{text or '(без текста)'}"
        f"{voice_line}"
        f"{media_line}"
        f"\n\n---\n\n"
    )


def already_exported(log_path: Path) -> set[int]:
    if not log_path.exists():
        return set()
    ids = set()
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("<!-- msg:"):
            try:
                ids.add(int(line.removeprefix("<!-- msg:").removesuffix(" -->").strip()))
            except ValueError:
                pass
    return ids


# ── импорт ────────────────────────────────────────────────────────────────────

async def find_entity(client, query: str):
    ql = query.lower()
    async for d in client.iter_dialogs():
        if ql in d.name.lower():
            return d.entity, d.name
    return None, None


def _warn_nested_out(tpl: str, out_root: Path, field: str) -> None:
    """Ловит частый косяк конфига: относительный шаблон, начинающийся с имени
    самой out-папки (например out=./docs и files_dir=./docs/...), склеивается в
    out_root/docs/... → двойной docs/docs. Предупреждаем и подсказываем фикс.
    (см. BUGS.md → double-docs-nesting-в-конфиге, 2026-07-08)."""
    cleaned = tpl.lstrip("./").lstrip("/")
    if Path(os.path.expanduser(tpl)).is_absolute() or "{out}" in tpl:
        return
    first = Path(cleaned).parts[0] if cleaned else ""
    if first and first == out_root.name:
        suggested = "/".join(Path(cleaned).parts[1:]) or "."
        log.warning(
            "%s=%r начинается с имени out-папки %r → путь ляжет в %s/%s/... (двойной нестинг). "
            "Задай относительно out без ведущего %r, например %r, либо абсолютный путь / {out}-шаблон.",
            field, tpl, out_root.name, out_root.name, first, out_root.name, suggested)


def resolve_storage(out_root: Path, slug: str,
                    files_dir_tpl: str | None, db_path_tpl: str | None) -> Storage:
    log_root = out_root / slug
    if files_dir_tpl:
        _warn_nested_out(files_dir_tpl, out_root, "files_dir")
        files_dir = Path(os.path.expanduser(files_dir_tpl.format(slug=slug, out=str(out_root))))
        if not files_dir.is_absolute():
            files_dir = (out_root / files_dir).resolve()
    else:
        files_dir = log_root / "files"
    db_path = None
    if db_path_tpl:
        _warn_nested_out(db_path_tpl, out_root, "db")
        db = Path(os.path.expanduser(db_path_tpl.format(slug=slug, out=str(out_root))))
        if not db.is_absolute():
            db = (out_root / db).resolve()
        db_path = db
    return Storage(log_root=log_root, files_dir=files_dir, db_path=db_path)


async def import_one(client, entity, name: str, out_root: Path, date_from, date_to,
                     files_dir_tpl: str | None = None, db_path_tpl: str | None = None,
                     include_bots: bool = False, topic_id: int | None = None,
                     rebuild: bool = False):
    slug = slugify(name)
    storage = resolve_storage(out_root, slug, files_dir_tpl, db_path_tpl)
    chat_id = entity.id

    iter_kwargs = {"reverse": True}
    if topic_id:
        iter_kwargs["reply_to"] = int(topic_id)

    groups: dict[str, list] = {}
    async for msg in client.iter_messages(entity, **iter_kwargs):
        if not msg.date or is_skippable(msg, include_bots):
            continue
        local = msg.date.astimezone(LOCAL_TZ)
        if date_from and local.date() < date_from:
            continue
        if date_to and local.date() > date_to:
            continue
        day = local.strftime("%Y-%m-%d")
        groups.setdefault(day, []).append(msg)

    if not groups:
        return 0

    # Карта id→превью для строк reply-связи (родитель ищется среди загруженных).
    id_preview = {m.id: _preview(m) for msgs in groups.values() for m in msgs}

    storage.log_root.mkdir(parents=True, exist_ok=True)
    db_conn = db_init(storage.db_path) if storage.db_path else None
    total = 0
    try:
        for day, msgs in sorted(groups.items()):
            upd_dir = storage.log_root / f"upd_{day}"
            upd_dir.mkdir(parents=True, exist_ok=True)
            log_path = upd_dir / "_log.md"
            if rebuild:
                # Пересборка: перезаписываем _log.md с нуля (медиа на диске не трогаем).
                new_msgs = sorted(msgs, key=lambda m: m.id)
                log_path.write_text(
                    f"# Замечания — {day}\n\n**Проект**: {name}\n\n---\n\n",
                    encoding="utf-8",
                )
            else:
                existing = already_exported(log_path)
                new_msgs = [m for m in msgs if m.id not in existing]
                if not new_msgs:
                    continue
                if not log_path.exists():
                    log_path.write_text(
                        f"# Замечания — {day}\n\n**Проект**: {name}\n\n---\n\n",
                        encoding="utf-8",
                    )
            with log_path.open("a", encoding="utf-8") as fh:
                for m in new_msgs:
                    fh.write(await build_section(m, client, storage, log_path,
                                                  chat_id, name, db_conn, id_preview))
            if db_conn:
                db_conn.commit()
            log.info("  %s — %s %d", day, "пересобрано" if rebuild else "добавлено", len(new_msgs))
            total += len(new_msgs)
    finally:
        if db_conn:
            db_conn.close()
    return total


async def list_topics(client, entity, name: str, filter_q: str | None = None):
    """Вывести форум-топики чата: id (для --topic) и название."""
    if not isinstance(entity, Channel) or not getattr(entity, "forum", False):
        log.error("'%s' — не форум-группа (нет топиков)", name)
        return
    fq = filter_q.lower() if filter_q else None
    print(f"# Топики '{name}' (id={entity.id})")
    print(f"{'TOPIC_ID':>10}  TITLE")
    offset_date = offset_id = offset_topic = 0
    seen = set()
    while True:
        res = await client(GetForumTopicsRequest(
            peer=entity, offset_date=offset_date, offset_id=offset_id,
            offset_topic=offset_topic, limit=100,
        ))
        topics = [t for t in res.topics if getattr(t, "title", None) is not None]
        if not topics:
            break
        new = False
        for t in topics:
            if t.id in seen:
                continue
            seen.add(t.id)
            new = True
            if fq and fq not in t.title.lower():
                continue
            print(f"{t.id:>10}  {t.title}")
        if not new or len(topics) < 100:
            break
        last = topics[-1]
        offset_topic = last.id
        offset_id = last.top_message
        # offset_date берём из последнего сообщения топика, если доступно
        msgs = {m.id: m for m in res.messages}
        lm = msgs.get(last.top_message)
        offset_date = lm.date if lm else offset_date


async def list_dialogs(client, filter_q: str | None = None, limit=200):
    fq = filter_q.lower() if filter_q else None
    print(f"{'ID':>14}  {'TYPE':<8}  NAME")
    async for d in client.iter_dialogs(limit=limit):
        if fq and fq not in d.name.lower():
            continue
        ent = d.entity
        t = "user" if isinstance(ent, User) else ("chnl" if isinstance(ent, Channel) else "grp")
        print(f"{ent.id:>14}  {t:<8}  {d.name}")


def _env_proxy():
    """HTTP-прокси для Telethon из env (HTTPS_PROXY/HTTP_PROXY). None если не задан.

    Нужно в сетях, где Telegram DC напрямую заблокирован, но есть системный
    HTTP(S)-прокси. Telethon сам env не читает. Требует PySocks.
    """
    import os
    from urllib.parse import urlparse
    url = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") \
        or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    if not url:
        return None
    try:
        import socks
    except ImportError:
        log.warning("Прокси в env есть, но PySocks не установлен — иду напрямую")
        return None
    p = urlparse(url)
    if not p.hostname or not p.port:
        return None
    return (socks.HTTP, p.hostname, p.port, True, p.username, p.password)


async def run(args):
    date_from = datetime.fromisoformat(args.date_from).date() if args.date_from else None
    date_to = datetime.fromisoformat(args.date_to).date() if args.date_to else None

    out_root = Path(args.out).expanduser().resolve() if args.out else Path.cwd() / "docs"

    client = TelegramClient(str(SESSION.with_suffix("")), API_ID, API_HASH, proxy=_env_proxy())
    await client.start()
    try:
        if args.list:
            await list_dialogs(client, args.chat)
            return
        if args.topics:
            if args.chat_id:
                entity = await client.get_entity(int(args.chat_id))
                name = getattr(entity, "title", str(args.chat_id))
            else:
                entity, name = await find_entity(client, args.chat)
            if not entity:
                log.error("Чат не найден: %s", args.chat or args.chat_id)
                sys.exit(1)
            await list_topics(client, entity, name, args.topic_filter)
            return
        if args.chat_id:
            target_id = int(args.chat_id)
            entity, name = None, None
            async for d in client.iter_dialogs():
                if d.entity.id == target_id:
                    entity, name = d.entity, d.name
                    break
            if not entity:
                try:
                    entity = await client.get_entity(target_id)
                    name = format_author(entity) if isinstance(entity, User) else getattr(entity, "title", str(target_id))
                except Exception as e:
                    log.error("Не нашёл диалог id=%s: %s", target_id, e)
                    sys.exit(1)
        else:
            entity, name = await find_entity(client, args.chat)
            if not entity:
                log.error("Чат не найден: %s", args.chat)
                sys.exit(1)
        log.info("Импорт '%s' (id=%s%s) → %s", name, entity.id,
                 f", topic={args.topic_id}" if args.topic_id else "", out_root)
        n = await import_one(client, entity, name, out_root, date_from, date_to,
                              args.files_dir, args.db, args.include_bots, args.topic_id,
                              rebuild=args.rebuild)
        log.info("Готово. %s: %d", "Пересобрано" if args.rebuild else "Новых сообщений", n)
    finally:
        await client.disconnect()


PROJECT_CONFIG_NAMES = (".tg-import.json", "tg-import.json")


def find_project_config(start: Path) -> Path | None:
    cur = start.resolve()
    for parent in (cur, *cur.parents):
        for n in PROJECT_CONFIG_NAMES:
            p = parent / n
            if p.exists():
                return p
    return None


async def run_project(args, cfg_path: Path):
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    base = cfg_path.parent
    out_root = Path(os.path.expanduser(cfg.get("out", "./docs")))
    if not out_root.is_absolute():
        out_root = (base / out_root).resolve()
    date_from = datetime.fromisoformat(cfg["from"]).date() if cfg.get("from") else None
    date_to = datetime.fromisoformat(cfg["to"]).date() if cfg.get("to") else None
    if args.date_from:
        date_from = datetime.fromisoformat(args.date_from).date()
    if args.date_to:
        date_to = datetime.fromisoformat(args.date_to).date()

    chats = cfg.get("chats") or []
    if not chats:
        log.error("В %s нет 'chats'", cfg_path)
        sys.exit(1)

    client = TelegramClient(str(SESSION.with_suffix("")), API_ID, API_HASH, proxy=_env_proxy())
    await client.start()
    grand = 0
    try:
        log.info("Project config: %s → %s (%d чатов)", cfg_path, out_root, len(chats))
        for ch in chats:
            entity, name = None, None
            if "id" in ch:
                target_id = int(ch["id"])
                async for d in client.iter_dialogs():
                    if d.entity.id == target_id:
                        entity, name = d.entity, d.name
                        break
                if not entity:
                    try:
                        entity = await client.get_entity(target_id)
                        name = format_author(entity) if isinstance(entity, User) else getattr(entity, "title", str(target_id))
                    except Exception as e:
                        log.error("  id=%s не найден: %s", target_id, e)
                        continue
            elif "name" in ch:
                entity, name = await find_entity(client, ch["name"])
                if not entity:
                    log.error("  '%s' не найден", ch["name"])
                    continue
            else:
                log.error("  пропущена запись без id/name: %s", ch)
                continue
            override_name = ch.get("slug") or ch.get("alias")
            display = override_name or name
            files_tpl = ch.get("files_dir") or cfg.get("files_dir")
            db_tpl = ch.get("db") or cfg.get("db")
            include_bots = ch.get("include_bots", cfg.get("include_bots", False))
            topic_id = ch.get("topic_id") or ch.get("topic")
            log.info("→ %s (id=%s%s)", display, entity.id,
                     f", topic={topic_id}" if topic_id else "")
            try:
                n = await import_one(client, entity, display, out_root, date_from, date_to,
                                      files_tpl, db_tpl, include_bots, topic_id,
                                      rebuild=args.rebuild)
                grand += n
            except Exception as e:
                log.error("  ошибка: %s", e)
        log.info("Готово. Всего новых сообщений: %d", grand)
    finally:
        await client.disconnect()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("chat", nargs="?", help="часть имени чата")
    ap.add_argument("--id", dest="chat_id", help="id чата (peer)")
    ap.add_argument("--list", action="store_true", help="список диалогов")
    ap.add_argument("--topics", action="store_true",
                    help="список форум-топиков чата (id для --topic + название)")
    ap.add_argument("--topic-filter", dest="topic_filter",
                    help="фильтр топиков по подстроке названия (с --topics)")
    ap.add_argument("--out", help="корень для docs/ (default: ./docs)")
    ap.add_argument("--from", dest="date_from", help="YYYY-MM-DD")
    ap.add_argument("--to", dest="date_to", help="YYYY-MM-DD")
    ap.add_argument("--files-dir", dest="files_dir",
                    help="куда складывать файлы (поддерживает {slug}); default: <out>/<slug>/files")
    ap.add_argument("--db", help="путь к SQLite-зеркалу сообщений (опционально)")
    ap.add_argument("--topic", dest="topic_id", type=int,
                    help="topic_id (для forum-групп: фильтр по теме)")
    ap.add_argument("--include-bots", action="store_true",
                    help="не фильтровать сообщения от ботов")
    ap.add_argument("--project", action="store_true",
                    help="искать .tg-import.json в cwd и работать по нему")
    ap.add_argument("--config", help="явный путь к .tg-import.json")
    ap.add_argument("--init", action="store_true",
                    help="создать шаблон .tg-import.json в cwd")
    ap.add_argument("--rebuild", action="store_true",
                    help="пересобрать _log.md с нуля (медиа на диске не перекачивает)")
    args = ap.parse_args()

    if args.init:
        target = Path.cwd() / ".tg-import.json"
        if target.exists():
            print(f"уже существует: {target}")
            sys.exit(1)
        target.write_text(json.dumps({
            "out": "./docs",
            "files_dir": "{slug}/files",
            "db": ".tg-import.db",
            "from": None,
            "to": None,
            "chats": [
                {"name": "часть имени чата", "alias": "ChatAlias"}
            ]
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"создан: {target}")
        return

    cfg_path = None
    if args.config:
        cfg_path = Path(args.config).expanduser().resolve()
    elif args.project or (not args.chat and not args.chat_id and not args.list
                          and not args.topics):
        cfg_path = find_project_config(Path.cwd())

    if cfg_path:
        asyncio.run(run_project(args, cfg_path))
        return

    if not args.list and not args.chat and not args.chat_id:
        ap.error("укажи chat name | --id ID | --list | --topics | --project | --config PATH")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
