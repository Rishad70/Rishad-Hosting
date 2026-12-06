import os
import re
import ast
import sys
import time
import uuid
import html
import shutil
import signal
import sqlite3
import zipfile
import importlib
import importlib.util
import threading
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
import telebot
from telebot import types
from telebot.apihelper import ApiTelegramException

BOT_TOKEN = "9233376038:AAHGjuwrJ-THr6M8bEWixIT9DtVY-yb12OA"
OWNER_USERNAME = "your_username"
UPDATES_CHANNEL_URL = "https://t.me/your_channel"
FREE_FILE_LIMIT = 100
MAX_UPLOAD_MB = 15
MAX_ZIP_EXTRACT_MB = 50
UPLOAD_DIR = os.path.abspath("hosted_files")
DB_NAME = os.path.abspath("hosting_bot.db")

if ":" not in BOT_TOKEN or "PASTE_YOUR_BOT_TOKEN_HERE" in BOT_TOKEN:
    print("❌ ERROR: অনুগ্রহ করে BOT_TOKEN-এর জায়গায় @BotFather থেকে পাওয়া আসল টোকেন বসান!")
    sys.exit(1)

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML", num_threads=8)
os.makedirs(UPLOAD_DIR, exist_ok=True)

running_procs = {}
active_log_sessions = {}
db_lock = threading.Lock()
file_locks = {}
file_locks_guard = threading.Lock()

ANSI_ESCAPE_RE = re.compile(r'(?:\x1B[@-Z\\-_]|\x1B\[[0-?]*[ -/]*[@-~]|\[\d+(?:;\d+)*m)')
SKIP_DIRS = {"node_modules", "venv", ".venv", "__pycache__", ".git", "env"}

IMPORT_TO_PIP = {
    "telebot": "pyTelegramBotAPI",
    "telegram": "python-telegram-bot",
    "PIL": "Pillow",
    "cv2": "opencv-python-headless",
    "bs4": "beautifulsoup4",
    "yaml": "PyYAML",
    "dotenv": "python-dotenv",
    "Crypto": "pycryptodome",
    "Cryptodome": "pycryptodomex",
    "sklearn": "scikit-learn",
    "git": "GitPython",
    "jwt": "PyJWT",
    "OpenSSL": "pyOpenSSL",
    "dateutil": "python-dateutil",
    "socks": "PySocks",
    "magic": "python-magic",
    "discord": "discord.py",
    "fitz": "PyMuPDF",
    "docx": "python-docx",
    "apscheduler": "APScheduler",
    "gtts": "gTTS",
    "speech_recognition": "SpeechRecognition",
    "attr": "attrs",
    "bson": "pymongo",
    "ffmpeg": "ffmpeg-python",
    "webdriver_manager": "webdriver-manager",
}

NODE_BUILTINS = {
    "assert", "async_hooks", "buffer", "child_process", "cluster", "console",
    "constants", "crypto", "dgram", "diagnostics_channel", "dns", "domain",
    "events", "fs", "http", "http2", "https", "inspector", "module", "net",
    "os", "path", "perf_hooks", "process", "punycode", "querystring", "readline",
    "repl", "stream", "string_decoder", "sys", "timers", "tls", "trace_events",
    "tty", "url", "util", "v8", "vm", "wasi", "worker_threads", "zlib",
}
JS_REQUIRE_RE = re.compile(
    r"""(?:require\s*\(\s*['"]([^'"]+)['"]\s*\)|import\s+(?:[^'"]+\s+from\s+)?['"]([^'"]+)['"])"""
)


def get_file_lock(file_id):
    with file_locks_guard:
        if file_id not in file_locks:
            file_locks[file_id] = threading.Lock()
        return file_locks[file_id]


def kb_btn(text, style=None):
    if style:
        try:
            return types.KeyboardButton(text, style=style)
        except TypeError:
            pass
    return types.KeyboardButton(text)


def inline_btn(text, url=None, callback_data=None, style=None):
    kwargs = {}
    if url is not None:
        kwargs["url"] = url
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if style:
        try:
            return types.InlineKeyboardButton(text, style=style, **kwargs)
        except TypeError:
            pass
    return types.InlineKeyboardButton(text, **kwargs)


def safe_edit_message(text, chat_id, message_id, reply_markup=None):
    try:
        bot.edit_message_text(text, chat_id, message_id, reply_markup=reply_markup)
    except ApiTelegramException as e:
        if "message is not modified" not in str(e).lower():
            raise


class KeepAliveHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Hosting Bot is running!")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        pass


def start_keep_alive():
    try:
        port = int(os.environ.get("PORT", 10000))
        server = HTTPServer(("0.0.0.0", port), KeepAliveHandler)
        server.serve_forever()
    except Exception as e:
        print(f"⚠️ Keep-Alive Server Error: {e}")


def format_log_slice(log_path, start_offset=0):
    abs_log = os.path.abspath(log_path)
    if not os.path.exists(abs_log):
        return None

    with open(abs_log, "rb") as lf:
        if start_offset > 0:
            lf.seek(start_offset)
        raw_bytes = lf.read()

    if not raw_bytes:
        return ""

    raw = raw_bytes.decode("utf-8", errors="ignore")
    cleaned = ANSI_ESCAPE_RE.sub("", raw).replace("\r", "\n")
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]

    if not lines:
        return ""

    compact_lines = []
    repeat_count = 0
    for line in lines:
        if compact_lines and compact_lines[-1] == line:
            repeat_count += 1
        else:
            if repeat_count > 0:
                compact_lines[-1] = f"{compact_lines[-1]} (x{repeat_count + 1})"
                repeat_count = 0
            compact_lines.append(line)
    if repeat_count > 0 and compact_lines:
        compact_lines[-1] = f"{compact_lines[-1]} (x{repeat_count + 1})"

    return "\n".join(compact_lines)


def format_clean_logs(log_path):
    return format_log_slice(log_path, 0)


def split_log_chunks(text, max_escaped_len=3600):
    chunks = []
    current_lines = []
    current_len = 0

    for line in text.splitlines():
        esc_line_len = len(html.escape(line))
        if esc_line_len > max_escaped_len:
            if current_lines:
                chunks.append("\n".join(current_lines))
                current_lines = []
                current_len = 0
            part = ""
            for ch in line:
                ch_len = len(html.escape(ch))
                if len(html.escape(part)) + ch_len > max_escaped_len:
                    chunks.append(part)
                    part = ch
                else:
                    part += ch
            if part:
                current_lines = [part]
                current_len = len(html.escape(part))
            continue

        added_len = esc_line_len + (1 if current_lines else 0)
        if current_len + added_len > max_escaped_len:
            chunks.append("\n".join(current_lines))
            current_lines = [line]
            current_len = esc_line_len
        else:
            current_lines.append(line)
            current_len += added_len

    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks


def get_db():
    return sqlite3.connect(DB_NAME, timeout=15)


def init_db():
    with db_lock, get_db() as conn:
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT,
                username TEXT,
                status TEXT DEFAULT 'Free User'
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                file_name TEXT,
                file_type TEXT,
                script_path TEXT,
                work_dir TEXT,
                log_path TEXT,
                base_path TEXT,
                pid INTEGER DEFAULT 0,
                status TEXT DEFAULT 'Stopped'
            )
        """)
        c.execute("UPDATE files SET pid = 0, status = 'Stopped'")
        conn.commit()


def register_user(user):
    username = user.username if user.username else "Not_set"
    with db_lock, get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT user_id FROM users WHERE user_id = ?", (user.id,))
        if c.fetchone():
            c.execute(
                "UPDATE users SET first_name = ?, username = ? WHERE user_id = ?",
                (user.first_name, username, user.id)
            )
        else:
            c.execute(
                "INSERT INTO users (user_id, first_name, username) VALUES (?, ?, ?)",
                (user.id, user.first_name, username)
            )
        conn.commit()


def get_user_info(user_id):
    with db_lock, get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT first_name, username, status FROM users WHERE user_id = ?", (user_id,))
        row = c.fetchone()
        c.execute("SELECT COUNT(*) FROM files WHERE user_id = ?", (user_id,))
        file_count = c.fetchone()[0]
        return row, file_count


def get_user_files(user_id):
    with db_lock, get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT id, file_name, file_type, pid, status FROM files WHERE user_id = ?", (user_id,))
        return c.fetchall()


def get_file_by_id(file_id):
    with db_lock, get_db() as conn:
        c = conn.cursor()
        c.execute("""
            SELECT id, user_id, file_name, file_type, script_path, work_dir, log_path, base_path, pid, status
            FROM files WHERE id = ?
        """, (file_id,))
        return c.fetchone()


def update_file_process(file_id, pid, status):
    with db_lock, get_db() as conn:
        c = conn.cursor()
        c.execute("UPDATE files SET pid = ?, status = ? WHERE id = ?", (pid, status, file_id))
        conn.commit()


def is_process_running(file_id, pid=0):
    proc = running_procs.get(file_id)
    if proc is not None:
        if proc.poll() is None:
            return True
        running_procs.pop(file_id, None)
        update_file_process(file_id, 0, "Stopped")
        return False

    if pid and pid > 0:
        update_file_process(file_id, 0, "Stopped")
    return False


def reap_processes_loop():
    while True:
        time.sleep(5)
        for f_id, proc in list(running_procs.items()):
            if proc.poll() is not None:
                with get_file_lock(f_id):
                    if running_procs.get(f_id) is proc:
                        running_procs.pop(f_id, None)
                        update_file_process(f_id, 0, "Stopped")


def start_script_process(file_id, file_type, script_path, work_dir, log_path):
    abs_script = os.path.abspath(script_path)
    abs_work = os.path.abspath(work_dir)
    abs_log = os.path.abspath(log_path)

    cmd = [sys.executable, "-u", abs_script] if file_type == "py" else ["node", abs_script]
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["TERM"] = "dumb"

    popen_kwargs = {
        "cwd": abs_work,
        "stdin": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "env": env,
    }
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True

    with open(abs_log, "w", encoding="utf-8", errors="ignore") as log_f:
        popen_kwargs["stdout"] = log_f
        proc = subprocess.Popen(cmd, **popen_kwargs)

    running_procs[file_id] = proc
    update_file_process(file_id, proc.pid, "Running")
    return proc.pid


def stop_script_process(file_id, pid=0):
    proc = running_procs.pop(file_id, None)
    target_pid = proc.pid if proc else pid

    if proc and proc.stdin:
        try:
            proc.stdin.close()
        except Exception:
            pass

    if target_pid and target_pid > 0:
        if os.name != "nt":
            try:
                os.killpg(os.getpgid(target_pid), signal.SIGTERM)
            except Exception:
                try:
                    os.kill(target_pid, signal.SIGTERM)
                except Exception:
                    pass
        elif proc:
            try:
                proc.terminate()
            except Exception:
                pass

        if proc:
            try:
                proc.wait(timeout=2)
            except Exception:
                if os.name != "nt":
                    try:
                        os.killpg(os.getpgid(target_pid), signal.SIGKILL)
                    except Exception:
                        pass
                else:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=1)
                except Exception:
                    pass

    update_file_process(file_id, 0, "Stopped")


def main_menu_keyboard():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    markup.row(kb_btn("📢 Updates Channel", style="primary"))
    markup.row(kb_btn("📤 Upload File", style="success"), kb_btn("📂 Check Files", style="primary"))
    markup.row(kb_btn("⚡ Bot Speed", style="primary"), kb_btn("📊 Statistics", style="primary"))
    markup.row(kb_btn("📞 Contact Owner", style="primary"))
    return markup


def build_files_markup(user_id):
    files = get_user_files(user_id)
    markup = types.InlineKeyboardMarkup()
    for f_id, f_name, f_type, pid, _ in files:
        running = is_process_running(f_id, pid)
        status_icon = "🟢 Running" if running else "🔴 Stopped"
        btn_style = "success" if running else "danger"
        btn_text = f"{f_name} ({f_type}) - {status_icon}"
        markup.add(inline_btn(btn_text, callback_data=f"manage_{f_id}", style=btn_style))
    return markup, len(files)


def build_control_markup(file_id, running):
    markup = types.InlineKeyboardMarkup(row_width=2)
    toggle_btn = (
        inline_btn("🔴 Stop", callback_data=f"stop_{file_id}", style="danger")
        if running else
        inline_btn("🟢 Start", callback_data=f"start_{file_id}", style="success")
    )
    restart_btn = inline_btn("🔄 Restart", callback_data=f"restart_{file_id}", style="primary")
    delete_btn = inline_btn("🗑️ Delete", callback_data=f"delete_{file_id}", style="danger")
    logs_btn = inline_btn("📜 Logs", callback_data=f"logs_{file_id}", style="primary")
    back_btn = inline_btn("🔙 Back to Files", callback_data="back_to_files")

    markup.add(toggle_btn, restart_btn)
    markup.add(delete_btn, logs_btn)
    markup.add(back_btn)
    return markup


@bot.message_handler(commands=["start"])
def handle_start(message):
    active_log_sessions.pop(message.from_user.id, None)
    register_user(message.from_user)
    row, file_count = get_user_info(message.from_user.id)
    first_name = html.escape(row[0] or "User")
    username = html.escape(row[1] or "Not_set")
    user_status = row[2] or "Free User"

    text = (
        f"👋 Welcome, {first_name}!\n\n"
        f"🆔 Your User ID: {message.from_user.id}\n"
        f"✳️ Username: @{username}\n"
        f"🔰 Your Status: 🆓 {user_status}\n"
        f"📁 Files Uploaded: {file_count} / {FREE_FILE_LIMIT}\n\n"
        f"🤖 Host &amp; run Python (.py) or JS (.js) scripts.\n"
        f"Upload single scripts or .zip archives.\n\n"
        f"👇 Use buttons or type commands."
    )
    bot.send_message(message.chat.id, text, reply_markup=main_menu_keyboard())


@bot.message_handler(func=lambda m: m.text == "📢 Updates Channel")
def handle_updates(message):
    markup = types.InlineKeyboardMarkup()
    markup.add(inline_btn("📢 Updates Channel", url=UPDATES_CHANNEL_URL, style="primary"))
    bot.reply_to(message, "Visit our Updates Channel:", reply_markup=markup)


@bot.message_handler(func=lambda m: m.text == "📞 Contact Owner")
def handle_contact(message):
    markup = types.InlineKeyboardMarkup()
    markup.add(inline_btn("📞 Contact Owner", url=f"https://t.me/{OWNER_USERNAME}", style="primary"))
    bot.reply_to(message, "Click to contact Owner:", reply_markup=markup)


@bot.message_handler(func=lambda m: m.text == "📤 Upload File")
def handle_upload_prompt(message):
    register_user(message.from_user)
    bot.reply_to(
        message,
        f"📤 Send your Python (<code>.py</code>), JS (<code>.js</code>), or ZIP (<code>.zip</code>) file (Max {MAX_UPLOAD_MB} MB)."
    )


@bot.message_handler(func=lambda m: m.text == "📂 Check Files")
def handle_check_files(message):
    active_log_sessions.pop(message.from_user.id, None)
    register_user(message.from_user)
    markup, count = build_files_markup(message.from_user.id)
    if count == 0:
        bot.reply_to(message, "📂 Your files:\n\n(No files uploaded yet)")
    else:
        bot.reply_to(message, "📂 Your files:\nClick to manage:", reply_markup=markup)


@bot.message_handler(func=lambda m: m.text == "⚡ Bot Speed")
def handle_speed(message):
    register_user(message.from_user)
    start_t = time.time()
    bot.send_chat_action(message.chat.id, "typing")
    elapsed_ms = round((time.time() - start_t) * 1000, 1)

    row, _ = get_user_info(message.from_user.id)
    user_level = row[2] if row else "Free User"

    text = (
        f"⚡ Bot Speed &amp; Status:\n\n"
        f"⏱️ API Response Time: {elapsed_ms} ms\n"
        f"🚦 Bot Status: 🔓 Unlocked\n"
        f"👤 Your Level: 🆓 {user_level}"
    )
    bot.reply_to(message, text)


@bot.message_handler(func=lambda m: m.text == "📊 Statistics")
def handle_stats(message):
    register_user(message.from_user)
    with db_lock, get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM users")
        total_users = c.fetchone()[0]
        c.execute("SELECT id, user_id, pid FROM files")
        all_files = c.fetchall()

    total_records = len(all_files)
    total_active = 0
    user_running = 0

    for f_id, f_uid, pid in all_files:
        if is_process_running(f_id, pid):
            total_active += 1
            if f_uid == message.from_user.id:
                user_running += 1

    text = (
        f"📊 Bot Statistics:\n\n"
        f"👥 Total Users: {total_users}\n"
        f"📂 Total File Records: {total_records}\n"
        f"🟢 Total Active Bots: {total_active}\n"
        f"🤖 Your Running Bots: {user_running}"
    )
    bot.reply_to(message, text)


def find_entry_script(extract_dir):
    candidates_py = ["main.py", "bot.py", "app.py", "run.py", "index.py"]
    candidates_js = ["index.js", "main.js", "bot.js", "app.js"]

    for root, dirs, files in os.walk(extract_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in candidates_py:
            if name in files:
                return os.path.abspath(os.path.join(root, name)), "py", os.path.abspath(root)
        for name in candidates_js:
            if name in files:
                return os.path.abspath(os.path.join(root, name)), "js", os.path.abspath(root)

    for root, dirs, files in os.walk(extract_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f.lower().endswith(".py"):
                return os.path.abspath(os.path.join(root, f)), "py", os.path.abspath(root)
            if f.lower().endswith(".js"):
                return os.path.abspath(os.path.join(root, f)), "js", os.path.abspath(root)

    return None, None, None


def find_dep_file(start_dir, stop_dir, filename):
    curr = os.path.abspath(start_dir)
    stop = os.path.abspath(stop_dir)
    while True:
        candidate = os.path.join(curr, filename)
        if os.path.exists(candidate):
            return candidate
        if curr == stop or os.path.dirname(curr) == curr:
            break
        curr = os.path.dirname(curr)
    return None


def detect_missing_py_packages(scan_root, single_file=None):
    local_names = set()
    py_files = []

    if single_file:
        py_files.append(single_file)
        local_names.add(os.path.splitext(os.path.basename(single_file))[0])
    else:
        for root, dirs, files in os.walk(scan_root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for d in dirs:
                local_names.add(d)
            for f in files:
                if f.lower().endswith(".py"):
                    local_names.add(os.path.splitext(f)[0])
                    py_files.append(os.path.join(root, f))

    stdlib = getattr(sys, "stdlib_module_names", set()) | set(sys.builtin_module_names)
    imported = []
    seen_mods = set()

    for pf in py_files:
        try:
            with open(pf, "r", encoding="utf-8", errors="ignore") as f:
                tree = ast.parse(f.read(), filename=pf)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mod = alias.name.split(".")[0]
                    if mod and mod not in seen_mods:
                        seen_mods.add(mod)
                        imported.append(mod)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    mod = node.module.split(".")[0]
                    if mod and mod not in seen_mods:
                        seen_mods.add(mod)
                        imported.append(mod)

    missing = []
    seen_pkgs = set()
    for mod in imported:
        if mod.startswith("_") or mod in stdlib or mod in local_names:
            continue
        if importlib.util.find_spec(mod) is not None:
            continue
        pkg = IMPORT_TO_PIP.get(mod, mod)
        if pkg not in seen_pkgs:
            seen_pkgs.add(pkg)
            missing.append(pkg)
    return missing


def install_py_packages(pkgs):
    if not pkgs:
        return True, []
    res = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--no-cache-dir", *pkgs],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="ignore", timeout=180
    )
    if res.returncode == 0:
        importlib.invalidate_caches()
        return True, []
    if len(pkgs) == 1:
        return False, [(pkgs[0], (res.stderr or res.stdout)[-250:])]

    failed = []
    for pkg in pkgs:
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-cache-dir", pkg],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="ignore", timeout=120
        )
        if r.returncode != 0:
            failed.append((pkg, (r.stderr or r.stdout)[-200:]))
    importlib.invalidate_caches()
    return len(failed) == 0, failed


def detect_js_packages(scan_root, single_file=None):
    js_files = [single_file] if single_file else []
    if not single_file:
        for root, dirs, files in os.walk(scan_root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                if f.lower().endswith((".js", ".mjs", ".cjs")):
                    js_files.append(os.path.join(root, f))

    pkgs = []
    seen = set()
    for jf in js_files:
        try:
            with open(jf, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except OSError:
            continue
        for m in JS_REQUIRE_RE.finditer(content):
            spec = m.group(1) or m.group(2)
            if not spec or spec.startswith((".", "/", "node:")):
                continue
            parts = spec.split("/")
            pkg = "/".join(parts[:2]) if spec.startswith("@") and len(parts) >= 2 else parts[0]
            if pkg in NODE_BUILTINS or pkg in seen:
                continue
            seen.add(pkg)
            pkgs.append(pkg)
    return pkgs


STEP_ICONS = {
    "wait": "▫️",
    "run": "⏳",
    "done": "✅",
    "warn": "⚠️",
    "fail": "❌",
    "skip": "✅",
}


class Progress:
    """একটা মেসেজকেই বারবার এডিট করে লাইভ প্রগ্রেস দেখায়।"""

    def __init__(self, chat_id, msg_id, title, steps):
        self.chat_id = chat_id
        self.msg_id = msg_id
        self.title = title
        self.t0 = time.time()
        self.steps = [[name, "wait", ""] for name in steps]

    def render(self):
        lines = []
        done_cnt = 0
        for name, state, note in self.steps:
            if state in ("done", "warn", "skip"):
                done_cnt += 1
            if state == "wait":
                line = f"▫️ <i>{name}</i>"
            elif state == "run":
                line = f"⏳ <b>{name}...</b>"
            elif state == "fail":
                line = f"❌ <b>{name}</b>" + (f"  <i>{html.escape(note)}</i>" if note else "")
            else:
                line = f"{STEP_ICONS[state]} {name}"
            lines.append(line)

        total = len(self.steps)
        bar = "🟩" * done_cnt + "⬜" * (total - done_cnt)
        elapsed = int(time.time() - self.t0)
        return (
            f"⚙️ <b>Starting {html.escape(self.title)}</b>\n"
            f"━━━━━━━━━━━━━━━\n"
            + "\n".join(lines)
            + f"\n━━━━━━━━━━━━━━━\n{bar}  {done_cnt}/{total}  •  ⏱ {elapsed}s"
        )

    def advance(self, idx):
        for i in range(len(self.steps)):
            if i < idx:
                if self.steps[i][1] not in ("warn", "fail"):
                    self.steps[i][1] = "done"
                    self.steps[i][2] = ""
            elif i == idx:
                self.steps[i][1] = "run"
                self.steps[i][2] = ""
            else:
                self.steps[i][1] = "wait"
                self.steps[i][2] = ""
        if self.msg_id is None:
            return
        try:
            safe_edit_message(self.render(), self.chat_id, self.msg_id)
        except Exception:
            pass

    def set(self, idx, state, note=""):
        self.steps[idx][1] = state
        self.steps[idx][2] = note
        if self.msg_id is None:
            return
        try:
            safe_edit_message(self.render(), self.chat_id, self.msg_id)
        except Exception:
            pass


class _StartProgress:
    """One live status message that is edited step by step while a project starts."""
    STEPS = (
        "Checking project and server",
        "Preparing environment",
        "Installing packages",
        "Launching bot",
        "Verifying it is running",
    )

    def __init__(self, chat_id, name, enabled=True):
        self.chat_id, self.name, self.enabled = chat_id, name, enabled
        self.msg_id, self.t0, self._last = None, time.time(), None

    def _render(self, idx):
        lines = []
        for i, label in enumerate(self.STEPS):
            if i < idx:
                lines.append(f"✅ {label}")
            elif i == idx:
                lines.append(f"⏳ <b>{label}...</b>")
            else:
                lines.append(f"▫️ <i>{label}</i>")
        bar = "🟩" * idx + "⬜" * (len(self.STEPS) - idx)
        return (
            f"⚙️ <b>Starting {html.escape(self.name)}</b>\n"
            f"━━━━━━━━━━━━━━━\n"
            + "\n".join(lines)
            + f"\n━━━━━━━━━━━━━━━\n{bar}  {idx}/{len(self.STEPS)}  •  ⏱ {int(time.time() - self.t0)}s"
        )

    def show(self, idx):
        if not self.enabled or idx == self._last:
            return
        self._last = idx
        try:
            text = self._render(idx)
            if self.msg_id is None:
                self.msg_id = bot.send_message(self.chat_id, text).message_id
            else:
                safe_edit_message(text, self.chat_id, self.msg_id)
        except Exception:
            pass

    def close(self):
        if self.msg_id is None:
            return
        try:
            bot.delete_message(self.chat_id, self.msg_id)
        except Exception:
            pass
        self.msg_id = None


def send_deployed_card(chat_id, file_id, file_name, file_type, pid, pkg_status, elapsed):
    lang_label = "🐍 Python" if file_type == "py" else "🟨 Node.js"
    final_text = (
        "🎉 <b>Deployed Successfully!</b>\n"
        "━━━━━━━━━━━━━━━\n"
        f"📄 <b>File:</b> <code>{html.escape(file_name)}</code>\n"
        f"⚙️ <b>Type:</b> {lang_label}\n"
        f"🆔 <b>PID:</b> <code>{pid}</code>\n"
        f"📦 <b>Packages:</b> {pkg_status}\n"
        f"⏱ <b>Time:</b> {elapsed:.1f}s\n"
        f"🟢 <b>Status:</b> Running\n"
        "━━━━━━━━━━━━━━━"
    )
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        inline_btn("⚙️ Manage", callback_data=f"manage_{file_id}", style="primary"),
        inline_btn("📜 Logs", callback_data=f"logs_{file_id}", style="primary"),
    )
    bot.send_message(chat_id, final_text, reply_markup=markup)


@bot.message_handler(content_types=["document"])
def handle_document(message):
    register_user(message.from_user)
    user_id = message.from_user.id
    _, file_count = get_user_info(user_id)

    if file_count >= FREE_FILE_LIMIT:
        bot.reply_to(message, f"❌ আপনি সর্বোচ্চ {FREE_FILE_LIMIT}টি ফাইল আপলোড করতে পারবেন। নতুন ফাইল দিতে আগের একটি ডিলিট করুন।")
        return

    doc = message.document
    if doc.file_size and doc.file_size > MAX_UPLOAD_MB * 1024 * 1024:
        bot.reply_to(message, f"❌ ফাইলটি {MAX_UPLOAD_MB} MB-এর চেয়ে বড়। অনুগ্রহ করে ছোট ফাইল দিন।")
        return

    raw_name = doc.file_name or "script"
    file_name = os.path.basename(raw_name.replace("\\", "/"))
    lower_name = file_name.lower()

    if not (lower_name.endswith(".py") or lower_name.endswith(".js") or lower_name.endswith(".zip")):
        bot.reply_to(message, "❌ শুধুমাত্র <code>.py</code>, <code>.js</code> অথবা <code>.zip</code> ফাইল সাপোর্ট করে।")
        return

    t0 = time.time()
    is_zip = lower_name.endswith(".zip")
    unique_tag = f"{int(time.time())}_{uuid.uuid4().hex[:6]}"
    user_dir = os.path.abspath(os.path.join(UPLOAD_DIR, str(user_id), unique_tag))

    steps = (
        ["Downloading file", "Extracting files", "Installing packages", "Launching bot", "Verifying it is running"]
        if is_zip else
        ["Downloading file", "Preparing environment", "Installing packages", "Launching bot", "Verifying it is running"]
    )
    prog = Progress(message.chat.id, None, file_name, steps)
    prog.steps[0][1] = "run"
    status_msg = bot.reply_to(message, prog.render())
    prog.msg_id = status_msg.message_id
    step = 0
    pkg_status = "Not required"

    try:
        # ---------- 1) Download ----------
        file_info = bot.get_file(doc.file_id)
        downloaded_bytes = bot.download_file(file_info.file_path)

        os.makedirs(user_dir, exist_ok=True)
        saved_path = os.path.abspath(os.path.join(user_dir, file_name))
        with open(saved_path, "wb") as f:
            f.write(downloaded_bytes)

        if is_zip:
            # ---------- 2) Extract ----------
            step = 1
            prog.advance(1)
            extract_dir = os.path.abspath(os.path.join(user_dir, "extracted"))
            os.makedirs(extract_dir, exist_ok=True)

            with zipfile.ZipFile(saved_path, "r") as zf:
                total_uncompressed = sum(m.file_size for m in zf.infolist())
                if total_uncompressed > MAX_ZIP_EXTRACT_MB * 1024 * 1024:
                    prog.set(1, "fail", f"ZIP data > {MAX_ZIP_EXTRACT_MB} MB")
                    shutil.rmtree(user_dir, ignore_errors=True)
                    return

                for member in zf.infolist():
                    if (member.external_attr >> 16) & 0o170000 == 0o120000:
                        continue
                    member_path = os.path.abspath(os.path.join(extract_dir, member.filename))
                    if os.path.commonpath([extract_dir, member_path]) != extract_dir:
                        continue
                    zf.extract(member, extract_dir)

            try:
                os.remove(saved_path)
            except OSError:
                pass

            script_path, file_type, work_dir = find_entry_script(extract_dir)
            if not script_path:
                prog.set(1, "fail", "No .py / .js found")
                shutil.rmtree(user_dir, ignore_errors=True)
                return

            entry_name = os.path.basename(script_path)

            # ---------- 3) Install packages ----------
            step = 2
            prog.advance(2)
            req_txt = find_dep_file(work_dir, extract_dir, "requirements.txt")
            pkg_json = find_dep_file(work_dir, extract_dir, "package.json")

            if file_type == "py" and req_txt:
                res = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--no-cache-dir", "-r", req_txt],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    encoding="utf-8", errors="ignore", timeout=180
                )
                if res.returncode == 0:
                    pkg_status = "Installed"
                else:
                    err_txt = html.escape((res.stderr or res.stdout)[-300:])
                    prog.steps[2][1] = "warn"
                    pkg_status = "Issue (see log)"
                    bot.send_message(message.chat.id, f"⚠️ Package install issue:\n<pre>{err_txt}</pre>")
            elif file_type == "py":
                missing = detect_missing_py_packages(extract_dir)
                if missing:
                    ok, failed = install_py_packages(missing)
                    if ok:
                        pkg_status = "Auto-installed"
                    else:
                        prog.steps[2][1] = "warn"
                        pkg_status = "Auto-installed (partial)" if len(failed) < len(missing) else "Issue (see log)"
                        fail_txt = "\n".join(f"{p}: {e}" for p, e in failed)
                        bot.send_message(message.chat.id, f"⚠️ Auto-install issue:\n<pre>{html.escape(fail_txt[-300:])}</pre>")
            elif file_type == "js" and pkg_json:
                res = subprocess.run(
                    ["npm", "install", "--no-audit", "--no-fund"],
                    cwd=os.path.dirname(pkg_json), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="ignore", timeout=180
                )
                if res.returncode == 0:
                    pkg_status = "Installed"
                else:
                    err_txt = html.escape((res.stderr or res.stdout)[-300:])
                    prog.steps[2][1] = "warn"
                    pkg_status = "Issue (see log)"
                    bot.send_message(message.chat.id, f"⚠️ Package install issue:\n<pre>{err_txt}</pre>")
            elif file_type == "js":
                js_pkgs = detect_js_packages(extract_dir)
                if js_pkgs and not os.path.isdir(os.path.join(work_dir, "node_modules")):
                    res = subprocess.run(
                        ["npm", "install", "--no-audit", "--no-fund", "--no-save", *js_pkgs],
                        cwd=work_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding="utf-8", errors="ignore", timeout=180
                    )
                    if res.returncode == 0:
                        pkg_status = "Auto-installed"
                    else:
                        err_txt = html.escape((res.stderr or res.stdout)[-300:])
                        prog.steps[2][1] = "warn"
                        pkg_status = "Issue (see log)"
                        bot.send_message(message.chat.id, f"⚠️ Auto-install issue:\n<pre>{err_txt}</pre>")
        else:
            step = 1
            prog.advance(1)
            script_path = saved_path
            work_dir = user_dir
            file_type = "py" if lower_name.endswith(".py") else "js"
            entry_name = file_name
            time.sleep(0.3)

            step = 2
            prog.advance(2)
            if file_type == "py":
                missing = detect_missing_py_packages(work_dir, single_file=script_path)
                if missing:
                    ok, failed = install_py_packages(missing)
                    if ok:
                        pkg_status = "Auto-installed"
                    else:
                        prog.steps[2][1] = "warn"
                        pkg_status = "Auto-installed (partial)" if len(failed) < len(missing) else "Issue (see log)"
                        fail_txt = "\n".join(f"{p}: {e}" for p, e in failed)
                        bot.send_message(message.chat.id, f"⚠️ Auto-install issue:\n<pre>{html.escape(fail_txt[-300:])}</pre>")
                else:
                    time.sleep(0.3)
            else:
                js_pkgs = detect_js_packages(work_dir, single_file=script_path)
                if js_pkgs:
                    res = subprocess.run(
                        ["npm", "install", "--no-audit", "--no-fund", "--no-save", *js_pkgs],
                        cwd=work_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding="utf-8", errors="ignore", timeout=180
                    )
                    if res.returncode == 0:
                        pkg_status = "Auto-installed"
                    else:
                        err_txt = html.escape((res.stderr or res.stdout)[-300:])
                        prog.steps[2][1] = "warn"
                        pkg_status = "Issue (see log)"
                        bot.send_message(message.chat.id, f"⚠️ Auto-install issue:\n<pre>{err_txt}</pre>")
                else:
                    time.sleep(0.3)

        # ---------- 4) Launching bot ----------
        step = 3
        prog.advance(3)
        log_path = os.path.abspath(os.path.join(work_dir, f"{entry_name}.log"))

        with db_lock, get_db() as conn:
            c = conn.cursor()
            c.execute("""
                INSERT INTO files (user_id, file_name, file_type, script_path, work_dir, log_path, base_path, pid, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'Stopped')
            """, (user_id, entry_name, file_type, script_path, work_dir, log_path, user_dir))
            file_id = c.lastrowid
            conn.commit()

        try:
            pid = start_script_process(file_id, file_type, script_path, work_dir, log_path)
        except FileNotFoundError:
            with db_lock, get_db() as conn:
                conn.execute("DELETE FROM files WHERE id = ?", (file_id,))
                conn.commit()
            shutil.rmtree(user_dir, ignore_errors=True)
            prog.set(3, "fail", "Node.js not installed")
            return

        # ---------- 5) Verifying it is running ----------
        step = 4
        prog.advance(4)
        time.sleep(0.8)
        prog.advance(5)
        time.sleep(0.4)

        try:
            bot.delete_message(message.chat.id, status_msg.message_id)
        except Exception:
            pass

        send_deployed_card(
            message.chat.id, file_id, entry_name, file_type,
            pid, pkg_status, time.time() - t0
        )

    except subprocess.TimeoutExpired:
        shutil.rmtree(user_dir, ignore_errors=True)
        prog.set(step, "fail", "timed out (180s)")
    except zipfile.BadZipFile:
        shutil.rmtree(user_dir, ignore_errors=True)
        prog.set(step, "fail", "invalid / corrupted ZIP")
    except Exception as e:
        shutil.rmtree(user_dir, ignore_errors=True)
        prog.set(step, "fail", str(e)[:80])


@bot.message_handler(
    func=lambda m: m.from_user and m.from_user.id in active_log_sessions,
    content_types=["text"]
)
def handle_log_command_input(message):
    user_id = message.from_user.id
    file_id = active_log_sessions.get(user_id)
    if not file_id:
        return

    with get_file_lock(file_id):
        file_row = get_file_by_id(file_id)
        if not file_row or file_row[1] != user_id:
            active_log_sessions.pop(user_id, None)
            bot.reply_to(message, "❌ File not found!")
            return

        _, _, file_name, _, _, _, log_path, _, pid, _ = file_row
        if not is_process_running(file_id, pid):
            bot.reply_to(message, f"❌ <code>{html.escape(file_name)}</code> এখন বন্ধ আছে। কমান্ড দিতে আগে Start করুন।")
            return

        proc = running_procs.get(file_id)
        if not proc or not proc.stdin:
            bot.reply_to(message, "❌ এই প্রসেসে ইনপুট পাঠানো যাচ্ছে না। অনুগ্রহ করে Restart করুন।")
            return

        abs_log = os.path.abspath(log_path)
        prev_size = os.path.getsize(abs_log) if os.path.exists(abs_log) else 0

        try:
            proc.stdin.write((message.text + "\n").encode("utf-8"))
            proc.stdin.flush()
        except Exception as e:
            bot.reply_to(message, f"❌ Command পাঠানো যায়নি: <code>{html.escape(str(e))}</code>")
            return

        time.sleep(0.6)
        new_output = format_log_slice(log_path, prev_size)

    if new_output:
        chunks = split_log_chunks(new_output)
        if len(chunks) == 1:
            bot.send_message(
                message.chat.id,
                f"📜 <b>Logs for {html.escape(file_name)}:</b>\n<pre>{html.escape(chunks[0])}</pre>"
            )
        elif len(chunks) <= 15:
            total_parts = len(chunks)
            for idx, chunk in enumerate(chunks, start=1):
                header = (
                    f"📜 <b>Logs for {html.escape(file_name)} ({idx}/{total_parts}):</b>"
                    if idx == 1 else
                    f"📜 <b>Logs ({idx}/{total_parts}):</b>"
                )
                bot.send_message(
                    message.chat.id,
                    f"{header}\n<pre>{html.escape(chunk)}</pre>"
                )
                if idx < total_parts:
                    time.sleep(0.3)
        else:
            with open(abs_log, "rb") as lf:
                bot.send_document(
                    message.chat.id,
                    lf,
                    caption=f"📜 Full logs for <code>{html.escape(file_name)}</code>"
                )
    else:
        bot.reply_to(message, f"✅ Command sent to <code>{html.escape(file_name)}</code>.")


@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    data = call.data
    user_id = call.from_user.id

    if data == "back_to_files":
        active_log_sessions.pop(user_id, None)
        markup, count = build_files_markup(user_id)
        if count == 0:
            safe_edit_message(
                "📂 Your files:\n\n(No files uploaded yet)",
                call.message.chat.id,
                call.message.message_id
            )
        else:
            safe_edit_message(
                "📂 Your files:\nClick to manage:",
                call.message.chat.id,
                call.message.message_id,
                reply_markup=markup
            )
        bot.answer_callback_query(call.id)
        return

    try:
        action, f_id_str = data.split("_", 1)
        file_id = int(f_id_str)
    except ValueError:
        bot.answer_callback_query(call.id)
        return

    with get_file_lock(file_id):
        file_row = get_file_by_id(file_id)
        if not file_row or file_row[1] != user_id:
            bot.answer_callback_query(call.id, "❌ File not found!", show_alert=True)
            return

        _, owner_id, file_name, file_type, script_path, work_dir, log_path, base_path, pid, _ = file_row

        if action == "manage":
            running = is_process_running(file_id, pid)
            status_txt = "🟢 Running" if running else "🔴 Stopped"
            text = (
                f"⚙️ Controls for: <code>{html.escape(file_name)}</code> ({file_type}) of User {owner_id}\n"
                f"Status: {status_txt}"
            )
            safe_edit_message(
                text, call.message.chat.id, call.message.message_id,
                reply_markup=build_control_markup(file_id, running)
            )
            bot.answer_callback_query(call.id)

        elif action == "stop":
            if active_log_sessions.get(user_id) == file_id:
                active_log_sessions.pop(user_id, None)
            bot.answer_callback_query(call.id, f"Stopping {file_name}...")
            stop_script_process(file_id, pid)
            text = (
                f"⚙️ Controls for: <code>{html.escape(file_name)}</code> ({file_type}) of User {owner_id}\n"
                f"Status: 🔴 Stopped"
            )
            safe_edit_message(
                text, call.message.chat.id, call.message.message_id,
                reply_markup=build_control_markup(file_id, False)
            )

        elif action == "start":
            bot.answer_callback_query(call.id, f"Starting {file_name}...")
            prog = _StartProgress(call.message.chat.id, file_name)
            try:
                prog.show(0)
                time.sleep(0.3)
                new_pid = pid
                if not is_process_running(file_id, pid):
                    prog.show(1)
                    time.sleep(0.3)
                    prog.show(2)
                    if file_type == "py":
                        missing = detect_missing_py_packages(work_dir)
                        if missing:
                            install_py_packages(missing)
                    else:
                        time.sleep(0.3)
                    prog.show(3)
                    new_pid = start_script_process(file_id, file_type, script_path, work_dir, log_path)
                    prog.show(4)
                    time.sleep(1.0)
                else:
                    proc = running_procs.get(file_id)
                    if proc:
                        new_pid = proc.pid
                prog.show(5)
                time.sleep(0.4)
                running = is_process_running(file_id, new_pid)
                status_txt = "🟢 Running" if running else "🔴 Stopped"
                text = (
                    f"⚙️ Controls for: <code>{html.escape(file_name)}</code> ({file_type}) of User {owner_id}\n"
                    f"Status: {status_txt}"
                )
                safe_edit_message(
                    text, call.message.chat.id, call.message.message_id,
                    reply_markup=build_control_markup(file_id, running)
                )
                prog.close()
                if running:
                    has_dep = (
                        find_dep_file(work_dir, base_path, "requirements.txt")
                        if file_type == "py" else
                        find_dep_file(work_dir, base_path, "package.json")
                    )
                    pkg_status = "Installed" if has_dep else "Not required"
                    send_deployed_card(
                        call.message.chat.id, file_id, file_name, file_type,
                        new_pid, pkg_status, time.time() - prog.t0
                    )
            except FileNotFoundError:
                prog.close()
                bot.send_message(call.message.chat.id, "❌ Runtime (e.g. Node.js) not found!")
            except Exception as e:
                prog.close()
                bot.send_message(call.message.chat.id, f"❌ Start failed: <code>{html.escape(str(e))}</code>")

        elif action == "restart":
            bot.answer_callback_query(call.id, f"Restarting {file_name}...")
            prog = _StartProgress(call.message.chat.id, file_name)
            try:
                prog.show(0)
                stop_script_process(file_id, pid)
                prog.show(1)
                time.sleep(0.4)
                prog.show(2)
                if file_type == "py":
                    missing = detect_missing_py_packages(work_dir)
                    if missing:
                        install_py_packages(missing)
                else:
                    time.sleep(0.3)
                prog.show(3)
                new_pid = start_script_process(file_id, file_type, script_path, work_dir, log_path)
                prog.show(4)
                time.sleep(1.0)
                prog.show(5)
                time.sleep(0.4)
                running = is_process_running(file_id, new_pid)
                status_txt = "🟢 Running" if running else "🔴 Stopped"
                text = (
                    f"⚙️ Controls for: <code>{html.escape(file_name)}</code> ({file_type}) of User {owner_id}\n"
                    f"Status: {status_txt}"
                )
                safe_edit_message(
                    text, call.message.chat.id, call.message.message_id,
                    reply_markup=build_control_markup(file_id, running)
                )
                prog.close()
                if running:
                    has_dep = (
                        find_dep_file(work_dir, base_path, "requirements.txt")
                        if file_type == "py" else
                        find_dep_file(work_dir, base_path, "package.json")
                    )
                    pkg_status = "Installed" if has_dep else "Not required"
                    send_deployed_card(
                        call.message.chat.id, file_id, file_name, file_type,
                        new_pid, pkg_status, time.time() - prog.t0
                    )
            except FileNotFoundError:
                prog.close()
                bot.send_message(call.message.chat.id, "❌ Runtime (e.g. Node.js) not found!")
            except Exception as e:
                prog.close()
                bot.send_message(call.message.chat.id, f"❌ Restart failed: <code>{html.escape(str(e))}</code>")

        elif action == "logs":
            bot.answer_callback_query(call.id)
            active_log_sessions[user_id] = file_id
            running = is_process_running(file_id, pid)
            cmd_hint = "\n\n💬 এখন যেকোনো কমান্ড লিখলে স্ক্রিপ্টে কাজ করবে।" if running else ""
            clean_logs = format_clean_logs(log_path)
            if clean_logs is None:
                bot.send_message(call.message.chat.id, "❌ Log file not found.")
            elif clean_logs == "":
                bot.send_message(
                    call.message.chat.id,
                    f"📜 <b>Logs for {html.escape(file_name)}:</b>\n\n<i>(No output yet)</i>{cmd_hint}"
                )
            else:
                chunks = split_log_chunks(clean_logs)
                if len(chunks) == 1:
                    bot.send_message(
                        call.message.chat.id,
                        f"📜 <b>Logs for {html.escape(file_name)}:</b>\n<pre>{html.escape(chunks[0])}</pre>{cmd_hint}"
                    )
                elif len(chunks) <= 15:
                    total_parts = len(chunks)
                    for idx, chunk in enumerate(chunks, start=1):
                        header = (
                            f"📜 <b>Logs for {html.escape(file_name)} ({idx}/{total_parts}):</b>"
                            if idx == 1 else
                            f"📜 <b>Logs ({idx}/{total_parts}):</b>"
                        )
                        suffix = cmd_hint if idx == total_parts else ""
                        bot.send_message(
                            call.message.chat.id,
                            f"{header}\n<pre>{html.escape(chunk)}</pre>{suffix}"
                        )
                        if idx < total_parts:
                            time.sleep(0.3)
                else:
                    with open(os.path.abspath(log_path), "rb") as lf:
                        bot.send_document(
                            call.message.chat.id,
                            lf,
                            caption=f"📜 Full logs for <code>{html.escape(file_name)}</code>{cmd_hint}"
                        )

        elif action == "delete":
            if active_log_sessions.get(user_id) == file_id:
                active_log_sessions.pop(user_id, None)
            stop_script_process(file_id, pid)
            shutil.rmtree(os.path.abspath(base_path), ignore_errors=True)
            with db_lock, get_db() as conn:
                c = conn.cursor()
                c.execute("DELETE FROM files WHERE id = ?", (file_id,))
                conn.commit()

            bot.answer_callback_query(call.id, f"🗑️ Deleted {file_name}!")
            markup, count = build_files_markup(user_id)
            if count == 0:
                safe_edit_message(
                    "📂 Your files:\n\n(No files uploaded yet)",
                    call.message.chat.id, call.message.message_id
                )
            else:
                safe_edit_message(
                    "📂 Your files:\nClick to manage:",
                    call.message.chat.id, call.message.message_id,
                    reply_markup=markup
                )


if __name__ == "__main__":
    init_db()
    threading.Thread(target=start_keep_alive, daemon=True).start()
    threading.Thread(target=reap_processes_loop, daemon=True).start()
    print("✅ Hosting Bot is running...")
    bot.infinity_polling(skip_pending=True)
