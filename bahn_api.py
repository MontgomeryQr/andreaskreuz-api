import re
import time
from datetime import datetime, timezone
import requests
from flask import Flask, jsonify, render_template_string

app = Flask(__name__)

# Optionaler Demo-Modus (None = echte Live-Daten, 0/1/2 = manueller Override)
simulated_status = None

# Cache speichert die abgerufenen Abfahrtszeiten 10 Sekunden lang (verhindert Rate-Limits)
CACHE_TTL_SECONDS = 10
_cached_departures = None
_cached_at = 0.0
_cached_source = "live"

# Ziele, die den Bahnuebergang Gustav-Schwab-Strasse tatsaechlich passieren
SOUTH_TARGETS = ("konstanz", "kreuzlingen", "weinfelden", "romanshorn", "zürich", "biel")
NORTH_TARGETS = ("petershausen", "wollmatingen", "radolfzell", "singen", "engen", "offenburg", "karlsruhe", "stuttgart", "strasbourg")

def parse_iso(ts_str):
    if not ts_str:
        return None
    ts_str = ts_str.strip().replace("Z", "+00:00")
    ts_str = re.sub(r'([+-]\d{2})(\d{2})$', r'\1:\2', ts_str)
    return datetime.fromisoformat(ts_str)

def format_time_diff(mins_float):
    total_sec = int(round(mins_float * 60))
    if total_sec == 0:
        return "jetzt (0 s)"

    prefix = "in " if total_sec > 0 else "vor "
    abs_sec = abs(total_sec)
    m, s = divmod(abs_sec, 60)

    if m > 0 and s > 0:
        return f"{prefix}{m} min {s} s"
    elif m > 0:
        return f"{prefix}{m} min"
    else:
        return f"{prefix}{s} s"

def fetch_db_rest(stop_id):
    url = f"https://v6.db.transport.rest/stops/{stop_id}/departures?duration=15&results=12"
    r = requests.get(url, timeout=3)
    r.raise_for_status()
    items = []
    for d in r.json().get("departures", []):
        if d.get("cancelled"):
            continue
        when = parse_iso(d.get("when") or d.get("plannedWhen"))
        direction = (d.get("direction") or "").lower()
        line = (d.get("line") or {}).get("name", "Zug")
        if when:
            items.append({"when": when, "direction": direction, "line": line})
    return items

def fetch_opendata_ch(station_name):
    url = f"https://transport.opendata.ch/v1/stationboard?station={station_name}&limit=10"
    r = requests.get(url, timeout=3)
    r.raise_for_status()
    items = []
    for entry in r.json().get("stationboard", []):
        stop = entry.get("stop") or {}
        when = parse_iso(stop.get("departure"))
        direction = (entry.get("to") or "").lower()
        line = f"{entry.get('category', '')}{entry.get('number', '')}".strip() or "Zug"
        if when:
            items.append({"when": when, "direction": direction, "line": line})
    return items

def get_departures(stop_id, fallback_name):
    try:
        return fetch_db_rest(stop_id), "db.transport.rest"
    except Exception:
        return fetch_opendata_ch(fallback_name), "opendata.ch"

def get_cached_corridor_data():
    global _cached_departures, _cached_at, _cached_source
    now_mono = time.monotonic()

    if _cached_departures is None or (now_mono - _cached_at) >= CACHE_TTL_SECONDS:
        deps_ph, src1 = get_departures("8003402", "Konstanz-Petershausen")
        deps_kn, _ = get_departures("8003400", "Konstanz")
        _cached_departures = (deps_ph, deps_kn)
        _cached_source = src1
        _cached_at = now_mono

    return _cached_departures[0], _cached_departures[1], _cached_source

def evaluate_crossing():
    if simulated_status is not None:
        labels = {0: "FREI", 1: "KNAPP", 2: "WARTEN"}
        return {
            "status": simulated_status,
            "label": labels[simulated_status],
            "reason": "Manueller Demo-Modus aktiv",
            "source": "simulation",
            "secs_left": None,
            "prefix": ""
        }

    now = datetime.now(timezone.utc)
    best_status = 0
    reason = "Kein Zug im Korridor"
    best_secs = None
    best_prefix = ""

    try:
        deps_ph, deps_kn, source_used = get_cached_corridor_data()

        # 1. Petershausen (8003402) -> Zuege Richtung Sueden (Konstanz/CH)
        for d in deps_ph:
            if any(t in d["direction"] for t in SOUTH_TARGETS):
                mins = (d["when"] - now).total_seconds() / 60.0
                if -1.0 <= mins <= 1.5:
                    return {
                        "status": 2,
                        "label": "WARTEN",
                        "reason": f"{d['line']} ab Petershausen ({format_time_diff(mins)})",
                        "source": source_used,
                        "secs_left": int(round((d["when"] - now).total_seconds())),
                        "prefix": f"{d['line']} ab Petershausen"
                    }
                elif 1.5 < mins <= 2.25 and best_status < 1:
                    best_status = 1
                    best_secs = int(round((d["when"] - now).total_seconds()))
                    best_prefix = f"{d['line']} ab Petershausen"
                    reason = f"{best_prefix} {format_time_diff(mins)}"

        # 2. Konstanz Hbf (8003400) -> Zuege Richtung Norden (Petershausen/Singen)
        for d in deps_kn:
            if any(t in d["direction"] for t in NORTH_TARGETS):
                mins = (d["when"] - now).total_seconds() / 60.0
                if -2.5 <= mins <= 0.5:
                    return {
                        "status": 2,
                        "label": "WARTEN",
                        "reason": f"{d['line']} ab Konstanz ({format_time_diff(mins)})",
                        "source": source_used,
                        "secs_left": int(round((d["when"] - now).total_seconds())),
                        "prefix": f"{d['line']} ab Konstanz"
                    }
                elif 0.5 < mins <= 1.25 and best_status < 1:
                    best_status = 1
                    best_secs = int(round((d["when"] - now).total_seconds()))
                    best_prefix = f"{d['line']} ab Konstanz"
                    reason = f"{best_prefix} {format_time_diff(mins)}"

    except Exception as e:
        return {
            "status": 1,
            "label": "KNAPP",
            "reason": f"API-Fallback ({type(e).__name__})",
            "source": "error",
            "secs_left": None,
            "prefix": ""
        }

    return {
        "status": best_status,
        "label": "KNAPP" if best_status == 1 else "FREI",
        "reason": reason,
        "source": source_used,
        "secs_left": best_secs,
        "prefix": best_prefix
    }

@app.route("/status")
def status_endpoint():
    return jsonify(evaluate_crossing())

@app.route("/simulate/<mode>")
def simulate(mode):
    global simulated_status, _cached_at
    if mode in ("0", "1", "2"):
        simulated_status = int(mode)
    else:
        simulated_status = None
        _cached_at = 0.0
    return jsonify(evaluate_crossing())

@app.route("/")
def dashboard():
    data = evaluate_crossing()
    html = """
    <!doctype html>
    <html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
      body{font-family:-apple-system,sans-serif;max-width:520px;margin:40px auto;padding:0 20px;line-height:1.5;}
      .btn{display:inline-block;padding:10px 16px;margin:6px 4px;border-radius:8px;text-decoration:none;color:#fff;font-weight:600;border:none;cursor:pointer;font-size:15px;}
    </style></head><body>
    <h2>Andreaskreuz-API (Gustav-Schwab-Str.)</h2>
    <p><strong>Status:</strong> <span id="st">{{ data.status }} ({{ data.label }})</span></p>
    <p><strong>Grund:</strong> <span id="rs">{{ data.reason }}</span></p>
    <p><strong>Quelle:</strong> <span id="src">{{ data.source }}</span></p>
    <hr>
    <p>Demo-Steuerung (überschreibt Live-Daten):</p>
    <button class="btn" style="background:#16a34a" onclick="setSim('0')">0: FREI</button>
    <button class="btn" style="background:#ca8a04" onclick="setSim('1')">1: KNAPP</button>
    <button class="btn" style="background:#dc2626" onclick="setSim('2')">2: WARTEN</button>
    <button class="btn" style="background:#4b5563" onclick="setSim('off')">Live-Modus</button>

    <script>
      let currentData = {{ data | tojson }};

      function fmtSecs(sec) {
        if (sec === 0) return "jetzt (0 s)";
        const prefix = sec > 0 ? "in " : "vor ";
        const abs = Math.abs(sec);
        const m = Math.floor(abs / 60);
        const s = abs % 60;
        if (m > 0 && s > 0) return `${prefix}${m} min ${s} s`;
        if (m > 0) return `${prefix}${m} min`;
        return `${prefix}${s} s`;
      }

      function renderUI() {
        document.getElementById("st").textContent = `${currentData.status} (${currentData.label})`;
        document.getElementById("src").textContent = currentData.source;
        if (currentData.secs_left !== null && currentData.prefix) {
          const t = fmtSecs(currentData.secs_left);
          document.getElementById("rs").textContent =
            currentData.status === 2 ? `${currentData.prefix} (${t})` : `${currentData.prefix} ${t}`;
        } else {
          document.getElementById("rs").textContent = currentData.reason;
        }
      }

      async function pollStatus() {
        try {
          const res = await fetch("/status");
          currentData = await res.json();
          renderUI();
        } catch (e) {}
      }

      async function setSim(mode) {
        const res = await fetch(`/simulate/${mode}`);
        currentData = await res.json();
        renderUI();
      }

      setInterval(() => {
        if (currentData.secs_left !== null) {
          currentData.secs_left -= 1;
          renderUI();
        }
      }, 1000);

      setInterval(pollStatus, 3000);
    </script>
    </body></html>
    """
    return render_template_string(html, data=data)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5050)
