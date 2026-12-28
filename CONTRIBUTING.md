# Contributing to XiaoDesk

Thank you for helping improve XiaoDesk!

## Platform Scope
XiaoDesk intentionally focuses on **Windows** and **macOS** (powered by Ego Lite). We do not maintain Linux-specific backends in order to keep installation simple and reliable without distro-specific dependencies.

## Guidelines
1. Keep dependencies lean (avoid heavy frameworks, audio/ML binaries, or unnecessary packages).
2. Never commit personal paths, tokens, `.env`, `config.json`, `data/`, or `logs/`.
3. Follow ethical automation standards — do not add features designed to bypass CAPTCHAs, authentication, or access controls.
4. Keep user data inside `Documents/XiaoDesk/` (`Output/`, `Riwayat/`, `Log/`).
5. Run the test suite before opening a pull request:
   ```bash
   python -m unittest discover -s tests -v
   ```
6. Make sure GitHub Actions CI passes on both Windows and macOS.
