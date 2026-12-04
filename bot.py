#!/usr/bin/env python3
"""BotHost — Docker-free, ADMIN-ONLY personal bot runner.

WARNING: Uploaded Python programs execute with the same OS permissions as this
manager. This is suitable only for scripts you personally trust on a private
device/server. It is NOT safe for public multi-user hosting.
"""
import asyncio, logging, os, re, shutil, signal, subprocess, sys, tempfile
from pathlib import Path
from urllib.parse import urlparse
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
ROOT = Path(os.getenv("BOTHOST_DATA", "./bothost-data")).resolve()
APPS = ROOT / "apps"
MAX_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", "262144"))
MAX_PROCS = int(os.getenv("MAX_RUNNING_BOTS", "3"))
PROCS = {}  # bot_id -> subprocess.Popen
LOG = logging.getLogger("bothost")
if not TOKEN:
    raise SystemExit("Set TELEGRAM_BOT_TOKEN.")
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

async def denied(update):
    await update.effective_message.reply_text("Admin-only personal runner. Your account is not authorized.")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return await denied(update)
    await update.message.reply_text(
        "BotHost (Docker-free personal runner)\n\n"
        "Send a trusted .py file, or /github https://github.com/owner/repo\n"
        "/bots — list scripts\n/startbot ID — run\n/stopbot ID — stop\n"
        "/restartbot ID — restart\n/logs ID — recent output\n/deletebot ID — delete\n"
        "\nADMIN ONLY: scripts run with this account's OS permissions. Do not accept public uploads."
    )

async def upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return await denied(update)
    doc = update.message.document
    if not doc.file_name or not doc.file_name.lower().endswith(".py"):
        return await update.message.reply_text("Upload a .py file.")
    if doc.file_size and doc.file_size > MAX_BYTES:
        return await update.message.reply_text(f"File too large. Limit: {MAX_BYTES} bytes.")
    bot_id = str(max([int(p.name) for p in all_bots()] + [0]) + 1)
    dest = botdir(bot_id)
    dest.mkdir(parents=True)
    try:
        f = await context.bot.get_file(doc.file_id)
        await f.download_to_drive(custom_path=str(dest / "bot.py"))
        (dest / "bot.log").touch()
        await update.message.reply_text(f"Saved trusted script as ID {bot_id}. Start with /startbot {bot_id}")
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise

async def github(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return await denied(update)
    if not context.args: return await update.message.reply_text("Usage: /github https://github.com/owner/repo")
    url = context.args[0]
    u = urlparse(url)
    if u.scheme != "https" or u.netloc.lower() != "github.com" or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?", u.path):
        return await update.message.reply_text("Only standard public GitHub repository URLs are accepted.")
    bot_id = str(max([int(p.name) for p in all_bots()] + [0]) + 1)
    dest = botdir(bot_id); dest.mkdir(parents=True)
    try:
        proc = await asyncio.create_subprocess_exec("git","clone","--depth","1",url,str(dest),
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT)
        out,_ = await asyncio.wait_for(proc.communicate(), timeout=90)
        if proc.returncode or not (dest/"bot.py").is_file():
            raise RuntimeError(out.decode(errors="replace")[-1200:] or "Repository must contain bot.py at its root.")
        await update.message.reply_text(f"Imported repository as ID {bot_id}. Review its code before /startbot {bot_id}.")
    except Exception as e:
        shutil.rmtree(dest, ignore_errors=True)
        await update.message.reply_text(f"Import failed: {str(e)[:1000]}")

async def bots(update, context):
    if not admin(update): return await denied(update)
    rows = [f"{p.name}: {'RUNNING' if process_alive(p.name) else 'STOPPED'}" for p in all_bots()]
    await update.message.reply_text("\n".join(rows) if rows else "No scripts saved.")

async def startbot(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.message.reply_text("Usage: /startbot ID")
    bid=context.args[0]; folder=botdir(bid); script=folder/"bot.py"
    if not script.is_file(): return await update.message.reply_text("Script not found.")
    if process_alive(bid): return await update.message.reply_text("Already running.")
    if sum(1 for k in PROCS if process_alive(k)) >= MAX_PROCS:
        return await update.message.reply_text("Running bot limit reached.")
    logpath=folder/"bot.log"
    try:
        fh=open(logpath,"ab",buffering=0)
        # No shell is used. This is NOT a security sandbox: code has manager-user permissions.
        p=subprocess.Popen([sys.executable,"-u",str(script)],cwd=str(folder),
            stdin=subprocess.DEVNULL,stdout=fh,stderr=subprocess.STDOUT,
            start_new_session=True,close_fds=True)
        PROCS[bid]=p
        await update.message.reply_text(f"Started script {bid}; PID {p.pid}.")
    except Exception as e:
        await update.message.reply_text(f"Start failed: {str(e)[:800]}")

async def stopbot(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.message.reply_text("Usage: /stopbot ID")
    bid=context.args[0]; p=PROCS.get(bid)
    if not p or p.poll() is not None: return await update.message.reply_text("Not running in this manager session.")
    try:
        os.killpg(p.pid, signal.SIGTERM)
        try: await asyncio.to_thread(p.wait, 8)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
        await update.message.reply_text(f"Stopped script {bid}.")
    except Exception as e: await update.message.reply_text(f"Stop failed: {e}")

async def restartbot(update, context):
    if not admin(update): return await denied(update)
    await stopbot(update, context)
    await startbot(update, context)

async def logs(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.message.reply_text("Usage: /logs ID")
    path=botdir(context.args[0])/"bot.log"
    if not path.exists(): return await update.message.reply_text("No log file.")
    data=path.read_bytes()[-3000:].decode(errors="replace")
    await update.message.reply_text(data or "(empty log)")

async def deletebot(update, context):
    if not admin(update): return await denied(update)
    if not context.args or not context.args[0].isdigit(): return await update.message.reply_text("Usage: /deletebot ID")
    bid=context.args[0]; p=PROCS.get(bid)
    if p and p.poll() is None:
        try: os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError: pass
    shutil.rmtree(botdir(bid), ignore_errors=True)
    PROCS.pop(bid,None)
    await update.message.reply_text(f"Deleted script {bid}.")

def main():
    app=Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler("github",github))
    app.add_handler(CommandHandler("bots",bots))
    app.add_handler(CommandHandler("startbot",startbot))
    app.add_handler(CommandHandler("stopbot",stopbot))
    app.add_handler(CommandHandler("restartbot",restartbot))
    app.add_handler(CommandHandler("logs",logs))
    app.add_handler(CommandHandler("deletebot",deletebot))
    app.add_handler(MessageHandler(filters.Document.ALL,upload))
    LOG.info("BotHost personal runner started; Docker is not used.")
    asyncio.set_event_loop(asyncio.new_event_loop())
    app.run_polling()

if __name__=="__main__":
    main()
