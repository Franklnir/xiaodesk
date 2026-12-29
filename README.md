# XiaoDesk

[![CI](https://github.com/Franklnir/xiaodesk/actions/workflows/ci.yml/badge.svg)](https://github.com/Franklnir/xiaodesk/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-blue.svg)](#instalasi-super-mudah)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/downloads/)

**XiaoDesk** adalah **MCP PC-Control Bridge & Desktop Studio** agar perangkat/agen **Xiaozhi AI (`xiaozhi.me`)** bisa mengontrol PC **Windows** dan **macOS** kamu secara lengkap — dengan **99 MCP tools di 11 namespace**, kontrol browser berbasis DOM/JS penuh (**Ego Lite**), **Automation DAG per-node** (lengkap dengan akun Gmail & password tersembunyi **DPAPI**), pembersih popup/notifikasi browser (`ego.dismiss_notifications`), pembuat dokumen **Word/Excel/PowerPoint (OfficeCLI)** & PDF, pengiriman laporan rapi ke **WhatsApp Output-Only**, serta **Background Worker** agar MCP & WhatsApp tetap terhubung walau jendela aplikasi ditutup.

> **Fokus Platform:** **Windows** dan **macOS** (mendukung **Ego Lite**). **Linux tidak didukung** agar instalasi tetap seragam dan sederhana.

---

## Fitur Utama XiaoDesk Desktop Studio

- **Tinggal Buka Aplikasinya — Langsung Aktif (Background Worker + System Tray):** klik ganda ikon **XiaoDesk Desktop** (`XiaoDesk Desktop.lnk` / `app.bat`), Background Worker otomatis menyala, menyambungkan **MCP Bridge**, menjaga koneksi **WhatsApp** tetap aktif walau jendela diminimize/tutup, dan menyinkronkan profil **Google Chrome/Edge → Ego Lite** di latar belakang.
- **Automation Alur Node Visual (`automation.*`, 9 tools):**
  - Rancang alur kerja DAG interaktif dengan 5 tipe node (`Browser / URL`, `Folder / File`, `Prompt AI`, `Slash Skill`, `WhatsApp Output`) + panah bersyarat (`always`, `contains`, `not_contains`).
  - **Kredensial Per-Node Tersembunyi (DPAPI):** khusus node **Browser / URL**, Anda bisa menyimpan **Akun Gmail/Email + Password Tersembunyi** (dienkripsi **Windows DPAPI**, tidak pernah ditampilkan di UI/log/AI). Jika sesi login habis, AI memanggil `ego.secure_login` untuk memilih akun & mengisi password aman secara mandiri.
  - **Patuh Space Ego Lite & Self-Heal:** mengunci node ke `Space` tertentu agar XiaoZhi tidak membuat tab/space acak, mendeteksi timeout/retry otomatis, dan mendukung lompat node bila dikonfirmasi pengguna.
- **Kontrol Browser Penuh + Pembersih Popup (`ego.*`, 31 tools):**
  - Inspeksi DOM/HTML mendalam (`ego.inspect_dom`), navigasi pintar dengan *tab reuse*, upload/download file, serta **`ego.dismiss_notifications`** untuk menutup dialog JS (`alert`/`confirm`), notifikasi izin browser bawaan, cookie banner, banner unduh app, dan overlay pengganggu (tanpa menyentuh CAPTCHA/Login).
- **Dokumen Profesional OfficeCLI & Pembaca PDF (`dev.*`, 8 tools):**
  - `dev.office_cli` terintegrasi **`iOfficeAI/OfficeCLI`** (dengan fallback `python-docx`/`openpyxl`/`python-pptx`) untuk membuat `.docx`, `.xlsx` (beserta formula), dan `.pptx` tervalidasi; serta `dev.read_document` untuk membaca PDF/PPTX/DOCX/XLSX per halaman/slide/bab.
- **WhatsApp Output-Only & Laporan Siap Saji:** pair 1 nomor lewat **QR Code** atau **Pairing Code 8 digit** (Baileys lokal), mengirim ringkasan terformat rapi & lampiran file setelah semua node terverifikasi selesai.
- **Kontrol PC & Desktop (`desktop.*`, `self.application.*`, `self.audio_speaker.*`):** mouse, keyboard, fokus/ukuran jendela, Windows UIA, buka aplikasi, dan kontrol volume speaker.
- **Memori Obsidian, Log Percakapan, & Tab Dokumentasi Live:** lacak transaksi dengan `req_id` / `run_id`, pantau transkrip *XiaoZhi ↔ XiaoDesk* secara real-time, plus tab **Dokumentasi** bawaan aplikasi untuk mengecek status koneksi MCP, Browser Ego Lite, WhatsApp, dan OfficeCLI.

---

## Instalasi Super Mudah

### Prasyarat
- **Python 3.10+** — https://www.python.org/downloads/
- **Ego Lite** (untuk kontrol browser `ego.*`) — https://lite.ego.app/download
- **Node.js LTS** *(opsional, untuk WhatsApp Output)* — https://nodejs.org/

### Cara 1 — Windows 1 Baris (Otomatis dari GitHub)
Buka **PowerShell**, lalu jalankan:
```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Franklnir/xiaodesk/main/install.ps1 | iex"
```

### Cara 2 — Windows (Clone Manual + `install.bat`)
```powershell
git clone https://github.com/Franklnir/xiaodesk.git
cd xiaodesk
.\install.bat
```
`install.bat` otomatis membuat `.venv`, menginstal `requirements.txt` & `requirements-desktop.txt`, menyiapkan `wa_bridge` (jika Node.js terpasang), memasang **OfficeCLI** via `winget`, membuat `config.json`, memasang perintah global `xiaodesk`, membuat shortcut **`XiaoDesk Desktop`** di Desktop & Start Menu, dan **langsung membuka aplikasinya**.

### macOS
```bash
git clone https://github.com/Franklnir/xiaodesk.git
cd xiaodesk
chmod +x install.sh start.sh doctor.sh && ./install.sh
```
*Tips macOS:* jika memakai Homebrew Python tanpa `tkinter`, jalankan `brew install python-tk`. Untuk kontrol mouse/keyboard (`desktop.*`), izinkan Terminal/Python di **System Settings → Privacy & Security → Accessibility**.

---

## Cara Aktivasi & Menyambungkan ke Xiaozhi (`xiaozhi.me`)

Setelah aplikasi terbuka (lewat ikon **`XiaoDesk Desktop`** atau `xiaodesk app`):

1. **Salin MCP Endpoint dari `xiaozhi.me`:**
   - Masuk ke **https://xiaozhi.me** → pilih perangkat/agen Anda → klik **Configure**.
   - Salin **MCP Endpoint URL** (format: `wss://api.xiaozhi.me/mcp/?token=TOKEN_KAMU`).
   - *(Jaga kerahasiaan token Anda — jangan pernah di-commit ke GitHub.)*
2. **Hubungkan di XiaoDesk:**
   - Tempel URL Endpoint ke kotak koneksi MCP di **Dashboard** atau **Pengaturan** → klik **Simpan & Hubungkan**.
   - Tunggu hingga badge berubah menjadi **Terhubung** (hijau) dan daftar tool (`99 tools / 11 namespace`) tampil aktif.
3. **Wajib Salin Instruksi ke `xiaozhi.me` → Configure:**
   - Buka tab **Dokumentasi** (atau panel **Instruksi xiaozhi.me** di Pengaturan/Dashboard) → klik **Salin Instruksi XiaoZhi**.
   - Buka kembali halaman **Configure** di `xiaozhi.me` → tempel teks instruksi ke kolom **Role / System Prompt** → **Simpan**.
4. **Cek Koneksi Browser & Sistem (Tab Dokumentasi):**
   - Buka menu **Dokumentasi** → klik **Cek Ulang Status** untuk memastikan keempat komponen siap:
     - **XiaoZhi MCP Bridge:** *Terhubung*
     - **Browser Ego Lite:** *Siap / Terpasang* (klik **Buka / Fokus Browser** & **Sinkron Akun Chrome** bila baru pertama kali)
     - **WhatsApp Output:** *Terhubung* (pair lewat tab **WhatsApp** bila ingin kirim hasil ke WA)
     - **OfficeCLI & Worker:** *OfficeCLI Siap* + Worker berjalan di latar belakang.

### Teks Instruksi Resmi untuk `xiaozhi.me` (Configure)
> Anda juga bisa menyalin teks terbaru langsung dari tombol **Salin Instruksi** di dalam aplikasi XiaoDesk agar selalu sinkron dengan versi terbaru.

```text
Di awal tugas atau saat sesi baru tersambung / setelah timeout, WAJIB panggil memory.get_recent dulu agar tahu tanggal/waktu, konteks terakhir, kebiasaan user, dan pola gagal. Jika 'pending_automations' ada sesi yang belum selesai, WAJIB tanyakan ke user: 'Apakah kamu yakin ingin melanjutkan sesi terakhir (...)?' dan panggil automation.resume jika user setuju (jangan diam-diam mengulang dari awal bila sudah ada progres!).
Sebelum membuka situs atau aplikasi yang disebut user, cek skills.find jika ragu.
Jika suatu cara gagal, jangan ulangi pola yang sama; gunakan alternatif (mis. ego.inspect_dom untuk tombol kecil di browser) — dan panggil automation.retry jika ingin mengulang node yang gagal (self-heal).
Setelah tugas penting selesai, simpan ringkasan & langkah lanjut lewat memory.save_note (folder='sessions'), dan simpan SOP/hasil/kesalahan lewat skills.save.
Sebelum & saat menjalankan automation ('jalankan automation 1'), panggil automation.list / automation.run dan WAJIB baca penuh 'prompt' serta 'config' (URL, profil Google, space, skill, path) tiap node agar benar-benar paham tujuan user.
ORKESTRATOR WAJIB DIPATUHI: automation.run bisa berhenti dengan 'phase'. Jika phase='needs_ai_plan' → PAHAMI DULU node itu lalu WAJIB panggil automation.plan_node(run_id=..., nd_id=..., goal=..., checklist=..., done_when=...). Setelah phase='needs_ai_action' → kerjakan checklist di `space` yang diatur node memakai tangan pintar ego.* (ego.read_text, ego.extract, ego.click, ego.wait_for, ego.upload_file, ego.download, ego.tabs, ego.state, ego.dialog; ego.snapshot/inspect_dom/act bila perlu). JANGAN bikin space baru; bila space lama sempat tertutup, buka lagi dengan nama space yang sama (`strict_space=true`) agar pekerjaan berlanjut rapi.
Untuk membaca & merangkum dokumen lokal (PDF per halaman/bab/cover, PPTX per slide, DOCX per bab, XLSX per sheet), WAJIB pakai dev.read_document(path=..., mode='outline'|'content'|'search') daripada menulis script sementara. Untuk membuat/mengedit dokumen Word/Excel/PowerPoint profesional (tabel, rumus Excel, layout slide, validasi issues), gunakan dev.office_cli.
Verifikasi hasil nyata tiap node lewat automation.confirm_node(run_id=..., nd_id=..., verified=true, extracted_data=<hasil nyata>, note=...). Bila verified=true, engine OTOMATIS melanjutkan node berikutnya sampai phase='waiting_wa_report' atau selesai. Secara default berjalan step-by-step; hanya lompat node (mis. Node 1 langsung ke Node 3 atau WhatsApp) lewat automation.jump_node(run_id=..., to_node=..., confirmed_by_user=true) JIKA user memerintahkan atau setelah kamu tawarkan dan user setuju!
Jika node gagal, timeout, redirect ke halaman LOGIN, CAPTCHA, atau isinya kosong, DILARANG diam dan DILARANG mengirim halaman login/mentahan ke WhatsApp! Bila halaman terhalang popup iklan, cookie banner, dialog JS, atau notifikasi bawaan browser, panggil ego.dismiss_notifications(space=..., page_label=...). Cek sesi dengan ego.session_check(space=..., page_label=...); bila perlu login, panggil ego.secure_login(nd_id=..., url=..., account='label/email', space=..., page_label=...) atau ego.google_login(...) yang otomatis memilih akun Google & mengisi password tersembunyi DPAPI dari Pengaturan Node secara aman (TANPA menampilkan password). Jika muncul OTP/2FA/CAPTCHA atau password salah → minta user menyelesaikan/mengubah di jendela Ego Lite / Pengaturan Node, lalu automation.retry.
Untuk menyinkronkan/mengimpor akun Google Chrome/Edge ke Ego Lite atau mengecek progresnya, gunakan ego.sync_accounts(mode='refresh'|'import_all'|'status'). Sebelum login ke suatu situs atau saat user menyebut akun Google tertentu, panggil ego.account_for(target=...) / ego.accounts dulu, lalu buka situs dengan ego.open(url=..., account='label atau email') sambil tetap mematuhi `space` node bila sudah ditentukan.
WhatsApp 'Makanan Siap Saji': DILARANG mengirim bahan mentah/snapshot/kalimat prompt! Saat phase='waiting_wa_report', susun laporan super rapi siap baca (poin-poin jelas, *tebal* satu bintang, sertakan file_id PDF/DOCX/XLSX bila ada lampiran) lalu kirim lewat automation.send_wa(message=..., title=..., file_id=..., run_id=...). DILARANG membuat, mengubah, atau menghapus node automation.
Jika user bertanya cara buka dashboard/log/settingan, panggil xiaodesk.help atau xiaodesk.open_panel; JANGAN pernah menjalankan xiaodesk delete atau mengubah config.json/.env.
```

---

## Panduan Mengatur & Menggunakan Node Automation

1. Buka menu **Automation** di XiaoDesk Desktop → buat workflow baru atau pilih workflow yang ada.
2. Tambahkan node sesuai kebutuhan:
   - **`Browser / URL`**: isi URL situs, pilih **Akun Google / Profil Ego Lite**, kunci **Space Ego Lite**, dan isi opsional **Kredensial Login Otomatis (Email + Password Tersembunyi DPAPI)**.
   - **`Folder / File`**: pilih file/folder dalam Whitelist (`Documents\XiaoDesk`) untuk dibaca AI.
   - **`Prompt AI`**: beri instruksi ringkas pengolahan data antar node.
   - **`Slash Skill`**: pilih `/pdf`, `/docx`, `/xlsx`, `/pptx`, `/md`, atau `/txt` untuk menghasilkan dokumen siap kirim.
   - **`WhatsApp`**: taruh di ujung alur untuk mengirim laporan rapi ke nomor terhubung.
3. Hubungkan node dengan mengklik port kanan **`●`** lalu klik port kiri **`○`** node tujuan (klik garis panah bila ingin mengatur kondisi lanjut).
4. Isi **Prompt Singkat** di setiap node (wajib terisi agar dapat disimpan) lalu klik **Simpan**.
5. Beri perintah ke XiaoZhi, misalnya:
   - *"Jalankan automation 1 dan kirim laporannya ke WhatsApp."*
   - *"Dari node 1 langsung lompat ke node 3 lalu kirim ke WhatsApp."*
   - *"Tutup popup dan notifikasi browser di tab sekarang pakai `ego.dismiss_notifications`."*
   - *"Ulang automation dari node 2."*

---

## Perintah Terminal (`xiaodesk`)

| Perintah | Fungsi |
| :--- | :--- |
| `xiaodesk app` (atau klik ikon **XiaoDesk Desktop**) | Buka **XiaoDesk Desktop Studio** (otomatis menjalankan Background Worker, MCP, WA, & sinkron Ego Lite) |
| `xiaodesk start` (atau `start.bat` / `./start.sh`) | Jalankan terminal bridge MCP langsung (atau GUI setup bila MCP belum diisi) |
| `xiaodesk web` | Buka Web Dashboard lokal (`127.0.0.1`) |
| `xiaodesk open [output\|vault\|logs]` | Buka folder **`Documents/XiaoDesk/`** |
| `xiaodesk logs [--copy] [--failed]` | Tampilkan log aktivitas terbaru di terminal |
| `xiaodesk history [--copy]` | Tampilkan ringkasan riwayat & file buatan terbaru |
| `xiaodesk delete` | Hapus MCP Endpoint tersimpan (`config.json` & `.env`) |
| `xiaodesk update` | Update kode (`git pull --ff-only`) & dependensi Python |
| `xiaodesk status` | Cek status MCP (token disamarkan), lokasi folder data, & jumlah tool aktif |
| `xiaodesk doctor` (atau `doctor.bat` / `./doctor.sh`) | Cek dependensi Python, Ego Lite, OfficeCLI, endpoint, & jumlah tool |
| `xiaodesk list-tools` | Tampilkan daftar 99 MCP tool aktif & ukuran JSON `tools/list` |
| `xiaodesk stdio` | Server MCP stdio standar (`mcp_pipe.py`, Claude, Antigravity) |

---

## Keamanan & Privasi

- **Enkripsi Windows DPAPI:** token MCP, API key BYOK, dan password per-node dienkripsi di level akun Windows dan **tidak pernah dibuka** ke frontend GET, log, atau prompt AI (`ego.secure_login` menyuntikkan secret lewat loopback lokal sekali pakai).
- **File Sensitif Dikecualikan dari Git:** `config.json`, `.env`, `*.db`, `data/`, `logs/`, dan `node_modules/` otomatis diabaikan oleh `.gitignore`.
- **Gunakan Secara Beretika:** hanya gunakan pada perangkat, akun, dan situs milikmu atau yang telah diberi izin eksplisit; XiaoDesk tidak melewati CAPTCHA atau OTP/2FA.

Lihat [SECURITY.md](./SECURITY.md), [CONTRIBUTING.md](./CONTRIBUTING.md), [CODE_OF_CONDUCT.md](./CODE_OF_CONDUCT.md), dan [ARCHITECTURE.md](./ARCHITECTURE.md).

---

## Lisensi & Kredit

Dirilis di bawah **[MIT License](./LICENSE)**.  
Kredit kepada proyek sumber terbuka [**py-xiaozhi**](https://github.com/huangjunsen0406/py-xiaozhi) dan **XiaoVox**.
