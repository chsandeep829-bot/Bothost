#!/usr/bin/env python3
"""Local-only manager for per-bot environment secrets.

Examples:
  python env_manager.py 2 set TELEGRAM_BOT_TOKEN
  python env_manager.py 2 list
  python env_manager.py 2 delete TELEGRAM_BOT_TOKEN

Secret values are entered with hidden terminal input and stored in a per-bot
JSON file with owner-only permissions where the operating system supports it.
"""
import getpass
import json
import os
import re
import sys
from pathlib import Path

CONFIG_FILE = Path(__file__).resolve().with_name("bothost-config.json")


def data_root():
    if os.getenv("BOTHOST_DATA"):
        return Path(os.environ["BOTHOST_DATA"]).expanduser().resolve()
    try:
        config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        folder = config.get("data_folder", "./bothost-data")
    except (OSError, json.JSONDecodeError, AttributeError):
        folder = "./bothost-data"
    return Path(folder).expanduser().resolve()


def main():
    if len(sys.argv) < 3 or not sys.argv[1].isdigit():
        print("Usage: python env_manager.py BOT_ID set KEY | list | delete KEY")
        raise SystemExit(2)

    bot_id, action = sys.argv[1], sys.argv[2].lower()
    apps = data_root() / "apps"
    folder = (apps / bot_id).resolve()
    if apps.resolve() not in folder.parents or not folder.is_dir():
        print("Bot directory not found.")
        raise SystemExit(1)

    path = folder / ".bot-env.json"
    try:
        values = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(values, dict):
            raise ValueError("Invalid secrets file format.")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"Cannot read secrets file: {exc}")
        raise SystemExit(1)

    if action == "list":
        if values:
            print("Configured variable names (values are never shown):")
            for key in sorted(values):
                print(f"  - {key}")
        else:
            print("No environment variables configured for this bot.")
        return

    if action not in ("set", "delete") or len(sys.argv) != (4 if action in ("set", "delete") else 3):
        print("Usage: python env_manager.py BOT_ID set KEY | list | delete KEY")
        raise SystemExit(2)

    key = sys.argv[3]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", key):
        print("Invalid variable name. Use letters, digits and underscores; it cannot start with a digit.")
        raise SystemExit(2)

    if action == "set":
        value = getpass.getpass(f"Enter value for {key} (hidden): ")
        if not value:
            print("Empty values are not saved.")
            raise SystemExit(2)
        values[key] = value
        print(f"Saved {key} for Bot #{bot_id}. The value was not displayed.")
    else:
        if key not in values:
            print(f"{key} is not configured.")
            return
        del values[key]
        print(f"Deleted {key} for Bot #{bot_id}.")

    path.write_text(json.dumps(values, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        print("Warning: could not restrict secret-file permissions on this device.")


if __name__ == "__main__":
    main()
