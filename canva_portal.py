"""Self-contained HTML views for the Zero-Config Canva -> WorshipTools Team Web Portal
and the public Privacy Policy / Terms of Use pages required for Canva Marketplace review.
"""

import json


_BASE_STYLE = """
  :root {
    --bg: #f4f6fb;
    --card: #ffffff;
    --text: #18202c;
    --muted: #5a6679;
    --border: #dce2ec;
    --primary: #4f46e5;
    --primary-hover: #4338ca;
    --primary-soft: #eef2ff;
    --ok-bg: #ecfdf5;
    --ok-border: #6ee7b7;
    --ok-text: #065f46;
    --warn-bg: #fffbeb;
    --warn-border: #fcd34d;
    --warn-text: #92400e;
    --err-bg: #fef2f2;
    --err-border: #fca5a5;
    --err-text: #991b1b;
    --radius: 14px;
    --shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #0f141e;
      --card: #171e2c;
      --text: #eef2f7;
      --muted: #98a4b7;
      --border: #2a3448;
      --primary: #6366f1;
      --primary-hover: #818cf8;
      --primary-soft: #1e2240;
      --ok-bg: #062a20;
      --ok-border: #10b981;
      --ok-text: #a7f3d0;
      --warn-bg: #2a2006;
      --warn-border: #f59e0b;
      --warn-text: #fde68a;
      --err-bg: #2f1014;
      --err-border: #ef4444;
      --err-text: #fecaca;
      --shadow: 0 10px 30px rgba(0, 0, 0, 0.35);
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }
  a { color: var(--primary); text-decoration: none; }
  a:hover { text-decoration: underline; }
  .wrap { max-width: 980px; margin: 0 auto; padding: 24px 16px 48px; }
  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; margin-bottom: 20px;
  }
  .brand h1 { margin: 0; font-size: 1.45rem; letter-spacing: -0.02em; }
  .brand p { margin: 2px 0 0; color: var(--muted); font-size: 0.9rem; }
  .header-actions { display: flex; gap: 8px; align-items: center; }
  .grid { display: grid; grid-template-columns: 1.15fr 1fr; gap: 18px; }
  @media (max-width: 820px) { .grid { grid-template-columns: 1fr; } }
  .card {
    background: var(--card); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 20px; box-shadow: var(--shadow);
  }
  .card h2 { margin: 0 0 12px; font-size: 1.05rem; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .card-sub { color: var(--muted); font-size: 0.85rem; margin: -6px 0 12px; }
  label { display: block; font-size: 0.85rem; font-weight: 600; margin-bottom: 5px; }
  input[type="text"], input[type="password"], input[type="number"], select {
    width: 100%; padding: 9px 12px; border-radius: 9px;
    border: 1px solid var(--border); background: var(--bg); color: var(--text);
    font-size: 0.92rem;
  }
  input:focus, select:focus { outline: 2px solid var(--primary); border-color: transparent; }
  .field { margin-bottom: 14px; }
  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 8px;
    padding: 9px 15px; border-radius: 9px; border: 1px solid var(--border);
    background: var(--card); color: var(--text); font-weight: 600; font-size: 0.9rem;
    cursor: pointer; transition: background 0.15s, border-color 0.15s, opacity 0.15s;
  }
  .btn:hover:not(:disabled) { border-color: var(--primary); }
  .btn:disabled { opacity: 0.6; cursor: not-allowed; }
  .btn-primary {
    width: 100%; padding: 12px 18px; font-size: 0.98rem;
    background: var(--primary); border-color: var(--primary); color: #fff;
  }
  .btn-primary:hover:not(:disabled) { background: var(--primary-hover); border-color: var(--primary-hover); }
  .btn-sm { padding: 6px 10px; font-size: 0.8rem; }
  .design-list {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
    gap: 10px; max-height: 410px; overflow-y: auto; padding-right: 2px;
  }
  .design-item {
    border: 2px solid var(--border); border-radius: 10px; overflow: hidden;
    cursor: pointer; background: var(--bg); transition: border-color 0.15s, transform 0.1s;
    text-align: left; padding: 0; color: inherit;
  }
  .design-item:hover { border-color: var(--primary); transform: translateY(-1px); }
  .design-item.selected { border-color: var(--primary); background: var(--primary-soft); }
  .design-thumb {
    width: 100%; aspect-ratio: 16 / 9; object-fit: cover; display: block;
    background: var(--border);
  }
  .design-thumb-placeholder {
    width: 100%; aspect-ratio: 16 / 9; display: flex; align-items: center;
    justify-content: center; color: var(--muted); font-size: 0.8rem; background: var(--border);
  }
  .design-meta { padding: 8px 10px; }
  .design-title {
    font-size: 0.82rem; font-weight: 600; line-height: 1.25;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }
  .design-folder { font-size: 0.72rem; color: var(--muted); margin-top: 3px; }
  .check-row {
    display: flex; align-items: flex-start; gap: 9px; margin-bottom: 10px;
    font-size: 0.88rem; cursor: pointer; font-weight: 500;
  }
  .check-row input[type="checkbox"] { margin-top: 3px; width: 16px; height: 16px; accent-color: var(--primary); }
  .inline-row { display: flex; gap: 10px; align-items: center; }
  .inline-row > div { flex: 1; }
  details { margin-top: 14px; border-top: 1px solid var(--border); padding-top: 10px; }
  summary { cursor: pointer; font-size: 0.85rem; font-weight: 600; color: var(--muted); }
  .alert {
    border-radius: 10px; padding: 12px 14px; margin-top: 14px; font-size: 0.88rem;
    border: 1px solid var(--border);
  }
  .alert-ok { background: var(--ok-bg); border-color: var(--ok-border); color: var(--ok-text); }
  .alert-warn { background: var(--warn-bg); border-color: var(--warn-border); color: var(--warn-text); }
  .alert-err { background: var(--err-bg); border-color: var(--err-border); color: var(--err-text); }
  .badge {
    display: inline-block; font-size: 0.7rem; padding: 1px 6px; border-radius: 999px;
    background: var(--primary-soft); color: var(--primary); font-weight: 600; margin-left: 6px;
  }
  .spinner {
    width: 16px; height: 16px; border: 2px solid rgba(255,255,255,0.35);
    border-top-color: #fff; border-radius: 50%; animation: spin 0.7s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .result-list { margin: 8px 0 0; padding-left: 18px; }
  .result-list li { margin: 2px 0; }
  .muted { color: var(--muted); font-size: 0.83rem; }
  .hidden { display: none !important; }
  .login-card { max-width: 400px; margin: 72px auto; }
  footer {
    margin-top: 28px; text-align: center; color: var(--muted); font-size: 0.82rem;
    display: flex; justify-content: center; gap: 16px; flex-wrap: wrap;
  }
  .doc-card { max-width: 780px; margin: 24px auto; }
  .doc-card h2 { margin-top: 22px; font-size: 1.05rem; }
  .doc-card p, .doc-card li { font-size: 0.93rem; }
"""


def render_portal_html(auth_required: bool = False, n8n_configured: bool = True) -> str:
    """Render the responsive Zero-Config Team Web Portal HTML."""
    config_json = json.dumps({
        "authRequired": bool(auth_required),
        "n8nConfigured": bool(n8n_configured),
    })

    return f"""<!DOCTYPE html>
<html lang="de">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>WorshipTools Publisher · Canva → WorshipTools &amp; YouTube</title>
  <style>{_BASE_STYLE}</style>
</head>
<body>
  <div class="wrap">
    <div id="login-view" class="card login-card hidden">
      <h2>Team-Zugang</h2>
      <p class="card-sub">Bitte gib den Team-Zugangscode ein, um Designs zu veröffentlichen.</p>
      <div class="field">
        <label for="passcode-input">Zugangscode</label>
        <input id="passcode-input" type="password" placeholder="Team-Code" autocomplete="current-password" />
      </div>
      <button id="login-btn" class="btn btn-primary">Anmelden</button>
      <div id="login-error" class="alert alert-err hidden"></div>
    </div>

    <div id="app-view" class="hidden">
      <header>
        <div class="brand">
          <h1>WorshipTools Publisher</h1>
          <p>Canva-Designs direkt nach WorshipTools Presenter &amp; YouTube veröffentlichen</p>
        </div>
        <div class="header-actions">
          <button id="refresh-btn" class="btn btn-sm" type="button">↻ Aktualisieren</button>
          <button id="logout-btn" class="btn btn-sm hidden" type="button">Abmelden</button>
        </div>
      </header>

      <div id="config-warning" class="alert alert-warn hidden">
        Hinweis: <code>N8N_WEBHOOK_BASE_URL</code> ist nicht konfiguriert. Canva-Ordner und Publishing benötigen die n8n-Webhook-URL.
      </div>

      <div class="grid">
        <section class="card">
          <h2>
            <span>1. Canva-Design wählen</span>
            <span id="design-count" class="muted"></span>
          </h2>
          <p class="card-sub">Aus deinen konfigurierten Canva-Ordnern</p>
          <div class="field">
            <input id="design-search" type="text" placeholder="Nach Titel oder Datum suchen (z. B. 13.12.2026)…" />
          </div>
          <div id="design-status" class="muted" style="margin-bottom:8px;"></div>
          <div id="design-list" class="design-list"></div>

          <details id="manual-details">
            <summary>Manuelle Canva-URL oder Design-ID verwenden</summary>
            <div class="field" style="margin-top:10px;">
              <label for="manual-design-input">Canva-Link oder Design-ID</label>
              <input id="manual-design-input" type="text" placeholder="https://www.canva.com/design/DAG.../edit oder DAG..." />
            </div>
            <div class="field">
              <label for="manual-title-input">Titel (für Dateinamen &amp; Auto-Zuordnung)</label>
              <input id="manual-title-input" type="text" placeholder="z. B. Freue dich Welt | Gottesdienst 13.12.2026" />
            </div>
          </details>
        </section>

        <section class="card">
          <h2>2. Ziel &amp; Einstellungen</h2>
          <div id="selected-summary" class="alert alert-ok hidden" style="margin-top:0; margin-bottom:14px;"></div>

          <div class="field">
            <label for="design-title">Export-Titel</label>
            <input id="design-title" type="text" placeholder="Wird automatisch aus dem Design übernommen" />
          </div>

          <div class="field">
            <label for="service-select">WorshipTools Gottesdienst</label>
            <select id="service-select">
              <option value="">Automatisch nach Datum / Titel zuordnen</option>
            </select>
            <div id="service-match-hint" class="muted" style="margin-top:4px;"></div>
          </div>

          <div class="field">
            <label for="stream-select">YouTube Livestream (optional)</label>
            <select id="stream-select">
              <option value="">Kein YouTube-Thumbnail setzen</option>
            </select>
            <div id="stream-match-hint" class="muted" style="margin-top:4px;"></div>
          </div>

          <label class="check-row">
            <input id="opt-cuelist" type="checkbox" checked />
            <span>In WorshipTools-Ablauf einfügen / aktualisieren (Werbung, Title, Predigt)</span>
          </label>
          <label class="check-row">
            <input id="opt-clear-bg" type="checkbox" checked />
            <span>Clear-Folie als Lied- &amp; Standard-Service-Hintergrund setzen</span>
          </label>
          <label class="check-row">
            <input id="opt-overwrite" type="checkbox" checked />
            <span>Bestehende Dateien mit gleichem Namen überschreiben</span>
          </label>
          <label class="check-row">
            <input id="opt-yt-thumb" type="checkbox" />
            <span>Seite 1 als YouTube-Thumbnail setzen</span>
          </label>

          <div class="inline-row" style="margin: 12px 0 16px;">
            <div>
              <label for="opt-adv-sec">Werbung Auto-Advance (Sek.)</label>
              <input id="opt-adv-sec" type="number" min="0" max="120" value="8" />
            </div>
            <div style="padding-top:22px;">
              <label class="check-row" style="margin:0;">
                <input id="opt-adv-loop" type="checkbox" checked />
                <span>Endlosschleife (Loop)</span>
              </label>
            </div>
          </div>

          <button id="publish-btn" class="btn btn-primary" type="button">
            Alles veröffentlichen
          </button>

          <div id="result-box" class="alert hidden"></div>
        </section>
      </div>
    </div>

    <footer>
      <a href="/canva/privacy">Datenschutz / Privacy</a>
      <a href="/canva/terms">Nutzungsbedingungen / Terms</a>
    </footer>
  </div>

  <script>
    const PORTAL_CONFIG = {config_json};
    const STORAGE_KEY = "worshiptools_portal_code";
    const state = {{
      code: localStorage.getItem(STORAGE_KEY) || "",
      designs: [],
      services: [],
      streams: [],
      selectedDesign: null,
      publishing: false,
    }};

    const el = (id) => document.getElementById(id);

    function authHeaders(extra) {{
      const h = Object.assign({{}}, extra || {{}});
      if (state.code) h["X-Portal-Code"] = state.code;
      return h;
    }}

    function extractDesignId(raw) {{
      const s = (raw || "").trim();
      if (!s) return "";
      const m = s.match(/canva\\.com\\/design\\/([A-Za-z0-9_-]+)/i);
      if (m) return m[1];
      if (/^[A-Za-z0-9_-]{{6,}}$/.test(s)) return s;
      return s;
    }}

    function extractDateDE(text) {{
      const m = (text || "").match(/\\b(\\d{{2}})\\.(\\d{{2}})\\.(\\d{{4}})\\b/);
      if (m) return `${{m[1]}}.${{m[2]}}.${{m[3]}}`;
      const iso = (text || "").match(/\\b(\\d{{4}})-(\\d{{2}})-(\\d{{2}})\\b/);
      if (iso) return `${{iso[3]}}.${{iso[2]}}.${{iso[1]}}`;
      return "";
    }}

    function showLogin(msg) {{
      el("app-view").classList.add("hidden");
      el("login-view").classList.remove("hidden");
      if (msg) {{
        el("login-error").textContent = msg;
        el("login-error").classList.remove("hidden");
      }} else {{
        el("login-error").classList.add("hidden");
      }}
    }}

    function showApp() {{
      el("login-view").classList.add("hidden");
      el("app-view").classList.remove("hidden");
      if (PORTAL_CONFIG.authRequired) el("logout-btn").classList.remove("hidden");
      if (!PORTAL_CONFIG.n8nConfigured) el("config-warning").classList.remove("hidden");
    }}

    function escapeHtml(str) {{
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }}

    function autoMatchTargets(title) {{
      const dateDE = extractDateDE(title);
      const tLow = (title || "").toLowerCase();

      // Match WorshipTools service
      let matchedSvc = null;
      for (const s of state.services) {{
        if (dateDE && s.date_de === dateDE) {{ matchedSvc = s; break; }}
      }}
      if (!matchedSvc && tLow) {{
        for (const s of state.services) {{
          if (s.name && s.name.length >= 4 && tLow.includes(s.name.toLowerCase())) {{
            matchedSvc = s; break;
          }}
        }}
      }}
      if (matchedSvc) {{
        el("service-select").value = matchedSvc.id;
        el("service-match-hint").textContent = "Automatisch zugeordnet: " + matchedSvc.label;
      }} else {{
        el("service-match-hint").textContent = "";
      }}

      // Match YouTube stream
      let matchedStream = null;
      for (const st of state.streams) {{
        const stDate = extractDateDE(st.title || "");
        if (dateDE && stDate === dateDE) {{ matchedStream = st; break; }}
      }}
      if (!matchedStream && tLow) {{
        for (const st of state.streams) {{
          const stLow = (st.title || "").toLowerCase();
          if (stLow && (stLow.includes(tLow.slice(0, 12)) || tLow.includes(stLow.slice(0, 12)))) {{
            matchedStream = st; break;
          }}
        }}
      }}
      if (matchedStream) {{
        el("stream-select").value = matchedStream.id;
        el("opt-yt-thumb").checked = true;
        el("stream-match-hint").textContent = "Automatisch zugeordnet: " + matchedStream.title;
      }} else {{
        el("stream-select").value = "";
        el("opt-yt-thumb").checked = false;
        el("stream-match-hint").textContent = "";
      }}
    }}

    function selectDesign(d) {{
      state.selectedDesign = d;
      if (d) {{
        el("design-title").value = d.title || "";
        el("selected-summary").innerHTML = `Ausgewählt: <strong>${{escapeHtml(d.title || d.id)}}</strong>` +
          (d.folder ? `<span class="badge">${{escapeHtml(d.folder)}}</span>` : "");
        el("selected-summary").classList.remove("hidden");
        autoMatchTargets(d.title || "");
      }} else {{
        el("selected-summary").classList.add("hidden");
      }}
      renderDesigns();
    }}

    function renderDesigns() {{
      const query = (el("design-search").value || "").trim().toLowerCase();
      const filtered = state.designs.filter(d => {{
        if (!query) return true;
        return (d.title || "").toLowerCase().includes(query) || (d.folder || "").toLowerCase().includes(query);
      }});
      el("design-count").textContent = state.designs.length ? `${{filtered.length}} / ${{state.designs.length}}` : "";
      const list = el("design-list");
      if (!filtered.length) {{
        list.innerHTML = "";
        return;
      }}
      list.innerHTML = filtered.map(d => {{
        const selected = state.selectedDesign && state.selectedDesign.id === d.id ? "selected" : "";
        const thumb = d.thumbnailUrl
          ? `<img class="design-thumb" src="${{escapeHtml(d.thumbnailUrl)}}" alt="" loading="lazy" />`
          : `<div class="design-thumb-placeholder">Keine Vorschau</div>`;
        return `<button type="button" class="design-item ${{selected}}" data-id="${{escapeHtml(d.id)}}">
          ${{thumb}}
          <div class="design-meta">
            <div class="design-title">${{escapeHtml(d.title || d.id)}}</div>
            <div class="design-folder">${{escapeHtml(d.folder || "")}}</div>
          </div>
        </button>`;
      }}).join("");

      list.querySelectorAll(".design-item").forEach(btn => {{
        btn.addEventListener("click", () => {{
          const id = btn.getAttribute("data-id");
          const found = state.designs.find(x => x.id === id);
          if (found) {{
            el("manual-design-input").value = "";
            selectDesign(found);
          }}
        }});
      }});
    }}

    function renderServices() {{
      const sel = el("service-select");
      const current = sel.value;
      sel.innerHTML = `<option value="">Automatisch nach Datum / Titel zuordnen</option>` +
        state.services.map(s => `<option value="${{escapeHtml(s.id)}}">${{escapeHtml(s.label)}}</option>`).join("");
      if (current) sel.value = current;
    }}

    function renderStreams() {{
      const sel = el("stream-select");
      const current = sel.value;
      sel.innerHTML = `<option value="">Kein YouTube-Thumbnail setzen</option>` +
        state.streams.map(st => `<option value="${{escapeHtml(st.id)}}">${{escapeHtml(st.title)}}</option>`).join("");
      if (current) sel.value = current;
    }}

    async function loadAllData() {{
      el("design-status").textContent = "Lade Designs, Gottesdienste & Streams…";
      const results = await Promise.allSettled([
        fetch("/api/portal/services", {{ headers: authHeaders() }}),
        fetch("/api/portal/designs", {{ headers: authHeaders() }}),
        fetch("/api/portal/streams", {{ headers: authHeaders() }}),
      ]);

      for (const r of results) {{
        if (r.status === "fulfilled" && r.value.status === 401) {{
          showLogin("Zugangscode ungültig oder erforderlich.");
          return;
        }}
      }}
      showApp();

      const warnings = [];

      if (results[0].status === "fulfilled" && results[0].value.ok) {{
        const data = await results[0].value.json();
        state.services = Array.isArray(data.services) ? data.services : [];
        renderServices();
      }} else {{
        warnings.push("WorshipTools-Gottesdienste konnten nicht geladen werden.");
      }}

      if (results[1].status === "fulfilled" && results[1].value.ok) {{
        const data = await results[1].value.json();
        state.designs = Array.isArray(data.designs) ? data.designs : [];
        renderDesigns();
      }} else {{
        let detail = "";
        if (results[1].status === "fulfilled") {{
          const errData = await results[1].value.json().catch(() => ({{}}));
          if (errData && errData.error) detail = ` (${{errData.error}})`;
        }}
        warnings.push("Canva-Ordner konnten nicht geladen werden" + detail + " (manuelle URL unten nutzbar).");
        el("manual-details").open = true;
      }}

      if (results[2].status === "fulfilled" && results[2].value.ok) {{
        const data = await results[2].value.json();
        state.streams = Array.isArray(data.streams) ? data.streams : [];
        renderStreams();
      }} else {{
        let detail = "";
        if (results[2].status === "fulfilled") {{
          const errData = await results[2].value.json().catch(() => ({{}}));
          if (errData && errData.error) detail = ` (${{errData.error}})`;
        }}
        warnings.push("YouTube-Streams konnten nicht geladen werden" + detail + ".");
      }}

      el("design-status").textContent = warnings.join(" ");
      if (state.selectedDesign) autoMatchTargets(el("design-title").value || state.selectedDesign.title);
    }}

    function showResult(kind, html) {{
      const box = el("result-box");
      box.className = "alert alert-" + kind;
      box.innerHTML = html;
      box.classList.remove("hidden");
    }}

    async function handlePublish() {{
      if (state.publishing) return;
      const manualId = extractDesignId(el("manual-design-input").value);
      const designId = manualId || (state.selectedDesign ? state.selectedDesign.id : "");
      if (!designId) {{
        showResult("warn", "Bitte wähle zuerst ein Canva-Design aus oder gib eine Canva-URL / Design-ID ein.");
        return;
      }}

      const title = (el("design-title").value || el("manual-title-input").value || "").trim() || "Design";
      const serviceId = el("service-select").value || "";
      const videoId = el("stream-select").value || "";
      const publishThumbnail = el("opt-yt-thumb").checked && Boolean(videoId);
      const advSeconds = Math.max(0, Math.min(120, parseInt(el("opt-adv-sec").value, 10) || 0));

      state.publishing = true;
      const btn = el("publish-btn");
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> Wird exportiert &amp; veröffentlicht…`;
      el("result-box").classList.add("hidden");

      try {{
        const resp = await fetch("/api/portal/publish", {{
          method: "POST",
          headers: authHeaders({{ "Content-Type": "application/json" }}),
          body: JSON.stringify({{
            designId,
            title,
            service_id: serviceId || null,
            overwrite: el("opt-overwrite").checked,
            apply_to_cuelist: el("opt-cuelist").checked,
            auto_advance_seconds: advSeconds,
            auto_advance_loop: el("opt-adv-loop").checked,
            set_song_background: el("opt-clear-bg").checked,
            publishThumbnail,
            videoId: videoId || null,
            thumbnailPage: 1,
          }}),
        }});

        if (resp.status === 401) {{
          showLogin("Sitzung abgelaufen. Bitte erneut anmelden.");
          return;
        }}
        const data = await resp.json().catch(() => ({{}}));
        if (!resp.ok || data.ok === false || data.success === false) {{
          showResult("err", `<strong>Fehler beim Veröffentlichen:</strong> ${{escapeHtml(data.error || data.message || ("HTTP " + resp.status))}}`);
          return;
        }}

        const uploaded = Array.isArray(data.uploaded) ? data.uploaded : [];
        const lines = [];
        if (uploaded.length) {{
          lines.push(`<li><strong>${{uploaded.length}} Datei(en)</strong> hochgeladen: ` +
            uploaded.map(u => escapeHtml(u.name) + (u.overwritten ? ' <span class="badge">überschrieben</span>' : '')).join(", ") + `</li>`);
        }}
        if (data.cuelist && data.cuelist.service_id) {{
          const c = data.cuelist;
          const parts = [];
          if (c.werbung_updated || c.werbung_inserted) {{
            const adv = c.auto_advance_seconds > 0
              ? ` (${{c.auto_advance_seconds}} s${{c.auto_advance_loop ? " · Loop" : ""}})`
              : "";
            parts.push(`Werbung: ${{c.werbung_updated || 0}} akt. / ${{c.werbung_inserted || 0}} neu${{adv}}`);
          }}
          if (c.title_updated || c.title_inserted) parts.push(`Title: ${{c.title_updated || 0}} akt. / ${{c.title_inserted || 0}} neu`);
          if (c.predigt_updated || c.predigt_inserted) parts.push(`Predigt: ${{c.predigt_updated || 0}} akt. / ${{c.predigt_inserted || 0}} neu`);
          if (c.songs_background_updated) parts.push(`Lied-Hintergründe: ${{c.songs_background_updated}}`);
          lines.push(`<li><strong>Ablauf aktualisiert</strong> (${{escapeHtml(c.service_name || c.service_id)}}): ${{escapeHtml(parts.join(" · ") || "keine Änderungen")}}</li>`);
        }} else if (data.cuelist && data.cuelist.matched === false) {{
          lines.push(`<li>Kein passender Gottesdienst gefunden – Dateien liegen in der Mediathek.</li>`);
        }}
        if (data.cuelist_error) {{
          lines.push(`<li>Hinweis Ablauf: ${{escapeHtml(data.cuelist_error)}}</li>`);
        }}
        if (data.default_background && data.default_background.updated) {{
          lines.push(`<li><strong>Standard-Service-Hintergrund gesetzt</strong> (${{escapeHtml(data.default_background.name || data.default_background.media_id)}})</li>`);
        }}
        if (data.default_background_error) {{
          lines.push(`<li>Hinweis Standard-Hintergrund: ${{escapeHtml(data.default_background_error)}}</li>`);
        }}
        if (data.thumbnail_ok === true) {{
          lines.push(`<li><strong>YouTube-Thumbnail</strong> erfolgreich gesetzt.</li>`);
        }} else if (data.thumbnail_ok === false) {{
          lines.push(`<li>YouTube-Thumbnail Fehler: ${{escapeHtml(data.thumbnail_error || "unbekannt")}}</li>`);
        }}

        const hasPartialError = Boolean(data.cuelist_error || data.default_background_error || data.thumbnail_ok === false);
        showResult(
          hasPartialError ? "warn" : "ok",
          `<strong>${{hasPartialError ? "Teilweise veröffentlicht" : "Erfolgreich veröffentlicht!"}}</strong>` +
          (lines.length ? `<ul class="result-list">${{lines.join("")}}</ul>` : "")
        );
      }} catch (err) {{
        showResult("err", `<strong>Verbindungsfehler:</strong> ${{escapeHtml(err.message || err)}}`);
      }} finally {{
        state.publishing = false;
        btn.disabled = false;
        btn.textContent = "Alles veröffentlichen";
      }}
    }}

    el("design-search").addEventListener("input", renderDesigns);
    el("manual-design-input").addEventListener("input", (e) => {{
      if (e.target.value.trim()) {{
        state.selectedDesign = null;
        el("selected-summary").classList.add("hidden");
        renderDesigns();
      }}
    }});
    el("manual-title-input").addEventListener("input", (e) => {{
      el("design-title").value = e.target.value;
      autoMatchTargets(e.target.value);
    }});
    el("stream-select").addEventListener("change", (e) => {{
      el("opt-yt-thumb").checked = Boolean(e.target.value);
    }});
    el("refresh-btn").addEventListener("click", loadAllData);
    el("publish-btn").addEventListener("click", handlePublish);
    el("logout-btn").addEventListener("click", () => {{
      state.code = "";
      localStorage.removeItem(STORAGE_KEY);
      showLogin("");
    }});
    el("login-btn").addEventListener("click", async () => {{
      state.code = el("passcode-input").value.trim();
      localStorage.setItem(STORAGE_KEY, state.code);
      await loadAllData();
    }});
    el("passcode-input").addEventListener("keydown", (e) => {{
      if (e.key === "Enter") el("login-btn").click();
    }});

    (async () => {{
      if (PORTAL_CONFIG.authRequired && !state.code) {{
        showLogin("");
      }} else {{
        showApp();
        await loadAllData();
      }}
    }})();
  </script>
</body>
</html>
"""


def render_privacy_html() -> str:
    """Render bilingual DE/EN Privacy Policy for Canva App Marketplace submission."""
    return f"""<!DOCTYPE html>
<html lang="de">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Datenschutzerklärung / Privacy Policy · WorshipTools Publisher</title>
  <style>{_BASE_STYLE}</style>
</head>
<body>
  <div class="wrap">
    <div class="card doc-card">
      <h1 style="margin-top:0;">Datenschutzerklärung / Privacy Policy</h1>
      <p class="muted">WorshipTools Publisher (Canva App &amp; Team Web Portal) · Stand: Dezember 2026</p>

      <h2>1. Deutsch — Welche Daten verarbeitet werden</h2>
      <p>Diese Anwendung verbindet Canva mit WorshipTools Presenter und YouTube für autorisierte Gemeindeteams. Verarbeitet werden ausschließlich Daten, die für die angeforderte Veröffentlichung erforderlich sind:</p>
      <ul>
        <li><strong>Canva-Benutzer- &amp; Team-IDs</strong> (<code>userId</code>, <code>brandId</code>) aus dem signierten Canva-JWT ausschließlich zur Autorisierungsprüfung.</li>
        <li><strong>Design-Metadaten &amp; Exporte</strong> (Design-ID, Titel, PNG-/PDF-/JPG-Exporte) zur Übertragung in die eigene WorshipTools-Mediathek sowie optional als YouTube-Livestream-Thumbnail.</li>
        <li><strong>Konfigurationsdaten im Browser</strong> (Backend-URL, Auto-Advance-Einstellungen) werden lokal im <code>localStorage</code> gespeichert.</li>
      </ul>
      <p>Es findet kein Verkauf, kein Tracking und keine Weitergabe personenbezogener Daten an unbeteiligte Dritte statt. Exporte werden direkt an die konfigurierten Dienste (WorshipTools / YouTube) weitergeleitet und nicht dauerhaft auf fremden Werbe- oder Analyseservern gespeichert.</p>
      <p><strong>Löschung &amp; Kontakt:</strong> Wende dich an den Administrator deines Gemeindeteams, um eine gespeicherte <code>brandId</code>-Freigabe oder Zugangsdaten zu widerrufen.</p>

      <h2>2. English — Data We Process</h2>
      <p>This app connects Canva with WorshipTools Presenter and YouTube for authorized church media teams. It processes only the data required to complete user-initiated publishing actions:</p>
      <ul>
        <li><strong>Canva identifiers</strong> (<code>userId</code>, <code>brandId</code>) from Canva's signed JWT solely to verify authorization for the team backend.</li>
        <li><strong>Design metadata &amp; exports</strong> (design ID, title, PNG/PDF/JPG exports) to upload slides/graphics to WorshipTools Presenter and optionally set a YouTube live broadcast thumbnail.</li>
        <li><strong>Local preferences</strong> (backend URL, auto-advance seconds, toggles) stored in the user's browser <code>localStorage</code>.</li>
      </ul>
      <p>We do not sell, rent, or share user data with third-party advertisers or analytics networks. Exported assets are transmitted strictly to the configured WorshipTools and YouTube accounts.</p>
      <p><strong>Revocation &amp; Deletion:</strong> Contact your team administrator to remove an authorized <code>brandId</code>, revoke OAuth connections in Canva/Google, or request deletion of uploaded files in WorshipTools.</p>

      <p style="margin-top:24px;"><a href="/canva">← Zurück zum Portal</a> · <a href="/canva/terms">Nutzungsbedingungen / Terms</a></p>
    </div>
  </div>
</body>
</html>
"""


def render_terms_html() -> str:
    """Render bilingual DE/EN Terms of Use for Canva App Marketplace submission."""
    return f"""<!DOCTYPE html>
<html lang="de">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Nutzungsbedingungen / Terms of Use · WorshipTools Publisher</title>
  <style>{_BASE_STYLE}</style>
</head>
<body>
  <div class="wrap">
    <div class="card doc-card">
      <h1 style="margin-top:0;">Nutzungsbedingungen / Terms of Use</h1>
      <p class="muted">WorshipTools Publisher (Canva App &amp; Team Web Portal) · Stand: Dezember 2026</p>

      <h2>1. Deutsch</h2>
      <ul>
        <li>Die App darf ausschließlich von autorisierten Teams für eigene Inhalte genutzt werden, für die entsprechende Rechte an Canva-Design, WorshipTools-Account und YouTube-Kanal vorliegen.</li>
        <li>Die Nutzung setzt eine einmalige Verbindung eines Backends (z. B. selbst gehostete n8n-Instanz + WorshipTools-API-Gateway) voraus.</li>
        <li>Die Software wird „wie besehen“ (as is) unter der MIT-Lizenz ohne Gewährleistung bereitgestellt. Prüfe veröffentlichte Folien und Thumbnails vor Live-Gottesdiensten.</li>
        <li>Bei Missbrauch oder Überschreitung von API-Limits externer Anbieter (Canva, Google/YouTube, WorshipTools) kann der Zugang vorübergehend eingeschränkt werden.</li>
      </ul>

      <h2>2. English</h2>
      <ul>
        <li>Use this app only with designs, WorshipTools accounts, and YouTube channels you are authorized to manage.</li>
        <li>Publishing requires a team backend configured by an administrator (self-hosted n8n webhooks and WorshipTools API gateway).</li>
        <li>This software is provided &ldquo;as is&rdquo; without warranty of any kind. Always verify uploaded slides and thumbnails before going live.</li>
        <li>Access may be limited or revoked if API quotas or platform policies (Canva, Google/YouTube, WorshipTools) are violated.</li>
      </ul>

      <p style="margin-top:24px;"><a href="/canva">← Zurück zum Portal</a> · <a href="/canva/privacy">Datenschutz / Privacy</a></p>
    </div>
  </div>
</body>
</html>
"""
