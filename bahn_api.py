import re
import time
from datetime import datetime, timezone
import requests
from flask import Flask, jsonify, render_template_string

app = Flask(__name__)

# Optionaler Demo-Modus (None = echte Live-Daten, 0/1/2 = manueller Override)
simulated_status = None

# Fahrplandaten 10 s cachen (schont Bahn-APIs), Restsekunden werden aber jede Sekunde live berechnet
CACHE_TTL_SECONDS = 10
_cached_deps = None
_cached_at = 0.0

# Ziele, die den Bahnuebergang Gustav-Schwab-Strasse tatsaechlich passieren
SOUTH_TARGETS = ("konstanz", "kreuzlingen", "weinfelden", "romanshorn", "zürich", "biel")
NORTH_TARGETS = ("petershausen", "wollmatingen", "radolfzell", "singen", "engen", "offenburg", "karlsruhe", "stuttgart", "strasbourg")

def parse_iso(ts_str):
    if not ts_str:
        return None
    ts_str = ts_str.strip().replace("Z", "+00:00")
    ts_str = re.sub(r'([+-]\d{2})(\d{2})$', r'\1:\2', ts_str)
    return datetime.fromisoformat(ts_str)

def format_time_diff(total_seconds):
    sec_rounded = int(round(abs(total_seconds)))
    mins, secs = divmod(sec_rounded, 60)
    prefix = "in" if total_seconds >= 0 else "vor"
    if mins > 0:
        return f"{prefix} {mins} min {secs} s"
    return f"{prefix} {secs} s"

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
    global _cached_deps, _cached_at
    now_mono = time.monotonic()
    if _cached_deps is not None and (now_mono - _cached_at) < CACHE_TTL_SECONDS:
        return _cached_deps

    deps_ph, src1 = get_departures("8003402", "Konstanz-Petershausen")
    deps_kn, _ = get_departures("8003400", "Konstanz")
    _cached_deps = (deps_ph, deps_kn, src1)
    _cached_at = now_mono
    return _cached_deps

def evaluate_crossing():
    if simulated_status is not None:
        labels = {0: "FREI", 1: "KNAPP", 2: "WARTEN"}
        return {
            "status": simulated_status,
            "label": labels[simulated_status],
            "reason": "Manueller Demo-Modus aktiv",
            "train_prefix": None,
            "seconds_diff": None,
            "source": "simulation"
        }

    now = datetime.now(timezone.utc)
    best_status = 0
    reason = "Kein Zug im Korridor"
    train_prefix = None
    seconds_diff = None

    try:
        deps_ph, deps_kn, source_used = get_cached_corridor_data()

        # 1. Petershausen (8003402) -> Zuege Richtung Sueden (Konstanz/CH)
        for d in deps_ph:
            if any(t in d["direction"] for t in SOUTH_TARGETS):
                diff_sec = (d["when"] - now).total_seconds()
                mins = diff_sec / 60.0
                time_text = format_time_diff(diff_sec)

                if -1.0 <= mins <= 1.5:
                    return {
                        "status": 2,
                        "label": "WARTEN",
                        "reason": f"{d['line']} ab Petershausen ({time_text})",
                        "train_prefix": f"{d['line']} ab Petershausen",
                        "seconds_diff": int(round(diff_sec)),
                        "source": source_used
                    }
                elif 1.5 < mins <= 4.5 and best_status < 1:
                    best_status = 1
                    train_prefix = f"{d['line']} ab Petershausen"
                    seconds_diff = int(round(diff_sec))
                    reason = f"{train_prefix} ({time_text})"

        # 2. Konstanz Hbf (8003400) -> Zuege Richtung Norden (Petershausen/Singen)
        for d in deps_kn:
            if any(t in d["direction"] for t in NORTH_TARGETS):
                diff_sec = (d["when"] - now).total_seconds()
                mins = diff_sec / 60.0
                time_text = format_time_diff(diff_sec)

                if -2.5 <= mins <= 0.5:
                    return {
                        "status": 2,
                        "label": "WARTEN",
                        "reason": f"{d['line']} ab Konstanz ({time_text})",
                        "train_prefix": f"{d['line']} ab Konstanz",
                        "seconds_diff": int(round(diff_sec)),
                        "source": source_used
                    }
                elif 0.5 < mins <= 3.5 and best_status < 1:
                    best_status = 1
                    train_prefix = f"{d['line']} ab Konstanz"
                    seconds_diff = int(round(diff_sec))
                    reason = f"{train_prefix} ({time_text})"

    except Exception as e:
        return {
            "status": 1,
            "label": "KNAPP",
            "reason": f"API-Fallback ({type(e).__name__})",
            "train_prefix": None,
            "seconds_diff": None,
            "source": "error"
        }

    return {
        "status": best_status,
        "label": "KNAPP" if best_status == 1 else "FREI",
        "reason": reason,
        "train_prefix": train_prefix,
        "seconds_diff": seconds_diff,
        "source": source_used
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
    <html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
      body{font-family:-apple-system,sans-serif;max-width:520px;margin:40px auto;padding:0 20px;}
      .btn{display:inline-block;padding:10px 16px;margin:6px 4px;border-radius:8px;border:none;color:#fff;font-weight:600;font-size:15px;cursor:pointer;}
    </style></head><body>
    <h2>Andreaskreuz-API (Gustav-Schwab-Str.)</h2>
    <p><strong>Status:</strong> <span id="statusText">{{ data.status }} ({{ data.label }})</span></p>
    <p><strong>Grund:</strong> <span id="reasonText">{{ data.reason }}</span></p>
    <p><strong>Quelle:</strong> <span id="sourceText">{{ data.source }}</span></p>
    <hr>
    <p>Demo-Steuerung (überschreibt Live-Daten):</p>
    <button class="btn" style="background:#16a34a" onclick="setMode('0')">0: FREI</button>
    <button class="btn" style="background:#ca8a04" onclick="setMode('1')">1: KNAPP</button>
    <button class="btn" style="background:#dc2626" onclick="setMode('2')">2: WARTEN</button>
    <button class="btn" style="background:#4b5563" onclick="setMode('off')">Live-Modus</button>

    <script>
      let state = {{ data | tojson }};

      function formatTimeDiff(totalSeconds) {
        const absSec = Math.round(Math.abs(totalSeconds));
        const mins = Math.floor(absSec / 60);
        const secs = absSec % 60;
        const prefix = totalSeconds >= 0 ? "in" : "vor";
        return mins > 0 ? `${prefix} ${mins} min ${secs} s` : `${prefix} ${secs} s`;
      }

      function renderUI() {
        document.getElementById("statusText").textContent = `${state.status} (${state.label})`;
        document.getElementById("sourceText").textContent = state.source;
        if (state.train_prefix && state.seconds_diff !== null) {
          document.getElementById("reasonText").textContent = `${state.train_prefix} (${formatTimeDiff(state.seconds_diff)})`;
        } else {
          document.getElementById("reasonText").textContent = state.reason;
        }
      }

      async function syncStatus() {
        try {
          const res = await fetch("/status");
          if (res.ok) {
            state = await res.json();
            renderUI();
          }
        } catch (e) {}
      }

      async function setMode(mode) {
        try {
          const res = await fetch(`/simulate/${mode}`);
          if (res.ok) {
            state = await res.json();
            renderUI();
          }
        } catch (e) {}
      }

      // Jede Sekunde lokal herunterzaehlen
      setInterval(() => {
        if (state.seconds_diff !== null) {
          state.seconds_diff -= 1;
          renderUI();
        }
      }, 1000);

      // Alle 3 Sekunden lautlos mit dem Server abgleichen
      setInterval(syncStatus, 3000);
    </script>
    </body></html>
    """
    return render_template_string(html, data=data)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5050)
