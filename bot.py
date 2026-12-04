#!/usr/bin/env python3
"""BotHost — Docker-free, ADMIN-ONLY personal runner.

WARNING: Uploaded Python programs execute with the same OS permissions as this
manager. Use only scripts you personally trust. This is NOT public multi-user hosting.
"""
import asyncio, getpass, json, logging, os, re, shutil, signal, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlparse
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters

CONFIG_FILE = Path(__file__).resolve().with_name("bothost-config.json")

def load_settings():
    """Load local first-run settings; prompt safely in an interactive terminal."""
    settings = {}
    if CONFIG_FILE.exists():
        try:
            settings = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if not isinstance(settings, dict):
                settings = {}
        except (OSError, json.JSONDecodeError):
            print("⚠️ Could not read bothost-config.json; starting setup again.")

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or str(settings.get("telegram_bot_token", "")).strip()
    admin_ids = os.getenv("ADMIN_IDS", "").strip() or str(settings.get("admin_ids", "")).strip()

    if not token or not admin_ids:
        if not sys.stdin.isatty():
            raise SystemExit(
                "First-run setup needs an interactive Termux terminal. Run: python bot.py"
            )
        print("\n🚀 BotHost first-time setup")
        print("Settings are saved locally in bothost-config.json (never upload this file).")
        if not token:
            while not token:
                token = getpass.getpass("Telegram bot token (input hidden): ").strip()
                if not token:
                    print("Token cannot be empty.")
        if not admin_ids:
            while not admin_ids:
                admin_ids = input("Your Telegram numeric admin ID: ").strip()
                ids = [x.strip() for x in admin_ids.split(",")]
                if not ids or not all(x.isdigit() for x in ids):
                    print("Enter numeric Telegram user ID(s), comma-separated.")
                    admin_ids = ""
        settings["telegram_bot_token"] = token
        settings["admin_ids"] = admin_ids

    def ask_number(env_name, key, prompt, default, minimum=1):
        env_value = os.getenv(env_name)
        current = env_value if env_value is not None else settings.get(key, default)
        if sys.stdin.isatty() and key not in settings and env_value is None:
            while True:
                raw = input(f"{prompt} [{default}]: ").strip()
                if not raw:
                    return default
                try:
                    value = int(raw)
                    if value >= minimum:
                        settings[key] = value
                        return value
                except ValueError:
                    pass
                print(f"Enter a whole number >= {minimum}.")
        try:
            value = int(current)
            return value if value >= minimum else default
        except (TypeError, ValueError):
            return default

    data_folder = os.getenv("BOTHOST_DATA") or settings.get("data_folder", "./bothost-data")
    if sys.stdin.isatty() and "data_folder" not in settings and not os.getenv("BOTHOST_DATA"):
        data_folder = input(f"Bot data folder [{data_folder}]: ").strip() or data_folder
        settings["data_folder"] = data_folder
    support = os.getenv("BOTHOST_SUPPORT") or settings.get("support_username", "@MEGHABHAILODDER")
    if sys.stdin.isatty() and "support_username" not in settings and not os.getenv("BOTHOST_SUPPORT"):
        support = input(f"Support username [{support}]: ").strip() or support
        settings["support_username"] = support

    max_procs = ask_number("MAX_RUNNING_BOTS", "max_running_bots", "Maximum running bots", 3)
    max_bytes_kb = ask_number("MAX_UPLOAD_KB", "max_upload_kb", "Maximum upload size in KB", 256)
    auto_start = bool(settings.get("auto_start_uploads", False))
    if sys.stdin.isatty() and "auto_start_uploads" not in settings:
        answer = input("Automatically start uploaded Python files after upload? (y/N): ").strip().lower()
        auto_start = answer in ("y", "yes")
    settings.update({"telegram_bot_token": token, "admin_ids": admin_ids,
                     "data_folder": data_folder, "max_running_bots": max_procs,
                     "max_upload_kb": max_bytes_kb, "support_username": support,
                     "auto_start_uploads": auto_start})
    if not os.getenv("TELEGRAM_BOT_TOKEN") or not os.getenv("ADMIN_IDS"):
        CONFIG_FILE.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        try:
            CONFIG_FILE.chmod(0o600)
        except OSError:
            pass
        print(f"\n✅ Settings saved to {CONFIG_FILE}")
    return settings

SETTINGS = load_settings()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or str(SETTINGS.get("telegram_bot_token", "")).strip()
ADMINS_RAW = os.getenv("ADMIN_IDS", "").strip() or str(SETTINGS.get("admin_ids", ""))
ADMINS = {int(x.strip()) for x in ADMINS_RAW.split(",") if x.strip().isdigit()}
ROOT = Path(os.getenv("BOTHOST_DATA") or SETTINGS.get("data_folder", "./bothost-data")).resolve()
APPS = ROOT / "apps"
MAX_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(int(SETTINGS.get("max_upload_kb", 256)) * 1024)))
MAX_PROCS = int(os.getenv("MAX_RUNNING_BOTS", str(SETTINGS.get("max_running_bots", 3))))
SUPPORT_USERNAME = os.getenv("BOTHOST_SUPPORT") or SETTINGS.get("support_username", "@MEGHABHAILODDER")
AUTO_START_UPLOADS = os.getenv("AUTO_START_UPLOADS", str(SETTINGS.get("auto_start_uploads", False))).lower() in ("1", "true", "yes", "y")
BOT_USERNAME = "checking…"
PROCS = {}
STARTED_AT = time.time()
LOG = logging.getLogger("bothost")
if not TOKEN:
    raise SystemExit("Telegram bot token is missing.")
if not ADMINS:
    raise SystemExit("Set ADMIN_IDS to your own Telegram numeric user ID. Public hosting is disabled.")
APPS.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

def admin(update):
    return bool(update.effective_user and update.effective_user.id in ADMINS)

def botdir(bot_id):
    if not str(bot_id).isdigit():
        raise ValueError("Invalid bot ID.")
    p = (APPS / str(bot_id)).resolve()
    if APPS not in p.parents:
        raise ValueError("Invalid path.")
    return p

def all_bots():
    return sorted((p for p in APPS.iterdir() if p.is_dir() and p.name.isdigit()), key=lambda p:int(p.name))

def process_alive(bot_id):
    p = PROCS.get(str(bot_id))
    return bool(p and p.poll() is None)

def home_keyboard():
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("📤 Upload Python"), KeyboardButton("🔗 Import GitHub")],
            [KeyboardButton("📦 My Bots"), KeyboardButton("📊 Dashboard")],
            [KeyboardButton("❔ Help"), KeyboardButton("🆘 Support")]
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Choose a BotHost action..."
    )

async def show_home(message, edit=False):
    text = (
        "🚀 Welcome to the BotHost by Sandeep!\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Your personal Python bot management panel.\n\n"
        f"📦 Saved bots: {len(all_bots())}\n"
        f"🟢 Running bots: {sum(process_alive(p.name) for p in all_bots())}\n"
        f"⚙️ Concurrent bot limit: {MAX_PROCS}\n\n"
        "Use the keyboard below to manage your bots.\n\n"
        f"🤖 Connected bot: @{BOT_USERNAME}\n"
        f"💬 Support: {SUPPORT_USERNAME}"
    )
    # Telegram cannot attach a ReplyKeyboardMarkup to editMessageText.
    # Send a fresh dashboard message so the Home button always works.
    await message.reply_text(text, reply_markup=home_keyboard())


async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user:
        await update.effective_message.reply_text(
            f"Your Telegram user ID: {user.id}\n"
            "Set ADMIN_IDS to this number in Termux, then restart BotHost."
        )

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    LOG.exception("Telegram update handler failed", exc_info=context.error)

async def denied(update):
    await update.effective_message.reply_text("🔒 Admin-only personal runner. Your account is not authorized.")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return await denied(update)
    await show_home(update.effective_message)

async def upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return await denied(update)
    doc = update.effective_message.document
    if not doc.file_name or not doc.file_name.lower().endswith(".py"):
        return await update.effective_message.reply_text("Please upload a .py file.")
    if doc.file_size and doc.file_size > MAX_BYTES:
        return await update.effective_message.reply_text(f"File too large. Limit: {MAX_BYTES} bytes.")
    bot_id = str(max([int(p.name) for p in all_bots()] + [0]) + 1)
    dest = botdir(bot_id); dest.mkdir(parents=True)
    try:
        f = await context.bot.get_file(doc.file_id)
        await f.download_to_drive(custom_path=str(dest / "bot.py"))
        (dest / "bot.log").touch()
        await update.effective_message.reply_text(
            f"✅ Saved as **Bot #{bot_id}**.",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("▶️ Start bot", callback_data=f"act:start:{bot_id}")],
                [InlineKeyboardButton("📦 My Bots", callback_data="bots"),
                 InlineKeyboardButton("🏠 Home", callback_data="dashboard")]
            ]))
        if AUTO_START_UPLOADS:
            await update.effective_message.reply_text(
                "⚠️ Auto-start is enabled. Only run code you personally trust."
            )
            await start_script(update.effective_message, bot_id)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise

async def import_repo(update, context, url):
    u = urlparse(url)
    if u.scheme != "https" or u.netloc.lower() != "github.com" or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?", u.path):
        await update.effective_message.reply_text("Only standard public GitHub repository URLs are accepted.")
        return
    bot_id = str(max([int(p.name) for p in all_bots()] + [0]) + 1)
    dest = botdir(bot_id); dest.mkdir(parents=True)
    try:
        proc = await asyncio.create_subprocess_exec("git","clone","--depth","1",url,str(dest),
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT)
        out,_ = await asyncio.wait_for(proc.communicate(), timeout=90)
        if proc.returncode or not (dest/"bot.py").is_file():
            raise RuntimeError(out.decode(errors="replace")[-1000:] or "Repository must contain bot.py at its root.")
        await update.effective_message.reply_text(
            f"✅ Imported as **Bot #{bot_id}**. Review its code before starting.",
            parse_mode="Markdown", reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("▶️ Start bot", callback_data=f"act:start:{bot_id}")],
                [InlineKeyboardButton("📦 My Bots", callback_data="bots"),
                 InlineKeyboardButton("🏠 Home", callback_data="dashboard")]
            ]))
    except Exception as e:
        shutil.rmtree(dest, ignore_errors=True)
        await update.effective_message.reply_text(f"Import failed: {str(e)[:900]}")

async def github(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return await denied(update)
    if not context.args:
        context.user_data["awaiting_github"] = True
        return await update.effective_message.reply_text("🔗 Send the public GitHub repository URL. It must contain bot.py at its root.")
    await import_repo(update, context, context.args[0])


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return await denied(update)
    items = all_bots()
    running = sum(process_alive(p.name) for p in items)
    stopped = len(items) - running
    disk = shutil.disk_usage(ROOT)
    uptime = int(time.time() - STARTED_AT)
    hours, rem = divmod(uptime, 3600)
    minutes, seconds = divmod(rem, 60)
    text = (
        "🛡️ **BotHost Admin Panel**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🤖 Bot account: @{BOT_USERNAME}\n"
        f"📦 Saved bots: {len(items)}\n"
        f"🟢 Running: {running}\n"
        f"⚪ Stopped: {stopped}\n"
        f"⚙️ Running limit: {MAX_PROCS}\n"
        f"📏 Upload limit: {MAX_BYTES // 1024} KB\n"
        f"💾 Free storage: {disk.free // (1024 * 1024)} MB\n"
        f"🐍 Python: {sys.version.split()[0]}\n"
        f"⏱️ Manager uptime: {hours}h {minutes}m {seconds}s\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Admin access is restricted to configured ADMIN_IDS."
    )
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("📦 Manage Bots", callback_data="bots"),
         InlineKeyboardButton("🔄 Refresh", callback_data="adminpanel")],
        [InlineKeyboardButton("🏠 Home", callback_data="dashboard")]
    ])
    await update.effective_message.reply_text(text, parse_mode="Markdown", reply_markup=markup)

async def bots(update, context):
    if not admin(update): return await denied(update)
    await send_bots(update.effective_message)

async def send_bots(message, edit=False):
    items = all_bots()
    if not items:
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("📤 Upload Python", callback_data="upload")],
                                       [InlineKeyboardButton("🏠 Home", callback_data="dashboard")]])
        text = "📦 **Your Bots**\n\nNo scripts saved yet. Upload a trusted .py file or import a repository."
    else:
        rows=[]
        for p in items:
            bid=p.name
            state="🟢 Running" if process_alive(bid) else "⚪ Stopped"
            rows.append([InlineKeyboardButton(f"Bot #{bid} · {state}", callback_data=f"noop:{bid}")])
            rows.append([
                InlineKeyboardButton("▶️ Start" if not process_alive(bid) else "⏹ Stop",
                    callback_data=f"act:{'start' if not process_alive(bid) else 'stop'}:{bid}"),
                InlineKeyboardButton("🔄 Restart", callback_data=f"act:restart:{bid}"),
                InlineKeyboardButton("📄 Logs", callback_data=f"act:logs:{bid}")
            ])
            rows.append([InlineKeyboardButton("🔐 Environment / Secrets", callback_data=f"act:env:{bid}")])
            rows.append([InlineKeyboardButton("🗑 Delete", callback_data=f"confirmdelete:{bid}")])
        rows.append([InlineKeyboardButton("🔄 Refresh", callback_data="bots"),
                     InlineKeyboardButton("🏠 Home", callback_data="dashboard")])
        markup=InlineKeyboardMarkup(rows)
        text=f"📦 **Your Bots** · {len(items)} saved\nTap a bot action to manage it."
    if edit: await message.edit_text(text, reply_markup=markup, parse_mode="Markdown")
    else: await message.reply_text(text, reply_markup=markup, parse_mode="Markdown")

async def start_script(message, bid):
    folder=botdir(bid); script=folder/"bot.py"
    if not script.is_file(): return await message.reply_text("❌ Script not found.")
    if process_alive(bid): return await message.reply_text("ℹ️ Already running.")
    if sum(1 for k in PROCS if process_alive(k)) >= MAX_PROCS:
        return await message.reply_text("⚠️ Running bot limit reached.")
    # Per-bot secrets are loaded from a local JSON file and never printed to chat/logs.
    env = os.environ.copy()
    # Never pass the manager's Telegram token or admin list to hosted scripts.
    env.pop("TELEGRAM_BOT_TOKEN", None)
    env.pop("ADMIN_IDS", None)
    secret_file = folder / ".bot-env.json"
    if secret_file.exists():
        try:
            secrets = json.loads(secret_file.read_text(encoding="utf-8"))
            if not isinstance(secrets, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in secrets.items()
            ):
                raise ValueError("Secret file must contain string key/value pairs.")
            env.update(secrets)
        except Exception as e:
            return await message.reply_text(f"❌ Could not load this bot's environment secrets: {e}")
    fh = open(folder / "bot.log", "ab", buffering=0)
    try:
        p = subprocess.Popen(
            [sys.executable, "-u", str(script)],
            cwd=str(folder),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
        PROCS[bid] = p
    except Exception as e:
        await message.reply_text(f"❌ Start failed: {str(e)[:700]}")
        return
    finally:
        fh.close()

    # Detect immediate startup failures instead of reporting a false success.
    await asyncio.sleep(0.7)
    if p.poll() is not None:
        tail = (folder / "bot.log").read_bytes()[-1800:].decode(errors="replace")
        await message.reply_text(
            f"❌ Bot #{bid} exited during startup (exit code {p.returncode}).\n\n"
            f"Latest log output:\n{tail or '(no output)'}"
        )
        return
    await message.reply_text(f"🟢 Bot #{bid} started · PID {p.pid}")

async def stop_script(message, bid):
    p=PROCS.get(bid)
    if not p or p.poll() is not None:
        return await message.reply_text("ℹ️ Not running in this manager session.")
    try:
        os.killpg(p.pid, signal.SIGTERM)
        try:
            await asyncio.to_thread(p.wait, 8)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            await asyncio.to_thread(p.wait, 3)
        await message.reply_text(f"⏹ Bot #{bid} stopped.")
    except ProcessLookupError:
        await message.reply_text(f"ℹ️ Bot #{bid} had already stopped.")
    except Exception as e:
        await message.reply_text(f"❌ Stop failed: {e}")

async def action(update, context):
    q = update.callback_query
    if not admin(update):
        await q.answer("Not authorized.", show_alert=True)
        return

    # Acknowledge immediately so Telegram does not leave the button spinning.
    await q.answer()
    try:
        parts = (q.data or "").split(":")
        if parts[0] == "noop":
            return

        if parts[0] == "confirmdelete":
            if len(parts) != 2 or not parts[1].isdigit():
                await q.message.reply_text("Invalid bot ID.")
                return
            bid = parts[1]
            if not botdir(bid).is_dir():
                await q.message.reply_text("That bot no longer exists. Refresh My Bots.")
                return
            await q.message.reply_text(
                f"Delete Bot #{bid} and its files?",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("Yes, delete", callback_data=f"act:delete:{bid}"),
                    InlineKeyboardButton("Cancel", callback_data="bots")
                ]])
            )
            return

        if len(parts) != 3 or parts[0] != "act":
            await q.message.reply_text("Unknown button action. Refresh My Bots.")
            return

        verb, bid = parts[1], parts[2]
        if not bid.isdigit():
            await q.message.reply_text("Invalid bot ID.")
            return
        folder = botdir(bid)
        if not folder.is_dir():
            await q.message.reply_text("❌ Bot not found. Refresh My Bots.")
            return

        if verb == "start":
            await start_script(q.message, bid)
        elif verb == "stop":
            await stop_script(q.message, bid)
        elif verb == "restart":
            if process_alive(bid):
                await stop_script(q.message, bid)
            await start_script(q.message, bid)
        elif verb == "env":
            await q.message.reply_text(
                f"🔐 Secrets for Bot #{bid} are managed locally on your Termux device.\\n"
                f"Run: python env_manager.py {bid} set KEY_NAME\\n"
                f"List variable names: python env_manager.py {bid} list\\n"
                "Values are hidden and never displayed. Restart after changing secrets."
            )
            return
        elif verb == "logs":
            path = folder / "bot.log"
            output = path.read_bytes()[-3000:].decode(errors="replace") if path.exists() else ""
            await q.message.reply_text(output or "(No log output yet.)")
            return
        elif verb == "delete":
            p = PROCS.get(bid)
            if p and p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                    try:
                        await asyncio.to_thread(p.wait, 5)
                    except subprocess.TimeoutExpired:
                        os.killpg(p.pid, signal.SIGKILL)
                        await asyncio.to_thread(p.wait, 3)
                except ProcessLookupError:
                    pass
            shutil.rmtree(folder, ignore_errors=True)
            PROCS.pop(bid, None)
            await q.message.reply_text(f"🗑 Bot #{bid} deleted.")
        else:
            await q.message.reply_text("Unknown action.")
            return

        await send_bots(q.message)
    except Exception as exc:
        LOG.exception("Button action failed: %s", q.data)
        try:
            await q.message.reply_text(f"❌ Action failed: {str(exc)[:700]}")
        except Exception:
            LOG.exception("Could not send callback error message")

async def menu_callback(update, context):
    q=update.callback_query
    if not admin(update): return await q.answer("Not authorized.",show_alert=True)
    await q.answer()
    if q.data=="dashboard": await show_home(q.message,edit=True)
    elif q.data=="bots": await send_bots(q.message,edit=True)
    elif q.data=="upload":
        await q.message.reply_text("📤 Send your trusted Python script as a **.py document**.",parse_mode="Markdown")
    elif q.data=="github":
        context.user_data["awaiting_github"]=True
        await q.message.reply_text("🔗 Send the public GitHub repository URL. It must contain bot.py at its root.")
    elif q.data=="adminpanel":
        await admin_panel(update, context)
    elif q.data=="help":
        await q.message.reply_text(
            "❔ **BotHost Help**\n\n• Upload a .py document\n• Import a public GitHub repo containing bot.py\n"
            "• Open My Bots to start, stop, restart, view logs or delete scripts\n"
            "• /start returns to the dashboard\n\n"
            "🔒 Admin-only personal runner. Scripts run with the manager account's OS permissions. Only run code you trust.",
            parse_mode="Markdown",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home",callback_data="dashboard")]]))
    elif q.data=="noop": pass

async def text_input(update, context):
    if not admin(update): return await denied(update)
    value = update.effective_message.text.strip()
    if context.user_data.pop("awaiting_github",False):
        await import_repo(update,context,value)
    elif value == "📤 Upload Python":
        await update.effective_message.reply_text(
            "📤 Send your trusted Python script as a .py document.",
            reply_markup=home_keyboard()
        )
    elif value == "🔗 Import GitHub":
        context.user_data["awaiting_github"] = True
        await update.effective_message.reply_text(
            "🔗 Send the public GitHub repository URL. It must contain bot.py at its root.",
            reply_markup=home_keyboard()
        )
    elif value == "📦 My Bots":
        await send_bots(update.effective_message)
    elif value == "📊 Dashboard":
        await show_home(update.effective_message)
    elif value == "❔ Help":
        await update.effective_message.reply_text(
            "❔ BotHost Help\n\n"
            "• Upload a trusted .py file\n"
            "• Import a public GitHub repository with bot.py at its root\n"
            "• My Bots lets you start, stop, restart, view logs and delete scripts\n\n"
            "🔒 Admin-only personal runner. Scripts execute with this device account's permissions. "
            "Only run code you trust.\n\n"
            f"Support: {SUPPORT_USERNAME}",
            reply_markup=home_keyboard()
        )
    elif value == "🆘 Support":
        await update.effective_message.reply_text(
            f"🆘 BotHost Support\nContact: {SUPPORT_USERNAME}",
            reply_markup=home_keyboard()
        )
    else:
        await update.effective_message.reply_text(
            "Please choose an option from the BotHost keyboard, or send /start.",
            reply_markup=home_keyboard()
        )

async def startbot(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.effective_message.reply_text("Usage: /startbot ID")
    await start_script(update.effective_message,context.args[0])

async def stopbot(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.effective_message.reply_text("Usage: /stopbot ID")
    await stop_script(update.effective_message,context.args[0])

async def restartbot(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.effective_message.reply_text("Usage: /restartbot ID")
    bid=context.args[0]
    await stop_script(update.effective_message,bid)
    await start_script(update.effective_message,bid)

async def logs(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.effective_message.reply_text("Usage: /logs ID")
    path=botdir(context.args[0])/"bot.log"
    if not path.exists(): return await update.effective_message.reply_text("No log file.")
    await update.effective_message.reply_text(path.read_bytes()[-3000:].decode(errors="replace") or "(empty log)")

async def deletebot(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.effective_message.reply_text("Usage: /deletebot ID")
    bid=context.args[0]; p=PROCS.get(bid)
    if p and p.poll() is None:
        try: os.killpg(p.pid,signal.SIGTERM)
        except ProcessLookupError: pass
    shutil.rmtree(botdir(bid),ignore_errors=True); PROCS.pop(bid,None)
    await update.effective_message.reply_text(f"Deleted script {bid}.")

async def verify_bot_identity(app):
    """Validate the token with Telegram and record the connected bot identity."""
    global BOT_USERNAME
    me = await app.bot.get_me()
    BOT_USERNAME = me.username or str(me.id)
    LOG.info("Telegram token valid. Connected bot: @%s (ID: %s)", BOT_USERNAME, me.id)

async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Route every inline-button callback through one handler."""
    q = update.callback_query
    if not q:
        return
    data = q.data or ""
    LOG.info("Inline callback received: %s from user %s",
             data, update.effective_user.id if update.effective_user else "unknown")
    if data.startswith(("act:", "confirmdelete:")):
        return await action(update, context)
    return await menu_callback(update, context)


def main():
    app=Application.builder().token(TOKEN).post_init(verify_bot_identity).build()
    app.add_handler(CommandHandler("id",whoami))
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler("github",github))
    app.add_handler(CommandHandler("bots",bots))
    app.add_handler(CommandHandler("admin",admin_panel))
    app.add_handler(CommandHandler("startbot",startbot))
    app.add_handler(CommandHandler("stopbot",stopbot))
    app.add_handler(CommandHandler("restartbot",restartbot))
    app.add_handler(CommandHandler("logs",logs))
    app.add_handler(CommandHandler("deletebot",deletebot))
    # One callback router avoids pattern/group mismatches between button families.
    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_handler(MessageHandler(filters.Document.ALL,upload))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,text_input))
    app.add_error_handler(on_error)
    LOG.info("BotHost starting. Admin IDs configured: %s. Auto-start uploads: %s. Docker is not used.", len(ADMINS), AUTO_START_UPLOADS)
    asyncio.set_event_loop(asyncio.new_event_loop())
    app.run_polling()

if __name__=="__main__":
    main()
