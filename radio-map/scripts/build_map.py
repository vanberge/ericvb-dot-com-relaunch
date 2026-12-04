#!/usr/bin/env python3
"""
KF8GNZ Live World Contacts Map Builder (Zero External Python Dependencies!)
---------------------------------------------------------------------------
Single-source build script for GitHub Pages + Blogger + QRZ.com.

Data Sources (in priority order):
  1. Live QRZ Logbook API (`https://logbook.qrz.com/api`) when `QRZ_LOGBOOK_API_KEY`
     is set in the environment (e.g., via GitHub Actions Secrets). Uses paginated
     `ACTION=FETCH` (`AFTERLOGID` + `MAX:250`) so it scales to any logbook size.
  2. Local ADIF file at `logbook/kf8gnz.adi` (drop a fresh QRZ `.adi` export anytime).

Outputs (written to `dist/`):
  - `qso-data.json`                  : Lightweight live QSO & stats JSON (~12 KB)
  - `geo-data.json`                  : Compact Natural Earth world/lakes/US states geometry
  - `embed.js`                       : Drop-in Blogger widget script (`ericvb.com` pages & posts)
  - `index.html`                     : Full-screen interactive map + searchable QSO logbook
  - `KF8GNZ_Digital_Contacts_Map.svg`: Crisp vector world map poster
  - `KF8GNZ_Digital_Contacts_Map.png`: 2400x1350 high-res PNG poster for QRZ.com `<img>`
"""

from __future__ import annotations

import datetime as dt
import html
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
LOGBOOK_DIR = ROOT / "logbook"
ADI_PATH = LOGBOOK_DIR / "kf8gnz.adi"
GEO_PATH = ROOT / "geo" / "base_geo.json"
PAGES_ROOT = REPO_ROOT / "pages_dist"
DIST_DIR = PAGES_ROOT / "radio-map"

HOME = {
    "call": "KF8GNZ",
    "grid": "EN72cv",
    "qth": "Grandville, MI",
    "lat": 42.8962,
    "lon": -85.7561,
}

EXCLUDE_VHF_BANDS = {"2m", "1.25m", "70cm", "33cm", "23cm"}


def fetch_qrz_adif_if_configured() -> None:
    """If QRZ_LOGBOOK_API_KEY is set, pull all QSOs from QRZ Logbook API into ADI_PATH."""
    api_key = os.environ.get("QRZ_LOGBOOK_API_KEY", "").strip()
    if not api_key:
        print("[INFO] QRZ_LOGBOOK_API_KEY not set; building from local logbook/kf8gnz.adi")
        return

    print("[INFO] Fetching live logbook from QRZ.com API...")
    url = "https://logbook.qrz.com/api"
    after_id = 0
    seen_ids: set[int] = set()
    chunks: list[str] = []

    try:
        for _ in range(200):
            body = urllib.parse.urlencode(
                {
                    "KEY": api_key,
                    "ACTION": "FETCH",
                    "OPTION": f"AFTERLOGID:{after_id},MAX:250,TYPE:ADIF",
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "KF8GNZ-GitHubPages-MapSync/1.0 (KF8GNZ)",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", errors="replace")

            m_res = re.search(r"(?:^|&)(?:RESULT|STATUS)=([^&\r\n]+)", raw)
            status = m_res.group(1).strip() if m_res else ""
            if status not in ("OK", "REPLACE"):
                m_reason = re.search(r"(?:^|&)REASON=([^&\r\n]+)", raw)
                reason = m_reason.group(1).strip() if m_reason else raw[:120]
                if "no log" in reason.lower() or "count=0" in raw.lower():
                    break
                print(f"[WARN] QRZ API returned STATUS={status} ({reason}); keeping existing ADIF if no chunks.")
                break

            m_cnt = re.search(r"(?:^|&)COUNT=(\d+)", raw)
            count = int(m_cnt.group(1)) if m_cnt else 0
            if count == 0:
                break

            idx = raw.find("ADIF=")
            if idx == -1:
                break
            adif_part = raw[idx + 5 :]
            adif_decoded = html.unescape(
                urllib.parse.unquote_plus(adif_part)
                if ("%3C" in adif_part or "%3c" in adif_part)
                else adif_part
            )
            chunks.append(adif_decoded.strip())

            log_ids = [int(x) for x in re.findall(r"<app_qrzlog_logid:\d+>(\d+)", adif_decoded, flags=re.I)]
            new_ids = [lid for lid in log_ids if lid not in seen_ids]
            if not new_ids:
                break
            seen_ids.update(new_ids)
            after_id = max(log_ids)
            if count < 250:
                break

        if chunks:
            ADI_PATH.parent.mkdir(parents=True, exist_ok=True)
            header = (
                f"QRZLogbook API sync for kf8gnz\n"
                f"Records: {len(seen_ids)}\n"
                f"<ADIF_VER:5>3.1.4\n<PROGRAMID:13>KF8GNZMapSync\n<eoh>\n"
            )
            ADI_PATH.write_text(header + "\n\n".join(chunks) + "\n", encoding="utf-8")
            print(f"[OK] Synced {len(seen_ids)} QSO records from QRZ Logbook API -> {ADI_PATH.name}")
    except Exception as exc:
        print(f"[WARN] QRZ API fetch failed ({exc}); falling back to {ADI_PATH.name}")


def parse_adif(text: str) -> list[dict[str, str]]:
    eoh = re.search(r"<eoh>", text, flags=re.I)
    body = text[eoh.end() :] if eoh else text
    records: list[dict[str, str]] = []
    for raw_rec in re.split(r"<eor>", body, flags=re.I):
        fields: dict[str, str] = {}
        pos = 0
        for m in re.finditer(r"<([a-z0-9_]+):(\d+)(?::[^>]*)?>", raw_rec, flags=re.I):
            if m.start() < pos:
                continue
            tag = m.group(1).lower()
            length = int(m.group(2))
            val_start = m.end()
            fields[tag] = raw_rec[val_start : val_start + length].strip()
            pos = val_start + length
        if fields.get("call"):
            records.append(fields)
    return records


def grid_to_coords(grid: str) -> tuple[int, int, float, float] | None:
    g = grid.strip().upper()
    if len(g) < 4 or not ("A" <= g[0] <= "R" and "A" <= g[1] <= "R" and g[2].isdigit() and g[3].isdigit()):
        return None
    lon0 = (ord(g[0]) - ord("A")) * 20 - 180 + int(g[2]) * 2
    lat0 = (ord(g[1]) - ord("A")) * 10 - 90 + int(g[3]) * 1
    if len(g) >= 6 and "A" <= g[4] <= "X" and "A" <= g[5] <= "X":
        lon = lon0 + (ord(g[4]) - ord("A") + 0.5) * (2.0 / 24.0)
        lat = lat0 + (ord(g[5]) - ord("A") + 0.5) * (1.0 / 24.0)
    else:
        lon = lon0 + 1.0
        lat = lat0 + 0.5
    return int(lat0), int(lon0), round(lat, 3), round(lon, 3)


def haversine_mi_km(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[int, int]:
    r_km = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    km = 2 * r_km * math.asin(min(1.0, math.sqrt(a)))
    mi = km * 0.621371
    return max(1, round(mi)), max(1, round(km))


def gc_points(lat1: float, lon1: float, lat2: float, lon2: float, steps: int = 64) -> list[tuple[float, float]]:
    r = math.pi / 180.0
    p1, l1, p2, l2 = lat1 * r, lon1 * r, lat2 * r, lon2 * r
    v1 = (math.cos(p1) * math.cos(l1), math.cos(p1) * math.sin(l1), math.sin(p1))
    v2 = (math.cos(p2) * math.cos(l2), math.cos(p2) * math.sin(l2), math.sin(p2))
    dot = max(-1.0, min(1.0, v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]))
    om = math.acos(dot)
    if om < 1e-5:
        return [(lon1, lat1), (lon2, lat2)]
    so = math.sin(om)
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        a = math.sin((1.0 - t) * om) / so
        b = math.sin(t * om) / so
        x = a * v1[0] + b * v2[0]
        y = a * v1[1] + b * v2[1]
        z = a * v1[2] + b * v2[2]
        pts.append((math.atan2(y, x) / r, math.atan2(z, math.hypot(x, y)) / r))
    return pts


def render_poster_svg_and_png(geo: dict, qsos: list[list], stats: dict, svg_path: Path, png_path: Path) -> None:
    """Generate crisp 2400x1350 vector SVG poster and rasterize to PNG via rsvg-convert or headless Edge/Chrome."""
    W, H = 2400, 1350
    TOP_H, BOT_H = 110, 102
    MAP_Y0, MAP_Y1 = TOP_H, H - BOT_H
    MAP_H = MAP_Y1 - MAP_Y0

    lons = [q[8] for q in qsos] + [HOME["lon"]]
    lon_min = min(-142.0, min(lons) - 12.0)
    lon_max = max(56.0, max(lons) + 14.0)
    lat_min, lat_max = -55.0, 72.0

    def proj(lon: float, lat: float) -> tuple[float, float]:
        x = (lon - lon_min) / (lon_max - lon_min) * W
        y = MAP_Y0 + (lat_max - lat) / (lat_max - lat_min) * MAP_H
        return (round(x, 1), round(y, 1))

    esc = html.escape
    out: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" style="background:#090a14;font-family:\'Segoe UI\',\'DejaVu Sans\',Arial,sans-serif;">',
        f'<defs><clipPath id="mapClip"><rect x="0" y="{MAP_Y0}" width="{W}" height="{MAP_H}"/></clipPath></defs>',
        f'<rect width="{W}" height="{H}" fill="#090a14"/>',
        '<g clip-path="url(#mapClip)">',
    ]

    # Graticule
    for lon in range(-180, 181, 20):
        if lon_min <= lon <= lon_max:
            x0, y0 = proj(lon, lat_max)
            x1, y1 = proj(lon, lat_min)
            out.append(f'<line x1="{x0}" y1="{y0}" x2="{x1}" y2="{y1}" stroke="rgba(255,255,255,0.05)" stroke-width="1"/>')
    for lat in range(-50, 71, 10):
        x0, y0 = proj(lon_min, lat)
        x1, y1 = proj(lon_max, lat)
        col = "rgba(0,229,255,0.28)" if lat == 0 else "rgba(255,255,255,0.05)"
        sw = "1.6" if lat == 0 else "1"
        out.append(f'<line x1="{x0}" y1="{y0}" x2="{x1}" y2="{y1}" stroke="{col}" stroke-width="{sw}"/>')

    # Continents, US states, Lakes
    for ring in geo["c"]:
        pts = " ".join(f"{proj(p[0], p[1])[0]},{proj(p[0], p[1])[1]}" for p in ring)
        out.append(f'<polygon points="{pts}" fill="#181b30" stroke="rgba(90,104,158,0.58)" stroke-width="1.1"/>')
    for ring in geo["s"]:
        pts = " ".join(f"{proj(p[0], p[1])[0]},{proj(p[0], p[1])[1]}" for p in ring)
        out.append(f'<polyline points="{pts}" fill="none" stroke="rgba(105,120,175,0.34)" stroke-width="0.9"/>')
    for ring in geo["l"]:
        pts = " ".join(f"{proj(p[0], p[1])[0]},{proj(p[0], p[1])[1]}" for p in ring)
        out.append(f'<polygon points="{pts}" fill="#090a14" stroke="rgba(90,104,158,0.5)" stroke-width="1"/>')

    # Maidenhead 2x1 grids
    grid_status: dict[tuple[int, int], bool] = {}
    for q in qsos:
        key = (q[5], q[6])
        grid_status[key] = grid_status.get(key, False) or bool(q[11])
    for (lat0, lon0), is_conf in grid_status.items():
        x0, y0 = proj(lon0, lat0 + 1)
        x1, y1 = proj(lon0 + 2, lat0)
        rw, rh = round(max(6.0, x1 - x0), 1), round(max(4.0, y1 - y0), 1)
        fill = "rgba(0,229,255,0.28)" if is_conf else "rgba(255,77,141,0.28)"
        stroke = "#00e5ff" if is_conf else "#ff4d8d"
        out.append(f'<rect x="{x0}" y="{y0}" width="{rw}" height="{rh}" fill="{fill}" stroke="{stroke}" stroke-width="1.8"/>')

    # Great-circle arcs
    for pass_conf in (False, True):
        glow_col = "rgba(0,229,255,0.16)" if pass_conf else "rgba(255,77,141,0.15)"
        core_col = "rgba(0,229,255,0.72)" if pass_conf else "rgba(255,77,141,0.68)"
        for q in qsos:
            if bool(q[11]) != pass_conf:
                continue
            pts_ll = gc_points(HOME["lat"], HOME["lon"], q[7], q[8], steps=56)
            segs: list[list[tuple[float, float]]] = [[]]
            prev_lon = None
            for lon, lat in pts_ll:
                if prev_lon is not None and abs(lon - prev_lon) > 180:
                    segs.append([])
                segs[-1].append(proj(lon, lat))
                prev_lon = lon
            for seg in segs:
                if len(seg) >= 2:
                    p_str = " ".join(f"{x},{y}" for x, y in seg)
                    out.append(f'<polyline points="{p_str}" fill="none" stroke="{glow_col}" stroke-width="5.5" stroke-linecap="round"/>')
                    out.append(f'<polyline points="{p_str}" fill="none" stroke="{core_col}" stroke-width="2" stroke-linecap="round"/>')
            ex, ey = proj(q[8], q[7])
            out.append(f'<circle cx="{ex}" cy="{ey}" r="3.4" fill="#ffffff"/>')

    # Home QTH beacon
    hx, hy = proj(HOME["lon"], HOME["lat"])
    out.append(f'<circle cx="{hx}" cy="{hy}" r="24" fill="rgba(255,42,133,0.34)"/>')
    out.append(f'<circle cx="{hx}" cy="{hy}" r="13" fill="#ff2a85"/>')
    out.append(f'<circle cx="{hx}" cy="{hy}" r="4.8" fill="#ffffff"/>')
    out.append(f'<text x="{hx - 18}" y="{hy - 20}" text-anchor="end" fill="#ffffff" font-size="18" font-weight="800">KF8GNZ (EN72)</text>')

    # Dynamic extreme DX callouts
    def add_callout(q: list, dx: int, dy: int, anchor: str = "start") -> None:
        tx, ty = proj(q[8], q[7])
        col = "#00e5ff" if q[11] else "#ffb482"
        label = f"{esc(str(q[0]))} &#8226; {esc(str(q[2]))} ({q[9]:,} mi)"
        cx = max(28, min(W - 28, tx + dx))
        cy = max(MAP_Y0 + 28, min(MAP_Y1 - 18, ty + dy))
        out.append(f'<text x="{cx}" y="{cy}" text-anchor="{anchor}" fill="{col}" font-size="18" font-weight="700">{label}</text>')

    af_qsos = sorted([q for q in qsos if q[4] == "AF"], key=lambda x: x[9], reverse=True)
    for q in af_qsos[:3]:
        if q[7] < -10:
            add_callout(q, -16, 6, "end")
        elif q[7] < 10:
            add_callout(q, 16, 6, "start")
        else:
            add_callout(q, -16, 18, "end")

    sa_qsos = sorted([q for q in qsos if q[4] == "SA"], key=lambda x: x[9], reverse=True)
    if sa_qsos:
        add_callout(sa_qsos[0], -16, 6, "end")
        sa_conf = [q for q in sa_qsos if q[11] and q[0] != sa_qsos[0][0]]
        if sa_conf:
            add_callout(sa_conf[0], 18, 22, "start")

    eu_north = sorted([q for q in qsos if q[4] == "EU"], key=lambda x: x[7], reverse=True)
    if eu_north:
        add_callout(eu_north[0], 18, 6, "start")

    for cont_code in ("OC", "AS"):
        c_qsos = sorted([q for q in qsos if q[4] == cont_code], key=lambda x: x[9], reverse=True)
        if c_qsos:
            add_callout(c_qsos[0], 16, 6, "start")

    out.append("</g>")

    # Top Header Bar
    out.append(f'<rect x="0" y="0" width="{W}" height="{TOP_H}" fill="#090812"/>')
    out.append(f'<line x1="0" y1="{TOP_H}" x2="{W}" y2="{TOP_H}" stroke="#00e5ff" stroke-width="3"/>')
    out.append(f'<text x="64" y="52" fill="#ffffff" font-size="36" font-weight="800" letter-spacing="0.8">KF8GNZ  &#8226;  {esc(stats["mode_title"])} WORLD CONTACTS MAP</text>')
    out.append(
        f'<text x="64" y="86" fill="#00e5ff" font-size="20">Grandville, Michigan (EN72cv)  &#8226;  Xiegu G90 @ 15W + 130\' EFHW Wire  &#8226;  {stats["total"]} Digital QSOs  &#8226;  Synced {esc(stats["updated_date"])}</text>'
    )
    out.append(f'<circle cx="{W - 565}" cy="48" r="9" fill="#00e5ff"/>')
    out.append(f'<text x="{W - 545}" y="55" fill="#e5e7eb" font-size="21">Confirmed QSO ({stats["confirmed"]})</text>')
    out.append(f'<circle cx="{W - 305}" cy="48" r="9" fill="#ff4d8d"/>')
    out.append(f'<text x="{W - 285}" y="55" fill="#e5e7eb" font-size="21">Logged / Pending QSL ({stats["pending"]})</text>')

    # Bottom Stats Bar
    out.append(f'<rect x="0" y="{MAP_Y1}" width="{W}" height="{BOT_H}" fill="#090812"/>')
    out.append(f'<line x1="0" y1="{MAP_Y1}" x2="{W}" y2="{MAP_Y1}" stroke="#ff2a85" stroke-width="3"/>')
    cols = [
        (f"{stats['total']}", f"{stats['mode_title']} QSOs", "#00e5ff"),
        (f"{stats['grids']}", "UNIQUE GRIDS", "#ff7b54"),
        (f"{stats['countries']}+", "COUNTRIES / DXCC", "#00e5ff"),
        (f"{stats['continents']}", "CONTINENTS", "#ff7b54"),
        (f"{stats['states']}", "US STATES", "#00e5ff"),
        (f"{stats['best_dx']['mi']:,} mi", f"LONGEST DX ({stats['best_dx']['call']})", "#ff7b54"),
    ]
    col_w = (W - 128) // len(cols)
    for idx, (val, lbl, col) in enumerate(cols):
        cx = 64 + idx * col_w
        out.append(f'<text x="{cx}" y="{MAP_Y1 + 50}" fill="{col}" font-size="34" font-weight="800">{esc(val)}</text>')
        out.append(f'<text x="{cx}" y="{MAP_Y1 + 80}" fill="#d1d5db" font-size="15" font-weight="700" letter-spacing="0.6">{esc(lbl)}</text>')

    out.append("</svg>")
    svg_text = "\n".join(out)
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text(svg_text, encoding="utf-8")

    # Convert SVG -> 2400x1350 PNG (rsvg-convert on Linux CI, headless Edge/Chrome on Windows/macOS)
    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        subprocess.run([rsvg, "-w", str(W), "-h", str(H), "-o", str(png_path), str(svg_path)], check=True)
        return

    browser_candidates = [
        shutil.which("msedge"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
        "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
        "C:/Program Files/Google/Chrome/Application/chrome.exe",
    ]
    browser = next((b for b in browser_candidates if b and os.path.exists(b)), None)
    if browser:
        with tempfile.TemporaryDirectory() as tmpdir:
            wrap_html = Path(tmpdir) / "poster.html"
            wrap_html.write_text(
                f"<!DOCTYPE html><html><head><meta charset='utf-8'></head><body style='margin:0;padding:0;overflow:hidden;background:#090a14;'>{svg_text}</body></html>",
                encoding="utf-8",
            )
            subprocess.run(
                [
                    browser,
                    "--headless=new",
                    "--disable-gpu",
                    "--hide-scrollbars",
                    f"--window-size={W},{H}",
                    f"--screenshot={png_path}",
                    wrap_html.resolve().as_uri(),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return

    print("[WARN] Neither rsvg-convert nor headless Edge/Chrome found; SVG written, PNG skipped.")


EMBED_JS_TEMPLATE = r"""/* KF8GNZ Live World Contacts Map Widget — Auto-synced via GitHub Pages */
(function () {
  var currentScript = document.currentScript || (function () {
    var scripts = document.querySelectorAll('script[src*="embed.js"]');
    return scripts[scripts.length - 1];
  })();
  var baseUrl = currentScript && currentScript.src
    ? currentScript.src.replace(/\/embed\.js(?:\?.*)?$/, '')
    : '.';

  var STYLE_ID = 'kf8gnz-live-map-styles';
  if (!document.getElementById(STYLE_ID)) {
    var st = document.createElement('style');
    st.id = STYLE_ID;
    st.textContent = [
      '.km-wrap{margin:22px 0;background:#11101d;border:1px solid rgba(0,229,255,0.28);border-radius:14px;overflow:hidden;box-shadow:0 10px 28px rgba(0,0,0,0.45);font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#e4e6ef;text-align:left;text-indent:0;}',
      '.km-wrap *{box-sizing:border-box;}',
      '.km-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:14px 16px;background:#0b0a14;border-bottom:1px solid rgba(255,255,255,0.08);}',
      '.km-title{font-size:16px;font-weight:800;color:#fff;letter-spacing:0.4px;margin:0;}',
      '.km-sub{font-size:12px;color:#00e5ff;margin:2px 0 0 0;}',
      '.km-pills{display:flex;flex-wrap:wrap;gap:6px;padding:10px 16px;background:#131122;border-bottom:1px solid rgba(255,255,255,0.06);}',
      '.km-btn{background:#0b0a14;color:#cbd5e1;border:1px solid rgba(255,255,255,0.1);border-radius:999px;padding:5px 11px;font-size:12px;font-weight:600;cursor:pointer;transition:0.16s;}',
      '.km-btn:hover{border-color:rgba(255,42,133,0.55);color:#fff;background:rgba(255,42,133,0.14);}',
      '.km-btn.active{background:rgba(255,42,133,0.22);border-color:#ff2a85;color:#fff;}',
      '.km-stage{position:relative;width:100%;height:400px;background:#090a14;touch-action:none;}',
      '@media(max-width:640px){.km-stage{height:290px;}}',
      '.km-stage canvas{width:100%;height:100%;display:block;cursor:grab;}',
      '.km-stage canvas:active{cursor:grabbing;}',
      '.km-zoom{position:absolute;top:10px;right:10px;display:flex;flex-direction:column;gap:5px;}',
      '.km-zbtn{width:32px;height:32px;border-radius:8px;border:1px solid rgba(0,229,255,0.35);background:rgba(11,10,20,0.88);color:#fff;font-size:16px;font-weight:700;cursor:pointer;}',
      '.km-zbtn:hover{background:rgba(255,42,133,0.25);border-color:#ff2a85;}',
      '.km-hud{padding:10px 16px;background:#0b0a14;border-top:1px solid rgba(255,255,255,0.08);font-size:12.5px;color:#cbd5e1;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;}',
      '.km-stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(105px,1fr));gap:8px;padding:12px 16px;background:#131122;border-top:1px solid rgba(255,255,255,0.06);}',
      '.km-stat{background:#0b0a14;border:1px solid rgba(255,255,255,0.07);border-radius:10px;padding:8px 10px;text-align:center;}',
      '.km-val{font-size:18px;font-weight:800;color:#00e5ff;line-height:1.2;}',
      '.km-lbl{font-size:10.5px;text-transform:uppercase;letter-spacing:0.6px;color:#9ca3af;margin-top:2px;}',
      '.km-ext{color:#ff6eb4;text-decoration:none;font-size:12px;font-weight:700;}',
      '.km-ext:hover{text-decoration:underline;color:#fff;}'
    ].join('\n');
    document.head.appendChild(st);
  }

  function gcPts(lat1, lon1, lat2, lon2, n) {
    var r = Math.PI / 180, p1 = lat1 * r, l1 = lon1 * r, p2 = lat2 * r, l2 = lon2 * r;
    var v1 = [Math.cos(p1) * Math.cos(l1), Math.cos(p1) * Math.sin(l1), Math.sin(p1)];
    var v2 = [Math.cos(p2) * Math.cos(l2), Math.cos(p2) * Math.sin(l2), Math.sin(p2)];
    var dot = Math.max(-1, Math.min(1, v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]));
    var om = Math.acos(dot);
    if (om < 1e-5) return [[lon1, lat1], [lon2, lat2]];
    var so = Math.sin(om), out = [];
    for (var i = 0; i <= n; i++) {
      var t = i / n, a = Math.sin((1 - t) * om) / so, b = Math.sin(t * om) / so;
      var x = a * v1[0] + b * v2[0], y = a * v1[1] + b * v2[1], z = a * v1[2] + b * v2[2];
      out.push([Math.atan2(y, x) / r, Math.atan2(z, Math.sqrt(x * x + y * y)) / r]);
    }
    return out;
  }

  var cacheBust = Math.floor(Date.now() / 300000);
  Promise.all([
    fetch(baseUrl + '/qso-data.json?v=' + cacheBust).then(function (r) { return r.json(); }),
    fetch(baseUrl + '/geo-data.json').then(function (r) { return r.json(); })
  ]).then(function (res) {
    var data = res[0], geo = res[1];
    var targets = document.querySelectorAll('.kf8gnz-live-map, #kf8gnz-live-map');
    targets.forEach(function (mount) {
      if (mount.dataset.kmMounted) return;
      mount.dataset.kmMounted = '1';
      mountWidget(mount, data, geo);
    });
  }).catch(function (err) {
    console.error('[KF8GNZ Map] Failed to load live map data:', err);
  });

  function mountWidget(mount, data, geo) {
    var s = data.stats, home = data.home;
    var contLabels = { NA: 'North America', SA: 'South America', EU: 'Europe', AF: 'Africa', OC: 'Oceania', AS: 'Asia' };
    var contBtns = ['AF', 'SA', 'EU', 'NA', 'OC', 'AS'].filter(function (c) {
      return (s.by_continent[c] || 0) > 0;
    }).map(function (c) {
      return '<button type="button" class="km-btn" data-f="' + c + '">' + contLabels[c] + ' (' + s.by_continent[c] + ')</button>';
    }).join('');

    mount.innerHTML =
      '<div class="km-wrap">' +
        '<div class="km-head">' +
          '<div>' +
            '<div class="km-title">KF8GNZ &bull; ' + s.mode_title + ' Digital World Contacts</div>' +
            '<div class="km-sub">Grandville, MI (EN72cv) &bull; Xiegu G90 @ 15W + 130\' EFHW &bull; Synced ' + s.updated_date + '</div>' +
          '</div>' +
          '<div style="display:flex;align-items:center;gap:14px;font-size:12px;flex-wrap:wrap;">' +
            '<span><span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#00e5ff;margin-right:5px;"></span>Confirmed (' + s.confirmed + ')</span>' +
            '<span><span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:#ff4d8d;margin-right:5px;"></span>Pending (' + s.pending + ')</span>' +
            '<a class="km-ext" href="' + baseUrl + '/" target="_blank" rel="noopener">Full Log &amp; Search &#8599;</a>' +
          '</div>' +
        '</div>' +
        '<div class="km-pills">' +
          '<button type="button" class="km-btn active" data-f="all">All (' + s.total + ')</button>' +
          '<button type="button" class="km-btn" data-f="conf">Confirmed &#9733; (' + s.confirmed + ')</button>' +
          '<button type="button" class="km-btn" data-f="dx">DX Only (' + s.dx + ')</button>' +
          contBtns +
        '</div>' +
        '<div class="km-stage">' +
          '<canvas></canvas>' +
          '<div class="km-zoom">' +
            '<button type="button" class="km-zbtn" data-z="in" title="Zoom In">+</button>' +
            '<button type="button" class="km-zbtn" data-z="out" title="Zoom Out">&minus;</button>' +
            '<button type="button" class="km-zbtn" data-z="reset" title="Reset View" style="font-size:12px;">&#8634;</button>' +
          '</div>' +
        '</div>' +
        '<div class="km-hud"><span>Hover or tap any contact arc / glowing grid square to inspect QSO details.</span></div>' +
        '<div class="km-stats">' +
          '<div class="km-stat"><div class="km-val">' + s.total + '</div><div class="km-lbl">' + s.mode_title + ' QSOs</div></div>' +
          '<div class="km-stat"><div class="km-val">' + s.grids + '</div><div class="km-lbl">Unique Grids</div></div>' +
          '<div class="km-stat"><div class="km-val">' + s.countries + '+</div><div class="km-lbl">Countries</div></div>' +
          '<div class="km-stat"><div class="km-val">' + s.continents + '</div><div class="km-lbl">Continents</div></div>' +
          '<div class="km-stat"><div class="km-val">' + s.states + '</div><div class="km-lbl">US States</div></div>' +
          '<div class="km-stat"><div class="km-val" style="color:#ff7b54;">' + s.best_dx.mi.toLocaleString() + ' mi</div><div class="km-lbl">Best DX (' + s.best_dx.call + ')</div></div>' +
        '</div>' +
      '</div>';

    var canvas = mount.querySelector('canvas');
    var ctx = canvas.getContext('2d');
    var hud = mount.querySelector('.km-hud');
    var filter = 'all', zoom = 1, panX = 0, panY = 0, dragging = false, lx = 0, ly = 0, hovered = null;

    var arcs = data.q.map(function (q) {
      return {
        call: q[0], grid: q[1], country: q[2], state: q[3], cont: q[4],
        lat0: q[5], lon0: q[6], lat: q[7], lon: q[8], mi: q[9], km: q[10],
        conf: !!q[11], date: q[12], rstS: q[13], rstR: q[14], band: q[15] || '10m', mode: q[16] || 'FT8',
        pts: gcPts(home.lat, home.lon, q[7], q[8], 40)
      };
    });

    var lons = arcs.map(function (a) { return a.lon; }).concat([home.lon]);
    var lonMin = Math.min(-142, Math.min.apply(null, lons) - 12);
    var lonMax = Math.max(56, Math.max.apply(null, lons) + 14);
    var latMin = -55, latMax = 72;

    function vis() {
      return arcs.filter(function (a) {
        if (filter === 'conf') return a.conf;
        if (filter === 'dx') return a.country !== 'United States';
        if (contLabels[filter]) return a.cont === filter;
        return true;
      });
    }

    function proj(lon, lat, w, h) {
      var bx = (lon - lonMin) / (lonMax - lonMin) * w;
      var by = (latMax - lat) / (latMax - latMin) * h;
      return [(bx - w / 2) * zoom + w / 2 + panX, (by - h / 2) * zoom + h / 2 + panY];
    }

    function draw() {
      var dpr = window.devicePixelRatio || 1;
      var w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = '#090a14'; ctx.fillRect(0, 0, w, h);

      ctx.strokeStyle = 'rgba(255,255,255,0.045)'; ctx.lineWidth = 1;
      for (var lon = -160; lon <= 160; lon += 20) {
        if (lon < lonMin || lon > lonMax) continue;
        var p1 = proj(lon, latMax, w, h), p2 = proj(lon, latMin, w, h);
        ctx.beginPath(); ctx.moveTo(p1[0], p1[1]); ctx.lineTo(p2[0], p2[1]); ctx.stroke();
      }
      for (var lat = -50; lat <= 70; lat += 10) {
        var q1 = proj(lonMin, lat, w, h), q2 = proj(lonMax, lat, w, h);
        ctx.beginPath(); ctx.moveTo(q1[0], q1[1]); ctx.lineTo(q2[0], q2[1]); ctx.stroke();
      }

      ctx.fillStyle = '#171a2e'; ctx.strokeStyle = 'rgba(92,106,160,0.55)'; ctx.lineWidth = 0.85;
      geo.c.forEach(function (r) {
        ctx.beginPath();
        r.forEach(function (p, i) { var xy = proj(p[0], p[1], w, h); i ? ctx.lineTo(xy[0], xy[1]) : ctx.moveTo(xy[0], xy[1]); });
        ctx.closePath(); ctx.fill(); ctx.stroke();
      });

      ctx.strokeStyle = 'rgba(110,125,180,0.28)'; ctx.lineWidth = 0.65;
      geo.s.forEach(function (r) {
        ctx.beginPath();
        r.forEach(function (p, i) { var xy = proj(p[0], p[1], w, h); i ? ctx.lineTo(xy[0], xy[1]) : ctx.moveTo(xy[0], xy[1]); });
        ctx.stroke();
      });

      ctx.fillStyle = '#090a14'; ctx.strokeStyle = 'rgba(92,106,160,0.5)';
      geo.l.forEach(function (r) {
        ctx.beginPath();
        r.forEach(function (p, i) { var xy = proj(p[0], p[1], w, h); i ? ctx.lineTo(xy[0], xy[1]) : ctx.moveTo(xy[0], xy[1]); });
        ctx.closePath(); ctx.fill(); ctx.stroke();
      });

      var v = vis();
      v.forEach(function (a) {
        var g1 = proj(a.lon0, a.lat0 + 1, w, h), g2 = proj(a.lon0 + 2, a.lat0, w, h);
        var rw = Math.max(3, g2[0] - g1[0]), rh = Math.max(3, g2[1] - g1[1]);
        ctx.fillStyle = a.conf ? 'rgba(0,229,255,0.26)' : 'rgba(255,77,141,0.26)';
        ctx.strokeStyle = a.conf ? '#00e5ff' : '#ff4d8d';
        ctx.lineWidth = hovered === a ? 2.2 : 1;
        ctx.fillRect(g1[0], g1[1], rw, rh); ctx.strokeRect(g1[0], g1[1], rw, rh);
      });

      [false, true].forEach(function (pass) {
        v.forEach(function (a) {
          if (a.conf !== pass || a === hovered) return;
          ctx.beginPath();
          a.pts.forEach(function (p, i) {
            var xy = proj(p[0], p[1], w, h);
            if (i > 0 && Math.abs(p[0] - a.pts[i - 1][0]) > 180) ctx.moveTo(xy[0], xy[1]);
            else if (i) ctx.lineTo(xy[0], xy[1]); else ctx.moveTo(xy[0], xy[1]);
          });
          ctx.strokeStyle = a.conf ? 'rgba(0,229,255,0.56)' : 'rgba(255,77,141,0.52)';
          ctx.lineWidth = 1.45; ctx.stroke();
        });
      });

      if (hovered) {
        ctx.beginPath();
        hovered.pts.forEach(function (p, i) {
          var xy = proj(p[0], p[1], w, h);
          if (i > 0 && Math.abs(p[0] - hovered.pts[i - 1][0]) > 180) ctx.moveTo(xy[0], xy[1]);
          else if (i) ctx.lineTo(xy[0], xy[1]); else ctx.moveTo(xy[0], xy[1]);
        });
        ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2.8; ctx.stroke();
        var ep = proj(hovered.lon, hovered.lat, w, h);
        ctx.beginPath(); ctx.arc(ep[0], ep[1], 5, 0, Math.PI * 2); ctx.fillStyle = '#fff'; ctx.fill();
      }

      var hp = proj(home.lon, home.lat, w, h);
      ctx.beginPath(); ctx.arc(hp[0], hp[1], 9, 0, Math.PI * 2); ctx.fillStyle = 'rgba(255,42,133,0.35)'; ctx.fill();
      ctx.beginPath(); ctx.arc(hp[0], hp[1], 4.2, 0, Math.PI * 2); ctx.fillStyle = '#fff'; ctx.fill();
      ctx.strokeStyle = '#00e5ff'; ctx.lineWidth = 2; ctx.stroke();
    }

    function pickAt(mx, my) {
      var best = null, bestD = 18, w = canvas.clientWidth, h = canvas.clientHeight;
      vis().forEach(function (a) {
        var ep = proj(a.lon, a.lat, w, h);
        var dEnd = Math.hypot(mx - ep[0], my - ep[1]);
        if (dEnd < bestD) { bestD = dEnd; best = a; return; }
        for (var i = 2; i < a.pts.length; i += 3) {
          var p = proj(a.pts[i][0], a.pts[i][1], w, h);
          var d = Math.hypot(mx - p[0], my - p[1]);
          if (d < bestD) { bestD = d; best = a; }
        }
      });
      if (best !== hovered) {
        hovered = best;
        if (best) {
          var loc = best.state ? best.country + ' (' + best.state + ')' : best.country;
          var badge = best.conf
            ? '<strong style="color:#00e5ff">&#9733; Confirmed</strong>'
            : '<span style="color:#ff7b54">Pending QSL</span>';
          var rst = (best.rstS || best.rstR) ? ' &bull; RST ' + (best.rstS || '--') + '/' + (best.rstR || '--') : '';
          hud.innerHTML = '<span><strong style="color:#fff">' + best.call + '</strong> &bull; ' + best.grid + ' &bull; ' + loc + ' (' + best.band + ' ' + best.mode + ')</span>' +
            '<span>' + best.mi.toLocaleString() + ' mi (' + best.km.toLocaleString() + ' km)' + rst + ' &bull; ' + best.date + ' &bull; ' + badge + '</span>';
        } else {
          hud.innerHTML = '<span>Hover or tap any contact arc / glowing grid square to inspect QSO details.</span>';
        }
        draw();
      }
    }

    canvas.addEventListener('wheel', function (e) {
      e.preventDefault();
      zoom = Math.max(1, Math.min(10, zoom * (e.deltaY < 0 ? 1.22 : 1 / 1.22)));
      if (zoom === 1) { panX = 0; panY = 0; }
      draw();
    }, { passive: false });

    canvas.addEventListener('pointerdown', function (e) {
      dragging = true; lx = e.clientX; ly = e.clientY;
      canvas.setPointerCapture(e.pointerId);
    });
    canvas.addEventListener('pointerup', function (e) {
      dragging = false;
      var rect = canvas.getBoundingClientRect();
      pickAt(e.clientX - rect.left, e.clientY - rect.top);
    });
    canvas.addEventListener('pointermove', function (e) {
      var rect = canvas.getBoundingClientRect();
      if (dragging) {
        panX += e.clientX - lx; panY += e.clientY - ly; lx = e.clientX; ly = e.clientY;
        draw(); return;
      }
      pickAt(e.clientX - rect.left, e.clientY - rect.top);
    });

    mount.querySelectorAll('.km-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        mount.querySelectorAll('.km-btn').forEach(function (b) { b.classList.remove('active'); });
        btn.classList.add('active');
        filter = btn.getAttribute('data-f');
        hovered = null;
        draw();
      });
    });

    mount.querySelectorAll('.km-zbtn').forEach(function (zbtn) {
      zbtn.addEventListener('click', function () {
        var act = zbtn.getAttribute('data-z');
        if (act === 'in') zoom = Math.min(10, zoom * 1.35);
        else if (act === 'out') zoom = Math.max(1, zoom / 1.35);
        else { zoom = 1; panX = 0; panY = 0; }
        if (zoom === 1) { panX = 0; panY = 0; }
        draw();
      });
    });

    window.addEventListener('resize', draw);
    requestAnimationFrame(draw);
  }
})();
"""


INDEX_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>KF8GNZ • Live World Contacts Map &amp; Logbook</title>
  <style>
    :root { --bg:#0b0a14; --card:#151324; --border:rgba(255,255,255,0.1); --cyan:#00e5ff; --pink:#ff2a85; --coral:#ff7b54; --text:#e4e6ef; --muted:#9ca3af; }
    * { box-sizing:border-box; }
    body { margin:0; font-family:'Segoe UI',Inter,system-ui,sans-serif; background:var(--bg); color:var(--text); }
    .topbar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; padding:14px 24px; background:#110f1f; border-bottom:2px solid var(--cyan); }
    .topbar h1 { margin:0; font-size:20px; letter-spacing:0.6px; color:#fff; }
    .topbar a { color:var(--pink); text-decoration:none; font-weight:700; font-size:13.5px; }
    .topbar a:hover { color:#fff; text-decoration:underline; }
    .container { max-width:1280px; margin:0 auto; padding:0 20px 42px; }
    .table-sec { margin-top:22px; }
    input.search { width:100%; max-width:420px; background:var(--card); color:#fff; border:1px solid var(--border); border-radius:8px; padding:9px 13px; margin-bottom:12px; font-size:13.5px; outline:none; }
    input.search:focus { border-color:var(--cyan); }
    .tbl-wrap { overflow-x:auto; border-radius:12px; border:1px solid var(--border); }
    table { width:100%; border-collapse:collapse; font-size:13px; background:var(--card); }
    th, td { padding:9px 12px; text-align:left; border-bottom:1px solid rgba(255,255,255,0.06); white-space:nowrap; }
    th { background:rgba(0,229,255,0.08); color:var(--cyan); font-size:11.5px; text-transform:uppercase; letter-spacing:0.7px; }
    tr:hover td { background:rgba(255,42,133,0.1); }
    .conf { color:var(--cyan); font-weight:700; }
    .pend { color:var(--coral); }
  </style>
</head>
<body>
  <div class="topbar">
    <h1>KF8GNZ &bull; Live World Contacts Explorer</h1>
    <div style="display:flex;gap:18px;">
      <a href="https://www.ericvb.com/p/radio.html">&#8592; Back to EricVB.com/Radio</a>
      <a href="https://www.qrz.com/db/KF8GNZ" target="_blank" rel="noopener">QRZ Profile &#8599;</a>
    </div>
  </div>
  <div class="container">
    <div class="kf8gnz-live-map"></div>
    <div class="table-sec">
      <input class="search" id="qSearch" placeholder="Search callsign, country, state, band, or grid (e.g. Norway, JO48, GA)..." />
      <div class="tbl-wrap">
        <table>
          <thead><tr><th>Date</th><th>Callsign</th><th>Band / Mode</th><th>Country / State</th><th>Grid</th><th>Distance</th><th>RST (S / R)</th><th>QSL Status</th></tr></thead>
          <tbody id="tbody"></tbody>
        </table>
      </div>
    </div>
  </div>
  <script src="./embed.js" defer></script>
  <script>
    fetch('./qso-data.json?v=' + Math.floor(Date.now() / 300000))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var rows = d.q.slice().reverse();
        var tbody = document.getElementById('tbody');
        var input = document.getElementById('qSearch');
        function render(term) {
          var q = (term || '').toLowerCase().trim();
          tbody.innerHTML = rows.filter(function (r) {
            if (!q) return true;
            return [r[0], r[1], r[2], r[3], r[4], r[12], r[15], r[16]].join(' ').toLowerCase().indexOf(q) !== -1;
          }).map(function (r) {
            var loc = r[3] ? r[2] + ' (' + r[3] + ')' : r[2];
            var st = r[11] ? '<span class="conf">&#9733; Confirmed</span>' : '<span class="pend">Pending</span>';
            return '<tr><td>' + r[12] + '</td><td><strong style="color:#fff">' + r[0] + '</strong></td><td>' + (r[15]||'10m') + ' ' + (r[16]||'FT8') + '</td><td>' + loc + '</td><td>' + r[1] + '</td><td>' + r[9].toLocaleString() + ' mi (' + r[10].toLocaleString() + ' km)</td><td>' + (r[13]||'--') + ' / ' + (r[14]||'--') + '</td><td>' + st + '</td></tr>';
          }).join('');
        }
        input.addEventListener('input', function () { render(input.value); });
        render('');
      });
  </script>
</body>
</html>
"""


def resolve_latest_adi() -> Path:
    """Pick the newest .adi file in radio-map/logbook/ so raw QRZ exports work without renaming."""
    adi_files = sorted(LOGBOOK_DIR.glob("*.adi"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not adi_files:
        raise FileNotFoundError(f"No .adi files found in {LOGBOOK_DIR}")
    chosen = adi_files[0]
    print(f"[INFO] Using ADIF logbook: {chosen.name}")
    return chosen


def render_qrz_css_widget(geo: dict, qsos: list[list], stats: dict, out_path: Path) -> None:
    """
    Generate a 100% Zero-JavaScript (Pure HTML5 + CSS3 + Inline SVG) interactive map widget
    (`qrz-widget.html`) specifically engineered to run inside QRZ.com's scriptless
    `<iframe id="biodata" sandbox="allow-popups ... allow-same-origin">` (where `allow-scripts` is omitted).

    Features working with ZERO JavaScript:
      - Filter pills (`:checked` radio inputs): All, Confirmed ★, DX Only, plus Continent filters
      - Smooth Region Zoom presets (`:checked` CSS transform transitions): World, NA, EU, SA, AF, OC, AS
      - Hover arc/grid highlight + live bottom QSO readout HUD (`:hover` + CSS `:has()` + `<title>` fallback)
      - Clickable QSO arcs opening the worked callsign on QRZ (`target="_blank"` via `allow-popups`)
    """
    W, H = 1200, 480
    lons = [q[8] for q in qsos] + [HOME["lon"]]
    lon_min = min(-144.0, min(lons) - 14.0)
    lon_max = max(58.0, max(lons) + 16.0)
    lat_min, lat_max = -58.0, 76.0

    def proj(lon: float, lat: float) -> tuple[float, float]:
        x = (lon - lon_min) / (lon_max - lon_min) * W
        y = (lat_max - lat) / (lat_max - lat_min) * H
        return (round(x, 1), round(y, 1))

    def zoom_css(lon_c: float, lat_c: float, scale: float) -> str:
        fx = (lon_c - lon_min) / (lon_max - lon_min) * 100.0
        fy = (lat_max - lat_c) / (lat_max - lat_min) * 100.0
        tx = max(100.0 * (1.0 - scale), min(0.0, 50.0 - scale * fx))
        ty = max(100.0 * (1.0 - scale), min(0.0, 50.0 - scale * fy))
        return f"translate({tx:.2f}%, {ty:.2f}%) scale({scale:.2f})"

    esc = html.escape
    cont_labels = {
        "AF": "Africa",
        "SA": "South America",
        "EU": "Europe",
        "NA": "North America",
        "OC": "Oceania",
        "AS": "Asia",
    }
    active_conts = [c for c in ("AF", "SA", "EU", "NA", "OC", "AS") if stats["by_continent"].get(c, 0) > 0]

    zoom_presets = [
        ("world", "World", "translate(0%, 0%) scale(1)"),
        ("na", "NA", zoom_css(-96.0, 35.0, 2.25)),
        ("eu", "EU", zoom_css(6.0, 49.0, 3.15)),
        ("sa", "SA", zoom_css(-60.0, -18.0, 2.05)),
        ("af", "AF", zoom_css(12.0, -4.0, 2.05)),
    ]
    if stats["by_continent"].get("OC", 0) > 0:
        zoom_presets.append(("oc", "OC", zoom_css(150.0, -22.0, 2.4)))
    if stats["by_continent"].get("AS", 0) > 0:
        zoom_presets.append(("as", "AS", zoom_css(115.0, 34.0, 2.4)))

    # Dynamic CSS rules for filters, zoom presets, and :has() hover HUD readouts
    css_rules = [
        "*{box-sizing:border-box;}",
        "html,body{margin:0;padding:0;background:#11101d;font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;color:#e4e6ef;overflow:hidden;}",
        ".qw-root{position:relative;background:#11101d;border:1px solid rgba(0,229,255,0.32);border-radius:12px;overflow:hidden;text-align:left;text-indent:0;}",
        ".qw-radio{position:absolute;opacity:0;pointer-events:none;width:0;height:0;}",
        ".qw-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:11px 15px;background:#0b0a14;border-bottom:1px solid rgba(255,255,255,0.08);}",
        ".qw-title{font-size:15px;font-weight:800;color:#fff;letter-spacing:0.4px;margin:0;}",
        ".qw-sub{font-size:11.5px;color:#00e5ff;margin:2px 0 0 0;}",
        ".qw-ext{color:#ff6eb4;text-decoration:none;font-size:11.5px;font-weight:700;padding:4px 9px;border-radius:999px;border:1px solid rgba(255,42,133,0.45);background:rgba(255,42,133,0.14);}",
        ".qw-ext:hover{background:rgba(255,42,133,0.28);color:#fff;}",
        ".qw-pills{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px;padding:8px 15px;background:#131122;border-bottom:1px solid rgba(255,255,255,0.06);}",
        ".qw-fgrp{display:flex;flex-wrap:wrap;gap:5px;}",
        ".qw-btn{display:inline-block;background:#0b0a14;color:#cbd5e1;border:1px solid rgba(255,255,255,0.11);border-radius:999px;padding:4px 10px;font-size:11.5px;font-weight:600;cursor:pointer;user-select:none;transition:0.15s;}",
        ".qw-btn:hover{border-color:rgba(255,42,133,0.6);color:#fff;background:rgba(255,42,133,0.14);}",
        ".qw-stage{position:relative;width:100%;height:360px;background:#090a14;overflow:hidden;}",
        "@media(max-width:640px){.qw-stage{height:250px;}}",
        ".qw-pan{width:100%;height:100%;transform-origin:0 0;transition:transform 0.36s cubic-bezier(0.22,1,0.36,1);}",
        ".qw-pan svg{width:100%;height:100%;display:block;}",
        ".qw-zoombar{position:absolute;top:9px;right:10px;display:flex;gap:4px;background:rgba(11,10,20,0.86);padding:4px;border-radius:9px;border:1px solid rgba(0,229,255,0.28);z-index:5;}",
        ".qw-zbtn{display:inline-block;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:700;color:#cbd5e1;cursor:pointer;user-select:none;transition:0.15s;}",
        ".qw-zbtn:hover{color:#fff;background:rgba(255,42,133,0.22);}",
        ".qso{cursor:pointer;}",
        ".qso .arc-hit{pointer-events:stroke;}",
        ".qso:hover .arc-core{stroke:#ffffff !important;stroke-width:3.2 !important;}",
        ".qso:hover .arc-glow{stroke:rgba(255,255,255,0.38) !important;stroke-width:7 !important;}",
        ".qso:hover .grid-box{stroke:#ffffff !important;stroke-width:2.4 !important;fill:rgba(255,255,255,0.28) !important;}",
        ".qso:hover .end-dot{r:5.2;fill:#ffffff !important;}",
        ".qw-hud{min-height:38px;padding:8px 15px;background:#0b0a14;border-top:1px solid rgba(255,255,255,0.08);font-size:12px;color:#cbd5e1;display:flex;align-items:center;}",
        ".hud-item{display:none;width:100%;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;}",
        ".hud-default{display:flex;width:100%;align-items:center;justify-content:space-between;gap:8px;color:#9ca3af;}",
        ".qw-stats{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:7px;padding:10px 15px;background:#131122;border-top:1px solid rgba(255,255,255,0.06);}",
        "@media(max-width:640px){.qw-stats{grid-template-columns:repeat(3,minmax(0,1fr));}}",
        ".qw-stat{background:#0b0a14;border:1px solid rgba(255,255,255,0.07);border-radius:9px;padding:7px 8px;text-align:center;}",
        ".qw-val{font-size:16.5px;font-weight:800;color:#00e5ff;line-height:1.2;}",
        ".qw-lbl{font-size:10px;text-transform:uppercase;letter-spacing:0.5px;color:#9ca3af;margin-top:2px;}",
        "#kf-all:checked ~ .qw-pills label[for='kf-all'],"
        "#kf-conf:checked ~ .qw-pills label[for='kf-conf'],"
        "#kf-dx:checked ~ .qw-pills label[for='kf-dx']"
        + "".join(f",#kf-{c}:checked ~ .qw-pills label[for='kf-{c}']" for c in active_conts)
        + "{background:rgba(255,42,133,0.24);border-color:#ff2a85;color:#fff;}",
        "#kf-conf:checked ~ .qw-stage .qso.conf-0{display:none;}",
        "#kf-dx:checked ~ .qw-stage .qso.dx-0{display:none;}",
    ]
    for c in active_conts:
        css_rules.append(f"#kf-{c}:checked ~ .qw-stage .qso:not(.cont-{c}){{display:none;}}")

    for z_id, _, z_tf in zoom_presets:
        css_rules.append(f"#kz-{z_id}:checked ~ .qw-stage .qw-zoombar label[for='kz-{z_id}']{{background:#ff2a85;color:#fff;}}")
        css_rules.append(f"#kz-{z_id}:checked ~ .qw-stage .qw-pan{{transform:{z_tf};}}")

    # CSS :has() hover readout rules (compact batched selector for default hide + per-QSO flex reveal)
    if qsos:
        css_rules.append(".qw-root:has(.qso:hover) .hud-default{display:none;}")
        for i in range(len(qsos)):
            css_rules.append(f".qw-root:has(#q{i}:hover) #h{i}{{display:flex;}}")

    # Build inline SVG map
    svg_parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid meet">',
        f'<rect width="{W}" height="{H}" fill="#090a14"/>',
    ]
    for lon in range(-180, 181, 20):
        if lon_min <= lon <= lon_max:
            x0, y0 = proj(lon, lat_max)
            x1, y1 = proj(lon, lat_min)
            svg_parts.append(f'<line x1="{x0}" y1="{y0}" x2="{x1}" y2="{y1}" stroke="rgba(255,255,255,0.045)" stroke-width="1"/>')
    for lat in range(-50, 71, 10):
        x0, y0 = proj(lon_min, lat)
        x1, y1 = proj(lon_max, lat)
        col = "rgba(0,229,255,0.24)" if lat == 0 else "rgba(255,255,255,0.045)"
        svg_parts.append(f'<line x1="{x0}" y1="{y0}" x2="{x1}" y2="{y1}" stroke="{col}" stroke-width="1"/>')

    for ring in geo["c"]:
        pts = " ".join(f"{proj(p[0], p[1])[0]},{proj(p[0], p[1])[1]}" for p in ring)
        svg_parts.append(f'<polygon points="{pts}" fill="#171a2e" stroke="rgba(92,106,160,0.55)" stroke-width="0.85"/>')
    for ring in geo["s"]:
        pts = " ".join(f"{proj(p[0], p[1])[0]},{proj(p[0], p[1])[1]}" for p in ring)
        svg_parts.append(f'<polyline points="{pts}" fill="none" stroke="rgba(110,125,180,0.28)" stroke-width="0.65"/>')
    for ring in geo["l"]:
        pts = " ".join(f"{proj(p[0], p[1])[0]},{proj(p[0], p[1])[1]}" for p in ring)
        svg_parts.append(f'<polygon points="{pts}" fill="#090a14" stroke="rgba(92,106,160,0.5)" stroke-width="0.8"/>')

    hud_items: list[str] = []
    # Order so pending draw first, confirmed draw on top
    ordered_indices = [i for i, q in enumerate(qsos) if not q[11]] + [i for i, q in enumerate(qsos) if q[11]]

    for i in ordered_indices:
        q = qsos[i]
        call, grid, country, state, cont, lat0, lon0, glat, glon, mi, km, conf, date_s, rst_s, rst_r, band, mode = q
        is_dx = 1 if country != "United States" else 0
        gx0, gy0 = proj(lon0, lat0 + 1)
        gx1, gy1 = proj(lon0 + 2, lat0)
        gw, gh = round(max(3.5, gx1 - gx0), 1), round(max(2.8, gy1 - gy0), 1)
        g_fill = "rgba(0,229,255,0.26)" if conf else "rgba(255,77,141,0.26)"
        g_stroke = "#00e5ff" if conf else "#ff4d8d"
        a_glow = "rgba(0,229,255,0.16)" if conf else "rgba(255,77,141,0.15)"
        a_core = "rgba(0,229,255,0.68)" if conf else "rgba(255,77,141,0.62)"

        pts_ll = gc_points(HOME["lat"], HOME["lon"], glat, glon, steps=40)
        segs: list[list[tuple[float, float]]] = [[]]
        prev_lon = None
        for plon, plat in pts_ll:
            if prev_lon is not None and abs(plon - prev_lon) > 180:
                segs.append([])
            segs[-1].append(proj(plon, plat))
            prev_lon = plon

        ex, ey = proj(glon, glat)
        loc_txt = f"{country} ({state})" if state else country
        status_plain = "Confirmed QSL" if conf else "Pending QSL"
        title_tip = esc(f"{call} • {grid} • {loc_txt} ({band} {mode}) • {mi:,} mi ({km:,} km) • {date_s} • {status_plain}")
        qrz_url = f"https://www.qrz.com/db/{urllib.parse.quote(call)}"

        poly_elems: list[str] = []
        for seg in segs:
            if len(seg) >= 2:
                p_str = " ".join(f"{x},{y}" for x, y in seg)
                poly_elems.append(f'<polyline class="arc-glow" points="{p_str}" fill="none" stroke="{a_glow}" stroke-width="4" stroke-linecap="round"/>')
                poly_elems.append(f'<polyline class="arc-core" points="{p_str}" fill="none" stroke="{a_core}" stroke-width="1.5" stroke-linecap="round"/>')
                poly_elems.append(f'<polyline class="arc-hit" points="{p_str}" fill="none" stroke="transparent" stroke-width="11"/>')

        svg_parts.append(
            f'<a href="{qrz_url}" target="_blank" rel="noopener noreferrer">'
            f'<g id="q{i}" class="qso conf-{conf} dx-{is_dx} cont-{esc(cont)}">'
            f'<title>{title_tip}</title>'
            f'<rect class="grid-box" x="{gx0}" y="{gy0}" width="{gw}" height="{gh}" fill="{g_fill}" stroke="{g_stroke}" stroke-width="1.1"/>'
            + "".join(poly_elems)
            + f'<circle class="end-dot" cx="{ex}" cy="{ey}" r="2.6" fill="#ffffff"/>'
            f'<circle cx="{ex}" cy="{ey}" r="8" fill="transparent"/>'
            f'</g></a>'
        )

    for i, q in enumerate(qsos):
        call, grid, country, state, cont, _, _, _, _, mi, km, conf, date_s, rst_s, rst_r, band, mode = q
        loc_txt = esc(f"{country} ({state})" if state else country)
        rst_txt = f" &bull; RST {esc(rst_s or '--')}/{esc(rst_r or '--')}" if (rst_s or rst_r) else ""
        badge_html = (
            '<strong style="color:#00e5ff">&#9733; Confirmed</strong>'
            if conf
            else '<span style="color:#ff7b54">Pending QSL</span>'
        )
        hud_items.append(
            f'<div id="h{i}" class="hud-item">'
            f'<span><strong style="color:#fff">{esc(call)}</strong> &bull; {esc(grid)} &bull; {loc_txt} ({esc(band)} {esc(mode)})</span>'
            f'<span>{mi:,} mi ({km:,} km){rst_txt} &bull; {esc(date_s)} &bull; {badge_html}</span>'
            f'</div>'
        )

    hx, hy = proj(HOME["lon"], HOME["lat"])
    svg_parts.append(f'<circle cx="{hx}" cy="{hy}" r="10" fill="rgba(255,42,133,0.36)" pointer-events="none"/>')
    svg_parts.append(f'<circle cx="{hx}" cy="{hy}" r="4.5" fill="#ffffff" stroke="#00e5ff" stroke-width="2" pointer-events="none"/>')
    svg_parts.append("</svg>")

    radios_html = [
        '<input class="qw-radio" type="radio" name="kf" id="kf-all" checked />',
        '<input class="qw-radio" type="radio" name="kf" id="kf-conf" />',
        '<input class="qw-radio" type="radio" name="kf" id="kf-dx" />',
    ] + [f'<input class="qw-radio" type="radio" name="kf" id="kf-{c}" />' for c in active_conts] + [
        f'<input class="qw-radio" type="radio" name="kz" id="kz-{z_id}" {"checked" if idx == 0 else ""} />'
        for idx, (z_id, _, _) in enumerate(zoom_presets)
    ]

    filter_labels_html = [
        f'<label class="qw-btn" for="kf-all">All ({stats["total"]})</label>',
        f'<label class="qw-btn" for="kf-conf">Confirmed &#9733; ({stats["confirmed"]})</label>',
        f'<label class="qw-btn" for="kf-dx">DX Only ({stats["dx"]})</label>',
    ] + [
        f'<label class="qw-btn" for="kf-{c}">{cont_labels[c]} ({stats["by_continent"][c]})</label>'
        for c in active_conts
    ]

    zoom_labels_html = [
        f'<label class="qw-zbtn" for="kz-{z_id}" title="Zoom to {z_lbl}">{z_lbl}</label>'
        for z_id, z_lbl, _ in zoom_presets
    ]

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>KF8GNZ • Interactive World Contacts Map (QRZ Sandbox Edition)</title>
  <style>{"".join(css_rules)}</style>
</head>
<body>
  <div class="qw-root">
    {"".join(radios_html)}
    <div class="qw-head">
      <div>
        <div class="qw-title">KF8GNZ &bull; {esc(stats["mode_title"])} Interactive World Contacts</div>
        <div class="qw-sub">Grandville, MI (EN72cv) &bull; Xiegu G90 @ 15W + 130' EFHW &bull; Synced {esc(stats["updated_date"])}</div>
      </div>
      <div style="display:flex;align-items:center;gap:12px;font-size:11.5px;flex-wrap:wrap;">
        <span><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#00e5ff;margin-right:4px;"></span>Confirmed ({stats["confirmed"]})</span>
        <span><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#ff4d8d;margin-right:4px;"></span>Pending ({stats["pending"]})</span>
        <a class="qw-ext" href="https://www.ericvb.com/p/radio.html" target="_blank" rel="noopener noreferrer">Full Wheel-Zoom Map &#8599;</a>
      </div>
    </div>
    <div class="qw-pills">
      <div class="qw-fgrp">{"".join(filter_labels_html)}</div>
    </div>
    <div class="qw-stage">
      <div class="qw-zoombar">{"".join(zoom_labels_html)}</div>
      <div class="qw-pan">{"".join(svg_parts)}</div>
    </div>
    <div class="qw-hud">
      <div class="hud-default">
        <span>Hover any arc or grid square for QSO details (click any station to open on QRZ) &bull; Use top-right buttons to zoom</span>
      </div>
      {"".join(hud_items)}
    </div>
    <div class="qw-stats">
      <div class="qw-stat"><div class="qw-val">{stats["total"]}</div><div class="qw-lbl">{esc(stats["mode_title"])} QSOs</div></div>
      <div class="qw-stat"><div class="qw-val">{stats["grids"]}</div><div class="qw-lbl">Unique Grids</div></div>
      <div class="qw-stat"><div class="qw-val">{stats["countries"]}+</div><div class="qw-lbl">Countries</div></div>
      <div class="qw-stat"><div class="qw-val">{stats["continents"]}</div><div class="qw-lbl">Continents</div></div>
      <div class="qw-stat"><div class="qw-val">{stats["states"]}</div><div class="qw-lbl">US States</div></div>
      <div class="qw-stat"><div class="qw-val" style="color:#ff7b54;">{stats["best_dx"]["mi"]:,} mi</div><div class="qw-lbl">Best DX ({esc(stats["best_dx"]["call"])})</div></div>
    </div>
  </div>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")


def main() -> None:
    fetch_qrz_adif_if_configured()

    adi_file = resolve_latest_adi()
    if not GEO_PATH.exists():
        raise FileNotFoundError(f"Base geometry file not found at {GEO_PATH}")

    records = parse_adif(adi_file.read_text(encoding="utf-8", errors="replace"))
    geo = json.loads(GEO_PATH.read_text(encoding="utf-8"))

    qsos: list[list] = []
    dxcc_set: set[str] = set()
    country_names: set[str] = set()
    us_states: set[str] = set()
    by_cont: dict[str, int] = {}
    bands_seen: set[str] = set()

    for rec in records:
        band = rec.get("band", "").lower()
        mode = rec.get("mode", "").upper()
        if band in EXCLUDE_VHF_BANDS or mode == "FM":
            continue
        grid = rec.get("gridsquare", "").strip().upper()
        coords = grid_to_coords(grid)
        if not coords:
            continue
        lat0, lon0, glat, glon = coords
        if grid[:4] == HOME["grid"][:4] and rec.get("distance", "").isdigit():
            km = max(1, int(rec["distance"]))
            mi = max(1, round(km * 0.621371))
        else:
            mi, km = haversine_mi_km(HOME["lat"], HOME["lon"], glat, glon)

        confirmed = 1 if (
            rec.get("app_qrzlog_status", "").upper() == "C"
            or rec.get("lotw_qsl_rcvd", "").upper() == "Y"
            or rec.get("qsl_rcvd", "").upper() == "Y"
        ) else 0

        raw_date = rec.get("qso_date", "")
        date_fmt = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}" if len(raw_date) == 8 else raw_date
        country = rec.get("country", "Unknown")
        state = rec.get("state", "").upper() if country == "United States" else rec.get("state", "")
        cont = rec.get("cont", "").upper() or "NA"

        if rec.get("dxcc") and not (cont == "EU" and lon0 < -40):
            dxcc_set.add(rec["dxcc"])
        if country:
            country_names.add(country)
        if country == "United States" and state:
            us_states.add(state)
        by_cont[cont] = by_cont.get(cont, 0) + 1
        if band:
            bands_seen.add(band)

        qsos.append(
            [
                rec["call"].upper(),
                grid,
                country,
                state,
                cont,
                lat0,
                lon0,
                glat,
                glon,
                mi,
                km,
                confirmed,
                date_fmt,
                rec.get("rst_sent", ""),
                rec.get("rst_rcvd", ""),
                band or "10m",
                mode or "FT8",
            ]
        )

    best_q = max(qsos, key=lambda x: x[9]) if qsos else ["N/A", "", "", "", "", 0, 0, 0, 0, 0, 0, 0, "", "", "", "", ""]
    confirmed_cnt = sum(1 for q in qsos if q[11])
    total_cnt = len(qsos)
    dx_cnt = sum(1 for q in qsos if q[2] != "United States")
    unique_grids = len({q[1][:4] for q in qsos})
    countries_cnt = len(dxcc_set) if dxcc_set else len(country_names)
    latest_date = max((q[12] for q in qsos if q[12]), default=dt.date.today().isoformat())
    mode_title = "10m FT8" if bands_seen <= {"10m"} else "HF Digital"

    stats = {
        "total": total_cnt,
        "confirmed": confirmed_cnt,
        "pending": total_cnt - confirmed_cnt,
        "dx": dx_cnt,
        "grids": unique_grids,
        "countries": countries_cnt,
        "continents": len(by_cont),
        "states": len(us_states),
        "by_continent": by_cont,
        "best_dx": {"call": best_q[0], "grid": best_q[1], "country": best_q[2], "mi": best_q[9], "km": best_q[10]},
        "mode_title": mode_title,
        "updated_date": latest_date,
        "updated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    (PAGES_ROOT / ".nojekyll").write_text("", encoding="utf-8")
    for img_name in ("KF8GNZ_GTA6_QSL_Grid.jpg", "KF8GNZ_GTA6_Hero_Banner.jpg"):
        src_img = REPO_ROOT / img_name
        if src_img.exists():
            shutil.copyfile(src_img, PAGES_ROOT / img_name)
    (PAGES_ROOT / "index.html").write_text(
        '<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=./radio-map/"><title>KF8GNZ Radio Map</title></head><body><a href="./radio-map/">Open KF8GNZ Live World Contacts Map</a></body></html>\n',
        encoding="utf-8",
    )
    shutil.copyfile(GEO_PATH, DIST_DIR / "geo-data.json")
    (DIST_DIR / "qso-data.json").write_text(
        json.dumps({"home": HOME, "stats": stats, "q": qsos}, separators=(",", ":")),
        encoding="utf-8",
    )
    (DIST_DIR / "embed.js").write_text(EMBED_JS_TEMPLATE.lstrip(), encoding="utf-8")
    (DIST_DIR / "index.html").write_text(INDEX_HTML_TEMPLATE.lstrip(), encoding="utf-8")
    render_qrz_css_widget(geo, qsos, stats, DIST_DIR / "qrz-widget.html")

    render_poster_svg_and_png(
        geo,
        qsos,
        stats,
        DIST_DIR / "KF8GNZ_Digital_Contacts_Map.svg",
        DIST_DIR / "KF8GNZ_Digital_Contacts_Map.png",
    )
    print(
        f"[OK] Built KF8GNZ live map -> {total_cnt} QSOs | {confirmed_cnt} Confirmed | "
        f"{unique_grids} Grids | {countries_cnt} DXCC | {len(us_states)} States"
    )


if __name__ == "__main__":
    main()
