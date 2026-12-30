/* XiaoDesk Desktop — Zero-dependency vanilla JS frontend (instant load, no CDN) */
(() => {
  const TOKEN = document.querySelector('meta[name="xiaodesk-token"]')?.content || "";
  const state = {
    view: "dashboard",
    overview: null,
    workflows: [],
    currentWf: null,
    selectedNodeId: null,
    connectFromId: null,
    fileCat: "all",
    metricsHist: [],
    waPollTimer: null,
    waCountdownTimer: null,
    waExpiresAt: 0,
    waStateStatus: "disconnected",
    wfPollTimer: null,
    activeRunId: "",
    selectedEdgeId: "",
    mcpBridgeRunning: false,
    mcpStatusKey: null,
    mcpConfigured: null,
    folderPresets: [],
    egoProfiles: [],
    egoLastUsed: null,
    chromeProfiles: [],
    egoSpaces: [],
    accountsRegistry: [],
    _egoSpacesOk: null,
    _draggingNode: false,
    invalidNodeIds: {},
    updateInfo: null,
    lastEscAt: 0,
    lastLogsText: "",
    lastTraceText: "",
    logPaused: false,
    chatLogCat: "all",
    chatLogPaused: false,
    lastChatLogText: "",
    nodeStepStatus: {},
    _lastStepSig: "",
    previewLive: true,
    _previewBusy: false,
    egoSyncTimer: null,
    lastLogDetailText: "",
    _pollBusy: false,
    recRevealToken: false,
    recConfig: null,
    recItems: [],
    pcRecorder: null,
    pcRecChunks: [],
    pcRecStartedAt: 0,
  };

  const MCP_LABELS = {
    connected: "Terhubung",
    connecting: "Menghubungkan...",
    reconnecting: "Sambung Ulang...",
    conflict: "Bentrok Sesi",
    error: "Error Koneksi",
    disconnected: "Tidak Terkoneksi",
  };

  const WA_LABELS = {
    disconnected: "Terputus",
    connecting: "Menghubungkan...",
    qr: "Scan QR Code",
    pairing: "Masukkan Kode",
    connected: "Terhubung",
    expired: "Kedaluwarsa",
    unavailable: "Tidak Tersedia",
    error: "Error",
  };

  const VIEW_META = {
    dashboard: ["Dashboard", "Ringkasan lokal, pratinjau Ego Lite, & kontrol cepat"],
    automation: ["Automation", "Susun node alur kerja (Browser, Folder, Prompt, Slash Skill, WhatsApp)"],
    ego: ["Ego Lite & Spaces", "Kelola space & tab tanpa mengganggu pekerjaan pengguna"],
    files: ["File & Output", "Pencarian instan SQLite FTS5 untuk semua file buatan"],
    whatsapp: ["WhatsApp (Output-Only)", "Pair 1 nomor via QR Code atau Pairing Code 8 digit"],
    memory: ["Memori & Log", "Trace-by-ID, log aktivitas real-time, & vault Obsidian"],
    chatlog: ["Log Percakapan", "Transkrip real-time XiaoZhi AI (MCP) ↔ XiaoDesk & proses di balik layar"],
    storage: ["Penyimpanan & Performa", "Grafik RAM, CPU, sisa disk, & pembersihan aman"],
    settings: ["Pengaturan & Keamanan", "Enkripsi DPAPI, whitelist folder, BYOK API, & auto-start"],
    docs: ["Dokumentasi & Cek Koneksi", "Panduan setup xiaozhi.me, cara atur node, contoh perintah, & cek browser/MCP"],
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtBytes = (b) => {
    const n = Number(b || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(2)} MB`;
    return `${(n / 1024 ** 3).toFixed(2)} GB`;
  };

  function toast(msg, kindOrIsErr = false, opts = {}) {
    const stack = $("toast-stack");
    if (!stack) return { update() {}, close() {} };
    const resolveKind = (k) => (k === true ? "err" : k === false ? "ok" : (k || "info"));
    const TITLES = { ok: "Berhasil", err: "Terjadi Kesalahan", warn: "Perhatian", loading: "Memproses...", info: "XiaoDesk" };
    const ICONS = {
      ok: `<svg viewBox="0 0 24 24"><path d="M20 6 9 17l-5-5"/></svg>`,
      err: `<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M15 9l-6 6M9 9l6 6"/></svg>`,
      warn: `<svg viewBox="0 0 24 24"><path d="M12 9v4M12 17h.01"/><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/></svg>`,
      info: `<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/></svg>`,
      loading: `<span class="xd-spinner"></span>`,
    };
    let kind = resolveKind(kindOrIsErr);
    let dur = opts.duration ?? (kind === "loading" ? 0 : kind === "err" ? 4800 : 3400);
    const card = document.createElement("div");
    card.className = `xd-toast ${kind}`;
    card.style.setProperty("--toast-ms", `${dur}ms`);
    let timer = null;

    const render = (text, nextKind, titleOverride) => {
      kind = resolveKind(nextKind);
      card.className = `xd-toast ${kind}`;
      const title = titleOverride || TITLES[kind] || "XiaoDesk";
      card.innerHTML =
        `<div class="xd-toast-ico">${ICONS[kind] || ICONS.info}</div>` +
        `<div class="xd-toast-body"><div class="xd-toast-title">${esc(title)}</div><div class="xd-toast-msg">${esc(text)}</div></div>` +
        `<div class="xd-toast-progress"></div>`;
    };
    const close = () => {
      clearTimeout(timer);
      if (!card.parentNode || card.classList.contains("leaving")) return;
      card.classList.add("leaving");
      setTimeout(() => card.remove(), 210);
    };
    const schedule = (ms) => {
      clearTimeout(timer);
      dur = ms;
      card.style.setProperty("--toast-ms", `${ms}ms`);
      if (ms > 0) timer = setTimeout(close, ms);
    };

    render(msg, kind, opts.title);
    card.onclick = close;
    // Keep stack tidy (max 4 visible notifications)
    while (stack.children.length >= 4) stack.firstElementChild?.remove();
    stack.appendChild(card);
    schedule(dur);
    return {
      update(nextMsg, nextKind = "ok", nextOpts = {}) {
        render(nextMsg, nextKind, nextOpts.title);
        schedule(nextOpts.duration ?? (resolveKind(nextKind) === "loading" ? 0 : 3400));
      },
      close,
    };
  }

  function safe(fn) {
    return (...args) => Promise.resolve().then(() => fn(...args)).catch((e) => toast(e?.message || String(e), true));
  }

  async function copyText(text, okMsg = "Disalin ke clipboard.") {
    const val = String(text || "");
    if (!val) return toast("Tidak ada teks untuk disalin.", true);
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(val);
        toast(okMsg);
        return;
      }
    } catch (_) {}
    const ta = document.createElement("textarea");
    ta.value = val;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast(okMsg);
  }

  async function triggerEmergencyStop() {
    const r = await api("/api/emergency-stop", { method: "POST", body: {} });
    clearInterval(state.wfPollTimer);
    state.activeRunId = "";
    $("btn-wf-cancel")?.classList.add("hidden");
    toast(r.message || "Stop darurat diaktifkan.", false);
  }

  async function jumpToTrace(tid) {
    const clean = String(tid || "").trim();
    if (!clean || clean === "req_—") return;
    switchView("memory");
    $("trace-id-input").value = clean;
    const res = await api(`/api/trace?id=${encodeURIComponent(clean)}`);
    const box = $("trace-result");
    box.classList.remove("hidden");
    if (res.found) {
      const text = JSON.stringify({ trace_id: clean, requests: res.requests, runs: res.runs, steps: res.steps, tool_logs: res.tool_logs, files: res.files, wa_deliveries: res.wa_deliveries }, null, 2);
      state.lastTraceText = text;
      box.innerHTML = `<pre class="code-box">${esc(text)}</pre>`;
    } else {
      state.lastTraceText = "";
      box.innerHTML = `<div class="muted">ID <code>${esc(clean)}</code> tidak ditemukan di database lokal.</div>`;
    }
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ "X-XiaoDesk-Token": TOKEN }, opts.headers || {});
    if (opts.body && typeof opts.body === "object") {
      headers["Content-Type"] = "application/json";
      opts = Object.assign({}, opts, { body: JSON.stringify(opts.body) });
    }
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    const rid = res.headers.get("X-Request-Id");
    if (rid) $("last-req-badge").textContent = rid;
    const data = await res.json().catch(() => ({ status: "error", message: `HTTP ${res.status}` }));
    if (!res.ok && res.status >= 400 && data.status !== "confirmation_required") {
      throw new Error(data.message || `HTTP ${res.status}`);
    }
    return data;
  }

  function switchSettingsTab(tab) {
    const target = tab || state.settingsTab || "mcp";
    state.settingsTab = target;
    document.querySelectorAll("#settings-subnav .settings-nav-item").forEach((btn) => {
      const isAct = btn.dataset.setTab === target;
      btn.classList.toggle("active", isAct);
      if (isAct) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });
    document.querySelectorAll("#view-settings .settings-pane").forEach((pane) => {
      pane.classList.toggle("active", pane.id === `set-pane-${target}`);
    });
    clearInterval(state.waPollTimer);
    clearInterval(state.waCountdownTimer);
    if (target === "whatsapp") {
      loadWhatsApp().catch((e) => toast(e.message || String(e), true));
      state.waPollTimer = setInterval(() => {
        if (state.view === "settings" && state.settingsTab === "whatsapp") loadWhatsApp().catch(() => {});
      }, 1500);
      state.waCountdownTimer = setInterval(renderWaCountdown, 1000);
    } else if (target === "google" || target === "spaces") {
      loadEgoSpaces().catch((e) => toast(e.message || String(e), true));
    } else if (target === "recordings") {
      if (typeof window.xiaodeskLoadRecConfig === "function") {
        window.xiaodeskLoadRecConfig().catch?.(() => {});
      }
    } else {
      loadSettings().catch((e) => toast(e.message || String(e), true));
    }
  }

  function switchView(view, subTab = null) {
    if (view === "ego") {
      view = "settings";
      subTab = subTab || "google";
    } else if (view === "whatsapp") {
      view = "settings";
      subTab = subTab || "whatsapp";
    } else if (view === "chatlog") {
      view = "memory";
      subTab = "chatlog";
    }
    state.view = view;
    document.querySelectorAll("#sidebar-nav .nav-item").forEach((btn) => {
      const isActive = btn.dataset.view === view;
      btn.classList.toggle("active", isActive);
      if (isActive) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });
    document.querySelectorAll(".view").forEach((sec) => sec.classList.toggle("active", sec.id === `view-${view}`));
    const meta = VIEW_META[view] || [view, ""];
    $("page-title").textContent = meta[0];
    $("page-subtitle").textContent = meta[1];
    clearInterval(state.waPollTimer);
    clearInterval(state.waCountdownTimer);
    if (view === "settings") {
      switchSettingsTab(subTab || state.settingsTab || "mcp");
      return;
    }
    if (view === "memory" && subTab === "chatlog") {
      const tabBtn = document.querySelector('[data-mem-tab="chatlog"]');
      if (tabBtn) tabBtn.click();
      return;
    }
    loadViewData(view);
  }
  window.xiaodeskSwitchView = switchView;
  window.xiaodeskSwitchSettingsTab = switchSettingsTab;

  async function loadViewData(view) {
    try {
      if (view === "dashboard") return await loadDashboard();
      if (view === "automation") return await loadAutomation();
      if (view === "files") return await loadFiles();
      if (view === "memory") return await loadMemoryLogs();
      if (view === "chatlog") return await loadChatLogs(true);
      if (view === "storage") return await loadStorage();
      if (view === "settings") return await loadSettings();
      if (view === "docs") return await loadDocs();
    } catch (err) {
      toast(err.message || String(err), true);
    }
  }

  // --- 1. DASHBOARD ---
  async function loadDashboard() {
    const [ov, filesRes, logsRes] = await Promise.all([
      api("/api/overview"),
      api("/api/files"),
      api("/api/logs"),
    ]);
    state.overview = ov;
    if (ov.app_version) {
      $("app-version-label").textContent = `Desktop Studio • v${ov.app_version}`;
      if ($("set-version-text")) $("set-version-text").textContent = `v${ov.app_version}`;
    }
    renderMcpBridgeCard(ov.mcp_bridge, ov.mcp_configured, ov.total_tools);
    $("kpi-ego").textContent = ov.ego_cli_found ? "Terpasang" : "Belum Ada";
    const waSt = ov.wa?.status || "disconnected";
    state.waStateStatus = waSt;
    $("kpi-wa").textContent = WA_LABELS[waSt] || waSt;
    $("kpi-wa-phone").textContent = ov.wa?.phone ? `Nomor: ${ov.wa.phone}` : "1 nomor • send-only";
    updateWaDot(waSt);
    if ($("sf-worker")) $("sf-worker").textContent = ov.worker?.mode === "background_worker" ? `Aktif • ${ov.worker.pid}` : "Lokal";
    $("kpi-files").textContent = `${ov.db_counts.files} file`;
    $("kpi-wf").textContent = `${ov.db_counts.workflows} workflow • ${ov.db_counts.runs} run`;
    updateSidebarRuntime(ov.runtime);

    const files = (filesRes.files || []).slice(0, 5);
    $("dash-recent-files").innerHTML = files.length
      ? files.map((f) => `<div class="mini-item"><div style="min-width:0;"><div class="name">${esc(f.name)}</div><div class="sub">${esc(f.category)} • ${fmtBytes(f.size_bytes)} • ${esc(f.file_id)}</div></div><button class="btn btn-xs btn-soft" data-open-file="${esc(f.file_id)}">Buka</button></div>`).join("")
      : `<div class="muted" style="font-size:12px;">Belum ada file di Output.</div>`;
    $("dash-recent-files").querySelectorAll("[data-open-file]").forEach((b) => {
      b.onclick = safe(() => api("/api/files/open", { method: "POST", body: { file_id: b.dataset.openFile } }));
    });

    const logs = (logsRes.tool_logs || []).slice(0, 5);
    $("dash-recent-logs").innerHTML = logs.length
      ? logs.map((l) => `<div class="mini-item"><div style="min-width:0;"><div class="name">${esc(l.tool_name)} <span class="${l.status === "ok" ? "status-ok" : "status-err"}">${esc(l.status)}</span></div><div class="sub"><span class="trace-link" data-dash-trace="${esc(l.req_id || l.log_id)}">${esc(l.req_id || (l.run_id === "cli_xiaozhi" ? "CLI/Suara" : l.log_id))}</span> • ${l.duration_ms}ms</div></div></div>`).join("")
      : `<div class="muted" style="font-size:12px;">Belum ada log tool.</div>`;
    $("dash-recent-logs").querySelectorAll("[data-dash-trace]").forEach((el) => {
      el.onclick = safe(() => jumpToTrace(el.dataset.dashTrace));
    });

    if (ov.ego_cli_found) {
      api("/api/ego/spaces").then((sp) => {
        const sel = $("preview-space-select");
        const cur = sel.value || "auto";
        const spaces = sp.spaces || [];
        let opts = `<option value="auto">Otomatis (Space aktif AI)</option>`;
        opts += spaces.map((s) => `<option value="${esc(s.name || String(s.id))}">${esc(s.display_label || s.name || s.id)}${s.is_active ? " ● sedang dikerjakan" : ""}</option>`).join("");
        sel.innerHTML = opts;
        sel.value = [...sel.options].some((o) => o.value === cur) ? cur : "auto";
      }).catch(() => {});
    }
  }

  function renderMcpBridgeCard(br, configured, totalTools, opts = {}) {
    const notify = opts.notify !== false;
    const isCfg = Boolean(configured);
    const st = br?.state || "disconnected";
    const key = !isCfg ? "unconfigured" : st;
    const prevKey = state.mcpStatusKey;
    state.mcpStatusKey = key;
    state.mcpConfigured = isCfg;
    state.mcpBridgeRunning = !!br?.running;

    const kpi = $("kpi-mcp");
    if (kpi) kpi.textContent = isCfg ? (MCP_LABELS[st] || st) : "Terhapus / Kosong";
    const toolsEl = $("kpi-tools");
    if (toolsEl) toolsEl.textContent = `${totalTools ?? br?.tools_count ?? 0} MCP tools`;
    const btn = $("btn-mcp-toggle");
    if (btn) {
      btn.textContent = state.mcpBridgeRunning ? "Putuskan" : "Aktifkan";
      btn.className = "btn btn-xs " + (state.mcpBridgeRunning ? "btn-danger" : "btn-primary");
      btn.disabled = !isCfg;
    }
    const note = $("kpi-mcp-note");
    if (note) {
      note.textContent = !isCfg
        ? "Isi URL di Pengaturan"
        : st === "conflict"
        ? "Tutup terminal CLI"
        : st === "connected"
        ? "Aktif & siap dipakai"
        : st === "error"
        ? "Cek token / URL"
        : st === "connecting" || st === "reconnecting"
        ? "Menyambung..."
        : "Klik Aktifkan";
      note.title = br?.message || "";
    }

    // Persistent topbar pill visible on ALL 8 menus
    const pill = $("mcp-top-pill");
    if (pill) {
      const pillText = !isCfg
        ? "MCP: Terhapus / Kosong"
        : st === "connected"
        ? "MCP: Terhubung"
        : st === "connecting"
        ? "MCP: Menghubungkan..."
        : st === "reconnecting"
        ? "MCP: Sambung Ulang..."
        : st === "conflict"
        ? "MCP: Bentrok"
        : st === "error"
        ? "MCP: Error"
        : "MCP: Tidak Terkoneksi";
      pill.textContent = pillText;
      pill.className = "status-pill " + (
        st === "connected" && isCfg ? "ok" :
        (isCfg && (st === "connecting" || st === "reconnecting" || st === "conflict")) ? "warn" :
        "err"
      );
      pill.title = br?.message || (!isCfg ? "MCP Endpoint belum diisi atau telah terhapus. Klik untuk membuka Pengaturan." : "Klik untuk melihat status MCP XiaoZhi.");
    }

    // Global banner whenever MCP is unconfigured/deleted, disconnected, error, or conflict
    const banner = $("mcp-alert-banner");
    if (banner) {
      if (isCfg && (st === "connected" || st === "connecting" || st === "reconnecting")) {
        banner.classList.add("hidden");
        banner.innerHTML = "";
      } else {
        banner.classList.remove("hidden", "warn");
        if (!isCfg) {
          banner.classList.add("warn");
          banner.innerHTML =
            `<div class="mcp-banner-body"><strong>MCP Endpoint Belum Diisi / Terhapus</strong>` +
            `<div class="mcp-banner-sub">XiaoZhi belum bisa memanggil tool XiaoDesk sampai URL MCP (<code>wss://...</code>) disimpan kembali.</div></div>` +
            `<button class="btn btn-xs btn-primary" id="btn-mcp-banner-settings" style="flex-shrink:0;">Isi di Pengaturan</button>`;
          $("btn-mcp-banner-settings").onclick = () => switchView("settings");
        } else if (st === "conflict") {
          banner.classList.add("warn");
          banner.innerHTML =
            `<div class="mcp-banner-body"><strong>MCP Bentrok dengan Sesi Lain</strong>` +
            `<div class="mcp-banner-sub">${esc(br?.message || "Tutup terminal CLI agar Worker desktop bisa mengambil alih koneksi.")}</div></div>` +
            `<button class="btn btn-xs btn-soft" id="btn-mcp-banner-retry" style="flex-shrink:0;">Coba Sambung</button>`;
          $("btn-mcp-banner-retry").onclick = safe(() => startMcpFromUi());
        } else if (st === "error") {
          banner.innerHTML =
            `<div class="mcp-banner-body"><strong>MCP Error Koneksi</strong>` +
            `<div class="mcp-banner-sub">${esc(br?.message || "Periksa koneksi internet atau validitas token URL MCP di Pengaturan.")}</div></div>` +
            `<button class="btn btn-xs btn-soft" id="btn-mcp-banner-settings" style="flex-shrink:0;">Cek Pengaturan</button>` +
            `<button class="btn btn-xs btn-primary" id="btn-mcp-banner-retry" style="flex-shrink:0;">Coba Lagi</button>`;
          $("btn-mcp-banner-settings").onclick = () => switchView("settings");
          $("btn-mcp-banner-retry").onclick = safe(() => startMcpFromUi());
        } else {
          banner.innerHTML =
            `<div class="mcp-banner-body"><strong>MCP Tidak Terkoneksi</strong>` +
            `<div class="mcp-banner-sub">${esc(br?.message || "Koneksi ke XiaoZhi sedang terputus. Klik Aktifkan untuk menyambung ulang.")}</div></div>` +
            `<button class="btn btn-xs btn-primary" id="btn-mcp-banner-retry" style="flex-shrink:0;">Aktifkan MCP</button>`;
          $("btn-mcp-banner-retry").onclick = safe(() => startMcpFromUi());
        }
      }
    }

    // Keep Settings preview text accurate in real time
    const sp = $("set-mcp-preview");
    if (sp && !isCfg) {
      sp.textContent = "Belum diisi / telah terhapus";
    }

    // Notify on boot AND on every real-time state transition!
    if (notify && prevKey !== key) {
      if (key === "connected") {
        toast("MCP XiaoZhi berhasil terhubung dan siap menerima perintah.", "ok", { title: "MCP Terhubung", duration: 3800 });
      } else if (key === "unconfigured") {
        toast("MCP Endpoint belum diisi atau telah terhapus. Buka menu Pengaturan untuk mengisi URL MCP.", "warn", { title: "MCP Terhapus / Kosong", duration: 6000 });
      } else if (key === "disconnected") {
        toast(br?.message || "MCP XiaoZhi tidak terkoneksi. Klik Aktifkan untuk menyambung ulang.", prevKey === null ? "warn" : "err", { title: "MCP Tidak Terkoneksi", duration: 5500 });
      } else if (key === "error") {
        toast(br?.message || "Gagal terhubung ke MCP XiaoZhi. Cek URL / token di Pengaturan.", "err", { title: "MCP Error Koneksi", duration: 6000 });
      } else if (key === "conflict") {
        toast(br?.message || "Sesi MCP bentrok dengan proses CLI lain. Tutup terminal CLI dulu.", "warn", { title: "MCP Bentrok Sesi", duration: 6000 });
      }
    }
  }

  async function startMcpFromUi() {
    const t = toast("Menghubungkan ke MCP XiaoZhi...", "loading", { title: "Menghubungkan MCP" });
    const r = await api("/api/mcp/start", { method: "POST", body: {} });
    renderMcpBridgeCard(r.mcp_bridge, state.overview?.mcp_configured ?? state.mcpConfigured, state.overview?.total_tools, { notify: false });
    if (r.mcp_bridge?.state === "connected") {
      t.update("MCP XiaoZhi berhasil terhubung dan siap dipakai.", "ok", { title: "MCP Terhubung" });
    } else if (r.status === "conflict") {
      t.update(r.mcp_bridge?.message || "Bentrok dengan sesi MCP lain.", "warn", { title: "MCP Bentrok Sesi" });
    } else if (r.status === "error") {
      t.update(r.mcp_bridge?.message || "Gagal menghubungkan MCP.", "err", { title: "MCP Tidak Terkoneksi" });
    } else {
      t.update(r.mcp_bridge?.message || "Sedang menghubungkan ke MCP...", "info", { title: "Status MCP" });
    }
  }

  function updateWaDot(st) {
    const dot = $("wa-nav-dot");
    dot.className = "nav-dot" + (st === "connected" ? " connected" : st === "qr" || st === "pairing" ? " pending" : "");
    const lbl = `Status WhatsApp: ${WA_LABELS[st] || st || "Terputus"}`;
    dot.title = lbl;
    dot.setAttribute("aria-label", lbl);
  }

  function updateSidebarRuntime(rt) {
    if (!rt) return;
    $("sf-ram").textContent = fmtBytes(rt.ram_app_bytes);
    $("sf-disk").textContent = fmtBytes(rt.disk_free_bytes);
    state.metricsHist.push({ ram: rt.ram_used_pct, cpu: rt.cpu_system_pct });
    if (state.metricsHist.length > 24) state.metricsHist.shift();
  }

  function renderRuntimeLineChart(rt) {
    if (!rt) return;
    $("st-cpu").textContent = `${rt.cpu_system_pct}%`;
    $("st-cpu-app").textContent = `App: ${rt.cpu_app_pct}%`;
    $("st-ram").textContent = `${rt.ram_used_pct}%`;
    $("st-ram-app").textContent = `XiaoDesk: ${fmtBytes(rt.ram_app_bytes)} / ${fmtBytes(rt.ram_total_bytes)}`;
    $("st-disk-free").textContent = fmtBytes(rt.disk_free_bytes);
    $("st-disk-total").textContent = `Total ${fmtBytes(rt.disk_total_bytes)} (${rt.disk_used_pct}% terpakai)`;
    const hist = state.metricsHist.length > 1 ? state.metricsHist : [{ ram: rt.ram_used_pct, cpu: rt.cpu_system_pct }, { ram: rt.ram_used_pct, cpu: rt.cpu_system_pct }];
    const pts = (key) => hist.map((p, i) => `${28 + (i / (hist.length - 1)) * 416},${170 - (Math.min(100, Math.max(0, p[key])) / 100) * 145}`).join(" ");
    $("st-line-svg").innerHTML =
      `<line x1="28" y1="25" x2="444" y2="25" stroke="#EAE7F2"/><line x1="28" y1="97" x2="444" y2="97" stroke="#EAE7F2"/><line x1="28" y1="170" x2="444" y2="170" stroke="#CBD5E1"/>` +
      `<text x="4" y="29" font-size="10" fill="#9CA3AF">100%</text><text x="8" y="101" font-size="10" fill="#9CA3AF">50%</text><text x="14" y="173" font-size="10" fill="#9CA3AF">0%</text>` +
      `<polyline fill="none" stroke="#7C3AED" stroke-width="2.6" points="${pts("ram")}" />` +
      `<polyline fill="none" stroke="#10B981" stroke-width="2.2" points="${pts("cpu")}" />`;
  }

  async function refreshPreview(opts = {}) {
    const silent = Boolean(opts.silent);
    if (state._previewBusy) return;
    state._previewBusy = true;
    try {
      const sp = $("preview-space-select")?.value || "auto";
      if (!silent) $("preview-meta").textContent = "Mengambil pratinjau dari Ego Lite...";
      const res = await api(`/api/ego/preview?space=${encodeURIComponent(sp)}`);
      if (res.status !== "success") {
        if (!silent) toast(res.message || "Gagal mengambil preview Ego Lite", true);
        $("preview-meta").textContent = res.message || "Ego Lite belum terbuka / sedang sibuk.";
        return;
      }
      $("preview-placeholder").classList.add("hidden");
      const img = $("preview-img");
      img.src = res.data_url;
      img.classList.remove("hidden");
      const ts = new Date().toLocaleTimeString("id-ID", { hour12: false });
      const activeInfo = res.active ? res.active_space : null;
      const activeBit = activeInfo
        ? ` • ● DIKERJAKAN AGENT (${activeInfo.action || "aktif"}${activeInfo.updated_at ? " • " + activeInfo.updated_at : ""})`
        : " • ○ tidak ada agent aktif";
      const metaTxt = `${state.previewLive ? "LIVE · " : ""}${res.title || "(tanpa judul)"} • ${res.url || ""} • Space: ${res.space}${activeBit} • ${ts}`;
      $("preview-meta").textContent = metaTxt;
      $("preview-meta").title = metaTxt;
    } catch (err) {
      if (!silent) toast(err.message || "Gagal mengambil preview Ego Lite", true);
    } finally {
      state._previewBusy = false;
    }
  }

  function renderEgoSyncProgress(sync) {
    const wrap = $("ego-sync-wrap");
    if (!wrap || !sync) return;
    const pct = Math.max(0, Math.min(100, Number(sync.percent || 0)));
    const show = Boolean(sync.running || sync.percent === 100 || (sync.message && sync.message !== "Siap"));
    wrap.classList.toggle("hidden", !show);
    if ($("ego-sync-msg")) $("ego-sync-msg").textContent = sync.message || "Menyinkronkan akun...";
    if ($("ego-sync-pct")) $("ego-sync-pct").textContent = `${pct}%`;
    if ($("ego-sync-fill")) $("ego-sync-fill").style.width = `${pct}%`;
    const btnAll = $("btn-ego-sync-all");
    if (btnAll) {
      btnAll.disabled = Boolean(sync.running);
      btnAll.textContent = sync.running ? `Menyinkronkan (${pct}%)...` : "Impor Semua Chrome";
    }
  }

  function startEgoSyncPolling() {
    clearInterval(state.egoSyncTimer);
    state.egoSyncTimer = setInterval(async () => {
      const r = await api("/api/ego/sync-status").catch(() => null);
      if (!r?.sync) return;
      renderEgoSyncProgress(r.sync);
      if (!r.sync.running) {
        clearInterval(state.egoSyncTimer);
        state.egoSyncTimer = null;
        await loadEgoProfiles();
        toast(r.sync.message || "Sinkronisasi akun Google selesai.", r.sync.failed_count > 0 ? "warn" : "ok", { title: "Sinkron Akun Ego Lite" });
      }
    }, 1200);
  }

  function browserLabel(b) {
    const low = String(b || "chrome").toLowerCase();
    return low === "edge" ? "Edge" : low === "brave" ? "Brave" : "Chrome";
  }

  function formatDefaultProfileLabel() {
    const lu = state.egoLastUsed || state.egoProfiles.find((p) => p.is_last_used || p.isDefault);
    if (!lu) return "Default (sesi terakhir)";
    const who = lu.email || `${lu.name || lu.id} (${lu.id})`;
    return `Default (sesi terakhir — ${who})`;
  }

  async function importExternalProfile(browser, dirName, email) {
    const bLabel = browserLabel(browser);
    if (!confirm(`Akun Google "${email}" ada di ${bLabel} dan belum diimpor ke Ego Lite.\n\nImpor sekarang agar siap dipakai otomatis oleh XiaoDesk?`)) {
      return { cancelled: true };
    }
    const t = toast(`Mengimpor sesi ${email} dari ${bLabel} ke Ego Lite...`, "loading", { title: "Impor Akun Google" });
    const imp = await api("/api/ego/import-profile", { method: "POST", body: { browser, profile: dirName } });
    if (imp.status !== "success") {
      t.update(imp.message || `Gagal mengimpor profil ${bLabel}.`, "err", { title: "Impor Gagal" });
      return { ok: false };
    }
    await loadEgoProfiles();
    const imported = state.egoProfiles.find((p) => (p.email || "").toLowerCase() === String(email || "").toLowerCase());
    if (imported) {
      t.update(`${email} siap dipakai di Ego Lite & Automation!`, "ok", { title: "Akun Google Siap" });
      return { ok: true, profile: imported };
    }
    t.update(`Profil diimpor. Klik Refresh Akun bila belum muncul di daftar.`, "warn", { title: "Periksa Daftar" });
    return { ok: true, profile: null };
  }

  function renderEgoAccounts() {
    const wrap = $("ego-accounts-list");
    if (!wrap) return;
    const egoList = state.egoProfiles || [];
    const extUnimp = (state.chromeProfiles || []).filter((p) => p.email && !p.imported);
    const lu = state.egoLastUsed || egoList.find((p) => p.is_last_used || p.isDefault);
    const defaultDesc = lu ? (lu.email || `${lu.name || lu.id} (${lu.id})`) : "Tab / profil terakhir yang aktif";
    let rowsHtml = `<tr>
      <td><strong>Default (sesi terakhir)</strong></td>
      <td>${esc(defaultDesc)}</td>
      <td><span class="tag">Ego Lite</span></td>
      <td><span class="status-pill ok">Otomatis</span></td>
      <td class="muted" style="font-size:11.5px;">Dipakai saat node tidak mengunci email tertentu</td>
    </tr>`;
    for (const p of egoList) {
      const acctTxt = p.email ? `<strong>${esc(p.email)}</strong>` : `<span class="muted">Tanpa email sinkron (${esc(p.name || p.id)})</span>`;
      const badges = [
        p.is_last_used ? `<span class="tag">Sesi terakhir</span>` : "",
        p.isDefault ? `<span class="tag">Default</span>` : "",
      ].filter(Boolean).join(" ");
      rowsHtml += `<tr>
        <td><code>${esc(p.id)}</code> ${badges}</td>
        <td>${acctTxt}</td>
        <td><span class="tag">Ego Lite</span></td>
        <td><span class="status-pill ok">Siap dipakai</span></td>
        <td class="muted" style="font-size:11.5px;">Tersedia di dropdown Automation</td>
      </tr>`;
    }
    for (const cp of extUnimp) {
      const b = String(cp.browser || cp.source || "chrome").toLowerCase();
      rowsHtml += `<tr>
        <td><code>${esc(cp.id)}</code></td>
        <td><strong>${esc(cp.email)}</strong></td>
        <td><span class="tag">${esc(browserLabel(b))}</span></td>
        <td><span class="status-pill warn">Perlu impor</span></td>
        <td><button class="btn btn-xs btn-primary" data-imp-browser="${esc(b)}" data-imp-dir="${esc(cp.id)}" data-imp-email="${esc(cp.email)}">Impor ke Ego Lite</button></td>
      </tr>`;
    }
    wrap.innerHTML = `<table><thead><tr><th>Profil</th><th>Akun Google / Email</th><th>Sumber</th><th>Status</th><th>Aksi</th></tr></thead><tbody>${rowsHtml}</tbody></table>`;
    wrap.querySelectorAll("[data-imp-dir]").forEach((btn) => {
      btn.onclick = safe(() => importExternalProfile(btn.dataset.impBrowser, btn.dataset.impDir, btn.dataset.impEmail));
    });
  }

  async function loadEgoProfiles() {
    try {
      const r = await api("/api/ego/profiles");
      state.egoProfiles = r.profiles || [];
      state.egoLastUsed = r.last_used_profile || state.egoProfiles.find((p) => p.is_last_used || p.isDefault) || null;
      state.chromeProfiles = r.chrome_profiles || [];
      if (r.sync) {
        renderEgoSyncProgress(r.sync);
        if (r.sync.running && !state.egoSyncTimer) startEgoSyncPolling();
      }
      renderEgoAccounts();
      renderRegistryProfileSelect();
      loadRegistryAccounts();
      const sel = $("ins-profile");
      if (sel) {
        const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
        const cur = node?.config?.profile_id || sel.value || "";
        const readyGmails = state.egoProfiles.filter((p) => Boolean(p.email));
        const localOnly = state.egoProfiles.filter((p) => !p.email);
        const unimportedExt = state.chromeProfiles.filter((p) => p.email && !p.imported);
        let html = `<option value="">${esc(formatDefaultProfileLabel())}</option>`;
        if (readyGmails.length) {
          html += `<optgroup label="Akun Google Siap Pakai (Ego Lite)">` +
            readyGmails.map((p) => `<option value="${esc(p.id)}">${esc(p.email)}${p.is_last_used ? " • sesi terakhir" : ""}</option>`).join("") +
            `</optgroup>`;
        }
        if (localOnly.length) {
          html += `<optgroup label="Profil Lokal Ego Lite (tanpa email sinkron)">` +
            localOnly.map((p) => `<option value="${esc(p.id)}">${esc(p.name || p.id)} (${esc(p.id)}${p.is_last_used ? " • sesi terakhir" : ""})</option>`).join("") +
            `</optgroup>`;
        }
        if (unimportedExt.length) {
          html += `<optgroup label="Akun Google Lainnya (impor 1× ke Ego Lite)">` +
            unimportedExt.map((p) => {
              const b = String(p.browser || p.source || "chrome").toLowerCase();
              return `<option value="${esc(b)}:${esc(p.id)}">${esc(p.email)} (${esc(browserLabel(b))})</option>`;
            }).join("") +
            `</optgroup>`;
        }
        sel.innerHTML = html;
        if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
        const hint = $("ins-profile-hint");
        if (hint) {
          const parts = [];
          if (readyGmails.length) parts.push(`${readyGmails.length} email Ego Lite`);
          if (localOnly.length) parts.push(`${localOnly.length} profil lokal`);
          if (unimportedExt.length) parts.push(`${unimportedExt.length} email Chrome/Edge`);
          hint.textContent = `Default = sesi terakhir Ego Lite. Terdeteksi: ${parts.join(" • ") || "belum ada profil"}.`;
        }
      }
    } catch (_) {}
  }

  function renderRegistryProfileSelect() {
    const sel = $("acc-profile-select");
    if (!sel) return;
    const cur = sel.value || "";
    const profiles = (state.egoProfiles || []).filter((p) => Boolean(p.email));
    let html = `<option value="">— pilih email dari profil Ego Lite —</option>`;
    if (profiles.length) {
      html += profiles
        .map((p) => `<option value="${esc(p.email)}">${esc(p.email)} (${esc(p.id)})</option>`)
        .join("");
    } else {
      html += `<option value="">(Belum ada profil ber-email — impor/sinkron akun dulu)</option>`;
    }
    sel.innerHTML = html;
    if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
  }

  async function loadRegistryAccounts() {
    try {
      const r = await api("/api/accounts");
      state.accountsRegistry = r.accounts || [];
      renderRegistryAccounts();
    } catch (_) {}
  }

  function renderRegistryAccounts() {
    const wrap = $("accounts-registry-list");
    if (!wrap) return;
    const rows = state.accountsRegistry || [];
    if (!rows.length) {
      wrap.innerHTML = `<div class="muted" style="padding:10px 0;font-size:12.5px;">Belum ada akun Google terdaftar. Pilih email dari profil Ego Lite lalu klik <strong>+ Simpan Akun</strong>, atau klik <strong>Impor dari Profil Ego</strong>.</div>`;
      return;
    }
    wrap.innerHTML = `<table><thead><tr><th>Label</th><th>Email Google</th><th>Profil Ego Lite</th><th>Default</th><th>Space</th><th>Status</th><th>Aksi</th></tr></thead><tbody>` +
      rows.map((a) => `<tr>
        <td><strong>${esc(a.label || "-")}</strong></td>
        <td>${esc(a.email)}</td>
        <td><code>${esc(a.ego_profile_id || "-")}</code></td>
        <td>${a.is_default ? `<span class="tag">Default</span>` : `<button class="btn btn-xs btn-soft" data-acc-def="${esc(a.acc_id)}">Jadikan Default</button>`}</td>
        <td><code>${esc(a.space_name || "")}</code></td>
        <td>${a.profile_available ? `<span class="status-pill ok">Siap</span>` : `<span class="status-pill warn">Profil belum sinkron</span>`}</td>
        <td><button class="btn btn-xs btn-danger" data-acc-del="${esc(a.acc_id)}">Hapus</button></td>
      </tr>`).join("") + `</tbody></table>`;
    wrap.querySelectorAll("[data-acc-del]").forEach((btn) => {
      btn.onclick = safe(async () => {
        if (!confirm("Hapus akun ini dari registry? Profil Ego Lite tetap ada, hanya daftar akunnya yang dihapus.")) return;
        await api(`/api/accounts/${encodeURIComponent(btn.dataset.accDel)}`, { method: "DELETE" });
        toast("Akun Google dihapus dari registry.");
        loadRegistryAccounts();
      });
    });
    wrap.querySelectorAll("[data-acc-def]").forEach((btn) => {
      btn.onclick = safe(async () => {
        const acc = (state.accountsRegistry || []).find((x) => x.acc_id === btn.dataset.accDef);
        if (!acc) return;
        await api("/api/accounts", {
          method: "POST",
          body: { acc_id: acc.acc_id, label: acc.label, email: acc.email, ego_profile_id: acc.ego_profile_id, ego_profile_name: acc.ego_profile_name, is_default: true },
        });
        toast(`${acc.email} dijadikan akun default.`);
        loadRegistryAccounts();
      });
    });
  }

  async function addRegistryAccount() {
    const email = $("acc-profile-select")?.value || "";
    if (!email) {
      toast("Pilih email dari profil Ego Lite dulu.", true);
      return;
    }
    const prof = (state.egoProfiles || []).find((p) => String(p.email || "").toLowerCase() === email.toLowerCase());
    const label = ($("acc-label")?.value || "").trim() || email.split("@")[0];
    const r = await api("/api/accounts", {
      method: "POST",
      body: {
        label,
        email,
        ego_profile_id: prof?.id || "",
        ego_profile_name: prof?.name || "",
        is_default: Boolean($("acc-default")?.checked),
      },
    });
    toast(r.message || "Akun Google disimpan.");
    if ($("acc-label")) $("acc-label").value = "";
    if ($("acc-default")) $("acc-default").checked = false;
    loadRegistryAccounts();
  }

  async function importProfilesToRegistry() {
    const r = await api("/api/accounts/import-profiles", { method: "POST", body: {} });
    toast(r.message || "Profil Ego Lite diimpor ke registry.", r.status !== "success");
    loadRegistryAccounts();
  }

  async function checkAppUpdate(force = false, showToastIfLatest = false) {
    try {
      const r = await api(`/api/update/check?force=${force ? "1" : "0"}`);
      state.updateInfo = r;
      if (r.current_version) {
        $("app-version-label").textContent = `Desktop Studio • v${r.current_version}${r.commit_local ? ` (${r.commit_local})` : ""}`;
        if ($("set-version-text")) $("set-version-text").textContent = `v${r.current_version}${r.commit_local ? ` (${r.commit_local})` : ""}`;
      }
      const btn = $("btn-app-update");
      if (btn) {
        const lbl = btn.querySelector("span");
        if (r.update_available) {
          btn.classList.remove("hidden");
          if (lbl) lbl.textContent = `Update (${r.behind_count})`;
          else btn.textContent = `Update (${r.behind_count})`;
          btn.title = `Tersedia v${r.latest_version}: ${r.latest_message || ""}`;
        } else {
          // Strict requirement: HIDE update button when no update is available!
          btn.classList.add("hidden");
          if (showToastIfLatest) {
            toast(r.checked_ok ? `Sudah versi terbaru (v${r.current_version}).` : (r.note || "Tidak dapat memeriksa pembaruan."), !r.checked_ok);
          }
        }
      }
    } catch (_) {
      $("btn-app-update")?.classList.add("hidden");
    }
  }

  function renderSpaceSelect(node) {
    const sel = $("ins-space-select");
    const inp = $("ins-space");
    const hint = $("ins-space-hint");
    if (!sel || !inp) return;
    const cur = String(node?.config?.space || "").trim();
    const activeSpaces = state.egoSpaces || [];
    const activeKeys = new Set();
    let html = `<option value="">Otomatis (sesuai profil / default)</option>`;
    if (activeSpaces.length) {
      html += `<optgroup label="Space Aktif Ego Lite">` +
        activeSpaces.map((s) => {
          const val = String(s.name || s.id || "").trim();
          activeKeys.add(val);
          const ownerTag = s.ownership === "user" ? "tab user" : (s.ownership || "aktif");
          const label = `#${s.index} ${s.name || `(id=${s.id})`} (${ownerTag})`;
          return `<option value="${esc(val)}">${esc(label)}</option>`;
        }).join("") +
        `</optgroup>`;
    }
    if (cur && !activeKeys.has(cur)) {
      html += `<option value="${esc(cur)}">${esc(cur)} (tersimpan — belum aktif)</option>`;
    }
    html += `<option value="__new__">+ Buat Space baru...</option>`;
    sel.innerHTML = html;
    if (sel.dataset.creating === "1" && cur && !activeKeys.has(cur)) {
      sel.value = "__new__";
      inp.classList.remove("hidden");
      inp.value = cur;
    } else if (cur && [...sel.options].some((o) => o.value === cur)) {
      sel.dataset.creating = "0";
      sel.value = cur;
      inp.classList.add("hidden");
      inp.value = cur;
    } else if (sel.dataset.creating === "1") {
      sel.value = "__new__";
      inp.classList.remove("hidden");
    } else {
      sel.dataset.creating = "0";
      sel.value = "";
      inp.classList.add("hidden");
      inp.value = "";
    }
    if (hint) {
      if (state._egoSpacesOk === false) {
        hint.textContent = "Ego Lite tidak merespons / belum aktif. Biarkan Otomatis atau buat space baru nanti.";
      } else if (!activeSpaces.length) {
        hint.textContent = "Belum ada space Ego Lite aktif — pilih Otomatis atau + Buat Space baru.";
      } else if (cur) {
        hint.textContent = activeKeys.has(cur)
          ? `Terkunci ke space "${cur}". Saat retry/gagal, XiaoZhi cek space ini dulu tanpa buka tab baru.`
          : `Space "${cur}" belum aktif — akan dibuat/dipakai tepat nama ini saat node dijalankan.`;
      } else {
        hint.textContent = `Terdeteksi ${activeSpaces.length} space aktif. Pilih salah satu agar XiaoZhi tidak membuat space baru.`;
      }
    }
  }

  async function loadEgoSpacesForInspector() {
    try {
      const r = await api("/api/ego/spaces");
      if (r.status === "success") {
        state.egoSpaces = r.spaces || [];
        state._egoSpacesOk = true;
      } else {
        state.egoSpaces = [];
        state._egoSpacesOk = false;
      }
    } catch (_) {
      state.egoSpaces = [];
      state._egoSpacesOk = false;
    }
    const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
    if (node && node.node_type === "url") renderSpaceSelect(node);
  }

  // --- 2. AUTOMATION (Visual Node Canvas) ---
  async function loadAutomation(preferId = "") {
    loadEgoProfiles();
    loadEgoSpacesForInspector();
    const res = await api("/api/workflows");
    state.workflows = res.workflows || [];
    const sel = $("wf-select");
    sel.innerHTML = state.workflows.map((w) => `<option value="${esc(w.wf_id)}">#${w.index} ${esc(w.name)}</option>`).join("");
    const targetId = preferId || state.currentWf?.wf_id || state.workflows[0]?.wf_id;
    if (targetId && state.workflows.some((w) => w.wf_id === targetId)) {
      sel.value = targetId;
      await selectWorkflow(targetId);
    } else {
      state.currentWf = { wf_id: "", name: "Automation Baru", description: "", nodes: [], edges: [] };
      $("wf-name").value = state.currentWf.name;
      $("wf-voice-badge").textContent = '🗣️ Simpan dulu untuk trigger';
      renderCanvas();
    }
  }

  async function syncWorkflowStepStatuses(wfId) {
    if (!wfId) {
      state.nodeStepStatus = {};
      state._lastStepSig = "";
      return null;
    }
    const rres = await api(`/api/workflows/${encodeURIComponent(wfId)}/runs`).catch(() => null);
    const latest = (rres?.runs || [])[0] || null;
    const map = {};
    if (latest?.run_id) {
      const det = await api(`/api/runs/${encodeURIComponent(latest.run_id)}`).catch(() => null);
      for (const s of (det?.run?.steps || [])) {
        map[s.nd_id] = {
          status: s.status || "pending",
          confirmed: Boolean((s.proof || {}).confirmed),
          confirmed_by: (s.proof || {}).confirmed_by || "",
          error: s.error || "",
          goal_status: (s.proof || {}).goal_status || "",
        };
      }
    }
    const sig = JSON.stringify(map);
    const changed = sig !== state._lastStepSig;
    state.nodeStepStatus = map;
    state._lastStepSig = sig;
    if (latest) updateOrchBar(latest);
    else $("wf-orch-bar").classList.add("hidden");
    if (changed && state.view === "automation" && !state._draggingNode) renderCanvas();
    return latest;
  }

  async function selectWorkflow(wfId) {
    const res = await api(`/api/workflows/${encodeURIComponent(wfId)}`);
    state.currentWf = res.workflow;
    $("wf-name").value = state.currentWf.name;
    const meta = state.workflows.find((w) => w.wf_id === wfId);
    $("wf-voice-badge").textContent = `Voice: "jalankan automation ${meta?.index || 1}"`;
    state.selectedNodeId = state.currentWf.nodes[0]?.nd_id || null;
    state.nodeStepStatus = {};
    state._lastStepSig = "";
    renderCanvas();
    renderInspector();
    await syncWorkflowStepStatuses(wfId);
  }

  function updateOrchBar(run) {
    const bar = $("wf-orch-bar");
    if (!run) { bar.classList.add("hidden"); return; }
    bar.classList.remove("hidden", "err", "ok");
    if (run.status === "error") bar.classList.add("err");
    else if (run.status === "success") bar.classList.add("ok");
    const done = Number(run.completed_nodes || 0);
    const total = Number(run.total_nodes || 0);
    const att = Number(run.attempt_count || 1);
    const pos = run.current_node_label || `${done}/${total} node`;
    bar.innerHTML =
      `<strong>${run.status === "running" ? "Orchestrator" : run.status === "paused" ? "Dijeda" : run.status === "success" ? "Selesai" : "Berhenti"}</strong>` +
      `<span><code>${esc(run.run_id)}</code> · Percobaan #${att} · ${esc(pos)}</span>` +
      (run.fix_hint ? `<span style="margin-left:auto;font-size:11.5px;">Saran: ${esc(run.fix_hint)}</span>` : "") +
      `<button class="btn btn-xs btn-soft" style="margin-left:${run.fix_hint ? "8px" : "auto"};" id="btn-orch-detail">Detail &amp; Retry</button>`;
    $("btn-orch-detail").onclick = safe(() => openRunDetail(run.run_id));
  }

  const NODE_LABELS = { url: "Browser / URL", folder: "Folder / File", prompt: "Prompt AI", skill: "Slash Skill", wa: "WhatsApp" };
  const randHex = () => Math.random().toString(16).slice(2, 10);

  function addNode(nodeType) {
    if (!state.currentWf) return;
    const count = state.currentWf.nodes.length;
    const node = {
      nd_id: `nd_${randHex()}`,
      node_type: nodeType,
      label: `${count + 1}. ${NODE_LABELS[nodeType] || nodeType}`,
      skill: nodeType === "skill" ? "/pdf" : "",
      config: nodeType === "url" ? { url: "https://example.com", space: "", space_locked: false } : nodeType === "skill" ? { title: "Laporan XiaoDesk" } : {},
      prompt: "",
      pos_x: 40 + (count % 3) * 285,
      pos_y: 60 + Math.floor(count / 3) * 150,
    };
    state.currentWf.nodes.push(node);
    state.selectedNodeId = node.nd_id;
    renderCanvas();
    renderInspector();
    if (nodeType === "url" && !state.egoSpaces.length) loadEgoSpacesForInspector();
  }

  function renderCanvas() {
    const layer = $("wf-nodes-layer");
    const wf = state.currentWf;
    if (!wf) { layer.innerHTML = ""; return; }
    if (!wf.nodes.length) {
      layer.innerHTML = `<div class="canvas-empty"><div><strong>Belum ada node di workflow ini</strong><br/>Pilih salah satu tombol <em>Tambah Node</em> di atas (Browser, Folder, Prompt, Slash Skill, atau WhatsApp) untuk mulai menyusun alur.</div></div>`;
      renderEdges();
      return;
    }
    layer.innerHTML = wf.nodes.map((n) => {
      const isWa = n.node_type === "wa";
      const waReady = isWa && state.waStateStatus === "connected";
      const accLine = n.config?.login_email || n.config?.profile_label || "";
      const credTag = n.config?.has_login_password ? "🔐 " : "";
      const sub = n.node_type === "url" ? ((accLine ? `${credTag}Akun: ${accLine}\n` : (credTag ? `${credTag}Login siap\n` : "")) + (n.config?.space ? `Space: ${n.config.space}\n` : "") + (n.config?.url || n.prompt || "URL belum diisi"))
        : n.node_type === "folder" ? (n.config?.path || "Path belum diisi")
        : n.node_type === "skill" ? `${n.skill || "/pdf"} • ${n.prompt || n.config?.title || ""}`
        : (n.prompt || "Klik untuk isi prompt");
      const isInvalid = Boolean(state.invalidNodeIds && state.invalidNodeIds[n.nd_id]);
      const stInfo = (state.nodeStepStatus && state.nodeStepStatus[n.nd_id]) || null;
      const runSt = stInfo?.status || "";
      // STRICT rule: turn emerald GREEN ONLY when truly completed & confirmed (NEVER while running/searching/paused!)
      const isConfirmedGreen = runSt === "success" && stInfo?.confirmed !== false;
      const stCls = isInvalid ? "invalid"
        : runSt === "running" ? "st-running"
        : isConfirmedGreen ? "st-confirmed"
        : runSt === "paused" ? "st-paused"
        : runSt === "error" ? "st-error"
        : runSt === "skipped" ? "st-skipped"
        : waReady ? "wa-ready" : "";
      const badge = isInvalid
        ? `<span class="node-req-badge">Wajib diisi</span>`
        : runSt === "running"
        ? `<span class="node-st-badge run">Berjalan...</span>`
        : isConfirmedGreen
        ? `<span class="node-st-badge ok" title="${esc(stInfo.confirmed_by ? `Dikonfirmasi oleh ${stInfo.confirmed_by}` : "Terkonfirmasi selesai")}">✓ Selesai</span>`
        : runSt === "paused"
        ? `<span class="node-st-badge warn" title="${esc(stInfo.error || "Menunggu konfirmasi / login")}">Cek</span>`
        : runSt === "error"
        ? `<span class="node-st-badge err" title="${esc(stInfo.error || "Gagal")}">Gagal</span>`
        : runSt === "skipped"
        ? `<span class="node-st-badge skip">Lewati</span>`
        : isWa
        ? `<span class="wa-node-badge ${waReady ? "ok" : "off"}" title="${waReady ? "WhatsApp terhubung & siap dikirim" : "WhatsApp belum terhubung"}"><span class="wa-pulse-dot ${waReady ? "" : "off"}"></span>${waReady ? "Siap" : "Terputus"}</span>`
        : `<span class="tag">${esc(n.node_type === "skill" ? (n.skill || "/pdf") : n.node_type)}</span>`;
      return `
        <div class="wf-node ${stCls} ${state.selectedNodeId === n.nd_id ? "selected" : ""}" data-nid="${esc(n.nd_id)}" style="left:${Number(n.pos_x || 40)}px;top:${Number(n.pos_y || 60)}px;">
          <div class="port port-in" data-port-in="${esc(n.nd_id)}" title="Input node"></div>
          <div class="wf-node-head"><span>${esc(n.label)}</span>${badge}</div>
          <div class="wf-node-body">${esc(sub).slice(0, 90)}</div>
          <div class="port port-out" data-port-out="${esc(n.nd_id)}" title="Klik lalu klik ○ node tujuan"></div>
        </div>`;
    }).join("");

    layer.querySelectorAll(".wf-node").forEach((el) => {
      const nid = el.dataset.nid;
      el.addEventListener("mousedown", (ev) => {
        if (ev.target.classList.contains("port")) return;
        state._draggingNode = true;
        state.selectedNodeId = nid;
        document.querySelectorAll(".wf-node").forEach((x) => x.classList.toggle("selected", x.dataset.nid === nid));
        renderInspector();
        const node = wf.nodes.find((n) => n.nd_id === nid);
        const startX = ev.clientX, startY = ev.clientY, origX = node.pos_x, origY = node.pos_y;
        const onMove = (mv) => {
          node.pos_x = Math.max(8, origX + (mv.clientX - startX));
          node.pos_y = Math.max(8, origY + (mv.clientY - startY));
          el.style.left = `${node.pos_x}px`;
          el.style.top = `${node.pos_y}px`;
          renderEdges();
        };
        const onUp = () => {
          state._draggingNode = false;
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });
    });

    layer.querySelectorAll("[data-port-out]").forEach((p) => {
      p.onclick = (ev) => {
        ev.stopPropagation();
        state.connectFromId = p.dataset.portOut;
        toast("Sekarang klik port ○ kiri pada node tujuan.");
      };
    });
    layer.querySelectorAll("[data-port-in]").forEach((p) => {
      p.onclick = (ev) => {
        ev.stopPropagation();
        const dst = p.dataset.portIn;
        const src = state.connectFromId;
        state.connectFromId = null;
        if (!src || src === dst) return;
        if (!wf.edges.some((e) => e.source_nd_id === src && e.target_nd_id === dst)) {
          wf.edges.push({ ed_id: `ed_${randHex()}`, source_nd_id: src, target_nd_id: dst });
          renderEdges();
          toast("Garis panah tersambung.");
        }
      };
    });
    renderEdges();
  }

  function renderEdges() {
    const svg = $("wf-edges-svg");
    const wf = state.currentWf;
    if (!wf) { svg.innerHTML = ""; return; }
    const byId = Object.fromEntries(wf.nodes.map((n) => [n.nd_id, n]));
    const defs = `<defs><marker id="arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#7C3AED"/></marker></defs>`;
    const paths = wf.edges.map((e) => {
      const a = byId[e.source_nd_id], b = byId[e.target_nd_id];
      if (!a || !b) return "";
      const x1 = Number(a.pos_x) + 224, y1 = Number(a.pos_y) + 46;
      const x2 = Number(b.pos_x), y2 = Number(b.pos_y) + 46;
      const cx = Math.max(40, Math.abs(x2 - x1) * 0.45);
      const isCond = e.condition_mode && e.condition_mode !== "always";
      const midX = (x1 + x2) / 2;
      const midY = (y1 + y2) / 2 - 6;
      const labelTxt = isCond ? (e.condition_mode === "contains" ? `berisi "${e.condition_value || ""}"` : `tanpa "${e.condition_value || ""}"`) : "";
      return `<path class="edge-line ${isCond ? "cond" : ""}" data-eid="${esc(e.ed_id)}" marker-end="url(#arr)" d="M ${x1} ${y1} C ${x1 + cx} ${y1}, ${x2 - cx} ${y2}, ${x2} ${y2}" />` +
        (labelTxt ? `<text class="edge-label" x="${midX}" y="${midY}" text-anchor="middle">${esc(labelTxt.slice(0, 26))}</text>` : "");
    }).join("");
    svg.innerHTML = defs + paths;
    svg.querySelectorAll("[data-eid]").forEach((p) => {
      p.onclick = () => openEdgeBar(p.dataset.eid);
    });
  }

  function openEdgeBar(edId) {
    const wf = state.currentWf;
    const edge = wf?.edges.find((e) => e.ed_id === edId);
    const bar = $("wf-edge-bar");
    if (!edge) { bar.classList.add("hidden"); return; }
    state.selectedEdgeId = edId;
    bar.classList.remove("hidden");
    bar.innerHTML =
      `<strong>Kondisi Panah</strong>` +
      `<select class="input input-sm" id="edge-cond-mode" style="max-width:190px;">` +
      `<option value="always">Selalu lanjut</option>` +
      `<option value="contains">Jika output berisi kata...</option>` +
      `<option value="not_contains">Jika TIDAK berisi kata...</option></select>` +
      `<input class="input input-sm" id="edge-cond-val" style="max-width:200px;" placeholder="Kata kunci (mis. penting)" value="${esc(edge.condition_value || "")}" />` +
      `<button class="btn btn-xs btn-primary" id="btn-edge-apply">Pakai</button>` +
      `<button class="btn btn-xs btn-danger" id="btn-edge-del">Hapus Panah</button>` +
      `<button class="btn btn-xs btn-soft" id="btn-edge-close" style="margin-left:auto;">Tutup</button>`;
    $("edge-cond-mode").value = edge.condition_mode || "always";
    $("btn-edge-apply").onclick = () => {
      edge.condition_mode = $("edge-cond-mode").value;
      edge.condition_value = $("edge-cond-val").value.trim();
      renderEdges();
      toast("Kondisi panah diperbarui — klik Simpan agar tersimpan ke SQLite.");
    };
    $("btn-edge-del").onclick = () => {
      wf.edges = wf.edges.filter((e) => e.ed_id !== edId);
      bar.classList.add("hidden");
      renderEdges();
      toast("Garis panah dihapus.");
    };
    $("btn-edge-close").onclick = () => bar.classList.add("hidden");
  }

  function renderInspector() {
    const wf = state.currentWf;
    const node = wf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
    $("inspector-empty").classList.toggle("hidden", !!node);
    $("inspector-form").classList.toggle("hidden", !node);
    if (!node) return;
    $("ins-id").textContent = node.nd_id;
    $("ins-label").value = node.label || "";
    $("ins-prompt").value = node.prompt || "";
    $("ins-prompt").classList.toggle("field-invalid", !String(node.prompt || "").trim());
    $("ins-prompt-count").textContent = `${(node.prompt || "").length}/250`;
    $("ins-url-wrap").classList.toggle("hidden", node.node_type !== "url");
    $("ins-folder-wrap").classList.toggle("hidden", node.node_type !== "folder");
    $("ins-skill-wrap").classList.toggle("hidden", node.node_type !== "skill");
    if (node.node_type === "url") {
      $("ins-url").value = node.config?.url || "";
      $("ins-url").classList.toggle("field-invalid", !String(node.config?.url || "").trim());
      if ($("ins-space-select")) $("ins-space-select").dataset.creating = "0";
      renderSpaceSelect(node);
      const pSel = $("ins-profile");
      if (pSel) {
        const pid = node.config?.profile_id || "";
        if (pid && ![...pSel.options].some((o) => o.value === pid)) {
          pSel.insertAdjacentHTML("beforeend", `<option value="${esc(pid)}">${esc(node.config?.profile_label || pid)}</option>`);
        }
        pSel.value = pid;
      }
      if ($("ins-login-email")) {
        $("ins-login-email").value = node.config?.login_email || "";
      }
      if ($("ins-login-password")) {
        const hasPendingPw = Boolean(node.config?.login_password);
        const hasSavedPw = Boolean(node.config?.has_login_password) && !node.config?.clear_login_password;
        $("ins-login-password").value = hasPendingPw ? String(node.config.login_password) : "";
        $("ins-login-password").placeholder = hasSavedPw
          ? "•••••••• (tersimpan DPAPI — ketik untuk ganti)"
          : "Masukkan password (disembunyikan · enkripsi DPAPI)";
        const badge = $("ins-login-pw-badge");
        if (badge) {
          badge.classList.remove("saved", "pending");
          if (hasPendingPw) {
            badge.classList.add("pending");
            badge.textContent = "Siap disimpan (klik Simpan)";
          } else if (hasSavedPw) {
            badge.classList.add("saved");
            badge.textContent = "Tersimpan (DPAPI)";
          } else {
            badge.textContent = node.config?.clear_login_password ? "Akan dihapus" : "Belum diisi";
          }
        }
        $("btn-ins-clear-pw")?.classList.toggle("hidden", !(hasSavedPw || hasPendingPw));
      }
    } else if (node.node_type === "folder") {
      $("ins-path").value = node.config?.path || "";
      $("ins-path").classList.toggle("field-invalid", !String(node.config?.path || "").trim());
      renderFolderPresets();
    } else if (node.node_type === "skill") {
      $("ins-skill").value = node.skill || "/pdf";
      $("ins-title").value = node.config?.title || "";
    }
  }

  async function renderFolderPresets() {
    if (!state.folderPresets.length) {
      try {
        const r = await api("/api/presets/folders");
        state.folderPresets = r.folders || [];
      } catch (_) {}
    }
    const box = $("ins-folder-presets");
    box.innerHTML = state.folderPresets.slice(0, 4).map((p) => `<button class="preset-chip" type="button" data-preset-path="${esc(p.path)}">${esc(p.label)}</button>`).join("");
    box.querySelectorAll("[data-preset-path]").forEach((b) => {
      b.onclick = () => {
        const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
        if (!node) return;
        node.config = node.config || {};
        node.config.path = b.dataset.presetPath;
        $("ins-path").value = node.config.path;
        renderCanvas();
      };
    });
  }

  function bindInspector() {
    const sync = (fn) => () => {
      const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
      if (!node) return;
      fn(node);
      renderCanvas();
    };
    $("ins-label").oninput = sync((n) => { n.label = $("ins-label").value; });
    $("ins-prompt").oninput = sync((n) => {
      n.prompt = $("ins-prompt").value.slice(0, 250);
      $("ins-prompt-count").textContent = `${n.prompt.length}/250`;
      $("ins-prompt").classList.toggle("field-invalid", !n.prompt.trim());
      if (n.prompt.trim() && state.invalidNodeIds && state.invalidNodeIds[n.nd_id]) {
        const missingUrl = n.node_type === "url" && !String(n.config?.url || "").trim();
        const missingPath = n.node_type === "folder" && !String(n.config?.path || "").trim();
        if (!missingUrl && !missingPath) delete state.invalidNodeIds[n.nd_id];
      }
    });
    $("ins-url").oninput = sync((n) => {
      n.config = n.config || {};
      n.config.url = $("ins-url").value;
      $("ins-url").classList.toggle("field-invalid", !n.config.url.trim());
    });
    $("ins-profile").onchange = safe(async () => {
      const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
      if (!node) return;
      const val = $("ins-profile").value;
      const extMatch = val.match(/^(chrome|edge|brave):(.+)$/);
      if (extMatch) {
        const browser = extMatch[1];
        const dirName = extMatch[2];
        const cp = state.chromeProfiles.find((p) => p.id === dirName && String(p.browser || p.source || "chrome").toLowerCase() === browser);
        const email = cp?.email || dirName;
        const impRes = await importExternalProfile(browser, dirName, email);
        node.config = node.config || {};
        if (impRes.ok && impRes.profile) {
          node.config.profile_id = impRes.profile.id;
          node.config.profile_label = impRes.profile.email || impRes.profile.name;
          if (!String(node.config.login_email || "").trim() && String(impRes.profile.email || "").includes("@")) {
            node.config.login_email = impRes.profile.email;
            if ($("ins-login-email")) $("ins-login-email").value = impRes.profile.email;
          }
          $("ins-profile").value = impRes.profile.id;
        } else {
          $("ins-profile").value = node.config?.profile_id || "";
        }
        renderCanvas();
        return;
      }
      node.config = node.config || {};
      node.config.profile_id = val;
      const prof = state.egoProfiles.find((p) => p.id === val);
      node.config.profile_label = prof ? (prof.email || prof.name) : "";
      if (!String(node.config.login_email || "").trim() && prof?.email && String(prof.email).includes("@")) {
        node.config.login_email = prof.email;
        if ($("ins-login-email")) $("ins-login-email").value = prof.email;
      }
      renderCanvas();
    });
    $("ins-login-email")?.addEventListener("input", sync((n) => {
      n.config = n.config || {};
      n.config.login_email = $("ins-login-email").value.trim();
    }));
    $("ins-login-password")?.addEventListener("input", () => {
      const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
      if (!node) return;
      node.config = node.config || {};
      const pw = $("ins-login-password").value;
      if (pw) {
        node.config.login_password = pw;
        node.config.clear_login_password = false;
      } else {
        delete node.config.login_password;
      }
      const badge = $("ins-login-pw-badge");
      if (badge) {
        badge.classList.remove("saved", "pending");
        if (pw) {
          badge.classList.add("pending");
          badge.textContent = "Siap disimpan (klik Simpan)";
        } else if (node.config.has_login_password && !node.config.clear_login_password) {
          badge.classList.add("saved");
          badge.textContent = "Tersimpan (DPAPI)";
        } else {
          badge.textContent = "Belum diisi";
        }
      }
      $("btn-ins-clear-pw")?.classList.toggle("hidden", Boolean(!pw && (!node.config.has_login_password || node.config.clear_login_password)));
    });
    $("btn-ins-clear-pw")?.addEventListener("click", () => {
      const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
      if (!node) return;
      node.config = node.config || {};
      delete node.config.login_password;
      node.config.clear_login_password = true;
      node.config.has_login_password = false;
      if ($("ins-login-password")) {
        $("ins-login-password").value = "";
        $("ins-login-password").placeholder = "Masukkan password (disembunyikan · enkripsi DPAPI)";
      }
      const badge = $("ins-login-pw-badge");
      if (badge) {
        badge.classList.remove("saved", "pending");
        badge.textContent = "Akan dihapus (klik Simpan)";
      }
      $("btn-ins-clear-pw")?.classList.add("hidden");
      renderCanvas();
      toast("Password akan dihapus saat workflow disimpan.");
    });
    $("ins-space-select")?.addEventListener("change", () => {
      const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
      if (!node) return;
      node.config = node.config || {};
      const sel = $("ins-space-select");
      const inp = $("ins-space");
      const val = sel.value;
      if (val === "__new__") {
        sel.dataset.creating = "1";
        inp.classList.remove("hidden");
        inp.value = "";
        node.config.space = "";
        node.config.space_locked = false;
        inp.focus();
      } else {
        sel.dataset.creating = "0";
        inp.classList.add("hidden");
        inp.value = val;
        node.config.space = val;
        node.config.space_locked = Boolean(val);
      }
      renderSpaceSelect(node);
      renderCanvas();
    });
    $("ins-space").oninput = sync((n) => {
      n.config = n.config || {};
      const cleaned = $("ins-space").value.trim();
      n.config.space = cleaned;
      n.config.space_locked = Boolean(cleaned);
    });
    $("btn-ins-space-refresh")?.addEventListener("click", safe(async () => {
      await loadEgoSpacesForInspector();
      toast(
        state._egoSpacesOk === false
          ? "Ego Lite belum aktif / tidak merespons."
          : `${state.egoSpaces.length} space Ego Lite terdeteksi.`,
        state._egoSpacesOk === false ? "warn" : "ok"
      );
    }));
    $("ins-path").oninput = sync((n) => {
      n.config = n.config || {};
      n.config.path = $("ins-path").value;
      $("ins-path").classList.toggle("field-invalid", !n.config.path.trim());
    });
    $("ins-skill").onchange = sync((n) => { n.skill = $("ins-skill").value; });
    $("ins-title").oninput = sync((n) => { n.config = n.config || {}; n.config.title = $("ins-title").value; });
    $("btn-ins-pick-folder").onclick = safe(async () => {
      const r = await api("/api/pick-folder", { method: "POST", body: {} });
      if (r.status === "success" && r.path) {
        const node = state.currentWf?.nodes.find((n) => n.nd_id === state.selectedNodeId);
        if (node) {
          node.config = node.config || {};
          node.config.path = r.path;
          $("ins-path").value = r.path;
          renderCanvas();
          toast("Folder dipilih. Pastikan folder juga terdaftar di Folder Whitelist Pengaturan.");
        }
      } else if (r.status === "error") {
        toast(r.message || "Gagal memilih folder", true);
      }
    });
    $("btn-ins-delete").onclick = () => {
      const nid = state.selectedNodeId;
      state.currentWf.nodes = state.currentWf.nodes.filter((n) => n.nd_id !== nid);
      state.currentWf.edges = state.currentWf.edges.filter((e) => e.source_nd_id !== nid && e.target_nd_id !== nid);
      state.selectedNodeId = null;
      renderCanvas(); renderInspector();
    };
  }

  function formatProof(proof) {
    if (!proof || typeof proof !== "object" || !Object.keys(proof).length) return "";
    if (proof.kind === "web") return `URL: ${proof.url} (${proof.title || "OK"}${proof.profile_label ? `, akun: ${proof.profile_label}` : ""}${proof.reused_existing ? ", tab reuse" : ""})`;
    if (proof.kind === "file_read") return `File: ${proof.path} (${fmtBytes(proof.size_bytes)})`;
    if (proof.kind === "folder_list") return `Folder: ${proof.path} (${proof.item_count} item)`;
    if (proof.kind === "document") return `Bukti File: ${proof.file_name} (${proof.file_id}, ${fmtBytes(proof.size_bytes)})`;
    if (proof.kind === "whatsapp") return `Bukti WA: ${proof.wa_id} -> ${proof.phone}`;
    if (proof.kind === "llm") return `LLM (${proof.model}, ${proof.output_chars} karakter)`;
    if (proof.kind === "local_passthrough") return `Diteruskan lokal (${proof.output_chars} karakter)`;
    if (proof.kind === "condition_skipped") return `Dilewati: ${proof.reason || "kondisi panah tidak terpenuhi"}`;
    if (proof.kind === "user_skipped") return `Dilewati oleh pengguna`;
    return JSON.stringify(proof);
  }

  async function showWorkflowRuns() {
    if (!state.currentWf?.wf_id) return;
    const res = await api(`/api/workflows/${encodeURIComponent(state.currentWf.wf_id)}/runs`);
    const panel = $("wf-runs-panel");
    panel.classList.remove("hidden");
    const runs = res.runs || [];
    if (runs.length) updateOrchBar(runs[0]);
    $("wf-runs-list").innerHTML = runs.length ? runs.map((r) => `
      <div class="mini-item" style="flex-direction:column;align-items:stretch;margin-bottom:8px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
          <strong><code>${esc(r.run_id)}</code> <span class="${r.status === "success" ? "status-ok" : "status-err"}">${esc(r.status)}</span> <span class="muted" style="font-size:11px;">(Percobaan #${Number(r.attempt_count || 1)})</span></strong>
          <div class="row-gap">
            <span class="sub">${esc(r.updated_at || r.started_at)} • ${r.duration_ms}ms</span>
            <button class="btn btn-xs btn-soft" data-run-detail="${esc(r.run_id)}">Detail / Ulang</button>
          </div>
        </div>
        ${r.current_node_label ? `<div class="sub">${esc(r.current_node_label)}</div>` : ""}
        ${r.error ? `<div class="status-err" style="font-size:12px;">${esc(r.error)}</div>` : ""}
        ${r.fix_hint ? `<div class="fix-box">Saran: ${esc(r.fix_hint)}</div>` : ""}
        <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap;">
          ${(r.steps || []).map((s) => `<span class="status-pill ${s.status === "success" ? "ok" : s.status === "error" ? "warn" : ""}" title="${esc(s.error || s.output_text || "")}">${esc(s.label)}: ${esc(s.status)}</span>`).join("")}
        </div>
      </div>`).join("") : `<div class="muted">Belum ada riwayat run untuk automation ini.</div>`;
    $("wf-runs-list").querySelectorAll("[data-run-detail]").forEach((b) => {
      b.onclick = safe(() => openRunDetail(b.dataset.runDetail));
    });
  }

  async function openRunDetail(runId) {
    const res = await api(`/api/runs/${encodeURIComponent(runId)}`);
    const r = res.run;
    if (!r) return toast("Riwayat run tidak ditemukan.", true);
    state.detailRunId = r.run_id;
    $("run-detail-modal").classList.remove("hidden");
    $("rd-title").textContent = `${r.workflow_name || "Automation"} — ${r.run_id}`;
    $("rd-meta").textContent = `Status: ${r.status} • Percobaan #${Number(r.attempt_count || 1)} • ${Number(r.completed_nodes || 0)}/${Number(r.total_nodes || 0)} node selesai • req: ${r.req_id || "-"}`;
    const banner = $("rd-banner");
    if (r.error || r.fix_hint) {
      banner.className = "fix-box";
      banner.innerHTML = (r.error ? `<div class="status-err" style="margin-bottom:4px;">${esc(r.error)}</div>` : "") + (r.fix_hint ? `<div><strong>Saran Perbaikan:</strong> ${esc(r.fix_hint)}</div>` : "");
    } else {
      banner.className = "hidden";
      banner.innerHTML = "";
    }
    $("btn-rd-trace").onclick = safe(() => { $("run-detail-modal").classList.add("hidden"); jumpToTrace(r.req_id || r.run_id); });
    $("btn-rd-resume").onclick = safe(() => triggerRetryRun(r.run_id, ""));
    $("rd-steps").innerHTML = (r.steps || []).map((s) => {
      const proofTxt = formatProof(s.proof);
      return `<div class="step-card ${esc(s.status)}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
          <div><strong>Node #${s.step_order || "-"}: ${esc(s.label)}</strong> <span class="tag">${esc(s.node_type)}</span> <span class="muted" style="font-size:11px;">(${esc(s.status)} · coba ${Number(s.attempt_count || 1)}× · ${s.duration_ms}ms)</span></div>
          <div class="row-gap">
            <button class="btn btn-xs btn-soft" data-retry-nd="${esc(s.nd_id)}">Ulang</button>
            <button class="btn btn-xs btn-soft" data-skip-nd="${esc(s.nd_id)}" title="Lewati node sulit ini & lanjutkan berikutnya">Lewati</button>
          </div>
        </div>
        ${proofTxt ? `<div class="proof-box">${esc(proofTxt)}</div>` : ""}
        ${s.error ? `<div class="status-err" style="font-size:12px;margin-top:5px;">Penyebab: ${esc(s.error)}</div>` : ""}
        ${s.fix_hint ? `<div class="fix-box">Saran: ${esc(s.fix_hint)}</div>` : ""}
      </div>`;
    }).join("");
    $("rd-steps").querySelectorAll("[data-retry-nd]").forEach((b) => {
      b.onclick = safe(() => triggerRetryRun(r.run_id, b.dataset.retryNd));
    });
    $("rd-steps").querySelectorAll("[data-skip-nd]").forEach((b) => {
      b.onclick = safe(() => triggerRetryRun(r.run_id, "", b.dataset.skipNd));
    });
  }

  async function triggerRetryRun(runId, fromNode, skipNode = "") {
    toast(skipNode ? "Melewati node & melanjutkan..." : "Mengulang di riwayat run yang sama...");
    const res = await api(`/api/runs/${encodeURIComponent(runId)}/retry`, { method: "POST", body: { from_node: fromNode, skip_node: skipNode, sync: true } });
    toast(res.status === "success" ? `Berhasil! (${runId} di-upgrade)` : res.status === "paused" ? (res.ask_user || "Dijeda.") : (res.error || res.status), res.status === "error");
    await openRunDetail(runId);
    await showWorkflowRuns();
  }

  // --- 3. EGO LITE & SPACES ---
  async function loadEgoSpaces() {
    loadEgoProfiles();
    loadRegistryAccounts();
    const res = await api("/api/ego/spaces");
    const wrap = $("ego-spaces-list");
    if (res.status !== "success") {
      wrap.innerHTML = `<div class="muted">${esc(res.message || "Gagal memuat spaces.")}</div>`;
      return;
    }
    const rows = res.spaces || [];
    if (!rows.length) {
      wrap.innerHTML = `<div class="muted" style="padding:18px 0;">Belum ada space Ego Lite aktif. Pastikan Ego Lite sedang berjalan lalu klik <strong>Refresh Spaces</strong>.</div>`;
      return;
    }
    wrap.innerHTML = `<table><thead><tr><th>Index</th><th>ID</th><th>Nama</th><th>Pemilik</th><th>Tab Terbaru</th><th>Aksi</th></tr></thead><tbody>` +
      rows.map((s) => `<tr>
        <td><strong>#${s.index}</strong></td>
        <td><code>${esc(s.id)}</code></td>
        <td>${esc(s.name || "(tanpa nama)")}</td>
        <td>${esc(s.ownership)}</td>
        <td>${esc((s.recentTabTitles || []).slice(0, 2).join(" • ") || "-")}</td>
        <td class="row-gap">
          <button class="btn btn-xs btn-soft" data-ego-focus="${esc(s.name || String(s.id))}">Fokus</button>
          <button class="btn btn-xs btn-soft" data-ego-shot="${esc(s.name || String(s.id))}">Screenshot</button>
          <button class="btn btn-xs btn-danger" data-ego-close="${esc(s.name || String(s.id))}">Tutup</button>
        </td>
      </tr>`).join("") + `</tbody></table>`;
    wrap.querySelectorAll("[data-ego-focus]").forEach((b) => {
      b.onclick = async () => { await api("/api/ego/focus", { method: "POST", body: { space: b.dataset.egoFocus } }); toast("Space difokuskan di layar."); };
    });
    wrap.querySelectorAll("[data-ego-shot]").forEach((b) => {
      b.onclick = async () => { const r = await api("/api/ego/screenshot", { method: "POST", body: { space: b.dataset.egoShot } }); toast(r.status === "success" ? `Screenshot tersimpan (${r.file_id})` : r.message, r.status !== "success"); };
    });
    wrap.querySelectorAll("[data-ego-close]").forEach((b) => {
      b.onclick = async () => {
        const sp = b.dataset.egoClose;
        let r = await api("/api/ego/close", { method: "POST", body: { space: sp, confirm_close_user_tabs: false } });
        if (r.status === "confirmation_required") {
          if (!confirm(`${r.message}\n\nTutup space '${sp}' sekarang?`)) return;
          r = await api("/api/ego/close", { method: "POST", body: { space: sp, confirm_close_user_tabs: true } });
        }
        toast(r.status === "success" ? "Space ditutup." : (r.message || r.status), r.status === "error");
        loadEgoSpaces();
      };
    });
  }

  // --- 4. FILE & OUTPUT (FTS5) ---
  async function loadFiles() {
    const q = $("file-search-input").value.trim();
    const res = await api(`/api/files?q=${encodeURIComponent(q)}&category=${encodeURIComponent(state.fileCat)}`);
    const files = res.files || [];
    const cnt = $("file-match-count");
    if (cnt) cnt.textContent = `${files.length} file`;
    $("files-table-wrap").innerHTML = files.length
      ? `<table><thead><tr><th>Nama File</th><th>ID</th><th>Kategori</th><th>Ukuran</th><th>Diubah</th><th>Aksi</th></tr></thead><tbody>` +
        files.map((f) => `<tr>
          <td><strong>${esc(f.name)}</strong>${f.exists === false ? ' <span class="status-err" style="font-size:11px;">(hilang)</span>' : ""}</td>
          <td><code class="trace-link" data-f-trace="${esc(f.file_id)}">${esc(f.file_id)}</code></td>
          <td>${esc(f.category)}</td>
          <td>${fmtBytes(f.size_bytes)}</td>
          <td>${esc(f.updated_at)}</td>
          <td class="row-gap">
            <button class="btn btn-xs btn-soft" data-f-open="${esc(f.file_id)}">Buka</button>
            <button class="btn btn-xs btn-soft" data-f-reveal="${esc(f.file_id)}">Folder</button>
            <button class="btn btn-xs btn-soft" data-f-wa="${esc(f.file_id)}">Kirim WA</button>
            <button class="btn btn-xs btn-danger btn-gap-sep" data-f-del="${esc(f.file_id)}">Hapus</button>
          </td>
        </tr>`).join("") + `</tbody></table>`
      : `<div class="muted" style="padding:18px 0;display:flex;align-items:center;gap:10px;"><span>Tidak ada file yang cocok dengan filter saat ini.</span><button class="btn btn-xs btn-soft" id="btn-file-reset-filter">Reset Filter</button></div>`;
    $("btn-file-reset-filter")?.addEventListener("click", () => {
      $("file-search-input").value = "";
      state.fileCat = "all";
      document.querySelectorAll("#file-cat-chips .chip").forEach((x) => x.classList.toggle("active", x.dataset.cat === "all"));
      loadFiles();
    });
    $("files-table-wrap").querySelectorAll("[data-f-trace]").forEach((el) => { el.onclick = safe(() => jumpToTrace(el.dataset.fTrace)); });
    $("files-table-wrap").querySelectorAll("[data-f-open]").forEach((b) => { b.onclick = safe(() => api("/api/files/open", { method: "POST", body: { file_id: b.dataset.fOpen } })); });
    $("files-table-wrap").querySelectorAll("[data-f-reveal]").forEach((b) => { b.onclick = safe(() => api("/api/files/open", { method: "POST", body: { file_id: b.dataset.fReveal, reveal: true } })); });
    $("files-table-wrap").querySelectorAll("[data-f-wa]").forEach((b) => {
      b.onclick = async () => {
        const r = await api("/api/wa/send", { method: "POST", body: { file_id: b.dataset.fWa, caption: "File dari XiaoDesk Desktop." } });
        toast(r.status === "success" ? `Terkirim ke WA (${r.wa_id})` : r.message, r.status !== "success");
      };
    });
    $("files-table-wrap").querySelectorAll("[data-f-del]").forEach((b) => {
      b.onclick = async () => {
        if (!confirm("Hapus file ini dari Output & indeks SQLite?")) return;
        await api("/api/files/delete", { method: "POST", body: { file_id: b.dataset.fDel, confirm: true } });
        toast("File dihapus.");
        loadFiles();
      };
    });
  }

  // --- 5. WHATSAPP ---
  function renderWaCountdown() {
    const qrTimer = $("wa-qr-timer");
    const codeTimer = $("wa-code-timer");
    if (!qrTimer || !codeTimer) return;
    const st = state.waStateStatus;
    const exp = Number(state.waExpiresAt || 0);
    if (!exp || (st !== "qr" && st !== "pairing")) {
      qrTimer.classList.add("hidden");
      codeTimer.classList.add("hidden");
      return;
    }
    const remSec = Math.max(0, Math.ceil((exp - Date.now()) / 1000));
    const mm = String(Math.floor(remSec / 60)).padStart(2, "0");
    const ss = String(remSec % 60).padStart(2, "0");
    const activeEl = st === "qr" ? qrTimer : codeTimer;
    const otherEl = st === "qr" ? codeTimer : qrTimer;
    otherEl.classList.add("hidden");
    activeEl.classList.remove("hidden", "warn", "expired");
    if (remSec <= 0) {
      activeEl.classList.add("expired");
      activeEl.textContent = st === "qr" ? "QR kedaluwarsa — tunggu QR baru / klik Mulai Pair QR" : "Kode kedaluwarsa — klik Minta Pairing Code lagi";
    } else {
      if (remSec <= 15) activeEl.classList.add("warn");
      activeEl.textContent = `Berlaku ${mm}:${ss} (${remSec} detik)`;
    }
  }

  async function loadWhatsApp() {
    const res = await api("/api/wa/status");
    const wa = res.wa || {};
    state.waStateStatus = wa.status || "disconnected";
    state.waExpiresAt = Number(wa.expires_at || 0);
    updateWaDot(wa.status);
    const pill = $("wa-status-pill");
    const waLabel = wa.status === "connected" ? `Terhubung (${wa.phone})` : (WA_LABELS[wa.status] || "Terputus");
    pill.textContent = waLabel;
    pill.className = "status-pill" + (wa.status === "connected" ? " ok" : (wa.status === "qr" || wa.status === "pairing" || wa.status === "connecting") ? " warn" : "");

    if (wa.status === "qr" && wa.qr_data_url) {
      $("wa-qr-box").innerHTML = `<img src="${wa.qr_data_url}" alt="WhatsApp QR" />`;
    } else if (wa.status === "connected") {
      $("wa-qr-box").innerHTML = `<div><strong style="color:var(--ok);">Terhubung</strong><br/>${esc(wa.phone)}</div>`;
      $("wa-pair-code-box").classList.add("hidden");
    } else if (wa.status === "connecting") {
      $("wa-qr-box").innerHTML = `<div>Menghubungkan ke WhatsApp...</div>`;
    } else if (wa.status === "expired") {
      $("wa-qr-box").innerHTML = `<div>QR kedaluwarsa.<br/>Klik <strong>Mulai Pair QR</strong> untuk buat baru.</div>`;
      $("wa-pair-code-box").classList.add("hidden");
    } else if (wa.status === "disconnected" || wa.status === "error") {
      $("wa-qr-box").innerHTML = `<div>Klik <strong>Mulai Pair QR</strong> lalu scan dari HP → WhatsApp → Perangkat Tertaut.</div>`;
      $("wa-pair-code-box").classList.add("hidden");
    }

    if (wa.status === "pairing" && wa.pairing_code) {
      $("wa-pair-code-box").textContent = wa.pairing_code;
      $("wa-pair-code-box").classList.remove("hidden");
    }
    renderWaCountdown();
    const isWaConn = wa.status === "connected";
    if ($("wa-file-select")) $("wa-file-select").disabled = !isWaConn;
    if ($("btn-wa-send-file")) $("btn-wa-send-file").disabled = !isWaConn;
    if ($("btn-wa-test")) $("btn-wa-test").disabled = !isWaConn;
    if ($("btn-wa-disconnect")) $("btn-wa-disconnect").disabled = !isWaConn && wa.status !== "qr" && wa.status !== "pairing";
    if ($("wa-send-hint")) $("wa-send-hint").classList.toggle("hidden", isWaConn);
    $("wa-msg").textContent = wa.last_error || (wa.available === false ? "Baileys tidak tersedia." : "");
    api("/api/files").then((fr) => {
      const sel = $("wa-file-select");
      const prev = sel.value;
      const list = (fr.files || []).filter((f) => f.exists !== false).slice(0, 40);
      sel.innerHTML = `<option value="">Pilih file dari Output...</option>` +
        list.map((f) => `<option value="${esc(f.file_id)}">${esc(f.name)} (${fmtBytes(f.size_bytes)})</option>`).join("");
      if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
    }).catch(() => {});
    const dels = res.deliveries || [];
    $("wa-deliveries-wrap").innerHTML = dels.length
      ? `<table><thead><tr><th>WA ID</th><th>Jenis</th><th>Status</th><th>Caption</th><th>Waktu</th></tr></thead><tbody>` +
        dels.map((d) => `<tr><td><code>${esc(d.wa_id)}</code></td><td>${esc(d.kind)}</td><td class="${d.status === "sent" ? "status-ok" : "status-err"}">${esc(d.status)}</td><td>${esc(d.caption)}</td><td>${esc(d.created_at)}</td></tr>`).join("") + `</tbody></table>`
      : `<div class="muted">Belum ada pengiriman output WA.</div>`;
  }

  async function openLogDetail(kind, row) {
    const modal = $("log-detail-modal");
    if (!modal) return;
    const isTool = kind === "tool";
    const title = isTool ? `${row.tool_name} (${row.status})` : `${row.method} ${row.path} (${row.status_code})`;
    const tid = row.req_id || row.run_id || row.log_id || "";
    $("ld-title").textContent = title;
    $("ld-meta").textContent = `${row.created_at || ""} · ${row.duration_ms || 0}ms${row.req_id ? ` · ${row.req_id}` : ""}${row.run_id ? ` · ${row.run_id}` : ""}`;
    const bodyText = JSON.stringify(row, null, 2);
    state.lastLogDetailText = bodyText;
    $("ld-body").textContent = bodyText;
    const tw = $("ld-trace-wrap");
    tw.classList.add("hidden");
    modal.classList.remove("hidden");
    if (tid && !tid.startsWith("cli_")) {
      const tr = await api(`/api/trace?id=${encodeURIComponent(tid)}`).catch(() => null);
      if (tr?.found) {
        $("ld-trace-body").textContent = JSON.stringify({ runs: tr.runs, steps: tr.steps, files: tr.files, wa_deliveries: tr.wa_deliveries }, null, 2);
        tw.classList.remove("hidden");
      }
    }
  }

  // --- 6. MEMORY & TRACE ID ---
  async function loadMemoryLogs(force = false) {
    if (state.logPaused && !force) return;
    const onlyFailed = $("log-only-failed").checked ? "1" : "0";
    const [logsRes, memRes] = await Promise.all([api(`/api/logs?failed=${onlyFailed}`), api("/api/memory")]);
    const tlogs = logsRes.tool_logs || [];
    const rlogs = logsRes.request_logs || [];
    const rowsData = [];
    state.lastLogsText = tlogs.map((l) => `[${l.created_at}] ${l.log_id} req=${l.req_id} ${l.tool_name} ${l.status} ${l.duration_ms}ms ${l.error || l.summary}`).join("\n");
    const toolHtml = tlogs.slice(0, 50).map((l) => {
      const idx = rowsData.push({ kind: "tool", row: l }) - 1;
      return `<tr class="log-row-clickable" data-log-idx="${idx}"><td>${esc(l.created_at)}</td><td><code class="trace-link" data-trace-id="${esc(l.req_id || l.log_id)}">${esc(l.req_id || (l.run_id === "cli_xiaozhi" ? "CLI/Suara" : l.log_id))}</code></td><td>${esc(l.tool_name)}</td><td class="${l.status === "ok" ? "status-ok" : "status-err"}">${esc(l.status)}</td><td>${l.duration_ms}ms</td><td>${esc((l.error || l.summary || "").slice(0, 90))}</td><td><button class="btn btn-xs btn-soft" data-log-open="${idx}" type="button">Detail</button></td></tr>`;
    }).join("");
    const reqHtml = rlogs.slice(0, 30).map((r) => {
      const idx = rowsData.push({ kind: "req", row: r }) - 1;
      return `<tr class="log-row-clickable" data-log-idx="${idx}"><td>${esc(r.created_at)}</td><td><code class="trace-link" data-trace-id="${esc(r.req_id)}">${esc(r.req_id)}</code></td><td>${esc(r.method)} ${esc(r.path)}</td><td class="${r.ok ? "status-ok" : "status-err"}">${r.status_code}</td><td>${r.duration_ms}ms</td><td>${esc((r.error || "").slice(0, 90))}</td><td><button class="btn btn-xs btn-soft" data-log-open="${idx}" type="button">Detail</button></td></tr>`;
    }).join("");
    $("mem-logs-wrap").innerHTML = (tlogs.length || rlogs.length)
      ? `<table><thead><tr><th>Waktu</th><th>ID / Sumber</th><th>Aksi / Tool</th><th>Status</th><th>Durasi</th><th>Ringkasan</th><th>Aksi</th></tr></thead><tbody>${toolHtml}${reqHtml}</tbody></table>`
      : `<div class="muted">Belum ada log.</div>`;
    $("mem-logs-wrap").querySelectorAll("[data-trace-id]").forEach((el) => {
      el.onclick = (ev) => { ev.stopPropagation(); jumpToTrace(el.dataset.traceId).catch(() => {}); };
    });
    $("mem-logs-wrap").querySelectorAll("[data-log-idx]").forEach((tr) => {
      tr.onclick = safe(() => { const d = rowsData[Number(tr.dataset.logIdx)]; if (d) openLogDetail(d.kind, d.row); });
    });
    $("mem-logs-wrap").querySelectorAll("[data-log-open]").forEach((btn) => {
      btn.onclick = (ev) => { ev.stopPropagation(); const d = rowsData[Number(btn.dataset.logOpen)]; if (d) openLogDetail(d.kind, d.row).catch(() => {}); };
    });
    const notes = memRes.brief?.recent_notes || [];
    $("mem-notes-wrap").innerHTML = notes.length
      ? notes.map((n) => `<div class="mini-item"><div><div class="name">${esc(n.title)}</div><div class="sub">${esc(n.path)} • ${esc(n.updated)}</div></div></div>`).join("")
      : `<div class="muted">Belum ada catatan sesi di Obsidian vault.</div>`;
    $("mem-habits-pre").textContent = memRes.habits_md || "(belum ada data kebiasaan)";
    $("mem-lessons-pre").textContent = memRes.lessons_md || "(belum ada pelajaran otomatis)";
  }

  // --- 6b. LOG PERCAKAPAN (AI <-> XiaoDesk & Proses Balik Layar) ---
  async function loadChatLogs(force = false) {
    if (state.chatLogPaused && !force) return;
    const q = ($("chatlog-search-input")?.value || "").trim();
    const res = await api(`/api/conversation-logs?category=${encodeURIComponent(state.chatLogCat)}&q=${encodeURIComponent(q)}&limit=150`);
    const items = res.items || [];
    const cnt = $("chatlog-count");
    if (cnt) cnt.textContent = `${items.length} baris`;
    state.lastChatLogText = items.map((it) => {
      const head = `[${it.created_at}] [${it.actor}/${it.category}] [${it.status}] ${it.title}${it.duration_ms ? ` (${it.duration_ms}ms)` : ""}${it.run_id ? ` run=${it.run_id}` : ""}${it.req_id ? ` req=${it.req_id}` : ""}`;
      return it.detail ? `${head}\n  ${it.detail.replace(/\n/g, "\n  ")}` : head;
    }).join("\n\n");
    const box = $("chatlog-list");
    if (!box) return;
    if (!items.length) {
      box.innerHTML = `<div class="muted" style="padding:20px 0;">Belum ada log percakapan yang cocok. Saat XiaoZhi (MCP) atau Automation berjalan, semua percakapan &amp; proses di balik layar otomatis tampil di sini.</div>`;
      return;
    }
    box.innerHTML = items.map((it) => {
      const stCls = it.status === "confirmed" ? "st-confirmed" : it.status === "ok" ? "st-ok" : it.status === "warn" ? "st-warn" : it.status === "error" ? "st-error" : "";
      const actorCls = it.actor === "wa" ? "wa" : it.actor === "engine" ? "engine" : "";
      const traceId = it.run_id || it.req_id || "";
      return `<div class="chatlog-item ${stCls}">
        <div class="chatlog-head">
          <span class="chatlog-actor ${actorCls}">${esc(it.actor)} · ${esc(it.category)}</span>
          <span class="chatlog-title">${esc(it.title)}</span>
          <span class="chatlog-meta">${traceId ? `<span class="trace-link" data-cl-trace="${esc(traceId)}">${esc(traceId)}</span> · ` : ""}${it.duration_ms ? `${it.duration_ms}ms · ` : ""}${esc(it.created_at)}</span>
        </div>
        ${it.detail ? `<pre class="chatlog-detail">${esc(it.detail)}</pre>` : ""}
      </div>`;
    }).join("");
    box.querySelectorAll("[data-cl-trace]").forEach((el) => {
      el.onclick = safe(() => jumpToTrace(el.dataset.clTrace));
    });
  }

  // --- 7. STORAGE & PERFORMANCE (SVG Charts) ---
  const COLORS = ["#7C3AED", "#A78BFA", "#10B981", "#3B82F6", "#F59E0B", "#EC4899", "#6366F1", "#14B8A6", "#F97316", "#64748B", "#0EA5E9"];

  async function loadStorage() {
    const rep = await api("/api/storage");
    const rt = rep.runtime;
    updateSidebarRuntime(rt);
    $("st-cpu").textContent = `${rt.cpu_system_pct}%`;
    $("st-cpu-app").textContent = `App: ${rt.cpu_app_pct}%`;
    $("st-ram").textContent = `${rt.ram_used_pct}%`;
    $("st-ram-app").textContent = `XiaoDesk: ${fmtBytes(rt.ram_app_bytes)} / ${fmtBytes(rt.ram_total_bytes)}`;
    $("st-disk-free").textContent = fmtBytes(rt.disk_free_bytes);
    $("st-disk-total").textContent = `Total ${fmtBytes(rt.disk_total_bytes)} (${rt.disk_used_pct}% terpakai)`;
    $("st-xd-total").textContent = fmtBytes(rep.xiaodesk_total_bytes);
    $("st-ego-size").textContent = `Folder Ego Lite: ${fmtBytes(rep.ego_profile_bytes)}`;
    $("st-impact-text").textContent = rep.impact_note;
    const banner = $("st-impact-banner");
    if (banner) {
      banner.classList.remove("ok", "warn", "err");
      const sev = (rt.disk_used_pct >= 92 || rt.ram_used_pct >= 90) ? "err" : (rt.disk_used_pct >= 80 || rt.ram_used_pct >= 80) ? "warn" : "ok";
      banner.classList.add(sev);
    }

    // Donut SVG
    const cats = (rep.categories || []).filter((c) => c.bytes > 0);
    const total = Math.max(1, cats.reduce((a, b) => a + b.bytes, 0));
    const R = 74, C = 2 * Math.PI * R;
    let offset = 0;
    const arcs = cats.map((c, idx) => {
      const frac = c.bytes / total;
      const dash = frac * C;
      const col = COLORS[idx % COLORS.length];
      const el = `<circle cx="110" cy="110" r="${R}" fill="none" stroke="${col}" stroke-width="26" stroke-dasharray="${dash} ${C - dash}" stroke-dashoffset="${-offset}" transform="rotate(-90 110 110)" />`;
      offset += dash;
      return el;
    }).join("");
    $("st-donut-svg").innerHTML =
      `<circle cx="110" cy="110" r="${R}" fill="none" stroke="#F1EEF9" stroke-width="26" />` + arcs +
      `<text x="110" y="106" text-anchor="middle" font-size="14" font-weight="800" fill="#1E1B4B">${fmtBytes(rep.xiaodesk_total_bytes)}</text>` +
      `<text x="110" y="124" text-anchor="middle" font-size="10.5" fill="#6B7280">Total XiaoDesk</text>`;
    $("st-donut-legend").innerHTML = cats.length
      ? cats.map((c, idx) => `<div class="legend-row"><span class="legend-dot" style="background:${COLORS[idx % COLORS.length]}"></span><span>${esc(c.name)}</span><span class="legend-val">${fmtBytes(c.bytes)}</span></div>`).join("")
      : `<div class="muted">Belum ada file tersimpan.</div>`;

    // Line SVG (CPU & RAM history)
    renderRuntimeLineChart(rt);

    const tops = rep.top_file_types || [];
    const maxCnt = Math.max(1, ...tops.map((t) => t.count));
    $("st-top-types").innerHTML = tops.length
      ? tops.map((t) => `<div><div style="display:flex;justify-content:space-between;font-size:12px;"><strong>${esc(t.ext)}</strong><span>${t.count} file • ${fmtBytes(t.bytes)}</span></div><div class="bar-track"><div class="bar-fill" style="width:${(t.count / maxCnt) * 100}%"></div></div></div>`).join("")
      : `<div class="muted">Belum ada file.</div>`;

    const largest = rep.largest_files || [];
    $("st-largest-wrap").innerHTML = largest.length
      ? `<table><thead><tr><th>File</th><th>Ukuran</th></tr></thead><tbody>` +
        largest.map((f) => `<tr><td>${esc(f.rel_path)}</td><td><strong>${fmtBytes(f.size_bytes)}</strong></td></tr>`).join("") + `</tbody></table>`
      : `<div class="muted">Kosong.</div>`;
  }

  // --- 8. SETTINGS ---
  async function loadSettings() {
    const s = await api("/api/settings");
    $("set-mcp-preview").textContent = s.mcp_configured ? s.mcp_preview : "Belum diisi / telah terhapus";
    $("set-whitelist").value = (s.folder_whitelist || []).join("\n");
    $("set-autostart").checked = !!s.autostart_enabled;
    $("set-tray").checked = !!s.minimize_to_tray;
    $("set-llm-url").value = s.llm_base_url || "";
    $("set-llm-model").value = s.llm_model || "";
    $("set-llm-set").textContent = s.llm_api_key_set ? `(tersimpan: ${s.llm_api_key_preview})` : "(opsional)";
    if ($("set-auto-ai-mode")) {
      $("set-auto-ai-mode").value = s.automation_ai_mode || "auto";
    }
    const ex = s.automation_executor || {};
    const agyBadge = $("set-agy-badge");
    const agyHint = $("set-agy-path-hint");
    if (agyBadge) {
      if (ex.agy_installed && ex.opencode_installed) {
        agyBadge.textContent = "agy & OpenCode Siap";
        agyBadge.className = "status-pill ok";
      } else if (ex.agy_installed) {
        agyBadge.textContent = "Antigravity CLI Siap";
        agyBadge.className = "status-pill ok";
      } else if (ex.opencode_installed) {
        agyBadge.textContent = "OpenCode CLI Siap";
        agyBadge.className = "status-pill ok";
      } else {
        agyBadge.textContent = "CLI Belum Terdeteksi";
        agyBadge.className = "status-pill";
      }
    }
    if (agyHint) {
      const parts = [];
      parts.push(ex.agy_installed ? `Antigravity: ${ex.agy_path}` : "Antigravity: belum terdeteksi");
      parts.push(ex.opencode_installed ? `OpenCode: ${ex.opencode_path}` : "OpenCode: belum terdeteksi");
      agyHint.textContent = `${parts.join(" · ")} · Eksekutor aktif: ${ex.active || "off"}`;
    }
    const enabled = new Set(s.enabled_namespaces || []);
    $("set-ns-grid").innerHTML = (s.all_namespaces || []).map((ns) =>
      `<label><input type="checkbox" data-ns="${esc(ns)}" ${enabled.has(ns) ? "checked" : ""} /> <code>${esc(ns)}</code></label>`
    ).join("");
  }

  // --- 10. DOKUMENTASI & LIVE STATUS ---
  async function loadDocs() {
    const [ov, spRes] = await Promise.all([
      api("/api/overview"),
      api("/api/ego/spaces").catch(() => null),
    ]);
    state.overview = ov;
    if ($("docs-prompt-box")) {
      $("docs-prompt-box").textContent = ov.xiaozhi_prompt || "";
    }
    const mcpState = ov.mcp_bridge?.state || (ov.mcp_configured ? "disconnected" : "unconfigured");
    const mcpBadge = $("docs-st-mcp");
    if (mcpBadge) {
      mcpBadge.className = `badge ${mcpState === "connected" ? "ok" : ov.mcp_configured ? "err" : "warn"}`;
      mcpBadge.textContent = ov.mcp_configured ? (MCP_LABELS[mcpState] || mcpState) : "Belum Diisi";
    }
    if ($("docs-det-mcp")) {
      const nsCnt = Object.keys(ov.namespaces || {}).length;
      $("docs-det-mcp").textContent = ov.mcp_configured
        ? `${ov.mcp_preview || ""} · ${ov.total_tools || 0} tools (${nsCnt} namespace)`
        : "Endpoint xiaozhi.me belum disimpan. Klik 'Pengaturan MCP' lalu tempel URL Endpoint.";
    }

    const egoInstalled = Boolean(ov.ego_cli_found || ov.ego_gui_found);
    const spacesList = spRes?.spaces || [];
    const egoBadge = $("docs-st-ego");
    if (egoBadge) {
      egoBadge.className = `badge ${egoInstalled && spRes?.status === "success" ? "ok" : egoInstalled ? "warn" : "err"}`;
      egoBadge.textContent = !egoInstalled
        ? "Belum Terpasang"
        : spRes?.status === "success"
        ? `Siap (${spacesList.length} Space)`
        : "Terpasang (Standby)";
    }
    if ($("docs-det-ego")) {
      $("docs-det-ego").innerHTML = !egoInstalled
        ? `Ego Lite belum ditemukan. Unduh di <a href="${esc(ov.ego_download_url || "https://lite.ego.app/download")}" target="_blank" rel="noopener">lite.ego.app/download</a>.`
        : spRes?.status === "success"
        ? `Browser siap digunakan (${spacesList.length} space aktif${spacesList[0]?.name ? `: <code>${esc(spacesList[0].name)}</code>` : ""}).`
        : "Aplikasi Ego Lite terpasang di PC. Klik 'Buka / Fokus Browser' untuk mengaktifkan space.";
    }

    const wa = ov.wa || {};
    const waBadge = $("docs-st-wa");
    if (waBadge) {
      waBadge.className = `badge ${wa.status === "connected" ? "ok" : "warn"}`;
      waBadge.textContent = WA_LABELS[wa.status] || wa.status || "Terputus";
    }
    if ($("docs-det-wa")) {
      $("docs-det-wa").textContent = wa.status === "connected"
        ? `Terhubung ke ${wa.phone || "nomor WhatsApp"} (siap kirim laporan & lampiran).`
        : "Belum terhubung. Buka tab WhatsApp untuk scan QR atau masukkan Pairing Code 8 digit.";
    }

    const offBadge = $("docs-st-office");
    if (offBadge) {
      offBadge.className = `badge ${ov.officecli_found ? "ok" : "warn"}`;
      offBadge.textContent = ov.officecli_found ? "OfficeCLI Siap" : "Mode Fallback";
    }
    if ($("docs-det-office")) {
      const w = ov.worker || {};
      $("docs-det-office").textContent = `${ov.officecli_found ? "OfficeCLI aktif (.docx/.xlsx/.pptx)" : "Memakai Python OOXML fallback"} · Worker PID ${w.pid || "-"} (${w.mode || "-"})`;
    }
  }

  // --- Events ---
  function init() {
    document.querySelectorAll("#sidebar-nav .nav-item").forEach((b) => { b.onclick = () => switchView(b.dataset.view); });
    document.querySelectorAll("[data-jump]").forEach((b) => { b.onclick = () => switchView(b.dataset.jump); });
    $("btn-refresh-top").onclick = () => loadViewData(state.view);
    $("btn-app-update").onclick = safe(async () => {
      const inf = state.updateInfo || {};
      if (!confirm(`Update XiaoDesk sekarang ke v${inf.latest_version || "terbaru"} (${inf.behind_count || 0} pembaruan)?\n${inf.latest_message || ""}`)) return;
      toast("Mengunduh & memasang update...");
      const r = await api("/api/update/apply", { method: "POST", body: { confirm: true } });
      toast(r.message || "Update selesai.", r.status !== "success");
      if (r.status === "success") $("btn-app-update").classList.add("hidden");
    });
    $("btn-set-check-update").onclick = safe(() => checkAppUpdate(true, true));
    $("mcp-top-pill")?.addEventListener("click", () => switchView(state.mcpConfigured === false ? "settings" : "dashboard"));
    $("mcp-top-pill")?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        switchView(state.mcpConfigured === false ? "settings" : "dashboard");
      }
    });
    $("btn-mcp-toggle").onclick = safe(async () => {
      if (state.mcpBridgeRunning) {
        if (!confirm("Putuskan koneksi MCP Xiaozhi sekarang?")) return;
        const r = await api("/api/mcp/stop", { method: "POST", body: {} });
        renderMcpBridgeCard(r.mcp_bridge, state.overview?.mcp_configured ?? state.mcpConfigured, state.overview?.total_tools, { notify: false });
        toast("Koneksi MCP XiaoZhi diputuskan.", "warn", { title: "MCP Tidak Terkoneksi" });
        return;
      }
      await startMcpFromUi();
    });
    $("btn-emergency-stop").onclick = safe(triggerEmergencyStop);
    window.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        const now = Date.now();
        const btn = $("btn-emergency-stop");
        if (now - state.lastEscAt < 900) {
          state.lastEscAt = 0;
          clearTimeout(state.escResetTimer);
          if (btn) {
            btn.classList.remove("armed");
            const lbl = btn.querySelector("span");
            if (lbl) lbl.textContent = "Esc 2× Stop Darurat";
          }
          triggerEmergencyStop().catch(() => {});
        } else {
          state.lastEscAt = now;
          if (btn) {
            btn.classList.add("armed");
            const lbl = btn.querySelector("span");
            if (lbl) lbl.textContent = "Esc 1/2 — tekan Esc lagi";
          }
          clearTimeout(state.escResetTimer);
          state.escResetTimer = setTimeout(() => {
            state.lastEscAt = 0;
            if (btn) {
              btn.classList.remove("armed");
              const lbl = btn.querySelector("span");
              if (lbl) lbl.textContent = "Esc 2× Stop Darurat";
            }
          }, 900);
        }
      }
    });
    $("preview-url-input").addEventListener("keydown", (ev) => { if (ev.key === "Enter") $("btn-preview-open").click(); });
    $("file-search-input").addEventListener("keydown", (ev) => { if (ev.key === "Enter") loadFiles(); });
    $("trace-id-input").addEventListener("keydown", (ev) => { if (ev.key === "Enter") $("btn-trace-run").click(); });
    $("last-req-badge").onclick = safe(() => jumpToTrace($("last-req-badge").textContent));
    $("last-req-badge").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); $("last-req-badge").click(); }
    });
    $("btn-split-top").onclick = safe(async () => { const r = await api("/api/ego/split", { method: "POST", body: {} }); toast(r.message || "Split-Screen aktif"); });
    $("btn-preview-split").onclick = $("btn-split-top").onclick;
    $("btn-ego-split")?.addEventListener("click", $("btn-split-top").onclick);
    $("btn-preview-refresh").onclick = safe(() => refreshPreview());
    $("btn-preview-live")?.addEventListener("click", () => {
      state.previewLive = !state.previewLive;
      $("preview-live-dot")?.classList.toggle("off", !state.previewLive);
      if ($("preview-live-lbl")) $("preview-live-lbl").textContent = state.previewLive ? "LIVE" : "PAUSED";
      toast(state.previewLive ? "Pratinjau live real-time aktif." : "Pratinjau live dijeda.");
      if (state.previewLive) refreshPreview({ silent: true });
    });
    $("btn-ld-close")?.addEventListener("click", () => $("log-detail-modal")?.classList.add("hidden"));
    $("btn-ld-copy")?.addEventListener("click", safe(() => copyText(state.lastLogDetailText, "Detail log disalin ke clipboard.")));
    const toggleExpandPreview = () => {
      const card = $("preview-card");
      const isExp = card.classList.toggle("expanded");
      const lbl = $("btn-preview-expand").querySelector("span");
      if (lbl) lbl.textContent = isExp ? "Perkecil" : "Perbesar";
    };
    $("btn-preview-expand").onclick = toggleExpandPreview;
    $("preview-img").onclick = toggleExpandPreview;
    $("btn-preview-focus").onclick = safe(async () => { await api("/api/ego/focus", { method: "POST", body: { space: $("preview-space-select").value || "xiaovox" } }); toast("Ego Lite difokuskan."); });
    $("btn-preview-dismiss")?.addEventListener("click", safe(async () => {
      const sp = $("preview-space-select")?.value || "xiaovox";
      const r = await api("/api/ego/dismiss-notifications", { method: "POST", body: { space: sp, close_popup_tabs: true } });
      toast(r.message || "Popup & notifikasi dibersihkan.", r.status !== "success");
      if (r.status === "success") refreshPreview().catch(() => {});
    }));
    $("btn-preview-open").onclick = safe(async () => {
      const u = $("preview-url-input").value.trim();
      if (!u) return;
      const r = await api("/api/ego/open", { method: "POST", body: { url: u, space: $("preview-space-select").value || "xiaovox", reuse_existing: true, bring_to_front: false } });
      toast(r.status === "success" ? (r.reused_existing ? "Tab terbuka langsung difokuskan!" : "Halaman dibuka di Ego Lite.") : r.message, r.status !== "success");
      if (r.status === "success") refreshPreview().catch(() => {});
    });
    $("btn-copy-prompt").onclick = safe(() => copyText(state.overview?.xiaozhi_prompt || "", "Instruksi xiaozhi.me disalin."));
    $("btn-docs-recheck")?.addEventListener("click", safe(async () => { await loadDocs(); toast("Status koneksi MCP, Ego Lite, WA & OfficeCLI diperbarui."); }));
    $("btn-docs-open-wizard")?.addEventListener("click", () => openSetupWizard());
    $("btn-docs-go-settings")?.addEventListener("click", () => switchView("settings"));
    $("btn-docs-copy-prompt")?.addEventListener("click", safe(() => copyText(state.overview?.xiaozhi_prompt || $("docs-prompt-box")?.textContent || "", "Instruksi xiaozhi.me disalin — tempel di Configure > xiaozhi.me.")));
    $("btn-docs-open-ego")?.addEventListener("click", safe(async () => {
      await api("/api/ego/focus", { method: "POST", body: { space: "xiaovox", bring_to_front: true } });
      await loadDocs();
      toast("Ego Lite dibuka / difokuskan.");
    }));
    $("btn-docs-sync-ego")?.addEventListener("click", safe(async () => {
      await api("/api/ego/sync-accounts", { method: "POST", body: { mode: "import_all" } });
      toast("Sinkronisasi akun Chrome -> Ego Lite dimulai di latar belakang.");
      setTimeout(() => { if (state.view === "docs") loadDocs().catch(() => {}); }, 2500);
    }));

    // First-Run Setup Wizard
    let _wizTimer = null;
    function setWizBadge(id, text, tone) {
      const el = $(id);
      if (!el) return;
      el.textContent = text;
      el.className = "pill" + (tone ? " " + tone : "");
    }
    function stopWizPolling() {
      if (_wizTimer) {
        clearInterval(_wizTimer);
        _wizTimer = null;
      }
    }
    function startWizPolling() {
      if (_wizTimer) return;
      _wizTimer = setInterval(() => {
        const modal = $("setup-wizard-modal");
        if (!modal || modal.classList.contains("hidden")) {
          stopWizPolling();
          return;
        }
        refreshSetupWizard(false).catch(() => {});
      }, 1500);
    }
    async function refreshSetupWizard(showErr = true) {
      try {
        const res = await api("/api/setup/status");
        const st = res?.setup || res || {};
        // 1. Ego Lite
        if (st.ego_installed) {
          setWizBadge("wiz-ego-badge", "Terpasang", "pill-ok");
          const parts = [];
          if (st.ego_gui_found) parts.push("Aplikasi Desktop");
          if (st.ego_cli_found) parts.push("CLI");
          $("wiz-ego-desc").textContent = "Ego Lite terdeteksi di perangkat ini (" + (parts.join(" + ") || "siap pakai") + ").";
        } else {
          setWizBadge("wiz-ego-badge", "Belum Terpasang", "pill-warn");
          $("wiz-ego-desc").textContent = "Ego Lite belum ditemukan. Klik 'Unduh Ego Lite', jalankan installer-nya, lalu klik 'Cek Ulang'.";
        }

        // 2. Ego Sync
        const sync = st.ego_sync || {};
        const syncRunning = !!sync.running;
        const importedCount = Number(sync.imported_count || 0);
        const failedCount = Number(sync.failed_count || 0);
        if (syncRunning) {
          const pct = Math.max(0, Math.min(100, Number(sync.percent || 0)));
          setWizBadge("wiz-sync-badge", "Mengimpor " + pct + "%", "pill-warn");
          $("wiz-sync-desc").textContent = sync.message || "Sedang menyalin profil & cookies dari browser bawaan ke Ego Lite...";
        } else if (importedCount > 0 && failedCount === 0) {
          setWizBadge("wiz-sync-badge", "Tersinkron (" + importedCount + " akun)", "pill-ok");
          $("wiz-sync-desc").textContent = sync.message || "Profil & sesi login browser berhasil disinkronkan ke Ego Lite.";
        } else if (failedCount > 0 && importedCount === 0) {
          setWizBadge("wiz-sync-badge", "Perlu Dicoba Lagi", "pill-warn");
          $("wiz-sync-desc").textContent = sync.message || "Impor gagal — coba tutup Chrome/Edge terlebih dahulu lalu klik Impor lagi.";
        } else if (sync.message) {
          setWizBadge("wiz-sync-badge", "Siap Diimpor", "");
          $("wiz-sync-desc").textContent = sync.message;
        } else {
          setWizBadge("wiz-sync-badge", "Belum Disinkronkan", "");
          $("wiz-sync-desc").textContent = "Salin bookmark, cookies, dan sesi login dari Chrome/Edge/Brave ke Ego Lite secara aman di perangkat Anda.";
        }
        const btnSync = $("btn-wiz-sync-now");
        if (btnSync) {
          btnSync.disabled = syncRunning || !st.ego_installed;
          btnSync.textContent = syncRunning ? "Sedang Mengimpor..." : "Impor Akun Browser Sekarang";
        }

        // 3. Cloudflare Relay
        const relayStatus = String(st.relay_status || "").toLowerCase();
        if (relayStatus === "connected") {
          setWizBadge("wiz-relay-badge", "Relay Online", "pill-ok");
          $("wiz-relay-desc").textContent = "Cloudflare Relay aktif dan terhubung (" + (st.relay_url || "default") + "). Siap menerima rekaman dari ESP32 tanpa perlu terminal.";
        } else if (st.relay_configured) {
          setWizBadge("wiz-relay-badge", relayStatus ? ("Status: " + relayStatus) : "Siap", "pill-warn");
          $("wiz-relay-desc").textContent = "URL Relay sudah dikonfigurasi (" + (st.relay_url || "default") + "). Cek koneksi internet atau buka menu Perekaman.";
        } else {
          setWizBadge("wiz-relay-badge", "Belum Dikonfigurasi", "pill-warn");
          $("wiz-relay-desc").textContent = "Buka Panduan Cloudflare Sendiri di Dokumentasi untuk menghubungkan Worker Anda.";
        }

        // 4. Local STT
        const stt = st.local_stt || {};
        const sttState = String(stt.state || "").toLowerCase();
        const sttRunning = sttState === "installing" || sttState === "downloading" || sttState === "loading";
        const wrap = $("wiz-stt-progress-wrap");
        const fill = $("wiz-stt-progress-fill");
        const lbl = $("wiz-stt-progress-label");
        const pctEl = $("wiz-stt-progress-pct");
        const btnStt = $("btn-wiz-install-stt");
        if (sttRunning) {
          const pct = Math.max(0, Math.min(100, Number(stt.progress_pct || 0)));
          setWizBadge("wiz-stt-badge", "Memasang " + pct + "%", "pill-warn");
          if (wrap) wrap.classList.remove("hidden");
          if (fill) fill.style.width = pct + "%";
          if (lbl) lbl.textContent = stt.message || "Mengunduh model faster-whisper...";
          if (pctEl) pctEl.textContent = pct + "%";
          if (btnStt) { btnStt.disabled = true; btnStt.textContent = "Sedang Memasang..."; }
        } else {
          if (wrap) wrap.classList.add("hidden");
          const downloadedModels = Array.isArray(stt.models) ? stt.models.filter((m) => m && m.downloaded).map((m) => m.name) : [];
          if (stt.pkg_installed && (stt.model_ready || downloadedModels.length > 0)) {
            setWizBadge("wiz-stt-badge", "Siap (" + (downloadedModels.join(", ") || stt.active_model || "small") + ")", "pill-ok");
            $("wiz-stt-desc").textContent = "STT Lokal faster-whisper sudah terpasang dan siap dipakai offline.";
            if (btnStt) { btnStt.disabled = false; btnStt.textContent = "Terpasang (Cek di Perekaman)"; }
          } else {
            setWizBadge("wiz-stt-badge", "Opsional", "");
            if (btnStt) { btnStt.disabled = false; btnStt.textContent = "Pasang STT Lokal (small)"; }
          }
        }

        if (syncRunning || sttRunning) {
          startWizPolling();
        } else {
          stopWizPolling();
        }
        return st;
      } catch (e) {
        if (showErr) toast(e.message || "Gagal memeriksa status penyiapan.", true);
        return null;
      }
    }
    function openSetupWizard() {
      const modal = $("setup-wizard-modal");
      if (!modal) return;
      modal.classList.remove("hidden");
      refreshSetupWizard(false);
    }
    function closeSetupWizard() {
      const modal = $("setup-wizard-modal");
      if (!modal) return;
      modal.classList.add("hidden");
      stopWizPolling();
    }
    async function checkFirstRunSetup() {
      try {
        const res = await api("/api/setup/status");
        const st = res?.setup || res || {};
        if (st && st.completed === false) {
          openSetupWizard();
        }
      } catch (_) {}
    }

    $("btn-wiz-close")?.addEventListener("click", closeSetupWizard);
    $("btn-wiz-later")?.addEventListener("click", closeSetupWizard);
    $("btn-wiz-finish")?.addEventListener("click", safe(async () => {
      await api("/api/setup/complete", { method: "POST", body: { completed: true } });
      closeSetupWizard();
      toast("Penyiapan selesai! Anda bisa membuka wizard ini lagi kapan saja dari tab Dokumentasi.");
    }));
    $("btn-wiz-ego-download")?.addEventListener("click", safe(async () => {
      const r = await api("/api/ego/open-download", { method: "POST", body: {} });
      toast(r.message || "Halaman unduh Ego Lite dibuka di browser.");
    }));
    $("btn-wiz-ego-open")?.addEventListener("click", safe(async () => {
      await api("/api/ego/focus", { method: "POST", body: { space: "xiaovox", bring_to_front: true } });
      toast("Ego Lite dibuka / difokuskan.");
      refreshSetupWizard(false);
    }));
    $("btn-wiz-ego-recheck")?.addEventListener("click", safe(async () => {
      await refreshSetupWizard(true);
      toast("Status Ego Lite & layanan diperbarui.");
    }));
    $("btn-wiz-sync-now")?.addEventListener("click", safe(async () => {
      await api("/api/ego/sync-accounts", { method: "POST", body: { mode: "import_all" } });
      toast("Impor akun browser ke Ego Lite dimulai di latar belakang.");
      startWizPolling();
      setTimeout(() => refreshSetupWizard(false), 600);
    }));
    $("btn-wiz-go-recordings")?.addEventListener("click", () => {
      closeSetupWizard();
      switchView("recordings");
    });
    $("btn-wiz-go-docs-cf")?.addEventListener("click", () => {
      closeSetupWizard();
      switchView("docs");
      setTimeout(() => {
        const el = $("docs-cloudflare-relay");
        if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 150);
    });
    $("btn-wiz-install-stt")?.addEventListener("click", safe(async () => {
      const r = await api("/api/recordings/install-local-stt", { method: "POST", body: { model: "small" } });
      toast(r.message || "Pemasangan STT Lokal (small) dimulai.");
      startWizPolling();
      setTimeout(() => refreshSetupWizard(false), 600);
    }));
    document.querySelectorAll("[data-copy-cmd]").forEach((btn) => {
      btn.addEventListener("click", safe(() => copyText(btn.dataset.copyCmd || "", "Perintah XiaoZhi disalin.")));
    });

    // Automation events
    $("wf-select").onchange = safe((e) => selectWorkflow(e.target.value));
    document.querySelectorAll("[data-add-node]").forEach((b) => { b.onclick = () => addNode(b.dataset.addNode); });
    function validateWorkflowClient(wf) {
      const nodes = wf?.nodes || [];
      const issues = [];
      const badMap = {};
      if (!nodes.length) {
        issues.push({ nd_id: "", field: "nodes", message: "Workflow belum memiliki node — tambahkan minimal 1 node." });
      } else {
        for (let i = 0; i < nodes.length; i++) {
          const n = nodes[i];
          const lbl = String(n.label || `Node #${i + 1}`).trim() || `Node #${i + 1}`;
          if (!String(n.label || "").trim()) {
            badMap[n.nd_id] = true;
            issues.push({ nd_id: n.nd_id, field: "label", message: `Node #${i + 1}: Label tidak boleh kosong.` });
          }
          if (n.node_type === "url" && !String(n.config?.url || "").trim()) {
            badMap[n.nd_id] = true;
            issues.push({ nd_id: n.nd_id, field: "url", message: `Node '${lbl}': URL wajib diisi.` });
          }
          if (n.node_type === "folder" && !String(n.config?.path || "").trim()) {
            badMap[n.nd_id] = true;
            issues.push({ nd_id: n.nd_id, field: "path", message: `Node '${lbl}': Path folder/file wajib diisi.` });
          }
          if (!String(n.prompt || "").trim()) {
            badMap[n.nd_id] = true;
            issues.push({ nd_id: n.nd_id, field: "prompt", message: `Node '${lbl}': Prompt wajib diisi dan tidak boleh kosong.` });
          }
        }
      }
      state.invalidNodeIds = badMap;
      if (issues.length) {
        const first = issues[0];
        if (first.nd_id) {
          state.selectedNodeId = first.nd_id;
          renderCanvas();
          renderInspector();
          const fieldId = first.field === "url" ? "ins-url" : first.field === "path" ? "ins-path" : first.field === "label" ? "ins-label" : "ins-prompt";
          $(fieldId)?.focus();
        } else {
          renderCanvas();
        }
        toast(issues.slice(0, 2).map((x) => x.message).join(" • "), "warn", { title: "Tidak Bisa Disimpan", duration: 4800 });
        return false;
      }
      renderCanvas();
      return true;
    }

    $("btn-wf-new").onclick = () => {
      state.currentWf = { wf_id: "", name: "Workflow Baru", description: "", nodes: [], edges: [] };
      $("wf-name").value = state.currentWf.name;
      state.selectedNodeId = null;
      state.invalidNodeIds = {};
      renderCanvas(); renderInspector();
    };
    $("btn-wf-save").onclick = safe(async () => {
      if (!validateWorkflowClient(state.currentWf)) return;
      state.currentWf.name = $("wf-name").value.trim() || "Workflow Baru";
      const res = await api("/api/workflows", { method: "POST", body: state.currentWf });
      toast("Workflow tersimpan ke SQLite.");
      await loadAutomation(res.workflow.wf_id);
    });
    $("btn-wf-preflight").onclick = safe(async () => {
      if (!state.currentWf || !validateWorkflowClient(state.currentWf)) return;
      state.currentWf.name = $("wf-name").value.trim() || "Automation Baru";
      const saved = await api("/api/workflows", { method: "POST", body: state.currentWf });
      state.currentWf = saved.workflow;
      renderCanvas(); renderInspector();
      const pfRes = await api(`/api/workflows/${encodeURIComponent(state.currentWf.wf_id)}/preflight`);
      const pf = pfRes.preflight || {};
      const bar = $("wf-orch-bar");
      bar.classList.remove("hidden", "err", "ok");
      bar.classList.add(pf.ready ? "ok" : "err");
      const issues = [...(pf.blockers || []), ...(pf.warnings || [])];
      bar.innerHTML = pf.ready
        ? `<strong>Pre-flight Siap</strong><span>${(pf.checks || []).length} cek lulus${pf.warnings?.length ? ` · Catatan: ${esc(pf.warnings.join(" | "))}` : ""}</span>`
        : `<strong>Pre-flight Menemukan Masalah</strong><span>${esc(issues.join(" · "))}</span>`;
      toast(pf.ready ? "Semua prasyarat siap!" : "Ada prasyarat belum siap — lihat bilah di atas canvas.", !pf.ready);
    });
    $("btn-wf-run").onclick = safe(async () => {
      if (!state.currentWf || !validateWorkflowClient(state.currentWf)) return;
      state.currentWf.name = $("wf-name").value.trim() || "Workflow Baru";
      const saved = await api("/api/workflows", { method: "POST", body: state.currentWf });
      state.currentWf = saved.workflow;
      renderCanvas(); renderInspector();
      toast("Workflow mulai berjalan...");
      $("btn-wf-cancel").classList.remove("hidden");
      await api(`/api/workflows/${encodeURIComponent(state.currentWf.wf_id)}/run`, { method: "POST", body: { sync: false } });
      clearInterval(state.wfPollTimer);
      state.wfPollTimer = setInterval(async () => {
        try {
          const rres = await api(`/api/workflows/${encodeURIComponent(state.currentWf.wf_id)}/runs`);
          const latest = (rres.runs || [])[0];
          await showWorkflowRuns();
          if (latest) {
            state.activeRunId = latest.run_id;
            if (latest.status !== "running") {
              clearInterval(state.wfPollTimer);
              $("btn-wf-cancel").classList.add("hidden");
              state.activeRunId = "";
              toast(latest.status === "success" ? `Selesai (${latest.run_id})` : (latest.error || latest.status), latest.status !== "success");
            }
          }
        } catch (_) {
          clearInterval(state.wfPollTimer);
          $("btn-wf-cancel").classList.add("hidden");
        }
      }, 700);
    });
    $("btn-wf-cancel").onclick = safe(async () => {
      if (state.activeRunId) {
        await api(`/api/runs/${encodeURIComponent(state.activeRunId)}/cancel`, { method: "POST", body: {} });
        toast("Permintaan batal dikirim...");
      } else {
        await triggerEmergencyStop();
      }
    });
    $("btn-wf-del").onclick = safe(async () => {
      if (!state.currentWf?.wf_id || !confirm("Hapus workflow ini?")) return;
      await api(`/api/workflows/${encodeURIComponent(state.currentWf.wf_id)}`, { method: "DELETE" });
      toast("Workflow dihapus.");
      loadAutomation();
    });
    $("btn-wf-runs").onclick = safe(showWorkflowRuns);
    $("btn-wf-runs-close").onclick = () => $("wf-runs-panel").classList.add("hidden");
    $("btn-rd-close").onclick = () => $("run-detail-modal").classList.add("hidden");
    bindInspector();

    // Ego
    $("btn-ego-refresh").onclick = loadEgoSpaces;
    $("btn-ego-accounts-refresh")?.addEventListener("click", safe(async () => {
      const r = await api("/api/ego/sync-accounts", { method: "POST", body: { mode: "refresh" } });
      if (r?.sync) renderEgoSyncProgress(r.sync);
      startEgoSyncPolling();
    }));
    $("btn-ego-sync-all")?.addEventListener("click", safe(async () => {
      if (!confirm("Impor semua akun Google dari Chrome/Edge yang belum ada di Ego Lite di latar belakang?")) return;
      const r = await api("/api/ego/sync-accounts", { method: "POST", body: { mode: "import_all" } });
      if (r?.sync) renderEgoSyncProgress(r.sync);
      toast("Sinkronisasi impor akun Chrome dimulai di latar belakang...", "loading", { title: "Impor Semua Chrome", duration: 3000 });
      startEgoSyncPolling();
    }));
    $("btn-acc-refresh")?.addEventListener("click", safe(async () => {
      await loadEgoProfiles();
      await loadRegistryAccounts();
      toast("Daftar akun Google disegarkan.");
    }));
    $("btn-acc-import")?.addEventListener("click", safe(importProfilesToRegistry));
    $("btn-acc-add")?.addEventListener("click", safe(addRegistryAccount));

    // Files
    $("file-search-input").oninput = () => loadFiles();
    document.querySelectorAll("#file-cat-chips .chip").forEach((c) => {
      c.onclick = () => {
        document.querySelectorAll("#file-cat-chips .chip").forEach((x) => x.classList.remove("active"));
        c.classList.add("active");
        state.fileCat = c.dataset.cat;
        loadFiles();
      };
    });
    $("btn-open-output-folder").onclick = safe(() => api("/api/open-folder", { method: "POST", body: { kind: "output" } }));
    $("btn-doc-quick").onclick = () => $("doc-modal").classList.remove("hidden");
    $("btn-doc-cancel").onclick = () => $("doc-modal").classList.add("hidden");
    $("btn-doc-submit").onclick = safe(async () => {
      const r = await api("/api/docs/create", { method: "POST", body: { skill: $("doc-skill").value, title: $("doc-title").value || "Dokumen XiaoDesk", content: $("doc-content").value } });
      $("doc-modal").classList.add("hidden");
      toast(`Dibuat: ${r.file.name} (${r.file.file_id})`);
      loadFiles();
    });

    // WhatsApp
    document.querySelectorAll("[data-wa-tab]").forEach((t) => {
      t.onclick = () => {
        document.querySelectorAll("[data-wa-tab]").forEach((x) => {
          const on = x === t;
          x.classList.toggle("active", on);
          x.setAttribute("aria-selected", String(on));
        });
        $("wa-pane-qr").classList.toggle("hidden", t.dataset.waTab !== "qr");
        $("wa-pane-code").classList.toggle("hidden", t.dataset.waTab !== "code");
      };
    });
    $("btn-wa-start-qr").onclick = safe(async () => { const r = await api("/api/wa/pair", { method: "POST", body: { phone: "" } }); toast(r.status === "success" ? "Menunggu QR Code dari bridge..." : r.wa?.message, r.status !== "success"); setTimeout(loadWhatsApp, 1500); });
    $("btn-wa-start-code").onclick = safe(async () => { const r = await api("/api/wa/pair", { method: "POST", body: { phone: $("wa-phone-input").value.trim() } }); toast(r.status === "success" ? "Meminta pairing code 8 digit..." : r.wa?.message, r.status !== "success"); setTimeout(loadWhatsApp, 2200); });
    $("btn-wa-send-file").onclick = safe(async () => {
      const fid = $("wa-file-select").value;
      if (!fid) return toast("Pilih file terlebih dahulu.", true);
      const r = await api("/api/wa/send", { method: "POST", body: { file_id: fid, caption: "File dari XiaoDesk Desktop." } });
      toast(r.status === "success" ? `File terkirim ke WA (${r.wa_id})` : r.message, r.status !== "success");
      loadWhatsApp();
    });
    $("btn-wa-test").onclick = safe(async () => { const r = await api("/api/wa/send", { method: "POST", body: { caption: "Tes output dari XiaoDesk Desktop!" } }); toast(r.status === "success" ? `Terkirim (${r.wa_id})` : r.message, r.status !== "success"); loadWhatsApp(); });
    $("btn-wa-disconnect").onclick = safe(async () => { if (!confirm("Putuskan & hapus sesi WhatsApp?")) return; await api("/api/wa/disconnect", { method: "POST", body: {} }); $("wa-qr-box").textContent = "Terputus."; $("wa-pair-code-box").classList.add("hidden"); toast("Sesi WA dihapus."); loadWhatsApp(); });

    // Memory & Unified Activity Log
    document.querySelectorAll("[data-mem-tab]").forEach((t) => {
      t.onclick = () => {
        document.querySelectorAll("[data-mem-tab]").forEach((x) => {
          const on = x === t;
          x.classList.toggle("active", on);
          x.setAttribute("aria-selected", String(on));
        });
        ["logs", "chatlog", "notes", "habits"].forEach((k) => {
          const pane = $(`mem-pane-${k}`);
          if (pane) pane.classList.toggle("hidden", t.dataset.memTab !== k);
        });
        if (t.dataset.memTab === "chatlog") loadChatLogs(true).catch(() => {});
      };
    });
    function applyLogDateFilter() {
      const wrap = $("mem-logs-wrap");
      if (!wrap) return;
      const period = state.logPeriod || "all";
      const customDate = ($("log-date-filter")?.value || "").trim();
      const now = new Date();
      const pad2 = (n) => String(n).padStart(2, "0");
      const fmtDay = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
      const todayStr = fmtDay(now);
      const yest = new Date(now);
      yest.setDate(now.getDate() - 1);
      const yestStr = fmtDay(yest);
      const cutoff7 = new Date(now);
      cutoff7.setDate(now.getDate() - 7);
      const cutoff7Str = fmtDay(cutoff7);
      wrap.querySelectorAll("tbody tr").forEach((tr) => {
        const txt = tr.textContent || "";
        const m = txt.match(/\b(\d{4}-\d{2}-\d{2})\b/);
        const day = m ? m[1] : "";
        let show = true;
        if (customDate) show = day === customDate;
        else if (period === "today") show = day === todayStr;
        else if (period === "yesterday") show = day === yestStr;
        else if (period === "7d") show = !day || day >= cutoff7Str;
        tr.style.display = show ? "" : "none";
      });
    }
    document.querySelectorAll("[data-log-period]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.logPeriod = btn.dataset.logPeriod || "all";
        if ($("log-date-filter")) $("log-date-filter").value = "";
        document.querySelectorAll("[data-log-period]").forEach((b) => b.classList.toggle("active", b === btn));
        applyLogDateFilter();
      });
    });
    $("log-date-filter")?.addEventListener("change", () => {
      if ($("log-date-filter").value) {
        state.logPeriod = "custom";
        document.querySelectorAll("[data-log-period]").forEach((b) => b.classList.remove("active"));
      } else {
        state.logPeriod = "all";
      }
      applyLogDateFilter();
    });
    new MutationObserver(() => applyLogDateFilter()).observe($("mem-logs-wrap"), { childList: true, subtree: true });
    $("log-only-failed").onchange = () => { state.logPaused = false; $("btn-log-pause").textContent = "Jeda Log"; loadMemoryLogs(); };
    $("btn-log-pause").onclick = () => {
      state.logPaused = !state.logPaused;
      $("btn-log-pause").textContent = state.logPaused ? "Lanjutkan Log" : "Jeda Log";
      toast(state.logPaused ? "Pembaruan log dijeda." : "Pembaruan log dilanjutkan.");
      if (!state.logPaused) loadMemoryLogs();
    };
    $("btn-copy-logs").onclick = safe(() => copyText(state.lastLogsText, "Log disalin ke clipboard."));
    $("btn-trace-run").onclick = safe(() => jumpToTrace($("trace-id-input").value));
    $("btn-trace-copy").onclick = safe(() => copyText(state.lastTraceText, "Hasil Lacak ID disalin ke clipboard."));

    // Log Percakapan
    $("chatlog-search-input")?.addEventListener("input", () => loadChatLogs(true));
    document.querySelectorAll("#chatlog-cat-chips .chip").forEach((c) => {
      c.onclick = () => {
        document.querySelectorAll("#chatlog-cat-chips .chip").forEach((x) => x.classList.remove("active"));
        c.classList.add("active");
        state.chatLogCat = c.dataset.clCat || "all";
        loadChatLogs(true);
      };
    });
    $("btn-chatlog-pause")?.addEventListener("click", () => {
      state.chatLogPaused = !state.chatLogPaused;
      $("btn-chatlog-pause").textContent = state.chatLogPaused ? "Lanjutkan Log" : "Jeda Log";
      toast(state.chatLogPaused ? "Log percakapan dijeda." : "Log percakapan dilanjutkan.");
      if (!state.chatLogPaused) loadChatLogs(true);
    });
    $("btn-chatlog-copy")?.addEventListener("click", safe(() => copyText(state.lastChatLogText, "Log percakapan disalin ke clipboard.")));
    $("btn-chatlog-clear")?.addEventListener("click", safe(async () => {
      if (!confirm("Bersihkan seluruh riwayat Log Percakapan?")) return;
      const r = await api("/api/conversation-logs/clear", { method: "POST", body: { confirm: true } });
      toast(r.message || "Log percakapan dibersihkan.");
      loadChatLogs(true);
    }));

    // Storage cleanup
    document.querySelectorAll("[data-cleanup]").forEach((b) => {
      b.onclick = safe(async () => {
        if (!confirm(`Jalankan pembersihan aman (${b.dataset.cleanup})?`)) return;
        const r = await api("/api/storage/cleanup", { method: "POST", body: { action: b.dataset.cleanup, confirm: true } });
        toast(r.message || (r.status === "success" ? "Pembersihan selesai." : "Gagal"), r.status !== "success");
        loadStorage();
      });
    });
    $("btn-open-data-folder").onclick = safe(() => api("/api/open-folder", { method: "POST", body: { kind: "home" } }));

    // Settings
    document.querySelectorAll("[data-toggle-secret]").forEach((b) => {
      b.onclick = () => {
        const inp = $(b.dataset.toggleSecret);
        if (!inp) return;
        const show = inp.type === "password";
        inp.type = show ? "text" : "password";
        b.textContent = show ? "Sembunyikan" : "Lihat";
      };
    });
    $("btn-set-add-folder").onclick = safe(async () => {
      const r = await api("/api/pick-folder", { method: "POST", body: {} });
      if (r.status === "success" && r.path) {
        const cur = $("set-whitelist").value.split("\n").map((s) => s.trim()).filter(Boolean);
        if (!cur.includes(r.path)) cur.push(r.path);
        $("set-whitelist").value = cur.join("\n");
        toast("Folder ditambahkan ke daftar — klik Simpan Semua Pengaturan.");
      } else if (r.status === "error") {
        toast(r.message || "Gagal memilih folder", true);
      }
    });
    $("btn-set-save-mcp").onclick = safe(async () => {
      const ep = $("set-mcp-input").value.trim();
      if (!ep) {
        toast("Tempel URL MCP Endpoint (wss://...) terlebih dahulu.", "warn", { title: "URL MCP Kosong" });
        return;
      }
      const t = toast("Menyimpan & menghubungkan MCP Endpoint...", "loading", { title: "Menyimpan MCP" });
      const res = await api("/api/settings", { method: "POST", body: { mcp_endpoint: ep } });
      $("set-mcp-input").value = "";
      if (state.overview) {
        state.overview.mcp_configured = res.mcp_configured;
        state.overview.total_tools = res.total_tools;
      }
      renderMcpBridgeCard(res.mcp_bridge, res.mcp_configured, res.total_tools, { notify: false });
      const bState = res.mcp_bridge?.state;
      if (bState === "connected") {
        t.update("MCP Endpoint tersimpan dan berhasil terhubung!", "ok", { title: "MCP Terhubung" });
      } else if (bState === "error" || bState === "conflict") {
        t.update(res.mcp_bridge?.message || "Tersimpan, namun belum berhasil terhubung.", "warn", { title: "MCP Tidak Terkoneksi" });
      } else {
        t.update(res.message || "MCP Endpoint tersimpan. Menyambungkan ke XiaoZhi...", "ok", { title: "MCP Disimpan" });
      }
      loadSettings();
    });
    $("btn-set-del-mcp").onclick = safe(async () => {
      if (!confirm("Hapus MCP Endpoint tersimpan?")) return;
      await api("/api/settings/delete-mcp", { method: "POST", body: { confirm: true } });
      if (state.overview) state.overview.mcp_configured = false;
      renderMcpBridgeCard({ state: "disconnected", running: false }, false, state.overview?.total_tools, { notify: false });
      toast("MCP Endpoint telah dihapus dan bridge dihentikan.", "warn", { title: "MCP Terhapus" });
      loadSettings();
    });
    $("btn-set-stop-worker")?.addEventListener("click", safe(async () => {
      if (!confirm("Hentikan Worker latar belakang?\nMCP dan WhatsApp akan ikut berhenti sampai aplikasi dibuka lagi atau 'xiaodesk worker start'.")) return;
      const r = await api("/api/worker/shutdown", { method: "POST", body: { confirm: true } });
      toast(r.message || "Worker dihentikan.");
    }));
    $("btn-set-save-all").onclick = safe(async () => {
      const enabled_namespaces = [...document.querySelectorAll("[data-ns]:checked")].map((x) => x.dataset.ns);
      const folder_whitelist = $("set-whitelist").value.split("\n").map((s) => s.trim()).filter(Boolean);
      const payload = {
        enabled_namespaces,
        folder_whitelist,
        llm_base_url: $("set-llm-url").value.trim(),
        llm_model: $("set-llm-model").value.trim(),
        automation_ai_mode: $("set-auto-ai-mode") ? $("set-auto-ai-mode").value : "auto",
        autostart_enabled: $("set-autostart").checked,
        minimize_to_tray: $("set-tray").checked,
      };
      if ($("set-llm-key").value.trim()) payload.llm_api_key = $("set-llm-key").value.trim();
      const res = await api("/api/settings", { method: "POST", body: payload });
      $("set-llm-key").value = "";
      if (state.overview && typeof res.total_tools === "number") {
        state.overview.total_tools = res.total_tools;
        state.overview.mcp_configured = res.mcp_configured;
      }
      renderMcpBridgeCard(res.mcp_bridge, res.mcp_configured, res.total_tools);
      toast(`Pengaturan disimpan (${res.total_tools ?? "?"} MCP tools aktif).`);
      loadSettings();
    });

    // Unified 2-column Settings Hub controls
    document.querySelectorAll("#settings-subnav .settings-nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchSettingsTab(btn.dataset.setTab));
    });
    $("btn-set-save-ai")?.addEventListener("click", () => $("btn-set-save-all")?.click());
    $("btn-set-save-general")?.addEventListener("click", () => $("btn-set-save-all")?.click());
    $("btn-set-open-wizard")?.addEventListener("click", () => openSetupWizard());
    $("btn-set-copy-mcp-json")?.addEventListener("click", safe(() => copyText($("set-mcp-json-snippet")?.textContent || "", "Config MCP untuk Antigravity / OpenCode disalin.")));
    const AI_PRESETS = {
      ollama: { url: "http://localhost:11434/v1", model: "qwen2.5:7b", label: "Ollama Lokal (Gratis)" },
      gemini: { url: "https://generativelanguage.googleapis.com/v1beta/openai/", model: "gemini-2.5-flash", label: "Gemini API (Free Tier)" },
      groq: { url: "https://api.groq.com/openai/v1", model: "llama-3.3-70b-versatile", label: "Groq (Super Cepat)" },
      openrouter: { url: "https://openrouter.ai/api/v1", model: "google/gemini-2.5-flash:free", label: "OpenRouter (Free)" },
      openai: { url: "https://api.openai.com/v1", model: "gpt-4o-mini", label: "OpenAI" },
    };
    document.querySelectorAll("[data-ai-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = AI_PRESETS[btn.dataset.aiPreset];
        if (!p) return;
        if ($("set-llm-url")) $("set-llm-url").value = p.url;
        if ($("set-llm-model")) $("set-llm-model").value = p.model;
        toast(`Preset ${p.label} diisi. Tambahkan API Key bila perlu lalu klik Simpan Pengaturan AI.`);
      });
    });

    // Real-time cross-menu sync loop (non-disruptive, guarded against overlap)
    setInterval(async () => {
      if (state._pollBusy) return;
      state._pollBusy = true;
      try {
        const [mRes, stRes] = await Promise.all([
          api("/api/metrics/live").catch(() => null),
          api("/api/mcp/status").catch(() => null),
        ]);
        if (mRes?.runtime) updateSidebarRuntime(mRes.runtime);
        if (stRes) {
          if (state.overview) {
            state.overview.mcp_configured = stRes.mcp_configured;
            state.overview.total_tools = stRes.total_tools;
          }
          if (stRes.worker && $("sf-worker")) {
            $("sf-worker").textContent = stRes.worker.mode === "background_worker" ? `Aktif • ${stRes.worker.pid}` : "Lokal";
          }
          if (stRes.wa_status) {
            const waChanged = state.waStateStatus !== stRes.wa_status;
            state.waStateStatus = stRes.wa_status;
            updateWaDot(stRes.wa_status);
            if ($("kpi-wa")) $("kpi-wa").textContent = WA_LABELS[stRes.wa_status] || stRes.wa_status;
            if ($("kpi-wa-phone")) $("kpi-wa-phone").textContent = stRes.wa_phone ? `Nomor: ${stRes.wa_phone}` : "1 nomor • send-only";
            if (waChanged && state.view === "automation" && !state._draggingNode) renderCanvas();
          }
          renderMcpBridgeCard(stRes.mcp_bridge, stRes.mcp_configured, stRes.total_tools);
        }
        if (state.view === "dashboard") {
          await loadDashboard().catch(() => {});
          if (state.previewLive && state.overview?.ego_cli_found && !document.hidden) {
            refreshPreview({ silent: true }).catch(() => {});
          }
        } else if (state.view === "files") {
          await loadFiles().catch(() => {});
        } else if (state.view === "memory" && !state.logPaused) {
          await loadMemoryLogs(false).catch(() => {});
        } else if (state.view === "chatlog" && !state.chatLogPaused) {
          await loadChatLogs(false).catch(() => {});
        } else if (state.view === "storage") {
          await loadStorage().catch(() => {});
        } else if (state.view === "automation" && state.currentWf?.wf_id) {
          // Live node color & run sync — NEVER disrupt canvas drag/inspector editing!
          await syncWorkflowStepStatuses(state.currentWf.wf_id).catch(() => {});
          if (!$("wf-runs-panel")?.classList.contains("hidden")) {
            await showWorkflowRuns().catch(() => {});
          }
        }
      } finally {
        state._pollBusy = false;
      }
    }, 5000);

    const dismissBoot = () => {
      const sp = $("boot-splash");
      if (!sp || sp.classList.contains("done")) return;
      sp.classList.add("done");
      setTimeout(() => sp.remove(), 420);
    };
    setTimeout(dismissBoot, 2200);
    loadDashboard()
      .then(() => {
        setTimeout(dismissBoot, 380);
        setTimeout(() => checkFirstRunSetup(), 550);
      })
      .catch((e) => {
        dismissBoot();
        toast(e.message, true);
      });
    checkAppUpdate(false, false);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
