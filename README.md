# Bothost — Docker-free personal Telegram bot runner

This repository contains a **single-file, admin-only personal runner**. It does not use Docker.

## Important safety boundary

This is **not public multi-user hosting**. Python scripts run as child processes with the same operating-system permissions as the manager. A script can read or modify files accessible to that OS account, use its network access, and consume resources. Only run code you personally wrote or have carefully reviewed. Do not let other people upload scripts. Do not run this on a device/account containing secrets or important files.

For public hosting of untrusted user code, use a properly isolated container/VM per user with network egress controls. Removing Docker does not preserve isolation.

## Requirements

- Python 3.10+
- Git (only needed for GitHub imports)
- A Telegram bot token from BotFather
- Your Telegram numeric user ID

Install:

```bash
pip install -r requirements.txt
```

Set environment variables (Termux example):

```bash
export TELEGRAM_BOT_TOKEN="YOUR_BOT_TOKEN"
export ADMIN_IDS="YOUR_TELEGRAM_USER_ID"
python bot.py
```

## Telegram dashboard

Send `/start` to open the interactive dashboard. Use the inline buttons to:

- Upload a trusted `.py` file
- Import a public GitHub repository containing root `bot.py`
- View saved bots and their running/stopped status
- Start, stop, restart, view recent logs, and delete scripts
- Open Help and return to the dashboard

The original commands remain available: `/github URL`, `/bots`, `/startbot ID`, `/stopbot ID`, `/restartbot ID`, `/logs ID`, and `/deletebot ID`.

Data is stored in `./bothost-data` by default. Set `BOTHOST_DATA` to change it.

## Limitations

- Processes started by this manager are tracked only for the current manager session.
- No automatic restart after the manager or phone restarts.
- No dependency installation from uploaded requirements files.
- The process limit is a convenience, not a security boundary.
- On Android, keep Termux running and disable battery optimization for long-running personal tests.
