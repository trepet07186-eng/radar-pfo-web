from cloud_tracker import AutoTracker
import os, re, json, math, urllib.request
from datetime import datetime, timezone, timedelta

MSK = timezone(timedelta(hours=3))
STATE_FILE = "radar_state.json"
GEO_FILE = "geo_db.json"
CHANNELS = ["Kazan_BPLA_716", "lpr1_treugolnik", "vrv_radar", "locatorru", "favt_info"]

AREA_SUFFIXES = ("область", "области", "край", "края", "республика", "республики", "район", "района", "мо", "го", "лнр", "днр")

def is_area_object(name: str) -> bool:
    n = (name or "").lower().replace("ё", "е").strip()
    if not n:
        return False
    if n in ("лнр", "днр", "мо", "го"):
        return True
    return any(n.endswith(s) for s in AREA_SUFFIXES)

def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    d_lat = p2 - p1
    d_lon = math.radians(lon2 - lon1)
    a = math.sin(d_lat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(d_lon / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))

def is_missile_event(text):
    t = str(text or "").lower().replace("ё", "е")
    if re.search(r"возможн\w*\s+(?:прол[её]т\w*|пуск\w*|применен\w*)\s+ракет|внимание\s+по\s+возможн", t):
        return False
    if "реактивн" in t and "бпла" in t and "ракет" not in t:
        return False
    is_m_alert = bool(re.search(r'(?:авиационн\w*[-\s]+)?(?:ракетн\w*[-\s]+(?:бомбов\w*[-\s]+)?(?:опасност\w*|тревог\w*|угроз\w*)|угроз\w*\s+ракетн\w*\s+удар\w*)', t))
    has_actual_missile = any(w in t for w in ("пуск", "выход ракет", "летит ракет", "летят ракет", "фиксац", "сбит", "сбил", "уничтож", "перехвач", "прилет", "прилёт", "взрыв", "детонац", "баллист", "крылат", "atacms", "атакамс", "himars", "хаймарс", "шторм", "storm", "фламинго", "нептун", "паляниц", "рсзо"))
    if is_m_alert and not has_actual_missile:
        return False
    t_clean = re.sub(r'(?:авиационн\w*[-\s]+)?(?:ракетн\w*[-\s]+(?:бомбов\w*[-\s]+)?(?:опасност\w*|тревог\w*|угроз\w*)|угроз\w*\s+ракетн\w*\s+удар\w*)', ' ', t)
    if re.search(r"\b(?:шторм|storm\s*shadow|atacms|атакамс|himars|хаймарс|фламинго|нептун|паляниц\w*|рсзо)\b", t_clean):
        return True
    return any(w in t_clean for w in ("ракета", "ракеты", "ракету", "ракетой", "ракет", "ракетам", "ракетами", "крылат", "баллист", "реактивн"))

_KILL_OBJECT_RE = re.compile(r"\b(?:бпла|ракет\w*|цел\w*|крылат\w*|кинжал\w*|калибр\w*|беспилотн\w*)\b", re.I)
_KILL_FACT_RE = re.compile(r"\b(?:сбит\w*|уничтож\w*|ликвидир\w*|перехвач\w*|перехват\w*|подавлен\w*|обезвреж\w*|поражен\w*)\b", re.I)
_KILL_NEGATIVE_RE = re.compile(r"\b(?:будет|приготовиться|предварительно|возможно|вероятно|опасность|внимание|угроза|сохраняется|ожидается|планируется|работа\s+вкс|работа\s+пво|работе\s+пво)\b", re.I)

def is_kill_event(text: str) -> bool:
    if not isinstance(text, str) or not text:
        return False
    t = text.lower().replace("ё", "е")
    if not _KILL_OBJECT_RE.search(t):
        return False
    if not _KILL_FACT_RE.search(t):
        return False
    if _KILL_NEGATIVE_RE.search(t):
        return False
    return True

def is_cancel_alert_text(text):
    t = str(text or "").lower().replace("ё", "е")
    if any(w in t for w in ("без отбоя", "ждем отбоя", "ожидайте отбоя", "опасность сохраняется", "угроза сохраняется", "тревога сохраняется")):
        return False
    return any(k in t for k in ("отбой", "снятие опасности", "снятие угрозы", "опасность отменена", "тревога отменена"))

_MISSILE_ALERT_BROAD_RE = re.compile(
    r"(?:авиационн\w*[-\s]+)?(?:ракетн\w*|баллистич\w*[-\s]+опасност\w*|угроз\w*\s+ракет\w*|\bр/о\b|\bр\.о\.\b)",
    re.I,
)
_BPLA_ALERT_STRICT_RE = re.compile(
    r"(?:\bбпла\b|беспилот\w*|\bдрон\w*|воздушн\w*\s+(?:опасност\w*|тревог\w*|угроз\w*))",
    re.I,
)

def is_missile_alert_strict(text: str) -> bool:
    t = str(text or "").lower().replace("ё", "е")
    return bool(_MISSILE_ALERT_BROAD_RE.search(t))

def is_bpla_alert_strict(text: str) -> bool:
    t = str(text or "").lower().replace("ё", "е")
    if _MISSILE_ALERT_BROAD_RE.search(t):
        return False
    return bool(_BPLA_ALERT_STRICT_RE.search(t))

def classify_bpla_alert_stage(text: str):
    t = (text or '').lower().replace('ё', 'е')
    if any(w in t for w in ('тревога', 'особое внимание', 'к окнам не подходим', 'массовой атаке', 'массовый пролет', 'работа пво')):
        return 'alarm', 'Тревога по БПЛА'
    if any(w in t for w in ('опасность по бпла', 'беспилотная опасность', 'опасность атаки бпла', 'опасность по бпла сохраняется', 'опасно по бпла')):
        return 'danger', 'Опасность по БПЛА'
    if any(w in t for w in ('внимание', 'приготовиться', 'ожидаем повторные', 'повышенного внимания')):
        return 'attention', 'Внимание по БПЛА'
    return 'danger', 'Опасность по БПЛА'

_AIRPORT_CTX_RE = re.compile(r"\b(?:аэропорт\w*|прием\s+и\s+выпуск\s+воздушных\s+судов|воздушн\w*\s+суд\w*|план\s+ков[её]р)\b", re.I)
_AIRPORT_LIFT_RE = re.compile(r"(?:снят\w*|снятие|отменен\w*|возобновлен\w*|штатн\w*\s+режим\w*)\b", re.I)
_AIRPORT_RESTRICT_RE = re.compile(r"(?:введен\w*|вводят\w*|ввод\s+ограничен\w*|ограничени\w*\s+на\s+прием|действу\w*\s+ограничени\w*)\b", re.I)

def parse_airport_event_type(text: str):
    if not isinstance(text, str) or not text:
        return None
    t = text.lower().replace("ё", "е")
    if not _AIRPORT_CTX_RE.search(t):
        return None
    if _AIRPORT_LIFT_RE.search(t):
        return "lift"
    if _AIRPORT_RESTRICT_RE.search(t):
        return "restrict"
    return None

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
def load_geo_and_patterns():
    db = {}
    if os.path.exists(GEO_FILE):
        raw = json.load(open(GEO_FILE, "r", encoding="utf-8"))
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, (list, tuple)) and len(v) >= 2:
                    kn = str(k).lower().replace("ё", "е").strip()
                    if kn:
                        db[kn] = (float(v[0]), float(v[1]))
    pats = []
    for k in sorted(db.keys(), key=len, reverse=True):
        pat = re.compile(r'(?<![а-яёa-z0-9\-])' + re.escape(k) + r'(?![а-яёa-z0-9\-])')
        pats.append((k, pat))
    return db, pats

def find_coordinates_exact(text, geo_all, geo_patterns):
    text_lower = text.lower().replace("ё", "е")
    area_matches = re.findall(r'([а-яё\-]+(?:ая|ой|ий|ого|ый|ому|ым))\s+(?:область|области|край|края|республика|республики)', text_lower)
    areas_short = set()
    for area_word in area_matches:
        base = area_word
        if base.endswith("ой"): base = base[:-2] + "ая"
        elif base.endswith("ий") or base.endswith("ый"): base = base[:-2] + "ий"
        areas_short.add(base)
        areas_short.add(area_word)
    for rep in ("татарстан", "башкортостан", "мордовия", "чувашия", "марий-эл", "марий эл", "удмуртия", "крым"):
        if rep in text_lower:
            areas_short.add(rep)

    found = []
    used_positions = []
    for key, pattern in geo_patterns:
        for match in pattern.finditer(text_lower):
            pos, end = match.start(), match.end()
            if any(pos < e and end > s for (s, e) in used_positions):
                continue
            resolved_key = key
            if "(" not in key and " область" not in key and " край" not in key and "республика" not in key:
                for area in areas_short:
                    for cand in (f"{key} ({area} область)", f"{key} ({area} край)", f"{key} ({area} республика)", f"{key} {area} область", f"{key} {area} край", f"{key} {area} республика"):
                        if cand in geo_all:
                            resolved_key = cand
                            break
                    if resolved_key != key:
                        break
            coords = geo_all.get(resolved_key) or geo_all.get(key)
            if coords is None:
                continue
            found.append((pos, coords[0], coords[1], resolved_key))
            used_positions.append((pos, end))

    found.sort(key=lambda x: x[0])
    unique = {}
    for (_, lat, lon, name) in found:
        unique[name] = (lat, lon, name)
    return list(unique.values())
def fetch_channel_6h(slug, max_pages=16):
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
            reached_limit = False
            for ch in html.split("tgme_widget_message_wrap"):
                tm_m = re.search(r'<time[^>]+datetime="([^"]+)"', ch)
                txt_m = re.search(r'tgme_widget_message_text[^>]*>([\s\S]*?)(?:tgme_widget_message_footer|tgme_widget_message_link_preview|</div>\s*</div>)', ch)
                if not txt_m:
                    continue
                raw_html_body = txt_m.group(1)
                raw_no_vrv = re.sub(r'(?:Карта\s+опасностей\s*[-–—]\s*)?<a[^>]*>[^<]*radar-vrv\.ru[^<]*</a>', '', raw_html_body, flags=re.I)
                if slug != 'favt_info' and re.search(r'(?:<a\b|https?://|t\.me/|_alarm)', raw_no_vrv, re.I):
                    continue
                clean = re.sub(r'<div[^>]*tgme_widget_message_reactions[^>]*>[\s\S]*?</div>', ' ', raw_html_body)
                clean = re.sub(r'<span[^>]*tgme_reaction[^>]*>[\s\S]*?</span>', ' ', clean)
                clean = re.sub(r'<br\s*/?>', ' ', clean)
                clean = re.sub(r'<[^>]+>', ' ', clean)
                clean = re.sub(r'(?:Карта\s+опасностей\s*[-–—]\s*)?radar-vrv\.ru', '', clean, flags=re.I)
                clean = re.sub(r'\s+', ' ', clean).strip()
                if len(clean) < 10:
                    continue
                post_dt = now_msk
                if tm_m:
                    try:
                        post_dt = datetime.fromisoformat(tm_m.group(1).replace("Z", "+00:00")).astimezone(MSK)
                    except Exception:
                        pass
                age_min = (now_msk - post_dt).total_seconds() / 60.0
                if age_min > 720.0:
                    reached_limit = True
                    continue
                if age_min >= -5.0:
                    items.append((post_dt, max(0.0, age_min), clean))
            if reached_limit or not ids:
                break
        except Exception as e:
            print(f"Mirror err {slug}: {e}")
            break
    return items

def main():
    if should_skip_if_pc_alive():
        print("PC publisher is active, cloud fallback skipped.")
        return
    geo_all, geo_patterns = load_geo_and_patterns()
    now_msk = datetime.now(MSK)
    all_items = []
    for slug in CHANNELS:
        all_items.extend(fetch_channel_6h(slug, max_pages=16))
    all_items.sort(key=lambda x: x[0])
    print(f"Scraped items (<=12h): {len(all_items)}, geo keys: {len(geo_all)}")
    if not all_items:
        return

    keywords = ("фиксац", "пролёт", "пролет", "пролета", "пролёта", "фиксируют", "удар", "атак", "обстрел", "пуск", "запуск", "работа вкс", "прилёт", "прилет", "взрыв", "детонац", "сброс", "хлопок", "хлопк", "направлен", "курс", "в сторону", "летит", "движени", "прош", "маршр", "сбит", "сбил", "уничтож", "ликвидир", "перехвач", "перехват", "подавлен", "обезвреж")
    alert_keywords = ("опасность", "внимание", "угроза", "ракетная опасность", "опасно", "тревога", "работа пво")

    tracker = AutoTracker(geo_all)
    payload, cancel_events, feed = [], [], []
    seen_feed, seen_pts = set(), set()
    safe_phrases = ("звуки опасности не несут", "опасности нет", "угрозы нет", "опасность отсутствует")
    for post_dt, age_min, raw_text in all_items:
        text_lower = raw_text.lower().replace("ё", "е")
        if any(sp in text_lower for sp in safe_phrases):
            continue
        t_hm = post_dt.strftime("%H:%M")
        t_full = post_dt.strftime("%d.%m.%Y %H:%M")
        airport_ev = parse_airport_event_type(raw_text)
        is_cancel = (not airport_ev) and is_cancel_alert_text(raw_text)
        is_missile = is_missile_event(raw_text); is_killed = is_kill_event(raw_text); is_killed = is_kill_event(raw_text)
        is_alert = any(kw in text_lower for kw in alert_keywords)
        has_direct_fix = any(w in text_lower for w in ("фиксац", "пролет", "пролёт", "летит", "летят", "сбит", "сбил", "уничтож", "пуск", "выход ракет"))
        is_bpla_or_missile = bool(airport_ev) or is_missile or is_killed or ((not is_alert or has_direct_fix) and any(kw in text_lower for kw in keywords))

        if (airport_ev or is_cancel or is_missile or is_alert or is_bpla_or_missile) and (t_hm, raw_text[:45]) not in seen_feed:
            seen_feed.add((t_hm, raw_text[:45]))
            kind = "cancel" if (is_cancel or airport_ev == "lift") else ("missile" if (is_missile or airport_ev == "restrict") else ("" if is_bpla_or_missile else "alert"))
            feed.append({"time": t_hm, "text": raw_text[:350], "kind": kind})

        locations = find_coordinates_exact(raw_text, geo_all, geo_patterns)
        if not locations:
            continue
        if is_cancel:
            for (lat, lon, loc_name) in locations:
                rad_km = 130.0 if any(w in text_lower for w in ("област", "край", "республик", "крым", "лнр", "днр")) else 25.0
                cancel_events.append((lat, lon, rad_km, post_dt, True if "ракетн" in text_lower else (False if any(w in text_lower for w in ("бпла", "беспилот")) else None)))
            continue
        if not (is_bpla_or_missile or is_alert):
            continue
        if is_bpla_or_missile and len(locations) > 1:
            specific_locs = [loc for loc in locations if not is_area_object(loc[2])]
            if specific_locs:
                locations = specific_locs

        is_missile_alert = (not is_bpla_or_missile) and is_missile_alert_strict(raw_text)
        bpla_stage = None
        if not is_bpla_or_missile:
            if is_missile_alert:
                state = "fresh" if age_min <= 45 else ("medium" if age_min <= 90 else "faded")
            elif age_min > 240.0:
                state = "faded"; bpla_stage = "faded"
            else:
                state = "fresh"; bpla_stage, _ = classify_bpla_alert_stage(raw_text)
        else:
            state = "fresh" if age_min <= 30 else ("medium" if age_min <= 60 else "faded")

        missile_phase = None
        if airport_ev == "restrict":
            state = "airport"
        elif airport_ev == "lift":
            state = "airport_lift"
        elif is_killed:
            state = "killed"
        elif is_missile:
            missile_phase = "fresh" if age_min <= 10 else ("medium" if age_min <= 30 else "faded")
            state = "missile"

        if is_bpla_or_missile and not is_missile and not airport_ev:
            first_lat, first_lon, first_loc = locations[0]
            tracker.process_fix(post_dt.timestamp(), first_loc, first_lat, first_lon, raw_text, locations, is_killed=is_killed)
        st_label = "Аэропорт: ограничения ВВЕДЕНЫ" if state == "airport" else ("Аэропорт: ограничения СНЯТЫ" if state == "airport_lift" else ("Цель поражена / Сбито" if is_killed else ("Ракета" if is_missile else ("Активна" if state == "fresh" else ("30-60 мин" if state == "medium" else "Архив")))))
        for (lat, lon, loc_name) in locations:
            if (loc_name, t_hm) in seen_pts:
                continue
            seen_pts.add((loc_name, t_hm))
            payload.append({"lat": round(lat, 4), "lon": round(lon, 4), "state": state, "bpla_stage": bpla_stage, "missile_phase": missile_phase, "is_target": is_bpla_or_missile, "is_missile_alert": is_missile_alert, "loc": loc_name, "ts": t_full, "_dt": post_dt, "status": st_label, "text": raw_text[:350]})

    if cancel_events:
        for p in payload:
            if p.get("is_target", True):
                continue
            for (clat, clon, rad_km, c_dt, c_m) in cancel_events:
                if (c_m is None or bool(p.get("is_missile_alert")) == c_m) and haversine_km(p["lat"], p["lon"], clat, clon) <= rad_km and p["_dt"] <= c_dt:
                    p["state"] = "faded"; p["bpla_stage"] = "faded"
                    p["status"] = "Отбой (Архив)"
                    break

    ap_lifts = [p for p in payload if p.get("state") == "airport_lift"]
    if ap_lifts:
        matched_l = set()
        for p in payload:
            if p.get("state") != "airport":
                continue
            for idx_l, lp in enumerate(ap_lifts):
                if haversine_km(p["lat"], p["lon"], lp["lat"], lp["lon"]) <= 35.0 and p["_dt"] <= lp["_dt"]:
                    p["state"] = "airport_faded"
                    p["status"] = "Аэропорт: ограничения СНЯТЫ (Архив)"
                    matched_l.add(idx_l)
                    break
        new_pl = []
        for p in payload:
            if p.get("state") == "airport_lift":
                idx_found = next((i for i, x in enumerate(ap_lifts) if x is p), -1)
                if idx_found in matched_l:
                    continue
                p["state"] = "airport_faded"
                p["status"] = "Аэропорт: ограничения СНЯТЫ (Архив)"
            new_pl.append(p)
        payload = new_pl

    targets = [p for p in payload if p.get("is_target", True)]
    boxes_raw = [p for p in payload if not p.get("is_target", True)]
    boxes_merged = {}
    st_rank = {"fresh": 0, "medium": 1, "faded": 2}
    for bp in boxes_raw:
        ck = (bp["lat"], bp["lon"])
        prev = boxes_merged.get(ck)
        if prev is None or (0 if (bp["is_missile_alert"] and bp["state"] != "faded") else 1, st_rank.get(bp["state"], 2)) < (0 if (prev["is_missile_alert"] and prev["state"] != "faded") else 1, st_rank.get(prev["state"], 2)):
            boxes_merged[ck] = bp

    final_pts = targets + list(boxes_merged.values())
    final_pts.sort(key=lambda x: x["_dt"], reverse=True)
    for p in final_pts:
        p.pop("_dt", None)
    feed.reverse()

    counters = {"fresh": 0, "medium": 0, "faded": 0, "hidden": 0, "killed": 0, "missile": 0, "airport": 0, "alerts": 0}
    for p in final_pts:
        if not p.get("is_target", True):
            if p.get("state") != "faded": counters["alerts"] += 1
        elif p["state"] == "killed": counters["killed"] += 1
        elif p["state"] == "airport": counters["airport"] += 1
        elif p["state"] == "missile": counters["missile"] += 1
        elif p["state"] in counters: counters[p["state"]] += 1

    out = {"source": "cloud", "updated_at": now_msk.strftime("%d.%m.%Y %H:%M:%S") + " (Облако)", "counters": counters, "points": final_pts[:300], "vectors": [], "feed": feed[:35]}
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    auto_targets = tracker.export_targets(now_msk.timestamp())
    with open("auto_ext_state.json", "w", encoding="utf-8") as af:
        json.dump({"updated_at": now_msk.strftime("%H:%M:%S"), "targets": auto_targets}, af, ensure_ascii=False, separators=(",", ":"))
    print(f"Cloud state updated: {len(final_pts)} points, {len(auto_targets)} auto-tracks.")

if __name__ == "__main__":
    main()




















