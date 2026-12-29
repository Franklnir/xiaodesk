# Rancangan Arsitektur: XiaoDesk

Dokumen ini menjelaskan rancangan pemangkasan dari **`xiaovox`** (berbasis `py-xiaozhi`) menjadi **`XiaoDesk`** yang murni bertugas sebagai **MCP PC-Control Bridge** untuk **Xiaozhi ESP32**.

---

## 1. Kenapa Banyak yang Bisa Dipangkas?

Pada **`py-xiaozhi` / `xiaovox` penuh**, PC berperan sebagai **perangkat suara penuh** (pengganti ESP32): menangkap mikrofon, mendeteksi wake word lokal, meng-encode Opus, melakukan echo cancellation, berbicara lewat speaker, merender GUI Qt6 + avatar 2D/3D, dan mengurus aktivasi OTA/MQTT.

Saat kamu sudah memakai **hardware Xiaozhi ESP32**, seluruh tugas audio & percakapan sudah pindah ke ESP32 + server Xiaozhi. PC **hanya butuh**:
1. Koneksi keluar **WebSocket MCP** ke Endpoint Xiaozhi (`wss://api.xiaozhi.me/mcp/?token=...`) — atau **stdio MCP**.
2. Server **JSON-RPC 2.0 MCP** ringan (`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`).
3. Tool kontrol PC inti (mouse, keyboard, window, UIA, aplikasi, volume, file/shell, background task orchestrator, dan opsional browser/CLI).

---

## 2. Diagram Alir Sistem

```mermaid
flowchart LR
    ESP["Xiaozhi ESP32\n(Mic, Speaker, Wake Word)"] <-->|"Audio + Dialog"| Cloud["Xiaozhi Cloud / Server\n(ASR, LLM, TTS, MCP Hub)"]
    Cloud <-->|"WSS JSON-RPC 2.0\n(wss://api.xiaozhi.me/mcp/?token=...)"| Bridge["ws_bridge.py\n(Auto-reconnect + Ping + Token Mask)"]
    Bridge <--> Server["McpServer Ringkas\n(mcp_server.py)"]
    Host["Host Lokal Lain\n(mcp_pipe / Antigravity / Claude)"] <-->|"--stdio"| Stdio["stdio_bridge.py"]
    Stdio <--> Server
    Server --> T1["desktop.* (17)"]
    Server --> T2["self.application.* (4)"]
    Server --> T3["self.audio_speaker.* (3)"]
    Server --> T4["dev.* (5)"]
    Server --> T5["agent.* (7)"]
    Server --> T6["skills.* (5)"]
    Server --> T9["memory.* (5) -> data/vault/"]
    Server --> T10["xiaodesk.* (3) -> help/status/open"]
    Server -.->|"Opsional"| T7["ego.* (11)"]
    Server -.->|"Opsional"| T8["cli_anything.* (5)"]
    Server --> Log["logs/tool_calls.jsonl"]
```

---

## 3. Hasil Pengukuran Nyata: Sebelum vs Sesudah

Diukur langsung dari codebase `xiaovox` penuh dan `XiaoDesk` (tidak menghitung `.git`, `.venv`, dan `__pycache__`):

| Komponen | `xiaovox` (`py-xiaozhi` penuh) | `XiaoDesk` (MCP-only) | Penghematan |
| :--- | ---: | ---: | ---: |
| File Python (`src/` + `main.py`) | **192 file** | **58 file** (termasuk GUI `tkinter`) | **-69.8%** |
| Baris kode Python | **32,197 baris** | **9,653 baris** | **-70.0%** |
| Ukuran kode Python | **1,381,004 byte (~1.32 MB)** | **406,701 byte (~397 KB)** | **-70.5%** |
| `assets/` + `models/` + `libs/` | **84,727,891 byte (~80.8 MB)** | **0 byte** | **-100%** |
| `documents/` | **3,170,723 byte (~3.02 MB)** | **0 byte** | **-100%** |
| Dependensi inti `requirements.txt` | **27+ paket** | **7 paket di Windows** (4 lintas-OS + 3 Win32) | **~74% lebih sedikit** |
| Ukuran `mcp_server.py` | 887 baris | 340 baris | **-61.7% lebih ringkas** |

---

## 4. Rincian Modul yang Dipangkas

| Folder / Paket di `xiaovox` | Status | Alasan |
| :--- | :---: | :--- |
| `src/ui/` (42 file, 213 KB) | **Diganti GUI `tkinter`** | GUI Qt6/TUI/GPIO/avatar dibuang; diganti 1 file ringan `src/ui/gui_app.py` bawaan Python (0 dependensi tambahan). |
| `assets/avatar`, `assets/emojis`, `assets/sounds` (52.6 MB) | **Dibuang** | Media avatar & efek suara PC tidak relevan untuk ESP32. |
| `src/audio_codecs/` + `libs/libopus` (3.1 MB) | **Dibuang** | Audio Opus ditangani langsung oleh Xiaozhi ESP32. |
| `src/audio_processing/` + `libs/webrtc_apm` + `models/` (25.5 MB) | **Dibuang** | Wake word Sherpa-ONNX & AEC sudah ada di ESP32. |
| `src/activation/` (8 file, 38 KB) | **Dibuang** | Registrasi & aktivasi perangkat sudah dilakukan ESP32. |
| `src/protocols/` (5 file, 96 KB) | **Dibuang** | MQTT/UDP/AES proto diganti `ws_bridge.py` & `stdio_bridge.py`. |
| `src/plugins/`, `src/bootstrap/`, `src/core/`, `src/i18n/` | **Dibuang** | Over-engineered untuk headless MCP bridge. |
| `src/media/`, `src/notifications/` | **Dibuang** | Pemutar musik & suara notifikasi PC tidak diperlukan. |
| `src/mcp/plugins/` (9 file) | **Dibuang** | Host subprocess plugin diganti konfigurasi langsung + `--stdio`. |
| `src/mcp/tools/music/` (7 tool) | **Dibuang** | Membutuhkan `yt-dlp`, `ffmpeg`, `sounddevice`, `soxr`. |
| `src/mcp/tools/media/` (5 tool) | **Dibuang** | Hanya aktif jika ada plugin media eksternal. |
| `src/mcp/tools/weather/` (2 tool) | **Dibuang** | Masih mock di upstream; cloud Xiaozhi sudah punya tool cuaca. |
| `src/mcp/tools/camera/` (1 tool) | **Dibuang** | ESP32-CAM punya kamera sendiri & `opencv` berat (~50 MB). |
| `src/mcp/tools/screenshot/` (1 tool) | **Dibuang** | Membutuhkan `requires_vision` URL & Pillow; opsional jika nanti butuh analisis layar berbasis vision. |

### Dependensi Python yang Ikut Dibuang
`PySide6`, `qasync`, `sherpa-onnx`, `sherpa-onnx-core`, `sounddevice`, `soxr`, `opuslib`, `numpy`, `opencv-python-headless`, `pillow`, `yt-dlp`, `imageio-ffmpeg`, `paho-mqtt`, `cryptography`, `openai`, `pypinyin`, `py-machineid`, `platformdirs`, `textual`, `gpiozero`, `lgpio`, `requests`, `applescript`, `pyobjc-*`.

### Dependensi Inti yang Tersisa (Windows & macOS saja — Linux tidak didukung)
- **Lintas OS (4 — cukup ini saja di macOS!)**: `websockets`, `psutil`, `pyperclip`, `pynput`. Kontrol volume macOS memakai `osascript` bawaan sistem.
- **Khusus Windows (3)**: `comtypes`, `pycaw`, `pywin32`.
- **Opsional (`requirements-optional.txt`)**: `cli-anything-hub` (untuk `cli_anything.*`).

---

## 5. Arsitektur Worker Bersama (Desktop App ↔ Terminal CLI)

Mulai pembaruan ini, **satu proses Worker latar belakang** (`src/desktop_app/worker.py`) menjadi pemilik tunggal atas API lokal (`127.0.0.1`), koneksi **MCP Bridge**, **WhatsApp Bridge (`bridge.mjs`)**, **SQLite + FTS5**, **Automation Runner**, dan **Ego Lite Service**:

| Lapisan | Peran Utama | Siklus Hidup |
| :--- | :--- | :--- |
| **Worker (`xiaodesk worker`)** | Menjaga MCP Bridge, WhatsApp, SQLite, & API tetap aktif bersama (`Data/worker_state.json`). | Tetap jalan saat jendela Desktop ditutup; berhenti hanya via `xiaodesk worker stop` atau tombol **Hentikan Worker** di UI/Tray. |
| **Desktop App (`XiaoDesk Desktop` / `xiaodesk app`)** | Thin UI (`PyWebView` / browser) yang langsung menempel ke URL & token Worker (0ms reconnect). | Bebas dibuka/tutup tanpa memutus WhatsApp atau MCP. |
| **Terminal CLI (`xiaodesk ...`)** | Kontrol cepat & inspeksi: `worker start\|stop\|status\|restart`, `start`, `status`, `logs`, `history`, `open`, `doctor`, `list-tools`, `update`, `stdio`, `delete` (user-only, otomatis sinkron ke Worker). | Saling melengkapi; tidak pernah membuat bridge duplikat. |

---

## 6. Perbaikan Teknis Tambahan dari `py-xiaozhi` / `xiaovox`

1. **Dukungan `ping` JSON-RPC 2.0**: `mcp_server.py` asli di `xiaovox` belum menangani `method == "ping"` (akan membalas `-32601 Method not found`). Versi ini membalas `{}` dengan benar.
2. **Pagination `tools/list` opsional (`max_tools_list_bytes`)**: Default `0` (kirim 1 frame penuh ~24 KB); bisa diset `8000` jika backend Xiaozhi membutuhkan `nextCursor`.
3. **Tahan UTF-8 BOM Windows (`utf-8-sig`)**: Aman jika `config.json` atau `.env` diedit lewat Notepad/PowerShell.
4. **Anti-Timeout ESP32 (`agent.*` + Session Guard)**: Setelah 8 pemanggilan tool langsung dalam 1 sesi, bridge memberi petunjuk ke LLM Xiaozhi agar memakai `agent.start_task` supaya tugas panjang berjalan di background tanpa memutus giliran bicara ESP32.
5. **Keamanan Dasar**:
   - Token pada URL endpoint otomatis disamarkan di log (`token=***`).
   - Semua tool call dicatat ke `logs/tool_calls.jsonl` untuk audit.
   - `disabled_tools` di `config.json` memungkinkan pembatasan instan (mis. mematikan `dev.run_command`).
   - Logging selalu dikirim ke `stderr` agar mode `--stdio` tidak pernah merusak framing JSON-RPC.
