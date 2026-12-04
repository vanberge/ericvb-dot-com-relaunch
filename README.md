# EricVB.com Relaunch & KF8GNZ Live Contacts Hub

Source repository for **[EricVB.com](https://www.ericvb.com/)** (`simple-dark-custom-theme.xml`), **`KF8GNZ` QRZ.com** profile markup (`qrz/`), and the automated **GitHub Pages Live World Contacts Map** (`radio-map/`).

---

## Repository Structure

- **`simple-dark-custom-theme.xml`** — Custom GTA-VI dark-mode Blogger theme for `ericvb.com`
- **`EricVB_GTA6_Header_Banner.jpg`** — Blogger header artwork
- **`KF8GNZ_GTA6_Hero_Banner.jpg` & `KF8GNZ_GTA6_QSL_Grid.jpg`** — `KF8GNZ` QRZ hero & 1:1 digital QSL artwork
- **`qrz/KF8GNZ_QRZ_Source_Code.html` & `qrz/KF8GNZ_QRZ_Custom_Styles.css`** — Version-controlled QRZ biography HTML & CSS
- **`radio-map/`** — Automated single-source QSO map builder (`scripts/build_map.py`, `logbook/`, `geo/`)
- **`.github/workflows/update-radio-map.yml`** — GitHub Actions workflow deploying live map assets to `https://vanberge.github.io/ericvb-dot-com-relaunch/radio-map/`

---

## Live Radio Contacts Map — Setup & Embeds

### 1. Enable GitHub Pages (One-Time)
1. In this repository on GitHub, go to **Settings → Pages**.
2. Under **Build and deployment → Source**, select **`GitHub Actions`**.

### 2. Automatic vs. Manual QSO Sync
- **Zero-Touch QRZ API Mode *(Recommended — uses your QRZ XML Subscription)*:**
  1. Copy your Logbook API Key from **QRZ Logbook → Settings**.
  2. Go to **Settings → Secrets and variables → Actions → New repository secret**:
     - **Name:** `QRZ_LOGBOOK_API_KEY`
     - **Secret:** *(paste your QRZ Logbook API key)*
  3. GitHub Actions will automatically pull new QSOs & confirmations once a night around **10:23 PM EST** (`23 3 * * *` UTC — or immediately anytime you click **Actions → Sync & Deploy KF8GNZ Live Contacts Map → Run workflow**).
- **Manual ADIF Upload Mode:**
  - Upload/drop any fresh `.adi` export from QRZ or `WSJT-X` into [`radio-map/logbook/`](./radio-map/logbook/) (no renaming required—`build_map.py` automatically picks the newest `.adi` file!).

---

### 3. One-Time Copy-Paste Snippets (Never Need to Re-Paste!)

#### A. Blogger Radio Page (`ericvb.com/p/radio.html`) & Any Blog Post
Switch Blogger to **`<> HTML view`** and paste these **2 lines**:

```html
<div class="kf8gnz-live-map"></div>
<script src="https://vanberge.github.io/ericvb-dot-com-relaunch/radio-map/embed.js" defer></script>
```

#### B. Full-Screen Interactive Explorer & Searchable QSO Table
- Live URL: `https://vanberge.github.io/ericvb-dot-com-relaunch/radio-map/`

#### C. QRZ.com Biography (`qrz.com/db/KF8GNZ`)
Paste [`qrz/KF8GNZ_QRZ_Source_Code.html`](./qrz/KF8GNZ_QRZ_Source_Code.html) into QRZ's **Source** editor *(important: click the **Save** icon while still in **Source** mode so CKEditor's visual mode doesn't strip the `<iframe>`)*. It embeds:
- **`qrz-widget.html`** (`https://vanberge.github.io/ericvb-dot-com-relaunch/radio-map/qrz-widget.html`) — a **100% Zero-JavaScript (Pure CSS + Inline SVG)** interactive map engineered specifically to run inside QRZ's scriptless `sandbox` iframe (continent/status filter pills, smooth region zoom buttons, hover QSO readouts, and clickable QRZ station links), backed automatically by the `2400×1350` `KF8GNZ_Digital_Contacts_Map.png` fallback!
