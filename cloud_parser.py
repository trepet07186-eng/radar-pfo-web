import os, re, json, urllib.request
from datetime import datetime, timezone, timedelta

MSK = timezone(timedelta(hours=3))
STATE_FILE = "radar_state.json"
GEO_FILE = "geo_db.json"
CHANNELS = ["Kazan_BPLA_716", "lpr1_treugolnik", "locatorru"]

NOISE_WORDS = (
    "благодарност", "поддержат", "pay.cloudtips", "донат", "реквизит",
    "итоги за", "за минувшую ночь", "за прошедшую ночь", "за сутки", "сводка минобороны",
    "прогноз", "реклама", "чат-бот", "подписаться", "наш резерв", "наши коллеги",
    "внимание мошенник", "доброе утро", "спокойной ночи"
)

TRIGGERS = (
    "опасность", "тревога", "бпла", "ракет", "фиксац", "внимание",
    "пролет", "пролёт", "сбит", "угроз", "дрон", "курс", "направлен",
    "пво", "летит", "летят", "отбой", "снятие"
)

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

def make_stem_regex(phrase):
    words = re.findall(r'[а-яёa-z0-9\-]+', phrase.lower().replace("ё", "е"))
    if not words:
        return None
    parts = []
    for w in words:
        if len(w) >= 6 and w.isalpha():
            stem = re.sub(r'(?:ая|яя|ое|ее|ые|ие|ую|юю|ого|его|ому|ему|ой|ей|ом|ем|ах|ях|ам|ям|ов|ев|ий|ый|а|я|у|ю|е|и|ы|ь)$', '', w)
            if len(stem) >= 4:
                parts.append(re.escape(stem) + r'[а-яё]{0,4}')
            else:
                parts.append(re.escape(w))
        elif len(w) == 5 and w.isalpha():
            stem = re.sub(r'(?:а|я|у|ю|е|и|ы|ь)$', '', w)
            parts.append(re.escape(stem) + r'[а-яё]{0,2}')
        else:
            parts.append(re.escape(w))
    return re.compile(r'(?<![а-яёa-z0-9\-])' + r'[\s\-]+'.join(parts) + r'(?![а-яёa-z0-9\-])')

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

def fetch_channel_6h(slug, max_pages=8):
    items = []
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36"}
    now_msk = datetime.now(MSK)
    base_u = "".join(["https://t.", "me/s/"]) + slug
    before_id = None

    for _ in range(max_pages):
        url = f"{base_u}?before={before_id}" if before_id else base_u
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            ids = [int(x) for x in re.findall(rf'data-post="{re.escape(slug)}/(\d+)"', html)]
            if ids:
                before_id = min(ids)
            chunks = html.split("tgme_widget_message_wrap")
            reached_6h_limit = False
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
                if age_min > 360.0:
                    reached_6h_limit = True
                    continue
                if age_min >= -5.0:
                    items.append((post_dt, max(0.0, age_min), clean))
            if reached_6h_limit or not ids:
                break
        except Exception as e:
            print(f"Mirror err {slug}: {e}")
            break
    return items

def is_noise_or_irrelevant(low):
    if any(nw in low for nw in NOISE_WORDS):
        return True
    if not any(tr in low for tr in TRIGGERS):
        return True
    return False

def main():
    if should_skip_if_pc_alive():
        print("PC publisher is active, cloud fallback skipped.")
        return

    geo_db = load_geo()
    sorted_keys = sorted(geo_db.keys(), key=len, reverse=True)
    pats = []
    for k in sorted_keys:
        rx = make_stem_regex(k)
        if rx is not None:
            pats.append((k, rx))

    now_msk = datetime.now(MSK)
    all_items = []
    for slug in CHANNELS:
        all_items.extend(fetch_channel_6h(slug, max_pages=8))

    # Сортируем от старых к новым для корректной отработки отбоев тревоги
    all_items.sort(key=lambda x: x[0])
    print(f"Scraped valid window (<=6h): {len(all_items)}")
    if not all_items:
        return

    active_alerts = {}   # loc -> point dict (снимается при отбое)
    target_points = []   # фиксации БПЛА и ракет
    feed = []
    seen_feed = set()
    seen_targets = set()

    for post_dt, age_min, txt in all_items:
        low = txt.lower().replace("ё", "е")
        if is_noise_or_irrelevant(low):
            continue

        t_hm = post_dt.strftime("%H:%M")
        t_full = post_dt.strftime("%d.%m.%Y %H:%M")
        is_cancel = ("отбой" in low) or ("снятие" in low)
        is_missile = any(w in low for w in ("ракета", "ракеты", "ракету", "крылат", "баллист", "реактивн"))
        is_target = (not is_cancel) and (is_missile or any(w in low for w in ("фиксац", "пролет", "пролёт", "летит", "летят", "сбит", "уничтож", "дрон", "курс")))
        is_m_alert = (not is_target) and (not is_cancel) and ("ракетн" in low)

        if (t_hm, txt[:45]) not in seen_feed:
            seen_feed.add((t_hm, txt[:45]))
            kind = "cancel" if is_cancel else ("missile" if is_missile else ("" if is_target else "alert"))
            feed.append({"time": t_hm, "text": txt[:350], "kind": kind})

        matched_locs = []
        for k, rx in pats:
            if rx.search(low):
                matched_locs.append(k)

        if is_cancel:
            # Снимаем активные тревожные рамки по указанным регионам/городам
            for loc_k in matched_locs:
                active_alerts.pop(loc_k, None)
            continue

        if age_min <= 30:
            age_cls, st_label = "fresh", "Активна"
        elif age_min <= 60:
            age_cls, st_label = "medium", "30-60 мин"
        else:
            age_cls, st_label = "faded", "Архив"

        for loc_k in matched_locs:
            lat, lon = geo_db[loc_k]
            if is_target:
                if (loc_k, t_hm) in seen_targets:
                    continue
                seen_targets.add((loc_k, t_hm))
                st = "missile" if is_missile else age_cls
                target_points.append({
                    "lat": round(lat, 4), "lon": round(lon, 4),
                    "state": st, "missile_phase": age_cls if is_missile else None,
                    "is_target": True, "is_missile_alert": False,
                    "loc": loc_k, "ts": t_full,
                    "status": "Ракета" if is_missile else st_label,
                    "text": txt[:350]
                })
            else:
                # Обновляем тревожную рамку по региону/городу (более свежая заменяет старую)
                active_alerts[loc_k] = {
                    "lat": round(lat, 4), "lon": round(lon, 4),
                    "state": age_cls, "missile_phase": None,
                    "is_target": False, "is_missile_alert": is_m_alert,
                    "loc": loc_k, "ts": t_full,
                    "status": "Ракетная опасность" if is_m_alert else st_label,
                    "text": txt[:350]
                }

    points = list(active_alerts.values()) + target_points
    points.sort(key=lambda p: p["ts"], reverse=True)
    feed.reverse()

    counters = {"fresh": 0, "medium": 0, "faded": 0, "hidden": 0, "killed": 0, "missile": 0}
    for p in points:
        if p["state"] == "missile":
            counters["missile"] += 1
        elif p["state"] in counters:
            counters[p["state"]] += 1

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
    print(f"Cloud state updated: {len(points)} points (alerts={len(active_alerts)}, targets={len(target_points)}), feed={len(feed)}.")

if __name__ == "__main__":
    main()