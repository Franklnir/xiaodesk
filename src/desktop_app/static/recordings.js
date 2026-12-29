/* XiaoDesk Desktop — Perekaman Suara module (ESP32 & PC Mic) */
(() => {
  const TOKEN = document.querySelector('meta[name="xiaodesk-token"]')?.content || "";
  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const recState = {
    revealToken: false,
    config: null,
    items: [],
    pcRecorder: null,
    pcRecChunks: [],
    pcRecStartedAt: 0,
    searchTimer: null,
  };

  function fmtBytes(b) {
    const n = Number(b || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function fmtDuration(sec) {
    const s = Math.max(0, Math.round(Number(sec || 0)));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function showToast(msg, isErr = false) {
    const stack = $("toast-stack");
    if (!stack) return;
    const card = document.createElement("div");
    card.className = `xd-toast ${isErr ? "err" : "ok"}`;
    card.innerHTML = `<div class="xd-toast-body"><div class="xd-toast-title">${isErr ? "Perekaman" : "XiaoDesk"}</div><div class="xd-toast-msg">${esc(msg)}</div></div>`;
    card.onclick = () => card.remove();
    stack.appendChild(card);
    setTimeout(() => card.remove(), isErr ? 4500 : 3200);
  }

  async function recApi(path, opts = {}) {
    const headers = Object.assign({ "X-XiaoDesk-Token": TOKEN }, opts.headers || {});
    if (opts.body && typeof opts.body === "object") {
      headers["Content-Type"] = "application/json";
      opts = Object.assign({}, opts, { body: JSON.stringify(opts.body) });
    }
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    const data = await res.json().catch(() => ({ status: "error", message: `HTTP ${res.status}` }));
    if (!res.ok && res.status >= 400) throw new Error(data.message || `HTTP ${res.status}`);
    return data;
  }

  async function copyVal(text, okMsg) {
    if (!text) return showToast("Tidak ada teks untuk disalin.", true);
    try {
      await navigator.clipboard.writeText(text);
      showToast(okMsg);
      return;
    } catch (_) {}
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast(okMsg);
  }

  function applyConfig(cfg, syncInputs = false) {
    if (!cfg) return;
    recState.config = cfg;
    const isRec = Boolean(cfg.is_recording);
    const badge = $("rec-live-badge");
    if (badge) {
      badge.classList.toggle("recording", isRec);
      badge.textContent = isRec
        ? `● Merekam (${cfg.active_sessions?.[0]?.title || "ESP32"})`
        : cfg.ws_running
        ? `Standby • Port ${cfg.ws_port}`
        : "Receiver Mati";
    }
    if ($("rec-nav-dot")) $("rec-nav-dot").classList.toggle("rec-live", isRec);
    if ($("rec-ws-status")) {
      $("rec-ws-status").textContent = cfg.ws_running
        ? `Aktif (${cfg.lan_ip}:${cfg.ws_port})`
        : cfg.ws_error || "Tidak aktif";
    }
    const tunLabels = { stopped: "Nonaktif", starting: "Menghubungkan...", running: "Aktif (Online)", error: "Error" };
    if ($("rec-tunnel-status")) {
      $("rec-tunnel-status").textContent = cfg.tunnel_error
        ? `${tunLabels[cfg.tunnel_status] || cfg.tunnel_status}: ${cfg.tunnel_error}`
        : tunLabels[cfg.tunnel_status] || cfg.tunnel_status;
    }
    if ($("rec-lan-url")) {
      $("rec-lan-url").value = recState.revealToken ? (cfg.lan_url_full || cfg.lan_url || "") : (cfg.lan_url || "");
    }
    if ($("rec-remote-url")) {
      $("rec-remote-url").value = recState.revealToken ? (cfg.remote_url_full || cfg.remote_url || "") : (cfg.remote_url || "");
    }
    if ($("rec-cf-hint")) {
      $("rec-cf-hint").textContent = cfg.cloudflared_found
        ? `cloudflared terdeteksi (${cfg.cloudflared_path}). Token tersimpan: ${cfg.has_cf_token ? "Ya (DPAPI)" : "Belum"}.`
        : "cloudflared belum terpasang. Pasang sekali via: winget install Cloudflare.cloudflared";
    }
    if (syncInputs) {
      if ($("rec-tunnel-mode")) $("rec-tunnel-mode").value = cfg.tunnel_mode || "lan";
      if ($("rec-ws-port")) $("rec-ws-port").value = String(cfg.ws_port || 18765);
      if ($("rec-tunnel-hostname")) $("rec-tunnel-hostname").value = cfg.tunnel_hostname || "";
      if ($("rec-tunnel-autostart")) $("rec-tunnel-autostart").checked = Boolean(cfg.tunnel_autostart);
      if ($("rec-stt-engine")) $("rec-stt-engine").value = cfg.stt_engine || "groq";
      if ($("rec-stt-lang")) $("rec-stt-lang").value = cfg.stt_language || "id";
      if ($("rec-stt-model")) $("rec-stt-model").value = cfg.stt_model || "";
      if ($("rec-stt-url")) $("rec-stt-url").value = cfg.stt_api_url || "";
      if ($("rec-stt-auto")) $("rec-stt-auto").checked = Boolean(cfg.stt_auto);
      if ($("rec-stt-key")) {
        $("rec-stt-key").placeholder = cfg.has_stt_key
          ? "API Key sudah tersimpan aman (DPAPI) — kosongkan jika tidak ubah"
          : "gsk_... atau sk-...";
      }
    }
  }

  function renderList(items) {
    recState.items = items || [];
    const list = $("rec-list");
    const cnt = $("rec-count-lbl");
    if (cnt) cnt.textContent = `${recState.items.length} rekaman tersimpan di Documents/XiaoDesk/Recordings`;
    if (!list) return;
    if (!recState.items.length) {
      list.innerHTML = `<div class="muted" style="padding:18px;text-align:center;">Belum ada rekaman. Klik 3&times; tombol di Xiaozhi ESP32 atau tekan <strong>Rekam dari PC</strong> di atas.</div>`;
      return;
    }
    list.innerHTML = recState.items.map((r) => {
      const audioUrl = `/api/recordings/audio?rec_id=${encodeURIComponent(r.rec_id)}&token=${encodeURIComponent(TOKEN)}`;
      const srcLabel = r.source === "esp32" ? "ESP32" : "PC Mic";
      const sttStatus = r.transcript_status || "none";
      const sttBtnTxt = sttStatus === "processing" ? "Mentranskrip..." : r.transcript ? "Transkrip Ulang" : "Ubah ke Teks (STT)";
      const trBox = r.transcript
        ? `<div class="rec-transcript"><div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;"><strong style="font-size:11.5px;">Hasil Transkrip (${esc(r.transcript_engine || "STT")})</strong><button class="btn btn-xs btn-soft" data-rec-copy-tr="${esc(r.rec_id)}" type="button">Salin Teks</button></div>${esc(r.transcript)}</div>`
        : sttStatus === "processing"
        ? `<div class="rec-transcript muted">Sedang mengubah suara menjadi teks...</div>`
        : sttStatus === "error"
        ? `<div class="rec-transcript" style="color:var(--danger);">Gagal transkrip: ${esc(r.transcript_error || "Error")}</div>`
        : "";
      return `
        <div class="rec-item" data-rec-id="${esc(r.rec_id)}">
          <div class="rec-item-top">
            <div>
              <div class="rec-item-title">${esc(r.title)}</div>
              <div class="rec-meta">
                <span>${esc(srcLabel)}</span>
                <span>Durasi: <strong>${fmtDuration(r.duration_sec)}</strong></span>
                <span>${fmtBytes(r.size_bytes)}</span>
                <span>${esc((r.audio_format || "ogg").toUpperCase())}</span>
                <span>${esc(r.created_at || "")}</span>
                ${r.status === "recording" ? `<span style="color:#DC2626;font-weight:700;">● Sedang Merekam</span>` : ""}
              </div>
            </div>
            <div class="row-gap">
              <button class="btn btn-xs btn-primary" data-rec-stt="${esc(r.rec_id)}" ${sttStatus === "processing" ? "disabled" : ""} type="button">${sttBtnTxt}</button>
              <button class="btn btn-xs btn-soft" data-rec-rename="${esc(r.rec_id)}" type="button">Ubah Nama</button>
              <button class="btn btn-xs btn-soft" data-rec-del="${esc(r.rec_id)}" type="button">Hapus</button>
            </div>
          </div>
          ${r.status !== "recording" ? `<audio class="rec-audio" controls preload="none" src="${audioUrl}"></audio>` : ""}
          ${trBox}
        </div>`;
    }).join("");

    list.querySelectorAll("[data-rec-stt]").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await recApi("/api/recordings/transcribe", { method: "POST", body: { rec_id: btn.dataset.recStt } });
          showToast("Proses transkripsi suara ke teks dimulai...");
          await loadRecordings(false);
        } catch (e) { showToast(e.message, true); }
      };
    });
    list.querySelectorAll("[data-rec-copy-tr]").forEach((btn) => {
      btn.onclick = () => {
        const item = recState.items.find((x) => x.rec_id === btn.dataset.recCopyTr);
        if (item?.transcript) copyVal(item.transcript, "Hasil transkrip disalin.");
      };
    });
    list.querySelectorAll("[data-rec-rename]").forEach((btn) => {
      btn.onclick = async () => {
        const rid = btn.dataset.recRename;
        const item = recState.items.find((x) => x.rec_id === rid);
        const next = prompt("Nama baru untuk rekaman:", item?.title || "");
        if (!next || !next.trim()) return;
        try {
          await recApi("/api/recordings/rename", { method: "POST", body: { rec_id: rid, title: next.trim() } });
          showToast("Nama rekaman diperbarui.");
          await loadRecordings(false);
        } catch (e) { showToast(e.message, true); }
      };
    });
    list.querySelectorAll("[data-rec-del]").forEach((btn) => {
      btn.onclick = async () => {
        const rid = btn.dataset.recDel;
        const item = recState.items.find((x) => x.rec_id === rid);
        if (!confirm(`Hapus "${item?.title || rid}" beserta file audionya?`)) return;
        try {
          await recApi("/api/recordings/delete", { method: "POST", body: { rec_id: rid } });
          showToast("Rekaman dihapus.");
          await loadRecordings(false);
        } catch (e) { showToast(e.message, true); }
      };
    });
  }

  async function loadRecordings(syncInputs = false) {
    const q = $("rec-search")?.value?.trim() || "";
    const res = await recApi(`/api/recordings?q=${encodeURIComponent(q)}`);
    applyConfig(res.config, syncInputs);
    renderList(res.items || []);
  }

  function bindUI() {
    const navBtn = document.querySelector('#sidebar-nav .nav-item[data-view="recordings"]');
    if (navBtn) {
      navBtn.addEventListener("click", () => {
        if ($("page-title")) $("page-title").textContent = "Perekaman Suara";
        if ($("page-subtitle")) $("page-subtitle").textContent = "Terima stream Opus real-time dari ESP32 & PC, putar ulang, dan transkrip ke teks";
        loadRecordings(true).catch((e) => showToast(e.message, true));
      });
    }
    if (!$("btn-rec-copy-lan")) return;
    $("btn-rec-copy-lan").onclick = () => copyVal(recState.config?.lan_url_full || $("rec-lan-url").value, "Link Lokal ESP32 disalin.");
    $("btn-rec-copy-remote").onclick = () => {
      const u = recState.config?.remote_url_full || "";
      if (!u) return showToast("Link luar jaringan belum aktif. Atur Cloudflare Tunnel dulu.", true);
      copyVal(u, "Link Luar Jaringan ESP32 disalin.");
    };
    $("btn-rec-reveal").onclick = () => {
      recState.revealToken = !recState.revealToken;
      $("btn-rec-reveal").textContent = recState.revealToken ? "Sembunyikan Token" : "Tampilkan Token";
      applyConfig(recState.config, false);
    };
    $("btn-rec-rotate").onclick = async () => {
      if (!confirm("Buat ulang token keamanan perekaman?\nLink lama yang sudah ditempel di ESP32 akan langsung ditolak.")) return;
      try {
        const r = await recApi("/api/recordings/rotate-token", { method: "POST", body: {} });
        applyConfig(r.config, false);
        showToast(r.message || "Token diperbarui.");
      } catch (e) { showToast(e.message, true); }
    };
    $("btn-rec-toggle-cfg").onclick = () => $("rec-cfg-panel")?.classList.toggle("hidden");
    $("btn-rec-save-cfg").onclick = async () => {
      try {
        const payload = {
          ws_port: Number($("rec-ws-port").value || 18765),
          tunnel_mode: $("rec-tunnel-mode").value,
          tunnel_hostname: $("rec-tunnel-hostname").value.trim(),
          tunnel_autostart: $("rec-tunnel-autostart").checked,
          stt_engine: $("rec-stt-engine").value,
          stt_language: $("rec-stt-lang").value,
          stt_model: $("rec-stt-model").value.trim(),
          stt_api_url: $("rec-stt-url").value.trim(),
          stt_auto: $("rec-stt-auto").checked,
        };
        if ($("rec-cf-token").value.trim()) payload.cf_tunnel_token = $("rec-cf-token").value.trim();
        if ($("rec-stt-key").value.trim()) payload.stt_api_key = $("rec-stt-key").value.trim();
        const r = await recApi("/api/recordings/config", { method: "POST", body: payload });
        $("rec-cf-token").value = "";
        $("rec-stt-key").value = "";
        applyConfig(r.config, true);
        showToast(r.message || "Pengaturan perekaman tersimpan.");
      } catch (e) { showToast(e.message, true); }
    };
    $("btn-rec-tunnel-start").onclick = async () => {
      try {
        const r = await recApi("/api/recordings/tunnel/start", { method: "POST", body: {} });
        applyConfig(r.config, false);
        showToast(r.message || "Tunnel dijalankan.");
      } catch (e) { showToast(e.message, true); }
    };
    $("btn-rec-tunnel-stop").onclick = async () => {
      try {
        const r = await recApi("/api/recordings/tunnel/stop", { method: "POST", body: {} });
        applyConfig(r.config, false);
        showToast(r.message || "Tunnel dihentikan.");
      } catch (e) { showToast(e.message, true); }
    };
    $("btn-rec-open-folder").onclick = () => recApi("/api/open-folder", { method: "POST", body: { kind: "recordings" } }).catch(() => {});
    $("btn-rec-refresh").onclick = () => loadRecordings(false).catch((e) => showToast(e.message, true));
    $("rec-search").oninput = () => {
      clearTimeout(recState.searchTimer);
      recState.searchTimer = setTimeout(() => loadRecordings(false).catch(() => {}), 260);
    };
    $("btn-rec-pc-toggle").onclick = async () => {
      const btn = $("btn-rec-pc-toggle");
      if (recState.pcRecorder && recState.pcRecorder.state === "recording") {
        recState.pcRecorder.stop();
        btn.textContent = "Rekam dari PC";
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        return showToast("Browser/WebView tidak mendukung akses mikrofon PC.", true);
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        recState.pcRecChunks = [];
        recState.pcRecStartedAt = Date.now();
        const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "audio/webm";
        const rec = new MediaRecorder(stream, { mimeType: mime });
        rec.ondataavailable = (ev) => { if (ev.data && ev.data.size > 0) recState.pcRecChunks.push(ev.data); };
        rec.onstop = () => {
          stream.getTracks().forEach((t) => t.stop());
          const dur = (Date.now() - recState.pcRecStartedAt) / 1000;
          const blob = new Blob(recState.pcRecChunks, { type: mime });
          const reader = new FileReader();
          reader.onloadend = async () => {
            const dataUrl = String(reader.result || "");
            const b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : dataUrl;
            try {
              const res = await recApi("/api/recordings/upload", {
                method: "POST",
                body: { audio_b64: b64, audio_format: "webm", duration_sec: dur },
              });
              showToast(res.message || "Rekaman PC tersimpan.");
              await loadRecordings(false);
            } catch (err) { showToast(err.message || String(err), true); }
          };
          reader.readAsDataURL(blob);
        };
        recState.pcRecorder = rec;
        rec.start(500);
        btn.textContent = "⏹ Stop Rekam PC";
        showToast("Merekam dari mikrofon PC...");
      } catch (e) { showToast(e.message || String(e), true); }
    };

    setInterval(() => {
      if (document.hidden) return;
      const viewEl = $("view-recordings");
      if (viewEl && viewEl.classList.contains("active")) {
        loadRecordings(false).catch(() => {});
      }
    }, 4000);
  }

  document.addEventListener("DOMContentLoaded", bindUI);
})();
