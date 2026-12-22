import os
import json
import re
import time
import shutil
import random
import asyncio
import logging
import threading
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from contextvars import ContextVar

from telethon import TelegramClient, events, Button, utils as tl_utils
from telethon.tl.functions.channels import CreateChannelRequest, InviteToChannelRequest
from telethon.tl.functions.messages import ExportChatInviteRequest, CheckChatInviteRequest
from telethon.errors import (
    SessionPasswordNeededError, PhoneCodeInvalidError, PhoneCodeExpiredError,
    FloodWaitError, ApiIdInvalidError, ChatWriteForbiddenError,
    PeerIdInvalidError, ChannelPrivateError, QueryIdInvalidError,
    PeerFloodError, UserBannedInChannelError, RPCError, SlowModeWaitError
)
from telethon.network import ConnectionTcpObfuscated

logging.getLogger("telethon").setLevel(logging.ERROR)

BOT_TOKEN = "8754968873:AAGqmr7_a1RB4fW3uij1Sm91z1kdAbvgymM"
API_ID = 34001399
API_HASH = "4c0b01550fcbe8a6c8ef766408c990be"

APP_VERSION = "10.14.5"
DEVICE_MODEL = "Samsung SM-G998B"
SYSTEM_VERSION = "SDK 33"
SUDO_ID = 1920665874

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def _p(name):
    return name if os.path.isabs(name) else os.path.join(BASE_DIR, name)

def _session_path(name):
    if not name:
        return None
    b = os.path.basename(str(name))
    if b.endswith(".session"):
        b = b[:-8]
    return os.path.join(BASE_DIR, b)

DB_FILE = _p("accounts_data.json")
SUPERS_FILE = _p("supers_data.json")
SETTINGS_FILE = _p("settings_data.json")
MESSAGES_FILE = _p("post_messages.json")
REPLIES_FILE = _p("replies_data.json")
STORAGE_FILE = _p("storage_data.json")
USERS_FILE = _p("users_data.json")

COLORS_USERS_KEY = "__colors_users__"
CURRENT_UI_USER_ID = ContextVar("current_ui_user_id", default=None)

# ✅ جلسة البوت بالذاكرة فقط لمنع database locked
bot = TelegramClient(None, API_ID, API_HASH)

def start_health_server():
    port = int(os.environ.get("PORT", "8080"))
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Bot is running")
        def log_message(self, *args):
            pass
    def run():
        try:
            HTTPServer(("0.0.0.0", port), H).serve_forever()
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()

def _get_session_file(chat_id, phone=None):
    if phone:
        clean = phone.replace("+", "").replace(" ", "").replace("-", "")
        return f"user_{chat_id}_{clean}"
    return f"user_{chat_id}"

db_cache = supers_cache = settings_cache = messages_cache = replies_cache = storage_cache = users_cache = None

def _read_json(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, (dict, list)) else {}
    except Exception:
        bak = path + ".bak"
        if os.path.exists(bak):
            try:
                with open(bak, "r", encoding="utf-8") as fb:
                    d = json.load(fb)
                    return d if isinstance(d, (dict, list)) else {}
            except Exception:
                pass
        return {}

def load_db(path, force=False):
    global db_cache, supers_cache, settings_cache, messages_cache, replies_cache, storage_cache, users_cache
    if not force:
        if path == DB_FILE and db_cache is not None: return db_cache
        if path == SUPERS_FILE and supers_cache is not None: return supers_cache
        if path == SETTINGS_FILE and settings_cache is not None: return settings_cache
        if path == MESSAGES_FILE and messages_cache is not None: return messages_cache
        if path == REPLIES_FILE and replies_cache is not None: return replies_cache
        if path == STORAGE_FILE and storage_cache is not None: return storage_cache
        if path == USERS_FILE and users_cache is not None: return users_cache
    res = _read_json(path)
    if path == DB_FILE: db_cache = res
    elif path == SUPERS_FILE: supers_cache = res
    elif path == SETTINGS_FILE: settings_cache = res
    elif path == MESSAGES_FILE: messages_cache = res
    elif path == REPLIES_FILE: replies_cache = res
    elif path == STORAGE_FILE: storage_cache = res
    elif path == USERS_FILE: users_cache = res
    return res

def save_db(data, path):
    global db_cache, supers_cache, settings_cache, messages_cache, replies_cache, storage_cache, users_cache
    if path == DB_FILE: db_cache = data
    elif path == SUPERS_FILE: supers_cache = data
    elif path == SETTINGS_FILE: settings_cache = data
    elif path == MESSAGES_FILE: messages_cache = data
    elif path == REPLIES_FILE: replies_cache = data
    elif path == STORAGE_FILE: storage_cache = data
    elif path == USERS_FILE: users_cache = data
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            try: os.fsync(f.fileno())
            except Exception: pass
        if os.path.exists(path):
            try: shutil.copy2(path, path + ".bak")
            except Exception: pass
        os.replace(tmp, path)
    except Exception as e:
        print(f"save_db error {path}: {e}")

user_states = {}
user_clients = {}
cached_groups = {}
publishing_tasks = {}
active_user_clients = {}
session_locks = {}
resolved_entities = {}
warmed_clients = set()
account_cooldowns = {}
peer_flood_counts = {}

def get_lock(p):
    if p not in session_locks:
        session_locks[p] = asyncio.Lock()
    return session_locks[p]

def get_colors(chat_id):
    try:
        return bool(load_db(SETTINGS_FILE).get(COLORS_USERS_KEY, {}).get(str(chat_id), True))
    except Exception:
        return True

def set_colors(chat_id, val):
    s = load_db(SETTINGS_FILE)
    s.setdefault(COLORS_USERS_KEY, {})[str(chat_id)] = bool(val)
    save_db(s, SETTINGS_FILE)

def is_publishing(chat_id):
    try:
        return bool(load_db(SETTINGS_FILE, force=True).get(str(chat_id), {}).get("publishing", False))
    except Exception:
        return False

def set_publishing(chat_id, val):
    s = load_db(SETTINGS_FILE, force=True)
    s.setdefault(str(chat_id), {})["publishing"] = bool(val)
    save_db(s, SETTINGS_FILE)

def get_timer(chat_id):
    return load_db(SETTINGS_FILE).get(str(chat_id), {}).get("timer", "10 ثوان")

def get_anti_ban(chat_id):
    return load_db(SETTINGS_FILE).get(str(chat_id), {}).get("anti_ban", False)

def parse_timer(t):
    t = str(t).strip().lower()
    if "-" in t:
        p = t.split("-")
        a, b = parse_timer(p[0]), parse_timer(p[1])
        return random.randint(min(a, b), max(a, b))
    nums = re.findall(r'\d+', t)
    n = int(nums[0]) if nums else 10
    if t.endswith("m") or "دقيق" in t:
        return n * 60
    return n

def btn_style(chat_id, color):
    if not get_colors(chat_id):
        return None
    return color if color in ("primary", "success", "danger") else None

def make_btn(chat_id, text, data, color=None):
    st = btn_style(chat_id, color)
    try:
        return Button.inline(text, data=data, style=st) if st else Button.inline(text, data=data)
    except Exception:
        return Button.inline(text, data=data)

def make_url(chat_id, text, url, color=None):
    st = btn_style(chat_id, color)
    try:
        return Button.url(text, url, style=st) if st else Button.url(text, url)
    except Exception:
        return Button.url(text, url)

def main_kb(chat_id=None):
    c = get_colors(chat_id) if chat_id else True
    rows = [
        [make_btn(chat_id, "حساباتي 👨‍💻", b"accounts", "primary"), make_btn(chat_id, "السوبرات الحالية 🐣", b"current_super", "primary")],
        [make_btn(chat_id, "إضافة سوبر 🐥", b"add_super", "danger"), make_btn(chat_id, "رسائل النشر 🐥", b"post_msg", "danger")],
        [make_btn(chat_id, "ضبط مدة النشر 🧑‍🍳", b"timer", "danger"), make_btn(chat_id, "إيقاف النشر 🍿", b"stop_post", "success")],
        [make_btn(chat_id, "بدء النشر 🐥", b"start_post", "success"), make_btn(chat_id, "الردود 🧑‍🏫", b"replies", "primary")],
        [make_btn(chat_id, "تخزين 📻", b"storage", "primary"), make_btn(chat_id, "إطفاء الألوان 🌸" if c else "تشغيل الألوان 🌸", b"toggle_colors", "success")],
        [make_url(chat_id, "المطوّر 🐥", "https://t.me/u_8_y", "success")]
    ]
    if str(chat_id) == str(SUDO_ID):
        rows.insert(-1, [make_btn(chat_id, "لوحة التحكم ⚙️", b"admin_panel", "danger")])
    return rows

def replies_kb(chat_id):
    rd = load_db(REPLIES_FILE).get(chat_id, {})
    st = "مفعل 🌸" if rd.get("welcome") else "معطل 🥊"
    return [
        [make_btn(chat_id, "الردود 👨‍🏫", b"list_replies", "success"), make_btn(chat_id, "اضف رد 👨‍🏫", b"add_reply", "success")],
        [make_btn(chat_id, "حذف الترحيب 🐥", b"del_welcome", "primary"), make_btn(chat_id, "إضافة ترحيب 👨‍🏫", b"add_welcome", "danger")],
        [make_btn(chat_id, "تجاهل شخص 🐥", b"add_ignore", "success")],
        [make_btn(chat_id, "الرئيسية 🧑‍🌾", b"go_home", "success")]
    ], st

def home_kb(chat_id):
    return [[make_btn(chat_id, "الرئيسية 🐥", b"go_home", "primary")]]

def post_kb(chat_id, show_stop=True):
    if show_stop:
        return [[make_btn(chat_id, "إيقاف 🛑", b"stop_post", "primary"), make_btn(chat_id, "الرئيسية 🐥", b"go_home", "danger")]]
    return [[make_btn(chat_id, "بدء 🥶", b"start_post", "primary"), make_btn(chat_id, "الرئيسية 🐥", b"go_home", "success")]]

def no_acc_kb(chat_id):
    return [[make_btn(chat_id, "إضافة حساب 🙋‍♂️", b"add_acc", "danger")], [make_btn(chat_id, "الرئيسية 🐥", b"go_home", "danger")]]

def group_link(ident, is_priv, link=None):
    if link: return link
    s = str(ident)
    if not is_priv and s.startswith("@"): return f"https://t.me/{s[1:]}"
    if s.startswith("-100"): return f"https://t.me/c/{s[4:]}/1"
    if s.startswith("-") and s[1:].isdigit(): return f"tg://openmessage?chat_id={s}"
    return None

def build_groups_page(chat_id, page=0):
    groups = cached_groups.get(chat_id, [])
    start, end = page * 10, page * 10 + 10
    cur = groups[start:end]
    supers = load_db(SUPERS_FILE).get(chat_id, [])
    added = {s.get("identifier") if isinstance(s, dict) else str(s) for s in supers}
    rows = []
    for idx, g in enumerate(cur):
        link = group_link(g["identifier"], g.get("is_private", False), g.get("link"))
        icon = "🔒" if g.get("is_private") else "🐥"
        if link:
            gb = make_url(chat_id, f"{g['title']} {icon}", link, "primary")
        else:
            gb = make_btn(chat_id, f"{g['title']} 🔒", b"private_info", "primary")
        if g["identifier"] in added:
            ab = make_btn(chat_id, "حذف 🐥", f"remove_sup_{idx}_{page}".encode(), "danger")
        else:
            ab = make_btn(chat_id, "إضافة 🧑‍🍳", f"save_sup_{idx}_{page}".encode(), "success")
        rows.append([gb, ab])
    nav = []
    if page > 0: nav.append(make_btn(chat_id, "السابق ⬅️", f"page_{page-1}".encode(), "primary"))
    if end < len(groups): nav.append(make_btn(chat_id, "التالي 👩‍🦽", f"page_{page+1}".encode(), "success"))
    if nav: rows.append(nav)
    rows.append([make_btn(chat_id, "إضافة يدويًا 🧑‍🍳", b"manual_add_super", "primary")])
    rows.append([make_btn(chat_id, "الرئيسية 🐥", b"go_home", "success")])
    return rows

async def safe_edit(event, text, buttons=None):
    try:
        await event.edit(text, buttons=buttons, link_preview=False)
    except Exception:
        try:
            await event.respond(text, buttons=buttons, link_preview=False)
        except Exception:
            pass

async def start_user_client(chat_id, session_file, username):
    sp = _session_path(session_file)
    if not sp: return None
    lock = get_lock(sp)
    async with lock:
        active_user_clients.setdefault(chat_id, {})
        ex = active_user_clients[chat_id].get(sp)
        if ex:
            try:
                if ex.is_connected(): return ex
                await ex.connect()
                if await ex.is_user_authorized(): return ex
            except Exception:
                pass
            try: await ex.disconnect()
            except Exception: pass
            active_user_clients[chat_id].pop(sp, None)

        cli = TelegramClient(
            sp, API_ID, API_HASH,
            device_model=DEVICE_MODEL, system_version=SYSTEM_VERSION,
            app_version=APP_VERSION, lang_code="ar", system_lang_code="ar-SA",
            connection=ConnectionTcpObfuscated
        )
        try:
            await cli.connect()
            if not await cli.is_user_authorized():
                print(f"[{chat_id}] ❌ الجلسة غير مسجلة: {username}")
                await cli.disconnect()
                return None
            r = cli.session.save()
            if asyncio.iscoroutine(r): await r
        except Exception:
            traceback.print_exc()
            try: await cli.disconnect()
            except Exception: pass
            return None

        @cli.on(events.NewMessage(incoming=True))
        async def handler(ev):
            try:
                msg = ev.message
                sender = await ev.get_sender()
                sid = str(sender.id) if sender else "?"
                sname = getattr(sender, "first_name", None) or "مستخدم"
                uname = getattr(sender, "username", None)
                me = await cli.get_me()
                is_priv = ev.is_private
                body = msg.text or getattr(msg, "caption", "") or ""
                mentioned = bool(me.username and ("@" + me.username.lower()) in body.lower())
                is_rep = False
                if msg.reply_to_msg_id:
                    try:
                        r = await msg.get_reply_message()
                        if r and r.sender_id == me.id: is_rep = True
                    except Exception: pass

                if is_priv:
                    rd = load_db(REPLIES_FILE).get(chat_id, {})
                    ign = rd.get("ignored", [])
                    if sid not in ign and (uname or "").lower() not in ign:
                        tl = body.strip().lower()
                        wr = rd.get("word_replies", {})
                        if tl in wr:
                            await cli.send_message(msg.chat_id, wr[tl], reply_to=msg.id)
                        else:
                            w = rd.get("welcome")
                            if w:
                                cnt = 0
                                async for _ in cli.iter_messages(msg.chat_id, limit=2): cnt += 1
                                if cnt <= 1:
                                    await cli.send_message(msg.chat_id, w, reply_to=msg.id)

                if is_priv or mentioned or is_rep:
                    sc = load_db(STORAGE_FILE).get(chat_id)
                    if sc:
                        tcid = int(sc)
                        mbody = msg.text or getattr(msg, "caption", "") or "مرفق"
                        link = f"tg://user?id={sid}" if is_priv else None
                        if not is_priv:
                            try:
                                ch = await msg.get_chat()
                                cu = getattr(ch, "username", None)
                                if cu: link = f"https://t.me/{cu}/{msg.id}"
                            except Exception: pass
                        lt = f"المجموعة : {'الخاص' if is_priv else 'مجموعة'}\n⌔┊المـرسـل : {sname}" + (f" (@{uname})" if uname else "") + f"\n⌔┊الرســالـه : {mbody}\n" + (f"⌔┊رابـط الرسـاله : اضغط هنا\n" if link and link.startswith("https://t.me") else "") + f"{msg.chat_id}\n{msg.id}"
                        mk = [[Button.url("اضغط هنا", link)]] if link and link.startswith("https://t.me") else None
                        try:
                            if msg.text: await cli.send_message(tcid, lt, buttons=mk, link_preview=False)
                            else: await cli.send_file(tcid, msg, caption=lt, buttons=mk)
                        except Exception: pass
            except Exception: pass

        active_user_clients[chat_id][sp] = cli
        return cli

async def ensure_user_client(chat_id, acc):
    sf = acc.get("session_file")
    if not sf: return None
    sp = _session_path(sf)
    active_user_clients.setdefault(chat_id, {})
    ex = active_user_clients[chat_id].get(sp)
    if ex:
        try:
            if ex.is_connected(): return ex
            await ex.connect()
            if await ex.is_user_authorized(): return ex
        except Exception: pass
    return await start_user_client(chat_id, sp, acc.get("username"))

async def refresh_dialogs(cli, sp):
    try:
        async for d in cli.iter_dialogs(limit=None):
            e = d.entity
            try: pid = str(tl_utils.get_peer_id(e))
            except Exception: pid = str(getattr(e, "id", ""))
            resolved_entities[(sp, pid)] = e
            if getattr(e, "id", None): resolved_entities[(sp, str(e.id))] = e
            un = getattr(e, "username", None)
            if un: resolved_entities[(sp, "@" + un.lower())] = e
        warmed_clients.add(sp)
    except Exception: pass

async def fetch_groups(chat_id):
    accs = load_db(DB_FILE).get(chat_id, [])
    if not accs: return None
    cli = await ensure_user_client(chat_id, accs[0])
    if not cli: return None
    sp = _session_path(accs[0].get("session_file"))
    try:
        out = []
        async for d in cli.iter_dialogs(limit=None):
            e = d.entity
            try:
                try: pid = str(tl_utils.get_peer_id(e))
                except Exception: pid = str(getattr(e, "id", ""))
                resolved_entities[(sp, pid)] = e
                un = getattr(e, "username", None)
                if un: resolved_entities[(sp, "@" + un.lower())] = e
                is_mega = bool(getattr(e, "megagroup", False) or getattr(e, "gigagroup", False))
                is_chat = e.__class__.__name__ == "Chat"
                if not (is_mega or is_chat): continue
                title = getattr(e, "title", None) or "كروب"
                if un:
                    out.append({"title": title, "identifier": f"@{un}", "is_private": False, "link": f"https://t.me/{un}"})
                else:
                    link = f"https://t.me/c/{e.id}/1" if is_mega else f"tg://openmessage?chat_id={pid}"
                    out.append({"title": title, "identifier": pid, "is_private": True, "link": link})
            except Exception: continue
        cached_groups[chat_id] = out
        return out
    except Exception:
        return None

async def resolve_entity(cli, sp, target):
    ident = str(target.get("identifier") if isinstance(target, dict) else target).strip()
    link = target.get("link") if isinstance(target, dict) else None
    key = ident.lower() if ident.startswith("@") else ident

    # ✅ تصحيح الآيديات التي تبدأ بـ 100 بدون سالب
    norm_ident = ident
    if ident.isdigit() and ident.startswith("100") and len(ident) >= 12:
        norm_ident = "-" + ident

    for k in (key, norm_ident):
        ent = resolved_entities.get((sp, k))
        if ent: return ent

    cands = []
    for c in (ident, norm_ident):
        if c.startswith("@"): cands.append(c)
        elif c.lstrip("-").isdigit():
            try: cands.append(int(c))
            except Exception: pass
            cands.append(c)
        else: cands.append(c)
    if link: cands.append(link)

    for c in cands:
        try:
            ent = await cli.get_entity(c)
            resolved_entities[(sp, key)] = ent
            resolved_entities[(sp, norm_ident)] = ent
            return ent
        except Exception: continue

    await refresh_dialogs(cli, sp)
    for k in (key, norm_ident):
        ent = resolved_entities.get((sp, k))
        if ent: return ent
    if link and "/c/" in link:
        try:
            cid = link.split("/c/")[1].split("/")[0]
            ent = resolved_entities.get((sp, f"-100{cid}")) or resolved_entities.get((sp, cid))
            if ent: return ent
        except Exception: pass
    raise ValueError(f"تعذر العثور على الكروب: {ident}")

async def publishing_loop(chat_id):
    chat_id = str(chat_id)
    print(f"[{chat_id}] 🚀 بدأ النشر التلقائي...")
    last_notify = 0

    while True:
        try:
            if not is_publishing(chat_id):
                print(f"[{chat_id}] 🛑 إيقاف النشر بطلب المستخدم.")
                break

            supers = load_db(SUPERS_FILE, force=True).get(chat_id, [])
            raw_msgs = load_db(MESSAGES_FILE, force=True).get(chat_id, [])
            accs = load_db(DB_FILE, force=True).get(chat_id, [])
            msgs = [(m.get("text","") if isinstance(m, dict) else str(m)) for m in raw_msgs if (isinstance(m, dict) and m.get("active", True)) or isinstance(m, str)]
            msgs = [m for m in msgs if m.strip()]

            if not supers or not msgs or not accs:
                print(f"[{chat_id}] ⏳ بيانات ناقصة، انتظار 10 ثواني...")
                await asyncio.sleep(10)
                continue

            anti = get_anti_ban(chat_id)
            sent = 0
            errs = []
            min_cd = None
            all_cd = True
            now = time.time()

            for acc in accs:
                acc_name = acc.get("username", "حساب")
                sp = _session_path(acc.get("session_file"))
                if not sp: continue

                cd = account_cooldowns.get(sp, 0)
                if now < cd:
                    rem = cd - now
                    min_cd = rem if min_cd is None else min(min_cd, rem)
                    print(f"[{chat_id}] ⏳ {acc_name} براحة، متبقي {int(rem)} ثانية")
                    continue

                all_cd = False
                cli = await ensure_user_client(chat_id, acc)
                if not cli:
                    account_cooldowns[sp] = time.time() + 30
                    errs.append(f"الحساب {acc_name} غير متصل")
                    continue

                if sp not in warmed_clients:
                    await refresh_dialogs(cli, sp)

                print(f"[{chat_id}] 🔄 بدء النشر من الحساب: {acc_name}")
                stop_acc = False

                for target in supers:
                    if not is_publishing(chat_id): break
                    ident = target.get("identifier") if isinstance(target, dict) else str(target)
                    msg = random.choice(msgs)
                    try:
                        ent = await asyncio.wait_for(resolve_entity(cli, sp, target), 90)
                        await asyncio.wait_for(cli.send_message(ent, msg), 90)
                        sent += 1
                        peer_flood_counts.pop(sp, None)
                        print(f"[{chat_id}] ✅ ({acc_name}) نشر في: {ident}")
                    except asyncio.TimeoutError:
                        errs.append(f"انتهت المهلة في {ident}")
                        print(f"[{chat_id}] ⌛ ({acc_name}) علّق الإرسال في {ident}، إعادة اتصال")
                        try: await asyncio.wait_for(cli.disconnect(), 15)
                        except Exception: pass
                        stop_acc = True
                        break
                    except SlowModeWaitError as e:
                        errs.append(f"وضع البطء في {ident}: {e.seconds} ثانية")
                        print(f"[{chat_id}] 🐢 ({acc_name}) وضع البطء في {ident}")
                    except FloodWaitError as e:
                        w = e.seconds + random.randint(2, 5)
                        account_cooldowns[sp] = time.time() + w
                        errs.append(f"FloodWait {w} ثانية")
                        print(f"[{chat_id}] ⚠️ ({acc_name}) FloodWait {w} ثانية")
                        stop_acc = True
                        break
                    except PeerFloodError:
                        cnt = peer_flood_counts.get(sp, 0) + 1
                        peer_flood_counts[sp] = cnt
                        w = min(300 * cnt, 1800) + random.randint(10, 60)
                        account_cooldowns[sp] = time.time() + w
                        errs.append(f"PeerFlood راحة {w//60} دقيقة")
                        print(f"[{chat_id}] 🚫 ({acc_name}) PeerFlood، راحة {w//60} دقيقة")
                        stop_acc = True
                        break
                    except ChatWriteForbiddenError:
                        errs.append(f"لا صلاحية كتابة في {ident}")
                        print(f"[{chat_id}] ❌ ({acc_name}) لا صلاحية كتابة في {ident}")
                    except UserBannedInChannelError:
                        errs.append(f"محظور من {ident}")
                        print(f"[{chat_id}] ❌ ({acc_name}) محظور من {ident}")
                    except RPCError as e:
                        s = str(e)
                        if "FLOOD" in s.upper():
                            nums = re.findall(r'\d+', s)
                            w = (int(nums[0]) if nums else 300) + random.randint(2, 5)
                            account_cooldowns[sp] = time.time() + w
                            errs.append(f"قيد مؤقت {w} ثانية")
                            print(f"[{chat_id}] ⚠️ ({acc_name}) قيد {w} ثانية")
                            stop_acc = True
                            break
                        else:
                            errs.append(f"{ident}: {e}")
                            print(f"[{chat_id}] ❌ ({acc_name}) {ident}: {e}")
                    except Exception as e:
                        errs.append(f"{ident}: {e}")
                        print(f"[{chat_id}] ❌ ({acc_name}) {ident}: {e}")

                    if stop_acc: break
                    await asyncio.sleep(random.uniform(8, 15) if anti else random.uniform(1.5, 3.5))

                if not stop_acc:
                    await asyncio.sleep(random.uniform(15, 30) if anti else random.uniform(2, 4))

            if sent == 0 and errs and time.time() - last_notify > 90:
                last_notify = time.time()
                try:
                    await bot.send_message(int(chat_id), f"⚠️ لم يتم النشر بهذه الجولة.\nالسبب: {errs[0]}\n\n✅ البوت مستمر وسيعيد المحاولة تلقائياً.")
                except Exception: pass

            wait = max(10, parse_timer(get_timer(chat_id)))
            if all_cd and min_cd is not None:
                await asyncio.sleep(min(wait, max(5, int(min_cd) + 2)))
            else:
                await asyncio.sleep(wait)

        except asyncio.CancelledError:
            print(f"[{chat_id}] 🛑 انلغت مهمة النشر (ضغط إيقاف)")
            break
        except Exception as e:
            print(f"[{chat_id}] ❌ خطأ بالحلقة: {e}")
            traceback.print_exc()
            await asyncio.sleep(10)

async def watchdog():
    while True:
        try:
            await asyncio.sleep(30)
            settings = load_db(SETTINGS_FILE, force=True)
            for cid, conf in list(settings.items()):
                if not isinstance(conf, dict) or not conf.get("publishing"): continue
                if str(cid).startswith("__") or cid == COLORS_USERS_KEY: continue
                cid = str(cid)
                t = publishing_tasks.get(cid)
                if t is None or t.done():
                    print(f"[{cid}] 🔁 Watchdog يعيد تشغيل النشر")
                    publishing_tasks[cid] = asyncio.create_task(publishing_loop(cid))
        except Exception:
            pass

def get_admin():
    s = load_db(SETTINGS_FILE)
    if not isinstance(s, dict): s = {}
    if not isinstance(s.get("__force_sub_channels__"), list): s["__force_sub_channels__"] = []
    return s

def get_fs_channels():
    return get_admin().get("__force_sub_channels__", [])

def fs_enabled():
    s = get_admin()
    return bool(s.get("__force_sub_enabled__", False)) and bool(s.get("__force_sub_channels__", []))

async def check_sub(uid):
    if not fs_enabled(): return True
    for ch in get_fs_channels():
        try: await bot.get_permissions(ch.get("username") or int("-100" + str(ch["id"])), int(uid))
        except Exception: return False
    return True

def fs_kb(chat_id):
    rows = []
    for ch in get_fs_channels():
        if ch.get("link"):
            rows.append([make_url(chat_id, f"الاشتراك في {ch.get('title') or ch.get('username')} 📢", ch["link"], "primary")])
    rows.append([make_btn(chat_id, "تحقق من الاشتراك ✅", b"check_subscription", "success")])
    return rows

def admin_kb(chat_id):
    s = get_admin()
    en = bool(s.get("__force_sub_enabled__", False))
    chs = s.get("__force_sub_channels__", [])
    ph = s.get("__start_photo__")
    return [
        [make_btn(chat_id, "الاشتراك الإجباري: مفعل 🟢" if en else "الاشتراك الإجباري: معطل 🔴", b"admin_toggle_force_sub", "success" if en else "danger")],
        [make_btn(chat_id, f"قنوات الاشتراك ({len(chs)}) 📢", b"admin_channels", "primary"), make_btn(chat_id, "إضافة قناة ➕", b"admin_add_channel", "success")],
        [make_btn(chat_id, "تعيين صورة البداية 🖼️", b"admin_set_image", "primary"), make_btn(chat_id, "حذف صورة البداية 🗑️", b"admin_del_image", "danger")],
        [make_btn(chat_id, "حالة الصورة: موجودة ✅" if ph else "حالة الصورة: غير موجودة ❌", b"admin_noop", "primary")],
        [make_btn(chat_id, "الرئيسية 🐥", b"go_home", "success")]
    ]

def admin_ch_kb(chat_id):
    rows = []
    for i, ch in enumerate(get_fs_channels()):
        title = ch.get("title") or ch.get("username") or str(ch.get("id"))
        b = make_url(chat_id, title, ch["link"], "primary") if ch.get("link") else make_btn(chat_id, title, b"admin_noop", "primary")
        rows.append([b, make_btn(chat_id, "حذف 🗑️", f"admin_del_channel_{i}".encode(), "danger")])
    rows.append([make_btn(chat_id, "إضافة قناة ➕", b"admin_add_channel", "success")])
    rows.append([make_btn(chat_id, "رجوع ⚙️", b"admin_panel", "primary")])
    return rows

async def send_start(event):
    cid = event.chat_id
    sender = await event.get_sender()
    name = sender.first_name or "غير معروف"
    txt = f"أهلاً بك يا [{name}](tg://user?id={cid}) 🧑‍🍳\n\nهذا بوت النشر التلقائي للسوبرات\nاستخدم الأزرار بالأسفل للتحكم"
    ph = get_admin().get("__start_photo__")
    if ph and os.path.exists(ph):
        try:
            await bot.send_file(cid, file=ph, caption=txt, buttons=main_kb(cid), link_preview=False)
            return
        except Exception: pass
    await event.respond(txt, buttons=main_kb(cid), link_preview=False)

@bot.on(events.NewMessage(pattern='/start'))
async def start_cmd(event):
    if not event.is_private: return
    cid = str(event.chat_id)
    CURRENT_UI_USER_ID.set(cid)
    users = load_db(USERS_FILE)
    if cid not in users:
        sender = await event.get_sender()
        fn = " ".join(filter(None, [sender.first_name, sender.last_name])) or "غير معروف"
        users[cid] = {"id": int(event.sender_id), "name": fn, "username": f"@{sender.username}" if sender.username else "لا يوجد"}
        save_db(users, USERS_FILE)
    if str(event.sender_id) != str(SUDO_ID) and not await check_sub(event.sender_id):
        await event.respond("🔒 يجب الاشتراك بالقنوات أولاً.", buttons=fs_kb(cid))
        return
    for acc in load_db(DB_FILE).get(cid, []):
        if acc.get("session_file"):
            asyncio.create_task(start_user_client(cid, _session_path(acc["session_file"]), acc.get("username")))
    await send_start(event)

@bot.on(events.NewMessage(pattern='/admin'))
async def admin_cmd(event):
    if not event.is_private: return
    cid = str(event.chat_id)
    if str(event.sender_id) != str(SUDO_ID): return
    await event.respond("⚙️ لوحة تحكم البوت", buttons=admin_kb(cid))

@bot.on(events.NewMessage(pattern='/cancel'))
async def cancel_cmd(event):
    if not event.is_private: return
    cid = str(event.chat_id)
    user_states.pop(cid, None)
    if cid in user_clients:
        try: await user_clients[cid]["client"].disconnect()
        except Exception: pass
        user_clients.pop(cid, None)
    await event.respond("تم الإلغاء.", buttons=home_kb(cid))

@bot.on(events.CallbackQuery)
async def cb(event):
    cid = str(event.chat_id)
    CURRENT_UI_USER_ID.set(cid)
    data = event.data.decode('utf-8')
    try: await event.answer()
    except Exception: pass
    if data == "admin_noop": return

    if data == "resend_code":
        if cid in user_clients and user_clients[cid].get("client"):
            uc = user_clients[cid]["client"]
            ph = user_clients[cid]["phone"]
            try:
                sent = await uc.send_code_request(ph)
                user_clients[cid]["phone_code_hash"] = sent.phone_code_hash
                await safe_edit(event, "تم إعادة إرسال الكود، أدخله الآن (5 4 3 2 1)", [[Button.inline("لم يصلني الكود 🚁", data=b"resend_code")]])
            except FloodWaitError as e:
                await event.respond(f"انتظر {e.seconds} ثانية")
            except Exception as e:
                await event.respond(f"خطأ: {e}")
        else:
            await event.respond("انتهت الجلسة، أرسل /start")
        return

    if data == "admin_panel" and str(event.sender_id) == str(SUDO_ID):
        await safe_edit(event, "⚙️ لوحة التحكم", admin_kb(cid))
    elif data == "admin_toggle_force_sub" and str(event.sender_id) == str(SUDO_ID):
        s = get_admin()
        if not s.get("__force_sub_channels__"): return await safe_edit(event, "أضف قناة أولاً.", admin_kb(cid))
        s["__force_sub_enabled__"] = not bool(s.get("__force_sub_enabled__", False))
        save_db(s, SETTINGS_FILE)
        await safe_edit(event, "⚙️ لوحة التحكم", admin_kb(cid))
    elif data == "admin_channels" and str(event.sender_id) == str(SUDO_ID):
        chs = get_fs_channels()
        txt = "📢 القنوات:\n" + ("\n".join(f"{i+1}. {c.get('title') or c.get('username')}" for i, c in enumerate(chs)) if chs else "لا توجد")
        await safe_edit(event, txt, admin_ch_kb(cid))
    elif data == "admin_add_channel" and str(event.sender_id) == str(SUDO_ID):
        user_states[str(SUDO_ID)] = {"step": "admin_add_channel"}
        await event.respond("أرسل @channel")
    elif data.startswith("admin_del_channel_") and str(event.sender_id) == str(SUDO_ID):
        i = int(data.replace("admin_del_channel_", ""))
        s = get_admin(); chs = s.get("__force_sub_channels__", [])
        if 0 <= i < len(chs): chs.pop(i); s["__force_sub_channels__"] = chs; save_db(s, SETTINGS_FILE)
        await safe_edit(event, "📢 القنوات:", admin_ch_kb(cid))
    elif data == "admin_set_image" and str(event.sender_id) == str(SUDO_ID):
        user_states[str(SUDO_ID)] = {"step": "admin_set_image"}
        await event.respond("أرسل الصورة الآن")
    elif data == "admin_del_image" and str(event.sender_id) == str(SUDO_ID):
        s = get_admin(); old = s.pop("__start_photo__", None)
        if old and os.path.exists(old):
            try: os.remove(old)
            except Exception: pass
        save_db(s, SETTINGS_FILE)
        await safe_edit(event, "تم حذف الصورة", admin_kb(cid))
    elif data == "check_subscription":
        if await check_sub(event.sender_id):
            try: await event.delete()
            except Exception: pass
            await send_start(event)
    elif data == "toggle_colors":
        v = not get_colors(cid)
        set_colors(cid, v)
        await safe_edit(event, "تشغيل الألوان 🌸" if v else "إطفاء الألوان 🌑", main_kb(cid))
    elif data == "private_info":
        await safe_edit(event, "🔒 كروب خاص", main_kb(cid))
    elif data == "storage":
        cur = load_db(STORAGE_FILE).get(cid, "لا توجد مجموعة تخزين")
        await safe_edit(event, f"قسم التخزين 📻\n\n`{cur}`", [
            [make_btn(cid, "إنشاء مجموعة تخزين 📻", b"create_storage_group", "primary")],
            [make_btn(cid, "الرئيسية 🐥", b"go_home", "danger")]
        ])
    elif data == "create_storage_group":
        accs = load_db(DB_FILE).get(cid, [])
        if not accs: return await safe_edit(event, "⚠️ أضف حساباً أولاً.", no_acc_kb(cid))
        cli = await ensure_user_client(cid, accs[0])
        if not cli: return await safe_edit(event, "⚠️ تعذر الاتصال", home_kb(cid))
        await safe_edit(event, "جاري إنشاء المجموعة...")
        try:
            res = await cli(CreateChannelRequest(title="مجموعة التخزين 📻", about="تخزين تلقائي", megagroup=True))
            ch = res.chats[0]
            nid = tl_utils.get_peer_id(ch)
            sdb = load_db(STORAGE_FILE); sdb[cid] = str(nid); save_db(sdb, STORAGE_FILE)
            await safe_edit(event, f"✅ تم الإنشاء: `{nid}`", home_kb(cid))
        except Exception as e:
            await safe_edit(event, f"خطأ: {e}", home_kb(cid))
    elif data == "replies":
        kb, st = replies_kb(cid)
        await safe_edit(event, f"الردود التلقائية 😎\nالحالة: {st}", kb)
    elif data == "add_reply":
        user_states[cid] = {"step": "waiting_reply_word"}
        await event.respond("أرسل الكلمة /cancel للإلغاء")
    elif data == "list_replies":
        rs = load_db(REPLIES_FILE).get(cid, {}).get("word_replies", {})
        if not rs: await safe_edit(event, "لا توجد ردود", [[make_btn(cid, "العودة", b"replies", "danger")]])
        else:
            txt = "الردود:\n"
            b = []
            for w, r in rs.items():
                txt += f"- {w} -> {r}\n"
                b.append([make_btn(cid, f"حذف {w}", f"del_rep_{len(b)}".encode(), "danger")])
            b.append([make_btn(cid, "العودة", b"replies", "danger")])
            await safe_edit(event, txt, b)
    elif data.startswith("del_rep_"):
        i = int(data.replace("del_rep_", ""))
        rdb = load_db(REPLIES_FILE)
        keys = list(rdb.get(cid, {}).get("word_replies", {}))
        if 0 <= i < len(keys):
            rdb[cid]["word_replies"].pop(keys[i], None); save_db(rdb, REPLIES_FILE)
        event.query.data = b"list_replies"; await cb(event)
    elif data == "add_welcome":
        user_states[cid] = {"step": "waiting_welcome_msg"}
        await event.respond("أرسل نص الترحيب /cancel للإلغاء")
    elif data == "del_welcome":
        rdb = load_db(REPLIES_FILE)
        if cid in rdb: rdb[cid].pop("welcome", None); save_db(rdb, REPLIES_FILE)
        kb, st = replies_kb(cid)
        await safe_edit(event, f"تم الحذف\nالحالة: {st}", kb)
    elif data == "add_ignore":
        user_states[cid] = {"step": "waiting_ignore_user"}
        await event.respond("أرسل يوزر أو آيدي /cancel للإلغاء")
    elif data == "stop_post":
        set_publishing(cid, False)
        t = publishing_tasks.pop(cid, None)
        if t and not t.done(): t.cancel()
        await safe_edit(event, "تم إيقاف النشر 🛑", post_kb(cid, False))
    elif data == "start_post":
        accs = load_db(DB_FILE).get(cid, [])
        supers = load_db(SUPERS_FILE).get(cid, [])
        msgs = [m for m in load_db(MESSAGES_FILE).get(cid, []) if (isinstance(m, dict) and m.get("active", True)) or isinstance(m, str)]
        if not accs: await safe_edit(event, "⚠️ أضف حساباً", no_acc_kb(cid))
        elif not supers or not msgs: await safe_edit(event, "لا سوبرات أو رسائل", post_kb(cid, False))
        else:
            set_publishing(cid, True)
            if cid not in publishing_tasks or publishing_tasks[cid].done():
                publishing_tasks[cid] = asyncio.create_task(publishing_loop(cid))
            await safe_edit(event, "بدأ النشر التلقائي 🚀", post_kb(cid, True))
    elif data in ("post_msg", "back_to_post_msg"):
        raw = load_db(MESSAGES_FILE).get(cid, [])
        ms = [{"text": m, "active": True} if isinstance(m, str) else m for m in raw]
        txt = "لا توجد رسائل" if not ms else "الرسائل:\n\n"
        btns = [[make_btn(cid, "مانع الحظر يعمل 🧙‍♂️" if get_anti_ban(cid) else "مانع الحظر متوقف 🧙‍♂️", b"toggle_anti_ban", "success" if get_anti_ban(cid) else "primary")]]
        for i, m in enumerate(ms, 1):
            txt += f"- {i} | {'مفعلة' if m.get('active', True) else 'معطلة'} | {m.get('text','')}\n"
        for i, m in enumerate(ms):
            st = "تعطيل" if m.get("active", True) else "تفعيل"
            btns.append([
                make_btn(cid, "حذف", f"del_msg_{i}".encode(), "primary"),
                make_btn(cid, "تعديل", f"edit_msg_{i}".encode(), "success"),
                make_btn(cid, st, f"toggle_msg_{i}".encode())
            ])
        btns.append([make_btn(cid, "إضافة رسالة 🐥", b"add_post_msg", "danger")])
        btns.append([make_btn(cid, "الرئيسية 🐥", b"go_home", "danger")])
        if data == "back_to_post_msg": await event.respond(txt, buttons=btns)
        else: await safe_edit(event, txt, btns)
    elif data.startswith("del_msg_"):
        i = int(data.replace("del_msg_", ""))
        mdb = load_db(MESSAGES_FILE); ms = mdb.get(cid, [])
        if 0 <= i < len(ms): ms.pop(i); mdb[cid] = ms; save_db(mdb, MESSAGES_FILE)
        event.query.data = b"post_msg"; await cb(event)
    elif data.startswith("toggle_msg_"):
        i = int(data.replace("toggle_msg_", ""))
        mdb = load_db(MESSAGES_FILE); ms = mdb.get(cid, [])
        if 0 <= i < len(ms):
            cur = ms[i].get("active", True) if isinstance(ms[i], dict) else True
            if isinstance(ms[i], str): ms[i] = {"text": ms[i], "active": not cur}
            else: ms[i]["active"] = not cur
            mdb[cid] = ms; save_db(mdb, MESSAGES_FILE)
        event.query.data = b"post_msg"; await cb(event)
    elif data.startswith("edit_msg_"):
        i = int(data.replace("edit_msg_", ""))
        user_states[cid] = {"step": "waiting_edit_msg", "edit_idx": i}
        await event.respond("أرسل النص الجديد /cancel للإلغاء")
    elif data == "add_post_msg":
        user_states[cid] = {"step": "waiting_post_msg"}
        await event.respond("أرسل نص الرسالة /cancel للإلغاء")
    elif data == "toggle_anti_ban":
        sdb = load_db(SETTINGS_FILE); sdb.setdefault(cid, {})
        sdb[cid]["anti_ban"] = not sdb[cid].get("anti_ban", False)
        save_db(sdb, SETTINGS_FILE)
        event.query.data = b"post_msg"; await cb(event)
    elif data == "timer":
        user_states[cid] = {"step": "waiting_timer"}
        await safe_edit(event, f"المدة الحالية: {get_timer(cid)}\nأرسل 10s أو 1m أو 5m-10m\n/cancel للإلغاء", home_kb(cid))
    elif data == "accounts":
        await safe_edit(event, "إدارة الحسابات 🙋‍♂️", [
            [make_btn(cid, "إدارة الحسابات 🎨", b"manage_accs", "primary"), make_btn(cid, "إضافة حساب 📲", b"add_acc", "success")],
            [make_btn(cid, "الرئيسية 🐥", b"go_home", "danger")]
        ])
    elif data == "manage_accs":
        accs = load_db(DB_FILE).get(cid, [])
        if not accs: await safe_edit(event, "لا تملك حسابات", no_acc_kb(cid))
        else:
            txt = "حساباتك:\n\n"
            b = []
            for a in accs:
                u = a.get("username")
                txt += f"- {u}\n"
                b.append([make_btn(cid, "حذف 🧖‍♂️", f"del_{u}".encode(), "success")])
            b.append([make_btn(cid, "الرئيسية 🐥", b"go_home", "success")])
            await safe_edit(event, txt, b)
    elif data.startswith("del_") and not data.startswith(("del_super_", "del_msg_", "del_rep_")):
        t = data.replace("del_", "")
        db = load_db(DB_FILE); accs = db.get(cid, [])
        rem = []
        for a in [x for x in accs if x.get("username") == t]:
            sf = a.get("session_file")
            if sf:
                sp = _session_path(sf); rem.append(sp)
        db[cid] = [a for a in accs if a.get("username") != t]
        save_db(db, DB_FILE)
        for sp in rem:
            cli = active_user_clients.get(cid, {}).pop(sp, None)
            if cli:
                try: await cli.disconnect()
                except Exception: pass
            for ext in (".session", ".session-journal"):
                try: os.remove(sp + ext)
                except Exception: pass
        event.query.data = b"manage_accs"; await cb(event)
    elif data == "add_acc":
        user_states[cid] = {"step": "waiting_phone"}
        await safe_edit(event, "أرسل رقم الهاتف مع الدولة (+964)\n/cancel للإلغاء", home_kb(cid))
    elif data == "add_super":
        if not load_db(DB_FILE).get(cid, []):
            return await safe_edit(event, "⚠️ أضف حساباً أولاً", no_acc_kb(cid))
        await safe_edit(event, "جاري جلب السوبرات...")
        async def go():
            gs = await fetch_groups(cid)
            if not gs: await event.respond("لم يتم العثور على مجموعات", buttons=home_kb(cid))
            else: await event.respond("😷 اختر المجموعة:", buttons=build_groups_page(cid, 0))
        asyncio.create_task(go())
    elif data.startswith("page_"):
        await safe_edit(event, "😷 اختر المجموعة:", build_groups_page(cid, int(data.replace("page_", ""))))
    elif data.startswith("save_sup_"):
        p = data.replace("save_sup_", "").rsplit("_", 1)
        i, pg = int(p[0]), int(p[1]) if len(p) > 1 else 0
        gs = cached_groups.get(cid, [])
        ti = pg * 10 + i
        if ti < len(gs):
            sg = gs[ti]
            sdb = load_db(SUPERS_FILE); sdb.setdefault(cid, [])
            if sg["identifier"] not in {x.get("identifier") if isinstance(x, dict) else str(x) for x in sdb[cid]}:
                sdb[cid].append({"title": sg["title"], "identifier": sg["identifier"], "is_private": sg.get("is_private", False), "link": sg.get("link")})
                save_db(sdb, SUPERS_FILE)
        await safe_edit(event, "😷 اختر المجموعة:", build_groups_page(cid, pg))
    elif data.startswith("remove_sup_"):
        p = data.replace("remove_sup_", "").rsplit("_", 1)
        i, pg = int(p[0]), int(p[1]) if len(p) > 1 else 0
        gs = cached_groups.get(cid, [])
        ti = pg * 10 + i
        if ti < len(gs):
            sg = gs[ti]
            sdb = load_db(SUPERS_FILE)
            sdb[cid] = [x for x in sdb.get(cid, []) if (x.get("identifier") if isinstance(x, dict) else str(x)) != sg["identifier"]]
            save_db(sdb, SUPERS_FILE)
        await safe_edit(event, "😷 اختر المجموعة:", build_groups_page(cid, pg))
    elif data == "manual_add_super":
        user_states[cid] = {"step": "waiting_super"}
        await safe_edit(event, "أرسل روابط السوبر سطر لكل رابط\n/cancel للإلغاء", home_kb(cid))
    elif data == "current_super":
        us = load_db(SUPERS_FILE).get(cid, [])
        if not us: await safe_edit(event, "لا سوبرات", home_kb(cid))
        else:
            txt = f"السوبرات ({len(us)}):"
            b = []
            for item in us:
                title = item.get("title", "كروب") if isinstance(item, dict) else str(item)
                ident = str(item.get("identifier", "")) if isinstance(item, dict) else str(item)
                priv = item.get("is_private", ident.startswith("-")) if isinstance(item, dict) else ident.startswith("-")
                link = group_link(ident, priv, item.get("link") if isinstance(item, dict) else None)
                gb = make_url(cid, f"{title} {'🔒' if priv else '🐥'}", link, "primary") if link else make_btn(cid, f"{title} 🔒", b"private_info", "primary")
                b.append([gb, make_btn(cid, "حذف 🧙‍♂️", f"del_super_{ident}".encode(), "primary")])
            b.append([make_btn(cid, "العودة 🐥", b"go_home", "danger")])
            await safe_edit(event, txt, b)
    elif data.startswith("del_super_"):
        t = data.replace("del_super_", "")
        sdb = load_db(SUPERS_FILE)
        sdb[cid] = [x for x in sdb.get(cid, []) if str(x.get("identifier") if isinstance(x, dict) else x) != t]
        save_db(sdb, SUPERS_FILE)
        event.query.data = b"current_super"; await cb(event)
    elif data == "go_home":
        user_states.pop(cid, None)
        sender = await event.get_sender()
        fn = sender.first_name or "غير معروف"
        await safe_edit(event, f"أهلاً [{fn}](tg://user?id={cid}) 🧑‍🍳", main_kb(cid))

@bot.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
async def msg_handler(event):
    if event.raw_text and event.raw_text.startswith('/'): return
    cid = str(event.chat_id)
    sd = user_states.get(cid, {})
    st = sd.get("step")
    if not st: return
    # الصورة بدون نص مسموحة فقط لتعيين صورة البداية
    if not event.raw_text and st != "admin_set_image": return

    if cid == str(SUDO_ID) and st == "admin_add_channel":
        raw = event.raw_text.strip()
        if not raw.startswith("@"): return await event.respond("أرسل @channel")
        try:
            ch = await bot.get_entity(raw)
            s = get_admin(); chs = s.setdefault("__force_sub_channels__", [])
            if not any(str(c.get("id")) == str(ch.id) for c in chs):
                chs.append({"id": ch.id, "username": f"@{ch.username}", "title": ch.title or ch.username, "link": f"https://t.me/{ch.username}"})
                save_db(s, SETTINGS_FILE)
            user_states.pop(cid, None)
            await event.respond("✅ تمت الإضافة", buttons=admin_kb(cid))
        except Exception as e: await event.respond(f"خطأ: {e}")
        return

    if cid == str(SUDO_ID) and st == "admin_set_image":
        if not event.photo: return await event.respond("أرسل صورة")
        ph = await event.download_media(file=_p(f"start_photo_{SUDO_ID}.jpg"))
        s = get_admin(); s["__start_photo__"] = ph; save_db(s, SETTINGS_FILE)
        user_states.pop(cid, None)
        await event.respond("✅ تم التعيين", buttons=admin_kb(cid))
        return

    if st == "waiting_reply_word":
        user_states[cid] = {"step": "waiting_reply_text", "word": event.raw_text.strip().lower()}
        await event.respond("أرسل الرد")
    elif st == "waiting_reply_text":
        w = sd.get("word"); rdb = load_db(REPLIES_FILE)
        rdb.setdefault(cid, {}).setdefault("word_replies", {})[w] = event.raw_text.strip()
        save_db(rdb, REPLIES_FILE)
        kb, _ = replies_kb(cid)
        await event.respond("✅ تم", buttons=kb); user_states.pop(cid, None)
    elif st == "waiting_welcome_msg":
        rdb = load_db(REPLIES_FILE); rdb.setdefault(cid, {})["welcome"] = event.raw_text.strip(); save_db(rdb, REPLIES_FILE)
        kb, _ = replies_kb(cid); await event.respond("✅ تم", buttons=kb); user_states.pop(cid, None)
    elif st == "waiting_ignore_user":
        u = event.raw_text.strip().replace("@", "").lower(); rdb = load_db(REPLIES_FILE)
        arr = rdb.setdefault(cid, {}).setdefault("ignored", [])
        if u not in arr: arr.append(u); save_db(rdb, REPLIES_FILE)
        kb, _ = replies_kb(cid); await event.respond("✅ تم التجاهل", buttons=kb); user_states.pop(cid, None)
    elif st == "waiting_post_msg":
        mdb = load_db(MESSAGES_FILE); mdb.setdefault(cid, []).append({"text": event.raw_text.strip(), "active": True}); save_db(mdb, MESSAGES_FILE)
        await event.respond("✅ تمت الإضافة", buttons=[[make_btn(cid, "العودة", b"back_to_post_msg", "primary")]]); user_states.pop(cid, None)
    elif st == "waiting_edit_msg":
        i = sd.get("edit_idx"); mdb = load_db(MESSAGES_FILE); ms = mdb.get(cid, [])
        if 0 <= i < len(ms):
            if isinstance(ms[i], str): ms[i] = {"text": event.raw_text.strip(), "active": True}
            else: ms[i]["text"] = event.raw_text.strip()
            save_db(mdb, MESSAGES_FILE)
        await event.respond("✅ تم التعديل", buttons=[[make_btn(cid, "العودة", b"back_to_post_msg", "primary")]]); user_states.pop(cid, None)
    elif st == "waiting_timer":
        raw = event.raw_text.strip().lower()
        secs = parse_timer(raw); sdb = load_db(SETTINGS_FILE)
        sdb.setdefault(cid, {})["timer"] = raw; save_db(sdb, SETTINGS_FILE)
        await event.respond(f"✅ المدة: {raw} (أقل حد 10 ثواني)", buttons=home_kb(cid)); user_states.pop(cid, None)
    elif st == "waiting_super":
        lines = [l.strip() for l in event.raw_text.splitlines() if l.strip()]
        sdb = load_db(SUPERS_FILE); sdb.setdefault(cid, [])
        added = {x.get("identifier") if isinstance(x, dict) else str(x) for x in sdb[cid]}
        cnt = 0
        for it in lines:
            t = it; priv = False; link = None
            if "t.me/" in t:
                c = t.split("t.me/")[-1].split("?")[0].strip("/")
                if not c.startswith("joinchat"): c = c.split("/")[0]
                if c.startswith("+") or c.startswith("joinchat"):
                    priv = True; t = c; link = it if it.startswith("http") else f"https://t.me/{c}"
                else:
                    t = f"@{c}"; link = f"https://t.me/{c}"
            elif t.startswith("@"): link = f"https://t.me/{t[1:]}"
            elif t.startswith("-100"): priv = True; link = f"https://t.me/c/{t[4:]}/1"
            elif t.startswith("-"): priv = True; link = f"tg://openmessage?chat_id={t}"
            else: t = f"@{t}"; link = f"https://t.me/{t[1:]}"
            if t not in added:
                sdb[cid].append({"title": t, "identifier": t, "is_private": priv, "link": link})
                added.add(t); cnt += 1
        save_db(sdb, SUPERS_FILE)
        await event.respond(f"✅ أضيف {cnt} سوبر", buttons=home_kb(cid)); user_states.pop(cid, None)
    elif st == "waiting_phone":
        phone = event.raw_text.strip().replace(" ", "")
        sf = _get_session_file(cid, phone)
        sp = _session_path(sf)
        old = active_user_clients.get(cid, {}).pop(sp, None)
        if old: await old.disconnect()
        uc = TelegramClient(sp, API_ID, API_HASH, device_model=DEVICE_MODEL, system_version=SYSTEM_VERSION, app_version=APP_VERSION, lang_code="ar", system_lang_code="ar-SA", connection=ConnectionTcpObfuscated)
        try:
            await uc.connect()
            if await uc.is_user_authorized():
                user_clients[cid] = {"client": uc, "phone": phone, "session_file": sf}
                return await finalize_login(cid, uc, event)
            sent = await uc.send_code_request(phone)
            user_clients[cid] = {"client": uc, "phone": phone, "phone_code_hash": sent.phone_code_hash, "session_file": sf}
            user_states[cid] = {"step": "waiting_code"}
            await event.respond("تم إرسال الكود، أدخله (5 4 3 2 1)", buttons=[[Button.inline("لم يصلني الكود 🚁", data=b"resend_code")]])
        except Exception as e:
            try: await uc.disconnect()
            except Exception: pass
            await event.respond(f"خطأ: {e}")
            user_states.pop(cid, None)
    elif st == "waiting_code":
        code = re.sub(r'\D', '', event.raw_text)
        info = user_clients.get(cid, {}); uc = info.get("client")
        if not uc: return await event.respond("انتهت الجلسة /start")
        try:
            await uc.sign_in(phone=info.get("phone"), code=code, phone_code_hash=info.get("phone_code_hash"))
            await finalize_login(cid, uc, event)
        except SessionPasswordNeededError:
            user_states[cid] = {"step": "waiting_password"}
            await event.respond("🔐 أرسل كلمة المرور:")
        except Exception as e:
            await event.respond(f"خطأ: {e}\nأرسل /cancel وحاول مجدداً")
    elif st == "waiting_password":
        info = user_clients.get(cid, {}); uc = info.get("client")
        if not uc: return await event.respond("انتهت الجلسة /start")
        try:
            await uc.sign_in(password=event.raw_text.strip())
            await finalize_login(cid, uc, event)
        except Exception as e:
            await event.respond(f"كلمة المرور خاطئة: {e}")

async def finalize_login(cid, cli, event):
    try:
        me = await cli.get_me()
        uname = f"@{me.username}" if me.username else (me.first_name or f"id{me.id}")
        info = user_clients.get(cid, {})
        sf = os.path.basename(info.get("session_file", _get_session_file(cid)))
        sp = _session_path(sf)
        try:
            r = cli.session.save()
            if asyncio.iscoroutine(r): await r
        except Exception: traceback.print_exc()
        db = load_db(DB_FILE); db.setdefault(cid, [])
        db[cid] = [a for a in db[cid] if a.get("username") != uname and _session_path(a.get("session_file")) != sp]
        db[cid].append({"username": uname, "session_file": sf, "phone": info.get("phone", "")})
        save_db(db, DB_FILE)
        try: await cli.disconnect()
        except Exception: pass
        await asyncio.sleep(0.3)
        if await start_user_client(cid, sp, uname):
            await event.respond(f"✅ تم تسجيل {uname} وحفظ الجلسة", buttons=home_kb(cid))
        else:
            await event.respond(f"⚠️ انحفظ {uname} بس ما اتصل، شوف سجل التشغيل", buttons=home_kb(cid))
    except Exception as e:
        await event.respond(f"خطأ حفظ: {e}")
    finally:
        user_states.pop(cid, None)
        user_clients.pop(cid, None)

async def restore_clients():
    try:
        for cid, accs in load_db(DB_FILE, force=True).items():
            if isinstance(accs, list):
                for a in accs:
                    if a.get("session_file"):
                        asyncio.create_task(start_user_client(str(cid), _session_path(a["session_file"]), a.get("username")))
    except Exception: pass

async def resume_publish():
    try:
        settings = load_db(SETTINGS_FILE, force=True)
        db = load_db(DB_FILE, force=True)
        supers = load_db(SUPERS_FILE, force=True)
        msgs = load_db(MESSAGES_FILE, force=True)
        for cid, conf in list(settings.items()):
            if not isinstance(conf, dict) or not conf.get("publishing"): continue
            if str(cid).startswith("__") or cid == COLORS_USERS_KEY: continue
            cid = str(cid)
            if db.get(cid) and supers.get(cid) and msgs.get(cid):
                if cid not in publishing_tasks or publishing_tasks[cid].done():
                    publishing_tasks[cid] = asyncio.create_task(publishing_loop(cid))
    except Exception: pass

async def main():
    start_health_server()
    print("Starting Bot...")
    print(f"API_ID={API_ID} APP_VERSION={APP_VERSION}")
    await bot.start(bot_token=BOT_TOKEN)
    print("Bot is Running...")
    await restore_clients()
    await asyncio.sleep(2)
    await resume_publish()
    asyncio.create_task(watchdog())
    await bot.run_until_disconnected()

if __name__ == "__main__":
    asyncio.run(main())
