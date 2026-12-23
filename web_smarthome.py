"""
Modern Dark Glassmorphic Web UI for Smart Home Sync (Govee + Meross) & PC Automations.
Served at http://127.0.0.1:8765/smarthome
"""

SMARTHOME_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Smart Home Sync — iPad StreamDeck</title>
<style>
  :root {
    --bg: #0b0e14;
    --panel: #121722;
    --card: #182030;
    --border: #253047;
    --text: #eef2fa;
    --muted: #8b97b0;
    --accent: #3b82f6;
    --green: #22c55e;
    --red: #ef4444;
    --purple: #a855f7;
    --cyan: #38bdf8;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    min-height: 100vh;
    padding: 24px;
  }
  .wrap { max-width: 1120px; margin: 0 auto; }
  header {
    display: flex; align-items: center; justify-content: space-between;
    margin-bottom: 24px; padding-bottom: 16px; border-bottom: 1px solid var(--border);
  }
  .title { display: flex; align-items: center; gap: 12px; }
  .title h1 { font-size: 22px; font-weight: 700; letter-spacing: -0.3px; }
  .badge {
    font-size: 12px; padding: 4px 10px; border-radius: 999px;
    background: rgba(56,189,248,.14); color: var(--cyan); border: 1px solid rgba(56,189,248,.3);
  }
  .nav-link {
    color: var(--muted); text-decoration: none; font-size: 13px;
    padding: 8px 14px; border-radius: 10px; background: var(--panel); border: 1px solid var(--border);
  }
  .nav-link:hover { color: var(--text); border-color: var(--accent); }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 18px; margin-bottom: 22px; }
  .panel {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 16px; padding: 20px;
  }
  .panel h2 { font-size: 16px; font-weight: 600; margin-bottom: 6px; display: flex; align-items: center; justify-content: space-between; }
  .sub { font-size: 12.5px; color: var(--muted); margin-bottom: 16px; line-height: 1.45; }
  label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 5px; margin-top: 10px; }
  input[type=text], input[type=password], input[type=email], select {
    width: 100%; background: var(--bg); color: var(--text);
    border: 1px solid var(--border); border-radius: 10px; padding: 9px 12px; font-size: 13.5px;
    outline: none;
  }
  input:focus, select:focus { border-color: var(--accent); }
  .row { display: flex; gap: 10px; align-items: center; }
  .btn {
    cursor: pointer; border: none; border-radius: 10px; padding: 9px 15px;
    font-size: 13px; font-weight: 600; color: #fff; background: var(--accent);
    transition: opacity .15s, transform .08s;
  }
  .btn:hover { opacity: .92; }
  .btn:active { transform: scale(.98); }
  .btn-green { background: #16a34a; }
  .btn-red { background: #dc2626; }
  .btn-ghost { background: var(--card); border: 1px solid var(--border); color: var(--text); }
  .btn-sm { padding: 6px 11px; font-size: 12px; border-radius: 8px; }
  .status-pill {
    font-size: 11px; padding: 3px 9px; border-radius: 999px; font-weight: 600;
  }
  .ok { background: rgba(34,197,94,.16); color: #4ade80; }
  .warn { background: rgba(239,68,68,.15); color: #f87171; }
  .devices-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 14px; }
  .dev-card {
    background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 15px;
    transition: opacity .15s;
  }
  .dev-card.disabled { opacity: .45; }
  .dev-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
  .dev-name { font-weight: 600; font-size: 14.5px; }
  .dev-brand { font-size: 11px; text-transform: uppercase; letter-spacing: .6px; color: var(--cyan); }
  .chips { display: flex; gap: 7px; flex-wrap: wrap; margin-top: 10px; }
  .chip {
    width: 26px; height: 26px; border-radius: 50%; cursor: pointer;
    border: 2px solid rgba(255,255,255,.25);
  }
  .chip:hover { transform: scale(1.1); }
  .auto-list { display: flex; flex-direction: column; gap: 10px; margin-bottom: 12px; }
  .auto-item {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    background: var(--card); border: 1px solid var(--border); border-radius: 11px; padding: 10px;
  }
  .auto-item select { width: auto; flex: 1; min-width: 120px; padding: 7px 10px; font-size: 12.5px; }
  .auto-item input[type=color] {
    width: 38px; height: 34px; border: 1px solid var(--border); border-radius: 8px; background: var(--bg); cursor: pointer;
  }
  .toast {
    position: fixed; bottom: 22px; right: 22px; background: #1e293b; color: #fff;
    border: 1px solid var(--border); padding: 11px 16px; border-radius: 12px;
    font-size: 13px; box-shadow: 0 10px 30px rgba(0,0,0,.45); opacity: 0; pointer-events: none;
    transition: opacity .2s;
  }
  .toast.show { opacity: 1; }
  .switch-lbl { display: inline-flex; align-items: center; gap: 7px; font-size: 12.5px; color: var(--muted); cursor: pointer; margin: 0; }
  .qr-backdrop {
    position: fixed; inset: 0; background: rgba(0,0,0,.72); display: none;
    align-items: center; justify-content: center; z-index: 100; padding: 16px;
  }
  .qr-backdrop.open { display: flex; }
  .qr-modal {
    background: var(--panel); border: 1px solid var(--border); border-radius: 20px;
    padding: 24px; max-width: 340px; width: 100%; text-align: center;
    box-shadow: 0 20px 60px rgba(0,0,0,.6);
  }
  .qr-box {
    background: #fff; border-radius: 14px; padding: 12px; display: inline-block; margin: 14px 0;
  }
  .qr-box img { width: 210px; height: 210px; display: block; }
  .qr-url {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px;
    color: var(--cyan); background: var(--bg); border: 1px solid var(--border);
    border-radius: 9px; padding: 8px 10px; word-break: break-all; margin-bottom: 14px;
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="title">
      <h1>Smart Home Sync</h1>
      <span class="badge">Govee + Meross + Google Home + iPad</span>
    </div>
    <div class="row">
      <button class="btn btn-ghost" onclick="openQR()">📱 Mobile QR</button>
      <a class="nav-link" href="/">← StreamDeck Studio</a>
    </div>
  </header>

  <div class="grid-2">
    <!-- Govee Account -->
    <div class="panel">
      <h2>
        <span>Govee Cloud API v2</span>
        <span id="goveeStatus" class="status-pill warn">Not synced</span>
      </h2>
      <p class="sub">In Govee Home app: Profile → Settings → Apply for API Key. Enables RGB color + Ambilight / Video Snapshot control.</p>
      <label>Govee API Key</label>
      <div class="row">
        <input id="goveeKey" type="password" placeholder="Paste your Govee API Key">
        <button class="btn" onclick="syncGovee()">Sync Govee</button>
      </div>
    </div>

    <!-- Meross Account -->
    <div class="panel">
      <h2>
        <span>Meross Smart Plugs</span>
        <span id="merossStatus" class="status-pill warn">Not synced</span>
      </h2>
      <p class="sub">Stored locally only in <code>~/.config/ipad-streamdeck/smarthome.json</code> (chmod 600, never pushed to git).</p>
      <div class="row">
        <div style="flex:1">
          <label>Email</label>
          <input id="merossEmail" type="email" placeholder="you@email.com">
        </div>
        <div style="width:105px">
          <label>Region</label>
          <select id="merossRegion">
            <option value="eu">Europe</option>
            <option value="us">US</option>
            <option value="ap">Asia</option>
          </select>
        </div>
      </div>
      <label>Password</label>
      <div class="row">
        <input id="merossPass" type="password" placeholder="Meross password">
        <button class="btn" onclick="syncMeross()">Sync Meross</button>
      </div>
    </div>

    <!-- Google Home Routines (Webhooks) -->
    <div class="panel">
      <h2>
        <span>Google Home Routines</span>
        <span class="status-pill ok">Webhook</span>
      </h2>
      <p class="sub">Google Home has no consumer API key — trigger any Google Home Routine via IFTTT / Voice Monkey / Webhook URL, controllable on Boot, Shutdown &amp; iPad.</p>
      <label>Routine / Device Name</label>
      <input id="ghName" type="text" placeholder="e.g. Desk Ambilight Routine">
      <label>ON Webhook URL</label>
      <input id="ghOnUrl" type="text" placeholder="https://maker.ifttt.com/trigger/...">
      <label>OFF Webhook URL (optional)</label>
      <div class="row">
        <input id="ghOffUrl" type="text" placeholder="https://maker.ifttt.com/trigger/...">
        <button class="btn" onclick="addGoogleHome()">Add</button>
      </div>
    </div>

    <!-- Home Assistant (Google Home / Matter / Hue / Tuya Bridge) -->
    <div class="panel">
      <h2>
        <span>Home Assistant (Google / Matter)</span>
        <span id="haStatus" class="status-pill warn">Not synced</span>
      </h2>
      <p class="sub">Syncs all Google Home, Matter, Hue, Tapo &amp; Tuya lights/switches/scenes from Home Assistant in 1 click.</p>
      <label>Home Assistant URL</label>
      <input id="haUrl" type="text" placeholder="http://homeassistant.local:8123">
      <label>Long-Lived Access Token</label>
      <div class="row">
        <input id="haToken" type="password" placeholder="Paste HA token">
        <button class="btn" onclick="syncHA()">Sync HA</button>
      </div>
    </div>
  </div>

  <!-- Live Devices -->
  <div class="panel" style="margin-bottom:22px;">
    <h2>
      <span>Synced Devices</span>
      <div class="row">
        <button id="hiddenToggle" class="btn btn-ghost btn-sm" style="display:none" onclick="toggleShowHidden()">Show hidden (0)</button>
        <span id="devCount" class="badge">0 devices</span>
      </div>
    </h2>
    <p class="sub">Click ✕ to hide devices you don't want to see. Only visible devices sync to your iPad and Automations.</p>
    <div id="devicesGrid" class="devices-grid"></div>
  </div>

  <!-- PC Automations -->
  <div class="grid-2">
    <div class="panel">
      <h2>
        <span>On PC Boot</span>
        <label class="switch-lbl"><input id="bootEnabled" type="checkbox" checked onchange="saveAutomations()"> Active</label>
      </h2>
      <p class="sub">Runs automatically when your PC starts (e.g. Meross Plug ON + Govee Light Blue).</p>
      <div id="bootActions" class="auto-list"></div>
      <div class="row">
        <button class="btn btn-ghost btn-sm" onclick="addAction('on_boot')">+ Add Action</button>
        <button class="btn btn-green btn-sm" onclick="testAuto('on_boot')">Test Boot Now</button>
      </div>
    </div>

    <div class="panel">
      <h2>
        <span>On PC Shutdown</span>
        <label class="switch-lbl"><input id="shutEnabled" type="checkbox" checked onchange="saveAutomations()"> Active</label>
      </h2>
      <p class="sub">Runs automatically when your PC shuts down (e.g. Meross Plug OFF + Govee Ambilight).</p>
      <div id="shutActions" class="auto-list"></div>
      <div class="row">
        <button class="btn btn-ghost btn-sm" onclick="addAction('on_shutdown')">+ Add Action</button>
        <button class="btn btn-red btn-sm" onclick="testAuto('on_shutdown')">Test Shutdown Now</button>
      </div>
    </div>
  </div>
</div>

<div id="qrBackdrop" class="qr-backdrop" onclick="if(event.target===this)closeQR()">
  <div class="qr-modal">
    <h2 style="font-size:17px;margin-bottom:4px;">Connect on Mobile</h2>
    <p class="sub" style="margin-bottom:0;">Scan this QR code with your phone on the same Wi-Fi</p>
    <div class="qr-box"><img id="qrImg" src="" alt="QR Code"></div>
    <div id="qrUrl" class="qr-url">Loading...</div>
    <div class="row" style="justify-content:center;">
      <button class="btn btn-sm" onclick="copyLanUrl()">Copy URL</button>
      <button class="btn btn-ghost btn-sm" onclick="closeQR()">Close</button>
    </div>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
let STATE = { devices: [], automations: { on_boot: { enabled: true, actions: [] }, on_shutdown: { enabled: true, actions: [] } } };
let SHOW_HIDDEN = false;

function toggleShowHidden() {
  SHOW_HIDDEN = !SHOW_HIDDEN;
  renderDevices();
}

function toast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(t._tm);
  t._tm = setTimeout(() => t.classList.remove('show'), 3200);
}

async function api(path, body) {
  const opts = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
  const r = await fetch(path, opts);
  return await r.json();
}

async function loadState() {
  const d = await api('/api/smarthome/status');
  STATE = d;
  const gs = document.getElementById('goveeStatus');
  if (d.govee && d.govee.configured) {
    gs.textContent = 'Synced ' + (d.govee.api_key_hint || '');
    gs.className = 'status-pill ok';
  }
  const ms = document.getElementById('merossStatus');
  if (d.meross && d.meross.configured) {
    ms.textContent = 'Synced';
    ms.className = 'status-pill ok';
    document.getElementById('merossEmail').value = d.meross.email || '';
    document.getElementById('merossRegion').value = d.meross.region || 'eu';
  }
  const hs = document.getElementById('haStatus');
  if (d.homeassistant && d.homeassistant.configured) {
    hs.textContent = 'Synced';
    hs.className = 'status-pill ok';
    document.getElementById('haUrl').value = d.homeassistant.url || '';
  }
  document.getElementById('bootEnabled').checked = d.automations.on_boot.enabled;
  document.getElementById('shutEnabled').checked = d.automations.on_shutdown.enabled;
  renderDevices();
  renderAutomations();
}

function renderDevices() {
  const grid = document.getElementById('devicesGrid');
  const allDevs = STATE.devices || [];
  const visibleDevs = allDevs.filter(d => d.enabled !== false);
  const hiddenCount = allDevs.length - visibleDevs.length;
  const ht = document.getElementById('hiddenToggle');
  if (hiddenCount > 0) {
    ht.style.display = 'inline-block';
    ht.textContent = SHOW_HIDDEN ? 'Hide hidden' : ('Show hidden (' + hiddenCount + ')');
  } else {
    ht.style.display = 'none';
    SHOW_HIDDEN = false;
  }
  const devs = SHOW_HIDDEN ? allDevs : visibleDevs;
  document.getElementById('devCount').textContent = visibleDevs.length + ' active';
  if (!devs.length) {
    grid.innerHTML = '<div class="sub">No visible devices. Sync an account above or click "Show hidden" to restore hidden devices.</div>';
    return;
  }
  grid.innerHTML = '';
  devs.forEach(dev => {
    const enabled = (dev.enabled !== false);
    const card = document.createElement('div');
    card.className = 'dev-card' + (enabled ? '' : ' disabled');
    const offTag = (dev.online === false) ? ' <span class="status-pill warn" style="margin-left:6px">Offline</span>' : '';
    let extra = '';
    if (dev.brand === 'govee' || (dev.brand === 'homeassistant' && dev.has_color)) {
      extra += `
        <div class="chips">
          <div class="chip" style="background:#4FC3F7" title="Light Blue" onclick="ctrl('${dev.id}','color','#4FC3F7')"></div>
          <div class="chip" style="background:#38BDF8" title="Sky Blue" onclick="ctrl('${dev.id}','color','#38BDF8')"></div>
          <div class="chip" style="background:#FFFFFF" title="White" onclick="ctrl('${dev.id}','color','#FFFFFF')"></div>
          <div class="chip" style="background:#A855F7" title="Purple" onclick="ctrl('${dev.id}','color','#A855F7')"></div>
          <div class="chip" style="background:#FB923C" title="Warm" onclick="ctrl('${dev.id}','color','#FB923C')"></div>
          <input type="color" value="#4FC3F7" style="width:28px;height:26px;border:none;background:none;cursor:pointer" onchange="ctrl('${dev.id}','color',this.value)">
        </div>`;
      if (dev.snapshots && dev.snapshots.length) {
        const opts = dev.snapshots.map((s, i) => `<option value="${i}">${s.name}</option>`).join('');
        extra += `<div class="row" style="margin-top:10px">
          <select id="snap_${dev.id.replace(/[^a-z0-9]/gi,'_')}">${opts}</select>
          <button class="btn btn-ghost btn-sm" onclick="runSnap('${dev.id}')">Snapshot</button>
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
    const hideOrRestoreBtn = enabled
      ? `<button class="btn btn-ghost btn-sm" title="Hide device" onclick="${dev.brand === 'googlehome' ? `removeDev('${dev.id}')` : `toggleDev('${dev.id}', false)`}">✕</button>`
      : `<button class="btn btn-sm" title="Restore device" onclick="toggleDev('${dev.id}', true)">Restore</button>`;
    card.innerHTML = `
      <div class="dev-head">
        <div>
          <div class="dev-brand">${dev.brand}${offTag}</div>
          <div class="dev-name">${dev.name}</div>
        </div>
        <div class="row">
          <button class="btn btn-green btn-sm" onclick="ctrl('${dev.id}','on')">ON</button>
          <button class="btn btn-red btn-sm" onclick="ctrl('${dev.id}','off')">OFF</button>
          ${hideOrRestoreBtn}
        </div>
      </div>
      ${extra}`;
    grid.appendChild(card);
  });
}

async function ctrl(id, action, value) {
  toast('Sending ' + action + '...');
  const r = await api('/api/smarthome/control', { device_id: id, action, value });
  toast(r.ok ? 'Done!' : ('Error: ' + r.message));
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

async function syncGovee() {
  const key = document.getElementById('goveeKey').value.trim();
  toast('Syncing Govee...');
  const r = await api('/api/smarthome/sync/govee', { api_key: key });
  toast(r.message || (r.ok ? 'Synced!' : 'Failed'));
  if (r.ok) { document.getElementById('goveeKey').value = ''; loadState(); }
}

async function syncMeross() {
  const email = document.getElementById('merossEmail').value.trim();
  const password = document.getElementById('merossPass').value;
  const region = document.getElementById('merossRegion').value;
  toast('Syncing Meross...');
  const r = await api('/api/smarthome/sync/meross', { email, password, region });
  toast(r.message || (r.ok ? 'Synced!' : 'Failed'));
  if (r.ok) { document.getElementById('merossPass').value = ''; loadState(); }
}

async function addGoogleHome() {
  const name = document.getElementById('ghName').value.trim();
  const on_url = document.getElementById('ghOnUrl').value.trim();
  const off_url = document.getElementById('ghOffUrl').value.trim();
  const r = await api('/api/smarthome/googlehome/add', { name, on_url, off_url });
  toast(r.message || (r.ok ? 'Added!' : 'Failed'));
  if (r.ok) {
    document.getElementById('ghName').value = '';
    document.getElementById('ghOnUrl').value = '';
    document.getElementById('ghOffUrl').value = '';
    loadState();
  }
}

async function removeDev(id) {
  const r = await api('/api/smarthome/device/remove', { device_id: id });
  toast(r.message || 'Removed');
  loadState();
}

async function toggleDev(id, enabled) {
  const r = await api('/api/smarthome/device/toggle', { device_id: id, enabled });
  const d = (STATE.devices || []).find(x => x.id === id);
  if (d) d.enabled = enabled;
  renderDevices();
  renderAutomations();
  toast(enabled ? 'Enabled on iPad' : 'Hidden from iPad');
}

async function syncHA() {
  const url = document.getElementById('haUrl').value.trim();
  const token = document.getElementById('haToken').value.trim();
  toast('Syncing Home Assistant...');
  const r = await api('/api/smarthome/sync/homeassistant', { url, token });
  toast(r.message || (r.ok ? 'Synced!' : 'Failed'));
  if (r.ok) { document.getElementById('haToken').value = ''; loadState(); }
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
    box.innerHTML = '<div class="sub" style="margin:0">No actions yet. Click "+ Add Action".</div>';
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
      `<option value="${d.id}" ${d.id===act.device_id?'selected':''}>${d.name} (${d.brand})</option>`
    ).join('');
    const dev = activeDevs.find(d => d.id === act.device_id) || activeDevs[0];
    let actionOpts = `<option value="on" ${act.action==='on'?'selected':''}>Turn ON</option>
                      <option value="off" ${act.action==='off'?'selected':''}>Turn OFF</option>`;
    if (dev && dev.brand === 'govee') {
      actionOpts += `<option value="color" ${act.action==='color'?'selected':''}>Set Color</option>`;
      if (dev.snapshots && dev.snapshots.length)
        actionOpts += `<option value="snapshot" ${act.action==='snapshot'?'selected':''}>Snapshot</option>`;
      if (dev.work_modes && dev.work_modes.length)
        actionOpts += `<option value="work_mode" ${act.action==='work_mode'?'selected':''}>Work Mode</option>`;
    }
    let valHtml = '';
    if (act.action === 'color') {
      valHtml = `<input type="color" value="${act.value || '#4FC3F7'}" onchange="setActVal('${key}',${idx},this.value)">`;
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
      <button class="btn btn-ghost btn-sm" onclick="delAct('${key}',${idx})">✕</button>`;
    box.appendChild(row);
  });
  if (repaired) saveAutomations();
}

function addAction(key) {
  const activeDevs = (STATE.devices || []).filter(d => d.enabled !== false);
  if (!activeDevs.length) { toast('Enable or sync at least one device first!'); return; }
  const first = activeDevs[0];
  STATE.automations[key].actions.push({ device_id: first.id, action: key === 'on_boot' ? 'on' : 'off', value: '#4FC3F7' });
  renderAutomations();
  saveAutomations();
}
function delAct(key, idx) {
  STATE.automations[key].actions.splice(idx, 1);
  renderAutomations();
  saveAutomations();
}
function setActDev(key, idx, val) {
  STATE.automations[key].actions[idx].device_id = val;
  STATE.automations[key].actions[idx].action = 'on';
  renderAutomations();
  saveAutomations();
}
function setActType(key, idx, val) {
  const act = STATE.automations[key].actions[idx];
  act.action = val;
  const dev = STATE.devices.find(d => d.id === act.device_id);
  if (val === 'color') act.value = '#4FC3F7';
  else if (val === 'snapshot' && dev && dev.snapshots && dev.snapshots.length) act.value = dev.snapshots[0].value;
  else if (val === 'work_mode' && dev && dev.work_modes && dev.work_modes.length) act.value = { workMode: dev.work_modes[0].workMode, modeValue: dev.work_modes[0].modeValue };
  renderAutomations();
  saveAutomations();
}
function setActVal(key, idx, val) {
  STATE.automations[key].actions[idx].value = val;
  saveAutomations();
}

async function saveAutomations() {
  STATE.automations.on_boot.enabled = document.getElementById('bootEnabled').checked;
  STATE.automations.on_shutdown.enabled = document.getElementById('shutEnabled').checked;
  const r = await api('/api/smarthome/automations', STATE.automations);
  if (r.ok) toast('Automations saved!');
}

async function testAuto(key) {
  await saveAutomations();
  toast('Running ' + key + '...');
  const r = await api('/api/smarthome/run', { trigger: key });
  const okCnt = (r.results || []).filter(x => x.ok).length;
  const tot = (r.results || []).length;
  toast(r.ok ? (`Done! (${okCnt}/${tot} actions)`) : ('Error: ' + (r.message || 'failed')));
}

function openQR() {
  document.getElementById('qrImg').src = '/api/smarthome/qr.svg?t=' + Date.now();
  document.getElementById('qrUrl').textContent = STATE.lan_url || window.location.href;
  document.getElementById('qrBackdrop').classList.add('open');
}
function closeQR() {
  document.getElementById('qrBackdrop').classList.remove('open');
}
function copyLanUrl() {
  const u = STATE.lan_url || window.location.href;
  navigator.clipboard.writeText(u).then(() => toast('URL copied!')).catch(() => toast(u));
}

loadState();
</script>
</body>
</html>
"""
