/* XiaoDesk Desktop — Perekaman Suara module (Cloudflare Workers Relay & PC Mic) */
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
    pcAudioCtx: null,
    pcAnalyser: null,
    pcWaveRaf: 0,
    pcWaveHist: new Array(24).fill(0.08),
    wasEsp32Recording: false,
    esp32LastElapsed: 0,
    esp32SyncedAt: 0,
    pollTimer: null,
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
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    if (h > 0) return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function ensureWaveBars() {
    const wrap = $("rec-wave-bars");
    if (!wrap) return [];
    if (wrap.children.length !== 24) {
      wrap.innerHTML = Array.from({ length: 24 }, () => `<div class="rec-wave-bar"></div>`).join("");
    }
    return Array.from(wrap.children);
  }

  function renderWaveBars(levels, voiceActive) {
    const bars = ensureWaveBars();
    if (!bars.length) return;
    const arr = Array.isArray(levels) && levels.length ? levels : new Array(24).fill(0.08);
    for (let i = 0; i < bars.length; i++) {
      const v = Number(arr[arr.length - bars.length + i] ?? 0.08);
      const pct = Math.max(10, Math.min(100, Math.round(v * 100)));
      bars[i].style.height = `${pct}%`;
      bars[i].classList.toggle("voice", Boolean(voiceActive && v > 0.22));
    }
  }

  function updateLivePanel(cfg) {
    const panel = $("rec-live-panel");
    if (!panel) return;
    const pcActive = Boolean(recState.pcRecorder && recState.pcRecorder.state === "recording");
    const espSess = cfg?.is_recording && cfg?.active_sessions?.[0] ? cfg.active_sessions[0] : null;

    if (recState.wasEsp32Recording && !espSess) {
      recState.wasEsp32Recording = false;
      showToast("Rekaman ESP32 selesai (stop/offline) & tersimpan.");
    }

    if (espSess) {
      recState.wasEsp32Recording = true;
      recState.esp32LastElapsed = Number(espSess.elapsed_sec ?? espSess.duration_sec ?? 0);
      recState.esp32SyncedAt = Date.now();
      panel.classList.remove("hidden");
      if ($("rec-live-title")) $("rec-live-title").textContent = `Merekam dari ESP32 — ${espSess.title || "Rekaman"}`;
      if ($("rec-live-sub")) {
        $("rec-live-sub").textContent = espSess.voice_detected
          ? "Suara terdeteksi & sedang dikirim ke PC..."
          : espSess.packets_received > 0
          ? "Tersambung • Menunggu suara bicara..."
          : "Tersambung ke ESP32 • Menunggu paket audio...";
      }
      if ($("rec-live-timer")) $("rec-live-timer").textContent = fmtDuration(recState.esp32LastElapsed);
      if ($("rec-live-stats")) {
        $("rec-live-stats").textContent = `${espSess.packets_received || 0} paket · ${fmtBytes(espSess.bytes_received || 0)}`;
      }
      renderWaveBars(espSess.waveform, espSess.voice_detected);
      return;
    }

    if (pcActive) {
      panel.classList.remove("hidden");
      const elapsed = Math.max(0, (Date.now() - recState.pcRecStartedAt) / 1000);
      if ($("rec-live-title")) $("rec-live-title").textContent = "Merekam dari Mikrofon PC";
      if ($("rec-live-sub")) $("rec-live-sub").textContent = "Audio sedang direkam lokal di PC...";
      if ($("rec-live-timer")) $("rec-live-timer").textContent = fmtDuration(elapsed);
      if ($("rec-live-stats")) $("rec-live-stats").textContent = "Mikrofon PC aktif";
      return;
    }

    panel.classList.add("hidden");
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
    if (!text) return showToast("Belum ada link untuk disalin. Isi URL Cloudflare Relay dulu.", true);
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
    const st = cfg.relay_status || "unconfigured";

    const badge = $("rec-live-badge");
    if (badge) {
      badge.classList.toggle("recording", isRec);
      if (isRec) {
        badge.textContent = `● Merekam (${cfg.active_sessions?.[0]?.title || "ESP32"})`;
      } else if (st === "connected") {
        badge.textContent = "Relay Online";
      } else if (st === "connecting") {
        badge.textContent = "Menghubungkan...";
      } else if (st === "unconfigured") {
        badge.textContent = "Relay Belum Diatur";
      } else {
        badge.textContent = "Relay Terputus";
      }
    }

    if ($("rec-nav-dot")) $("rec-nav-dot").classList.toggle("rec-live", isRec);

    const statusLabels = {
      unconfigured: "Belum diatur (isi URL Worker di bawah)",
      connecting: "Menghubungkan ke Cloudflare Relay...",
      connected: "Terhubung • Siap menerima rekaman dari mana saja",
      disconnected: "Terputus",
      error: "Gagal terhubung",
    };
    if ($("rec-relay-status")) {
      $("rec-relay-status").textContent = cfg.relay_error
        ? `${statusLabels[st] || st}: ${cfg.relay_error}`
        : statusLabels[st] || st;
    }

    if ($("rec-esp32-url")) {
      $("rec-esp32-url").value = recState.revealToken
        ? cfg.esp32_url_full || cfg.esp32_url || ""
        : cfg.esp32_url || "";
    }

    if (syncInputs) {
      if ($("rec-stt-engine")) $("rec-stt-engine").value = cfg.stt_engine || "groq";
      if ($("rec-stt-lang")) $("rec-stt-lang").value = cfg.stt_language || "id";
      if ($("rec-stt-model")) $("rec-stt-model").value = cfg.stt_model || "";
      if ($("rec-stt-url")) $("rec-stt-url").value = cfg.stt_api_url || "";
      if ($("rec-stt-auto")) $("rec-stt-auto").checked = Boolean(cfg.stt_auto);
      if ($("rec-local-stt-model")) {
        const lm = cfg.local_stt?.active_model || "small";
        if (["small", "base", "tiny", "medium"].includes(lm)) $("rec-local-stt-model").value = lm;
      }
    }
    syncSttEngineUI(cfg.local_stt);
    updateLivePanel(cfg);
  }

  function fmtMb(mb) {
    const n = Number(mb || 0);
    if (n >= 1024) return `${(n / 1024).toFixed(2)} GB`;
    return `${Math.round(n)} MB`;
  }

  function syncSttEngineUI(localStt) {
    const eng = $("rec-stt-engine")?.value || recState.config?.stt_engine || "groq";
    const isLocal = eng === "faster_whisper";
    $("rec-local-stt-box")?.classList.toggle("hidden", !isLocal);
    $("rec-cloud-stt-fields")?.classList.toggle("hidden", isLocal);
    const info = localStt || recState.config?.local_stt;
    if (!info) return;
    const models = Array.isArray(info.models) ? info.models : [];
    const selEl = $("rec-local-stt-model");
    if (selEl && models.length) {
      const prevVal = selEl.value || info.active_model || "small";
      const optSig = JSON.stringify(models.map((m) => [m.name, m.downloaded, m.size_mb, m.active]));
      if (recState.lastLocalModelOptSig !== optSig) {
        recState.lastLocalModelOptSig = optSig;
        selEl.innerHTML = models
          .map((m) => {
            const sz = m.downloaded ? fmtMb(m.size_mb) : `~${fmtMb(m.est_mb)}`;
            const tag = m.active
              ? `✓ Aktif · ${sz}`
              : m.downloaded
              ? `✓ Terunduh · ${sz}`
              : `${sz} · ${m.label}`;
            return `<option value="${esc(m.name)}">${esc(m.name)} (${esc(tag)})</option>`;
          })
          .join("");
        if (models.some((m) => m.name === prevVal)) selEl.value = prevVal;
      }
    }

    const selectedName = selEl?.value || info.active_model || "small";
    const selectedModel = models.find((m) => m.name === selectedName);
    const statusEl = $("rec-local-stt-status");
    const btn = $("btn-rec-install-local-stt");
    const busy = info.state === "installing_pkg" || info.state === "downloading_model";
    const pct = Math.max(0, Math.min(100, Number(info.progress_pct || 0)));

    if (recState.wasLocalSttInstalling && info.state === "ready") {
      recState.wasLocalSttInstalling = false;
      showToast(`STT Lokal (${info.active_model || "small"}, int8) siap dipakai!`);
    }
    if (busy) recState.wasLocalSttInstalling = true;

    if (statusEl) {
      if (busy) {
        statusEl.textContent = info.message || "Sedang memasang STT lokal...";
        statusEl.style.color = "var(--accent, #7c3aed)";
      } else if (info.state === "error") {
        statusEl.textContent = `Gagal: ${info.error || info.message || "Coba lagi."}`;
        statusEl.style.color = "var(--danger, #ef4444)";
      } else if (info.pkg_installed && info.model_ready) {
        const szTxt = info.active_size_mb ? ` · ${fmtMb(info.active_size_mb)}` : "";
        statusEl.textContent = `Aktif: ${info.active_model || "small"} (int8 offline${szTxt})`;
        statusEl.style.color = "var(--success, #16a34a)";
      } else if (info.pkg_installed) {
        statusEl.textContent = `Paket terpasang • Pilih model lalu klik Unduh & Aktifkan`;
        statusEl.style.color = "";
      } else {
        statusEl.textContent = "Belum terpasang • Klik tombol di kanan untuk pasang otomatis tanpa terminal";
        statusEl.style.color = "";
      }
    }

    // Progress bar (1% -> 100%)
    const progWrap = $("rec-local-stt-progress-wrap");
    const progBar = $("rec-local-stt-progress-bar");
    const progLbl = $("rec-local-stt-progress-label");
    const progPct = $("rec-local-stt-progress-pct");
    if (progWrap) {
      progWrap.classList.toggle("hidden", !busy);
      if (busy) {
        const showPct = Math.max(1, pct);
        if (progBar) progBar.style.width = `${showPct}%`;
        if (progPct) progPct.textContent = `${showPct}%`;
        if (progLbl) {
          const dlTxt =
            info.total_mb > 0 && info.state === "downloading_model"
              ? `${info.downloaded_mb.toFixed(1)} / ${info.total_mb.toFixed(1)} MB`
              : info.message || "Memproses...";
          progLbl.textContent = dlTxt;
        }
      }
    }

    // Primary button label
    if (btn) {
      btn.disabled = busy;
      if (busy) {
        btn.textContent =
          info.state === "downloading_model" ? `Mengunduh ${Math.max(1, pct)}%...` : "Memasang Paket...";
      } else if (!info.pkg_installed) {
        btn.textContent = "Pasang STT Lokal (1 Klik)";
      } else if (selectedModel?.active) {
        btn.textContent = "Model Aktif";
      } else if (selectedModel?.downloaded) {
        btn.textContent = `Pakai Model ${selectedName}`;
      } else {
        btn.textContent = `Unduh & Aktifkan`;
      }
    }

    // Downloaded models list with [Pakai] and [Hapus] buttons
    const listEl = $("rec-local-stt-models-list");
    const totalDiskEl = $("rec-local-stt-total-disk");
    if (totalDiskEl) {
      const downloadedCount = models.filter((m) => m.downloaded).length;
      totalDiskEl.textContent = downloadedCount
        ? `${downloadedCount} model · total disk ${fmtMb(info.total_disk_mb || 0)}`
        : "0 model terunduh";
    }
    if (listEl) {
      const downloaded = models.filter((m) => m.downloaded);
      const listSig = JSON.stringify([busy, downloaded.map((m) => [m.name, m.size_mb, m.active])]);
      if (recState.lastLocalModelListSig !== listSig) {
        recState.lastLocalModelListSig = listSig;
        if (!downloaded.length) {
          listEl.innerHTML = `<span class="muted" style="font-size:11px;">Belum ada model terunduh. Pilih model di atas lalu klik Unduh &amp; Aktifkan.</span>`;
        } else {
          listEl.innerHTML = downloaded
            .map((m) => {
              const activeBadge = m.active
                ? `<span style="font-size:10px;padding:1px 6px;border-radius:999px;background:rgba(22,163,74,0.14);color:#15803d;font-weight:600;">Aktif</span>`
                : `<button type="button" class="btn btn-xs" data-act="use-stt-model" data-model="${esc(m.name)}" ${busy ? "disabled" : ""} style="padding:2px 7px;font-size:10.5px;">Pakai</button>`;
              return `<div style="display:inline-flex;align-items:center;gap:6px;padding:4px 8px;border:1px solid ${m.active ? "rgba(22,163,74,0.45)" : "var(--border)"};border-radius:8px;background:var(--bg-card,#fff);font-size:11.5px;">
                <span style="font-weight:600;">${esc(m.name)}</span>
                <span class="muted" style="font-size:11px;">${esc(fmtMb(m.size_mb))}</span>
                ${activeBadge}
                <button type="button" class="btn btn-xs btn-danger" data-act="del-stt-model" data-model="${esc(m.name)}" ${busy ? "disabled" : ""} title="Hapus model ${esc(m.name)} dari disk" style="padding:2px 7px;font-size:10.5px;">Hapus</button>
              </div>`;
            })
            .join("");
        }
      }
    }
  }

  function renderList(items) {
    recState.items = items || [];
    const wrap = $("rec-list");
    const lbl = $("rec-count-lbl");
    if (lbl) lbl.textContent = `${recState.items.length} rekaman tersimpan`;
    if (!wrap) return;
    const sig = JSON.stringify(
      recState.items.map((it) => [
        it.rec_id,
        it.title,
        it.duration_sec,
        it.size_bytes,
        it.status,
        it.transcript_status,
        (it.transcript || "").length,
        it.transcript_error || "",
      ])
    );
    if (sig === recState.lastListSig && wrap.children.length > 0) {
      return;
    }
    recState.lastListSig = sig;
    if (!recState.items.length) {
      wrap.innerHTML = `<div class="muted" style="padding:18px;text-align:center;">Belum ada rekaman. Tempel link di atas ke ESP32 lalu klik 3&times;, atau klik <strong>Rekam dari PC</strong>.</div>`;
      return;
    }

    wrap.innerHTML = recState.items
      .map((it) => {
        const srcBadge = it.source === "pc_mic" ? "Mikrofon PC" : "ESP32 Xiaozhi";
        const audioUrl = `/api/recordings/audio?rec_id=${encodeURIComponent(it.rec_id)}&token=${encodeURIComponent(TOKEN)}`;
        const tStatus = it.transcript_status || "idle";
        let tHtml = "";
        if (tStatus === "processing") {
          tHtml = `<div class="rec-transcript muted">Sedang mentranskrip audio ke teks...</div>`;
        } else if (tStatus === "error" || tStatus.startsWith("error:")) {
          const errMsg = it.transcript_error || tStatus;
          tHtml = `<div class="rec-transcript" style="color:var(--danger,#ef4444);">Gagal transkrip: ${esc(errMsg)}</div>`;
        } else if (it.transcript) {
          tHtml = `<div class="rec-transcript">${esc(it.transcript)}</div>`;
        }
        return `
        <div class="rec-item" data-rec-id="${esc(it.rec_id)}">
          <div class="rec-item-top">
            <div>
              <div class="rec-item-title">${esc(it.title)}</div>
              <div class="muted" style="font-size:11.5px;margin-top:2px;">
                ${esc(srcBadge)} &middot; ${fmtDuration(it.duration_sec)} &middot; ${fmtBytes(it.size_bytes)} &middot; ${esc((it.created_at || "").replace("T", " ").slice(0, 19))}
              </div>
            </div>
            <div class="row-gap">
              <button class="btn btn-xs btn-soft" data-rec-act="transcribe" data-id="${esc(it.rec_id)}">${tStatus === "processing" ? "Mentranskrip..." : "Transkrip"}</button>
              <button class="btn btn-xs btn-soft" data-rec-act="rename" data-id="${esc(it.rec_id)}">Ubah Nama</button>
              <button class="btn btn-xs btn-soft" data-rec-act="delete" data-id="${esc(it.rec_id)}" style="color:var(--danger,#ef4444);">Hapus</button>
            </div>
          </div>
          <audio controls preload="none" src="${audioUrl}" style="width:100%;height:34px;margin-top:8px;"></audio>
          ${tHtml}
        </div>`;
      })
      .join("");

    wrap.querySelectorAll("[data-rec-act]").forEach((btn) => {
      btn.onclick = async () => {
        const act = btn.getAttribute("data-rec-act");
        const rid = btn.getAttribute("data-id");
        const item = recState.items.find((x) => x.rec_id === rid);
        if (act === "transcribe") {
          try {
            await recApi("/api/recordings/transcribe", { method: "POST", body: { rec_id: rid } });
            showToast("Transkripsi dimulai...");
            await loadRecordings(false);
          } catch (e) {
            showToast(e.message, true);
          }
          return;
        }
        if (act === "rename") {
          const next = prompt("Judul rekaman baru:", item?.title || "");
          if (!next || !next.trim()) return;
          try {
            await recApi("/api/recordings/rename", { method: "POST", body: { rec_id: rid, title: next.trim() } });
            showToast("Judul rekaman diperbarui.");
            await loadRecordings(false);
          } catch (e) {
            showToast(e.message, true);
          }
          return;
        }
        if (act === "delete") {
          if (!confirm(`Hapus "${item?.title || "rekaman ini"}" beserta file audionya?`)) return;
          try {
            await recApi("/api/recordings/delete", { method: "POST", body: { rec_id: rid } });
            showToast("Rekaman dihapus.");
            await loadRecordings(false);
          } catch (e) {
            showToast(e.message, true);
          }
        }
      };
    });
  }

  async function loadRecordings(syncInputs = false) {
    const q = $("rec-search")?.value?.trim() || "";
    const res = await recApi(`/api/recordings?q=${encodeURIComponent(q)}`);
    applyConfig(res.config, syncInputs);
    renderList(res.items || []);
  }

  async function togglePcRecord() {
    const btn = $("btn-rec-pc-toggle");
    if (recState.pcRecorder && recState.pcRecorder.state === "recording") {
      recState.pcRecorder.stop();
      if (btn) btn.textContent = "Menyimpan...";
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "audio/webm";
      const mr = new MediaRecorder(stream, { mimeType: mime });
      recState.pcRecChunks = [];
      recState.pcRecStartedAt = Date.now();
      mr.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) recState.pcRecChunks.push(ev.data);
      };
      mr.onstop = async () => {
        if (recState.pcWaveRaf) {
          cancelAnimationFrame(recState.pcWaveRaf);
          recState.pcWaveRaf = 0;
        }
        if (recState.pcAudioCtx) {
          try { recState.pcAudioCtx.close(); } catch (_) {}
          recState.pcAudioCtx = null;
          recState.pcAnalyser = null;
        }
        stream.getTracks().forEach((t) => t.stop());
        updateLivePanel(recState.config);
        const dur = Math.max(0.2, (Date.now() - recState.pcRecStartedAt) / 1000);
        const blob = new Blob(recState.pcRecChunks, { type: mime });
        const reader = new FileReader();
        reader.onloadend = async () => {
          try {
            const b64 = String(reader.result || "").split(",")[1] || "";
            const r = await recApi("/api/recordings/upload", {
              method: "POST",
              body: { audio_b64: b64, audio_format: "webm", duration_sec: dur },
            });
            showToast(r.message || "Rekaman PC tersimpan.");
            await loadRecordings(false);
          } catch (e) {
            showToast(e.message, true);
          } finally {
            if (btn) {
              btn.textContent = "Rekam dari PC";
              btn.classList.remove("btn-danger");
              btn.classList.add("btn-primary");
            }
          }
        };
        reader.readAsDataURL(blob);
      };
      recState.pcRecorder = mr;
      mr.start(250);
      try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (AudioCtx) {
          const ctx = new AudioCtx();
          const src = ctx.createMediaStreamSource(stream);
          const analyser = ctx.createAnalyser();
          analyser.fftSize = 256;
          src.connect(analyser);
          recState.pcAudioCtx = ctx;
          recState.pcAnalyser = analyser;
          recState.pcWaveHist = new Array(24).fill(0.08);
          const buf = new Uint8Array(analyser.frequencyBinCount);
          const tickWave = () => {
            if (!recState.pcRecorder || recState.pcRecorder.state !== "recording") return;
            analyser.getByteTimeDomainData(buf);
            let sum = 0;
            for (let i = 0; i < buf.length; i++) {
              const d = (buf[i] - 128) / 128;
              sum += d * d;
            }
            const rms = Math.sqrt(sum / buf.length);
            const lvl = Math.min(1, Math.max(0.08, rms * 4.2));
            recState.pcWaveHist.push(lvl);
            if (recState.pcWaveHist.length > 24) recState.pcWaveHist.shift();
            updateLivePanel(recState.config);
            renderWaveBars(recState.pcWaveHist, lvl > 0.16);
            recState.pcWaveRaf = requestAnimationFrame(tickWave);
          };
          recState.pcWaveRaf = requestAnimationFrame(tickWave);
        }
      } catch (_) {}
      updateLivePanel(recState.config);
      if (btn) {
        btn.textContent = "■ Hentikan Rekaman PC";
        btn.classList.remove("btn-primary");
        btn.classList.add("btn-danger");
      }
      showToast("Merekam dari mikrofon PC...");
    } catch (e) {
      showToast(`Gagal mengakses mikrofon PC: ${e.message}`, true);
    }
  }

  function bindUI() {
    const navBtn = document.querySelector('#sidebar-nav .nav-item[data-view="recordings"]');
    if (navBtn) {
      navBtn.addEventListener("click", () => {
        if ($("page-title")) $("page-title").textContent = "Perekaman Suara";
        if ($("page-subtitle")) $("page-subtitle").textContent = "Link permanen Cloudflare Relay untuk ESP32, putar ulang, dan transkrip ke teks";
        loadRecordings(true).catch((e) => showToast(e.message, true));
      });
    }
    if (!$("btn-rec-copy-url")) return;

    $("btn-rec-copy-url").onclick = () =>
      copyVal(recState.config?.esp32_url_full || "", "Link Perekaman ESP32 disalin.");

    $("btn-rec-generate").onclick = async () => {
      if (!confirm("Generate link & token perekaman baru?\nLink lama yang sudah ditempel di ESP32 akan langsung nonaktif.")) return;
      try {
        const r = await recApi("/api/recordings/generate-link", { method: "POST", body: {} });
        applyConfig(r.config, false);
        showToast(r.message || "Link baru berhasil dibuat.");
        if (r.config?.esp32_url_full) {
          copyVal(r.config.esp32_url_full, "Link baru dibuat & langsung disalin ke clipboard.");
        }
      } catch (e) {
        showToast(e.message, true);
      }
    };

    $("btn-rec-reveal").onclick = () => {
      recState.revealToken = !recState.revealToken;
      $("btn-rec-reveal").textContent = recState.revealToken ? "Sembunyikan Token" : "Tampilkan Token";
      applyConfig(recState.config, false);
    };

    $("btn-rec-reconnect").onclick = async () => {
      try {
        const r = await recApi("/api/recordings/reconnect", { method: "POST", body: {} });
        applyConfig(r.config, false);
        showToast(r.message || "Menghubungkan ulang...");
        setTimeout(() => loadRecordings(false).catch(() => {}), 1500);
      } catch (e) {
        showToast(e.message, true);
      }
    };

    if ($("btn-rec-toggle-cfg")) {
      $("btn-rec-toggle-cfg").onclick = () => $("rec-cfg-panel")?.classList.toggle("hidden");
    }
    if ($("btn-rec-open-settings")) {
      $("btn-rec-open-settings").onclick = () => {
        if (typeof window.xiaodeskSwitchView === "function") {
          window.xiaodeskSwitchView("settings", "recordings");
        }
      };
    }
    window.xiaodeskLoadRecConfig = () => loadRecordings(true);
    if ($("btn-rec-go-docs-cf")) {
      $("btn-rec-go-docs-cf").onclick = () => {
        const docsNav = document.querySelector('#sidebar-nav .nav-item[data-view="docs"]');
        if (docsNav) docsNav.click();
        setTimeout(() => {
          const target = $("docs-cloudflare-relay");
          if (target) {
            target.scrollIntoView({ behavior: "smooth", block: "start" });
            target.style.boxShadow = "0 0 0 2px var(--accent, #7c3aed)";
            setTimeout(() => {
              target.style.boxShadow = "";
            }, 1800);
          }
        }, 120);
      };
    }
    $("btn-rec-pc-toggle").onclick = togglePcRecord;
    $("btn-rec-open-folder").onclick = () =>
      recApi("/api/open-folder", { method: "POST", body: { kind: "recordings" } }).catch((e) => showToast(e.message, true));
    $("btn-rec-refresh").onclick = () => loadRecordings(false).catch((e) => showToast(e.message, true));

    $("rec-search").oninput = () => {
      clearTimeout(recState.searchTimer);
      recState.searchTimer = setTimeout(() => loadRecordings(false).catch(() => {}), 260);
    };

    if ($("rec-stt-engine")) {
      $("rec-stt-engine").onchange = () => syncSttEngineUI();
    }
    if ($("rec-local-stt-model")) {
      $("rec-local-stt-model").onchange = () => syncSttEngineUI();
    }
    if ($("rec-local-stt-models-list")) {
      $("rec-local-stt-models-list").onclick = async (ev) => {
        const btn = ev.target?.closest?.("button[data-act]");
        if (!btn) return;
        const act = btn.getAttribute("data-act");
        const mdl = btn.getAttribute("data-model");
        if (!mdl) return;
        if (act === "use-stt-model") {
          if ($("rec-local-stt-model")) $("rec-local-stt-model").value = mdl;
          try {
            const r = await recApi("/api/recordings/install-local-stt", {
              method: "POST",
              body: { model: mdl },
            });
            recState.wasLocalSttInstalling = true;
            syncSttEngineUI(r.local_stt);
            showToast(r.message || `Mengaktifkan model ${mdl}...`);
            setTimeout(() => loadRecordings(false).catch(() => {}), 700);
          } catch (e) {
            showToast(e.message, true);
          }
        } else if (act === "del-stt-model") {
          if (!confirm(`Hapus model '${mdl}' dari komputer ini?\nKamu bisa mengunduhnya lagi kapan saja.`)) return;
          btn.disabled = true;
          try {
            const r = await recApi("/api/recordings/delete-local-stt-model", {
              method: "POST",
              body: { model: mdl },
            });
            recState.lastLocalModelOptSig = "";
            recState.lastLocalModelListSig = "";
            if (r.local_stt) {
              if (recState.config) recState.config.local_stt = r.local_stt;
              syncSttEngineUI(r.local_stt);
            }
            showToast(r.message || `Model ${mdl} dihapus.`);
            await loadRecordings(false).catch(() => {});
          } catch (e) {
            showToast(e.message, true);
            btn.disabled = false;
          }
        }
      };
    }
    if ($("btn-rec-install-local-stt")) {
      $("btn-rec-install-local-stt").onclick = async () => {
        const mdl = $("rec-local-stt-model")?.value || "small";
        try {
          const r = await recApi("/api/recordings/install-local-stt", {
            method: "POST",
            body: { model: mdl },
          });
          recState.wasLocalSttInstalling = true;
          syncSttEngineUI(r.local_stt);
          showToast(r.message || "Memulai pemasangan STT lokal...");
          setTimeout(() => loadRecordings(false).catch(() => {}), 600);
        } catch (e) {
          showToast(e.message, true);
        }
      };
    }

    $("btn-rec-save-cfg").onclick = async () => {
      try {
        const eng = $("rec-stt-engine")?.value || "groq";
        const payload = {
          stt_engine: eng,
          stt_language: $("rec-stt-lang")?.value || "id",
          stt_model:
            eng === "faster_whisper"
              ? $("rec-local-stt-model")?.value || "small"
              : $("rec-stt-model")?.value?.trim() || "",
          stt_api_url: $("rec-stt-url")?.value?.trim() || "",
          stt_auto: Boolean($("rec-stt-auto")?.checked),
        };
        const sttKey = $("rec-stt-key")?.value?.trim();
        if (sttKey) payload.stt_api_key = sttKey;
        const r = await recApi("/api/recordings/config", { method: "POST", body: payload });
        if ($("rec-stt-key")) $("rec-stt-key").value = "";
        applyConfig(r.config, true);
        showToast(r.message || "Pengaturan tersimpan.");
        setTimeout(() => loadRecordings(false).catch(() => {}), 1500);
      } catch (e) {
        showToast(e.message, true);
      }
    };

    // Smooth 250ms local timer tick while recording
    setInterval(() => {
      if (recState.config?.is_recording && recState.esp32SyncedAt > 0 && $("rec-live-timer")) {
        const est = recState.esp32LastElapsed + (Date.now() - recState.esp32SyncedAt) / 1000;
        $("rec-live-timer").textContent = fmtDuration(est);
      } else if (recState.pcRecorder && recState.pcRecorder.state === "recording" && $("rec-live-timer")) {
        $("rec-live-timer").textContent = fmtDuration((Date.now() - recState.pcRecStartedAt) / 1000);
      }
    }, 250);

    // Adaptive polling: fast (450ms) during active recording, 1.2s when Perekaman tab is open or installing STT, 3.5s otherwise
    const schedulePoll = () => {
      const view = $("view-recordings");
      const active = Boolean(view && view.classList.contains("active"));
      const isRec = Boolean(recState.config?.is_recording);
      const hasProcessing = recState.items.some((x) => x.transcript_status === "processing");
      const isInstallingStt = ["installing_pkg", "downloading_model"].includes(recState.config?.local_stt?.state);
      const delay = isRec ? 450 : isInstallingStt ? 600 : active ? 1200 : 3500;
      recState.pollTimer = setTimeout(async () => {
        if (active || isRec || hasProcessing || isInstallingStt) {
          await loadRecordings(false).catch(() => {});
        }
        schedulePoll();
      }, delay);
    };
    schedulePoll();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindUI);
  } else {
    bindUI();
  }
})();
