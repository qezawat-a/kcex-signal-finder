#!/data/data/com.termux/files/usr/bin/bash
# One-shot installer for Android Termux (no compiled dependencies needed).
# Usage: cd ~/kcex-signal-finder && bash scripts/termux-install.sh
set -e
pkg update -y && pkg install -y python termux-api
pip install --upgrade pip
pip install -r requirements.txt PySocks
[ -f .env ] || cp .env.example .env
mkdir -p ~/.shortcuts
cat > ~/.shortcuts/kcex-summary <<'SH'
#!/data/data/com.termux/files/usr/bin/bash
cd ~/kcex-signal-finder && termux-notification --title "KCEX" --content "$(python -m kcex_agent cmd /summary)"
SH
cat > ~/.shortcuts/kcex-start <<'SH'
#!/data/data/com.termux/files/usr/bin/bash
cd ~/kcex-signal-finder && termux-wake-lock && python -m kcex_agent
SH
chmod +x ~/.shortcuts/kcex-summary ~/.shortcuts/kcex-start
echo "Edit .env (API_TOKEN, optional TELEGRAM_BOT_TOKEN / LLM_API_KEY / KCEX_PROXY), then run:"
echo "  python -m kcex_agent --check"
echo "  termux-wake-lock && python -m kcex_agent"
