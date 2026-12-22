"""
Modern PC Web Studio (/studio) for ultra-customizing the iPad Stream Deck & OpenDeck bridge.
"""

STUDIO_HTML = r"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>iPad Stream Deck — Studio &amp; OpenDeck</title>
<style>
:root {
  --bg: #0d1117;
  --panel: #161b22;
  --panel2: #1c222b;
  --border: #30363d;
  --text: #e6edf3;
  --muted: #8b949e;
  --accent: #2f81f7;
  --purple: #8957e5;
  --green: #238636;
  --red: #da3633;
  --radius: 12px;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
  background: var(--bg);
  color: var(--text);
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
header {
  height: 58px;
  background: var(--panel);
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 18px;
  gap: 12px;
  flex-shrink: 0;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  font-weight: 700;
  font-size: 16px;
}
.brand .pill {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(137, 87, 229, 0.2);
  color: #c297ff;
  border: 1px solid rgba(137, 87, 229, 0.5);
}
.nav-tabs {
  display: flex;
  gap: 6px;
}
.nav-tab {
  background: transparent;
  color: var(--muted);
  border: 1px solid transparent;
  padding: 7px 14px;
  border-radius: 8px;
  cursor: pointer;
  font-weight: 600;
  font-size: 13px;
}
.nav-tab:hover { color: var(--text); background: var(--panel2); }
.nav-tab.active {
  background: var(--accent);
  color: #fff;
}
.nav-tab.od.active { background: var(--purple); }
.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.badge-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  padding: 5px 10px;
  border-radius: 999px;
  background: var(--panel2);
  border: 1px solid var(--border);
  color: var(--muted);
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #6e7681;
}
.dot.on { background: #3fb950; box-shadow: 0 0 8px #3fb950; }
button, .btn {
  background: var(--panel2);
  color: var(--text);
  border: 1px solid var(--border);
  padding: 7px 12px;
  border-radius: 8px;
  cursor: pointer;
  font-size: 13px;
  font-weight: 600;
  transition: 0.15s;
}
button:hover { border-color: #58a6ff; }
button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
button.purple { background: var(--purple); border-color: var(--purple); color: #fff; }
button.success { background: var(--green); border-color: var(--green); color: #fff; }
button.danger { background: rgba(218, 54, 51, 0.18); border-color: var(--red); color: #ff7b72; }
button.sm { padding: 4px 9px; font-size: 12px; }

main {
  flex: 1;
  display: flex;
  overflow: hidden;
}
.view {
  display: none;
  flex: 1;
  overflow: hidden;
}
.view.active { display: flex; }

/* Left sidebar (Pages) */
.sidebar {
  width: 220px;
  background: var(--panel);
  border-right: 1px solid var(--border);
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  overflow-y: auto;
}
.sidebar h3 {
  margin: 0 0 4px;
  font-size: 12px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--muted);
}
.page-item {
  padding: 9px 10px;
  border-radius: 8px;
  background: var(--panel2);
  border: 1px solid var(--border);
  cursor: pointer;
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
  font-weight: 600;
}
.page-item.active {
  border-color: var(--accent);
  background: rgba(47, 129, 247, 0.15);
}
.page-meta { font-size: 11px; color: var(--muted); font-weight: 400; }

/* Center stage (iPad Preview) */
.stage {
  flex: 1;
  display: flex;
  flex-direction: column;
  padding: 18px;
  overflow: auto;
  align-items: center;
  justify-content: flex-start;
  gap: 14px;
}
.stage-toolbar {
  width: 100%;
  max-width: 820px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: var(--panel);
  padding: 10px 14px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
}
.ipad-frame {
  width: 100%;
  max-width: 820px;
  aspect-ratio: 4 / 3;
  background: #08090c;
  border-radius: 26px;
  border: 10px solid #22262e;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.55);
  padding: 14px;
  display: flex;
  flex-direction: column;
  background-size: cover;
  background-position: center;
  position: relative;
}
.deck-grid {
  flex: 1;
  display: grid;
  gap: 12px;
}
.slot {
  background: #202530;
  border: 2px solid #323949;
  border-radius: 14px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  position: relative;
  overflow: hidden;
  user-select: none;
  transition: transform 0.1s, border-color 0.15s;
  padding: 6px;
  text-align: center;
}
.slot:hover { border-color: #58a6ff; transform: translateY(-1px); }
.slot.selected { border-color: #fff !important; box-shadow: 0 0 0 3px rgba(47, 129, 247, 0.7); }
.slot.empty { background: rgba(255, 255, 255, 0.03); border: 2px dashed #2e3542; color: #525c6b; }
.slot.drag-over { border-color: #3fb950 !important; transform: scale(1.03); }
.slot img.slot-img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  z-index: 1;
}
.slot-content { position: relative; z-index: 2; pointer-events: none; max-width: 100%; }
.slot-icon { font-size: 24px; font-weight: 700; line-height: 1.2; text-shadow: 0 1px 3px rgba(0,0,0,0.8); }
.slot-label { font-size: 12px; font-weight: 700; margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-shadow: 0 1px 3px rgba(0,0,0,0.9); }
.slot-sub { font-size: 10px; opacity: 0.78; }
.slot-badge {
  position: absolute; top: 5px; right: 6px; z-index: 3;
  font-size: 9px; padding: 1px 5px; border-radius: 5px;
  background: rgba(0,0,0,0.55); color: #fff; font-weight: 700;
}

/* Right inspector */
.inspector {
  width: 370px;
  background: var(--panel);
  border-left: 1px solid var(--border);
  padding: 16px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.inspector h2 {
  margin: 0;
  font-size: 15px;
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.field label {
  font-size: 12px;
  color: var(--muted);
  font-weight: 600;
}
.row { display: flex; gap: 8px; align-items: center; }
.row > * { flex: 1; }
input[type="text"], input[type="number"], select, textarea {
  background: var(--bg);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 13px;
  font-family: inherit;
  width: 100%;
}
input[type="color"] {
  width: 100%;
  height: 36px;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 2px;
  cursor: pointer;
}
textarea { min-height: 70px; resize: vertical; font-family: ui-monospace, monospace; font-size: 12px; }
.card {
  background: var(--panel2);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.card-title { font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; color: #79c0ff; }
.icon-presets {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.icon-chip {
  padding: 4px 8px;
  font-size: 13px;
  border-radius: 6px;
  background: var(--bg);
  border: 1px solid var(--border);
  cursor: pointer;
}
.icon-chip:hover { border-color: var(--accent); }
.asset-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 6px;
}
.asset-thumb {
  aspect-ratio: 1;
  border-radius: 8px;
  border: 1px solid var(--border);
  overflow: hidden;
  cursor: pointer;
  background: var(--bg);
}
.asset-thumb img { width: 100%; height: 100%; object-fit: cover; }
.asset-thumb:hover { border-color: var(--accent); }

/* Full-width panels for Theme & OpenDeck views */
.panel-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 24px;
  display: flex;
  justify-content: center;
}
.panel-inner {
  width: 100%;
  max-width: 960px;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 18px;
  align-content: start;
}
.panel-inner .full { grid-column: 1 / -1; }
.theme-cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(130px, 1fr));
  gap: 10px;
}
.theme-card {
  padding: 12px;
  border-radius: 10px;
  border: 2px solid var(--border);
  cursor: pointer;
  text-align: center;
  font-size: 12px;
  font-weight: 700;
}
.theme-card.active { border-color: #fff; box-shadow: 0 0 0 2px var(--accent); }
.toast {
  position: fixed;
  bottom: 18px;
  right: 18px;
  background: #238636;
  color: #fff;
  padding: 10px 16px;
  border-radius: 10px;
  font-size: 13px;
  font-weight: 600;
  box-shadow: 0 8px 24px rgba(0,0,0,0.4);
  opacity: 0;
  transform: translateY(10px);
  transition: 0.2s;
  pointer-events: none;
  z-index: 1000;
}
.toast.show { opacity: 1; transform: translateY(0); }
.toast.err { background: var(--red); }
.macro-step {
  display: flex;
  gap: 6px;
  align-items: center;
  background: var(--bg);
  padding: 6px;
  border-radius: 8px;
  border: 1px solid var(--border);
}
</style>
</head>
<body>

<header>
  <div class="brand">
    <span>iPad Stream Deck Studio</span>
    <span class="pill">OpenDeck Ready</span>
  </div>

  <div class="nav-tabs">
    <button class="nav-tab active" data-view="editor">Éditeur de Deck</button>
    <button class="nav-tab od" data-view="opendeck">OpenDeck Live</button>
    <button class="nav-tab" data-view="theme">Thème &amp; Design</button>
  </div>

  <div class="header-actions">
    <div class="badge-status" id="od-badge">
      <span class="dot" id="od-dot"></span>
      <span id="od-badge-text">OpenDeck : hors ligne</span>
    </div>
    <button onclick="window.open('/', '_blank')">Aperçu iPad</button>
    <button class="success" onclick="saveConfig()">Sauvegarder</button>
  </div>
</header>

<main>
  <!-- VIEW 1: DECK EDITOR -->
  <section class="view active" id="view-editor">
    <aside class="sidebar">
      <h3>Pages &amp; Dossiers</h3>
      <div id="page-list"></div>
      <button class="primary" onclick="addPage()">+ Nouvelle Page</button>
      <hr style="border:0;border-top:1px solid var(--border);width:100%">
      <h3>Import / Export</h3>
      <button onclick="exportJson()">Exporter JSON</button>
      <button onclick="document.getElementById('import-file').click()">Importer JSON</button>
      <input type="file" id="import-file" accept=".json" style="display:none" onchange="importJson(event)">
    </aside>

    <div class="stage">
      <div class="stage-toolbar">
        <div class="row" style="max-width:440px;">
          <input type="text" id="page-name" placeholder="Nom de la page" onchange="updatePageMeta()">
          <select id="page-cols" onchange="updatePageMeta()" style="max-width:110px;">
            <option value="2">2 col</option><option value="3">3 col</option><option value="4">4 col</option>
            <option value="5">5 col</option><option value="6">6 col</option><option value="7">7 col</option><option value="8">8 col</option>
          </select>
          <select id="page-rows" onchange="updatePageMeta()" style="max-width:110px;">
            <option value="2">2 lig</option><option value="3">3 lig</option><option value="4">4 lig</option>
            <option value="5">5 lig</option><option value="6">6 lig</option>
          </select>
        </div>
        <div class="row" style="flex:0 0 auto;">
          <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:5px;white-space:nowrap;">
            <input type="checkbox" id="page-hidden" onchange="updatePageMeta()"> Sous-dossier (caché des onglets)
          </label>
          <button class="danger sm" onclick="deleteCurrentPage()">Supprimer page</button>
        </div>
      </div>

      <div class="ipad-frame" id="editor-ipad-frame">
        <div class="deck-grid" id="editor-grid"></div>
      </div>
      <div style="font-size:12px;color:var(--muted);">
        Astuce : clique sur une case pour l'éditer, ou <b>glisse-dépose</b> un bouton sur un autre pour les échanger !
      </div>
    </div>

    <aside class="inspector" id="inspector">
      <h2>
        <span id="insp-title">Bouton #1</span>
        <div style="display:flex;gap:6px;">
          <button class="sm primary" onclick="testSelectedButton()">Tester</button>
          <button class="sm danger" onclick="clearSelectedButton()">Vider</button>
        </div>
      </h2>

      <div class="card">
        <div class="card-title">Apparence</div>
        <div class="row">
          <div class="field"><label>Label</label><input type="text" id="b-label" oninput="applyBtnEdits()"></div>
          <div class="field"><label>Sous-titre</label><input type="text" id="b-sub" oninput="applyBtnEdits()"></div>
        </div>
        <div class="row">
          <div class="field"><label>Icône / Texte</label><input type="text" id="b-icon" oninput="applyBtnEdits()"></div>
          <div class="field"><label>Badge (coin haut)</label><input type="text" id="b-badge" placeholder="ex: OBS" oninput="applyBtnEdits()"></div>
        </div>
        <div class="icon-presets" id="icon-presets"></div>
        <div class="row">
          <div class="field"><label>Couleur 1</label><input type="color" id="b-color" onchange="applyBtnEdits()"></div>
          <div class="field"><label>Dégradé (opt.)</label><input type="color" id="b-color2" onchange="applyBtnEdits()"></div>
          <div class="field"><label>Bordure</label><input type="color" id="b-border" onchange="applyBtnEdits()"></div>
          <div class="field"><label>Texte</label><input type="color" id="b-text" onchange="applyBtnEdits()"></div>
        </div>
        <div class="row">
          <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:5px;">
            <input type="checkbox" id="b-use-grad" onchange="applyBtnEdits()"> Activer dégradé
          </label>
        </div>
        <div class="field">
          <label>Image personnalisée (PNG/JPG/GIF)</label>
          <div class="row">
            <input type="text" id="b-image" placeholder="/assets/..." oninput="applyBtnEdits()">
            <button class="sm" style="flex:0 0 auto;" onclick="document.getElementById('btn-img-upload').click()">Upload</button>
            <button class="sm danger" style="flex:0 0 auto;" onclick="document.getElementById('b-image').value='';applyBtnEdits()">X</button>
            <input type="file" id="btn-img-upload" accept="image/*" style="display:none" onchange="uploadBtnImage(event)">
          </div>
          <div class="asset-grid" id="asset-gallery"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-title">Widget Dynamique (optionnel)</div>
        <select id="b-widget" onchange="applyBtnEdits()">
          <option value="">Aucun (statique)</option>
          <option value="clock">Horloge (HH:MM)</option>
          <option value="date">Date du jour</option>
          <option value="cpu">CPU (%)</option>
          <option value="ram">RAM (%)</option>
          <option value="volume">Volume Audio (% + contrôles -/+)</option>
          <option value="media">Média en cours (playerctl)</option>
          <option value="gpu_usage">CG Usage (%)</option>
          <option value="gpu_vram">CG VRAM Usage</option>
          <option value="gpu_enc">CG Encodage (%)</option>
          <option value="gpu_dec">CG Décodage (%)</option>
        </select>
      </div>

      <div class="card">
        <div class="card-title">Action au clic</div>
        <div class="field">
          <label>Type d'action</label>
          <select id="b-type" onchange="onActionTypeChange()">
            <option value="shell">Commande Shell Linux</option>
            <option value="key">Raccourci Clavier (xdotool / wtype)</option>
            <option value="opendeck_key">Touche OpenDeck (virtuelle)</option>
            <option value="multi">Multi-Action / Macro</option>
            <option value="page">Changer de Page / Ouvrir Dossier</option>
            <option value="url">Ouvrir une URL</option>
            <option value="webhook">Webhook HTTP (GET/POST)</option>
            <option value="streamcontroller">StreamController CLI</option>
            <option value="streamdeck_ui">streamdeck-ui CLI</option>
          </select>
        </div>

        <div id="action-fields"></div>

        <div style="border-top:1px solid var(--border);padding-top:10px;margin-top:4px;">
          <label style="font-size:12px;font-weight:700;display:flex;align-items:center;gap:6px;">
            <input type="checkbox" id="b-toggle" onchange="onToggleCheckbox()"> Mode Toggle (2 états ON / OFF)
          </label>
          <div id="toggle-fields" style="display:none;margin-top:10px;display:flex;flex-direction:column;gap:8px;">
            <div class="row">
              <div class="field"><label>Label ON</label><input type="text" id="b-on-label" oninput="applyBtnEdits()"></div>
              <div class="field"><label>Icône ON</label><input type="text" id="b-on-icon" oninput="applyBtnEdits()"></div>
            </div>
            <div class="row">
              <div class="field"><label>Couleur ON</label><input type="color" id="b-on-color" onchange="applyBtnEdits()"></div>
              <div class="field"><label>Commande ON (opt.)</label><input type="text" id="b-on-cmd" placeholder="Laisse vide = même action" oninput="applyBtnEdits()"></div>
            </div>
          </div>
        </div>
      </div>
    </aside>
  </section>

  <!-- VIEW 2: OPENDECK LIVE -->
  <section class="view" id="view-opendeck">
    <div class="panel-scroll">
      <div class="panel-inner">
        <div class="card full">
          <div class="card-title">Intégration Native OpenDeck (Périphérique Virtuel)</div>
          <p style="margin:0;font-size:13px;color:var(--muted);line-height:1.5;">
            Grâce au plugin <b>com.ipad.streamdeck.sdPlugin</b>, ton iPad apparaît directement dans <b>OpenDeck</b> comme un vrai Stream Deck matériel !
            Tous tes plugins OpenDeck (OBS, Discord, Spotify, Twitch, Soundpad, Starterpack, Dossiers, Profils, Multi-Actions) s'affichent en direct sur ton iPad avec leurs vraies icônes.
          </p>
          <div class="row" style="margin-top:6px;">
            <button class="purple" onclick="installOpenDeckPlugin()">Installer le plugin dans OpenDeck (1 clic)</button>
            <button onclick="rerenderOpenDeck()">Forcer le rafraîchissement des icônes</button>
          </div>
          <div id="od-install-msg" style="font-size:12px;color:#7ee787;"></div>
        </div>

        <div class="card">
          <div class="card-title">Configuration du périphérique virtuel</div>
          <div class="field">
            <label>Nom dans OpenDeck</label>
            <input type="text" id="od-name" value="iPad Stream Deck">
          </div>
          <div class="row">
            <div class="field">
              <label>Colonnes</label>
              <input type="number" id="od-cols" min="1" max="10" value="5">
            </div>
            <div class="field">
              <label>Lignes</label>
              <input type="number" id="od-rows" min="1" max="8" value="3">
            </div>
          </div>
          <label style="font-size:13px;display:flex;align-items:center;gap:8px;">
            <input type="checkbox" id="od-default" onchange="saveOpenDeckSettings()"> Ouvrir l'iPad en mode OpenDeck par défaut
          </label>
          <button class="primary" onclick="saveOpenDeckSettings()">Appliquer la grille dans OpenDeck</button>
        </div>

        <div class="card">
          <div class="card-title">Aperçu Live OpenDeck (cliquable)</div>
          <div id="od-preview-grid" class="deck-grid" style="min-height:220px;background:#08090c;padding:10px;border-radius:12px;border:1px solid var(--border);"></div>
        </div>
      </div>
    </div>
  </section>

  <!-- VIEW 3: THEME & DESIGN -->
  <section class="view" id="view-theme">
    <div class="panel-scroll">
      <div class="panel-inner">
        <div class="card full">
          <div class="card-title">Thèmes Prédéfinis</div>
          <div class="theme-cards" id="theme-cards"></div>
        </div>

        <div class="card">
          <div class="card-title">Couleurs &amp; Fond d'écran</div>
          <div class="row">
            <div class="field"><label>Couleur de fond</label><input type="color" id="t-bg" onchange="applyThemeEdits()"></div>
            <div class="field"><label>Couleur d'accent</label><input type="color" id="t-accent" onchange="applyThemeEdits()"></div>
          </div>
          <div class="field">
            <label>Fond d'écran (Wallpaper)</label>
            <div class="row">
              <input type="text" id="t-wallpaper" placeholder="/assets/..." oninput="applyThemeEdits()">
              <button class="sm" style="flex:0 0 auto;" onclick="document.getElementById('wp-upload').click()">Upload</button>
              <button class="sm danger" style="flex:0 0 auto;" onclick="document.getElementById('t-wallpaper').value='';applyThemeEdits()">X</button>
              <input type="file" id="wp-upload" accept="image/*" style="display:none" onchange="uploadWallpaper(event)">
            </div>
          </div>
          <div class="field">
            <label>Luminosité iPad (<span id="t-bright-val">100</span>%)</label>
            <input type="range" id="t-brightness" min="15" max="100" value="100" oninput="document.getElementById('t-bright-val').textContent=this.value;applyThemeEdits()">
          </div>
          <label style="font-size:13px;display:flex;align-items:center;gap:8px;">
            <input type="checkbox" id="t-hide-bar" onchange="applyThemeEdits()"> Masquer la barre du haut (mode plein écran kiosk)
          </label>
        </div>

        <div class="card">
          <div class="card-title">Géométrie &amp; Typographie</div>
          <div class="row">
            <div class="field"><label>Arrondi boutons (px)</label><input type="number" id="t-radius" min="0" max="40" value="16" oninput="applyThemeEdits()"></div>
            <div class="field"><label>Espacement (px)</label><input type="number" id="t-spacing" min="2" max="30" value="12" oninput="applyThemeEdits()"></div>
          </div>
          <div class="row">
            <div class="field"><label>Profondeur 3D (px)</label><input type="number" id="t-depth" min="0" max="12" value="4" oninput="applyThemeEdits()"></div>
            <div class="field"><label>Taille texte (px)</label><input type="number" id="t-font" min="10" max="28" value="14" oninput="applyThemeEdits()"></div>
            <div class="field"><label>Taille icône (px)</label><input type="number" id="t-icon" min="16" max="54" value="30" oninput="applyThemeEdits()"></div>
          </div>
        </div>

        <div class="card full">
          <div class="card-title">CSS Personnalisé (injecté sur l'iPad)</div>
          <textarea id="t-css" placeholder="/* Exemple: .deck-btn { border-width: 3px; } */" oninput="applyThemeEdits()"></textarea>
        </div>
      </div>
    </div>
  </section>
</main>

<div class="toast" id="toast"></div>

<script>
let config = null;
let currentPage = 0;
let selectedIdx = 0;
let assets = [];
let dragSrcIdx = null;
let odState = { connected: false, device: { name: "iPad Stream Deck", rows: 3, columns: 5 }, imageVersions: {}, version: -1 };
let lastRenderedOdVersion = -1;

const ICON_PRESETS = ["▶", "⏸", "⏮", "⏭", "🔊", "🔉", "🔇", "🎙", "🎬", "🔴", "📷", "💻", "🌐", "💬", "🎮", "⚡", "🔒", "📂", "🏠", "⚙", "⏱", "🔥", "🎵", "📌"];
const THEME_PRESETS = [
  { id: "dark_pro", name: "Dark Pro", bg: "#111318", accent: "#2f6fed" },
  { id: "oled_black", name: "OLED Black", bg: "#000000", accent: "#58a6ff" },
  { id: "cyberpunk", name: "Cyberpunk", bg: "#0b0716", accent: "#ff2a85" },
  { id: "retro_terminal", name: "Terminal", bg: "#061108", accent: "#2ea043" },
  { id: "ocean_glass", name: "Ocean Glass", bg: "#0b192c", accent: "#00b4d8" },
  { id: "streamdeck_classic", name: "SD Classic", bg: "#161616", accent: "#0099ff" },
  { id: "minimal_light", name: "Minimal Light", bg: "#eef1f6", accent: "#2f6fed" }
];

function toast(msg, isErr = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = "toast show" + (isErr ? " err" : "");
  setTimeout(() => { el.className = "toast"; }, 2600);
}

// Navigation tabs
document.querySelectorAll(".nav-tab").forEach(tab => {
  tab.onclick = () => {
    document.querySelectorAll(".nav-tab").forEach(t => t.classList.remove("active"));
    document.querySelectorAll(".view").forEach(v => v.classList.remove("active"));
    tab.classList.add("active");
    document.getElementById("view-" + tab.dataset.view).classList.add("active");
  };
});

async function loadAll() {
  const [cfgRes, assetsRes] = await Promise.all([
    fetch("/api/config"),
    fetch("/api/assets")
  ]);
  config = await cfgRes.json();
  assets = (await assetsRes.json()).assets || [];
  if (!config.theme) config.theme = { preset: "dark_pro", radius: 16, spacing: 12, shadowDepth: 4, fontSize: 14, iconSize: 30, brightness: 100 };
  if (!config.opendeck) config.opendeck = { enabled: true, defaultMode: false, deviceName: "iPad Stream Deck", rows: 3, columns: 5 };
  if (!config.pages || !config.pages.length) config.pages = [{ name: "Principal", cols: 5, rows: 3, buttons: [] }];

  renderIconPresets();
  renderThemeCards();
  renderAssetGallery();
  loadThemeInputs();
  loadOpenDeckInputs();
  renderPages();
  renderEditorGrid();
  selectButton(0);
}

function renderIconPresets() {
  const wrap = document.getElementById("icon-presets");
  wrap.innerHTML = "";
  ICON_PRESETS.forEach(ic => {
    const span = document.createElement("span");
    span.className = "icon-chip";
    span.textContent = ic;
    span.onclick = () => {
      document.getElementById("b-icon").value = ic;
      applyBtnEdits();
    };
    wrap.appendChild(span);
  });
}

function renderThemeCards() {
  const wrap = document.getElementById("theme-cards");
  wrap.innerHTML = "";
  THEME_PRESETS.forEach(t => {
    const div = document.createElement("div");
    div.className = "theme-card" + (config.theme.preset === t.id ? " active" : "");
    div.style.background = t.bg;
    div.style.color = t.id === "minimal_light" ? "#111" : "#fff";
    div.innerHTML = `<div style="height:6px;border-radius:3px;background:${t.accent};margin-bottom:8px;"></div>${t.name}`;
    div.onclick = () => {
      config.theme.preset = t.id;
      config.theme.background = t.bg;
      config.theme.accent = t.accent;
      loadThemeInputs();
      renderThemeCards();
      renderEditorGrid();
    };
    wrap.appendChild(div);
  });
}

function renderAssetGallery() {
  const wrap = document.getElementById("asset-gallery");
  wrap.innerHTML = "";
  assets.forEach(a => {
    const div = document.createElement("div");
    div.className = "asset-thumb";
    div.title = a;
    div.innerHTML = `<img src="${a}">`;
    div.onclick = () => {
      document.getElementById("b-image").value = a;
      applyBtnEdits();
    };
    wrap.appendChild(div);
  });
}

function renderPages() {
  const list = document.getElementById("page-list");
  list.innerHTML = "";
  config.pages.forEach((p, idx) => {
    const div = document.createElement("div");
    div.className = "page-item" + (idx === currentPage ? " active" : "");
    const c = p.cols || config.cols || 5;
    const r = p.rows || config.rows || 3;
    div.innerHTML = `<span>${p.hidden ? "📂 " : ""}${p.name || ("Page " + (idx + 1))}</span><span class="page-meta">${c}×${r}</span>`;
    div.onclick = () => {
      currentPage = idx;
      selectedIdx = 0;
      renderPages();
      renderEditorGrid();
      selectButton(0);
    };
    list.appendChild(div);
  });
  const cur = config.pages[currentPage];
  document.getElementById("page-name").value = cur.name || "";
  document.getElementById("page-cols").value = String(cur.cols || config.cols || 5);
  document.getElementById("page-rows").value = String(cur.rows || config.rows || 3);
  document.getElementById("page-hidden").checked = !!cur.hidden;
}

function addPage() {
  config.pages.push({ name: "Page " + (config.pages.length + 1), cols: 5, rows: 3, buttons: [] });
  currentPage = config.pages.length - 1;
  selectedIdx = 0;
  renderPages();
  renderEditorGrid();
  selectButton(0);
}

function deleteCurrentPage() {
  if (config.pages.length <= 1) { toast("Impossible de supprimer la dernière page", true); return; }
  config.pages.splice(currentPage, 1);
  currentPage = Math.max(0, currentPage - 1);
  selectedIdx = 0;
  renderPages();
  renderEditorGrid();
  selectButton(0);
}

function updatePageMeta() {
  const p = config.pages[currentPage];
  p.name = document.getElementById("page-name").value || "Page";
  p.cols = parseInt(document.getElementById("page-cols").value, 10) || 5;
  p.rows = parseInt(document.getElementById("page-rows").value, 10) || 3;
  p.hidden = document.getElementById("page-hidden").checked;
  renderPages();
  renderEditorGrid();
}

function ensureButtonsArray(page) {
  const total = (page.cols || 5) * (page.rows || 3);
  if (!page.buttons) page.buttons = [];
  while (page.buttons.length < total) page.buttons.push(null);
  return total;
}

function renderEditorGrid() {
  const page = config.pages[currentPage];
  const cols = page.cols || config.cols || 5;
  const rows = page.rows || config.rows || 3;
  const total = ensureButtonsArray(page);

  const frame = document.getElementById("editor-ipad-frame");
  frame.style.backgroundColor = config.theme.background || "#111318";
  frame.style.backgroundImage = config.theme.wallpaper ? `url('${config.theme.wallpaper}')` : "none";

  const grid = document.getElementById("editor-grid");
  grid.style.gridTemplateColumns = `repeat(${cols}, 1fr)`;
  grid.style.gridTemplateRows = `repeat(${rows}, 1fr)`;
  grid.style.gap = (config.theme.spacing || 12) + "px";
  grid.innerHTML = "";

  for (let i = 0; i < total; i++) {
    const b = page.buttons[i];
    const slot = document.createElement("div");
    const isEmpty = !b || (!b.label && !b.icon && !b.image && !b.type && !b.widget);
    slot.className = "slot" + (isEmpty ? " empty" : "") + (i === selectedIdx ? " selected" : "");
    slot.style.borderRadius = (config.theme.radius || 16) + "px";
    slot.draggable = true;

    if (!isEmpty) {
      if (b.color && b.color2) {
        slot.style.background = `linear-gradient(180deg, ${b.color}, ${b.color2})`;
      } else if (b.color) {
        slot.style.background = b.color;
      }
      if (b.borderColor || b.color) slot.style.borderColor = b.borderColor || b.color;
      if (b.textColor) slot.style.color = b.textColor;
      if (b.image) {
        const img = document.createElement("img");
        img.className = "slot-img";
        img.src = b.image;
        slot.appendChild(img);
      }
      if (b.badge) {
        const bd = document.createElement("span");
        bd.className = "slot-badge";
        bd.textContent = b.badge;
        slot.appendChild(bd);
      }
      const c = document.createElement("div");
      c.className = "slot-content";
      c.innerHTML = `
        <div class="slot-icon">${b.icon || (b.widget ? "[" + b.widget + "]" : "")}</div>
        <div class="slot-label">${b.label || ""}</div>
        ${b.subtitle ? `<div class="slot-sub">${b.subtitle}</div>` : ""}
      `;
      slot.appendChild(c);
    } else {
      slot.innerHTML = `<span style="font-size:11px;opacity:0.45;">+ #${i + 1}</span>`;
    }

    slot.onclick = () => selectButton(i);
    slot.ondragstart = () => { dragSrcIdx = i; };
    slot.ondragover = (e) => { e.preventDefault(); slot.classList.add("drag-over"); };
    slot.ondragleave = () => { slot.classList.remove("drag-over"); };
    slot.ondrop = (e) => {
      e.preventDefault();
      slot.classList.remove("drag-over");
      if (dragSrcIdx === null || dragSrcIdx === i) return;
      const tmp = page.buttons[dragSrcIdx];
      page.buttons[dragSrcIdx] = page.buttons[i];
      page.buttons[i] = tmp;
      selectedIdx = i;
      renderEditorGrid();
      selectButton(i);
    };
    grid.appendChild(slot);
  }
}

function getSelectedBtn(createIfMissing = false) {
  const page = config.pages[currentPage];
  ensureButtonsArray(page);
  if (!page.buttons[selectedIdx] && createIfMissing) {
    page.buttons[selectedIdx] = { label: "", icon: "", color: "#202530", type: "shell", command: "" };
  }
  return page.buttons[selectedIdx];
}

function selectButton(idx) {
  selectedIdx = idx;
  renderEditorGrid();
  document.getElementById("insp-title").textContent = "Bouton #" + (idx + 1);
  const b = getSelectedBtn(false) || {};

  document.getElementById("b-label").value = b.label || "";
  document.getElementById("b-sub").value = b.subtitle || "";
  document.getElementById("b-icon").value = b.icon || "";
  document.getElementById("b-badge").value = b.badge || "";
  document.getElementById("b-color").value = b.color || "#202530";
  document.getElementById("b-color2").value = b.color2 || "#10131a";
  document.getElementById("b-use-grad").checked = !!b.color2;
  document.getElementById("b-border").value = b.borderColor || b.color || "#323949";
  document.getElementById("b-text").value = b.textColor || "#ffffff";
  document.getElementById("b-image").value = b.image || "";
  document.getElementById("b-widget").value = b.widget || "";
  document.getElementById("b-type").value = b.type || "shell";

  document.getElementById("b-toggle").checked = !!b.toggle;
  const stOn = b.stateOn || {};
  document.getElementById("b-on-label").value = stOn.label || "";
  document.getElementById("b-on-icon").value = stOn.icon || "";
  document.getElementById("b-on-color").value = stOn.color || "#238636";
  document.getElementById("b-on-cmd").value = stOn.command || "";
  document.getElementById("toggle-fields").style.display = b.toggle ? "flex" : "none";

  renderActionFields(b);
}

function onActionTypeChange() {
  const b = getSelectedBtn(true);
  b.type = document.getElementById("b-type").value;
  renderActionFields(b);
  renderEditorGrid();
}

function onToggleCheckbox() {
  const checked = document.getElementById("b-toggle").checked;
  document.getElementById("toggle-fields").style.display = checked ? "flex" : "none";
  applyBtnEdits();
}

function renderActionFields(b) {
  const type = document.getElementById("b-type").value;
  const wrap = document.getElementById("action-fields");
  wrap.innerHTML = "";

  if (type === "shell") {
    wrap.innerHTML = `<div class="field"><label>Commande Linux</label><input type="text" id="a-cmd" value="${(b.command || "").replace(/"/g, "&quot;")}" placeholder="ex: playerctl play-pause" oninput="applyBtnEdits()"></div>`;
  } else if (type === "key") {
    wrap.innerHTML = `<div class="field"><label>Raccourci (ex: ctrl+alt+1, F13, Print)</label><input type="text" id="a-keys" value="${(b.keys || "").replace(/"/g, "&quot;")}" oninput="applyBtnEdits()"></div>`;
  } else if (type === "opendeck_key") {
    wrap.innerHTML = `<div class="field"><label>Numéro de touche OpenDeck (0 = 1ère touche)</label><input type="number" id="a-odpos" min="0" max="63" value="${b.position || 0}" oninput="applyBtnEdits()"></div>`;
  } else if (type === "page") {
    const opts = config.pages.map((p, i) => `<option value="${p.name}" ${b.targetPage === p.name ? "selected" : ""}>${p.name}</option>`).join("") +
      `<option value="opendeck" ${b.targetPage === "opendeck" ? "selected" : ""}>Mode OpenDeck</option>`;
    wrap.innerHTML = `<div class="field"><label>Page cible</label><select id="a-target" onchange="applyBtnEdits()">${opts}</select></div>`;
  } else if (type === "url") {
    wrap.innerHTML = `<div class="field"><label>URL à ouvrir</label><input type="text" id="a-url" value="${(b.url || "").replace(/"/g, "&quot;")}" placeholder="https://..." oninput="applyBtnEdits()"></div>`;
  } else if (type === "webhook") {
    wrap.innerHTML = `
      <div class="row">
        <div class="field" style="max-width:95px;"><label>Méthode</label><select id="a-method" onchange="applyBtnEdits()"><option ${b.method==="POST"?"":"selected"}>GET</option><option ${b.method==="POST"?"selected":""}>POST</option></select></div>
        <div class="field"><label>URL Webhook</label><input type="text" id="a-url" value="${(b.url || "").replace(/"/g, "&quot;")}" oninput="applyBtnEdits()"></div>
      </div>`;
  } else if (type === "streamcontroller" || type === "streamdeck_ui") {
    const argsStr = Array.isArray(b.args) ? b.args.join(" ") : (b.args || "");
    wrap.innerHTML = `<div class="field"><label>Arguments CLI</label><input type="text" id="a-args" value="${argsStr.replace(/"/g, "&quot;")}" placeholder="--change-page Gaming" oninput="applyBtnEdits()"></div>`;
  } else if (type === "multi") {
    const steps = b.actions || [{ type: "shell", command: "" }];
    b.actions = steps;
    const list = document.createElement("div");
    list.style.display = "flex";
    list.style.flexDirection = "column";
    list.style.gap = "6px";
    steps.forEach((st, idx) => {
      const row = document.createElement("div");
      row.className = "macro-step";
      row.innerHTML = `
        <select style="max-width:92px;" onchange="updateMacroStep(${idx}, 'type', this.value)">
          <option value="shell" ${st.type==="shell"?"selected":""}>Shell</option>
          <option value="key" ${st.type==="key"?"selected":""}>Touche</option>
          <option value="delay" ${st.type==="delay"?"selected":""}>Délai ms</option>
          <option value="opendeck_key" ${st.type==="opendeck_key"?"selected":""}>OpenDeck</option>
        </select>
        <input type="text" value="${String(st.command || st.keys || st.ms || st.position || "").replace(/"/g, "&quot;")}" oninput="updateMacroStep(${idx}, 'val', this.value)" placeholder="valeur">
        <button class="sm danger" style="flex:0 0 auto;" onclick="removeMacroStep(${idx})">X</button>
      `;
      list.appendChild(row);
    });
    const addBtn = document.createElement("button");
    addBtn.className = "sm";
    addBtn.textContent = "+ Ajouter étape";
    addBtn.onclick = () => { b.actions.push({ type: "shell", command: "" }); renderActionFields(b); };
    wrap.appendChild(list);
    wrap.appendChild(addBtn);
  }
}

function updateMacroStep(idx, field, val) {
  const b = getSelectedBtn(true);
  if (!b.actions) b.actions = [];
  const st = b.actions[idx];
  if (field === "type") {
    st.type = val;
  } else {
    if (st.type === "shell") st.command = val;
    else if (st.type === "key") st.keys = val;
    else if (st.type === "delay") st.ms = parseInt(val, 10) || 200;
    else if (st.type === "opendeck_key") st.position = parseInt(val, 10) || 0;
  }
}

function removeMacroStep(idx) {
  const b = getSelectedBtn(true);
  b.actions.splice(idx, 1);
  renderActionFields(b);
}

function applyBtnEdits() {
  const b = getSelectedBtn(true);
  b.label = document.getElementById("b-label").value;
  b.subtitle = document.getElementById("b-sub").value;
  b.icon = document.getElementById("b-icon").value;
  b.badge = document.getElementById("b-badge").value;
  b.color = document.getElementById("b-color").value;
  b.color2 = document.getElementById("b-use-grad").checked ? document.getElementById("b-color2").value : "";
  b.borderColor = document.getElementById("b-border").value;
  b.textColor = document.getElementById("b-text").value;
  b.image = document.getElementById("b-image").value;
  b.widget = document.getElementById("b-widget").value;
  b.type = document.getElementById("b-type").value;

  if (b.type === "shell" && document.getElementById("a-cmd")) b.command = document.getElementById("a-cmd").value;
  if (b.type === "key" && document.getElementById("a-keys")) b.keys = document.getElementById("a-keys").value;
  if (b.type === "opendeck_key" && document.getElementById("a-odpos")) b.position = parseInt(document.getElementById("a-odpos").value, 10) || 0;
  if (b.type === "page" && document.getElementById("a-target")) b.targetPage = document.getElementById("a-target").value;
  if (b.type === "url" && document.getElementById("a-url")) b.url = document.getElementById("a-url").value;
  if (b.type === "webhook") {
    if (document.getElementById("a-url")) b.url = document.getElementById("a-url").value;
    if (document.getElementById("a-method")) b.method = document.getElementById("a-method").value;
  }
  if ((b.type === "streamcontroller" || b.type === "streamdeck_ui") && document.getElementById("a-args")) {
    b.args = document.getElementById("a-args").value.trim().split(/\s+/).filter(Boolean);
  }

  b.toggle = document.getElementById("b-toggle").checked;
  if (b.toggle) {
    b.stateOn = {
      label: document.getElementById("b-on-label").value || b.label,
      icon: document.getElementById("b-on-icon").value || b.icon,
      color: document.getElementById("b-on-color").value,
      command: document.getElementById("b-on-cmd").value
    };
  }
  renderEditorGrid();
}

function clearSelectedButton() {
  config.pages[currentPage].buttons[selectedIdx] = null;
  renderEditorGrid();
  selectButton(selectedIdx);
}

async function testSelectedButton() {
  await saveConfig(true);
  const res = await fetch("/api/trigger", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ page: currentPage, index: selectedIdx })
  });
  const data = await res.json();
  toast(data.message || (data.ok ? "OK" : "Erreur"), !data.ok);
}

async function uploadImageFile(file) {
  const reader = new FileReader();
  return new Promise((resolve, reject) => {
    reader.onload = async () => {
      const res = await fetch("/api/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: file.name, data: reader.result })
      });
      const json = await res.json();
      if (json.ok) {
        if (!assets.includes(json.path)) assets.unshift(json.path);
        renderAssetGallery();
        resolve(json.path);
      } else {
        reject(json.message);
      }
    };
    reader.readAsDataURL(file);
  });
}

async function uploadBtnImage(ev) {
  const f = ev.target.files[0];
  if (!f) return;
  try {
    const p = await uploadImageFile(f);
    document.getElementById("b-image").value = p;
    applyBtnEdits();
    toast("Image ajoutée !");
  } catch (e) { toast("Erreur upload: " + e, true); }
}

async function uploadWallpaper(ev) {
  const f = ev.target.files[0];
  if (!f) return;
  try {
    const p = await uploadImageFile(f);
    document.getElementById("t-wallpaper").value = p;
    applyThemeEdits();
    toast("Fond d'écran ajouté !");
  } catch (e) { toast("Erreur upload: " + e, true); }
}

function loadThemeInputs() {
  const t = config.theme;
  document.getElementById("t-bg").value = t.background || "#111318";
  document.getElementById("t-accent").value = t.accent || "#2f6fed";
  document.getElementById("t-wallpaper").value = t.wallpaper || "";
  document.getElementById("t-brightness").value = t.brightness !== undefined ? t.brightness : 100;
  document.getElementById("t-bright-val").textContent = document.getElementById("t-brightness").value;
  document.getElementById("t-hide-bar").checked = !!t.hideTopbar;
  document.getElementById("t-radius").value = t.radius !== undefined ? t.radius : 16;
  document.getElementById("t-spacing").value = t.spacing !== undefined ? t.spacing : 12;
  document.getElementById("t-depth").value = t.shadowDepth !== undefined ? t.shadowDepth : 4;
  document.getElementById("t-font").value = t.fontSize !== undefined ? t.fontSize : 14;
  document.getElementById("t-icon").value = t.iconSize !== undefined ? t.iconSize : 30;
  document.getElementById("t-css").value = t.customCss || "";
}

function applyThemeEdits() {
  const t = config.theme;
  t.background = document.getElementById("t-bg").value;
  t.accent = document.getElementById("t-accent").value;
  t.wallpaper = document.getElementById("t-wallpaper").value;
  t.brightness = parseInt(document.getElementById("t-brightness").value, 10) || 100;
  t.hideTopbar = document.getElementById("t-hide-bar").checked;
  t.radius = parseInt(document.getElementById("t-radius").value, 10) || 0;
  t.spacing = parseInt(document.getElementById("t-spacing").value, 10) || 4;
  t.shadowDepth = parseInt(document.getElementById("t-depth").value, 10) || 0;
  t.fontSize = parseInt(document.getElementById("t-font").value, 10) || 14;
  t.iconSize = parseInt(document.getElementById("t-icon").value, 10) || 30;
  t.customCss = document.getElementById("t-css").value;
  renderEditorGrid();
}

function loadOpenDeckInputs() {
  const od = config.opendeck || {};
  document.getElementById("od-name").value = od.deviceName || "iPad Stream Deck";
  document.getElementById("od-cols").value = od.columns || 5;
  document.getElementById("od-rows").value = od.rows || 3;
  document.getElementById("od-default").checked = !!od.defaultMode;
}

async function saveOpenDeckSettings() {
  config.opendeck = {
    enabled: true,
    defaultMode: document.getElementById("od-default").checked,
    deviceName: document.getElementById("od-name").value || "iPad Stream Deck",
    columns: Math.max(1, Math.min(10, parseInt(document.getElementById("od-cols").value, 10) || 5)),
    rows: Math.max(1, Math.min(8, parseInt(document.getElementById("od-rows").value, 10) || 3))
  };
  await saveConfig(true);
  await fetch("/api/opendeck/resize", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: config.opendeck.deviceName,
      rows: config.opendeck.rows,
      columns: config.opendeck.columns
    })
  });
  toast("Grille OpenDeck mise à jour !");
}

async function installOpenDeckPlugin() {
  const res = await fetch("/api/opendeck/install", { method: "POST" });
  const data = await res.json();
  document.getElementById("od-install-msg").textContent = data.message || "";
  toast(data.ok ? "Plugin OpenDeck installé !" : (data.message || "Erreur"), !data.ok);
}

async function rerenderOpenDeck() {
  await fetch("/api/opendeck/rerender", { method: "POST" });
  toast("Rafraîchissement OpenDeck demandé");
}

async function saveConfig(silent = false) {
  const res = await fetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config)
  });
  const data = await res.json();
  if (!silent) toast(data.ok ? "Sauvegardé ! L'iPad se met à jour." : "Erreur sauvegarde", !data.ok);
}

function exportJson() {
  const blob = new Blob([JSON.stringify(config, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "ipad_streamdeck_config.json";
  a.click();
}

function importJson(ev) {
  const f = ev.target.files[0];
  if (!f) return;
  const r = new FileReader();
  r.onload = async () => {
    try {
      config = JSON.parse(r.result);
      await saveConfig();
      loadAll();
    } catch (e) { toast("JSON invalide", true); }
  };
  r.readAsText(f);
}

function renderOpenDeckPreview() {
  const grid = document.getElementById("od-preview-grid");
  const dev = odState.device || { rows: 3, columns: 5 };
  const rows = dev.rows || 3;
  const cols = dev.columns || 5;
  grid.style.gridTemplateColumns = `repeat(${cols}, 1fr)`;
  grid.style.gridTemplateRows = `repeat(${rows}, 1fr)`;
  grid.innerHTML = "";
  const total = rows * cols;
  const imgVers = odState.imageVersions || {};
  for (let p = 0; p < total; p++) {
    const slot = document.createElement("div");
    slot.className = "slot";
    slot.style.aspectRatio = "1";
    const v = imgVers[String(p)];
    if (v) {
      slot.innerHTML = `<img class="slot-img" src="/api/opendeck/img/${p}?v=${v}">`;
    } else {
      slot.innerHTML = `<span style="font-size:11px;opacity:0.4;">#${p + 1}</span>`;
    }
    slot.onmousedown = () => fetch("/api/opendeck/key", { method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify({ event: "keyDown", position: p }) });
    slot.onmouseup = () => fetch("/api/opendeck/key", { method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify({ event: "keyUp", position: p }) });
    grid.appendChild(slot);
  }
}

async function pollOpenDeckStatus() {
  try {
    const res = await fetch("/api/opendeck/status");
    const st = await res.json();
    odState = st;
    const dot = document.getElementById("od-dot");
    const txt = document.getElementById("od-badge-text");
    if (st.connected) {
      dot.className = "dot on";
      txt.textContent = `OpenDeck : connecté (${st.device.columns}×${st.device.rows})`;
    } else {
      dot.className = "dot";
      txt.textContent = "OpenDeck : en attente";
    }
    if (st.version !== lastRenderedOdVersion) {
      lastRenderedOdVersion = st.version;
      renderOpenDeckPreview();
    }
  } catch (e) {}
  setTimeout(pollOpenDeckStatus, 1200);
}

loadAll();
pollOpenDeckStatus();
</script>
</body>
</html>
"""
