"""
Minimalist Apple Home-inspired Web UI for Smart Home (Matter, Govee, Meross, HA, Webhooks) & PC Automations.
Served at http://127.0.0.1:8765/smarthome
"""

SMARTHOME_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Home — iPad StreamDeck</title>
<style>
  :root {
    --bg: #000000;
    --surface: rgba(28, 28, 30, 0.76);
    --tile: rgba(44, 44, 46, 0.56);
    --tile-hover: rgba(58, 58, 60, 0.68);
    --input: rgba(118, 118, 128, 0.18);
    --line: rgba(255, 255, 255, 0.08);
    --line-hi: rgba(255, 255, 255, 0.16);
    --text: #F5F5F7;
    --sub: #8E8E93;
    --blue: #0A84FF;
    --green: #30D158;
    --red: #FF453A;
    --teal: #64D2FF;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; -webkit-font-smoothing: antialiased; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", "Helvetica Neue", Inter, sans-serif;
    background:
      radial-gradient(900px 500px at 20% -15%, rgba(10, 132, 255, 0.12), transparent 60%),
      radial-gradient(700px 420px at 85% -10%, rgba(191, 90, 242, 0.08), transparent 55%),
      var(--bg);
    color: var(--text);
    min-height: 100vh;
    padding: 0 24px 64px;
  }

  /* Sticky translucent Apple bar */
  .nav {
    position: sticky; top: 0; z-index: 40;
    margin: 0 -24px 36px; padding: 14px 24px;
    background: rgba(14, 14, 16, 0.72);
    backdrop-filter: saturate(180%) blur(24px);
    -webkit-backdrop-filter: saturate(180%) blur(24px);
    border-bottom: 0.5px solid var(--line);
  }
  .nav-inner {
    max-width: 960px; margin: 0 auto;
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand-dot {
    width: 28px; height: 28px; border-radius: 8px;
    background: linear-gradient(145deg, #FF9F0A, #FF375F);
    display: grid; place-items: center; font-size: 14px; font-weight: 700;
  }
  .brand h1 { font-size: 19px; font-weight: 600; letter-spacing: -0.02em; }

  .wrap { max-width: 960px; margin: 0 auto; }
  .row { display: flex; align-items: center; gap: 8px; }

  /* Buttons */
  .btn {
    cursor: pointer; border: none; border-radius: 999px;
    padding: 7px 14px; font-size: 13px; font-weight: 500; font-family: inherit;
    color: #fff; background: var(--blue);
    transition: filter .15s ease, transform .12s ease, background .15s ease;
    text-decoration: none; display: inline-flex; align-items: center; gap: 5px;
    white-space: nowrap;
  }
  .btn:hover { filter: brightness(1.1); }
  .btn:active { transform: scale(.96); }
  .btn-ghost {
    background: rgba(255, 255, 255, 0.08);
    border: 0.5px solid var(--line);
    color: var(--text);
  }
  .btn-ghost:hover { background: rgba(255, 255, 255, 0.14); filter: none; }
  .btn-green { background: rgba(48, 209, 88, 0.18); color: var(--green); }
  .btn-green:hover { background: rgba(48, 209, 88, 0.28); filter: none; }
  .btn-red { background: rgba(255, 69, 58, 0.18); color: var(--red); }
  .btn-red:hover { background: rgba(255, 69, 58, 0.28); filter: none; }
  .btn-sm { padding: 5px 11px; font-size: 12px; }
  .btn-icon {
    width: 28px; height: 28px; padding: 0; justify-content: center;
    background: transparent; color: var(--sub); border-radius: 50%;
  }
  .btn-icon:hover { background: rgba(255, 255, 255, 0.1); color: var(--text); filter: none; }

  /* Section header */
  .sec-head {
    display: flex; align-items: center; justify-content: space-between;
    margin: 0 2px 14px;
  }
  .sec-title {
    font-size: 13px; font-weight: 600; color: var(--sub);
    letter-spacing: 0.02em; text-transform: uppercase;
  }

  /* Device tiles */
  .devices-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
    gap: 14px; margin-bottom: 40px;
  }
  .tile {
    background: var(--tile);
    backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
    border: 0.5px solid var(--line); border-radius: 20px;
    padding: 18px; transition: background .15s ease, border-color .15s ease, opacity .15s ease;
  }
  .tile:hover { background: var(--tile-hover); border-color: var(--line-hi); }
  .tile.disabled { opacity: 0.38; }
  .tile-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
  .tile-brand {
    font-size: 10.5px; font-weight: 600; text-transform: uppercase;
    letter-spacing: 0.06em; color: var(--sub); margin-bottom: 3px;
  }
  .tile-name { font-size: 16px; font-weight: 600; letter-spacing: -0.015em; }
  .tile-actions { display: flex; align-items: center; gap: 6px; margin-top: 16px; }
  .tile-actions .btn { flex: 1; justify-content: center; padding: 8px 12px; font-weight: 600; }

  .chips { display: flex; align-items: center; gap: 8px; margin-top: 14px; }
  .chip {
    width: 22px; height: 22px; border-radius: 50%; cursor: pointer;
    border: 1.5px solid rgba(255, 255, 255, 0.28);
    transition: transform .14s ease;
  }
  .chip:hover { transform: scale(1.16); }
  .color-pick {
    width: 24px; height: 24px; border: none; background: none;
    cursor: pointer; padding: 0; border-radius: 50%;
  }

  .empty {
    background: var(--surface); border: 0.5px solid var(--line);
    border-radius: 22px; padding: 48px 24px; text-align: center;
    margin-bottom: 40px;
  }
  .empty p { color: var(--sub); font-size: 14px; margin-bottom: 18px; }

  /* Automations */
  .auto-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; }
  .card {
    background: var(--surface);
    backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px);
    border: 0.5px solid var(--line); border-radius: 20px; padding: 18px 20px;
  }
  .card-head {
    display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px;
  }
  .card-head h2 { font-size: 15px; font-weight: 600; letter-spacing: -0.01em; }
  .auto-list { display: flex; flex-direction: column; gap: 8px; margin-bottom: 14px; }
  .auto-item {
    display: flex; align-items: center; flex-wrap: wrap; gap: 6px;
    background: rgba(255, 255, 255, 0.04); border: 0.5px solid var(--line);
    border-radius: 12px; padding: 7px 8px;
  }
  .auto-item select { flex: 1; min-width: 90px; padding: 6px 8px; font-size: 12.5px; }
  .auto-item input[type=color] {
    width: 30px; height: 28px; border: 0.5px solid var(--line);
    border-radius: 7px; background: transparent; cursor: pointer;
  }

  /* Inputs & iOS switch */
  label { display: block; font-size: 12px; color: var(--sub); margin: 12px 0 5px; }
  input[type=text], input[type=password], input[type=email], select {
    width: 100%; background: var(--input); color: var(--text);
    border: 0.5px solid var(--line); border-radius: 11px;
    padding: 9px 12px; font-size: 13.5px; font-family: inherit; outline: none;
    transition: border-color .15s ease;
  }
  input::placeholder { color: #636366; }
  input:focus, select:focus { border-color: var(--blue); }
  select option { background: #1c1c1e; color: #f5f5f7; }

  .switch {
    appearance: none; -webkit-appearance: none; width: 40px; height: 24px;
    background: rgba(120, 120, 128, 0.36); border-radius: 999px; position: relative;
    cursor: pointer; transition: background .2s ease; border: none;
  }
  .switch::after {
    content: ""; position: absolute; top: 2px; left: 2px; width: 20px; height: 20px;
    border-radius: 50%; background: #fff; box-shadow: 0 2px 5px rgba(0, 0, 0, .35);
    transition: transform .2s cubic-bezier(.2, .8, .2, 1);
  }
  .switch:checked { background: var(--green); }
  .switch:checked::after { transform: translateX(16px); }

  /* Apple Sheet Modal */
  .backdrop {
    position: fixed; inset: 0; background: rgba(0, 0, 0, 0.62);
    backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
    display: none; align-items: center; justify-content: center;
    z-index: 100; padding: 16px;
  }
  .backdrop.open { display: flex; }
  .sheet {
    background: rgba(28, 28, 30, 0.96); border: 0.5px solid var(--line-hi);
    border-radius: 24px; padding: 22px; width: 100%; max-width: 440px;
    box-shadow: 0 28px 80px rgba(0, 0, 0, 0.7);
  }
  .sheet-head {
    display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px;
  }
  .sheet-head h2 { font-size: 17px; font-weight: 600; letter-spacing: -0.015em; }
  .seg {
    display: grid; grid-template-columns: repeat(5, 1fr); gap: 3px;
    background: rgba(118, 118, 128, 0.2); padding: 3px; border-radius: 11px;
    margin-bottom: 16px;
  }
  .seg button {
    border: none; background: transparent; color: var(--sub);
    font-size: 12px; font-weight: 500; font-family: inherit;
    padding: 6px 4px; border-radius: 8px; cursor: pointer;
    transition: background .15s ease, color .15s ease;
  }
  .seg button.active {
    background: rgba(99, 99, 102, 0.55); color: #fff; font-weight: 600;
  }
  .tab-pane { display: none; }
  .tab-pane.active { display: block; }
  .hint { font-size: 12px; color: var(--sub); line-height: 1.45; margin-bottom: 10px; }
  .pill {
    font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px;
  }
  .pill-ok { background: rgba(48, 209, 88, 0.16); color: var(--green); }
  .pill-off { background: rgba(255, 69, 58, 0.16); color: var(--red); }

  /* QR */
  .qr-box { background: #fff; border-radius: 16px; padding: 12px; display: inline-block; margin: 14px 0; }
  .qr-box img { width: 196px; height: 196px; display: block; }
  .qr-url {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px;
    color: var(--teal); background: var(--input); border-radius: 10px;
    padding: 8px 10px; word-break: break-all; margin-bottom: 16px;
  }

  /* Toast */
  .toast {
    position: fixed; bottom: 24px; left: 50%;
    transform: translateX(-50%) translateY(10px);
    background: rgba(44, 44, 46, 0.94); backdrop-filter: blur(20px);
    color: #fff; border: 0.5px solid var(--line-hi);
    padding: 9px 18px; border-radius: 999px; font-size: 13px; font-weight: 500;
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.55);
    opacity: 0; pointer-events: none; transition: opacity .2s ease, transform .2s ease;
    z-index: 200;
  }
  .toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }
</style>
</head>
<body>

<div class="nav">
  <div class="nav-inner">
    <div class="brand">
      <a href="/" style="display:flex;align-items:center;gap:10px;text-decoration:none;color:inherit;">
        <div class="brand-dot">⌂</div>
        <h1>Home</h1>
      </a>
    </div>
    <div class="row">
      <button class="btn btn-green btn-sm" onclick="ctrlAll('on')">All On</button>
      <button class="btn btn-red btn-sm" onclick="ctrlAll('off')">All Off</button>
      <button class="btn btn-sm" onclick="openAdd()">+ Add</button>
      <button class="btn btn-ghost btn-sm" onclick="openQR()">QR</button>
      <a class="btn btn-ghost btn-sm" href="/settings">Settings</a>
      <a class="btn btn-ghost btn-sm" href="/studio">Studio</a>
    </div>
  </div>
</div>

<div class="wrap">
  <div class="sec-head">
    <span class="sec-title">Accessories</span>
    <div class="row">
      <button id="hiddenToggle" class="btn btn-ghost btn-sm" style="display:none" onclick="toggleShowHidden()">Hidden</button>
      <span id="devCount" style="font-size:12px;color:var(--sub)">0</span>
    </div>
  </div>

  <div id="devicesContainer"></div>

  <div class="sec-head">
    <span class="sec-title">Automations</span>
  </div>
  <div class="auto-grid">
    <div class="card">
      <div class="card-head">
        <h2>PC Boot</h2>
        <input id="bootEnabled" class="switch" type="checkbox" checked onchange="saveAutomations()">
      </div>
      <div id="bootActions" class="auto-list"></div>
      <div class="row">
        <button class="btn btn-ghost btn-sm" onclick="addAction('on_boot')">+ Action</button>
        <button class="btn btn-green btn-sm" onclick="testAuto('on_boot')">Run</button>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2>PC Shutdown</h2>
        <input id="shutEnabled" class="switch" type="checkbox" checked onchange="saveAutomations()">
      </div>
      <div id="shutActions" class="auto-list"></div>
      <div class="row">
        <button class="btn btn-ghost btn-sm" onclick="addAction('on_shutdown')">+ Action</button>
        <button class="btn btn-red btn-sm" onclick="testAuto('on_shutdown')">Run</button>
      </div>
    </div>
  </div>
</div>

<!-- Add Accessory / Bridge Sheet -->
<div id="addBackdrop" class="backdrop" onclick="if(event.target===this)closeAdd()">
  <div class="sheet">
    <div class="sheet-head">
      <h2>Add Accessory</h2>
      <button class="btn btn-icon" onclick="closeAdd()">✕</button>
    </div>

    <div class="seg">
      <button class="active" onclick="switchTab('matter', this)">Matter</button>
      <button onclick="switchTab('govee', this)">Govee</button>
      <button onclick="switchTab('meross', this)">Meross</button>
      <button onclick="switchTab('ha', this)">HA</button>
      <button onclick="switchTab('webhook', this)">Hook</button>
    </div>

    <!-- Matter -->
    <div id="tab-matter" class="tab-pane active">
      <div class="row" style="justify-content:space-between;margin-bottom:8px;">
        <span style="font-size:13px;font-weight:600;">Matter Direct</span>
        <span id="matterStatus" class="pill pill-off">Offline</span>
      </div>
      <p class="hint">Share via Matter in Govee / Google Home, then paste the 11-digit code.</p>
      <label>Name (optional)</label>
      <input id="matterName" type="text" placeholder="LED Ambilight Govee">
      <label>Pairing Code</label>
      <input id="matterCode" type="text" placeholder="1234-567-8901">
      <div class="row" style="margin-top:16px;">
        <button class="btn" style="flex:1;justify-content:center;" onclick="pairMatter()">Pair</button>
        <button class="btn btn-ghost" onclick="syncMatter()">Sync</button>
      </div>
    </div>

    <!-- Govee -->
    <div id="tab-govee" class="tab-pane">
      <div class="row" style="justify-content:space-between;margin-bottom:8px;">
        <span style="font-size:13px;font-weight:600;">Govee Cloud</span>
        <span id="goveeStatus" class="pill pill-off">Not synced</span>
      </div>
      <label>API Key</label>
      <input id="goveeKey" type="password" placeholder="Paste Govee API Key">
      <div class="row" style="margin-top:16px;">
        <button class="btn" style="flex:1;justify-content:center;" onclick="syncGovee()">Sync Govee</button>
      </div>
    </div>

    <!-- Meross -->
    <div id="tab-meross" class="tab-pane">
      <div class="row" style="justify-content:space-between;margin-bottom:8px;">
        <span style="font-size:13px;font-weight:600;">Meross</span>
        <span id="merossStatus" class="pill pill-off">Not synced</span>
      </div>
      <div class="row">
        <div style="flex:1">
          <label>Email</label>
          <input id="merossEmail" type="email" placeholder="you@email.com">
        </div>
        <div style="width:96px">
          <label>Region</label>
          <select id="merossRegion">
            <option value="eu">EU</option>
            <option value="us">US</option>
            <option value="ap">AP</option>
          </select>
        </div>
      </div>
      <label>Password</label>
      <input id="merossPass" type="password" placeholder="Meross password">
      <div class="row" style="margin-top:16px;">
        <button class="btn" style="flex:1;justify-content:center;" onclick="syncMeross()">Sync Meross</button>
      </div>
    </div>

    <!-- Home Assistant -->
    <div id="tab-ha" class="tab-pane">
      <div class="row" style="justify-content:space-between;margin-bottom:8px;">
        <span style="font-size:13px;font-weight:600;">Home Assistant</span>
        <span id="haStatus" class="pill pill-off">Not synced</span>
      </div>
      <label>URL</label>
      <input id="haUrl" type="text" placeholder="http://homeassistant.local:8123">
      <label>Access Token</label>
      <input id="haToken" type="password" placeholder="Long-lived token">
      <div class="row" style="margin-top:16px;">
        <button class="btn" style="flex:1;justify-content:center;" onclick="syncHA()">Sync Home Assistant</button>
      </div>
    </div>

    <!-- Webhook -->
    <div id="tab-webhook" class="tab-pane">
      <label>Name</label>
      <input id="ghName" type="text" placeholder="Desk Routine">
      <label>ON Webhook URL</label>
      <input id="ghOnUrl" type="text" placeholder="https://...">
      <label>OFF Webhook URL (optional)</label>
      <input id="ghOffUrl" type="text" placeholder="https://...">
      <div class="row" style="margin-top:16px;">
        <button class="btn" style="flex:1;justify-content:center;" onclick="addGoogleHome()">Add Routine</button>
      </div>
    </div>
  </div>
</div>

<!-- Mobile QR Sheet -->
<div id="qrBackdrop" class="backdrop" onclick="if(event.target===this)closeQR()">
  <div class="sheet" style="max-width:320px;text-align:center;">
    <div class="sheet-head" style="margin-bottom:4px;">
      <h2>Mobile Access</h2>
      <button class="btn btn-icon" onclick="closeQR()">✕</button>
    </div>
    <div class="qr-box"><img id="qrImg" src="" alt="QR"></div>
    <div id="qrUrl" class="qr-url">Loading...</div>
    <button class="btn" style="width:100%;justify-content:center;" onclick="copyLanUrl()">Copy URL</button>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
let STATE = { devices: [], automations: { on_boot: { enabled: true, actions: [] }, on_shutdown: { enabled: true, actions: [] } } };
let SHOW_HIDDEN = false;

function toast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._tm);
  t._tm = setTimeout(() => t.classList.remove('show'), 2800);
}

async function api(path, body) {
  const opts = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
  const r = await fetch(path, opts);
  return await r.json();
}

function openAdd() { document.getElementById('addBackdrop').classList.add('open'); }
function closeAdd() { document.getElementById('addBackdrop').classList.remove('open'); }
function switchTab(name, btn) {
  document.querySelectorAll('.seg button').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
  if (btn) btn.classList.add('active');
  const pane = document.getElementById('tab-' + name);
  if (pane) pane.classList.add('active');
}

function toggleShowHidden() { SHOW_HIDDEN = !SHOW_HIDDEN; renderDevices(); }

async function loadState() {
  const d = await api('/api/smarthome/status');
  STATE = d;
  const mts = document.getElementById('matterStatus');
  if (d.matter && d.matter.online) { mts.textContent = 'Online'; mts.className = 'pill pill-ok'; }
  else { mts.textContent = 'Offline'; mts.className = 'pill pill-off'; }

  const gs = document.getElementById('goveeStatus');
  if (d.govee && d.govee.configured) { gs.textContent = 'Synced ' + (d.govee.api_key_hint || ''); gs.className = 'pill pill-ok'; }

  const ms = document.getElementById('merossStatus');
  if (d.meross && d.meross.configured) {
    ms.textContent = 'Synced'; ms.className = 'pill pill-ok';
    document.getElementById('merossEmail').value = d.meross.email || '';
    document.getElementById('merossRegion').value = d.meross.region || 'eu';
  }

  const hs = document.getElementById('haStatus');
  if (d.homeassistant && d.homeassistant.configured) {
    hs.textContent = 'Synced'; hs.className = 'pill pill-ok';
    document.getElementById('haUrl').value = d.homeassistant.url || '';
  }

  document.getElementById('bootEnabled').checked = d.automations.on_boot.enabled;
  document.getElementById('shutEnabled').checked = d.automations.on_shutdown.enabled;
  renderDevices();
  renderAutomations();
}

function renderDevices() {
  const box = document.getElementById('devicesContainer');
  const allDevs = STATE.devices || [];
  const visibleDevs = allDevs.filter(d => d.enabled !== false);
  const hiddenCount = allDevs.length - visibleDevs.length;
  const ht = document.getElementById('hiddenToggle');
  if (hiddenCount > 0) {
    ht.style.display = 'inline-flex';
    ht.textContent = SHOW_HIDDEN ? 'Hide hidden' : ('Hidden (' + hiddenCount + ')');
  } else {
    ht.style.display = 'none';
    SHOW_HIDDEN = false;
  }
  const devs = SHOW_HIDDEN ? allDevs : visibleDevs;
  document.getElementById('devCount').textContent = visibleDevs.length + ' active';

  if (!devs.length) {
    box.innerHTML = `
      <div class="empty">
        <p>No accessories yet.</p>
        <button class="btn" onclick="openAdd()">+ Add Accessory</button>
      </div>`;
    return;
  }

  const grid = document.createElement('div');
  grid.className = 'devices-grid';
  devs.forEach(dev => {
    const enabled = (dev.enabled !== false);
    const tile = document.createElement('div');
    tile.className = 'tile' + (enabled ? '' : ' disabled');

    let extra = '';
    if (dev.brand === 'govee' || ((dev.brand === 'homeassistant' || dev.brand === 'matter') && dev.has_color)) {
      extra += `
        <div class="chips">
          <div class="chip" style="background:#64D2FF" onclick="ctrl('${dev.id}','color','#64D2FF')"></div>
          <div class="chip" style="background:#FFFFFF" onclick="ctrl('${dev.id}','color','#FFFFFF')"></div>
          <div class="chip" style="background:#FF9F0A" onclick="ctrl('${dev.id}','color','#FF9F0A')"></div>
          <div class="chip" style="background:#BF5AF2" onclick="ctrl('${dev.id}','color','#BF5AF2')"></div>
          <div class="chip" style="background:#FF375F" onclick="ctrl('${dev.id}','color','#FF375F')"></div>
          <input class="color-pick" type="color" value="#64D2FF" onchange="ctrl('${dev.id}','color',this.value)">
        </div>`;
      if (dev.snapshots && dev.snapshots.length) {
        const opts = dev.snapshots.map((s, i) => `<option value="${i}">${s.name}</option>`).join('');
        extra += `<div class="row" style="margin-top:12px">
          <select id="snap_${dev.id.replace(/[^a-z0-9]/gi,'_')}">${opts}</select>
          <button class="btn btn-ghost btn-sm" onclick="runSnap('${dev.id}')">Set</button>
        </div>`;
      }
      if (dev.work_modes && dev.work_modes.length) {
        const opts = dev.work_modes.map((m, i) => `<option value="${i}">${m.name}</option>`).join('');
        extra += `<div class="row" style="margin-top:8px">
          <select id="wm_${dev.id.replace(/[^a-z0-9]/gi,'_')}">${opts}</select>
          <button class="btn btn-ghost btn-sm" onclick="runMode('${dev.id}')">Mode</button>
        </div>`;
      }
    }

    const hideBtn = enabled
      ? `<button class="btn btn-icon" title="Hide" onclick="${dev.brand === 'googlehome' ? `removeDev('${dev.id}')` : `toggleDev('${dev.id}', false)`}">✕</button>`
      : `<button class="btn btn-ghost btn-sm" onclick="toggleDev('${dev.id}', true)">Restore</button>`;

    tile.innerHTML = `
      <div class="tile-top">
        <div>
          <div class="tile-brand">${dev.brand}</div>
          <div class="tile-name">${dev.name}</div>
        </div>
        ${hideBtn}
      </div>
      <div class="tile-actions">
        <button class="btn btn-green btn-sm" onclick="ctrl('${dev.id}','on')">On</button>
        <button class="btn btn-red btn-sm" onclick="ctrl('${dev.id}','off')">Off</button>
      </div>
      ${extra}`;
    grid.appendChild(tile);
  });
  box.innerHTML = '';
  box.appendChild(grid);
}

async function ctrl(id, action, value) {
  const r = await api('/api/smarthome/control', { device_id: id, action, value });
  toast(r.ok ? 'Done' : (r.message || 'Error'));
}

async function ctrlAll(action) {
  toast(action === 'on' ? 'Turning all on...' : 'Turning all off...');
  const r = await api('/api/smarthome/all', { action });
  toast(r.ok ? 'Done' : (r.message || 'Error'));
}

function runSnap(id) {
  const dev = STATE.devices.find(d => d.id === id);
  const sel = document.getElementById('snap_' + id.replace(/[^a-z0-9]/gi,'_'));
  if (!dev || !sel) return;
  const s = dev.snapshots[parseInt(sel.value, 10)];
  if (s) ctrl(id, 'snapshot', s.value);
}

function runMode(id) {
  const dev = STATE.devices.find(d => d.id === id);
  const sel = document.getElementById('wm_' + id.replace(/[^a-z0-9]/gi,'_'));
  if (!dev || !sel) return;
  const m = dev.work_modes[parseInt(sel.value, 10)];
  if (m) ctrl(id, 'work_mode', { workMode: m.workMode, modeValue: m.modeValue });
}

async function pairMatter() {
  const code = document.getElementById('matterCode').value.trim();
  const name = document.getElementById('matterName').value.trim();
  if (!code) { toast('Enter a Matter code'); return; }
  toast('Pairing Matter...');
  const r = await api('/api/smarthome/matter/pair', { code, name });
  toast(r.message || (r.ok ? 'Paired' : 'Failed'));
  if (r.ok) {
    document.getElementById('matterCode').value = '';
    document.getElementById('matterName').value = '';
    closeAdd();
    loadState();
  }
}

async function syncMatter() {
  toast('Syncing Matter...');
  const r = await api('/api/smarthome/sync/matter', {});
  toast(r.message || (r.ok ? 'Synced' : 'Failed'));
  if (r.ok) { closeAdd(); loadState(); }
}

async function syncGovee() {
  const key = document.getElementById('goveeKey').value.trim();
  toast('Syncing Govee...');
  const r = await api('/api/smarthome/sync/govee', { api_key: key });
  toast(r.message || (r.ok ? 'Synced' : 'Failed'));
  if (r.ok) { document.getElementById('goveeKey').value = ''; closeAdd(); loadState(); }
}

async function syncMeross() {
  const email = document.getElementById('merossEmail').value.trim();
  const password = document.getElementById('merossPass').value;
  const region = document.getElementById('merossRegion').value;
  toast('Syncing Meross...');
  const r = await api('/api/smarthome/sync/meross', { email, password, region });
  toast(r.message || (r.ok ? 'Synced' : 'Failed'));
  if (r.ok) { document.getElementById('merossPass').value = ''; closeAdd(); loadState(); }
}

async function syncHA() {
  const url = document.getElementById('haUrl').value.trim();
  const token = document.getElementById('haToken').value.trim();
  toast('Syncing Home Assistant...');
  const r = await api('/api/smarthome/sync/homeassistant', { url, token });
  toast(r.message || (r.ok ? 'Synced' : 'Failed'));
  if (r.ok) { document.getElementById('haToken').value = ''; closeAdd(); loadState(); }
}

async function addGoogleHome() {
  const name = document.getElementById('ghName').value.trim();
  const on_url = document.getElementById('ghOnUrl').value.trim();
  const off_url = document.getElementById('ghOffUrl').value.trim();
  const r = await api('/api/smarthome/googlehome/add', { name, on_url, off_url });
  toast(r.message || (r.ok ? 'Added' : 'Failed'));
  if (r.ok) {
    document.getElementById('ghName').value = '';
    document.getElementById('ghOnUrl').value = '';
    document.getElementById('ghOffUrl').value = '';
    closeAdd();
    loadState();
  }
}

async function removeDev(id) {
  const r = await api('/api/smarthome/device/remove', { device_id: id });
  toast(r.message || 'Removed');
  loadState();
}

async function toggleDev(id, enabled) {
  await api('/api/smarthome/device/toggle', { device_id: id, enabled });
  const d = (STATE.devices || []).find(x => x.id === id);
  if (d) d.enabled = enabled;
  renderDevices();
  renderAutomations();
  toast(enabled ? 'Restored' : 'Hidden');
}

function renderAutomations() {
  renderAutoList('on_boot', 'bootActions');
  renderAutoList('on_shutdown', 'shutActions');
}

function renderAutoList(key, elemId) {
  const box = document.getElementById(elemId);
  const acts = STATE.automations[key].actions || [];
  box.innerHTML = '';
  if (!acts.length) {
    box.innerHTML = '<div style="font-size:12.5px;color:var(--sub);padding:4px 0;">No actions</div>';
    return;
  }
  const activeDevs = (STATE.devices || []).filter(d => d.enabled !== false);
  let repaired = false;
  acts.forEach((act, idx) => {
    const row = document.createElement('div');
    row.className = 'auto-item';
    if (activeDevs.length && !activeDevs.some(d => d.id === act.device_id)) {
      act.device_id = activeDevs[0].id;
      repaired = true;
    }
    const devOpts = activeDevs.map(d =>
      `<option value="${d.id}" ${d.id===act.device_id?'selected':''}>${d.name}</option>`
    ).join('');
    const dev = activeDevs.find(d => d.id === act.device_id) || activeDevs[0];
    let actionOpts = `<option value="on" ${act.action==='on'?'selected':''}>On</option>
                      <option value="off" ${act.action==='off'?'selected':''}>Off</option>`;
    if (dev && (dev.brand === 'govee' || dev.has_color || dev.has_brightness)) {
      if (dev.brand === 'govee' || dev.has_color)
        actionOpts += `<option value="color" ${act.action==='color'?'selected':''}>Color</option>`;
      if (dev.brand === 'govee' || dev.has_brightness)
        actionOpts += `<option value="brightness" ${act.action==='brightness'?'selected':''}>Brightness</option>`;
      if (dev.snapshots && dev.snapshots.length)
        actionOpts += `<option value="snapshot" ${act.action==='snapshot'?'selected':''}>Snapshot</option>`;
      if (dev.work_modes && dev.work_modes.length)
        actionOpts += `<option value="work_mode" ${act.action==='work_mode'?'selected':''}>Mode</option>`;
    }
    let valHtml = '';
    if (act.action === 'color') {
      const bv = Math.max(1, Math.min(100, parseInt(act.brightness != null ? act.brightness : 100, 10)));
      valHtml = `<input type="color" value="${act.value || '#64D2FF'}" onchange="setActVal('${key}',${idx},this.value)">`;
      if (dev && (dev.brand === 'govee' || dev.has_brightness)) {
        valHtml += `<div class="row" style="gap:5px;"><span style="font-size:11.5px;color:var(--sub)">☀</span><input type="range" min="1" max="100" value="${bv}" style="width:74px;accent-color:#64D2FF" oninput="this.nextElementSibling.textContent=this.value+'%'" onchange="setActBright('${key}',${idx},parseInt(this.value,10))"><span style="font-size:11.5px;color:var(--sub);min-width:32px;text-align:right">${bv}%</span></div>`;
      }
    } else if (act.action === 'on' && dev && (dev.brand === 'govee' || dev.has_brightness)) {
      const bv = Math.max(1, Math.min(100, parseInt(act.brightness != null ? act.brightness : 100, 10)));
      valHtml = `<div class="row" style="gap:5px;"><span style="font-size:11.5px;color:var(--sub)">☀</span><input type="range" min="1" max="100" value="${bv}" style="width:74px;accent-color:#64D2FF" oninput="this.nextElementSibling.textContent=this.value+'%'" onchange="setActBright('${key}',${idx},parseInt(this.value,10))"><span style="font-size:11.5px;color:var(--sub);min-width:32px;text-align:right">${bv}%</span></div>`;
    } else if (act.action === 'brightness') {
      const bv = Math.max(1, Math.min(100, parseInt(act.value || 100, 10)));
      valHtml = `<div class="row" style="gap:6px;min-width:125px;"><input type="range" min="1" max="100" value="${bv}" style="width:82px;accent-color:#64D2FF" oninput="this.nextElementSibling.textContent=this.value+'%'" onchange="setActVal('${key}',${idx},parseInt(this.value,10))"><span style="font-size:12px;color:var(--sub);min-width:34px;text-align:right">${bv}%</span></div>`;
    } else if (act.action === 'snapshot' && dev && dev.snapshots) {
      const sOpts = dev.snapshots.map(s => `<option value='${JSON.stringify(s.value)}' ${JSON.stringify(s.value)===JSON.stringify(act.value)?'selected':''}>${s.name}</option>`).join('');
      valHtml = `<select onchange="setActVal('${key}',${idx},JSON.parse(this.value))">${sOpts}</select>`;
    } else if (act.action === 'work_mode' && dev && dev.work_modes) {
      const mOpts = dev.work_modes.map(m => {
        const v = JSON.stringify({workMode:m.workMode, modeValue:m.modeValue});
        return `<option value='${v}' ${v===JSON.stringify(act.value)?'selected':''}>${m.name}</option>`;
      }).join('');
      valHtml = `<select onchange="setActVal('${key}',${idx},JSON.parse(this.value))">${mOpts}</select>`;
    }
    row.innerHTML = `
      <select onchange="setActDev('${key}',${idx},this.value)">${devOpts}</select>
      <select onchange="setActType('${key}',${idx},this.value)">${actionOpts}</select>
      ${valHtml}
      <button class="btn btn-icon" onclick="delAct('${key}',${idx})">✕</button>`;
    box.appendChild(row);
  });
  if (repaired) saveAutomations();
}

function addAction(key) {
  const activeDevs = (STATE.devices || []).filter(d => d.enabled !== false);
  if (!activeDevs.length) { toast('Add an accessory first'); openAdd(); return; }
  STATE.automations[key].actions.push({ device_id: activeDevs[0].id, action: key === 'on_boot' ? 'on' : 'off', value: '#64D2FF' });
  renderAutomations();
  saveAutomations();
}
function delAct(key, idx) { STATE.automations[key].actions.splice(idx, 1); renderAutomations(); saveAutomations(); }
function setActDev(key, idx, val) { STATE.automations[key].actions[idx].device_id = val; STATE.automations[key].actions[idx].action = 'on'; renderAutomations(); saveAutomations(); }
function setActType(key, idx, val) {
  const act = STATE.automations[key].actions[idx];
  act.action = val;
  const dev = STATE.devices.find(d => d.id === act.device_id);
  if (val === 'color') act.value = '#64D2FF';
  else if (val === 'brightness') act.value = 100;
  else if (val === 'snapshot' && dev && dev.snapshots && dev.snapshots.length) act.value = dev.snapshots[0].value;
  else if (val === 'work_mode' && dev && dev.work_modes && dev.work_modes.length) act.value = { workMode: dev.work_modes[0].workMode, modeValue: dev.work_modes[0].modeValue };
  renderAutomations();
  saveAutomations();
}
function setActVal(key, idx, val) { STATE.automations[key].actions[idx].value = val; saveAutomations(); }
function setActBright(key, idx, val) { STATE.automations[key].actions[idx].brightness = val; saveAutomations(); }

async function saveAutomations() {
  STATE.automations.on_boot.enabled = document.getElementById('bootEnabled').checked;
  STATE.automations.on_shutdown.enabled = document.getElementById('shutEnabled').checked;
  await api('/api/smarthome/automations', STATE.automations);
}

async function testAuto(key) {
  await saveAutomations();
  toast('Running...');
  const r = await api('/api/smarthome/run', { trigger: key });
  toast(r.ok ? 'Done' : (r.message || 'Failed'));
}

function openQR() {
  document.getElementById('qrImg').src = '/api/smarthome/qr.svg?t=' + Date.now();
  document.getElementById('qrUrl').textContent = STATE.lan_url || window.location.href;
  document.getElementById('qrBackdrop').classList.add('open');
}
function closeQR() { document.getElementById('qrBackdrop').classList.remove('open'); }
function copyLanUrl() {
  const u = STATE.lan_url || window.location.href;
  navigator.clipboard.writeText(u).then(() => toast('Copied')).catch(() => toast(u));
}

loadState();
</script>
</body>
</html>
"""
