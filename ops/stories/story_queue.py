#!/usr/bin/env python3
"""Очередь сторис @godskyiflow: выпускает следующую сторис, как только позволяют лимиты Telegram, до 3 попыток.

Очередь: /opt/telegram-mcp/tg-media/queue/<имя>.png|jpg|mp4 — по порядку добавления (решение фаундера 06.10.2026).
Префикс YYYY-MM-DD_ в имени = «не раньше этого дня». Опубликованное переезжает в tg-media/posted/,
время публикации — в data/story-history.txt (по нему считаются лимиты; ручные публикации дописывать туда же).
Пустая очередь → тихий выход (будильник «выключается» сам).

  story_queue.py tick   — опубликовать следующую, если лимит позволяет (крон 09:00 сервер = 10:00 Киев)
  story_queue.py list   — показать очередь и когда выйдет следующая
  story_queue.py check  — проверка связки без публикации (несуществующий файл → ждём «not found», не «outside roots»)

Повтор по кругу (решение фаундера 05.12.2026, лот IQF):
  tg-media/loops/<имя>/ — картинки (порядок = имя файла) + loop.json:
      {"period_hours": 48, "privacy": "everyone", "captions": {"01.jpg": "текст со ссылкой"}}
  Когда круг истёк (время первой сторис круга + period_hours), выкладывает все картинки заново.
  repeat_hours (необязательно) — повтор реже, чем живёт сторис: period_hours у Telegram максимум 48.
  Раз в неделю = 167.5: полчаса запаса, иначе из-за почасового крона время сползает на час за круг.
  Сбой (FloodWait, лимит) → следующая попытка через RETRY_HOURS, уже выложенные в этом круге не дублирует.
  story_queue.py loop              — крон раз в час: выложить круг, если пора
  story_queue.py loop-status       — показать круги и когда следующий
  Стоп: положить пустой файл STOP в папку круга (вернуть — удалить STOP).
"""

import subprocess, json, time, select, sys, os, shutil, re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = "/opt/telegram-mcp"
MEDIA = f"{BASE}/tg-media"
QUEUE, POSTED = f"{MEDIA}/queue", f"{MEDIA}/posted"
HISTORY = f"{BASE}/data/story-history.txt"
DATED = re.compile(r"\d{4}-\d{2}-\d{2}_")
LOOPS = f"{MEDIA}/loops"
RETRY_HOURS = 3
# С 05.12.2026 у @godskyiflow Premium: до 100 живых сторис, 700 в неделю, 3000 в месяц
# (без Premium было 1 / 3 / 10 — тогда STORIES_PREMIUM=0). Иначе STORIES_TOO_MUCH.
# +1 ч к каждому окну: крон стартует в то же время дня, а границы у Telegram секундные.
if os.environ.get("STORIES_PREMIUM", "1") == "1":
    LIMITS = [
        (timedelta(hours=49), 100, "двое суток"),
        (timedelta(days=7, hours=1), 700, "неделю"),
        (timedelta(days=30, hours=1), 3000, "месяц"),
    ]
else:
    LIMITS = [
        (timedelta(hours=25), 1, "сутки"),
        (timedelta(days=7, hours=1), 3, "неделю"),
        (timedelta(days=30, hours=1), 10, "месяц"),
    ]
# Внутри контейнера tg-media видна по тому же пути, что и на Маке (как в ~/.ssh/telegram-mcp-launch.sh)
MOUNT = "/Users/mac/tg-media"
EXTS = (".png", ".jpg", ".jpeg", ".mp4", ".mov")
KYIV = ZoneInfo("Europe/Kyiv")


def image():
    """Образ с send_story. Был зашит telegram-mcp:a744aaa — его удалили, и с ~01.12 очередь падала
    с INIT FAIL. Теперь: STORY_IMAGE, иначе самый свежий локальный telegram-mcp (docker images
    отдаёт их от нового к старому)."""
    if os.environ.get("STORY_IMAGE"):
        return os.environ["STORY_IMAGE"]
    out = subprocess.run(
        ["docker", "images", "telegram-mcp", "--format", "{{.Repository}}:{{.Tag}}"],
        capture_output=True,
        text=True,
    ).stdout.split()
    return out[0] if out else "telegram-mcp:latest"


def launch():
    return f"""set -euo pipefail
PW="$(cat {BASE}/.radar.key)"; R=/dev/shm/tg-story-$$.env
trap 'shred -u "$R" 2>/dev/null || rm -f "$R"' EXIT INT TERM
( umask 077; PW="$PW" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in {BASE}/.env.enc -pass env:PW > "$R" )
docker run -i --rm --env-file "$R" --cap-drop ALL --security-opt no-new-privileges --memory 512m \
  -v {MEDIA}:{MOUNT}:ro {image()}
"""


def log(msg):
    print(f"{datetime.now(KYIV):%Y-%m-%d %H:%M} {msg}", flush=True)


def queue_key(f):
    # Сначала запланированные (с датой) по дате, затем остальные — в порядке, в каком их положили.
    return (0, f, 0) if DATED.match(f) else (1, "", os.path.getmtime(f"{QUEUE}/{f}"))


def next_story():
    today = datetime.now(KYIV).strftime("%Y-%m-%d")
    if not os.path.isdir(QUEUE):
        return None, []
    files = sorted((f for f in os.listdir(QUEUE) if f.lower().endswith(EXTS)), key=queue_key)
    return next((f for f in files if not DATED.match(f) or f[:10] <= today), None), files


def limit_reason():
    try:
        times = [datetime.fromisoformat(x) for x in open(HISTORY).read().split()]
    except FileNotFoundError:
        times = []
    now = datetime.now(KYIV)
    for window, cap, label in LIMITS:
        if sum(t > now - window for t in times) >= cap:
            return f"лимит Telegram {cap} за {label}"
    return None


def send_stories(items):
    """Выложить несколько сторис за ОДИН запуск контейнера (один вход в Telegram на круг).

    items: [{"file_path": путь внутри tg-media, "caption": ..., "period_hours": ..., "privacy": ...}]
    Возвращает [(ok, текст)] по порядку; после первого сбоя остальные не пробует (FloodWait — ждать).
    MCP-клиент как в enrich.py + ответ на roots/list (иначе send_story не видит файл)."""
    # stderr контейнера — в файл: наружу MCP отдаёт только GEN-ERR-код, причина видна лишь там.
    err = open(f"{BASE}/data/story-mcp.log", "a")
    err.write(f"--- {datetime.now(KYIV):%Y-%m-%d %H:%M} {[i['file_path'] for i in items]}\n")
    err.flush()
    p = subprocess.Popen(
        ["bash", "-c", launch()],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=err,
        text=True,
        bufsize=1,
    )

    def s(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def rd(want_id, t):
        st = time.time()
        while time.time() - st < t:
            r, _, _ = select.select([p.stdout], [], [], 2)
            if not r:
                continue
            line = p.stdout.readline()
            if not line:
                return None
            if not line.strip().startswith("{"):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("method") == "roots/list":
                roots = [{"uri": f"file://{MOUNT}", "name": "tg-media"}]
                s({"jsonrpc": "2.0", "id": d["id"], "result": {"roots": roots}})
            elif d.get("id") == want_id and "method" not in d:
                return d
        return None

    results = []
    try:
        init = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"roots": {"listChanged": False}},
            "clientInfo": {"name": "story-queue", "version": "2"},
        }
        s({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init})
        if not rd(1, 90):
            return [(False, "INIT FAIL")]
        s({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        for n, item in enumerate(items, start=2):
            args = {k: v for k, v in item.items() if v is not None}
            args["file_path"] = f"{MOUNT}/{item['file_path']}"
            args.setdefault("privacy", "everyone")
            call = {"name": "send_story", "arguments": args}
            s({"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": call})
            r = rd(n, 180)
            if not r:
                results.append((False, "нет ответа от send_story"))
                break
            res = r.get("result", {})
            text = (res.get("structuredContent") or {}).get("result") or (
                res.get("content") or [{}]
            )[0].get("text", "")
            ok = not res.get("isError") and "Story posted" in str(text)
            results.append((ok, str(text)[:300]))
            if not ok:
                break
        return results
    finally:
        try:
            p.stdin.close()
            p.wait(timeout=30)
        except Exception:
            p.kill()
        err.close()


def send_story(name):
    return send_stories([{"file_path": f"queue/{name}"}])[0]


def note_history():
    with open(HISTORY, "a") as h:
        h.write(datetime.now(KYIV).isoformat(timespec="minutes") + "\n")


def loop_state_path(name):
    return f"{BASE}/data/story-loop-{name}.json"


def loop_dirs():
    if not os.path.isdir(LOOPS):
        return []
    return sorted(d for d in os.listdir(LOOPS) if os.path.isfile(f"{LOOPS}/{d}/loop.json"))


def load_loop(name):
    cfg = json.load(open(f"{LOOPS}/{name}/loop.json"))
    files = sorted(f for f in os.listdir(f"{LOOPS}/{name}") if f.lower().endswith(EXTS))
    try:
        st = json.load(open(loop_state_path(name)))
    except FileNotFoundError:
        st = {}
    return cfg, files, st


def video_meta(path):
    """Для видео-сторис send_story требует длительность и размер: берём их у ffprobe.
    Длительность — целым числом секунд (с дробной Telegram отвечал MEDIA_FILE_INVALID)."""
    if not path.lower().endswith((".mp4", ".mov")):
        return {}
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:format=duration", "-of", "json", path],
        capture_output=True, text=True, check=True,
    ).stdout
    d = json.loads(out)
    st = d["streams"][0]
    return {
        "video_duration": int(float(d["format"]["duration"])),
        "video_width": int(st["width"]),
        "video_height": int(st["height"]),
    }


def save_loop_state(name, st):
    tmp = loop_state_path(name) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, loop_state_path(name))


def run_loop(name):
    if os.path.exists(f"{LOOPS}/{name}/STOP"):
        return
    cfg, files, st = load_loop(name)
    now = datetime.now(KYIV)
    period = int(cfg.get("period_hours", 48))
    repeat = float(cfg.get("repeat_hours", period))
    if st.get("next_at") and now < datetime.fromisoformat(st["next_at"]):
        return
    done = st.get("done", [])
    todo = [f for f in files if f not in done]
    if not todo:
        return
    reason = limit_reason()
    if reason:
        log(f"КРУГ {name} ЖДЁТ: {reason}")
        return
    caps = cfg.get("captions", {})
    items = [
        {
            "file_path": f"loops/{name}/{f}",
            "caption": caps.get(f),
            "period_hours": period,
            "privacy": cfg.get("privacy", "everyone"),
            **video_meta(f"{LOOPS}/{name}/{f}"),
        }
        for f in todo
    ]
    results = send_stories(items)
    for f, (ok, msg) in zip(todo, results):
        log(f"{'OK' if ok else 'FAIL'} круг {name} {f}: {msg}")
        if ok:
            if not done:
                st["round_started"] = datetime.now(KYIV).isoformat(timespec="minutes")
            done.append(f)
            note_history()
    if len(done) == len(files):
        started = datetime.fromisoformat(st.get("round_started") or now.isoformat())
        st["next_at"] = (started + timedelta(hours=repeat)).isoformat(timespec="minutes")
        st["done"] = []
        log(f"КРУГ {name} выложен целиком ({len(files)}), следующий {st['next_at']}")
    else:
        st["done"] = done
        st["next_at"] = (now + timedelta(hours=RETRY_HOURS)).isoformat(timespec="minutes")
        log(f"КРУГ {name}: выложено {len(done)}/{len(files)}, повтор после {st['next_at']}")
    save_loop_state(name, st)


def loop_status():
    for name in loop_dirs() or []:
        cfg, files, st = load_loop(name)
        stop = " СТОП" if os.path.exists(f"{LOOPS}/{name}/STOP") else ""
        print(
            f"{name}{stop}: {len(files)} сторис, каждые {cfg.get('repeat_hours', cfg.get('period_hours', 48))} ч; "
            f"следующий {st.get('next_at', 'сейчас')}; в этом круге уже {len(st.get('done', []))}"
        )
    if not loop_dirs():
        print("кругов нет")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    name, files = next_story()
    if cmd == "list":
        print("\n".join(files) or "очередь пуста")
        print(f"следующая: {name or '—'}; {limit_reason() or 'лимит свободен'}")
        return
    if cmd == "check":
        print(send_story("__check__.png"))
        return
    if cmd == "loop":
        for loop_name in loop_dirs():
            run_loop(loop_name)
        return
    if cmd == "loop-status":
        loop_status()
        return
    if cmd != "tick":
        sys.exit(__doc__)
    if not name:
        return  # сегодня ничего нет — тихо
    reason = limit_reason()
    if reason:
        log(f"ЖДЁТ {name}: {reason}")
        return
    for attempt in range(1, 4):
        ok, msg = send_story(name)
        log(f"{'OK' if ok else 'FAIL'} {name} (попытка {attempt}/3): {msg}")
        if ok:
            break
        if attempt < 3:
            time.sleep(60)
    if ok:
        os.makedirs(POSTED, exist_ok=True)
        shutil.move(f"{QUEUE}/{name}", f"{POSTED}/{name}")
        note_history()
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
