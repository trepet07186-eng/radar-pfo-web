import math, re, time, json, urllib.request

R_EARTH = 6371.0
AREA_WORDS = ("район", "округ", "мо", "го", "область", "республика", "край")

DIR_ANGLES = [
    (r"\bсеверо[-\s]?восток\w*|\bсв\b", 45.0),
    (r"\bюго[-\s]?восток\w*|\bюв\b", 135.0),
    (r"\bюго[-\s]?запад\w*|\bюз\b", 225.0),
    (r"\bсеверо[-\s]?запад\w*|\bсз\b", 315.0),
    (r"\bсевер\w*", 0.0),
    (r"\bвосток\w*|\bвосточн\w*", 90.0),
    (r"\bюг\w*|\bюжн\w*", 180.0),
    (r"\bзапад\w*|\bзападн\w*", 270.0),
]

def calc_dist_bearing(lat1, lon1, lat2, lon2):
    f1, f2 = math.radians(lat1), math.radians(lat2)
    df, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(df / 2)**2 + math.cos(f1) * math.cos(f2) * math.sin(dl / 2)**2
    dist = 2 * R_EARTH * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    y = math.sin(dl) * math.cos(f2)
    x = math.cos(f1) * math.sin(f2) - math.sin(f1) * math.cos(f2) * math.cos(dl)
    return dist, (math.degrees(math.atan2(y, x)) + 360.0) % 360.0

def move_point(lat, lon, dist_km, brng_deg):
    dr, br = dist_km / R_EARTH, math.radians(brng_deg)
    f1, l1 = math.radians(lat), math.radians(lon)
    f2 = math.asin(math.sin(f1) * math.cos(dr) + math.cos(f1) * math.sin(dr) * math.cos(br))
    l2 = l1 + math.atan2(math.sin(br) * math.sin(dr) * math.cos(f1), math.cos(dr) - math.sin(f1) * math.sin(f2))
    return math.degrees(f2), ((math.degrees(l2) + 540.0) % 360.0) - 180.0

def angle_diff(a, b):
    return abs(((a - b + 540.0) % 360.0) - 180.0)

def is_area_name(loc_name):
    low = (loc_name or "").lower()
    return any(w in low for w in AREA_WORDS)

class WindHelper:
    def __init__(self):
        self.cache = {}

    def get_ground_speed(self, lat, lon, course_deg, base_spd=150.0):
        key = (round(lat, 1), round(lon, 1))
        now = time.time()
        w_spd, w_dir = 0.0, 0.0
        if key in self.cache and now - self.cache[key][0] < 1800:
            _, w_spd, w_dir = self.cache[key]
        else:
            try:
                host = "api." + "open-meteo." + "com"
                url = f"https://{host}/v1/forecast?latitude={key[0]}&longitude={key[1]}&current=wind_speed_100m,wind_direction_100m"
                data = json.loads(urllib.request.urlopen(url, timeout=3).read().decode("utf-8")).get("current", {})
                w_spd = float(data.get("wind_speed_100m", 0.0))
                w_dir = float(data.get("wind_direction_100m", 0.0))
                self.cache[key] = (now, w_spd, w_dir)
            except Exception:
                self.cache[key] = (now, 0.0, 0.0)
        tailwind = -w_spd * math.cos(math.radians(course_deg - w_dir))
        return round(max(115.0, min(195.0, base_spd + tailwind)), 1)
def extract_course(text, start_lat, start_lon, locations, geo_db):
    low = (text or "").lower().replace("ё", "е")
    # Исключаем малые FPV-дроны из дальней экстраполяции 150 км/ч
    if re.search(r"\b(?:фпв|fpv)\b", low):
        return None

    # 1. Поиск целевого пункта после "в направлении / в сторону / и далее / курс на" с выбором ближайшего в регионе (10..220 км)
    m = re.search(r"(?:в\s+сторон[уе]|в\s+направлени[ия]|и\s+далее\s+(?:на|в)?|курс\s+на|летит\s+на|идет\s+на|движется\s+на)\s+([а-яa-z0-9\-]{3,28})", low)
    if m:
        tw = m.group(1)[:6]
        best_brng, best_dist = None, 220.0
        for k, coords in geo_db.items():
            kl = k.lower().replace("ё", "е")
            if kl.startswith(tw) and len(kl) >= 4:
                lat2, lon2 = (coords[0], coords[1]) if isinstance(coords, (list, tuple)) else (coords["lat"], coords["lon"])
                dist, brng = calc_dist_bearing(start_lat, start_lon, lat2, lon2)
                if 10.0 <= dist <= best_dist:
                    best_dist, best_brng = dist, brng
        if best_brng is not None:
            return round(best_brng, 1)

    # 2. Если в сообщении 2+ точных геообъекта в пределах 10..220 км — вектор от первого ко второму
    for lat2, lon2, loc2 in locations[1:]:
        if not is_area_name(loc2):
            dist, brng = calc_dist_bearing(start_lat, start_lon, lat2, lon2)
            if 10.0 <= dist <= 220.0:
                return round(brng, 1)

    # 3. Поиск сторон света ("на северо-запад", "курс на СЗ" и т.д.)
    for pat, ang in DIR_ANGLES:
        if re.search(pat, low):
            return ang
    return None

class AutoTracker:
    def __init__(self, geo_db):
        self.geo_db = geo_db
        self.wind = WindHelper()
        self.tracks = []
        self.seq = 1

    def get_pos_at(self, tr, ts):
        dt_h = max(0.0, (ts - tr["start_ts"]) / 3600.0)
        km = dt_h * tr["speed"]
        lat, lon = move_point(tr["start_lat"], tr["start_lon"], km, tr["course"])
        return lat, lon, km

    def cleanup(self, now_ts):
        alive = []
        for tr in self.tracks:
            _, _, km = self.get_pos_at(tr, now_ts)
            age_since_confirm = (now_ts - tr["last_confirm_ts"]) / 60.0
            if km <= tr["max_km"] and age_since_confirm <= 55.0:
                alive.append(tr)
        self.tracks = alive

    def handle_kill(self, lat, lon):
        best_idx, best_d = None, 25.0
        for i, tr in enumerate(self.tracks):
            d, _ = calc_dist_bearing(tr["cur_lat"], tr["cur_lon"], lat, lon)
            if d < best_d:
                best_d, best_idx = d, i
        if best_idx is not None:
            self.tracks.pop(best_idx)
    def process_fix(self, post_ts, loc_name, lat, lon, raw_text, locations, is_killed=False):
        for tr in self.tracks:
            tr["cur_lat"], tr["cur_lon"], _ = self.get_pos_at(tr, post_ts)

        if is_killed:
            self.handle_kill(lat, lon)
            return

        area_fix = is_area_name(loc_name)
        matched_idx = None
        best_dist = 35.0 if area_fix else 45.0

        for i, tr in enumerate(self.tracks):
            d, _ = calc_dist_bearing(tr["cur_lat"], tr["cur_lon"], lat, lon)
            if d <= best_dist:
                best_dist, matched_idx = d, i

        if matched_idx is not None:
            tr = self.tracks[matched_idx]
            dt_h = max(0.05, (post_ts - tr["origin_ts"]) / 3600.0)
            dist_from_origin, brng_fact = calc_dist_bearing(tr["origin_lat"], tr["origin_lon"], lat, lon)
            v_fact = dist_from_origin / dt_h
            ang_err = angle_diff(tr["course"], brng_fact)

            # 1. Фиксация по центру района, а трасса идёт по краю района -> сохраняем трассу без сдвига
            if area_fix:
                if ang_err <= 55.0:
                    tr["last_confirm_ts"] = post_ts
                    return
                elif ang_err > 75.0 and dt_h > 0.25:
                    self.tracks.pop(matched_idx)
                    matched_idx = None

            # 2. Точная фиксация (город/посёлок) -> сверяем скорость и угол
            if matched_idx is not None:
                if ang_err <= 35.0 and 105.0 <= v_fact <= 210.0:
                    tr["start_lat"], tr["start_lon"] = lat, lon
                    tr["start_ts"] = post_ts
                    tr["cur_lat"], tr["cur_lon"] = lat, lon
                    tr["course"] = round(brng_fact, 1)
                    tr["speed"] = round(v_fact, 1)
                    tr["last_confirm_ts"] = post_ts
                    return
                elif (ang_err > 60.0 or v_fact < 90.0 or v_fact > 240.0) and dt_h > 0.2:
                    # Уехала далеко по направлению/скорости -> удаляем ложную метку
                    self.tracks.pop(matched_idx)

        # Завязываем новую голубую трассу, если в сообщении указано направление движения
        course = extract_course(raw_text, lat, lon, locations, self.geo_db)
        if course is not None:
            spd = self.wind.get_ground_speed(lat, lon, course, 150.0)
            self.tracks.append({
                "id": f"А-{self.seq:02d}",
                "origin_lat": lat, "origin_lon": lon, "origin_ts": post_ts,
                "start_lat": lat, "start_lon": lon, "start_ts": post_ts,
                "cur_lat": lat, "cur_lon": lon,
                "course": course, "speed": spd,
                "last_confirm_ts": post_ts, "max_km": 220.0,
                "auto": True
            })
            self.seq += 1

    def export_targets(self, now_ts):
        self.cleanup(now_ts)
        out = []
        for tr in self.tracks:
            out.append({
                "id": tr["id"],
                "start_lat": round(tr["start_lat"], 5),
                "start_lon": round(tr["start_lon"], 5),
                "course": tr["course"],
                "speed": tr["speed"],
                "start_ts": round(tr["start_ts"], 1),
                "max_km": tr["max_km"],
                "auto": True
            })
        return out
