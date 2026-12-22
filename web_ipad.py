"""
iPad 1 (iOS 5.1.1 Safari) 100% compatible web client.
- Strictly ES5 JavaScript (var, function, XMLHttpRequest, no fetch/arrow/let/const)
- CSS2/3 with -webkit- prefixes, table layout (no flexbox/grid)
- Supports:
  * Custom themes, wallpapers, spacing, border radius, 3D depth, custom CSS
  * Live OpenDeck mode (renders live button PNG/JPG images from OpenDeck + keyDown/keyUp!)
  * Custom pages & folders, toggle buttons (2 states), multi-actions, dynamic live widgets
  * Auto-sync polling (updates automatically when edited in /studio or updated by OpenDeck)
  * Screen brightness dimmer synced with OpenDeck or Studio
"""

IPAD_HTML = r"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>iPad Stream Deck</title>
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<meta name="apple-mobile-web-app-title" content="StreamDeck">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<style type="text/css">
* {
  -webkit-box-sizing: border-box;
  box-sizing: border-box;
  -webkit-tap-highlight-color: rgba(0, 0, 0, 0);
  -webkit-user-select: none;
  user-select: none;
}
html, body {
  margin: 0;
  padding: 0;
  width: 100%;
  height: 100%;
  background-color: #111318;
  background-size: cover;
  background-position: center center;
  background-repeat: no-repeat;
  color: #f0f2f5;
  font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
  overflow: hidden;
}
#topbar {
  height: 54px;
  background-color: #1a1d24;
  border-bottom: 1px solid #2b303b;
  padding: 8px 12px;
  overflow: hidden;
  position: relative;
  z-index: 10;
}
#topbar.hidden {
  display: none;
}
#tabs {
  float: left;
  white-space: nowrap;
  overflow: hidden;
}
.tab {
  display: inline-block;
  padding: 8px 14px;
  margin-right: 7px;
  background-color: #262b36;
  color: #aeb6c4;
  font-size: 14px;
  font-weight: bold;
  -webkit-border-radius: 8px;
  border-radius: 8px;
  border: 1px solid #343b4a;
}
.tab.active {
  background-color: #2f6fed;
  color: #ffffff;
  border-color: #4f87ff;
}
.tab.opendeck-tab {
  border-color: #6e40c9;
  color: #d2b3ff;
}
.tab.opendeck-tab.active {
  background-color: #6e40c9;
  color: #ffffff;
  border-color: #a371f7;
}
#od-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  -webkit-border-radius: 4px;
  border-radius: 4px;
  background-color: #6e7681;
  margin-right: 5px;
  vertical-align: middle;
}
#od-dot.online {
  background-color: #3fb950;
}
#status {
  float: right;
  line-height: 36px;
  font-size: 13px;
  color: #8f9bb3;
  max-width: 240px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
#grid-wrap {
  position: absolute;
  top: 54px;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 10px;
  -webkit-transform: translate3d(0, 0, 0);
}
#grid-wrap.no-topbar {
  top: 0;
}
table.deck-grid {
  width: 100%;
  height: 100%;
  border-collapse: separate;
  border-spacing: 12px;
  table-layout: fixed;
}
table.deck-grid td {
  padding: 0;
  vertical-align: middle;
}
.deck-btn {
  display: block;
  width: 100%;
  height: 100%;
  background-color: #202530;
  border: 2px solid #323949;
  -webkit-border-radius: 16px;
  border-radius: 16px;
  text-align: center;
  color: #ffffff;
  text-decoration: none;
  position: relative;
  overflow: hidden;
}
.deck-btn.pressed {
  border-color: #79a7ff !important;
  background-color: #2f6fed !important;
}
.deck-btn.empty {
  background-color: #14171f;
  border: 1px solid #202532;
}
.deck-btn.od-key {
  background-color: #0b0d12;
  border: 2px solid #222734;
  -webkit-border-radius: 18px;
  border-radius: 18px;
  margin: 0 auto;
}
.deck-btn.od-key.pressed {
  background-color: #161c28 !important;
  border-color: #58a6ff !important;
}
.deck-btn.od-key-empty {
  background-color: #11141c;
  border: 1px solid #1e2330;
}
table.od-table {
  margin: 0 auto;
  border-collapse: separate;
  border-spacing: 14px;
}
table.od-table td {
  padding: 0;
  vertical-align: middle;
  text-align: center;
}
.btn-bg-img {
  position: absolute;
  top: 0;
  left: 0;
  width: 100%;
  height: 100%;
  z-index: 1;
  display: block;
}
.btn-inner {
  position: absolute;
  top: 50%;
  left: 6px;
  right: 6px;
  margin-top: -34px;
  height: 68px;
  z-index: 2;
}
.btn-icon {
  font-size: 30px;
  line-height: 36px;
  font-weight: bold;
  display: block;
}
.btn-label {
  font-size: 14px;
  line-height: 18px;
  margin-top: 3px;
  font-weight: bold;
  display: block;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.btn-sub {
  font-size: 11px;
  line-height: 14px;
  margin-top: 2px;
  color: #aeb6c4;
  display: block;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.btn-badge {
  position: absolute;
  top: 6px;
  right: 8px;
  font-size: 10px;
  font-weight: bold;
  padding: 2px 5px;
  -webkit-border-radius: 5px;
  border-radius: 5px;
  background-color: rgba(0, 0, 0, 0.45);
  color: #ffffff;
  z-index: 3;
}
.btn-label-bottom {
  position: absolute;
  left: 4px;
  right: 4px;
  bottom: 5px;
  font-size: 13px;
  font-weight: bold;
  text-align: center;
  color: #ffffff;
  background-color: rgba(0, 0, 0, 0.45);
  padding: 2px 4px;
  -webkit-border-radius: 6px;
  border-radius: 6px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  z-index: 3;
}
.vol-controls {
  position: absolute;
  left: 6px;
  right: 6px;
  bottom: 6px;
  height: 36px;
  z-index: 5;
}
.vol-btn {
  display: inline-block;
  width: 47%;
  height: 36px;
  line-height: 34px;
  font-size: 22px;
  font-weight: bold;
  color: #ffffff;
  background-color: rgba(255, 255, 255, 0.14);
  border: 1px solid rgba(255, 255, 255, 0.28);
  -webkit-border-radius: 8px;
  border-radius: 8px;
  text-align: center;
}
.vol-btn.vol-minus { float: left; }
.vol-btn.vol-plus { float: right; }
.vol-btn.pressed {
  background-color: #f0883e;
  border-color: #ffffff;
}
.has-vol .btn-inner {
  top: 38%;
}
#dimmer {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background-color: #000000;
  opacity: 0;
  display: none;
  pointer-events: none;
  z-index: 9999;
}
#mini-bar-toggle {
  position: fixed;
  top: 4px;
  right: 6px;
  z-index: 20;
  font-size: 11px;
  padding: 4px 8px;
  background-color: rgba(20, 24, 32, 0.75);
  color: #aeb6c4;
  border: 1px solid #343b4a;
  -webkit-border-radius: 6px;
  border-radius: 6px;
  display: none;
}
</style>
<style type="text/css" id="dynamic-theme-css"></style>
<style type="text/css" id="custom-user-css"></style>
</head>
<body>
<div id="topbar">
  <div id="tabs"></div>
  <div id="status">Connexion...</div>
</div>
<div id="mini-bar-toggle">Menu</div>
<div id="grid-wrap"></div>
<div id="dimmer"></div>

<script type="text/javascript">
(function() {
  var config = null;
  var currentMode = "pages"; // "pages" or "opendeck"
  var currentPage = 0;
  var configVersion = -1;
  var odVersion = -1;
  var odState = {
    connected: false,
    device: { name: "iPad Stream Deck", rows: 3, columns: 5 },
    imageVersions: {},
    brightness: 100
  };
  var widgetValues = {};
  var toggleStates = {};
  var pollTimer = null;
  var pollXhr = null;
  var isTouching = false;
  var hideTopbarOverride = false;

  var THEMES = {
    dark_pro: {
      bg: "#111318", topbar: "#1a1d24", topbarBorder: "#2b303b",
      btnBg: "#202530", btnBorder: "#323949", btnShadow: "#0b0d11",
      tabBg: "#262b36", tabText: "#aeb6c4", accent: "#2f6fed", text: "#ffffff"
    },
    oled_black: {
      bg: "#000000", topbar: "#08080a", topbarBorder: "#1b1b22",
      btnBg: "#111216", btnBorder: "#262830", btnShadow: "#000000",
      tabBg: "#14151a", tabText: "#8b949e", accent: "#58a6ff", text: "#ffffff"
    },
    cyberpunk: {
      bg: "#0b0716", topbar: "#140c26", topbarBorder: "#ff2a85",
      btnBg: "#1b1133", btnBorder: "#00f0ff", btnShadow: "#05020a",
      tabBg: "#221440", tabText: "#00f0ff", accent: "#ff2a85", text: "#ffffff"
    },
    retro_terminal: {
      bg: "#061108", topbar: "#091b0c", topbarBorder: "#1f5c28",
      btnBg: "#0b220f", btnBorder: "#2ea043", btnShadow: "#020803",
      tabBg: "#0d2912", tabText: "#56d364", accent: "#2ea043", text: "#7ee787"
    },
    ocean_glass: {
      bg: "#0b192c", topbar: "#102542", topbarBorder: "#1e3f66",
      btnBg: "#153257", btnBorder: "#2c5f9e", btnShadow: "#06101c",
      tabBg: "#16355c", tabText: "#a9d6ff", accent: "#00b4d8", text: "#ffffff"
    },
    streamdeck_classic: {
      bg: "#161616", topbar: "#1f1f1f", topbarBorder: "#333333",
      btnBg: "#242424", btnBorder: "#3c3c3c", btnShadow: "#0a0a0a",
      tabBg: "#2b2b2b", tabText: "#cccccc", accent: "#0099ff", text: "#ffffff"
    },
    minimal_light: {
      bg: "#eef1f6", topbar: "#ffffff", topbarBorder: "#d5dce6",
      btnBg: "#ffffff", btnBorder: "#cfd8e3", btnShadow: "#b8c2d1",
      tabBg: "#e2e7f0", tabText: "#3a4556", accent: "#2f6fed", text: "#1c2331"
    }
  };

  function escHtml(s) {
    if (s === null || s === undefined) return "";
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setStatus(msg, isError) {
    var el = document.getElementById("status");
    if (!el) return;
    el.innerHTML = escHtml(msg);
    el.style.color = isError ? "#ff6b6b" : "#7ee787";
  }

  function xhrGet(url, cb) {
    var req = new XMLHttpRequest();
    var sep = url.indexOf("?") === -1 ? "?_=" : "&_=";
    req.open("GET", url + sep + (new Date().getTime()), true);
    req.onreadystatechange = function() {
      if (req.readyState === 4) {
        if (req.status >= 200 && req.status < 300) {
          try {
            cb(null, JSON.parse(req.responseText));
          } catch (e) {
            cb("JSON", null);
          }
        } else {
          cb("HTTP " + req.status, null);
        }
      }
    };
    req.send(null);
  }

  function xhrPost(url, data, cb) {
    var req = new XMLHttpRequest();
    req.open("POST", url, true);
    req.setRequestHeader("Content-Type", "application/json");
    req.onreadystatechange = function() {
      if (req.readyState === 4) {
        if (req.status >= 200 && req.status < 300) {
          try {
            cb(null, JSON.parse(req.responseText));
          } catch (e) {
            cb("JSON", null);
          }
        } else {
          cb("HTTP " + req.status, null);
        }
      }
    };
    req.send(JSON.stringify(data));
  }

  function bindTap(el, handler) {
    var touched = false;
    el.ontouchstart = function(e) {
      touched = true;
      e.preventDefault();
      handler(el);
    };
    el.onclick = function(e) {
      if (touched) {
        touched = false;
        return;
      }
      e.preventDefault();
      handler(el);
    };
  }

  function bindPressRelease(el, onDown, onUp) {
    var active = false;
    var touched = false;
    el.ontouchstart = function(e) {
      touched = true;
      active = true;
      e.preventDefault();
      onDown(el);
    };
    el.ontouchend = function(e) {
      if (!active) return;
      active = false;
      e.preventDefault();
      onUp(el);
    };
    el.ontouchcancel = function(e) {
      if (!active) return;
      active = false;
      onUp(el);
    };
    el.onmousedown = function(e) {
      if (touched) return;
      active = true;
      e.preventDefault();
      onDown(el);
    };
    el.onmouseup = function(e) {
      if (touched) { touched = false; return; }
      if (!active) return;
      active = false;
      e.preventDefault();
      onUp(el);
    };
    el.onmouseout = function() {
      if (active && !touched) {
        active = false;
        onUp(el);
      }
    };
  }

  function applyTheme() {
    if (!config) return;
    var themeCfg = config.theme || {};
    var preset = THEMES[themeCfg.preset] || THEMES.dark_pro;
    var bg = themeCfg.background || preset.bg;
    var accent = themeCfg.accent || preset.accent;
    var radius = themeCfg.radius !== undefined ? parseInt(themeCfg.radius, 10) : 16;
    var spacing = themeCfg.spacing !== undefined ? parseInt(themeCfg.spacing, 10) : 12;
    var depth = themeCfg.shadowDepth !== undefined ? parseInt(themeCfg.shadowDepth, 10) : 4;
    var fontSize = themeCfg.fontSize !== undefined ? parseInt(themeCfg.fontSize, 10) : 14;
    var iconSize = themeCfg.iconSize !== undefined ? parseInt(themeCfg.iconSize, 10) : 30;
    var wallpaper = themeCfg.wallpaper || "";
    var hideBar = !!themeCfg.hideTopbar && !hideTopbarOverride;

    var topbar = document.getElementById("topbar");
    var wrap = document.getElementById("grid-wrap");
    var mini = document.getElementById("mini-bar-toggle");
    if (hideBar) {
      topbar.className = "hidden";
      wrap.className = "no-topbar";
      mini.style.display = "block";
    } else {
      topbar.className = "";
      wrap.className = "";
      mini.style.display = "none";
    }

    var css = "";
    css += "html, body { background-color: " + bg + "; color: " + preset.text + ";";
    if (wallpaper) {
      css += " background-image: url('" + wallpaper + "');";
    } else {
      css += " background-image: none;";
    }
    css += " }\n";
    css += "#topbar { background-color: " + preset.topbar + "; border-bottom-color: " + preset.topbarBorder + "; }\n";
    css += ".tab { background-color: " + preset.tabBg + "; color: " + preset.tabText + "; border-color: " + preset.topbarBorder + "; }\n";
    css += ".tab.active { background-color: " + accent + "; border-color: " + accent + "; color: #ffffff; }\n";
    css += "table.deck-grid { border-spacing: " + spacing + "px; }\n";
    css += ".deck-btn { background-color: " + preset.btnBg + "; border-color: " + preset.btnBorder + "; color: " + preset.text + ";";
    css += " -webkit-border-radius: " + radius + "px; border-radius: " + radius + "px;";
    css += " }\n";
    css += ".btn-label { font-size: " + fontSize + "px; }\n";
    css += ".btn-icon { font-size: " + iconSize + "px; line-height: " + (iconSize + 6) + "px; }\n";

    var styleEl = document.getElementById("dynamic-theme-css");
    if (styleEl.styleSheet) {
      styleEl.styleSheet.cssText = css;
    } else {
      styleEl.innerHTML = css;
    }

    var userStyle = document.getElementById("custom-user-css");
    var customCss = themeCfg.customCss || "";
    if (userStyle.styleSheet) {
      userStyle.styleSheet.cssText = customCss;
    } else {
      userStyle.innerHTML = customCss;
    }

    applyBrightness();
  }

  function applyBrightness() {
    var b = 100;
    if (currentMode === "opendeck" && odState && odState.connected) {
      b = odState.brightness;
    } else if (config && config.theme && config.theme.brightness !== undefined) {
      b = config.theme.brightness;
    }
    b = Math.max(10, Math.min(100, parseInt(b, 10) || 100));
    var dim = document.getElementById("dimmer");
    if (b >= 99) {
      dim.style.display = "none";
    } else {
      dim.style.display = "block";
      dim.style.opacity = String((100 - b) / 100);
    }
  }

  function renderTabs() {
    var tabsEl = document.getElementById("tabs");
    tabsEl.innerHTML = "";

    var odCfg = (config && config.opendeck) || {};
    if (odCfg.enabled !== false) {
      var odTab = document.createElement("div");
      odTab.className = "tab opendeck-tab" + (currentMode === "opendeck" ? " active" : "");
      var dotCls = odState.connected ? "online" : "";
      odTab.innerHTML = '<span id="od-dot" class="' + dotCls + '"></span>OpenDeck';
      bindTap(odTab, function() {
        currentMode = "opendeck";
        renderTabs();
        renderGrid();
        applyBrightness();
        restartPoll();
      });
      tabsEl.appendChild(odTab);
    }

    var pages = (config && config.pages) || [];
    for (var i = 0; i < pages.length; i++) {
      if (pages[i].hidden) continue;
      (function(idx) {
        var tab = document.createElement("div");
        tab.className = "tab" + (currentMode === "pages" && idx === currentPage ? " active" : "");
        tab.innerHTML = escHtml(pages[idx].name || ("Page " + (idx + 1)));
        bindTap(tab, function() {
          currentMode = "pages";
          currentPage = idx;
          renderTabs();
          renderGrid();
          applyBrightness();
          restartPoll();
        });
        tabsEl.appendChild(tab);
      })(i);
    }
  }

  function triggerCustomButton(el, pageIdx, btnIdx, btn) {
    el.className = "deck-btn pressed";
    setTimeout(function() {
      el.className = "deck-btn";
    }, 170);

    // Local page switch
    if (btn.type === "page") {
      var target = btn.targetPage;
      var pages = (config && config.pages) || [];
      for (var i = 0; i < pages.length; i++) {
        if (String(i) === String(target) || pages[i].name === target || pages[i].id === target) {
          currentMode = "pages";
          currentPage = i;
          renderTabs();
          renderGrid();
          setStatus("Page: " + (pages[i].name || (i + 1)), false);
          return;
        }
      }
      if (target === "opendeck") {
        currentMode = "opendeck";
        renderTabs();
        renderGrid();
        setStatus("Mode OpenDeck", false);
        return;
      }
    }

    setStatus("Envoi...", false);
    xhrPost("/api/trigger", { page: pageIdx, index: btnIdx }, function(err, res) {
      if (err) {
        setStatus("Erreur: " + err, true);
      } else if (!res.ok) {
        setStatus(res.message || "Erreur", true);
      } else {
        setStatus(res.message || "OK", false);
        if (res.toggleState !== undefined) {
          var key = pageIdx + ":" + btnIdx;
          toggleStates[key] = res.toggleState;
          renderGrid();
        }
      }
    });
  }

  function sendOpenDeckKey(eventType, pos) {
    var req = new XMLHttpRequest();
    req.open("POST", "/api/opendeck/key", true);
    req.setRequestHeader("Content-Type", "application/json");
    req.send('{"event":"' + eventType + '","position":' + pos + '}');
  }

  function renderOpenDeckGrid(wrap) {
    var dev = odState.device || { rows: 3, columns: 5 };
    var rows = dev.rows || 3;
    var cols = dev.columns || 5;
    var imgVers = odState.imageVersions || {};

    var availW = wrap.clientWidth - 20;
    var availH = wrap.clientHeight - 20;
    var gap = 14;
    var sizeW = Math.floor((availW - gap * (cols + 1)) / cols);
    var sizeH = Math.floor((availH - gap * (rows + 1)) / rows);
    var keySize = Math.max(56, Math.min(sizeW, sizeH, 175));
    var totalH = rows * keySize + (rows + 1) * gap;
    var topPad = Math.max(0, Math.floor((availH - totalH) / 2));

    var table = document.createElement("table");
    table.className = "od-table";
    table.style.marginTop = topPad + "px";
    var tbody = document.createElement("tbody");

    var pos = 0;
    for (var r = 0; r < rows; r++) {
      var tr = document.createElement("tr");
      for (var c = 0; c < cols; c++) {
        var td = document.createElement("td");
        (function(p) {
          var v = imgVers[String(p)];
          var btn = document.createElement("div");
          btn.className = "deck-btn od-key" + (v ? "" : " od-key-empty");
          btn.id = "od-key-" + p;
          btn.style.width = keySize + "px";
          btn.style.height = keySize + "px";

          if (v) {
            var img = document.createElement("img");
            img.className = "btn-bg-img";
            img.src = "/api/opendeck/img/" + p + "?v=" + v;
            img.setAttribute("data-ver", String(v));
            btn.appendChild(img);
          }

          bindPressRelease(
            btn,
            function(el) {
              isTouching = true;
              el.className = "deck-btn od-key pressed";
              sendOpenDeckKey("keyDown", p);
            },
            function(el) {
              isTouching = false;
              var hasImg = el.getElementsByTagName("img").length > 0;
              el.className = "deck-btn od-key" + (hasImg ? "" : " od-key-empty");
              sendOpenDeckKey("keyUp", p);
            }
          );
          td.appendChild(btn);
        })(pos);
        tr.appendChild(td);
        pos++;
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
  }

  function updateOpenDeckImagesInPlace() {
    if (currentMode !== "opendeck") return;
    var dev = odState.device || { rows: 3, columns: 5 };
    var total = (dev.rows || 3) * (dev.columns || 5);
    var firstKey = document.getElementById("od-key-0");
    var lastKey = document.getElementById("od-key-" + (total - 1));
    var extraKey = document.getElementById("od-key-" + total);
    if (!firstKey || !lastKey || extraKey) {
      renderGrid();
      return;
    }
    var imgVers = odState.imageVersions || {};
    for (var p = 0; p < total; p++) {
      var el = document.getElementById("od-key-" + p);
      if (!el) continue;
      var v = imgVers[String(p)];
      var existingImg = el.getElementsByTagName("img")[0];
      if (v) {
        var vs = String(v);
        if (existingImg) {
          if (existingImg.getAttribute("data-ver") !== vs) {
            existingImg.src = "/api/opendeck/img/" + p + "?v=" + vs;
            existingImg.setAttribute("data-ver", vs);
          }
        } else {
          el.innerHTML = "";
          el.className = "deck-btn od-key";
          var img = document.createElement("img");
          img.className = "btn-bg-img";
          img.src = "/api/opendeck/img/" + p + "?v=" + vs;
          img.setAttribute("data-ver", vs);
          el.appendChild(img);
        }
      } else if (existingImg) {
        el.innerHTML = "";
        el.className = "deck-btn od-key od-key-empty";
      }
    }
  }

  function renderCustomGrid(wrap) {
    var pages = (config && config.pages) || [];
    if (!pages.length) return;

    var page = pages[currentPage] || pages[0];
    var cols = page.cols || config.cols || 5;
    var rows = page.rows || config.rows || 3;
    var buttons = page.buttons || [];

    var table = document.createElement("table");
    table.className = "deck-grid";
    var tbody = document.createElement("tbody");

    var idx = 0;
    for (var r = 0; r < rows; r++) {
      var tr = document.createElement("tr");
      for (var c = 0; c < cols; c++) {
        var td = document.createElement("td");
        var btn = buttons[idx];
        if (btn && (btn.label || btn.icon || btn.image || btn.type || btn.widget)) {
          (function(b, buttonIdx) {
            var stateKey = currentPage + ":" + buttonIdx;
            var isToggled = !!toggleStates[stateKey];
            var activeState = (b.toggle && isToggled && b.stateOn) ? b.stateOn : b;

            var a = document.createElement("div");
            a.className = "deck-btn";
            a.id = "custom-btn-" + buttonIdx;

            var bgColor = activeState.color || b.color;
            var bgColor2 = activeState.color2 || b.color2;
            var borderColor = activeState.borderColor || b.borderColor || bgColor;
            var textColor = activeState.textColor || b.textColor;

            if (bgColor && bgColor2) {
              a.style.backgroundImage = "-webkit-linear-gradient(top, " + bgColor + ", " + bgColor2 + ")";
              a.style.backgroundColor = bgColor;
            } else if (bgColor) {
              a.style.backgroundColor = bgColor;
            }
            if (borderColor) {
              a.style.borderColor = borderColor;
            }
            if (textColor) {
              a.style.color = textColor;
            }

            var imgPath = activeState.image || b.image;
            if (imgPath) {
              var img = document.createElement("img");
              img.className = "btn-bg-img";
              img.src = imgPath;
              a.appendChild(img);
            }

            if (b.badge) {
              var badge = document.createElement("span");
              badge.className = "btn-badge";
              badge.innerHTML = escHtml(b.badge);
              a.appendChild(badge);
            }

            var labelText = activeState.label !== undefined ? activeState.label : (b.label || "");
            var iconText = activeState.icon !== undefined ? activeState.icon : (b.icon || "");
            var subText = activeState.subtitle !== undefined ? activeState.subtitle : (b.subtitle || "");

            if (b.widget && widgetValues[b.widget] !== undefined) {
              iconText = widgetValues[b.widget];
            }

            if (imgPath && !iconText) {
              if (labelText) {
                var lbl = document.createElement("div");
                lbl.className = "btn-label-bottom";
                lbl.innerHTML = escHtml(labelText);
                a.appendChild(lbl);
              }
            } else {
              var inner = document.createElement("div");
              inner.className = "btn-inner";
              var html = "";
              if (iconText) {
                html += '<span class="btn-icon" id="w-icon-' + buttonIdx + '">' + escHtml(iconText) + '</span>';
              }
              if (labelText) {
                html += '<span class="btn-label">' + escHtml(labelText) + '</span>';
              }
              if (subText) {
                html += '<span class="btn-sub">' + escHtml(subText) + '</span>';
              }
              inner.innerHTML = html;
              a.appendChild(inner);
            }

            bindTap(a, function(el) {
              triggerCustomButton(el, currentPage, buttonIdx, b);
            });

            if (b.widget === "volume") {
              a.className = "deck-btn has-vol";
              var vbar = document.createElement("div");
              vbar.className = "vol-controls";

              var vMinus = document.createElement("div");
              vMinus.className = "vol-btn vol-minus";
              vMinus.innerHTML = "-";
              var bindVolBtn = function(vEl, delta, baseCls) {
                var runVol = function(e) {
                  if (e) {
                    e.preventDefault();
                    if (e.stopPropagation) e.stopPropagation();
                  }
                  vEl.className = baseCls + " pressed";
                  setTimeout(function() { vEl.className = baseCls; }, 140);
                  xhrPost("/api/volume", { delta: delta }, function(err, res) {
                    if (!err && res && res.volume) {
                      widgetValues.volume = res.volume;
                      var wEl = document.getElementById("w-icon-" + buttonIdx);
                      if (wEl) wEl.innerHTML = escHtml(res.volume);
                      setStatus("Volume: " + res.volume, false);
                    }
                  });
                };
                var vTouched = false;
                vEl.ontouchstart = function(e) { vTouched = true; runVol(e); };
                vEl.onclick = function(e) { if (vTouched) { vTouched = false; return; } runVol(e); };
              };
              bindVolBtn(vMinus, -5, "vol-btn vol-minus");

              var vPlus = document.createElement("div");
              vPlus.className = "vol-btn vol-plus";
              vPlus.innerHTML = "+";
              bindVolBtn(vPlus, 5, "vol-btn vol-plus");

              vbar.appendChild(vMinus);
              vbar.appendChild(vPlus);
              a.appendChild(vbar);
            }

            td.appendChild(a);
          })(btn, idx);
        } else {
          var empty = document.createElement("div");
          empty.className = "deck-btn empty";
          td.appendChild(empty);
        }
        tr.appendChild(td);
        idx++;
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
  }

  function renderGrid() {
    var wrap = document.getElementById("grid-wrap");
    wrap.innerHTML = "";
    if (currentMode === "opendeck") {
      renderOpenDeckGrid(wrap);
    } else {
      renderCustomGrid(wrap);
    }
  }

  function loadConfig(cb) {
    xhrGet("/api/config", function(err, data) {
      if (err) {
        setStatus("Hors ligne (" + err + ")", true);
        if (cb) cb(false);
        return;
      }
      config = data;
      var pages = config.pages || [];
      if (currentPage >= pages.length) {
        currentPage = 0;
      }
      if (config.opendeck && config.opendeck.defaultMode && configVersion === -1) {
        currentMode = "opendeck";
      }
      applyTheme();
      renderTabs();
      renderGrid();
      setStatus(odState.connected ? "OpenDeck Connecte" : "Pret", false);
      if (cb) cb(true);
    });
  }

  function currentPageHasWidgets() {
    if (currentMode !== "pages" || !config || !config.pages) return false;
    var page = config.pages[currentPage];
    if (!page || !page.buttons) return false;
    for (var i = 0; i < page.buttons.length; i++) {
      if (page.buttons[i] && page.buttons[i].widget) return true;
    }
    return false;
  }

  function restartPoll() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    if (pollXhr) { try { pollXhr.abort(); } catch (e) {} pollXhr = null; }
    pollState();
  }

  function pollState() {
    if (isTouching) {
      pollTimer = setTimeout(pollState, 180);
      return;
    }
    var useLongPoll = (currentMode === "opendeck") || !currentPageHasWidgets();
    var url = "/api/state?cv=" + configVersion + "&ov=" + odVersion + (useLongPoll ? "&wait=1" : "");
    var req = new XMLHttpRequest();
    pollXhr = req;
    req.open("GET", url + "&_=" + (new Date().getTime()), true);
    req.onreadystatechange = function() {
      if (req.readyState !== 4) return;
      if (pollXhr === req) pollXhr = null;
      if (req.status >= 200 && req.status < 300) {
        var st = null;
        try { st = JSON.parse(req.responseText); } catch (e) {}
        if (st) {
          var needTabs = false;
          if (st.opendeck) {
            var prevConn = odState.connected;
            odState.connected = !!st.opendeck.connected;
            if (st.opendeck.device) odState.device = st.opendeck.device;
            if (st.opendeck.brightness !== undefined && st.opendeck.brightness !== odState.brightness) {
              odState.brightness = st.opendeck.brightness;
              applyBrightness();
            }
            if (prevConn !== odState.connected) {
              needTabs = true;
              setStatus(odState.connected ? "OpenDeck Connecte" : "Pret", false);
            }
            if (st.opendeck.imageVersions) {
              odState.imageVersions = st.opendeck.imageVersions;
              odVersion = st.opendeck.version;
              updateOpenDeckImagesInPlace();
            }
          }
          if (st.widgets) {
            widgetValues = st.widgets;
            if (currentMode === "pages" && config && config.pages && config.pages[currentPage]) {
              var btns = config.pages[currentPage].buttons || [];
              for (var i = 0; i < btns.length; i++) {
                if (btns[i] && btns[i].widget && widgetValues[btns[i].widget] !== undefined) {
                  var wEl = document.getElementById("w-icon-" + i);
                  if (wEl) wEl.innerHTML = escHtml(widgetValues[btns[i].widget]);
                }
              }
            }
          }
          if (st.toggleStates) {
            toggleStates = st.toggleStates;
          }
          if (st.configVersion !== undefined && st.configVersion !== configVersion) {
            configVersion = st.configVersion;
            loadConfig();
          } else if (needTabs) {
            renderTabs();
          }
        }
        pollTimer = setTimeout(pollState, useLongPoll ? 60 : 2000);
      } else if (req.status !== 0) {
        pollTimer = setTimeout(pollState, 2000);
      }
    };
    req.send(null);
  }

  window.onresize = function() {
    if (currentMode === "opendeck") renderGrid();
  };

  var miniBtn = document.getElementById("mini-bar-toggle");
  bindTap(miniBtn, function() {
    hideTopbarOverride = !hideTopbarOverride;
    applyTheme();
  });

  document.ontouchmove = function(e) {
    e.preventDefault();
  };

  loadConfig(function() {
    pollState();
  });
})();
</script>
</body>
</html>
"""
