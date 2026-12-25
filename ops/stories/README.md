# Сторис @godskyiflow: очередь и повтор по кругу

Скрипт `story_queue.py` работает на corevia-vps из `/opt/telegram-mcp/ops/stories/`.
Выкладывает сторис от личного аккаунта через образ telegram-mcp (инструмент `send_story`).

## Расписание (`/etc/cron.d/radar`, время сервера = Берлин)
```
0 9 * * *  root flock -w 900 /opt/telegram-mcp/data/tg.lock python3 /opt/telegram-mcp/ops/stories/story_queue.py tick >> /opt/telegram-mcp/data/story.log 2>&1
30 * * * * root flock -w 900 /opt/telegram-mcp/data/tg.lock python3 /opt/telegram-mcp/ops/stories/story_queue.py loop >> /opt/telegram-mcp/data/story.log 2>&1
```

## Очередь (по одной сторис в день)
Положить картинку в `/opt/telegram-mcp/tg-media/queue/`. Префикс `YYYY-MM-DD_` = не раньше этой даты.

## Повтор по кругу (пример: лот IQF)
1. Папка `/opt/telegram-mcp/tg-media/loops/<имя>/`, в ней картинки 1080×1920 с ASCII-именами (порядок = имя) и `chmod 644`.
2. Там же `loop.json`:
   `{"period_hours": 48, "privacy": "everyone", "captions": {"01.jpg": "текст со ссылкой"}}`
   Повтор раз в неделю: добавить `"repeat_hours": 167.5`. `period_hours` не увеличивать: это срок жизни сторис, у Telegram максимум 48.
3. Если сторис уже выложены вручную, создать `/opt/telegram-mcp/data/story-loop-<имя>.json` с
   `{"next_at": "<время, когда они истекут>"}`, иначе круг выйдет в ближайшие полчаса и будет дубль.
4. Проверить: `python3 story_queue.py loop-status`.

**Стоп:** `touch /opt/telegram-mcp/tg-media/loops/<имя>/STOP`. Вернуть: удалить `STOP`.

## Грабли
- Сроки 6/12/48 ч работают только с Telegram Premium (есть с 05.12.2026). Без Premium поставить
  `STORIES_PREMIUM=0` и `period_hours: 24`. Лимит тогда 1 живая сторис, 3 в неделю, 10 в месяц.
- Образ: `STORY_IMAGE` или самый свежий локальный `telegram-mcp`. Раньше был зашит `a744aaa`.
  Его удалили, и с ~01.12 все запуски падали с `INIT FAIL` (причина в `data/story-mcp.log`).
- Весь круг уходит за один вход в Telegram. После сбоя (FloodWait) скрипт ждёт 3 ч и досылает
  только то, что не вышло.
- Видео (.mp4/.mov) в круге: длительность и размер скрипт берёт у `ffprobe` сам. Видео до 60 с,
  лучше 720×1280, H.264 main + AAC, `-movflags +faststart`, ~2 Мбит/с. Файл 1080×1920 / level 3.1 /
  дробная длительность давали `MEDIA_FILE_INVALID`. Пересборка, которая прошла:
  `ffmpeg -i in.mp4 -vf scale=720:1280 -c:v libx264 -profile:v main -pix_fmt yuv420p -b:v 2000k -c:a aac -b:a 128k -movflags +faststart out.mp4`
- Не путать с `story-passport` (автоответчик kWom): это другой контейнер.
