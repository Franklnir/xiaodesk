#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "[ERROR] install.sh ini khusus untuk macOS. Di Windows gunakan install.bat atau install.ps1."
  echo "        Linux tidak didukung karena tidak tersedia Ego Lite."
  exit 2
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 belum ditemukan. Instal Python 3.10+ dari python.org atau Homebrew (brew install python)."
  exit 1
fi

if [[ ! -x ".venv/bin/python" ]]; then
  echo "[1/5] Membuat virtual environment .venv..."
  python3 -m venv .venv
else
  echo "[1/5] Virtual environment .venv sudah ada."
fi

echo "[2/5] Menginstal dependensi inti & Desktop Studio..."
".venv/bin/python" -m pip install --upgrade pip >/dev/null 2>&1 || true
".venv/bin/pip" install -r requirements.txt
if [[ -f "requirements-desktop.txt" ]]; then
  ".venv/bin/pip" install -r requirements-desktop.txt || echo "[WARN] Sebagian dependensi Desktop dilewati."
fi

if command -v node >/dev/null 2>&1 && [[ -f "src/desktop_app/wa_bridge/package.json" ]]; then
  echo "[3/5] Menyiapkan bridge WhatsApp lokal (Node.js)..."
  (cd "src/desktop_app/wa_bridge" && npm install --no-audit --no-fund --omit=dev) || true
else
  echo "[3/5] Node.js tidak ditemukan — bridge WhatsApp dilewati (opsional)."
fi

if [[ ! -f "config.json" && -f "config.example.json" ]]; then
  echo "[4/5] Membuat config.json dari config.example.json..."
  cp "config.example.json" "config.json"
else
  echo "[4/5] config.json sudah ada, dilewati."
fi

BIN_DIR="$HOME/.local/bin"
mkdir -p "$BIN_DIR"
echo "[5/5] Memasang perintah global 'xiaodesk' di $BIN_DIR/xiaodesk..."
cat > "$BIN_DIR/xiaodesk" <<EOF
#!/usr/bin/env bash
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
export XIAODESK_HOME="$APP_DIR"
exec "$APP_DIR/.venv/bin/python" "$APP_DIR/main.py" "\$@"
EOF
chmod +x "$BIN_DIR/xiaodesk" "$APP_DIR/start.sh" "$APP_DIR/doctor.sh"

for RC_FILE in "$HOME/.zshrc" "$HOME/.bash_profile"; do
  if [[ -f "$RC_FILE" ]] && ! grep -q 'HOME/.local/bin' "$RC_FILE"; then
    printf '\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$RC_FILE"
  fi
done
if [[ ! -f "$HOME/.zshrc" && "${SHELL:-}" == *zsh* ]]; then
  printf 'export PATH="$HOME/.local/bin:$PATH"\n' > "$HOME/.zshrc"
fi

if ! command -v ego-browser >/dev/null 2>&1 && [[ ! -x "/Applications/Ego.app/Contents/MacOS/ego-browser" ]]; then
  echo ""
  echo "[INFO] Ego Lite belum terdeteksi. Untuk kontrol browser penuh, unduh di:"
  echo "       https://lite.ego.app/download"
fi

if ! ".venv/bin/python" -c "import tkinter" >/dev/null 2>&1; then
  echo ""
  echo "[INFO] tkinter belum tersedia di Python ini (diperlukan untuk GUI pertama kali)."
  echo "       Jika memakai Homebrew Python, jalankan: brew install python-tk"
fi

echo ""
echo "[SELESAI] Buka terminal baru lalu jalankan:"
echo "  xiaodesk app     (buka Desktop Studio)"
echo "  xiaodesk start   (buka GUI saat pertama kali, terminal setelah MCP tersimpan)"
echo "  xiaodesk web     (buka dashboard lokal: File Buatan, Riwayat, & Log)"
echo "  xiaodesk open    (buka folder Documents/XiaoDesk)"
echo "  xiaodesk doctor  (cek kesiapan Ego Lite & izin)"
