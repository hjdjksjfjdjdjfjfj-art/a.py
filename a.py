import os
import json
import re
import time
import shutil
import random
import asyncio
import logging
import traceback
from contextvars import ContextVar

# ---- Telethon فقط ----
from telethon import TelegramClient, events, Button, utils as tl_utils
import telethon.errors as tl_errors
from telethon.tl.functions.channels import CreateChannelRequest, InviteToChannelRequest
from telethon.tl.functions.messages import ExportChatInviteRequest, CheckChatInviteRequest
from telethon.errors import (
    SessionPasswordNeededError, PhoneCodeInvalidError, PhoneCodeExpiredError, FloodWaitError,
    ApiIdInvalidError, ChatWriteForbiddenError, PeerIdInvalidError, ChannelPrivateError,
    QueryIdInvalidError, PeerFloodError, SlowModeWaitError, UserBannedInChannelError,
    RPCError
)
from telethon.network import ConnectionTcpObfuscated

logging.getLogger("telethon").setLevel(logging.ERROR)

# ✅ بيانات API
BOT_TOKEN = "9067615868:AAFXrhfo94cuRJPhdNIpWO1cR9idhyFQqKs"
API_ID = 34001399
API_HASH = "4c0b01550fcbe8a6c8ef766408c990be"

APP_VERSION = "10.14.5"
DEVICE_MODEL = "Samsung SM-G998B"
SYSTEM_VERSION = "SDK 33"

SUDO_ID = 1920665874

FATAL_SESSION_ERRORS = tuple(
    getattr(tl_errors, name)
    for name in ["UserDeactivatedError", "UserDeactivatedBanError", "AuthKeyUnregisteredError", "SessionRevokedError"]
    if hasattr(tl_errors, name)
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def _full_path(name):
    if os.path.isabs(name):
        return name
    return os.path.join(BASE_DIR, name)

def _session_path(name):
    if not name:
        return None
    base = os.path.basename(str(name))
    if base.endswith(".session"):
        base = base[:-8]
    return os.path.join(BASE_DIR, base)

DB_FILE = _full_path("accounts_data.json")
SUPERS_FILE = _full_path("supers_data.json")
SETTINGS_FILE = _full_path("settings_data.json")
MESSAGES_FILE = _full_path("post_messages.json")
REPLIES_FILE = _full_path("replies_data.json")
STORAGE_FILE = _full_path("storage_data.json")
USERS_FILE = _full_path("users_data.json")

COLORS_USERS_KEY = "__colors_users__"
CURRENT_UI_USER_ID = ContextVar("current_ui_user_id", default=None)

bot = TelegramClient(_full_path("main_bot_session"), API_ID, API_HASH)

def _get_session_file(chat_id, phone=None):
    if phone:
        clean = phone.replace("+", "").replace(" ", "").replace("-", "")
        return f"user_{chat_id}_{clean}"
    return f"user_{chat_id}"

db_cache = None
supers_cache = None
settings_cache = None
messages_cache = None
replies_cache = None
storage_cache = None
users_cache = None

def _read_json_safe(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, (dict, list)) else {}
    except Exception:
        bak = path + ".bak"
        if os.path.exists(bak):
            try:
                with open(bak, "r", encoding="utf-8") as fb:
                    data = json.load(fb)
                    print(f"⚠️ تم استرجاع نسخة احتياطية لـ {os.path.basename(path)}")
                    return data if isinstance(data, (dict, list)) else {}
            except Exception:
                pass
        return {}

def load_db(file_path, force=False):
    global db_cache, supers_cache, settings_cache, messages_cache, replies_cache, storage_cache, users_cache
    if not force:
        if file_path == DB_FILE and db_cache is not None: return db_cache
        if file_path == SUPERS_FILE and supers_cache is not None: return supers_cache
        if file_path == SETTINGS_FILE and settings_cache is not None: return settings_cache
        if file_path == MESSAGES_FILE and messages_cache is not None: return messages_cache
        if file_path == REPLIES_FILE and replies_cache is not None: return replies_cache
        if file_path == STORAGE_FILE and storage_cache is not None: return storage_cache
        if file_path == USERS_FILE and users_cache is not None: return users_cache

    res = _read_json_safe(file_path)

    if file_path == DB_FILE: db_cache = res
    elif file_path == SUPERS_FILE: supers_cache = res
    elif file_path == SETTINGS_FILE: settings_cache = res
    elif file_path == MESSAGES_FILE: messages_cache = res
    elif file_path == REPLIES_FILE: replies_cache = res
    elif file_path == STORAGE_FILE: storage_cache = res
    elif file_path == USERS_FILE: users_cache = res
    return res

def save_db(data, file_path):
    global db_cache, supers_cache, settings_cache, messages_cache, replies_cache, storage_cache, users_cache
    if file_path == DB_FILE: db_cache = data
    elif file_path == SUPERS_FILE: supers_cache = data
    elif file_path == SETTINGS_FILE: settings_cache = data
    elif file_path == MESSAGES_FILE: messages_cache = data
    elif file_path == REPLIES_FILE: replies_cache = data
    elif file_path == STORAGE_FILE: storage_cache = data
    elif file_path == USERS_FILE: users_cache = data

    tmp = file_path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            try: os.fsync(f.fileno())
            except Exception: pass
        if os.path.exists(file_path):
            try: shutil.copy2(file_path, file_path + ".bak")
            except Exception: pass
        os.replace(tmp, file_path)
    except Exception as e:
        print(f"❌ فشل حفظ {os.path.basename(file_path)}: {e}")
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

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
cooldown_notified = {}

def get_session_lock(session_path):
    if session_path not in session_locks:
        session_locks[session_path] = asyncio.Lock()
    return session_locks[session_path]

def get_user_colors_enabled(chat_id):
    try:
        settings = load_db(SETTINGS_FILE)
        users_colors = settings.get(COLORS_USERS_KEY, {})
        return bool(users_colors.get(str(chat_id), True))
    except Exception:
        return True

def set_user_colors_enabled(chat_id, enabled):
    settings = load_db(SETTINGS_FILE)
    users_colors = settings.setdefault(COLORS_USERS_KEY, {})
    users_colors[str(chat_id)] = bool(enabled)
    save_db(settings, SETTINGS_FILE)

def is_publishing(chat_id):
    try:
        return bool(load_db(SETTINGS_FILE, force=True).get(str(chat_id), {}).get("publishing", False))
    except Exception:
        return False

def set_publishing(chat_id, active):
    sdb = load_db(SETTINGS_FILE, force=True)
    sdb.setdefault(str(chat_id), {})["publishing"] = bool(active)
    save_db(sdb, SETTINGS_FILE)

def get_user_timer(chat_id):
    settings = load_db(SETTINGS_FILE)
    return settings.get(str(chat_id), {}).get("timer", "10 ثوان")

def get_anti_ban(chat_id):
    return load_db(SETTINGS_FILE).get(str(chat_id), {}).get("anti_ban", False)

def parse_timer_seconds(timer_str):
    timer_str = str(timer_str).strip().lower()
    if "-" in timer_str:
        parts = timer_str.split("-")
        a = parse_timer_seconds(parts[0])
        b = parse_timer_seconds(parts[1])
        return random.randint(min(a, b), max(a, b))
    if timer_str.endswith("s") or "ثواني" in timer_str or "ثانية" in timer_str or "ثوان" in timer_str:
        num = re.findall(r'\d+', timer_str)
        return int(num[0]) if num else 10
    elif timer_str.endswith("m") or "دقائق" in timer_str or "دقيقة" in timer_str:
        num = re.findall(r'\d+', timer_str)
        return int(num[0]) * 60 if num else 60
    elif timer_str.isdigit():
        return int(timer_str)
    return 10

# =============== أزرار ===============
def get_btn_style(chat_id, color):
    if not get_user_colors_enabled(chat_id):
        return None
    if color in ["primary", "success", "danger"]:
        return color
    return None

def _safe_inline(text, data, style=None):
    if style:
        try:
            return Button.inline(text, data=data, style=style)
        except (TypeError, AttributeError):
            pass
    return Button.inline(text, data=data)

def _safe_url(text, url, style=None):
    if style:
        try:
            return Button.url(text, url, style=style)
        except (TypeError, AttributeError):
            pass
    return Button.url(text, url)

def make_btn(chat_id, text, data, color=None):
    return _safe_inline(text, data, get_btn_style(chat_id, color))

def make_url_btn(chat_id, text, url, color=None):
    return _safe_url(text, url, get_btn_style(chat_id, color))

def main_keyboard(chat_id=None):
    colors_enabled = get_user_colors_enabled(chat_id) if chat_id is not None else True
    buttons = [
        [make_btn(chat_id, "حساباتي 👨‍💻", b"accounts", "primary"), make_btn(chat_id, "السوبرات الحالية 🐣", b"current_super", "primary")],
        [make_btn(chat_id, "إضافة سوبر 🐥", b"add_super", "danger"), make_btn(chat_id, "رسائل النشر 🐥", b"post_msg", "danger")],
        [make_btn(chat_id, "ضبط مدة النشر 🧑‍🍳", b"timer", "danger"), make_btn(chat_id, "إيقاف النشر 🍿", b"stop_post", "success")],
        [make_btn(chat_id, "بدء النشر 🐥", b"start_post", "success"), make_btn(chat_id, "الردود 🧑‍🏫", b"replies", "primary")],
        [make_btn(chat_id, "تخزين 📻", b"storage", "primary"), make_btn(chat_id, "إطفاء الألوان 🌸" if colors_enabled else "تشغيل الألوان 🌸", b"toggle_colors", "success")],
        [make_url_btn(chat_id, "المطوّر 🐥", "https://t.me/u_8_y", "success")]
    ]
    if str(chat_id) == str(SUDO_ID):
        buttons.insert(-1, [make_btn(chat_id, "لوحة التحكم ⚙️", b"admin_panel", "danger")])
    return buttons

def replies_main_keyboard(chat_id):
    replies_db = load_db(REPLIES_FILE).get(chat_id, {})
    welcome_msg = replies_db.get("welcome")
    status_text = "مفعل 🌸" if welcome_msg else "معطل 🥊"
    return [
        [make_btn(chat_id, "الردود 👨‍🏫", b"list_replies", "success"), make_btn(chat_id, "اضف رد 👨‍🏫", b"add_reply", "success")],
        [make_btn(chat_id, "حذف الترحيب 🐥", b"del_welcome", "primary"), make_btn(chat_id, "إضافة ترحيب 👨‍🏫", b"add_welcome", "danger")],
        [make_btn(chat_id, "تجاهل شخص 🐥", b"add_ignore", "success")],
        [make_btn(chat_id, "الرئيسية 🧑‍🌾", b"go_home", "success")]
    ], status_text

def accounts_keyboard(chat_id):
    return [
        [make_btn(chat_id, "إدارة الحسابات 🎨", b"manage_accs", "primary"), make_btn(chat_id, "إضافة حساب 📲", b"add_acc", "success")],
        [make_btn(chat_id, "الرئيسية 🐥", b"go_home", "danger")]
    ]

def home_keyboard(chat_id):
    return [[make_btn(chat_id, "الرئيسية 🐥", b"go_home", "primary")]]

def post_status_keyboard(chat_id, show_stop=True):
    if show_stop:
        return [[make_btn(chat_id, "إيقاف 🛑", b"stop_post", "primary"), make_btn(chat_id, "الرئيسية 🐥", b"go_home", "danger")]]
    return [[make_btn(chat_id, "بدء 🥶", b"start_post", "primary"), make_btn(chat_id, "الرئيسية 🐥", b"go_home", "success")]]

def no_accounts_keyboard(chat_id):
    return [[make_btn(chat_id, "إضافة حساب 🙋‍♂️", b"add_acc", "danger")], [make_btn(chat_id, "الرئيسية 🐥", b"go_home", "danger")]]

def _build_group_link(identifier, is_private, link=None):
    if link:
        return link
    ident = str(identifier)
    if not is_private and ident.startswith("@"):
        return f"https://t.me/{ident[1:]}"
    if ident.startswith("-100"):
        return f"https://t.me/c/{ident[4:]}/1"
    if ident.startswith("-") and ident.lstrip("-").isdigit():
        return f"tg://openmessage?chat_id={ident}"
    return None

def build_groups_page(chat_id, page=0):
    groups = cached_groups.get(chat_id, [])
    start_idx = page * 10
    end_idx = start_idx + 10
    current_page_groups = groups[start_idx:end_idx]
    user_supers = load_db(SUPERS_FILE).get(chat_id, [])
    added_identifiers = {s.get("identifier") if isinstance(s, dict) else str(s) for s in user_supers}
    buttons = []
    for idx, g in enumerate(current_page_groups):
        title = g["title"]
        identifier = g["identifier"]
        is_private = g.get("is_private", False)
        link = _build_group_link(identifier, is_private, g.get("link"))
        if link:
            icon = "🔒" if is_private else "🐥"
            group_btn = make_url_btn(chat_id, f"{title} {icon}", link, "primary")
        else:
            group_btn = make_btn(chat_id, f"{title} 🔒", b"private_info", "primary")
        if identifier in added_identifiers:
            action_btn = make_btn(chat_id, "حذف 🐥", f"remove_sup_{idx}_{page}".encode(), "danger")
        else:
            action_btn = make_btn(chat_id, "إضافة 🧑‍🍳", f"save_sup_{idx}_{page}".encode(), "success")
        buttons.append([group_btn, action_btn])
    nav_row = []
    if page > 0:
        nav_row.append(make_btn(chat_id, "السابق ⬅️", f"page_{page - 1}".encode(), "primary"))
    if end_idx < len(groups):
        nav_row.append(make_btn(chat_id, "التالي 👩‍🦽", f"page_{page + 1}".encode(), "success"))
    if nav_row:
        buttons.append(nav_row)
    buttons.append([make_btn(chat_id, "إضافة يدويًا 🧑‍🍳", b"manual_add_super", "primary")])
    buttons.append([make_btn(chat_id, "الرئيسية 🐥", b"go_home", "success")])
    return buttons

async def safe_edit(event, text, buttons=None):
    try:
        await event.edit(text, buttons=buttons, link_preview=False)
    except QueryIdInvalidError:
        pass
    except Exception:
        try:
            await event.respond(text, buttons=buttons, link_preview=False)
        except Exception:
            pass

# =============== إدارة العملاء ===============
async def start_user_client_listener(chat_id, session_file, username):
    session_path = _session_path(session_file)
    if not session_path:
        return None

    lock = get_session_lock(session_path)
    async with lock:
        if chat_id not in active_user_clients:
            active_user_clients[chat_id] = {}

        existing = active_user_clients[chat_id].get(session_path)
        if existing:
            try:
                if existing.is_connected():
                    return existing
                await existing.connect()
                if await existing.is_user_authorized():
                    return existing
            except Exception:
                pass
            try: await existing.disconnect()
            except Exception: pass
            try: existing.session.close()
            except Exception: pass
            active_user_clients[chat_id].pop(session_path, None)

        client_user = TelegramClient(
            session_path, API_ID, API_HASH,
            device_model=DEVICE_MODEL, system_version=SYSTEM_VERSION,
            app_version=APP_VERSION, lang_code="ar", system_lang_code="ar-SA",
            connection=ConnectionTcpObfuscated
        )
        try:
            await client_user.connect()
            if not await client_user.is_user_authorized():
                await client_user.disconnect()
                return None
        except Exception:
            try:
                client_user = TelegramClient(
                    session_path, API_ID, API_HASH,
                    device_model=DEVICE_MODEL, system_version=SYSTEM_VERSION,
                    app_version=APP_VERSION, lang_code="ar", system_lang_code="ar-SA"
                )
                await client_user.connect()
                if not await client_user.is_user_authorized():
                    await client_user.disconnect()
                    return None
            except Exception:
                return None

        try:
            await client_user.session.save()
        except Exception:
            pass

        @client_user.on(events.NewMessage(incoming=True))
        async def incoming_all_handler(event):
            try:
                msg = event.message
                sender = await event.get_sender()
                sender_id = str(sender.id) if sender else "غير معروف"
                sender_name = (getattr(sender, "first_name", None) or "مستخدم") if sender else "مستخدم"
                uname = getattr(sender, "username", None) if sender else None

                me = await client_user.get_me()
                is_private = event.is_private
                body_text = (msg.text or getattr(msg, "caption", None) or "")
                is_mentioned = bool(me.username and ("@" + me.username.lower()) in body_text.lower())
                is_reply = False
                if msg.reply_to_msg_id:
                    try:
                        replied = await msg.get_reply_message()
                        if replied and replied.sender_id == me.id:
                            is_reply = True
                    except Exception:
                        pass

                if is_private:
                    replies_db = load_db(REPLIES_FILE).get(chat_id, {})
                    ignored = replies_db.get("ignored", [])
                    if sender_id not in ignored and (uname or "").lower() not in ignored:
                        text_lower = (msg.text or "").strip().lower()
                        word_replies = replies_db.get("word_replies", {})
                        if text_lower in word_replies:
                            await client_user.send_message(msg.chat_id, word_replies[text_lower], reply_to=msg.id)
                        else:
                            welcome = replies_db.get("welcome")
                            if welcome:
                                history_count = 0
                                async for _ in client_user.iter_messages(msg.chat_id, limit=2):
                                    history_count += 1
                                if history_count <= 1:
                                    await client_user.send_message(msg.chat_id, welcome, reply_to=msg.id)

                if is_private or is_mentioned or is_reply:
                    storage_chat = load_db(STORAGE_FILE).get(chat_id)
                    if storage_chat:
                        target_chat_id = int(storage_chat)
                        msg_body = msg.text or getattr(msg, "caption", None) or "مرفق"
                        link = None
                        if is_private:
                            link = f"tg://user?id={sender_id}"
                        else:
                            try:
                                chat_entity = await msg.get_chat()
                                cu = getattr(chat_entity, "username", None)
                                if cu:
                                    link = f"https://t.me/{cu}/{msg.id}"
                            except Exception:
                                pass
                        log_text = (
                            f"المجموعة : {'الخاص' if is_private else 'مجموعة'}\n"
                            f"⌔┊المـرسـل : {sender_name}"
                            + (f" (@{uname})" if uname else "")
                            + f"\n⌔┊الرســالـه : {msg_body}\n"
                            + (f"⌔┊رابـط الرسـاله : اضغط هنا\n" if link and link.startswith("https://t.me") else "")
                            + f"{msg.chat_id}\n{msg.id}"
                        )
                        markup = [[Button.url("اضغط هنا", link)]] if (link and link.startswith("https://t.me")) else None
                        try:
                            if msg.text:
                                await client_user.send_message(target_chat_id, log_text, buttons=markup, link_preview=False)
                            else:
                                try:
                                    await client_user.send_file(target_chat_id, msg, caption=log_text, buttons=markup)
                                except Exception:
                                    await client_user.send_message(target_chat_id, log_text, buttons=markup, link_preview=False)
                        except Exception:
                            pass
            except Exception:
                pass

        active_user_clients[chat_id][session_path] = client_user
        return client_user

async def _ensure_user_client(chat_id, acc):
    session_file = acc.get("session_file")
    username = acc.get("username")
    if not session_file:
        return None
    session_path = _session_path(session_file)
    if chat_id not in active_user_clients:
        active_user_clients[chat_id] = {}
    existing = active_user_clients[chat_id].get(session_path)
    if existing:
        try:
            if existing.is_connected():
                return existing
            await existing.connect()
            if await existing.is_user_authorized():
                return existing
        except Exception:
            pass
    return await start_user_client_listener(chat_id, session_path, username)

async def fetch_and_cache_groups(chat_id):
    user_accs = load_db(DB_FILE).get(chat_id, [])
    if not user_accs:
        return None
    user_client = await _ensure_user_client(chat_id, user_accs[0])
    if not user_client:
        return None
    session_path = _session_path(user_accs[0].get("session_file"))
    try:
        fetched_groups = []
        async for dialog in user_client.iter_dialogs(limit=None):
            entity = dialog.entity
            try:
                try:
                    pid = str(tl_utils.get_peer_id(entity))
                except Exception:
                    pid = str(getattr(entity, "id", ""))
                resolved_entities[(session_path, pid)] = entity
                un = getattr(entity, "username", None)
                if un:
                    resolved_entities[(session_path, "@" + un.lower())] = entity
                if getattr(entity, "id", None):
                    resolved_entities[(session_path, str(entity.id))] = entity

                is_megagroup = bool(getattr(entity, "megagroup", False) or getattr(entity, "gigagroup", False))
                is_chat = entity.__class__.__name__ == "Chat"
                if not (is_megagroup or is_chat):
                    continue
                username = getattr(entity, "username", None)
                title = getattr(entity, "title", None) or "كروب"
                if username:
                    fetched_groups.append({
                        "title": title,
                        "identifier": f"@{username}",
                        "is_private": False,
                        "link": f"https://t.me/{username}"
                    })
                else:
                    link = None
                    if is_megagroup:
                        link = f"https://t.me/c/{entity.id}/1"
                    elif is_chat:
                        try:
                            inv = await user_client(ExportChatInviteRequest(entity))
                            if inv and getattr(inv, "link", None):
                                link = inv.link
                        except Exception:
                            link = f"tg://openmessage?chat_id={pid}"
                    fetched_groups.append({
                        "title": title,
                        "identifier": pid,
                        "is_private": True,
                        "link": link
                    })
            except Exception:
                continue
        cached_groups[chat_id] = fetched_groups
        warmed_clients.add(session_path)
        return fetched_groups
    except FloodWaitError as e:
        await asyncio.sleep(e.seconds)
        return None
    except Exception:
        return None

async def refresh_dialogs_cache(client, session_path):
    try:
        async for dialog in client.iter_dialogs(limit=None):
            ent = dialog.entity
            try:
                pid = str(tl_utils.get_peer_id(ent))
            except Exception:
                pid = str(getattr(ent, "id", ""))
            resolved_entities[(session_path, pid)] = ent
            if getattr(ent, "id", None):
                resolved_entities[(session_path, str(ent.id))] = ent
            un = getattr(ent, "username", None)
            if un:
                resolved_entities[(session_path, "@" + un.lower())] = ent
        warmed_clients.add(session_path)
    except Exception:
        pass

async def ensure_warmed(client, session_path):
    if session_path in warmed_clients:
        return
    await refresh_dialogs_cache(client, session_path)

async def resolve_entity_for_client(client, session_path, target):
    ident = str(target.get("identifier") if isinstance(target, dict) else target).strip()
    link = target.get("link") if isinstance(target, dict) else None

    key_ident = ident.lower() if ident.startswith("@") else ident
    cached_ent = resolved_entities.get((session_path, key_ident))
    if cached_ent:
        return cached_ent

    if link and "/c/" in link:
        try:
            ch_id = link.split("/c/")[1].split("/")[0]
            cached_ent = resolved_entities.get((session_path, f"-100{ch_id}")) or resolved_entities.get((session_path, ch_id))
            if cached_ent:
                return cached_ent
        except Exception:
            pass

    candidates = []
    if ident.startswith("@"):
        candidates.append(ident)
    elif ident.lstrip("-").isdigit():
        try:
            candidates.append(int(ident))
        except Exception:
            pass
        candidates.append(ident)
    else:
        candidates.append(ident)
    if link:
        candidates.append(link)

    for cand in candidates:
        try:
            ent = await client.get_entity(cand)
            resolved_entities[(session_path, key_ident)] = ent
            return ent
        except Exception:
            continue

    if link and ("t.me/+" in link or "joinchat" in link):
        try:
            invite_hash = link.rstrip("/").split("/")[-1]
            inv = await client(CheckChatInviteRequest(invite_hash))
            if hasattr(inv, "chat") and inv.chat:
                resolved_entities[(session_path, key_ident)] = inv.chat
                return inv.chat
        except Exception:
            pass

    await refresh_dialogs_cache(client, session_path)
    cached_ent = resolved_entities.get((session_path, key_ident))
    if cached_ent:
        return cached_ent
    if link and "/c/" in link:
        try:
            ch_id = link.split("/c/")[1].split("/")[0]
            cached_ent = resolved_entities.get((session_path, f"-100{ch_id}")) or resolved_entities.get((session_path, ch_id))
            if cached_ent:
                return cached_ent
        except Exception:
            pass

    raise ValueError(f"تعذر العثور على الكروب: {ident}")

async def reset_user_session(chat_id):
    if chat_id in user_clients:
        info = user_clients[chat_id]
        if isinstance(info, dict) and info.get("client"):
            try: await info["client"].disconnect()
            except Exception: pass
        user_clients.pop(chat_id, None)
    user_states.pop(chat_id, None)

# =============== النشر المستمر ===============
async def _notify_cooldown(chat_id, session_path, msg):
    now = time.time()
    key = (str(chat_id), session_path)
    if now - cooldown_notified.get(key, 0) < 300:
        return
    cooldown_notified[key] = now
    try:
        await bot.send_message(int(chat_id), f"⏳ {msg}\n\n✅ البوت مستمر تلقائياً وسيعود للنشر أول ما ينتهي القيد بدون تدخل منك.")
    except Exception:
        pass

async def publishing_loop(chat_id):
    chat_id = str(chat_id)
    print(f"[{chat_id}] 🚀 بدأ النشر التلقائي...")
    last_notified = 0

    while True:
        try:
            if not is_publishing(chat_id):
                print(f"[{chat_id}] 🛑 التوقف بناءً على إعدادات المستخدم.")
                break

            user_supers = load_db(SUPERS_FILE, force=True).get(chat_id, [])
            raw_msgs = load_db(MESSAGES_FILE, force=True).get(chat_id, [])
            user_accs = load_db(DB_FILE, force=True).get(chat_id, [])

            active_msgs = [
                (m.get("text", "") if isinstance(m, dict) else str(m))
                for m in raw_msgs
                if (isinstance(m, dict) and m.get("active", True)) or isinstance(m, str)
            ]
            active_msgs = [m for m in active_msgs if str(m).strip()]

            if not user_supers or not active_msgs or not user_accs:
                print(f"[{chat_id}] ⏳ بيانات ناقصة مؤقتاً (حسابات:{len(user_accs)} سوبرات:{len(user_supers)} رسائل:{len(active_msgs)}) - انتظار 10 ثواني")
                await asyncio.sleep(10)
                continue

            anti_ban = get_anti_ban(chat_id)
            sent_round = 0
            errors_round = []
            min_cooldown_remaining = None
            skipped_all_cooldown = True
            now = time.time()

            for acc in user_accs:
                acc_name = acc.get("username", "حساب")
                sf_path = _session_path(acc.get("session_file"))
                if not sf_path:
                    continue

                cd_until = account_cooldowns.get(sf_path, 0)
                if now < cd_until:
                    remain = cd_until - now
                    if min_cooldown_remaining is None or remain < min_cooldown_remaining:
                        min_cooldown_remaining = remain
                    print(f"[{chat_id}] ⏳ الحساب ({acc_name}) في فترة راحة تلقائية، متبقي {int(remain)} ثانية")
                    continue

                skipped_all_cooldown = False
                pub_client = await _ensure_user_client(chat_id, acc)
                if not pub_client:
                    pub_client = await start_user_client_listener(chat_id, sf_path, acc_name)

                if not pub_client:
                    account_cooldowns[sf_path] = time.time() + 30
                    errors_round.append(f"الحساب ({acc_name}) غير متصل أو الجلسة منتهية")
                    print(f"[{chat_id}] ❌ تعذر الاتصال بـ {acc_name} (محاولة تلقائية بعد 30 ث)")
                    continue

                await ensure_warmed(pub_client, sf_path)
                print(f"[{chat_id}] 🔄 بدء النشر من الحساب: {acc_name}")
                account_stopped = False

                for target in user_supers:
                    if not is_publishing(chat_id):
                        break
                    identifier = target.get("identifier") if isinstance(target, dict) else str(target)
                    msg_to_send = random.choice(active_msgs)

                    try:
                        entity = await resolve_entity_for_client(pub_client, sf_path, target)
                        await pub_client.send_message(entity, msg_to_send)
                        sent_round += 1
                        peer_flood_counts.pop(sf_path, None)
                        print(f"[{chat_id}] ✅ ({acc_name}) نشر في: {identifier}")
                    except FloodWaitError as e:
                        wait_s = e.seconds + random.randint(2, 6)
                        account_cooldowns[sf_path] = time.time() + wait_s
                        errors_round.append(f"حظر مؤقت FloodWait ({wait_s} ثانية)")
                        print(f"[{chat_id}] ⚠️ ({acc_name}) حظر مؤقت {wait_s} ثانية")
                        await _notify_cooldown(chat_id, sf_path, f"الحساب ({acc_name}) عليه انتظار مؤقت FloodWait لمدة {wait_s} ثانية.")
                        account_stopped = True
                        break
                    except SlowModeWaitError as e:
                        wait_s = e.seconds + random.randint(1, 3)
                        errors_round.append(f"وضع بطيء في {identifier} ({wait_s} ثانية)")
                        print(f"[{chat_id}] ⏳ ({acc_name}) SlowMode {wait_s} ثانية في {identifier}")
                        await asyncio.sleep(wait_s)
                    except PeerFloodError:
                        cnt = peer_flood_counts.get(sf_path, 0) + 1
                        peer_flood_counts[sf_path] = cnt
                        wait_s = min(300 * cnt, 1800) + random.randint(10, 60)
                        account_cooldowns[sf_path] = time.time() + wait_s
                        mins = max(1, wait_s // 60)
                        errors_round.append(f"حظر إرسال مؤقت PeerFlood ({mins} دقيقة)")
                        print(f"[{chat_id}] 🚫 ({acc_name}) PeerFlood! راحة {mins} دقيقة ثم يكمل.")
                        await _notify_cooldown(chat_id, sf_path, f"الحساب ({acc_name}) تعرض لحظر إرسال مؤقت (PeerFlood).\nسيتم إيقافه مؤقتاً {mins} دقيقة ثم يكمل النشر تلقائياً.")
                        account_stopped = True
                        break
                    except ChatWriteForbiddenError:
                        errors_round.append(f"لا توجد صلاحية كتابة في {identifier}")
                        print(f"[{chat_id}] ❌ ({acc_name}) لا يملك صلاحية الكتابة في {identifier}")
                    except UserBannedInChannelError:
                        errors_round.append(f"الحساب محظور من {identifier}")
                        print(f"[{chat_id}] ❌ ({acc_name}) محظور من {identifier}")
                    except FATAL_SESSION_ERRORS as e:
                        account_cooldowns[sf_path] = time.time() + 3600
                        errors_round.append(f"جلسة الحساب ({acc_name}) منتهية")
                        print(f"[{chat_id}] ❌ ({acc_name}) الجلسة منتهية أو الحساب محظور: {e}")
                        account_stopped = True
                        break
                    except RPCError as e:
                        err_s = str(e)
                        if "FLOOD" in err_s.upper() or "WAIT" in err_s.upper() or "RESTRICTED" in err_s.upper():
                            nums = re.findall(r'\d+', err_s)
                            wait_s = int(nums[0]) if nums else 300
                            wait_s += random.randint(2, 6)
                            account_cooldowns[sf_path] = time.time() + wait_s
                            errors_round.append(f"قيد مؤقت ({wait_s} ثانية)")
                            print(f"[{chat_id}] ⚠️ ({acc_name}) قيد مؤقت: {err_s} -> انتظار {wait_s} ث")
                            await _notify_cooldown(chat_id, sf_path, f"الحساب ({acc_name}) عليه قيد مؤقت ({wait_s} ثانية).")
                            account_stopped = True
                            break
                        else:
                            errors_round.append(f"{identifier}: {e}")
                            print(f"[{chat_id}] ❌ ({acc_name}) فشل في {identifier}: {e}")
                    except Exception as e:
                        msg_err = str(e)
                        if "Could not find the input entity" in msg_err or "Cannot find any entity" in msg_err:
                            msg_err = f"الكروب غير متاح في كاش الحساب ({identifier})"
                        errors_round.append(msg_err)
                        print(f"[{chat_id}] ❌ ({acc_name}) فشل في {identifier}: {e}")

                    if account_stopped:
                        break

                    delay = random.uniform(8, 15) if anti_ban else random.uniform(1.5, 3.5)
                    await asyncio.sleep(delay)

                if not account_stopped:
                    delay_acc = random.uniform(15, 30) if anti_ban else random.uniform(2, 4)
                    await asyncio.sleep(delay_acc)

            if sent_round == 0 and errors_round:
                now2 = time.time()
                if now2 - last_notified > 90:
                    last_notified = now2
                    reason = errors_round[0]
                    try:
                        await bot.send_message(
                            int(chat_id),
                            f"⚠️ لم يتم إرسال رسائل في هذه الجولة.\nالسبب: {reason}\n\n✅ البوت مستمر وسيعيد المحاولة تلقائياً."
                        )
                    except Exception:
                        pass

            timer_str = get_user_timer(chat_id)
            wait_time = parse_timer_seconds(timer_str)

            if skipped_all_cooldown and min_cooldown_remaining is not None:
                sleep_s = min(wait_time, max(5, int(min_cooldown_remaining) + 2))
                print(f"[{chat_id}] 💤 كل الحسابات في راحة. انتظار {sleep_s} ثانية...")
                await asyncio.sleep(sleep_s)
            else:
                print(f"[{chat_id}] 💤 اكتملت الجولة. انتظار {wait_time} ثانية.")
                await asyncio.sleep(wait_time)

        except asyncio.CancelledError:
            print(f"[{chat_id}] 🛑 تم إلغاء مهمة النشر.")
            break
        except Exception as e:
            print(f"[{chat_id}] ❌ خطأ غير متوقع في الحلقة: {e}")
            traceback.print_exc()
            await asyncio.sleep(10)

async def publishing_watchdog():
    while True:
        try:
            await asyncio.sleep(30)
            settings = load_db(SETTINGS_FILE, force=True)
            for cid, conf in list(settings.items()):
                if not isinstance(conf, dict):
                    continue
                if str(cid).startswith("__") or cid == COLORS_USERS_KEY:
                    continue
                if not conf.get("publishing"):
                    continue
                cid_s = str(cid)
                task = publishing_tasks.get(cid_s)
                if task is None or task.done():
                    print(f"[{cid_s}] 🔁 Watchdog: إعادة تشغيل مهمة النشر تلقائياً")
                    publishing_tasks[cid_s] = asyncio.create_task(publishing_loop(cid_s))
        except Exception as e:
            print(f"watchdog error: {e}")

# =============== الإدارة والاشتراك الإجباري ===============
def get_admin_settings():
    settings = load_db(SETTINGS_FILE)
    if not isinstance(settings, dict):
        settings = {}
    if not isinstance(settings.get("__force_sub_channels__"), list):
        settings["__force_sub_channels__"] = []
    return settings

def get_force_sub_channels():
    return get_admin_settings().get("__force_sub_channels__", [])

def is_force_sub_enabled():
    s = get_admin_settings()
    return bool(s.get("__force_sub_enabled__", False)) and bool(s.get("__force_sub_channels__", []))

async def check_user_subscription(user_id):
    channels = get_force_sub_channels()
    if not channels or not is_force_sub_enabled():
        return True
    for ch in channels:
        try:
            await bot.get_participant(int(ch["id"]), int(user_id))
        except Exception:
            return False
    return True

def force_sub_keyboard(chat_id):
    rows = []
    for ch in get_force_sub_channels():
        link = ch.get("link")
        title = ch.get("title") or ch.get("username") or "القناة"
        if link:
            rows.append([make_url_btn(chat_id, f"الاشتراك في {title} 📢", link, "primary")])
    rows.append([make_btn(chat_id, "تحقق من الاشتراك ✅", b"check_subscription", "success")])
    return rows

def admin_panel_keyboard(chat_id):
    s = get_admin_settings()
    enabled = bool(s.get("__force_sub_enabled__", False))
    channels = s.get("__force_sub_channels__", [])
    photo = s.get("__start_photo__")
    return [
        [make_btn(chat_id, "الاشتراك الإجباري: مفعل 🟢" if enabled else "الاشتراك الإجباري: معطل 🔴", b"admin_toggle_force_sub", "success" if enabled else "danger")],
        [make_btn(chat_id, f"قنوات الاشتراك ({len(channels)}) 📢", b"admin_channels", "primary"), make_btn(chat_id, "إضافة قناة ➕", b"admin_add_channel", "success")],
        [make_btn(chat_id, "تعيين صورة البداية 🖼️", b"admin_set_image", "primary"), make_btn(chat_id, "حذف صورة البداية 🗑️", b"admin_del_image", "danger")],
        [make_btn(chat_id, "حالة صورة البداية: موجودة ✅" if photo else "حالة صورة البداية: غير موجودة ❌", b"admin_noop", "primary")],
        [make_btn(chat_id, "الرئيسية 🐥", b"go_home", "success")]
    ]

def admin_channels_keyboard(chat_id):
    channels = get_force_sub_channels()
    rows = []
    for idx, ch in enumerate(channels):
        title = ch.get("title") or ch.get("username") or str(ch.get("id"))
        if ch.get("link"):
            btn = make_url_btn(chat_id, title, ch.get("link"), "primary")
        else:
            btn = make_btn(chat_id, title, b"admin_noop", "primary")
        rows.append([btn, make_btn(chat_id, "حذف 🗑️", f"admin_del_channel_{idx}".encode(), "danger")])
    rows.append([make_btn(chat_id, "إضافة قناة ➕", b"admin_add_channel", "success")])
    rows.append([make_btn(chat_id, "رجوع ⚙️", b"admin_panel", "primary")])
    return rows

async def send_start_screen(event):
    chat_id = event.chat_id
    sender = await event.get_sender()
    first_name = sender.first_name or "غير معروف"
    text = f"أهلاً بك يا [{first_name}](tg://user?id={chat_id}) 🧑‍🍳\n\nهذا بوت النشر التلقائي للسوبرات\nاستخدم الأزرار بالأسفل للتحكم"
    photo = get_admin_settings().get("__start_photo__")
    if photo and isinstance(photo, str) and os.path.exists(photo):
        try:
            await bot.send_file(chat_id, file=photo, caption=text, buttons=main_keyboard(chat_id), link_preview=False)
            return
        except Exception:
            pass
    try:
        await event.respond(text, buttons=main_keyboard(chat_id), link_preview=False)
    except Exception:
        await bot.send_message(chat_id, text, buttons=main_keyboard(chat_id), link_preview=False)

# =============== الأحداث ===============
@bot.on(events.NewMessage(pattern='/start'))
async def start_cmd(event):
    if not event.is_private: return
    chat_id = str(event.chat_id)
    CURRENT_UI_USER_ID.set(chat_id)
    await reset_user_session(chat_id)

    users_db = load_db(USERS_FILE)
    if chat_id not in users_db:
        sender = await event.get_sender()
        username = sender.username
        last_name = sender.last_name or ""
        full_name = " ".join(p for p in [sender.first_name, last_name] if p).strip() or "غير معروف"
        users_db[chat_id] = {
            "id": int(event.sender_id),
            "name": full_name,
            "username": f"@{username}" if username else "لا يوجد",
            "first_name": sender.first_name
        }
        save_db(users_db, USERS_FILE)
        try:
            await bot.send_message(SUDO_ID,
                f"👤 دخول مستخدم جديد للبوت!\n\nالاسم: {full_name}\nالمعرف: {'@' + username if username else 'لا يوجد'}\nالآيدي: {event.sender_id}\nالعدد الكلي: {len(users_db)}")
        except Exception:
            pass

    if str(event.sender_id) != str(SUDO_ID) and not await check_user_subscription(event.sender_id):
        await event.respond("🔒 يجب الاشتراك بالقنوات التالية أولاً.", buttons=force_sub_keyboard(chat_id))
        return

    user_accs = load_db(DB_FILE).get(chat_id, [])
    if user_accs:
        for acc in user_accs:
            sf = acc.get("session_file")
            uname = acc.get("username")
            if sf:
                asyncio.create_task(start_user_client_listener(chat_id, _session_path(sf), uname))

    await send_start_screen(event)

@bot.on(events.NewMessage(pattern='/admin'))
async def admin_cmd(event):
    if not event.is_private: return
    chat_id = str(event.chat_id)
    CURRENT_UI_USER_ID.set(chat_id)
    if str(event.sender_id) != str(SUDO_ID): return
    await event.respond("⚙️ لوحة تحكم البوت\n\nمن هنا تقدر تدير الاشتراك الإجباري وصورة البداية.", buttons=admin_panel_keyboard(chat_id))

@bot.on(events.NewMessage(pattern='/cancel'))
async def cancel_cmd(event):
    if not event.is_private: return
    chat_id = str(event.chat_id)
    CURRENT_UI_USER_ID.set(chat_id)
    await reset_user_session(chat_id)
    await event.respond("تم إلغاء العملية بنجاح. يمكنك البدء من جديد.", buttons=[[make_btn(chat_id, "العودة للرئيسية 🐥", b"go_home", "primary")]])

@bot.on(events.CallbackQuery)
async def callback_handler(event):
    chat_id = str(event.chat_id)
    CURRENT_UI_USER_ID.set(chat_id)
    data = event.data.decode('utf-8')
    try:
        await event.answer()
    except QueryIdInvalidError:
        pass
    except Exception:
        pass

    if data == "admin_noop":
        return

    if data == "resend_code":
        if chat_id in user_clients and user_clients[chat_id].get("client"):
            uc = user_clients[chat_id]["client"]
            phone = user_clients[chat_id]["phone"]
            try:
                await event.answer("جاري إعادة الإرسال...", alert=False)
                sent = await uc.send_code_request(phone)
                user_clients[chat_id]["phone_code_hash"] = sent.phone_code_hash
                msg = "تم إعادة إرسال كود التحقق. يرجى إدخاله الآن\nبهذا الشكل ( 5 4 3 2 1 ) فقط"
                await safe_edit(event, msg, buttons=[[Button.inline("لم يصلني الكود 🚁", data=b"resend_code")]])
            except FloodWaitError as e:
                await event.answer(f"عذراً، يجب الانتظار {e.seconds} ثانية قبل طلب كود جديد.", alert=True)
            except Exception as e:
                await event.answer(f"خطأ: {e}", alert=True)
        else:
            await event.answer("انتهت الجلسة. يرجى إرسال /start والبدء من جديد.", alert=True)
        return

    if data == "admin_panel":
        if str(event.sender_id) != str(SUDO_ID): return
        await safe_edit(event, "⚙️ لوحة تحكم البوت", admin_panel_keyboard(chat_id))
    elif data == "admin_toggle_force_sub":
        if str(event.sender_id) != str(SUDO_ID): return
        s = get_admin_settings()
        if not s.get("__force_sub_channels__"):
            return await safe_edit(event, "أضف قناة أولاً.", admin_panel_keyboard(chat_id))
        s["__force_sub_enabled__"] = not bool(s.get("__force_sub_enabled__", False))
        save_db(s, SETTINGS_FILE)
        await safe_edit(event, "⚙️ لوحة التحكم", admin_panel_keyboard(chat_id))
    elif data == "admin_channels":
        if str(event.sender_id) != str(SUDO_ID): return
        chs = get_force_sub_channels()
        text = "📢 قنوات الاشتراك:\n\n" + ("\n".join(f"{i+1}. {c.get('title') or c.get('username')}" for i, c in enumerate(chs)) if chs else "لا توجد قنوات.")
        await safe_edit(event, text, admin_channels_keyboard(chat_id))
    elif data == "admin_add_channel":
        if str(event.sender_id) != str(SUDO_ID): return
        user_states[str(SUDO_ID)] = {"step": "admin_add_channel"}
        await event.respond("📢 أرسل معرف القناة @mychannel (يجب أن يكون البوت عضواً فيها).")
    elif data.startswith("admin_del_channel_"):
        if str(event.sender_id) != str(SUDO_ID): return
        idx = int(data.replace("admin_del_channel_", ""))
        s = get_admin_settings()
        chs = s.get("__force_sub_channels__", [])
        if 0 <= idx < len(chs):
            chs.pop(idx)
            s["__force_sub_channels__"] = chs
            if not chs:
                s["__force_sub_enabled__"] = False
            save_db(s, SETTINGS_FILE)
        await safe_edit(event, "📢 قنوات الاشتراك:", admin_channels_keyboard(chat_id))
    elif data == "admin_set_image":
        if str(event.sender_id) != str(SUDO_ID): return
        user_states[str(SUDO_ID)] = {"step": "admin_set_image"}
        await event.respond("🖼️ أرسل الصورة الآن.")
    elif data == "admin_del_image":
        if str(event.sender_id) != str(SUDO_ID): return
        s = get_admin_settings()
        old_photo = s.pop("__start_photo__", None)
        if old_photo and isinstance(old_photo, str) and os.path.exists(old_photo):
            try: os.remove(old_photo)
            except Exception: pass
        save_db(s, SETTINGS_FILE)
        await safe_edit(event, "تم حذف الصورة 🗑️", admin_panel_keyboard(chat_id))
    elif data == "check_subscription":
        if await check_user_subscription(event.sender_id):
            try: await event.delete()
            except Exception: pass
            await send_start_screen(event)
    elif data == "toggle_colors":
        colors_enabled = not get_user_colors_enabled(chat_id)
        set_user_colors_enabled(chat_id, colors_enabled)
        await safe_edit(event, "تم تشغيل الألوان 🌸" if colors_enabled else "تم إطفاء الألوان 🌑", main_keyboard(chat_id))
    elif data == "private_info":
        await safe_edit(event, "🔒 هذا كروب خاص، لا يملك رابطاً عاماً.", main_keyboard(chat_id))
    elif data == "storage":
        current_store = load_db(STORAGE_FILE).get(chat_id, "لا توجد مجموعة تخزين")
        kb = [[make_btn(chat_id, "إنشاء مجموعة تخزين 📻", b"create_storage_group", "primary")], [make_btn(chat_id, "الرئيسية 🐥", b"go_home", "danger")]]
        await safe_edit(event, f"قسم التخزين 📻\n\n`{current_store}`", kb)
    elif data == "create_storage_group":
        storage_db = load_db(STORAGE_FILE)
        user_accs = load_db(DB_FILE).get(chat_id, [])
        if not user_accs:
            return await safe_edit(event, "⚠️ أضف حساباً أولاً.", no_accounts_keyboard(chat_id))
        acc = user_accs[0]
        if chat_id in storage_db and storage_db[chat_id]:
            existing_id = storage_db[chat_id]
            is_alive = False
            try:
                check = await _ensure_user_client(chat_id, acc)
                if check:
                    try:
                        await check.get_entity(int(existing_id))
                        is_alive = True
                    except Exception:
                        pass
            except Exception:
                pass
            if is_alive:
                return await safe_edit(event, f"⚠️ لديك مجموعة تخزين قائمة بالفعل!\n`{existing_id}`", home_keyboard(chat_id))
            storage_db.pop(chat_id, None)
            save_db(storage_db, STORAGE_FILE)
        await safe_edit(event, "جاري إنشاء مجموعة التخزين.. 🛡️✨")
        try:
            temp_cli = await _ensure_user_client(chat_id, acc)
            if not temp_cli:
                return await safe_edit(event, "⚠️ تعذر الاتصال بالحساب.", home_keyboard(chat_id))
            result = await temp_cli(CreateChannelRequest(
                title="مجموعة التخزين التلقائي 📻",
                about="تم انشاء هذه المجموعه عن طريق البوت",
                megagroup=True
            ))
            created = result.chats[0]
            new_id = tl_utils.get_peer_id(created)
            try:
                bot_me = await bot.get_me()
                if bot_me and bot_me.username:
                    await temp_cli(InviteToChannelRequest(created, [bot_me.username]))
            except Exception:
                pass
            storage_db[chat_id] = str(new_id)
            save_db(storage_db, STORAGE_FILE)
            await safe_edit(event, f"✅ تم إنشاء المجموعة!\n`{new_id}`", home_keyboard(chat_id))
        except Exception as e:
            await safe_edit(event, f"خطأ أثناء الإنشاء: {e}", home_keyboard(chat_id))
    elif data == "replies":
        kb, status = replies_main_keyboard(chat_id)
        await safe_edit(event, f"الردود التلقائية 😎\nترتيب الخاص: {status}", kb)
    elif data == "add_reply":
        user_states[chat_id] = {"step": "waiting_reply_word"}
        await event.respond("أرسل الكلمة 🐥\nللإلغاء /cancel")
    elif data == "list_replies":
        replies = load_db(REPLIES_FILE).get(chat_id, {}).get("word_replies", {})
        if not replies:
            await safe_edit(event, "لا توجد ردود.", [[make_btn(chat_id, "العودة 🐥", b"replies", "danger")]])
        else:
            text = "الردود:\n\n"
            buttons = []
            for w, r in replies.items():
                text += f"- ({w}) -> ({r})\n"
                buttons.append([make_btn(chat_id, f"حذف ({w}) 🗑️", f"del_rep_{w}".encode(), "danger")])
            buttons.append([make_btn(chat_id, "العودة 🐥", b"replies", "danger")])
            await safe_edit(event, text, buttons)
    elif data.startswith("del_rep_"):
        w = data.replace("del_rep_", "")
        rdb = load_db(REPLIES_FILE)
        if chat_id in rdb and "word_replies" in rdb[chat_id]:
            rdb[chat_id]["word_replies"].pop(w, None)
            save_db(rdb, REPLIES_FILE)
        event.data = b"list_replies"
        await callback_handler(event)
    elif data == "add_welcome":
        user_states[chat_id] = {"step": "waiting_welcome_msg"}
        await event.respond("أرسل نص الترحيب 🌸\nللإلغاء /cancel")
    elif data == "del_welcome":
        rdb = load_db(REPLIES_FILE)
        if chat_id in rdb:
            rdb[chat_id].pop("welcome", None)
            save_db(rdb, REPLIES_FILE)
        kb, status = replies_main_keyboard(chat_id)
        await safe_edit(event, f"تم الحذف 🛑\n\nترتيب الخاص: {status}", kb)
    elif data == "add_ignore":
        user_states[chat_id] = {"step": "waiting_ignore_user"}
        await event.respond("أرسل يوزر أو آيدي 🐥\nللإلغاء /cancel")
    elif data == "stop_post":
        set_publishing(chat_id, False)
        if chat_id in publishing_tasks and not publishing_tasks[chat_id].done():
            publishing_tasks[chat_id].cancel()
            publishing_tasks.pop(chat_id, None)
        await safe_edit(event, "تم إيقاف النشر 🛑", post_status_keyboard(chat_id, show_stop=False))
    elif data == "start_post":
        user_accs = load_db(DB_FILE).get(chat_id, [])
        user_supers = load_db(SUPERS_FILE).get(chat_id, [])
        active_msgs = [m for m in load_db(MESSAGES_FILE).get(chat_id, []) if (isinstance(m, dict) and m.get("active", True)) or isinstance(m, str)]
        if not user_accs:
            await safe_edit(event, "⚠️ أضف حساباً أولاً.", no_accounts_keyboard(chat_id))
        elif not user_supers or not active_msgs:
            await safe_edit(event, "🥰 لا سوبرات أو رسائل مفعلة.", post_status_keyboard(chat_id, show_stop=False))
        elif chat_id in publishing_tasks and not publishing_tasks[chat_id].done():
            set_publishing(chat_id, True)
            await safe_edit(event, "النشر يعمل 🚀", post_status_keyboard(chat_id, show_stop=True))
        else:
            set_publishing(chat_id, True)
            publishing_tasks[chat_id] = asyncio.create_task(publishing_loop(chat_id))
            await safe_edit(event, "بدأ النشر التلقائي 🚀\n✅ البوت سيبقى مستمراً ويعود تلقائياً عند أي قيد.", post_status_keyboard(chat_id, show_stop=True))
    elif data in ["post_msg", "back_to_post_msg"]:
        raw_msgs = load_db(MESSAGES_FILE).get(chat_id, [])
        user_msgs = [{"text": m, "active": True} if isinstance(m, str) else m for m in raw_msgs]
        buttons = []
        msg_text = "لا توجد رسائل." if not user_msgs else "الرسائل:\n\n"
        for i, m in enumerate(user_msgs, 1):
            st = "مفعلة" if m.get("active", True) else "معطلة"
            msg_text += f"- {i} | {st} | {m.get('text', '')}\n"
        anti_ban = get_anti_ban(chat_id)
        buttons.append([make_btn(chat_id, "مانع الحظر يعمل 🧙‍♂️" if anti_ban else "مانع الحظر متوقف 🧙‍♂️", b"toggle_anti_ban", "success" if anti_ban else "primary")])
        for i in range(len(user_msgs)):
            st = "تعطيل 🧑‍🌾" if user_msgs[i].get("active", True) else "تفعيل 🧙‍♂️"
            buttons.append([
                make_btn(chat_id, "حذف 🧑‍🌾", f"del_msg_{i}".encode(), "primary"),
                make_btn(chat_id, "تعديل 🧑‍🍳", f"edit_msg_{i}".encode(), "success"),
                make_btn(chat_id, st, f"toggle_msg_{i}".encode())
            ])
        buttons.append([make_btn(chat_id, "إضافة رسالة 🐥", b"add_post_msg", "danger")])
        buttons.append([make_btn(chat_id, "الرئيسية 🐥", b"go_home", "danger")])
        if data == "back_to_post_msg":
            await event.respond(msg_text, buttons=buttons)
        else:
            await safe_edit(event, msg_text, buttons)
    elif data.startswith("del_msg_"):
        idx = int(data.replace("del_msg_", ""))
        mdb = load_db(MESSAGES_FILE)
        msgs = mdb.get(chat_id, [])
        if 0 <= idx < len(msgs):
            msgs.pop(idx)
            mdb[chat_id] = msgs
            save_db(mdb, MESSAGES_FILE)
        event.data = b"post_msg"
        await callback_handler(event)
    elif data.startswith("toggle_msg_"):
        idx = int(data.replace("toggle_msg_", ""))
        mdb = load_db(MESSAGES_FILE)
        msgs = mdb.get(chat_id, [])
        if 0 <= idx < len(msgs):
            cur = msgs[idx].get("active", True) if isinstance(msgs[idx], dict) else True
            if isinstance(msgs[idx], str):
                msgs[idx] = {"text": msgs[idx], "active": not cur}
            else:
                msgs[idx]["active"] = not cur
            mdb[chat_id] = msgs
            save_db(mdb, MESSAGES_FILE)
        event.data = b"post_msg"
        await callback_handler(event)
    elif data.startswith("edit_msg_"):
        idx = int(data.replace("edit_msg_", ""))
        user_states[chat_id] = {"step": "waiting_edit_msg", "edit_idx": idx}
        await event.respond("أرسل النص الجديد\n\nللإلغاء /cancel")
    elif data == "add_post_msg":
        user_states[chat_id] = {"step": "waiting_post_msg"}
        await event.respond("🐥 أرسل نص الرسالة\n\nللإلغاء /cancel")
    elif data == "toggle_anti_ban":
        sdb = load_db(SETTINGS_FILE)
        sdb.setdefault(chat_id, {})
        sdb[chat_id]["anti_ban"] = not sdb[chat_id].get("anti_ban", False)
        save_db(sdb, SETTINGS_FILE)
        event.data = b"post_msg"
        await callback_handler(event)
    elif data == "timer":
        user_states[chat_id] = {"step": "waiting_timer"}
        await safe_edit(event,
            f"🧑‍🍳 **مدة النشر**\n\nالحالية: {get_user_timer(chat_id)}\n\nأرسل المدة:\n**10s** أو **1m** أو **5m-10m**\n\nللإلغاء /cancel",
            home_keyboard(chat_id))
    elif data == "accounts":
        await safe_edit(event, "إدارة الحسابات 🙋‍♂️", accounts_keyboard(chat_id))
    elif data == "manage_accs":
        user_accs = load_db(DB_FILE).get(chat_id, [])
        if not user_accs:
            await safe_edit(event, "لا تملك حسابات.", no_accounts_keyboard(chat_id))
        else:
            text = "حساباتك المسجلة:\n\n"
            buttons = []
            for a in user_accs:
                u = a.get("username")
                text += f"- {u}\n"
                buttons.append([
                    make_btn(chat_id, "حذف 🧖‍♂️", f"del_{u}".encode(), "success"),
                    make_btn(chat_id, f"الافتراضي ({u}) 🤠", f"set_def_{u}".encode())
                ])
            buttons.append([make_btn(chat_id, "الرئيسية 🐥", b"go_home", "success")])
            await safe_edit(event, text, buttons)
    elif data.startswith("del_") and not data.startswith("del_super_") and not data.startswith("del_msg_") and not data.startswith("del_rep_"):
        target = data.replace("del_", "")
        db = load_db(DB_FILE)
        user_accs = db.get(chat_id, [])
        to_remove_paths = []
        for a in [acc for acc in user_accs if acc.get("username") == target]:
            sf = a.get("session_file")
            if sf:
                sf_path = _session_path(sf)
                to_remove_paths.append(sf_path)
                try: os.remove(f"{sf_path}.session")
                except Exception: pass
                try: os.remove(f"{sf_path}.session-journal")
                except Exception: pass
        new_accs = [a for a in user_accs if a.get("username") != target]
        db[chat_id] = new_accs
        save_db(db, DB_FILE)
        if chat_id in active_user_clients:
            for sf_path in to_remove_paths:
                if sf_path in active_user_clients[chat_id]:
                    try: await active_user_clients[chat_id][sf_path].disconnect()
                    except Exception: pass
                    active_user_clients[chat_id].pop(sf_path, None)
        if not new_accs:
            await safe_edit(event, "لا تملك حسابات.", no_accounts_keyboard(chat_id))
        else:
            event.data = b"manage_accs"
            await callback_handler(event)
    elif data == "add_acc":
        user_states[chat_id] = {"step": "waiting_phone"}
        await safe_edit(event, "إضافة حساب جديد 🐥\n\nأرسل رقم الهاتف مع رمز الدولة (+964)\n\nللإلغاء /cancel")
    elif data == "add_super":
        if not load_db(DB_FILE).get(chat_id, []):
            return await safe_edit(event, "⚠️ أضف حساباً أولاً.", no_accounts_keyboard(chat_id))
        await safe_edit(event, "جاري جلب السوبرات في الخلفية.. 🛡️✨ (البوت لن يتجمد)")
        async def do_fetch():
            fetched = await fetch_and_cache_groups(chat_id)
            try:
                if not fetched:
                    await event.respond("لم يتم العثور على مجموعات.", buttons=home_keyboard(chat_id))
                else:
                    await event.respond("😷 اختر المجموعة (اضغط على اسم الكروب لفتحه):", buttons=build_groups_page(chat_id, 0))
            except Exception:
                pass
        asyncio.create_task(do_fetch())
    elif data.startswith("page_"):
        pg = int(data.replace("page_", ""))
        await safe_edit(event, "😷 اختر المجموعة (اضغط على اسم الكروب لفتحه):", build_groups_page(chat_id, pg))
    elif data.startswith("save_sup_"):
        parts = data.replace("save_sup_", "").rsplit("_", 1)
        idx = int(parts[0])
        pg = int(parts[1]) if len(parts) > 1 else 0
        groups = cached_groups.get(chat_id, [])
        ti = (pg * 10) + idx
        if ti < len(groups):
            sg = groups[ti]
            sdb = load_db(SUPERS_FILE)
            sdb.setdefault(chat_id, [])
            added = {s.get("identifier") if isinstance(s, dict) else str(s) for s in sdb[chat_id]}
            if sg["identifier"] not in added:
                sdb[chat_id].append({
                    "title": sg["title"],
                    "identifier": sg["identifier"],
                    "is_private": sg.get("is_private", False),
                    "link": sg.get("link")
                })
                save_db(sdb, SUPERS_FILE)
        await safe_edit(event, "😷 اختر المجموعة (اضغط على اسم الكروب لفتحه):", build_groups_page(chat_id, pg))
    elif data.startswith("remove_sup_"):
        parts = data.replace("remove_sup_", "").rsplit("_", 1)
        idx = int(parts[0])
        pg = int(parts[1]) if len(parts) > 1 else 0
        groups = cached_groups.get(chat_id, [])
        ti = (pg * 10) + idx
        if ti < len(groups):
            sg = groups[ti]
            sdb = load_db(SUPERS_FILE)
            sdb[chat_id] = [s for s in sdb.get(chat_id, []) if (s.get("identifier") if isinstance(s, dict) else str(s)) != sg["identifier"]]
            save_db(sdb, SUPERS_FILE)
        await safe_edit(event, "😷 اختر المجموعة (اضغط على اسم الكروب لفتحه):", build_groups_page(chat_id, pg))
    elif data == "manual_add_super":
        user_states[chat_id] = {"step": "waiting_super"}
        await safe_edit(event, "🤖 أرسل روابط السوبر (سطر لكل رابط)\nللإلغاء /cancel")
    elif data == "current_super":
        us = load_db(SUPERS_FILE).get(chat_id, [])
        if not us:
            await safe_edit(event, "لا سوبرات.", home_keyboard(chat_id))
        else:
            text = f"السوبرات ({len(us)}):\n(اضغط على اسم الكروب لفتحه)"
            buttons = []
            for item in us:
                if isinstance(item, dict):
                    title = item.get("title", "كروب")
                    ident = str(item.get("identifier", ""))
                    is_priv = item.get("is_private", ident.startswith("-"))
                    saved_link = item.get("link")
                else:
                    ident = str(item)
                    title = ident
                    is_priv = ident.startswith("-")
                    saved_link = None
                link = _build_group_link(ident, is_priv, saved_link)
                if link:
                    icon = "🔒" if is_priv else "🐥"
                    gb = make_url_btn(chat_id, f"{title} {icon}", link, "primary")
                else:
                    gb = make_btn(chat_id, f"{title} 🔒", b"private_info", "primary")
                buttons.append([gb, make_btn(chat_id, "حذف 🧙‍♂️", f"del_super_{ident}".encode(), "primary")])
            buttons.append([make_btn(chat_id, "العودة 🐥", b"go_home", "danger")])
            await safe_edit(event, text, buttons)
    elif data.startswith("del_super_"):
        target = data.replace("del_super_", "")
        sdb = load_db(SUPERS_FILE)
        sdb[chat_id] = [x for x in sdb.get(chat_id, []) if str(x.get("identifier") if isinstance(x, dict) else x) != target]
        save_db(sdb, SUPERS_FILE)
        event.data = b"current_super"
        await callback_handler(event)
    elif data == "go_home":
        await reset_user_session(chat_id)
        sender = await event.get_sender()
        first_name = sender.first_name or "غير معروف"
        await safe_edit(event, f"أهلاً [{first_name}](tg://user?id={chat_id}) 🧑‍🍳\n\nهذا بوت النشر التلقائي", main_keyboard(chat_id))

@bot.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
async def message_handler(event):
    if event.raw_text and event.raw_text.startswith('/'):
        return
    chat_id = str(event.chat_id)
    CURRENT_UI_USER_ID.set(chat_id)
    sd = user_states.get(chat_id, {})
    state = sd.get("step")

    if chat_id == str(SUDO_ID) and state == "admin_add_channel":
        raw = event.raw_text.strip() if event.raw_text else ""
        if not raw.startswith("@") or len(raw) < 2:
            return await event.respond("❌ أرسل @channel")
        try:
            ch = await bot.get_entity(raw)
            if not getattr(ch, "username", None):
                return await event.respond("❌ القناة لا تملك معرفاً عاماً.")
            s = get_admin_settings()
            chs = s.setdefault("__force_sub_channels__", [])
            if any(str(c.get("id")) == str(ch.id) for c in chs):
                user_states.pop(chat_id, None)
                return await event.respond("⚠️ مضافة مسبقاً.", buttons=admin_panel_keyboard(chat_id))
            chs.append({
                "id": ch.id,
                "username": f"@{ch.username}",
                "title": ch.title or ch.username,
                "link": f"https://t.me/{ch.username}"
            })
            save_db(s, SETTINGS_FILE)
            user_states.pop(chat_id, None)
            await event.respond("✅ تمت الإضافة.", buttons=admin_panel_keyboard(chat_id))
        except Exception as e:
            await event.respond(f"❌ تعذر الإضافة: {e}")
        return

    if chat_id == str(SUDO_ID) and state == "admin_set_image":
        if not event.photo:
            return await event.respond("🖼️ أرسل صورة فقط.")
        try:
            photo_path = await event.download_media(file=_full_path(f"start_photo_{SUDO_ID}.jpg"))
        except Exception as e:
            return await event.respond(f"❌ فشل تحميل الصورة: {e}")
        if not photo_path:
            return await event.respond("❌ فشل تحميل الصورة.")
        s = get_admin_settings()
        s["__start_photo__"] = photo_path
        save_db(s, SETTINGS_FILE)
        user_states.pop(chat_id, None)
        await event.respond("✅ تم تعيين صورة البداية.", buttons=admin_panel_keyboard(chat_id))
        return

    if not state or not event.raw_text:
        return

    if state == "waiting_reply_word":
        word = event.raw_text.strip().lower()
        user_states[chat_id] = {"step": "waiting_reply_text", "word": word}
        await event.respond(f"أرسل الرد للكلمة ({word}) 🐥")
    elif state == "waiting_reply_text":
        rep = event.raw_text.strip()
        word = sd.get("word")
        rdb = load_db(REPLIES_FILE)
        rdb.setdefault(chat_id, {}).setdefault("word_replies", {})
        rdb[chat_id]["word_replies"][word] = rep
        save_db(rdb, REPLIES_FILE)
        kb, _ = replies_main_keyboard(chat_id)
        await event.respond(f"✅ تمت الإضافة للكلمة ({word})", buttons=kb)
        user_states.pop(chat_id, None)
    elif state == "waiting_welcome_msg":
        rdb = load_db(REPLIES_FILE)
        rdb.setdefault(chat_id, {})["welcome"] = event.raw_text.strip()
        save_db(rdb, REPLIES_FILE)
        kb, _ = replies_main_keyboard(chat_id)
        await event.respond("✅ تم تعيين الترحيب.", buttons=kb)
        user_states.pop(chat_id, None)
    elif state == "waiting_ignore_user":
        u = event.raw_text.strip().replace("@", "").lower()
        rdb = load_db(REPLIES_FILE)
        rdb.setdefault(chat_id, {}).setdefault("ignored", [])
        if u not in rdb[chat_id]["ignored"]:
            rdb[chat_id]["ignored"].append(u)
            save_db(rdb, REPLIES_FILE)
        kb, _ = replies_main_keyboard(chat_id)
        await event.respond(f"✅ تم تجاهل ({u})", buttons=kb)
        user_states.pop(chat_id, None)
    elif state == "waiting_post_msg":
        mdb = load_db(MESSAGES_FILE)
        mdb.setdefault(chat_id, []).append({"text": event.raw_text.strip(), "active": True})
        save_db(mdb, MESSAGES_FILE)
        n = len(mdb[chat_id])
        await event.respond(f"تمت الإضافة #{n}", buttons=[[make_btn(chat_id, "العودة 🐥", b"back_to_post_msg", "primary")]])
        user_states.pop(chat_id, None)
    elif state == "waiting_edit_msg":
        idx = sd.get("edit_idx")
        mdb = load_db(MESSAGES_FILE)
        msgs = mdb.get(chat_id, [])
        if 0 <= idx < len(msgs):
            if isinstance(msgs[idx], str):
                msgs[idx] = {"text": event.raw_text.strip(), "active": True}
            else:
                msgs[idx]["text"] = event.raw_text.strip()
            save_db(mdb, MESSAGES_FILE)
            await event.respond(f"تم تعديل #{idx + 1}", buttons=[[make_btn(chat_id, "العودة 🐥", b"back_to_post_msg", "primary")]])
        user_states.pop(chat_id, None)
    elif state == "waiting_timer":
        secs = parse_timer_seconds(event.raw_text.strip())
        sdb = load_db(SETTINGS_FILE)
        sdb.setdefault(chat_id, {})["timer"] = f"{secs} ثوان"
        save_db(sdb, SETTINGS_FILE)
        await event.respond(f"✅ المدة {secs} ثانية", buttons=home_keyboard(chat_id))
        user_states.pop(chat_id, None)
    elif state == "waiting_super":
        lines = [l.strip() for l in event.raw_text.strip().splitlines() if l.strip()]
        sdb = load_db(SUPERS_FILE)
        sdb.setdefault(chat_id, [])
        added_set = {s.get("identifier") if isinstance(s, dict) else str(s) for s in sdb[chat_id]}
        cnt = 0
        for item in lines:
            target = item
            is_priv = False
            link = None
            if "t.me/" in target:
                c = target.split("t.me/")[-1].replace("/", "")
                if c.startswith("+") or c.startswith("joinchat"):
                    is_priv = True
                    target = c
                    link = item if item.startswith("http") else f"https://t.me/{c}"
                else:
                    target = f"@{c}"
                    link = f"https://t.me/{c}"
            elif target.startswith("@"):
                link = f"https://t.me/{target[1:]}"
            elif target.startswith("-100"):
                is_priv = True
                link = f"https://t.me/c/{target[4:]}/1"
            elif target.startswith("-"):
                is_priv = True
                link = f"tg://openmessage?chat_id={target}"
            elif not target.startswith("@"):
                target = f"@{target}"
                link = f"https://t.me/{target[1:]}"
            if target not in added_set:
                sdb[chat_id].append({
                    "title": target,
                    "identifier": target,
                    "is_private": is_priv,
                    "link": link
                })
                added_set.add(target)
                cnt += 1
        save_db(sdb, SUPERS_FILE)
        await event.respond(f"✅ أضيف {cnt} سوبر", buttons=home_keyboard(chat_id))
        user_states.pop(chat_id, None)
    elif state == "waiting_phone":
        phone = event.raw_text.strip().replace(" ", "")
        old = user_clients.get(chat_id)
        if old and old.get("client"):
            try: await old["client"].disconnect()
            except Exception: pass
            try: old["client"].session.close()
            except Exception: pass
        await event.respond("جاري إرسال كود التحقق... 🧑‍🍳")
        session_file = _get_session_file(chat_id, phone)
        session_path = _session_path(session_file)
        uc = TelegramClient(
            session_path, API_ID, API_HASH,
            device_model=DEVICE_MODEL, system_version=SYSTEM_VERSION,
            app_version=APP_VERSION, lang_code="ar", system_lang_code="ar-SA",
            connection=ConnectionTcpObfuscated
        )
        try:
            await uc.connect()
            if await uc.is_user_authorized():
                user_clients[chat_id] = {"client": uc, "phone": phone, "session_file": session_file}
                return await finalize_login(chat_id, uc, event)
            sent = await uc.send_code_request(phone)
            user_clients[chat_id] = {"client": uc, "phone": phone, "phone_code_hash": sent.phone_code_hash, "session_file": session_file}
            user_states[chat_id] = {"step": "waiting_code"}
            code_msg = "تم إرسال كود التحقق. يرجى إدخاله الآن\nبهذا الشكل ( 5 4 3 2 1 ) فقط"
            resend_btn = [[Button.inline("لم يصلني الكود 🚁", data=b"resend_code")]]
            await event.respond(code_msg, buttons=resend_btn)
        except ApiIdInvalidError:
            await event.respond("❌ الـ API_ID الخاص بالبوت غير صالح! يرجى مراجعة المطور.")
            user_states.pop(chat_id, None)
        except Exception as e:
            try: await uc.disconnect()
            except Exception: pass
            err = str(e)
            if "UPDATE_APP_TO_LOGIN" in err or "406" in err:
                await event.respond("⚠️ هذا الحساب محظور من تليجرام لاستخدام API غير رسمي.")
            elif "PHONE_NUMBER_BANNED" in err:
                await event.respond("❌ هذا الرقم محظور من تليجرام.")
            else:
                await event.respond(f"خطأ: {e}")
            user_states.pop(chat_id, None)
    elif state == "waiting_code":
        code = re.sub(r'\D', '', event.raw_text)
        if not code:
            return await event.respond("❌ يرجى إرسال الأرقام فقط.")
        info = user_clients.get(chat_id, {})
        uc = info.get("client")
        phone = info.get("phone")
        pch = info.get("phone_code_hash")
        if not uc:
            await event.respond("خطأ في الجلسة. ابدأ من جديد.")
            return await reset_user_session(chat_id)
        try:
            await uc.sign_in(phone=phone, code=code, phone_code_hash=pch)
            await finalize_login(chat_id, uc, event)
        except SessionPasswordNeededError:
            user_states[chat_id] = {"step": "waiting_password"}
            await event.respond("🔐 الحساب محمي بكلمة مرور. أرسلها:")
        except (PhoneCodeInvalidError, PhoneCodeExpiredError):
            await event.respond("❌ الكود خاطئ أو منتهي.\n\n🔴 يرجى إرسال `/cancel` ثم إعادة المحاولة.")
            await reset_user_session(chat_id)
        except Exception as e:
            await event.respond(f"خطأ: {e}")
            await reset_user_session(chat_id)
    elif state == "waiting_password":
        pw = event.raw_text.strip()
        info = user_clients.get(chat_id, {})
        uc = info.get("client")
        if not uc:
            await event.respond("خطأ في الجلسة. ابدأ من جديد.")
            return await reset_user_session(chat_id)
        try:
            await uc.sign_in(password=pw)
            await finalize_login(chat_id, uc, event)
        except Exception as e:
            await event.respond(f"كلمة المرور غير صحيحة: {e}")

@bot.on(events.NewMessage(incoming=True, func=lambda e: e.is_group))
async def group_storage_handler(event):
    CURRENT_UI_USER_ID.set(str(event.sender_id) if event.sender_id else str(event.chat_id))
    try:
        me = await bot.get_me()
        if event.sender_id == me.id:
            return
        storage_chat = load_db(STORAGE_FILE).get(str(SUDO_ID))
        if not storage_chat:
            return
        if int(event.chat_id) == int(storage_chat):
            return
        bot_username = (me.username or "").lower()
        is_target = False
        if event.is_reply:
            reply = await event.get_reply_message()
            if reply and reply.sender_id == me.id:
                is_target = True
        if bot_username and ("@" + bot_username) in (event.raw_text or "").lower():
            is_target = True
        if not is_target:
            return
        sender = await event.get_sender()
        sender_name = " ".join(filter(None, [getattr(sender, "first_name", ""), getattr(sender, "last_name", "")])) or "غير معروف"
        if getattr(sender, "username", None):
            sender_name = f"{sender_name} (@{sender.username})"
        chat = await event.get_chat()
        title = getattr(chat, "title", "غير معروف")
        msg_body = event.raw_text or "مرفق"
        log_text = (
            f"المجموعة : {title}\n"
            f"⌔┊المـرسـل : {sender_name}\n"
            f"⌔┊الرســالـه : {msg_body}\n"
            f"⌔┊رابـط الرسـاله : اضغط هنا\n"
            f"{event.chat_id}\n{event.id}"
        )
        chat_username = getattr(chat, "username", None)
        link = f"https://t.me/{chat_username}/{event.id}" if chat_username else None
        markup = [[Button.url("اضغط هنا", link)]] if link else None
        msg = await event.get_message()
        if msg.media:
            try:
                await bot.send_file(int(storage_chat), file=msg.media, caption=log_text, buttons=markup)
            except Exception:
                await bot.send_message(int(storage_chat), log_text, buttons=markup, link_preview=False)
        else:
            await bot.send_message(int(storage_chat), log_text, buttons=markup, link_preview=False)
    except Exception:
        pass

async def finalize_login(chat_id, tl_client, event):
    try:
        me = await tl_client.get_me()
        display_username = f"@{me.username}" if me.username else (me.first_name or f"id{me.id}")
        info = user_clients.get(chat_id, {})
        phone_num = info.get("phone", "")
        session_file = info.get("session_file") or _get_session_file(chat_id, phone_num)
        session_file = os.path.basename(session_file)
        session_path = _session_path(session_file)
        try:
            await tl_client.session.save()
        except Exception:
            pass
        db = load_db(DB_FILE)
        db.setdefault(chat_id, [])
        db[chat_id] = [
            a for a in db[chat_id]
            if a.get("username") != display_username and _session_path(a.get("session_file")) != session_path
        ]
        db[chat_id].append({
            "username": display_username,
            "session_file": session_file,
            "phone": phone_num or (me.phone or "")
        })
        save_db(db, DB_FILE)
        try: await tl_client.disconnect()
        except Exception: pass
        try: tl_client.session.close()
        except Exception: pass
        await asyncio.sleep(0.5)
        await start_user_client_listener(chat_id, session_path, display_username)
        if chat_id in active_user_clients and session_path in active_user_clients[chat_id]:
            await event.respond(f"✅ تم تسجيل حساب ({display_username}) بنجاح\n📁 الجلسة محفوظة بأمان ولن تختفي بعد إعادة التشغيل.", buttons=home_keyboard(chat_id))
        else:
            await event.respond(f"⚠️ تم حفظ الحساب ({display_username}) لكن بدء المراقبة فشل.\nأرسل /start للمحاولة مجدداً.", buttons=home_keyboard(chat_id))
    except Exception as e:
        await event.respond(f"حدث خطأ أثناء حفظ الحساب: {e}")
    finally:
        user_states.pop(chat_id, None)
        user_clients.pop(chat_id, None)

async def restore_all_saved_clients():
    try:
        db = load_db(DB_FILE, force=True)
        for cid, accs in db.items():
            if not isinstance(accs, list):
                continue
            for acc in accs:
                sf = acc.get("session_file")
                if sf:
                    asyncio.create_task(
                        start_user_client_listener(str(cid), _session_path(sf), acc.get("username"))
                    )
    except Exception as e:
        print(f"restore_all_saved_clients error: {e}")

async def resume_publishing_tasks():
    try:
        settings = load_db(SETTINGS_FILE, force=True)
        db = load_db(DB_FILE, force=True)
        supers = load_db(SUPERS_FILE, force=True)
        msgs = load_db(MESSAGES_FILE, force=True)
        for cid, conf in list(settings.items()):
            if not isinstance(conf, dict):
                continue
            if not conf.get("publishing"):
                continue
            if str(cid).startswith("__") or cid == COLORS_USERS_KEY:
                continue
            cid_str = str(cid)
            if not db.get(cid_str) or not supers.get(cid_str) or not msgs.get(cid_str):
                continue
            if cid_str not in publishing_tasks or publishing_tasks[cid_str].done():
                print(f"[{cid_str}] 🔁 استئناف النشر تلقائياً بعد إعادة التشغيل")
                publishing_tasks[cid_str] = asyncio.create_task(publishing_loop(cid_str))
    except Exception as e:
        print(f"resume_publishing_tasks error: {e}")

async def main():
    print("Starting Bot...")
    print(f"✅ API_ID = {API_ID}")
    print(f"✅ API_HASH = {API_HASH[:8]}...")
    print(f"✅ APP_VERSION = {APP_VERSION}")
    print(f"✅ BASE_DIR = {BASE_DIR}")
    await bot.start(bot_token=BOT_TOKEN)
    print("Bot is Running...")
    await restore_all_saved_clients()
    await asyncio.sleep(2)
    await resume_publishing_tasks()
    asyncio.create_task(publishing_watchdog())
    await bot.run_until_disconnected()

if __name__ == "__main__":
    asyncio.run(main())
