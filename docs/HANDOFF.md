# Handoff — threads-tg-bot

Бот статистики для Telegram-чата «петербуржский трэдс». Считает сообщения по
участникам, даёт команды статистики, зовёт всех/неактивных (`алл`, `сбор`),
импортирует историю из экспорта Telegram.

Обновлено: 2026-12-08.

---

## 1. Стек

- Python 3.11+, aiogram 3.34, PostgreSQL (asyncpg + SQLAlchemy 2.0 async ORM).
- APScheduler — фоновые агрегации.
- matplotlib — графики.
- systemd на Debian 13, таймзона Europe/Moscow.

Зависимости — `pyproject.toml` (poetry). В `pyproject.toml` НЕ хватало части
зависимостей при ручной установке — ставить явно:
`aiogram asyncpg "sqlalchemy[asyncio]" alembic python-dotenv apscheduler matplotlib`.

## 2. Локальный запуск

```bash
python -m venv venv && source venv/bin/activate
pip install aiogram asyncpg "sqlalchemy[asyncio]" alembic python-dotenv apscheduler matplotlib

# .env в корне:
#   BOT_TOKEN=<токен бота>
#   DATABASE_URL=postgresql+asyncpg://user:pass@localhost/threads_bot

python main.py
```

`config.py` кидает `ValueError`, если нет `BOT_TOKEN`. `DATABASE_URL` — с
дефолтом, но рабочий — только в `.env`.

**ВАЖНО: один инстанс на токен.** Нельзя одновременно гонять локально и на
сервере — Telegram отдаст `Conflict: terminated by other getUpdates`.

## 3. Сервер / деплой

- Хост: `<server-ip>`, пользователь `<ssh-user>`.
- Каталог: `/opt/threads-tg-bot`, venv: `/opt/threads-tg-bot/.venv`.
- systemd-юнит: `/etc/systemd/system/threads-tg-bot.service` (`Restart=always`,
  `WorkingDirectory=/opt/threads-tg-bot`, `ExecStart=.../.venv/bin/python main.py`).
- БД: PostgreSQL, база `threads_bot`, `@localhost`.

Обновить один файл и перезапустить:

```bash
sshpass -p '<ssh-pass>' scp -o PreferredAuthentications=password -o PubkeyAuthentication=no \
  handlers/summon.py <ssh-user>@<server-ip>:/opt/threads-tg-bot/handlers/summon.py

sshpass -p '<ssh-pass>' ssh -o PreferredAuthentications=password -o PubkeyAuthentication=no \
  <ssh-user>@<server-ip> "systemctl restart threads-tg-bot && sleep 3 && systemctl is-active threads-tg-bot"
```

Логи: `journalctl -u threads-tg-bot -n 50 --no-pager`.

> Примечание по ssh: ключ на сервер не принимается, работает только пароль —
> поэтому `-o PubkeyAuthentication=no` и `sshpass`; пароль — в личных заметках владельца.

## 4. Структура

```
main.py                 Bot/Dispatcher, DatabaseMiddleware, APScheduler
config.py               .env: BOT_TOKEN, DATABASE_URL, пороги
db/
  models.py             таблицы (см. ниже)
  database.py           класс Database: сессии, upsert, запросы, rebuild_chat_stats
handlers/
  commands.py           /start /help /ping (+ «старт», «помощь»)
  stats.py              «моя стата», «топ», «чат стата», «стата по часам»,
                        «население», «молчуны», «олды», «новички»
  admin.py              «роль», «настройки», «наградить», «снять награду/награды»
                        (требуют роль ADMIN)
  parser.py             «парсер» — импорт JSON-экспорта (файл с подписью)
  summon.py             «алл»/«сбор» + кнопки очистки в ЛС
  inactive.py           «неактивы»
  activity.py           catch-all логгер сообщений — регистрируется ПОСЛЕДНИМ
tasks/background.py     агрегации день/неделя/месяц, cleanup логов, process_summons
utils/                  charts (matplotlib), formatters, validators
```

Порядок регистрации роутеров в `handlers/__init__.py` важен: `activity` —
последним (его catch-all глотает тексты), `summon`/`stats` — до него.

### Таблицы (`db/models.py`)

`users`, `topics`, `user_roles`, `activity_logs`, `user_stats`,
`reminder_settings`, `achievements`, `custom_awards`, `summon` (вызовы).
Enum-роль: `CREATOR / ADMIN / USER` (SQLEnum хранит ИМЕНА, не значения).

`DatabaseMiddleware` (main.py) на каждый апдейт открывает сессию, кладёт её в
`data["session"]`, гасит активный `@алл` при сообщении юзера и коммитит в конце.

## 5. Команды / триггеры

| Триггер | Что делает |
|---|---|
| `/start`, `старт` | приветствие |
| `/help`, `помощь` | справка (paginated) |
| `/ping` | pong |
| `моя стата` | мои сообщения по периодам |
| `топ [период]` | топ участников |
| `чат стата` | статистика чата |
| `стата по часам` | активность по часам |
| `население` | разбивка участников |
| `молчуны` | кто давно не писал |
| `олды` | старожилы (по дате входа) |
| `новички` | новички |
| `алл [дней] [часов]` | зовёт неактивных |
| `сбор [текст]` | зовёт всех участников |
| `парсер` | ждёт файл-экспорт в ответ |
| `роль`, `настройки`, `наградить`, `снять награду/награды` | только ADMIN |
| `неактивы` | список неактивных |

## 6. Упоминания (`алл` / `сбор`) — как устроено

Файл: `handlers/summon.py`.

- Все имена кодируются через **entities**, не HTML/`parse_mode`:
  - есть `@username` → `MessageEntity(type="mention")`;
  - нет ника → `MessageEntity(type="text_mention", user=User(id=...))`, в тексте
    занимает 1 эмодзи-заглушку.
- **С ником — одним сообщением**, без ника — **отдельным** (`_send_mentions`
  делит на `tagged` / `untagged`).
- Заглушки для безников — разные эмодзи по кругу (`NO_NAME_EMOJI`).
- `_pack()` режет на пачки по `MAX_MENTIONS_PER_MSG=100` и `MAX_TEXT_UNITS=4000`;
  offset/length считаются в **UTF-16** (`_u16`), поэтому эмодзи в заголовке не
  ломают разметку.
- После отправки автору в ЛС приходят кнопки «🧹 Отчистить / Оставить»
  (`PENDING_CLEANUP`, двухпопыточное удаление своих сообщений).

Это позволяет уложить ~100 упоминаний в одно сообщение (лимит 4096 символов —
единственный жёсткий; потолок entities в Bot API не документирован).

## 7. Состояние БД (на 2026-12-08)

```
activity_logs: 628 245
users:          1 005
user_stats:     1 035
user_roles:         4
```

Основной чат: `-1003463966653`. История импортирована из HTML-экспорта
(627 638 сообщений, скрипты `/tmp/parse_html_export.py` → `/tmp/import_export.py`).

## 8. Известные ограничения / техдолг

- **Топики не импортированы** (`topic_id=0`). Реальный JSON-экспорт tdesktop НЕ
  содержит `thread_id`/`topic_id` — только сервисные `topic_created`. `docs/TODO.md`
  в этой части устарел: топики реально доступны только через MTProto/Telethon.
- `handlers/parser.py` ищет `msg["thread_id"]` и `action=="create_topic"` — под
  текущий экспорт не работает (см. выше). JSON-импорт кладёт всё в `topic_id=0`.
- **~3.2% сообщений** из HTML-экспорта без автора (нет аватарки → нет user_id,
  неоднозначное имя) — пропущены.
- **Сдвиг времени**: live-логи пишут `datetime.utcnow()` (UTC), импорт — MSK naive.
  Разные источники в `created_at` расходятся на 3 часа.
- **`PENDING_CLEANUP` в памяти** — кнопка «отчистить» теряется при рестарте.
- **ЛС-очистка не дойдёт**, если юзер ни разу не писал боту (403 Forbidden).
- **Бот не видит историю до запуска** и не может перечислить участников
  (в Bot API нет `getChatMembers`). «сбор» = union `activity_logs` + `chat_members`.
- **`chat_members` пуст**, пока бот не проживёт в чате достаточно, чтобы увидеть
  события входа — поэтому «олды»/«новички» опираются на join-даты, которых мало.
- При импорте из HTML попал бот `SaluteSpeech Bot` (боты не отсеиваются из HTML).
- **Entity-cap не документирован**: если пачка >100 отобьётся —
  снизить `MAX_MENTIONS_PER_MSG` в `summon.py`.
- **Секреты**: `.env` не коммитить и держать `chmod 600`; при утечке токена или
  пароля — сменить.

## 9. Как продолжить

1. Проверить в чате: `сбор тест`, `алл`, «моя стата», «топ».
2. Если нужна статистика по топикам — единственный путь: MTProto (Telethon),
   см. `docs/TODO.md` (путь 2). Заменить `handle_parser_file` на выгрузку в
   `activity_logs` с реальным `thread_id` и дёрнуть `rebuild_chat_stats`.
3. Починить рассинхрон времени: привести live-логи к тому же naive-представлению,
   что и импорт (или всё к UTC).
4. Персистить `PENDING_CLEANUP` в таблицу, если кнопки очистки нужны после
   рестартов.

## 10. Полезное

```bash
# пересобрать user_stats из activity_logs (идемпотентно)
cd /opt/threads-tg-bot && .venv/bin/python - <<'PY'
import asyncio
from db.database import Database

async def main():
    db = Database()
    async with db.async_session() as s:
        print("rows:", await db.rebuild_chat_stats(s, -1003463966653))
        await s.commit()
    await db.close()

asyncio.run(main())
PY

# счётчики
su - postgres -c "psql -d threads_bot -tAc \
  'select (select count(*) from activity_logs),(select count(*) from users),(select count(*) from user_stats)'"
```
