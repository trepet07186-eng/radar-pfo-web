import os, re, json
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright

MSK = timezone(timedelta(hours=3))
STATE_FILE = "radar_state.json"
GEO_FILE = "geo_db.json"

CHANNELS = [
    "".join(["https://max.", "ru/locatorru"]),
    "".join(["https://max.", "ru/LPRalarm"]),
]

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

def scrape_with_browser():
    posts = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36",
            locale="ru-RU",
            viewport={"width": 1280, "height": 900}
        )
        page = ctx.new_page()
        for url in CHANNELS:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(4500)
                body_txt = page.inner_text("body")
                for line in body_txt.splitlines():
                    clean = re.sub(r'\s+', ' ', line).strip()
                    low = clean.lower().replace("ё", "е")
                    if any(w in low for w in ("опасность", "тревога", "бпла", "ракет", "фиксац", "отбой", "внимание", "пролет", "пролёт")):
                        if 18 <= len(clean) <= 500 and "перейти в канал" not in low and "скачать" not in low:
                            posts.append(clean)
            except Exception as e:
                print(f"Browser err {url}: {e}")
        browser.close()
    return list(dict.fromkeys(posts))[:45]

def main():
    if should_skip_if_pc_alive():
        print("PC publisher is active, cloud fallback skipped.")
        return

    geo_db = load_geo()
    sorted_keys = sorted(geo_db.keys(), key=len, reverse=True)
    pats = [(k, re.compile(r'(?<![а-яёa-z0-9\-])' + re.escape(k) + r'(?![а-яёa-z0-9\-])')) for k in sorted_keys]

    now_msk = datetime.now(MSK)
    ts_str = now_msk.strftime("%d.%m.%Y %H:%M")
    all_texts = scrape_with_browser()
    print(f"Scraped raw lines: {len(all_texts)}")

    points = []
    feed = []
    counters = {"fresh": 0, "medium": 0, "faded": 0, "hidden": 0, "killed": 0, "missile": 0}
    seen_pts = set()

    for txt in all_texts:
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
        print("No geo-matched posts found, keeping previous state.")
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