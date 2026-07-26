"""Отправка/редактирование/удаление сообщений в Telegram через сессию tg-import.

Использует ту же config.json и tg.session что и import_chat.py.

Безопасность: dry-run по умолчанию. Реальное действие требует --send.

Примеры:
  # отправить в топик чата Mind (поиск по имени)
  send_msg.py "Mind" --topic 112 --text "Привет" --send

  # из файла
  send_msg.py "Mind" --topic 112 --text-file ./draft.md --send

  # из stdin
  echo "хай" | send_msg.py "Mind" --topic 112 --text - --send

  # reply на конкретный msg_id
  send_msg.py --id 3759202592 --reply-to 3201 --text "ответ" --send

  # с файлом/картинкой
  send_msg.py "Mind" --topic 112 --text "смотри" --file ./pic.png --send

  # edit своего сообщения
  send_msg.py "Mind" --edit 3300 --text "новый текст" --send

  # удалить своё (можно несколько)
  send_msg.py "Mind" --delete 3300 --delete 3301 --send

  # через alias из .tg-import.json в проекте
  send_msg.py --chat-alias docs --topic 112 --text "..." --send
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from telethon import TelegramClient


def _env_proxy():
    """HTTP-прокси для Telethon из env (HTTPS_PROXY/HTTP_PROXY). None если не задан."""
    from urllib.parse import urlparse
    url = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") \
        or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    if not url:
        return None
    try:
        import socks
    except ImportError:
        return None
    p = urlparse(url)
    if not p.hostname or not p.port:
        return None
    return (socks.HTTP, p.hostname, p.port, True, p.username, p.password)

SKILL_DIR = Path(__file__).resolve().parent
CONFIG = json.loads((SKILL_DIR / "config.json").read_text(encoding="utf-8"))

API_ID = CONFIG["api_id"]
API_HASH = CONFIG["api_hash"]
SESSION = Path(os.path.expanduser(CONFIG["session_path"]))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("tg-send")


async def find_entity(client, query: str):
    ql = query.lower()
    async for d in client.iter_dialogs():
        if ql in d.name.lower():
            return d.entity, d.name
    return None, None


def find_project_config(start: Path) -> Path | None:
    cur = start.resolve()
    for _ in range(8):
        candidate = cur / ".tg-import.json"
        if candidate.exists():
            return candidate
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def read_text(args) -> str | None:
    if args.text is None and args.text_file is None:
        return None
    if args.text == "-":
        return sys.stdin.read().rstrip("\n")
    if args.text_file:
        return Path(args.text_file).read_text(encoding="utf-8").rstrip("\n")
    return args.text


def resolve_chat_from_alias(alias: str) -> tuple[str | None, int | None]:
    """Найти чат в .tg-import.json по alias. Возвращает (name, id)."""
    cfg_path = find_project_config(Path.cwd())
    if not cfg_path:
        return None, None
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    for ch in cfg.get("chats", []):
        if ch.get("alias") == alias or ch.get("slug") == alias:
            return ch.get("name"), ch.get("id")
    return None, None


def preview(text: str | None, action: str, target_desc: str,
            files: list[str], reply_to: int | None, topic: int | None,
            edit_id: int | None, delete_ids: list[int]) -> None:
    print("=" * 60)
    print(f"DRY-RUN: {action}")
    print(f"Куда:    {target_desc}")
    if topic:
        print(f"Топик:   {topic}")
    if reply_to:
        print(f"Reply:   msg_id={reply_to}")
    if edit_id:
        print(f"Edit:    msg_id={edit_id}")
    if delete_ids:
        print(f"Delete:  msg_ids={delete_ids}")
    if files:
        print(f"Файлы:   {files}")
    if text is not None:
        print("-" * 60)
        print(text)
    print("=" * 60)
    print("Это превью. Для реальной отправки добавь --send.")


async def run(args):
    text = read_text(args)
    files = args.file or []
    delete_ids = args.delete or []

    actions = sum([bool(text or files), bool(args.edit), bool(delete_ids)])
    if actions == 0:
        log.error("Нечего делать: укажи --text/--text-file/--file или --edit или --delete")
        return 2
    if actions > 1 and not (args.edit and text):
        log.error("Смешано несколько операций. Используй send ИЛИ edit ИЛИ delete за один вызов.")
        return 2

    # резолв chat
    chat_name = args.chat
    chat_id = args.chat_id
    if args.chat_alias:
        n, i = resolve_chat_from_alias(args.chat_alias)
        chat_name = chat_name or n
        chat_id = chat_id or i
        if not chat_name and not chat_id:
            log.error(f"alias '{args.chat_alias}' не найден в .tg-import.json")
            return 2
    if not chat_name and not chat_id:
        log.error("Не задан чат: --chat / --id / --chat-alias")
        return 2

    client = TelegramClient(str(SESSION.with_suffix("")), API_ID, API_HASH, proxy=_env_proxy())
    await client.connect()
    if not await client.is_user_authorized():
        log.error("Сессия не авторизована: %s", SESSION)
        await client.disconnect()
        return 1

    try:
        entity = None
        target_desc = ""
        if chat_id:
            try:
                entity = await client.get_entity(int(chat_id))
            except Exception:
                # fallback iter_dialogs (для group id без -100 префикса)
                async for d in client.iter_dialogs():
                    if d.entity.id == int(chat_id):
                        entity = d.entity
                        break
            if not entity:
                log.error(f"chat id={chat_id} не найден")
                return 1
            target_desc = f"id={chat_id} ({getattr(entity, 'title', '?')})"
        else:
            entity, name = await find_entity(client, chat_name)
            if not entity:
                log.error(f"chat '{chat_name}' не найден")
                return 1
            target_desc = f"{name} (id={entity.id})"

        if args.delete:
            if not args.send:
                preview(None, "DELETE", target_desc, [], None, None, None, delete_ids)
                return 0
            await client.delete_messages(entity, delete_ids)
            log.info(f"✅ Удалено: msg_ids={delete_ids}")
            return 0

        if args.edit:
            if not args.send:
                preview(text, "EDIT", target_desc, [], None, None, args.edit, [])
                return 0
            await client.edit_message(entity, args.edit, text)
            log.info(f"✅ Отредактировано msg_id={args.edit}")
            return 0

        # SEND
        if not args.send:
            preview(text, "SEND", target_desc, files,
                    args.reply_to, args.topic, None, [])
            return 0

        send_kwargs = {}
        if args.reply_to:
            send_kwargs["reply_to"] = int(args.reply_to)
        elif args.topic:
            send_kwargs["reply_to"] = int(args.topic)

        if files:
            sent = await client.send_file(
                entity, files if len(files) > 1 else files[0],
                caption=text or "", **send_kwargs,
            )
        else:
            sent = await client.send_message(entity, text, **send_kwargs)

        sent_ids = [m.id for m in sent] if isinstance(sent, list) else [sent.id]
        log.info(f"✅ Отправлено: msg_ids={sent_ids}")
        return 0
    finally:
        await client.disconnect()


def main():
    ap = argparse.ArgumentParser(description="Отправка в Telegram через tg-import сессию")
    ap.add_argument("chat", nargs="?", help="часть имени чата (или используй --id / --chat-alias)")
    ap.add_argument("--id", dest="chat_id", help="id чата")
    ap.add_argument("--chat-alias", help="alias из .tg-import.json в проекте")

    ap.add_argument("--text", help="текст (или '-' для stdin)")
    ap.add_argument("--text-file", help="прочитать текст из файла")
    ap.add_argument("--file", action="append", help="файл/медиа (можно несколько раз)")

    ap.add_argument("--topic", type=int, help="topic_id (forum-группа)")
    ap.add_argument("--reply-to", type=int, help="msg_id для ответа (перебивает --topic)")

    ap.add_argument("--edit", type=int, help="msg_id для редактирования (своё сообщение)")
    ap.add_argument("--delete", type=int, action="append", help="msg_id для удаления (можно несколько раз)")

    ap.add_argument("--send", action="store_true",
                    help="ВЫПОЛНИТЬ действие. По умолчанию dry-run (превью).")

    args = ap.parse_args()
    rc = asyncio.run(run(args))
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
