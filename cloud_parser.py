import os, re, json, urllib.request
from datetime import datetime, timezone, timedelta

MSK = timezone(timedelta(hours=3))
STATE_FILE = "radar_state.json"
GEO_FILE = "geo_db.json"

CHANNELS = ["Kazan_BPLA_716", "lpr1_treugolnik", "locatorru"]

def should_skip_if_pc_alive():
    if not os.path.exists(STATE_FILE):
        return False
    try:
        data = json.load(open(STATE_FILE, "r", encoding="utf-8"))
        if "(Облако)" in str(data.get("updated_at", "")) or data.get("source") == "cloud":
            return False
        upd = datetime.strptime(data["updated_at"][:19], "%d.%m.%Y %H:%M:%S").replace(tzinfo=MSK)
        return (datetime.now(MSK) - upd).total_seconds() < 210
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

def fetch_channel_deep(slug, pages=3):
    items = []
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36"}
    now_msk = datetime.now(MSK)
    base_u = "".join(["https://t.", "me/s/"]) + slug
    before_id = None

    for _ in range(pages):
        url = f"{base_u}?before={before_id}" if before_id else base_u
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            ids = [int(x) for x in re.findall(rf'data-post="{re.escape(slug)}/(\d+)"', html)]
            if ids:
                before_id = min(ids)
            chunks = html.split("tgme_widget_message_wrap")
            stop_older = False
            for ch in chunks:
                tm_m = re.search(r'<time[^>]+datetime="([^"]+)"', ch)
                txt_m = re.search(r'tgme_widget_message_text[^>]*>([\s\S]*?)</div>', ch)
                if not txt_m:
                    continue
                clean = re.sub(r'<br\s*/?>', ' ', txt_m.group(1))
                clean = re.sub(r'<[^>]+>', ' ', clean)
                clean = re.sub(r'\s+', ' ', clean).strip()
                if len(clean) < 12:
                    continue
                post_dt = now_msk
                if tm_m:
                    try:
                        post_dt = datetime.fromisoformat(tm_m.group(1).replace("Z", "+00:00")).astimezone(MSK)
                    except Exception:
                        pass
                age_min = (now_msk - post_dt).total_seconds() / 60.0
                if age_min > 360:
                    stop_older = True
                    continue
                if age_min >= -5:
                    items.append((post_dt, max(0.0, age_min), clean))
            if stop_older or not ids:
                break
        except Exception as e:
            print(f"Mirror err {slug}: {e}")
            break
    return items

def main():
    if should_skip_if_pc_alive():
        print("PC publisher is active, cloud fallback skipped.")
        return

    geo_db = load_geo()
    sorted_keys = sorted(geo_db.keys(), key=len, reverse=True)
    pats = [(k, re.compile(r'(?<![а-яёa-z0-9\-])' + re.escape(k) + r'(?![а-яёa-z0-9\-])')) for k in sorted_keys]

    now_msk = datetime.now(MSK)
    all_items = []
    for slug in CHANNELS:
        all_items.extend(fetch_channel_deep(slug, pages=3))
    all_items.sort(key=lambda x: x[0], reverse=True)
    print(f"Scraped deep items (<=6h): {len(all_items)}")

    if not all_items:
        return

    points, feed = [], []
    counters = {"fresh": 0, "medium": 0, "faded": 0, "hidden": 0, "killed": 0, "missile": 0}
    seen_pts, seen_feed = set(), set()

    triggers = ("опасность", "тревога", "бпла", "ракет", "фиксац", "внимание", "пролет", "пролёт", "сбит", "угроз", "дрон", "курс", "направлен", "пво", "летит", "летят")

    for post_dt, age_min, txt in all_items:
        low = txt.lower().replace("ё", "е")
        t_hm = post_dt.strftime("%H:%M")
        t_full = post_dt.strftime("%d.%m.%Y %H:%M")

        if (t_hm, txt[:45]) not in seen_feed and len(feed) < 40:
            seen_feed.add((t_hm, txt[:45]))
            if "отбой" in low or "снятие" in low:
                feed.append({"time": t_hm, "text": txt[:350], "kind": "cancel"})
            else:
                is_m = any(w in low for w in ("ракета", "ракеты", "ракету", "крылат", "баллист", "реактивн"))
                is_t = is_m or any(w in low for w in ("фиксац", "пролет", "пролёт", "летит", "летят", "сбит", "уничтож", "дрон", "курс"))
                feed.append({"time": t_hm, "text": txt[:350], "kind": "missile" if is_m else ("" if is_t else "alert")})

        if "отбой" in low or "снятие" in low:
            continue
        if not any(w in low for w in triggers):
            continue

        is_missile = any(w in low for w in ("ракета", "ракеты", "ракету", "крылат", "баллист", "реактивн"))
        is_target = is_missile or any(w in low for w in ("фиксац", "пролет", "пролёт", "летит", "летят", "сбит", "уничтож", "дрон", "курс"))
        is_m_alert = (not is_target) and ("ракетн" in low)

        if age_min <= 30:
            age_cls, st_label = "fresh", "Активна"
        elif age_min <= 60:
            age_cls, st_label = "medium", "30-60 мин"
        else:
            age_cls, st_label = "faded", "Архив"

        for k, pat in pats:
            if pat.search(low):
                lat, lon = geo_db[k]
                if (k, t_hm) in seen_pts:
                    continue
                seen_pts.add((k, t_hm))
                st = "missile" if is_missile else age_cls
                if is_missile: counters["missile"] += 1
                else: counters[age_cls] += 1
                points.append({
                    "lat": round(lat, 4), "lon": round(lon, 4),
                    "state": st, "missile_phase": age_cls if is_missile else None,
                    "is_target": is_target, "is_missile_alert": is_m_alert,
                    "loc": k, "ts": t_full,
                    "status": "Ракета" if is_missile else st_label,
                    "text": txt[:350]
                })

    out = {
        "source": "cloud",
        "updated_at": now_msk.strftime("%d.%m.%Y %H:%M:%S") + " (Облако)",
        "counters": counters,
        "points": points[:300],
        "vectors": [],
        "feed": feed[:35]
    }
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Cloud state updated: {len(points)} points.")

if __name__ == "__main__":
    main()