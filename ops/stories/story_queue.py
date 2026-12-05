#!/usr/bin/env python3
"""Очередь сторис @godskyiflow: выпускает следующую сторис, как только позволяют лимиты Telegram, до 3 попыток.

Очередь: /opt/telegram-mcp/tg-media/queue/<имя>.png|jpg|mp4 — по порядку добавления (решение фаундера 06.10.2026).
Префикс YYYY-MM-DD_ в имени = «не раньше этого дня». Опубликованное переезжает в tg-media/posted/,
время публикации — в data/story-history.txt (по нему считаются лимиты; ручные публикации дописывать туда же).
Пустая очередь → тихий выход (будильник «выключается» сам).

  story_queue.py tick   — опубликовать следующую, если лимит позволяет (крон 09:00 сервер = 10:00 Киев)
  story_queue.py list   — показать очередь и когда выйдет следующая
  story_queue.py check  — проверка связки без публикации (несуществующий файл → ждём «not found», не «outside roots»)
"""
import subprocess, json, time, select, sys, os, shutil, re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = "/opt/telegram-mcp"
MEDIA = f"{BASE}/tg-media"
QUEUE, POSTED = f"{MEDIA}/queue", f"{MEDIA}/posted"
HISTORY = f"{BASE}/data/story-history.txt"
DATED = re.compile(r"\d{4}-\d{2}-\d{2}_")
# Аккаунт без Premium: 1 живая сторис (24 ч), 3 в неделю, 10 в месяц (help.getAppConfig, 05.10.2026), иначе STORIES_TOO_MUCH.
# +1 ч к каждому окну: крон стартует в то же время дня, а границы у Telegram секундные.
LIMITS = [(timedelta(hours=25), 1, "сутки"), (timedelta(days=7, hours=1), 3, "неделю"), (timedelta(days=30, hours=1), 10, "месяц")]
# Внутри контейнера tg-media видна по тому же пути, что и на Маке (как в ~/.ssh/telegram-mcp-launch.sh)
MOUNT = "/Users/mac/tg-media"
IMAGE = os.environ.get("STORY_IMAGE", "telegram-mcp:a744aaa")  # main с send_story (PR #1)
EXTS = (".png", ".jpg", ".jpeg", ".mp4", ".mov")
KYIV = ZoneInfo("Europe/Kyiv")

LAUNCH = f"""set -euo pipefail
PW="$(cat {BASE}/.radar.key)"; R=/dev/shm/tg-story-$$.env
trap 'shred -u "$R" 2>/dev/null || rm -f "$R"' EXIT INT TERM
( umask 077; PW="$PW" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in {BASE}/.env.enc -pass env:PW > "$R" )
docker run -i --rm --env-file "$R" --cap-drop ALL --security-opt no-new-privileges --memory 512m \
  -v {MEDIA}:{MOUNT}:ro {IMAGE}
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


def send_story(name):
    """MCP-клиент как в enrich.py + ответ на roots/list (иначе send_story не видит файл)."""
    # stderr контейнера — в файл: наружу MCP отдаёт только GEN-ERR-код, причина видна лишь там.
    err = open(f"{BASE}/data/story-mcp.log", "a")
    err.write(f"--- {datetime.now(KYIV):%Y-%m-%d %H:%M} {name}\n"); err.flush()
    p = subprocess.Popen(["bash", "-c", LAUNCH], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=err, text=True, bufsize=1)

    def s(o):
        p.stdin.write(json.dumps(o) + "\n"); p.stdin.flush()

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
                s({"jsonrpc": "2.0", "id": d["id"], "result": {"roots": [{"uri": f"file://{MOUNT}", "name": "tg-media"}]}})
            elif d.get("id") == want_id and "method" not in d:
                return d
        return None

    try:
        s({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05",
           "capabilities": {"roots": {"listChanged": False}}, "clientInfo": {"name": "story-queue", "version": "1"}}})
        if not rd(1, 90):
            return False, "INIT FAIL"
        s({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        s({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
           "params": {"name": "send_story", "arguments": {"file_path": f"{MOUNT}/queue/{name}", "privacy": "everyone"}}})
        r = rd(2, 180)
        if not r:
            return False, "нет ответа от send_story"
        res = r.get("result", {})
        text = (res.get("structuredContent") or {}).get("result") or (res.get("content") or [{}])[0].get("text", "")
        ok = not res.get("isError") and "Story posted" in str(text)
        return ok, str(text)[:300]
    finally:
        try:
            p.stdin.close(); p.wait(timeout=30)
        except Exception:
            p.kill()
        err.close()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    name, files = next_story()
    if cmd == "list":
        print("\n".join(files) or "очередь пуста")
        print(f"следующая: {name or '—'}; {limit_reason() or 'лимит свободен'}"); return
    if cmd == "check":
        print(send_story("__check__.png")); return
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
        with open(HISTORY, "a") as h:
            h.write(datetime.now(KYIV).isoformat(timespec="minutes") + "\n")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
