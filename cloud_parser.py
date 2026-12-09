import os, re, json, math, urllib.request
from datetime import datetime, timezone, timedelta

MSK = timezone(timedelta(hours=3))
STATE_FILE = "radar_state.json"
GEO_FILE = "geo_db.json"

CHANNELS = [
    "".join(["https://max.", "ru/locatorru"]),
    "".join(["https://max.", "ru/LPRalarm"]),
    "".join(["https://max.", "ru/join/u_oQxmnLMRAdD8_cG5eQLWSFaxdnOg5zSdr8-I97pOc"]),
]

def should_skip_if_pc_alive():
    if not os.path.exists(STATE_FILE):
        return False
    try:
        data = json.load(open(STATE_FILE, "r", encoding="utf-8"))
        if data.get("source") == "cloud":
            return False
        upd = datetime.strptime(data["updated_at"], "%d.%m.%Y %H:%M:%S").replace(tzinfo=MSK)
        age_sec = (datetime.now(MSK) - upd).total_seconds()
        return age_sec < 210  # Если домашний ПК обновлял карту менее 3.5 минут назад — не мешаем ему
    except Exception:
        return False

def load_geo():
    if not os.path.exists(GEO_FILE):
        return {}
    raw = json.load(open(GEO_FILE, "r", encoding="utf-8"))
    db = {}
    for k, v in raw.items():
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            kn = str(k).lower().replace("ё", "е").strip()
            if len(kn) >= 3:
                db[kn] = (float(v[0]), float(v[1]))
    return db

def fetch_channel_posts(url):
    posts = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        # Извлекаем текстовые блоки публикаций и метки времени из HTML-страницы канала MAX
        for m in re.finditer(r'<(?:div|p|article)[^>]*>([\s\S]{15,900}?)</(?:div|p|article)>', html):
            clean = re.sub(r'<[^>]+>', ' ', m.group(1))
            clean = re.sub(r'\s+', ' ', clean).strip()
            low = clean.lower().replace("ё", "е")
            if any(w in low for w in ("опасность", "тревога", "бпла", "ракет", "фиксац", "отбой", "внимание", "пролет", "пролёт")):
                if 15 <= len(clean) <= 500 and "перейти в канал" not in low:
                    posts.append(clean)
    except Exception as e:
        print(f"Fetch err {url}: {e}")
    return list(dict.fromkeys(posts))[:25]

def main():
    if should_skip_if_pc_alive():
        print("PC publisher is active, cloud fallback skipped.")
        return

    geo_db = load_geo()
    sorted_keys = sorted(geo_db.keys(), key=len, reverse=True)
    pats = [(k, re.compile(r'(?<![а-яёa-z0-9\-])' + re.escape(k) + r'(?![а-яёa-z0-9\-])')) for k in sorted_keys]

    now_msk = datetime.now(MSK)
    ts_str = now_msk.strftime("%d.%m.%Y %H:%M")
    all_texts = []
    for u in CHANNELS:
        all_texts.extend(fetch_channel_posts(u))

    points = []
    feed = []
    counters = {"fresh": 0, "medium": 0, "faded": 0, "hidden": 0, "killed": 0, "missile": 0}
    seen_pts = set()

    for txt in all_texts[:45]:
        low = txt.lower().replace("ё", "е")
        if "отбой" in low or "снятие" in low:
            feed.append({"time": now_msk.strftime("%H:%M"), "text": txt, "kind": "cancel"})
            continue
        is_missile = any(w in low for w in ("ракета", "ракеты", "ракету", "крылат", "баллист", "реактивн"))
        is_target = is_missile or any(w in low for w in ("фиксац", "пролет", "пролёт", "летит", "летят", "сбит", "уничтож"))
        is_m_alert = (not is_target) and ("ракетн" in low)
        kind = "missile" if is_missile else ("" if is_target else "alert")
        feed.append({"time": now_msk.strftime("%H:%M"), "text": txt, "kind": kind})

        matched = []
        for k, pat in pats:
            if pat.search(low):
                matched.append((k, geo_db[k]))
                if len(matched) >= 4:
                    break
        for loc_name, (lat, lon) in matched:
            if (loc_name, txt[:40]) in seen_pts:
                continue
            seen_pts.add((loc_name, txt[:40]))
            st = "missile" if is_missile else "fresh"
            if is_missile: counters["missile"] += 1
            else: counters["fresh"] += 1
            points.append({
                "lat": round(lat, 4), "lon": round(lon, 4),
                "state": st, "missile_phase": "fresh" if is_missile else None,
                "is_target": is_target, "is_missile_alert": is_m_alert,
                "loc": loc_name, "ts": ts_str,
                "status": "Ракета" if is_missile else "Активна",
                "text": txt
            })

    if not points and os.path.exists(STATE_FILE):
        print("No new posts parsed, keeping previous state.")
        return

    out = {
        "source": "cloud",
        "updated_at": now_msk.strftime("%d.%m.%Y %H:%M:%S") + " (Облако)",
        "counters": counters,
        "points": points[:200],
        "vectors": [],
        "feed": feed[:35]
    }
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Cloud state updated: {len(points)} points.")

if __name__ == "__main__":
    main()