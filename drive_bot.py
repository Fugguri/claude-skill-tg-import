"""drive_bot.py — живой клик-тест Telegram-бота через сессию tg-import.

Гоняет бота программно: шлёт текстовые шаги, ЖМЁТ инлайн-кнопки (message.click),
читает ответы и печатает каждый экран (текст + кнопки). Та же config.json и
tg.session, что у import_chat.py / send_msg.py.

Безопасность:
- По умолчанию — DRY: печатает план шагов и НЕ выполняет. Реальный прогон — флаг --go.
- Необратимые кнопки (списать/удалить/charge/delete/оплат…) НЕ жмёт без --allow-danger.
- На любой кнопке, которую не нашли по шаблону, — стоп с ошибкой.

Порядок шагов сохраняется (как в командной строке).

Примеры:
  # план (ничего не делает)
  python drive_bot.py @sobraniedoma_bot --send "/newhaus" --send "Боровая 3" --click "Боров" --click "Скрыть"

  # реальный прогон
  python drive_bot.py @sobraniedoma_bot --send "/newhaus" --send "Боровая 3" \
      --click "Боров" --expect-doc --click "Скрыть" --go

Шаги:
  --send TEXT        отправить текст
  --click PATTERN    нажать инлайн-кнопку, чей текст содержит PATTERN (без регистра)
  --expect TEXT      проверить, что последний ответ бота содержит TEXT
  --expect-doc       проверить, что последнее сообщение бота — документ (печатает имя)
  --sleep N          подождать N секунд

Флаги:
  --go               выполнить (без него — только план)
  --allow-danger     разрешить клик по необратимым кнопкам
  --pause N          пауза после каждого действия, сек (по умолчанию 4)
  --session PATH     путь к .session (по умолчанию из config.json)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
from pathlib import Path

from telethon import TelegramClient

SKILL_DIR = Path(__file__).resolve().parent
CONFIG = json.loads((SKILL_DIR / "config.json").read_text(encoding="utf-8"))

# Подстроки необратимых/чувствительных действий — клик только с --allow-danger.
DANGER = re.compile(r"(спис|удал|delete|charge|оплат|remove|снять|подтвердить опл)", re.I)


class _StepAction(argparse.Action):
    """Складывает разные --send/--click/… в один упорядоченный список steps."""
    def __call__(self, parser, ns, values, option_string=None):
        ns.steps = getattr(ns, "steps", None) or []
        ns.steps.append((self.dest, values))


def _buttons(m):
    return [[b.text for b in row] for row in (m.buttons or [])]


def _find_button(messages, pattern: str):
    """Ищет кнопку по подстроке среди последних сообщений → (msg, row, col, text)."""
    pat = pattern.lower()
    for m in messages:
        for r, row in enumerate(m.buttons or []):
            for c, b in enumerate(row):
                if pat in (b.text or "").lower():
                    return m, r, c, b.text
    return None


def _env_proxy():
    """HTTP-прокси для Telethon из env (HTTPS_PROXY/HTTP_PROXY). None если не задан.
    Нужно в сетях, где Telegram DC напрямую заблокирован. Требует PySocks."""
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


async def _run(args) -> int:
    src = os.path.expanduser(args.session or CONFIG["session_path"])
    if not src.endswith(".session"):
        src += ".session"
    tmp = "/tmp/tg_drive_bot.session"
    shutil.copy(src, tmp)
    client = TelegramClient(tmp[:-8], CONFIG["api_id"], CONFIG["api_hash"], proxy=_env_proxy())
    await client.connect()
    if not await client.is_user_authorized():
        print("СЕССИЯ НЕ АВТОРИЗОВАНА", file=sys.stderr)
        return 2
    raw = args.bot
    entity = await client.get_entity(int(raw) if raw.lstrip("-").isdigit() else raw)
    print(f"бот: {getattr(entity, 'username', None)} (id={entity.id})\n")

    failures = 0
    for kind, val in args.steps:
        if kind == "sleep":
            await asyncio.sleep(float(val)); continue

        if kind == "send":
            print(f"→ send: {val!r}")
            await client.send_message(entity, val)

        elif kind == "click":
            recent = await client.get_messages(entity, limit=4)
            hit = _find_button(recent, val)
            if not hit:
                print(f"  ✗ кнопка ~{val!r} не найдена. Экран: "
                      f"{_buttons(recent[0]) if recent else []}", file=sys.stderr)
                failures += 1
                break
            m, r, c, text = hit
            if DANGER.search(text) and not args.allow_danger:
                print(f"  ⛔ кнопка {text!r} помечена как необратимая — пропуск "
                      f"(нужен --allow-danger). Стоп.", file=sys.stderr)
                failures += 1
                break
            print(f"→ click: {text!r}")
            await m.click(r, c)

        elif kind == "expect":
            last = (await client.get_messages(entity, limit=1))[0]
            ok = val.lower() in (last.text or "").lower()
            print(f"  {'✓' if ok else '✗'} expect {val!r}")
            failures += 0 if ok else 1
            continue

        elif kind == "expect_doc":
            last = (await client.get_messages(entity, limit=1))[0]
            ok = bool(last.document)
            name = last.file.name if (ok and last.file) else None
            print(f"  {'✓' if ok else '✗'} expect-doc{f' → {name}' if name else ''}")
            failures += 0 if ok else 1
            continue

        await asyncio.sleep(args.pause)
        last = (await client.get_messages(entity, limit=1))[0]
        text = (last.text or "")[:300].replace("\n", " | ")
        print(f"  бот: {text}")
        btns = _buttons(last)
        if btns:
            print(f"  кнопки: {btns}")
        print()

    await client.disconnect()
    if failures:
        print(f"РЕЗУЛЬТАТ: {failures} проверк(и) не прошли", file=sys.stderr)
    else:
        print("РЕЗУЛЬТАТ: OK")
    return 1 if failures else 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Живой клик-тест бота через tg-import сессию")
    ap.add_argument("bot", help="@username или id бота")
    ap.add_argument("--send", action=_StepAction, help="отправить текст")
    ap.add_argument("--click", action=_StepAction, help="нажать кнопку по подстроке")
    ap.add_argument("--expect", action=_StepAction, help="проверить подстроку в ответе")
    ap.add_argument("--expect-doc", dest="expect_doc", nargs=0, action=_StepAction,
                    help="проверить, что пришёл документ")
    ap.add_argument("--sleep", action=_StepAction, help="подождать N сек")
    ap.add_argument("--go", action="store_true", help="выполнить (иначе только план)")
    ap.add_argument("--allow-danger", action="store_true", help="разрешить необратимые кнопки")
    ap.add_argument("--pause", type=float, default=4.0, help="пауза после действия, сек")
    ap.add_argument("--session", help="путь к .session")
    args = ap.parse_args()
    steps = getattr(args, "steps", None) or []
    if not steps:
        ap.error("нет шагов (--send/--click/…)")

    if not args.go:
        print("ПЛАН (dry-run, ничего не отправляю; добавь --go для прогона):")
        for kind, val in steps:
            tag = {"send": "send", "click": "click", "expect": "expect",
                   "expect_doc": "expect-doc", "sleep": "sleep"}[kind]
            danger = " ⛔НЕОБРАТИМО" if (kind == "click" and DANGER.search(str(val))
                                        and not args.allow_danger) else ""
            print(f"  {tag}: {val if val is not None else ''}{danger}")
        sys.exit(0)

    args.steps = steps
    sys.exit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
