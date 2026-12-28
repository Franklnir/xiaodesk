# Security & Ethical Use Policy

## Reporting a Vulnerability
If you discover a security issue in XiaoDesk, please **do not** open a public issue with exploit details or tokens. Instead, report it privately via GitHub Security Advisories on `https://github.com/Franklnir/xiaodesk/security/advisories`.

## Privacy & Security Model
- **Outbound-only MCP connection:** XiaoDesk connects outbound only to the WebSocket MCP Endpoint (`wss://...`) configured by the user.
- **Local-only Dashboard:** `xiaodesk web` binds strictly to `127.0.0.1` with `Host` validation, XSS escaping, and path-traversal guards.
- **Automatic Secret Redaction:** Tokens, passwords, API keys, and `Bearer` headers are automatically redacted (`***`) in terminal logs, GUI logs, `tool_calls.jsonl`, and Markdown memory files.
- **Least Privilege:** Review `disabled_tools` in `config.json` to disable high-privilege tools (such as `dev.run_command` or `desktop.lock_screen`) when not needed.
- **Never commit secrets:** `config.json`, `.env`, `data/`, and `logs/` are excluded by `.gitignore`.

## Ethical & Responsible Use
XiaoDesk provides powerful automation over your computer and browser. By using this project, you agree to:
- Operate only on computers, accounts, files, and websites you own or have explicit authorization to automate.
- Never use XiaoDesk to bypass authentication, access controls, rate limits, anti-bot challenges, or CAPTCHAs.
- Respect website Terms of Service, privacy laws, and the consent of others.
- Never share your Xiaozhi MCP Endpoint token (`?token=...`) publicly.
