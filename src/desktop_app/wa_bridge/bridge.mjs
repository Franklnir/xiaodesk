/**
 * XiaoDesk local output-only single-number WhatsApp bridge (Baileys).
 * Bound strictly to 127.0.0.1 with a per-launch bearer token.
 * Incoming messages are intentionally ignored and never stored.
 *
 * Fixes:
 * - Auto-reconnect on DisconnectReason.restartRequired (515) after QR scan / pairing code!
 * - Clean unregistered auth reset when starting a fresh QR or pairing-code session.
 * - Uses Browsers.windows("Desktop") + fetchLatestBaileysVersion() for reliable linking.
 * - Triggers requestPairingCode as soon as the Noise handshake emits its first ready/qr event.
 * - Tracks real expiry countdown (expires_at epoch ms + ttl_seconds) for both QR and 8-digit code.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import pino from "pino";
import QRCode from "qrcode";
import makeWASocket, {
  Browsers,
  DisconnectReason,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from "@whiskeysockets/baileys";

const PORT = Number(process.env.WA_BRIDGE_PORT || 0);
const TOKEN = String(process.env.WA_BRIDGE_TOKEN || "");
const AUTH_DIR = path.resolve(String(process.env.WA_AUTH_DIR || "./auth_state"));

if (!PORT || !TOKEN) {
  console.error("WA_BRIDGE_PORT and WA_BRIDGE_TOKEN are required.");
  process.exit(2);
}

fs.mkdirSync(AUTH_DIR, { recursive: true });

const logger = pino({ level: "silent" });
let sock = null;
let starting = false;
let sessionSeq = 0; // Guards callbacks from superseded sockets
let pairingTimer = null;
let pairingRequested = false;
let qrAttempt = 0;
let activePhoneForPairing = "";
let restartRetries = 0;

let state = {
  status: "disconnected", // disconnected | connecting | qr | pairing | connected | expired | error
  phone: "",
  jid: "",
  qr_data_url: "",
  pairing_code: "",
  expires_at: 0,      // Unix epoch ms
  ttl_seconds: 0,     // Total TTL of current QR or pairing code
  qr_attempt: 0,
  last_error: "",
  updated_at: new Date().toISOString(),
};

function touchState(patch) {
  state = Object.assign({}, state, patch, { updated_at: new Date().toISOString() });
}

function normalizePhone(raw) {
  const digits = String(raw || "").replace(/\D+/g, "");
  if (digits.startsWith("0")) return "62" + digits.slice(1);
  return digits;
}

function ownNumberFromJid(jid) {
  const left = String(jid || "").split("@")[0] || "";
  return left.split(":")[0].replace(/\D+/g, "");
}

function normalizeLidJid(rawLid) {
  const s = String(rawLid || "").trim();
  if (!s) return "";
  const left = s.split("@")[0].split(":")[0].replace(/\D+/g, "");
  return left ? `${left}@lid` : "";
}

function formatSendError(err, step) {
  const msg = String(err?.message || err || "Unknown error");
  const code = err?.output?.statusCode ?? err?.data ?? "";
  const extra = code !== "" && code !== undefined && code !== null ? ` (code=${code}, step=${step})` : ` (step=${step})`;
  return `${msg}${extra}`;
}

async function sendWithLidFallback(recipientJid, payload, step) {
  try {
    return await sock.sendMessage(recipientJid, payload);
  } catch (err) {
    const msg = String(err?.message || "").toLowerCase();
    const lidJid = normalizeLidJid(sock?.user?.lid);
    if (lidJid && lidJid !== recipientJid && (msg.includes("bad-request") || err?.output?.statusCode === 400 || err?.data === 400)) {
      try {
        return await sock.sendMessage(lidJid, payload);
      } catch (err2) {
        throw new Error(formatSendError(err2, `${step}_lid`));
      }
    }
    throw new Error(formatSendError(err, step));
  }
}

function clearAuthFiles() {
  try {
    fs.rmSync(AUTH_DIR, { recursive: true, force: true });
    fs.mkdirSync(AUTH_DIR, { recursive: true });
  } catch (_) {}
}

function hasRegisteredCreds() {
  try {
    const p = path.join(AUTH_DIR, "creds.json");
    if (!fs.existsSync(p)) return false;
    const raw = JSON.parse(fs.readFileSync(p, "utf-8"));
    return Boolean(raw?.registered);
  } catch (_) {
    return false;
  }
}

function hasLinkedCreds() {
  try {
    const p = path.join(AUTH_DIR, "creds.json");
    if (!fs.existsSync(p)) return false;
    const raw = JSON.parse(fs.readFileSync(p, "utf-8"));
    return Boolean(raw?.registered || raw?.me?.id);
  } catch (_) {
    return false;
  }
}

function closeCurrentSocket() {
  if (pairingTimer) {
    clearTimeout(pairingTimer);
    pairingTimer = null;
  }
  if (sock) {
    try { sock.ev.removeAllListeners(); } catch (_) {}
    try { sock.end(undefined); } catch (_) {}
    sock = null;
  }
}

function describeDisconnect(statusCode) {
  if (statusCode === DisconnectReason.loggedOut || statusCode === 401) {
    return "Sesi WhatsApp logout (401). Silakan pair ulang.";
  }
  if (statusCode === DisconnectReason.forbidden || statusCode === 403) {
    return "Akses ditolak WhatsApp (403). Coba hapus sesi lalu pair ulang.";
  }
  if (statusCode === 405) {
    return "Versi protokol WhatsApp Web ditolak (405). Periksa update Baileys/koneksi internet.";
  }
  if (statusCode === DisconnectReason.timedOut || statusCode === 408) {
    return "Waktu tunggu habis / QR kedaluwarsa (408). Klik tombol pair lagi.";
  }
  if (statusCode === DisconnectReason.connectionClosed || statusCode === 428) {
    return "Koneksi tertutup oleh server (428).";
  }
  if (statusCode === DisconnectReason.connectionReplaced || statusCode === 440) {
    return "Koneksi digantikan sesi lain (440). Pastikan tidak ada 2 bridge aktif.";
  }
  return `Koneksi terputus (${statusCode || "unknown"}).`;
}

async function requestCodeOnce(mySeq, cleanPhone) {
  if (mySeq !== sessionSeq || !sock || pairingRequested) return;
  if (sock?.authState?.creds?.registered) return;
  pairingRequested = true;
  try {
    const code = await sock.requestPairingCode(cleanPhone);
    if (mySeq !== sessionSeq) return;
    const formatted = String(code || "").match(/.{1,4}/g)?.join("-") || String(code || "");
    const ttlSec = 180; // WhatsApp 8-digit pairing codes remain valid ~3 minutes
    touchState({
      status: "pairing",
      pairing_code: formatted,
      qr_data_url: "",
      phone: cleanPhone,
      expires_at: Date.now() + ttlSec * 1000,
      ttl_seconds: ttlSec,
      last_error: "",
    });
  } catch (err) {
    if (mySeq !== sessionSeq) return;
    pairingRequested = false;
    touchState({
      status: "error",
      expires_at: 0,
      ttl_seconds: 0,
      last_error: `Gagal meminta pairing code: ${String(err?.message || err)}`,
    });
  }
}

async function ensureSocket({ phoneForPairing = "", forceFresh = false, isRestart = false } = {}) {
  if (starting) return;
  if (!forceFresh && !isRestart && sock && state.status === "connected") return;

  starting = true;
  const mySeq = ++sessionSeq;
  pairingRequested = false;
  if (!isRestart) {
    qrAttempt = 0;
    restartRetries = 0;
    activePhoneForPairing = phoneForPairing ? normalizePhone(phoneForPairing) : "";
  }

  closeCurrentSocket();

  if (activePhoneForPairing && (activePhoneForPairing.length < 9 || activePhoneForPairing.length > 16)) {
    starting = false;
    touchState({
      status: "error",
      expires_at: 0,
      ttl_seconds: 0,
      last_error: "Nomor WhatsApp tidak valid (gunakan format 628xxx atau 08xxx).",
    });
    return;
  }

  if (forceFresh && !hasRegisteredCreds()) {
    // Drop half-baked unregistered creds so switching QR <-> Pairing Code always works cleanly!
    clearAuthFiles();
  }

  touchState({
    status: "connecting",
    last_error: isRestart ? "Menyambung ulang otomatis setelah verifikasi..." : "",
    qr_data_url: "",
    pairing_code: "",
    expires_at: 0,
    ttl_seconds: 0,
    qr_attempt: qrAttempt,
  });

  try {
    const { state: authState, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
    let version;
    try {
      const latest = await fetchLatestBaileysVersion();
      version = latest.version;
    } catch (_) {
      version = undefined;
    }

    if (mySeq !== sessionSeq) return;

    sock = makeWASocket({
      version,
      auth: authState,
      logger,
      browser: Browsers.windows("Desktop"),
      printQRInTerminal: false,
      markOnlineOnConnect: false,
      syncFullHistory: false,
      connectTimeoutMs: 25_000,
      defaultQueryTimeoutMs: 25_000,
      qrTimeout: 60_000,
      getMessage: async () => undefined,
    });

    sock.ev.on("creds.update", saveCreds);

    // Output-only policy: never store, log, or reply to incoming messages.
    sock.ev.on("messages.upsert", () => {});

    sock.ev.on("connection.update", async (update) => {
      if (mySeq !== sessionSeq) return;
      const { connection, lastDisconnect, qr } = update;

      if (qr) {
        if (activePhoneForPairing) {
          // Socket handshake is now definitely open & ready for requestPairingCode!
          if (pairingTimer) { clearTimeout(pairingTimer); pairingTimer = null; }
          await requestCodeOnce(mySeq, activePhoneForPairing);
          return;
        }
        qrAttempt += 1;
        // First QR lasts ~60s on WhatsApp Web; subsequent auto-rotated QRs last ~20s.
        const ttlSec = qrAttempt === 1 ? 60 : 20;
        try {
          const dataUrl = await QRCode.toDataURL(qr, { margin: 2, width: 280 });
          if (mySeq !== sessionSeq) return;
          touchState({
            status: "qr",
            qr_data_url: dataUrl,
            pairing_code: "",
            expires_at: Date.now() + ttlSec * 1000,
            ttl_seconds: ttlSec,
            qr_attempt: qrAttempt,
            last_error: "",
          });
        } catch (err) {
          touchState({ status: "error", expires_at: 0, ttl_seconds: 0, last_error: String(err?.message || err) });
        }
      }

      if (connection === "open") {
        restartRetries = 0;
        activePhoneForPairing = "";
        if (pairingTimer) { clearTimeout(pairingTimer); pairingTimer = null; }
        const jid = sock?.user?.id || "";
        const phone = ownNumberFromJid(jid);
        touchState({
          status: "connected",
          jid,
          phone,
          qr_data_url: "",
          pairing_code: "",
          expires_at: 0,
          ttl_seconds: 0,
          qr_attempt: 0,
          last_error: "",
        });
      }

      if (connection === "close") {
        if (pairingTimer) { clearTimeout(pairingTimer); pairingTimer = null; }
        const statusCode = lastDisconnect?.error?.output?.statusCode;
        const loggedOut = statusCode === DisconnectReason.loggedOut || statusCode === 401;
        const needsRestart = statusCode === DisconnectReason.restartRequired || statusCode === 515;
        const timedOut = statusCode === DisconnectReason.timedOut || statusCode === 408;

        // Critical Baileys requirement: WhatsApp ALWAYS emits 515 right after QR scan / pairing code entry!
        if (needsRestart && restartRetries < 5) {
          restartRetries += 1;
          setTimeout(() => {
            if (mySeq === sessionSeq) {
              ensureSocket({ isRestart: true }).catch(() => {});
            }
          }, 500);
          return;
        }

        // Transient drop when already registered -> try one clean auto-reconnect.
        if (!loggedOut && !timedOut && hasRegisteredCreds() && restartRetries < 3) {
          restartRetries += 1;
          setTimeout(() => {
            if (mySeq === sessionSeq) {
              ensureSocket({ isRestart: true }).catch(() => {});
            }
          }, 1200);
          return;
        }

        if (loggedOut) {
          clearAuthFiles();
          touchState({
            status: "disconnected",
            phone: "",
            jid: "",
            qr_data_url: "",
            pairing_code: "",
            expires_at: 0,
            ttl_seconds: 0,
            last_error: describeDisconnect(statusCode),
          });
        } else if (timedOut) {
          touchState({
            status: "expired",
            qr_data_url: "",
            pairing_code: "",
            expires_at: 0,
            ttl_seconds: 0,
            last_error: "QR / Pairing Code kedaluwarsa. Klik tombol pair lagi untuk membuat yang baru.",
          });
        } else {
          touchState({
            status: "disconnected",
            qr_data_url: "",
            pairing_code: "",
            expires_at: 0,
            ttl_seconds: 0,
            last_error: describeDisconnect(statusCode),
          });
        }
      }
    });

    if (activePhoneForPairing) {
      if (activePhoneForPairing.length < 9 || activePhoneForPairing.length > 16) {
        throw new Error("Nomor WhatsApp tidak valid (gunakan format 628xxx atau 08xxx).");
      }
      // Fallback timer in case `qr` event doesn't fire before handshake settles.
      pairingTimer = setTimeout(() => {
        if (mySeq === sessionSeq && !pairingRequested) {
          requestCodeOnce(mySeq, activePhoneForPairing);
        }
      }, 3200);
    }
  } catch (err) {
    if (mySeq === sessionSeq) {
      touchState({
        status: "error",
        expires_at: 0,
        ttl_seconds: 0,
        last_error: String(err?.message || err),
      });
    }
  } finally {
    starting = false;
  }
}

async function disconnectAndClear() {
  sessionSeq += 1;
  activePhoneForPairing = "";
  pairingRequested = false;
  qrAttempt = 0;
  try {
    if (sock) {
      try {
        await Promise.race([
          sock.logout(),
          new Promise((resolve) => setTimeout(resolve, 4000)),
        ]);
      } catch (_) {}
      closeCurrentSocket();
    }
  } finally {
    clearAuthFiles();
    touchState({
      status: "disconnected",
      phone: "",
      jid: "",
      qr_data_url: "",
      pairing_code: "",
      expires_at: 0,
      ttl_seconds: 0,
      qr_attempt: 0,
      last_error: "",
    });
  }
}

const MAX_FILE_BYTES = 50 * 1024 * 1024;
const MIME_BY_EXT = {
  ".pdf": "application/pdf",
  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  ".csv": "text/csv",
  ".json": "application/json",
  ".zip": "application/zip",
  ".md": "text/markdown",
  ".txt": "text/plain",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
};

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on("data", (c) => {
      total += c.length;
      if (total > 2_000_000) {
        req.destroy();
        reject(new Error("Payload too large"));
        return;
      }
      chunks.push(c);
    });
    req.on("end", () => {
      try {
        const txt = Buffer.concat(chunks).toString("utf-8").trim();
        resolve(txt ? JSON.parse(txt) : {});
      } catch (err) {
        reject(err);
      }
    });
    req.on("error", reject);
  });
}

function sendJson(res, code, data) {
  const raw = JSON.stringify(data);
  res.writeHead(code, { "Content-Type": "application/json; charset=utf-8" });
  res.end(raw);
}

function isAuthorized(req) {
  const auth = Buffer.from(String(req.headers.authorization || ""), "utf-8");
  const expected = Buffer.from(`Bearer ${TOKEN}`, "utf-8");
  if (auth.length !== expected.length) return false;
  return crypto.timingSafeEqual(auth, expected);
}

const server = http.createServer(async (req, res) => {
  if (!isAuthorized(req)) {
    return sendJson(res, 401, { status: "error", message: "Unauthorized" });
  }
  const urlPath = (req.url || "/").split("?")[0];

  try {
    if (req.method === "GET" && urlPath === "/status") {
      return sendJson(res, 200, Object.assign({ status_ok: true, mode: "output_only_single_number" }, state));
    }
    if (req.method === "POST" && urlPath === "/start") {
      const body = await readJsonBody(req);
      if (body.resume_only) {
        if (!hasLinkedCreds()) {
          return sendJson(res, 200, Object.assign({ status_ok: true, resumed: false }, state));
        }
        await ensureSocket({ forceFresh: false });
        return sendJson(res, 200, Object.assign({ status_ok: true, resumed: true }, state));
      }
      const rawPhone = String(body.phone || "").trim();
      if (rawPhone) {
        const clean = normalizePhone(rawPhone);
        if (clean.length < 9 || clean.length > 16) {
          return sendJson(res, 400, { status: "error", message: "Nomor WhatsApp tidak valid (gunakan format 628xxx atau 08xxx)." });
        }
      }
      await ensureSocket({ phoneForPairing: rawPhone, forceFresh: !hasRegisteredCreds() });
      return sendJson(res, 200, Object.assign({ status_ok: true }, state));
    }
    if (req.method === "POST" && urlPath === "/disconnect") {
      await disconnectAndClear();
      return sendJson(res, 200, Object.assign({ status_ok: true }, state));
    }
    if (req.method === "POST" && urlPath === "/send") {
      if (!sock || state.status !== "connected") {
        return sendJson(res, 409, { status: "error", message: "WhatsApp belum terhubung. Hubungkan dulu lewat menu WhatsApp." });
      }
      const body = await readJsonBody(req);
      const targetPhone = normalizePhone(state.phone);
      if (!targetPhone) {
        return sendJson(res, 409, { status: "error", message: "Nomor tujuan hasil pairing belum tersedia." });
      }
      // Strictly output-only to the single paired number!
      const recipientJid = `${targetPhone}@s.whatsapp.net`;
      const caption = String(body.caption || "").slice(0, 1000);
      const filePath = body.file_path ? path.resolve(String(body.file_path)) : "";

      if (filePath) {
        if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
          return sendJson(res, 404, { status: "error", message: `File tidak ditemukan: ${filePath}` });
        }
        const st = fs.statSync(filePath);
        if (st.size > MAX_FILE_BYTES) {
          return sendJson(res, 413, { status: "error", message: `Ukuran file melebihi batas 50 MB (${Math.round(st.size / (1024 * 1024))} MB).` });
        }
        const buf = fs.readFileSync(filePath);
        const ext = path.extname(filePath).toLowerCase();
        const fileName = path.basename(filePath);
        const mime = MIME_BY_EXT[ext] || "application/octet-stream";
        if (ext === ".png" || ext === ".jpg" || ext === ".jpeg" || ext === ".webp") {
          await sendWithLidFallback(recipientJid, { image: buf, caption }, "send_image");
          return sendJson(res, 200, { status: "success", kind: "image", phone: targetPhone, file_name: fileName });
        }
        await sendWithLidFallback(recipientJid, { document: buf, mimetype: mime, fileName, caption }, "send_document");
        return sendJson(res, 200, { status: "success", kind: "document", phone: targetPhone, file_name: fileName });
      }
      if (!caption.trim()) {
        return sendJson(res, 400, { status: "error", message: "Teks atau file wajib diisi." });
      }
      await sendWithLidFallback(recipientJid, { text: caption }, "send_text");
      return sendJson(res, 200, { status: "success", kind: "text", phone: targetPhone });
    }
    if (req.method === "POST" && urlPath === "/shutdown") {
      sendJson(res, 200, { status: "success" });
      setTimeout(() => process.exit(0), 100);
      return;
    }
    return sendJson(res, 404, { status: "error", message: "Not found" });
  } catch (err) {
    return sendJson(res, 500, { status: "error", message: String(err?.message || err) });
  }
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`XIAODESK_WA_READY http://127.0.0.1:${PORT}`);
});

process.on("SIGTERM", () => process.exit(0));
process.on("SIGINT", () => process.exit(0));
