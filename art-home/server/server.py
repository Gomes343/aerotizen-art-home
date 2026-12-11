"""Art Home server — artworks, weather, app row, cameras and detection alerts for the TV, over the LAN.

The TV package asks `/api/home` and loads images from `/art/`. If this server is down, the TV keeps a
clock, the bundled artwork and its last app row. Python standard library only.

    ART_HOME_CONFIG=config.json HA_TOKEN=... python3 server.py
    GET  /api/home              → works, weather, apps, cameras, energy, alerts settings
    GET  /api/alerts?since=<n>  → new Frigate detections for the pop-up (since=-1: none of the past)
    GET  /art/<file>.jpg
    GET  /app/...               → the built TV package, to preview it in a desktop browser
    GET  /demo/<file>.jpg       → placeholder camera frames (demo mode, for screenshots)
    GET  /healthz
    POST /api/turn-off?idle_min=<n>[&dry_run=1] → the TV ASKS; this server checks and decides
    GET  /photos                → the phone page to pick photos from Google Photos (photos.py)
    GET  /photos/<file>         → a downloaded photo; /photos/thumbs/<file> its thumbnail
    GET  /api/photos            → set-up state, the photos and the picking job
    POST /api/photos/pick | /api/photos/delete?id=<id> | /api/photos/disconnect   (header X-Art-Home: 1)
    POST /api/photos/display?tv=<name>&mode=photos|art|auto → the switch: only photos, only artworks or
                                the config's mix (header X-Art-Home: 1); the TV follows on its next /api/home

Several TVs: list them in `tvs` (each with its `ip`); a TV may set its own apps, energy and art.
"""

import http.server
import json
import mimetypes
import os
import pathlib
import threading
import time
import urllib.parse
import urllib.request

import photos

HERE = pathlib.Path(__file__).resolve().parent
CONFIG = pathlib.Path(os.environ.get("ART_HOME_CONFIG", HERE / "config.json"))
ART = pathlib.Path(os.environ.get("ART_HOME_ART", HERE / "art"))
APP = pathlib.Path(os.environ.get("ART_HOME_APP", HERE.parent / "dist" / "package"))
DEMO = HERE / "demo"
HA_TOKEN = os.environ.get("HA_TOKEN")
WEATHER_TTL = 600

CONDITIONS = {
    "en": {
        "clear-night": "Clear",
        "cloudy": "Cloudy",
        "exceptional": "Unusual weather",
        "fog": "Fog",
        "hail": "Hail",
        "lightning": "Lightning",
        "lightning-rainy": "Thunderstorm",
        "partlycloudy": "Partly cloudy",
        "pouring": "Heavy rain",
        "rainy": "Rain",
        "snowy": "Snow",
        "snowy-rainy": "Sleet",
        "sunny": "Sunny",
        "windy": "Windy",
        "windy-variant": "Windy",
    },
    "pt-BR": {
        "clear-night": "Céu limpo",
        "cloudy": "Nublado",
        "exceptional": "Tempo incomum",
        "fog": "Neblina",
        "hail": "Granizo",
        "lightning": "Raios",
        "lightning-rainy": "Tempestade",
        "partlycloudy": "Parcialmente nublado",
        "pouring": "Chuva forte",
        "rainy": "Chuva",
        "snowy": "Neve",
        "snowy-rainy": "Chuva e neve",
        "sunny": "Ensolarado",
        "windy": "Vento",
        "windy-variant": "Vento",
    },
}


def config():
    return json.loads(CONFIG.read_text()) if CONFIG.exists() else {}


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def ha_call(cfg, method, path, body=None):
    url = cfg.get("home_assistant", {}).get("url")
    if not url or not HA_TOKEN:
        raise RuntimeError("Home Assistant url or HA_TOKEN missing")
    req = urllib.request.Request(
        f"{url}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.load(r)


# ---------------------------------------------------------------- weather (from a Home Assistant entity)
_weather = {"at": 0.0, "data": None}
_weather_lock = threading.Lock()


def weather(cfg):
    """Reads the weather entity; cached 10 min.

    A failure keeps the last good value (or None: the TV hides the weather)."""
    entity = cfg.get("home_assistant", {}).get("weather_entity")
    if not entity:
        return None
    with _weather_lock:
        if time.time() - _weather["at"] < WEATHER_TTL:
            return _weather["data"]
        _weather["at"] = time.time()
        try:
            s = ha_call(cfg, "GET", f"/api/states/{entity}")
            if s.get("state") not in (None, "unavailable", "unknown"):
                texts = CONDITIONS.get(cfg.get("locale", "en"), CONDITIONS["en"])
                _weather["data"] = {
                    "state": s["state"],
                    "text": texts.get(s["state"], s["state"]),
                    "temperature": s.get("attributes", {}).get("temperature"),
                }
        except Exception as e:
            log(f"weather: Home Assistant unreachable ({e.__class__.__name__}); keeping the last value")
        return _weather["data"]


# ---------------------------------------------------------------- artworks
_works_error = None  # why the catalog could not be read, for /healthz; None when it reads fine


def works():
    """The artworks for the TV. An unreadable catalog means no artworks, never a failed /api/home."""
    global _works_error
    cat = ART / "catalog.json"
    try:
        items = json.loads(cat.read_text()) if cat.exists() else []
        if not isinstance(items, list):
            raise ValueError("catalog.json is not a list")
    except (OSError, ValueError) as e:
        msg = f"art: {cat} unreadable ({e.__class__.__name__}: {e}), showing no artworks"
        if msg != _works_error:
            log(msg)
        _works_error = msg
        return []
    _works_error = None
    items = [w for w in items if isinstance(w, dict) and isinstance(w.get("file"), str) and w["file"]]
    items = [w for w in items if (ART / w["file"]).is_file()]  # catalog order: the TV shuffles (app.js)
    keep = ("id", "title", "artist", "date", "museum", "file", "width", "height", "color")
    return [{k: w.get(k) for k in keep} for w in items]


def cameras(cfg):
    c = cfg.get("cameras", {})
    if cfg.get("demo"):
        names = ["Front door", "Garden", "Backyard", "Driveway", "Side gate"]
        return {
            "frigate_url": "",
            "go2rtc_url": "",
            "list": [
                {
                    "name": n,
                    "frigate": f"demo{i}",
                    "stream": "",
                    "sub": "",
                    "snapshot_url": f"/demo/cam{i}.jpg",
                }
                for i, n in enumerate(names, 1)
            ],
        }
    return {
        "frigate_url": c.get("frigate_url", ""),
        "go2rtc_url": c.get("go2rtc_url", ""),
        "list": c.get("list", []),
    }


# ---------------------------------------------------------------- detection alerts (Frigate events)
class Alerts:
    """Reads Frigate's /api/events with TV rules from config → alerts. The TV asks by sequence number;
    when it opens it gets only the current number, never the past."""

    def _fail(self, msg):
        if msg != self.error:  # log each new failure once, not every 2 s
            log(f"alerts: {msg}")
        self.error = msg

    def __init__(self):
        self.seq = 0
        self.items = []  # last 30, each with "seq"
        self.seen = {}  # event id → when seen
        self.last_per_cam = {}  # (camera, label) → when announced (minimum interval)
        self.error = None
        self.lock = threading.Lock()

    def step(self, cfg):
        a = cfg.get("alerts", {})
        frigate = cfg.get("cameras", {}).get("frigate_url")
        if not frigate:
            return
        cams = set(a.get("cameras") or [c.get("frigate") for c in cfg.get("cameras", {}).get("list", [])])
        labels = set(a.get("labels", ["person", "car", "dog", "cat"]))
        minimum = float(a.get("min_score", 0.7))
        interval = float(a.get("interval_s", 60))
        now = time.time()
        q = urllib.parse.urlencode({"after": int(now - 90), "limit": 25, "include_thumbnails": 0})
        try:
            with urllib.request.urlopen(f"{frigate}/api/events?{q}", timeout=5) as r:
                events = json.load(r)
            if self.error:
                log("alerts: Frigate is back")
            self.error = None
        except Exception as e:
            self._fail(f"Frigate unreachable ({e.__class__.__name__})")
            return
        for e in sorted(events, key=lambda x: x.get("start_time") or 0):
            eid = e.get("id")
            if not eid or eid in self.seen:
                continue
            d = e.get("data") or {}
            score = max(d.get("top_score") or 0, d.get("score") or 0, e.get("top_score") or 0)
            if e.get("camera") not in cams or e.get("label") not in labels or score < minimum:
                continue  # not marked as seen: the score may rise while the event runs
            self.seen[eid] = now
            key = (e["camera"], e["label"])
            if now - self.last_per_cam.get(key, 0) < interval:
                continue
            self.last_per_cam[key] = now
            with self.lock:
                self.seq += 1
                self.items.append(
                    {
                        "seq": self.seq,
                        "id": eid,
                        "camera": e["camera"],
                        "label": e["label"],
                        "who": e.get("sub_label") if isinstance(e.get("sub_label"), str) else None,
                        "score": round(score, 2),
                        "start": e.get("start_time"),
                        "photo": f"{frigate}/api/events/{eid}/snapshot.jpg?crop=1&h=400",
                        "thumbnail": f"{frigate}/api/events/{eid}/thumbnail.jpg",
                    }
                )
                self.items = self.items[-30:]
            log(f"alert: {e['label']} on {e['camera']} ({score:.2f})")
        for eid, when in list(self.seen.items()):
            if now - when > 600:
                del self.seen[eid]

    def since(self, n):
        with self.lock:
            if n < 0:
                return {"seq": self.seq, "alerts": []}
            return {"seq": self.seq, "alerts": [x for x in self.items if x["seq"] > n]}

    def run(self):
        while True:
            cfg = config()
            if cfg.get("alerts", {}).get("enabled", True) and not cfg.get("demo"):
                try:
                    self.step(cfg)
                except Exception as e:
                    self._fail(f"{e.__class__.__name__}: {e}")
            time.sleep(cfg.get("alerts", {}).get("poll_s", 2))


ALERTS = Alerts()


# ---------------------------------------------------------------- one server, several TVs
PER_TV = ("apps", "energy", "art", "photos")  # what a TV entry may set for itself


def tvs(cfg):
    """The TVs this server knows: the `tvs` list, or the single `tv` of a one-TV config."""
    if "tvs" in cfg:
        return cfg["tvs"] or []
    return [cfg["tv"]] if cfg.get("tv") else []


def tv_for(cfg, client_ip):
    """Which TV is asking, by its address. A single TV without an `ip` answers for any client."""
    known = tvs(cfg)
    for tv in known:
        if tv.get("ip") == client_ip:
            return tv
    if len(known) == 1 and not known[0].get("ip"):
        return known[0]
    return None


def for_tv(cfg, client_ip):
    """The config as one TV sees it: its own apps/energy/art replace the shared ones."""
    tv = tv_for(cfg, client_ip) or {}
    return {**cfg, **{k: tv[k] for k in PER_TV if k in tv}}


# A TV is known by its address, so a TV whose address changed (no reservation in the router) quietly
# becomes a stranger: shared settings instead of its own, and no turning off at night. Say so in the
# log, once per address and kind, so it can be found (a desktop preview shows up here too, harmlessly).
_strangers = set()
_strangers_lock = threading.Lock()


def note_stranger(kind, client_ip, msg):
    with _strangers_lock:
        if (kind, client_ip) in _strangers:
            return
        _strangers.add((kind, client_ip))
    log(msg)


def photo_every(ph):
    """Every Nth picture is a photo (1 = photos only); 0 = photos off for this TV or a bad value."""
    if not ph.get("enabled"):
        return 0
    try:
        return max(1, int(ph.get("every", 2)))
    except (TypeError, ValueError):
        return 0


# ------------------------------------------------------------- what a TV shows: the switch on the phone page
# "photos" = only photos, "art" = only artworks; no choice = what the config says (the mix of `every`).
# Kept in the data folder (writable), never in the config (read-only in Docker). A TV without photos
# yet keeps showing artworks: the TV falls back on its own when the photo list is empty.
MODES = ("photos", "art")
_display_lock = threading.Lock()


def _display_file():
    return photos.DATA / "display.json"


def tv_key(tv):
    """A TV is switched by its name, or its address when it has none."""
    return str(tv.get("name") or tv.get("ip") or "tv")


def display_modes():
    try:
        d = json.loads(_display_file().read_text())
        return {k: v for k, v in d.items() if v in MODES} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def set_display(key, mode):
    """Sets (or with mode "auto" clears) the switch of one TV. Returns the new modes."""
    if mode not in (*MODES, "auto"):
        raise ValueError(f"mode must be one of {', '.join((*MODES, 'auto'))}")
    with _display_lock:
        d = display_modes()
        if mode == "auto":
            d.pop(key, None)
        else:
            d[key] = mode
        f = _display_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1))
        os.replace(tmp, f)
    log(f"display: {key} → {mode}")
    return d


def display_state(cfg):
    """The phone page's view: each TV with its switch and what it shows without one."""
    modes = display_modes()
    out = []
    for tv in tvs(cfg):
        k = tv_key(tv)
        every = photo_every({**cfg, **{x: tv[x] for x in PER_TV if x in tv}}.get("photos", {}))
        out.append({"key": k, "name": tv.get("name") or k, "mode": modes.get(k, "auto"), "every": every})
    return out


def every_for(cfg, tv):
    """Every Nth picture is a photo for this TV: the switch first, then the config."""
    mode = display_modes().get(tv_key(tv)) if tv else None
    if mode == "photos":
        return 1
    if mode == "art":
        return 0
    return photo_every(cfg.get("photos", {}))


# ---------------------------------------------------------------- turning the TV off (energy saving)
_last_off = {}  # media player → when it was last turned off


def in_window(win, h):
    try:
        a, b = (int(x) for x in str(win).split("-"))
    except ValueError:
        return False
    return a <= h < b if a <= b else (h >= a or h < b)


def turn_off(idle_min, client_ip=None, dry_run=False):
    """The TV only asks; this decides: option on, the request came from that TV (a desktop preview left
    open never turns a TV off), night window (SERVER clock — run it in your timezone), at most once per
    10 min per TV. `dry_run` checks everything and does NOT turn off: test only with it."""
    cfg = config()
    tv = tv_for(cfg, client_ip)
    e = for_tv(cfg, client_ip).get("energy", {})
    if not e.get("turn_off", False):
        return {"turned_off": False, "reason": "energy.turn_off is disabled"}
    if tv is None:
        note_stranger(
            "turn-off",
            client_ip,
            f"energy: turn-off refused, {client_ip} is not a TV in the config (did a TV change address?)",
        )
        return {"turned_off": False, "reason": f"{client_ip} is not a TV in the config"}
    if not in_window(e.get("night", "23-7"), time.localtime().tm_hour):
        return {
            "turned_off": False,
            "reason": "outside the night window",
            "local_time": time.strftime("%H:%M"),
        }
    entity = tv.get("ha_media_player")
    if not entity:
        return {"turned_off": False, "reason": "ha_media_player is not set for this TV"}
    if time.time() - _last_off.get(entity, 0) < 600:
        return {"turned_off": False, "reason": "already asked less than 10 min ago"}
    if dry_run:
        return {
            "turned_off": False,
            "reason": "dry run: would turn off now",
            "local_time": time.strftime("%H:%M"),
        }
    _last_off[entity] = time.time()
    ha_call(cfg, "POST", "/api/services/media_player/turn_off", {"entity_id": entity})
    log(f"energy: {tv.get('name') or entity} turned off (idle {idle_min} min at night)")
    return {"turned_off": True}


# ---------------------------------------------------------------- HTTP
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # CORS only where the TV (its own origin) needs it. What only the phone page reads is
    # same-origin and goes without it, or any page open in a browser at home could read the
    # list of family photos and download them.
    def _json(self, data, status=200, cors=True):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, base, rel, cache, cors=True):
        target = (base / rel).resolve()
        if base.resolve() not in target.parents or not target.is_file():
            self.send_error(404)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _query(self):
        return urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        cfg = config()
        if path == "/healthz":
            n = len(works())
            self._json(
                {
                    "ok": n > 0,
                    "works": n,
                    "art_error": _works_error,
                    "photos": len(photos.catalog()),
                    "alerts": {"seq": ALERTS.seq, "error": ALERTS.error},
                }
            )
        elif path == "/api/home":
            ip = self.client_address[0]
            if tv_for(cfg, ip) is None and tvs(cfg):
                note_stranger(
                    "home",
                    ip,
                    f"home: {ip} is not a TV in the config, it gets the shared settings "
                    "(did a TV change address?)",
                )
            tv = tv_for(cfg, ip)
            cfg = for_tv(cfg, ip)
            demo_weather = {"state": "partlycloudy", "text": "Partly cloudy", "temperature": 21}
            ph = cfg.get("photos", {})
            every = every_for(cfg, tv)
            self._json(
                {
                    "works": works(),
                    "photos": photos.items() if every else [],
                    "photos_every": every,
                    "photos_date": ph.get("show_date", True),
                    "photos_mosaic": ph.get("mosaic", True) is not False,
                    "weather": demo_weather if cfg.get("demo") else weather(cfg),
                    "apps": cfg.get("apps", []),
                    "cameras": cameras(cfg),
                    "energy": cfg.get("energy", {}),
                    "alerts": cfg.get("alerts", {}),
                    "rotate_s": cfg.get("art", {}).get("rotate_s", 90),
                    "frame_after_s": cfg.get("art", {}).get("frame_after_s", 20),
                }
            )
        elif path == "/api/alerts":
            try:
                n = int(self._query().get("since", ["-1"])[0])
            except ValueError:
                n = -1
            self._json(ALERTS.since(n))
        elif path.startswith("/art/"):
            self._file(ART, path[len("/art/") :], "public, max-age=604800")
        elif path == "/photos":
            self._file(HERE, "photos.html", "no-store")
        elif (
            path.startswith("/photos/thumbs/") and pathlib.Path(path).suffix.lower() in photos.TYPES.values()
        ):
            # only the phone page shows thumbnails
            self._file(photos.DATA / "photos", path[len("/photos/") :], "public, max-age=604800", cors=False)
        elif path.startswith("/photos/") and pathlib.Path(path).suffix.lower() in photos.TYPES.values():
            # the TV needs CORS here: it averages the photo's colour in a canvas
            self._file(photos.DATA / "photos", path[len("/photos/") :], "public, max-age=604800")
        elif path == "/api/photos":
            self._json(
                {**photos.status(), "locale": cfg.get("locale", "en"), "display": display_state(cfg)},
                cors=False,
            )
        elif path.startswith("/demo/"):
            self._file(DEMO, path[len("/demo/") :], "no-store")
        elif path in ("/", "/app"):
            self.send_response(302)
            self.send_header("Location", "/app/index.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path.startswith("/app/"):
            self._file(APP, path[len("/app/") :], "no-store")
        else:
            self.send_error(404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/turn-off":
            q = self._query()
            try:
                idle = q.get("idle_min", ["?"])[0]
                dry = q.get("dry_run") == ["1"]
                self._json(turn_off(idle, client_ip=self.client_address[0], dry_run=dry))
            except Exception as e:
                self._json({"turned_off": False, "reason": e.__class__.__name__}, 502)
            return
        if path.startswith("/api/photos/"):
            self._photos_post(path)
            return
        self.send_error(404)

    def _photos_post(self, path):
        # a custom header makes a cross-site form or fetch from another page impossible without a
        # CORS preflight, which this server never answers
        if self.headers.get("X-Art-Home") != "1":
            self._json({"error": "missing X-Art-Home header"}, 403, cors=False)
            return
        try:
            if path == "/api/photos/display":
                q = self._query()
                key, mode = q.get("tv", [""])[0], q.get("mode", [""])[0]
                if key not in [tv_key(tv) for tv in tvs(config())]:
                    self._json({"error": f"no TV called {key!r}"}, 404, cors=False)
                    return
                try:
                    set_display(key, mode)
                except ValueError as e:
                    self._json({"error": str(e)}, 400, cors=False)
                    return
                self._json({"display": display_state(config())}, cors=False)
            elif path == "/api/photos/pick":
                job = photos.PICKER.start(config().get("photos", {}).get("max_pick", 0))
                self._json({k: v for k, v in job.items() if k != "session"}, cors=False)
            elif path == "/api/photos/delete":
                self._json({"deleted": photos.delete(self._query().get("id", [""])[0])}, cors=False)
            elif path == "/api/photos/disconnect":
                self._json({"signed_out": photos.logout()}, cors=False)
            else:
                self.send_error(404)
        except photos.NotConnected as e:
            self._json({"error": str(e)}, 409, cors=False)
        except Exception as e:
            self._json({"error": f"{e.__class__.__name__}: {e}"}, 502, cors=False)

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    port = int(config().get("server", {}).get("port", 8895))
    log(f"art-home server on 0.0.0.0:{port} (config {CONFIG}, art {ART})")
    threading.Thread(target=ALERTS.run, name="alerts", daemon=True).start()
    photos.PICKER.resume()  # a pick cut by a restart goes on
    http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
