# XiaoDesk

[![CI](https://github.com/Franklnir/xiaodesk/actions/workflows/ci.yml/badge.svg)](https://github.com/Franklnir/xiaodesk/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-blue.svg)](#instalasi-super-mudah)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/downloads/)

**XiaoDesk** adalah **MCP PC-Control Bridge super ringan** agar perangkat **Xiaozhi ESP32** bisa mengontrol PC **Windows** dan **macOS** kamu — lengkap dengan kontrol browser berbasis DOM/JS penuh (**Ego Lite**), **GUI ringan bawaan Python**, **Vault Memori ala Obsidian**, **auto-learning "jangan diulang"**, dan **Dashboard Web lokal** tanpa dependensi berat.

> **Fokus Platform:** Hanya **Windows** dan **macOS** (keduanya mendukung penuh **Ego Lite**). **Linux tidak didukung** agar instalasi tetap seragam, sederhana, dan bebas kerumitan distro/`sudo`.

---

## Fitur Utama

- **Kontrol PC & Desktop (`desktop.*`, `self.application.*`, `self.audio_speaker.*`)**: mouse, keyboard, manajemen jendela, Windows UIA, buka/tutup aplikasi, dan volume speaker (Windows `pycaw` / macOS `osascript` bawaan).
- **Kontrol Browser Penuh (`ego.*` + `ego.inspect_dom`)**: mengontrol **Ego Lite** dengan inspeksi DOM/HTML/JS mendalam — termasuk tombol ikon SVG kecil, elemen `onclick` kustom, **open Shadow DOM**, same-origin `iframe`, dan pagination snapshot agar tidak ada tombol yang terpotong.
- **Memori Ala Obsidian & Auto-Learning (`memory.*`, `skills.*`)**: mencatat tanggal/jam, riwayat harian, kebiasaan aplikasi/website/file, rapor keberhasilan skill, serta **peringatan otomatis *"jangan diulang"*** saat pola yang sama gagal ≥2× berturut-turut.
- **Rumah Data Terpusat (`Documents/XiaoDesk/`)**: semua file aman saat `update` atau pindah folder aplikasi:
  - `Output/` (`PDF/`, `Excel/`, `Audit/`, `Docs/`, `Lainnya/`) — file buatan Xiaozhi otomatis terindeks & mudah ditemukan.
  - `Riwayat/` — vault Markdown kompatibel **Obsidian** (`_INDEX.md`, `daily/`, `sessions/`, `browser/`, `files/`, `profile/HABITS.md`, `lessons/AUTO_LESSONS.md`, `notes/`).
  - `Log/` — `tool_calls.jsonl` (token & password otomatis disamarkan menjadi `***`).
- **Info & Navigasi Mandiri (`xiaodesk.*`)**: `xiaodesk.help`, `xiaodesk.status`, dan `xiaodesk.open_panel` agar Xiaozhi tahu semua perintah XiaoDesk serta bisa langsung membukakan Dashboard Web / folder `Output` / `Riwayat` / `Log` / GUI. **Tidak ada tool hapus MCP** — dan `xiaodesk delete` serta `config.json`/`.env` XiaoDesk dilindungi dari AI.
- **Dashboard Web Lokal (`xiaodesk web`)**: 0 dependensi tambahan (`http.server`, hanya `127.0.0.1`), 4 tab: **File Buatan**, **Riwayat & Catatan**, **Log Aktivitas (+ Salin Log)**, dan **Kebiasaan & Pelajaran**.
- **GUI Pintar (`tkinter`)**: animasi loading spinner, **ceklis hijau hanya jika koneksi WebSocket benar-benar terverifikasi**, silang merah + sorot merah jika gagal, tombol **Hapus MCP**, **Dashboard**, **Buka Folder**, **Salin Log**, dan **Pengaturan Tool**.

---

## Instalasi Super Mudah

### Prasyarat
- **Python 3.10+** — https://www.python.org/downloads/
- **Ego Lite** (untuk kontrol browser `ego.*`) — https://lite.ego.app/download

### Windows
```powershell
git clone https://github.com/Franklnir/xiaodesk.git
cd xiaodesk
.\install.bat
```
`install.bat` otomatis membuat `.venv`, menginstal dependensi ringan, membuat `config.json` dari `config.example.json`, dan memasang perintah global **`xiaodesk`**. Setelah selesai, buka **terminal baru**.

### macOS
```bash
git clone https://github.com/Franklnir/xiaodesk.git
cd xiaodesk
chmod +x install.sh start.sh doctor.sh && ./install.sh
```
`install.sh` otomatis membuat `.venv`, menginstal 4 paket inti ringan, membuat `config.json`, memasang perintah global **`~/.local/bin/xiaodesk`**, dan mengecek kesiapan Ego Lite & `tkinter`.
- *Tips macOS:* jika memakai Homebrew Python tanpa `tkinter`, jalankan `brew install python-tk`. Untuk kontrol mouse/keyboard (`desktop.*`), izinkan Terminal/Python di **System Settings → Privacy & Security → Accessibility**.

---

## Cara Menyambungkan ke Xiaozhi ESP32

1. **Ambil MCP Endpoint dari `xiaozhi.me`**:
   - Masuk ke **https://xiaozhi.me** → pilih perangkat/agen Xiaozhi kamu → **Configure**.
   - Salin URL **MCP Endpoint**, formatnya seperti:
     ```text
     wss://api.xiaozhi.me/mcp/?token=TOKEN_KAMU
     ```
   - *(Jaga kerahasiaan URL/token ini — jangan dibagikan atau di-commit ke GitHub!)*
2. **Jalankan XiaoDesk**:
   - Ketik **`xiaodesk start`** di terminal baru (atau klik ganda **`start.bat`** di Windows / `./start.sh` di macOS).
   - Karena belum ada MCP tersimpan, **GUI XiaoDesk otomatis terbuka**.
3. **Tempel & Verifikasi**:
   - Tempel URL **MCP Endpoint** ke kolom input (ada tombol **Lihat / Sembunyikan**).
   - Klik **Simpan & Hubungkan**.
   - Tunggu sampai indikator berubah menjadi **ceklis hijau** (*Berhasil Terhubung ke Server*). URL otomatis tersimpan aman ke `config.json`.
4. **Salin Instruksi ke `xiaozhi.me` → Configure**:
   - Setelah terhubung, kartu hijau **Instruksi Konfigurasi Xiaozhi (xiaozhi.me)** otomatis muncul di GUI.
   - Klik **Salin Instruksi** → klik **Buka xiaozhi.me** → pilih **Configure** → tempel ke kolom instruksi/karakter Xiaozhi → simpan.
   - *(Atau salin manual dari kotak di bawah ini.)*
5. **Selesai! Mode Pintar Aktif**:
   - Di pemakaian berikutnya, cukup ketik **`xiaodesk start`** — XiaoDesk **langsung berjalan di jendela terminal tanpa membuka GUI** sampai kamu menghapus endpoint dengan **`xiaodesk delete`** (atau tombol **Hapus MCP** di GUI).

### Teks Instruksi untuk `xiaozhi.me` (Configure)
```text
Di awal tugas atau saat diminta melanjutkan pekerjaan, panggil memory.get_recent dulu agar tahu tanggal/waktu, konteks terakhir, kebiasaan user, dan pola gagal yang harus dihindari.
Sebelum membuka situs atau aplikasi yang disebut user, cek skills.find jika ragu.
Jika suatu cara gagal, jangan ulangi pola yang sama; gunakan alternatif (mis. ego.inspect_dom untuk tombol kecil di browser).
Setelah tugas penting selesai, simpan ringkasan & langkah lanjut lewat memory.save_note (folder='sessions'), dan simpan SOP/hasil/kesalahan lewat skills.save (outcome='success'|'fail', failed_approaches='...').
Jika user bertanya cara buka dashboard/log/settingan, panggil xiaodesk.help atau xiaodesk.open_panel; JANGAN pernah menjalankan xiaodesk delete atau mengubah config.json/.env — minta user melakukannya sendiri.
```

---

## Perintah Terminal (`xiaodesk`)

| Perintah | Fungsi |
| :--- | :--- |
| `xiaodesk start` (atau `start.bat` / `./start.sh`) | **Smart start**: buka GUI jika MCP belum diisi; langsung jalan di terminal (tanpa GUI) jika MCP sudah tersimpan |
| `xiaodesk web` | Buka **Dashboard Web lokal** (`127.0.0.1`, 0 dependensi) untuk cek **File Buatan**, **Riwayat & Catatan**, **Log Aktivitas**, dan **Kebiasaan & Pelajaran** |
| `xiaodesk open [output\|vault\|logs]` | Buka folder **`Documents/XiaoDesk/`** di File Explorer / Finder |
| `xiaodesk logs [--copy] [--failed]` | Tampilkan log aktivitas terbaru di terminal (tambah `--copy` untuk langsung salin) |
| `xiaodesk history [--copy]` | Tampilkan ringkasan riwayat & file buatan terbaru |
| `xiaodesk delete` | Hapus MCP Endpoint tersimpan (`config.json` & `.env`) agar `start` membuka GUI lagi (alias: `delete-mcp`, `clear-mcp`, `hapus-mcp`, `reset-mcp`) |
| `xiaodesk update` | Update kode (`git pull --ff-only`) & dependensi Python (pakai `--no-deps` untuk lewati pip) |
| `xiaodesk status` | Cek status MCP (token disamarkan), lokasi folder data, & jumlah tool aktif |
| `xiaodesk gui` | Paksa buka GUI walaupun MCP sudah tersimpan |
| `xiaodesk doctor` (atau `doctor.bat` / `./doctor.sh`) | Cek dependensi, Ego Lite, endpoint, & jumlah tool |
| `xiaodesk list-tools` | Tampilkan semua tool aktif & ukuran JSON `tools/list` |
| `xiaodesk stdio` | Server MCP stdio standar (`mcp_pipe.py`, Claude, Antigravity, `xiaozhi-esp32-server`) |

> Semua flag lama (`--gui`, `--headless`, `--stdio`, `--doctor`, `--list-tools`, `--endpoint`, `--config`) tetap didukung.

---

## Troubleshooting Singkat

- **`xiaodesk` tidak dikenali di terminal:** tutup lalu buka jendela terminal baru agar `PATH` terbaca.
- **HTTP 401 / 403 atau koneksi langsung ditutup:** token MCP salah/kedaluwarsa. Salin ulang URL MCP Endpoint dari `xiaozhi.me` → **Configure**, lalu tekan `xiaodesk delete` → `xiaodesk start`.
- **Ego Lite tidak ditemukan:** unduh dari https://lite.ego.app/download, lalu cek ulang dengan `xiaodesk doctor`.
- **macOS GUI gagal membuka `tkinter`:** jalankan `brew install python-tk`.

---

## Penggunaan Beretika & Keamanan

XiaoDesk memberi kemampuan otomasi kuat atas PC dan browser kamu. Harap gunakan secara bertanggung jawab:
- **Hanya gunakan pada perangkat, akun, file, dan website milikmu sendiri atau yang sudah diberi izin eksplisit.**
- **Jangan gunakan** untuk melewati kontrol akses, autentikasi, anti-bot/CAPTCHA, atau melanggar *Terms of Service* situs web.
- **Jaga rahasia token:** jangan bagikan URL `?token=...` ke publik. File `config.json`, `.env`, `data/`, dan `logs/` sudah dikecualikan di `.gitignore`.
- **Prinsip akses minimal:** matikan tool berhak akses tinggi (mis. `dev.run_command` atau `desktop.lock_screen`) lewat tombol **Pengaturan Tool** di GUI atau `disabled_tools` di `config.json` jika tidak dibutuhkan.
- **Privasi lokal:** koneksi hanya keluar ke endpoint Xiaozhi milikmu; Dashboard `xiaodesk web` hanya aktif di `127.0.0.1`; token & password otomatis disamarkan (`***`) di log dan catatan vault.

Lihat [SECURITY.md](./SECURITY.md), [CONTRIBUTING.md](./CONTRIBUTING.md), dan [CODE_OF_CONDUCT.md](./CODE_OF_CONDUCT.md) untuk kebijakan lengkap.

---

## Arsitektur & Lisensi

- Lihat [ARCHITECTURE.md](./ARCHITECTURE.md) untuk diagram alir dan perbandingan pemangkasan dari `py-xiaozhi` / `xiaovox`.
- Dirilis di bawah **[MIT License](./LICENSE)**.
- Kredit & terima kasih kepada proyek sumber terbuka [**py-xiaozhi**](https://github.com/huangjunsen0406/py-xiaozhi) (Junsen) dan **XiaoVox**.
