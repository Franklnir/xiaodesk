# XiaoDesk Cloudflare Workers Relay (Zero-Domain, Free Tier)

Relay WebSocket real-time untuk menerima stream audio Opus dari ESP32 Xiaozhi ke aplikasi PC XiaoDesk **tanpa domain**, **tanpa `cloudflared`**, dan **100% kebal restart**.

## Cara Deploy (Cukup 1x oleh Developer)

```powershell
cd C:\Users\frank\xiaodesk\cloudflare-relay
npm install
npx wrangler login
npx wrangler deploy
```

Setelah deploy selesai, Cloudflare akan menampilkan alamat permanen gratis seperti:

```text
https://xiaodesk-relay.<subdomain-kamu>.workers.dev
```

Tempel alamat `wss://xiaodesk-relay.<subdomain-kamu>.workers.dev` ke:
1. Konstanta `DEFAULT_RELAY_URL` di `src/desktop_app/recording_service.py` (agar otomatis terisi untuk semua user yang instal XiaoDesk), atau
2. Langsung di UI XiaoDesk → **Perekaman** → **Pengaturan Relay & STT**.
