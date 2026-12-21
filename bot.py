import os
import re
import html
import json
import asyncio
import urllib.request
import urllib.parse
from aiohttp import web
import yt_dlp
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.errors import SessionPasswordNeeded, UserAlreadyParticipant
from pytgcalls import PyTgCalls
from pytgcalls.types import MediaStream, AudioQuality

API_ID = int(os.environ.get("API_ID"))
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
STRING_SESSION = os.environ.get("STRING_SESSION", "").strip()

CACHE_DIR = "/tmp/music_cache"
os.makedirs(CACHE_DIR, exist_ok=True)

bot = Client(
    "MusicBot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
)

assistant = None
call_py = None

if STRING_SESSION:
    assistant = Client(
        "MusicAssistant",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=STRING_SESSION,
    )
    call_py = PyTgCalls(assistant)

song_queue = []
current_chat = {
    "id": None,
    "title": None,
    "playing": False,
    "current_title": None,
    "owner_id": None,
}
login_states = {}
play_lock = asyncio.Lock()


def control_buttons():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Play", callback_data="cb_play"),
            InlineKeyboardButton("Next / Change", callback_data="cb_skip"),
        ],
        [
            InlineKeyboardButton("Stop / Off", callback_data="cb_stop"),
            InlineKeyboardButton("Queue List", callback_data="cb_queue"),
        ],
        [
            InlineKeyboardButton("Clear Queue", callback_data="cb_clear"),
        ],
    ])


def clear_cache():
    for fname in os.listdir(CACHE_DIR):
        fpath = os.path.join(CACHE_DIR, fname)
        try:
            if os.path.isfile(fpath):
                os.remove(fpath)
        except Exception:
            pass


def normalize_youtube_url(youtube_url: str):
    v_match = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", youtube_url)
    if v_match:
        return f"https://www.youtube.com/watch?v={v_match.group(1)}"
    rd_match = re.search(r"list=RD(?:AMVM|MM|EM)?([A-Za-z0-9_-]{11})", youtube_url)
    if rd_match:
        return f"https://www.youtube.com/watch?v={rd_match.group(1)}"
    return youtube_url


def get_youtube_title(youtube_url: str, fallback_title: str = None):
    clean_url = normalize_youtube_url(youtube_url)

    try:
        api = "https://www.youtube.com/oembed?url=" + urllib.parse.quote(clean_url, safe="") + "&format=json"
        req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("title"):
                return data["title"]
    except Exception:
        pass

    try:
        req = urllib.request.Request(
            clean_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            page_html = resp.read().decode("utf-8", errors="ignore")
        m = re.search(r'<meta\s+name="title"\s+content="([^"]+)"', page_html)
        if not m:
            m = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', page_html)
        if not m:
            m = re.search(r"<title>(.*?)</title>", page_html, re.DOTALL)
        if m:
            t = html.unescape(m.group(1)).strip()
            t = re.sub(r"\s*-\s*YouTube$", "", t).strip()
            if t and t.lower() != "youtube":
                return t
    except Exception:
        pass

    if fallback_title and fallback_title.lower() != "youtube":
        return fallback_title
    return None


def clean_song_title(title: str):
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title)
    t = re.split(r"\||//", t)[0]
    for word in ["official video", "official audio", "full song", "full video", "lyrical", "lyrics", "4k", "hd", "video song"]:
        t = re.sub(rf"\b{word}\b", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip(" -–—")
    return t or title


def download_from_soundcloud(query: str):
    clear_cache()
    search_opts = {
        "quiet": True,
        "no_warnings": True,
    }
    chosen_url = None
    chosen_title = query

    with yt_dlp.YoutubeDL(search_opts) as ydl:
        res = ydl.extract_info(f"scsearch5:{query}", download=False)
        entries = res.get("entries") or []
        for entry in entries:
            if not entry:
                continue
            dur = entry.get("duration") or 0
            fmts = entry.get("formats") or []
            has_full = any("preview" not in (f.get("format_id") or "").lower() for f in fmts)
            if dur >= 45 and has_full:
                chosen_url = entry.get("webpage_url") or entry.get("url")
                chosen_title = entry.get("title") or query
                break
        if not chosen_url and entries and entries[0]:
            chosen_url = entries[0].get("webpage_url") or entries[0].get("url")
            chosen_title = entries[0].get("title") or query

    if not chosen_url:
        raise Exception(f"'{query}' ke liye song nahi mila.")

    dl_opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(CACHE_DIR, "song_%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    with yt_dlp.YoutubeDL(dl_opts) as ydl:
        info = ydl.extract_info(chosen_url, download=True)
        file_path = ydl.prepare_filename(info)
        return file_path, info.get("title", chosen_title)


def download_audio_item(item: dict):
    clear_cache()
    kind = item["kind"]
    val = item["value"]

    if kind == "search":
        return download_from_soundcloud(val)

    is_youtube = ("youtube.com" in val) or ("youtu.be" in val)
    target_url = normalize_youtube_url(val) if is_youtube else val

    ydl_opts = {
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "outtmpl": os.path.join(CACHE_DIR, "song_%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    if os.path.exists("cookies.txt"):
        ydl_opts["cookiefile"] = "cookies.txt"

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(target_url, download=True)
            file_path = ydl.prepare_filename(info)
            return file_path, info.get("title", "Song")
    except Exception:
        if not is_youtube:
            raise
        yt_title = get_youtube_title(val, fallback_title=item.get("fallback_title"))
        if not yt_title:
            raise Exception("YouTube se song ka naam nahi mil paya, kripya seedha gaane ka naam likh kar bhejein!")
        cleaned = clean_song_title(yt_title)
        try:
            return download_from_soundcloud(cleaned)
        except Exception:
            short_q = " ".join(cleaned.split()[:4])
            return download_from_soundcloud(short_q)


async def play_next(chat_id: int, notify_chat_id: int = None):
    async with play_lock:
        if not call_py:
            return
        if not song_queue:
            current_chat["playing"] = False
            current_chat["current_title"] = None
            try:
                await call_py.leave_call(chat_id)
            except Exception:
                pass
            target = notify_chat_id or current_chat.get("owner_id")
            if target:
                try:
                    await bot.send_message(
                        target,
                        "Queue ke saare songs khatam ho gaye! Naye songs bhejein.",
                        reply_markup=control_buttons(),
                    )
                except Exception:
                    pass
            return

        item = song_queue.pop(0)
        try:
            if item["kind"] == "tg_audio":
                clear_cache()
                dest = os.path.join(CACHE_DIR, "tg_song.mp3")
                file_path = await bot.download_media(item["value"], file_name=dest)
                title = item.get("title", "Telegram Audio")
            else:
                file_path, title = await asyncio.to_thread(download_audio_item, item)

            await call_py.play(
                chat_id,
                MediaStream(
                    file_path,
                    audio_parameters=AudioQuality.HIGH,
                    video_flags=MediaStream.Flags.IGNORE,
                ),
            )
            current_chat["id"] = chat_id
            current_chat["playing"] = True
            current_chat["current_title"] = title
            msg_text = (
                f"Now Playing: {title}\n"
                f"Queue me bache songs: {len(song_queue)}"
            )
            target = notify_chat_id or current_chat.get("owner_id")
            if target:
                try:
                    await bot.send_message(target, msg_text, reply_markup=control_buttons())
                except Exception:
                    pass
        except Exception as e:
            print(f"Play error: {e}", flush=True)
            err_str = str(e)
            if "GroupCall" in err_str or "NOT_FOUND" in err_str.upper() or "VOICE_CHAT" in err_str.upper():
                song_queue.insert(0, item)
                current_chat["playing"] = False
                msg_text = "Is group me abhi Live (Voice Chat) chalu nahi hai! Live start karke Play dabayein."
            else:
                current_chat["playing"] = False
                msg_text = f"Play karne me error aaya: {e}"
            target = notify_chat_id or current_chat.get("owner_id")
            if target:
                try:
                    await bot.send_message(target, msg_text, reply_markup=control_buttons())
                except Exception:
                    pass


async def resolve_and_join_chat(link_text: str):
    m = re.search(r"(https?://(?:t\.me|telegram\.me)/\S+)", link_text)
    if not m:
        return None, None, "Sahi Telegram group/live link nahi mila."
    raw_url = m.group(1)
    clean_url = raw_url.split("?")[0].rstrip("/")

    c_match = re.match(r"https?://(?:t\.me|telegram\.me)/c/(\d+)", clean_url)
    if c_match:
        chat_id = int(f"-100{c_match.group(1)}")
        chat = await assistant.get_chat(chat_id)
        return chat.id, chat.title, None

    if "/+" in clean_url or "/joinchat/" in clean_url:
        try:
            chat = await assistant.join_chat(clean_url)
            return chat.id, chat.title, None
        except UserAlreadyParticipant:
            chat = await assistant.get_chat(clean_url)
            return chat.id, chat.title, None
        except Exception as e:
            if "INVITE_REQUEST_SENT" in str(e):
                return None, None, "Group me join request bhej di hai, pehle admin se approve karwayein!"
            return None, None, f"Join error: {e}"

    u_match = re.match(r"https?://(?:t\.me|telegram\.me)/([A-Za-z0-9_]+)", clean_url)
    if u_match:
        username = u_match.group(1)
        try:
            chat = await assistant.join_chat(username)
            return chat.id, chat.title, None
        except UserAlreadyParticipant:
            chat = await assistant.get_chat(username)
            return chat.id, chat.title, None
        except Exception as e:
            return None, None, f"Join error: {e}"

    return None, None, "Link samajh nahi aaya."


if call_py:
    @call_py.on_update()
    async def on_vc_update(client, update):
        name = type(update).__name__
        if "Stream" in name and "Ended" in name:
            chat_id = getattr(update, "chat_id", None)
            if chat_id and chat_id == current_chat.get("id"):
                await play_next(chat_id, notify_chat_id=current_chat.get("owner_id"))


@bot.on_message(filters.private & filters.command("start"))
async def start_cmd(client, message):
    current_chat["owner_id"] = message.chat.id
    if not STRING_SESSION:
        await message.reply(
            "Bot abhi Setup Mode me hai!\n\n"
            "STRING_SESSION banane ke liye apna extra Telegram number bhejein:\n"
            "`/gen +919876543210`"
        )
    else:
        await message.reply(
            "Namaste! Music Bot Ready Hai (Bina Cookies ke chalega!).\n\n"
            "1. Koi bhi **YouTube link**, **Song ka naam**, ya **MP3 Audio** bhejein.\n"
            "2. Fir apne group ke **Live ka link** (`t.me/...`) bhejein — bot turant join hoke play kar dega!\n\n"
            "Niche buttons se music control karein:",
            reply_markup=control_buttons(),
        )


@bot.on_message(filters.private & filters.command("gen"))
async def gen_session_start(client, message):
    if len(message.command) < 2:
        await message.reply("Aise bhejein: `/gen +919876543210`")
        return
    phone = message.text.split(maxsplit=1)[1].strip()
    msg = await message.reply("OTP bheja ja raha hai...")
    try:
        temp = Client(f"gen_{message.from_user.id}", api_id=API_ID, api_hash=API_HASH, in_memory=True)
        await temp.connect()
        sent = await temp.send_code(phone)
        login_states[message.from_user.id] = {
            "client": temp,
            "phone": phone,
            "hash": sent.phone_code_hash,
            "need_pass": False,
        }
        await msg.edit(
            "OTP aapke Telegram app par bhej diya gaya hai!\n\n"
            "Har number ke beech **space** lagakar bhejein:\n"
            "`/code 1 2 3 4 5`"
        )
    except Exception as e:
        await msg.edit(f"Error: {e}")


@bot.on_message(filters.private & filters.command("code"))
async def gen_session_code(client, message):
    uid = message.from_user.id
    if uid not in login_states:
        await message.reply("Pehle `/gen +91...` bhejein.")
        return
    if len(message.command) < 2:
        await message.reply("Aise bhejein: `/code 1 2 3 4 5`")
        return

    otp = message.text.split(maxsplit=1)[1].replace(" ", "").replace("-", "").strip()
    state = login_states[uid]
    temp = state["client"]
    try:
        await temp.sign_in(state["phone"], state["hash"], otp)
        session = await temp.export_session_string()
        await temp.disconnect()
        del login_states[uid]
        await message.reply(
            "Ye raha aapka STRING_SESSION (tap karke copy karein):\n\n"
            f"`{session}`\n\n"
            "Ab isse Render me `STRING_SESSION` naam se save kar dein!"
        )
    except SessionPasswordNeeded:
        state["need_pass"] = True
        await message.reply("2-Step Password bhejein:\n`/pass aapka_password`")
    except Exception as e:
        await message.reply(f"Error: {e}\nDobara try ke liye `/gen +91...` bhejein.")


@bot.on_message(filters.private & filters.command("pass"))
async def gen_session_pass(client, message):
    uid = message.from_user.id
    if uid not in login_states or not login_states[uid]["need_pass"]:
        await message.reply("Abhi password ki zaroorat nahi hai.")
        return
    if len(message.command) < 2:
        await message.reply("Aise bhejein: `/pass aapka_password`")
        return

    password = message.text.split(maxsplit=1)[1].strip()
    state = login_states[uid]
    temp = state["client"]
    try:
        await temp.check_password(password)
        session = await temp.export_session_string()
        await temp.disconnect()
        del login_states[uid]
        await message.reply(
            "Ye raha aapka STRING_SESSION:\n\n"
            f"`{session}`\n\n"
            "Ab isse Render me `STRING_SESSION` naam se save kar dein!"
        )
    except Exception as e:
        await message.reply(f"Galat password ya error: {e}")


@bot.on_message(filters.private & filters.document)
async def save_cookies_doc(client, message):
    if message.document and message.document.file_name and message.document.file_name.endswith(".txt"):
        await message.download(file_name=os.path.abspath("cookies.txt"))
        await message.reply("cookies.txt save ho gaya hai!")


@bot.on_message(filters.private & (filters.audio | filters.voice))
async def queue_tg_audio(client, message):
    current_chat["owner_id"] = message.chat.id
    if not call_py:
        return
    media = getattr(message, "audio", None) or getattr(message, "voice", None)
    if not media:
        return
    title = getattr(media, "title", None) or getattr(media, "file_name", None) or "Telegram Audio"
    song_queue.append({"kind": "tg_audio", "value": media.file_id, "title": title})
    if current_chat.get("id") and not current_chat["playing"]:
        await message.reply(f"Audio add ho gaya ({title})! Play ho raha hai...")
        await play_next(current_chat["id"], notify_chat_id=message.chat.id)
    else:
        await message.reply(
            f"Audio queue me add ho gaya: **{title}** (Total: {len(song_queue)})",
            reply_markup=control_buttons(),
        )


@bot.on_message(filters.command(["join"]))
async def join_live_cmd(client, message):
    if not assistant:
        await message.reply("Assistant setup nahi hai!")
        return
    if message.chat.type.name == "PRIVATE":
        current_chat["owner_id"] = message.chat.id
    if len(message.command) < 2:
        await message.reply("Use karein: `/join <group_ya_live_link>`")
        return
    msg = await message.reply("Group/Live join kiya ja raha hai...")
    cid, title, err = await resolve_and_join_chat(message.text)
    if err:
        await msg.edit(err)
        return
    current_chat["id"] = cid
    current_chat["title"] = title
    await msg.edit(f"Group set ho gaya: **{title}**", reply_markup=control_buttons())
    if song_queue and not current_chat["playing"]:
        await play_next(cid, notify_chat_id=message.chat.id)


@bot.on_message(filters.command(["skip", "next"]))
async def skip_cmd(client, message):
    if not call_py or not current_chat.get("id"):
        await message.reply("Abhi koi Live active nahi hai!")
        return
    if not song_queue:
        await message.reply("Queue me koi agla song nahi hai! Pehle song link ya naam bhejein.")
        return
    await message.reply("Agla song lagaya ja raha hai...")
    await play_next(current_chat["id"], notify_chat_id=message.chat.id)


@bot.on_message(filters.command(["stop", "off"]))
async def stop_cmd(client, message):
    if not call_py:
        return
    cid = current_chat.get("id") or message.chat.id
    try:
        await call_py.leave_call(cid)
    except Exception:
        pass
    current_chat["playing"] = False
    current_chat["current_title"] = None
    await message.reply("Music band karke Live se leave kar diya.", reply_markup=control_buttons())


@bot.on_message(filters.command(["queue", "list"]))
async def queue_cmd(client, message):
    now = current_chat.get("current_title") or "Kuch nahi"
    text = f"Abhi chal raha hai: **{now}**\n\n**Queue ({len(song_queue)} songs):**\n"
    if not song_queue:
        text += "Queue khali hai."
    else:
        for i, item in enumerate(song_queue[:15], start=1):
            label = item.get("title") or item.get("value")
            text += f"{i}. {label}\n"
    await message.reply(text, reply_markup=control_buttons(), disable_web_page_preview=True)


@bot.on_message(filters.command(["clear"]))
async def clear_cmd(client, message):
    song_queue.clear()
    await message.reply("Queue ke saare songs clear kar diye gaye!", reply_markup=control_buttons())


@bot.on_message(filters.command(["play", "add"]))
async def play_or_add_cmd(client, message):
    if not call_py:
        await message.reply("Assistant abhi setup nahi hua hai!")
        return
    if message.chat.type.name == "PRIVATE":
        current_chat["owner_id"] = message.chat.id
    else:
        current_chat["id"] = message.chat.id

    if len(message.command) < 2:
        if current_chat.get("id") and song_queue:
            await message.reply("Play shuru kiya ja raha hai...")
            await play_next(current_chat["id"], notify_chat_id=message.chat.id)
        else:
            await message.reply("Pehle song ka naam ya link bhejein, ya `/play <song ka naam>` likhein!")
        return

    query = message.text.split(maxsplit=1)[1].strip()
    wp = getattr(message, "web_page", None)
    preview_title = getattr(wp, "title", None) if wp else None
    urls = re.findall(r"(https?://\S+)", query)
    if urls:
        for u in urls:
            song_queue.append({"kind": "url", "value": u, "title": preview_title or u, "fallback_title": preview_title})
        added = len(urls)
    else:
        song_queue.append({"kind": "search", "value": query, "title": query})
        added = 1

    if current_chat.get("id") and not current_chat["playing"]:
        await message.reply(f"{added} song add ho gaya! Play start kiya ja raha hai...")
        await play_next(current_chat["id"], notify_chat_id=message.chat.id)
    else:
        await message.reply(
            f"{added} song queue me add ho gaya! (Total queue: {len(song_queue)})",
            reply_markup=control_buttons(),
        )


@bot.on_message(filters.private & filters.text & ~filters.command(["start", "gen", "code", "pass", "join", "skip", "next", "stop", "off", "queue", "list", "clear", "play", "add"]))
async def private_links_handler(client, message):
    current_chat["owner_id"] = message.chat.id
    if not STRING_SESSION:
        await message.reply("Pehle `/gen +91...` se STRING_SESSION bana kar Render me save karein!")
        return

    text = message.text.strip()
    wp = getattr(message, "web_page", None)
    preview_title = getattr(wp, "title", None) if wp else None
    tg_match = re.search(r"(https?://(?:t\.me|telegram\.me)/\S+)", text)
    all_urls = re.findall(r"(https?://\S+)", text)
    music_urls = [u for u in all_urls if "t.me/" not in u and "telegram.me/" not in u]

    if music_urls:
        for u in music_urls:
            song_queue.append({"kind": "url", "value": u, "title": preview_title or u, "fallback_title": preview_title})
        if current_chat.get("id") and not current_chat["playing"]:
            await message.reply(f"{len(music_urls)} song add ho gaya! Play kiya ja raha hai...")
            await play_next(current_chat["id"], notify_chat_id=message.chat.id)
        else:
            await message.reply(
                f"{len(music_urls)} song queue me add ho gaya! (Total queue: {len(song_queue)})\n"
                "Ab Live link bhejein ya Play dabayein.",
                reply_markup=control_buttons(),
            )
        if not tg_match:
            return

    if tg_match:
        msg = await message.reply("Live/Group link check karke join kiya ja raha hai...")
        cid, title, err = await resolve_and_join_chat(text)
        if err:
            await msg.edit(err)
            return
        current_chat["id"] = cid
        current_chat["title"] = title
        await msg.edit(
            f"Group join/select ho gaya: **{title}**\n"
            f"Queue me songs: {len(song_queue)}",
            reply_markup=control_buttons(),
        )
        if song_queue and not current_chat["playing"]:
            await play_next(cid, notify_chat_id=message.chat.id)
        return

    if len(text) >= 2:
        song_queue.append({"kind": "search", "value": text, "title": text})
        if current_chat.get("id") and not current_chat["playing"]:
            await message.reply(f"Song add ho gaya ({text})! Play kiya ja raha hai...")
            await play_next(current_chat["id"], notify_chat_id=message.chat.id)
        else:
            await message.reply(
                f"Song queue me add ho gaya: **{text}** (Total: {len(song_queue)})",
                reply_markup=control_buttons(),
            )


@bot.on_message(filters.group & filters.video_chat_started)
async def auto_join_and_play(client, message):
    if not call_py:
        return
    current_chat["id"] = message.chat.id
    current_chat["title"] = message.chat.title
    if not song_queue:
        await message.reply("Live start ho gaya hai, lekin queue khali hai! Bot DM me songs bhejein.")
        return

    await asyncio.sleep(2)
    await play_next(message.chat.id, notify_chat_id=message.chat.id)


@bot.on_callback_query()
async def handle_buttons(client, query):
    data = query.data
    cid = current_chat.get("id")

    if data == "cb_play":
        if not cid:
            await query.answer("Pehle Group/Live link bhejein ya group me Live start karein!", show_alert=True)
            return
        if not song_queue:
            await query.answer("Queue khali hai! Pehle song link ya naam bhejein.", show_alert=True)
            return
        await query.answer("Play shuru ho raha hai...")
        await play_next(cid, notify_chat_id=query.message.chat.id)

    elif data == "cb_skip":
        if not cid or not song_queue:
            await query.answer("Queue me koi agla song nahi hai!", show_alert=True)
            return
        await query.answer("Song change ho raha hai...")
        await play_next(cid, notify_chat_id=query.message.chat.id)

    elif data == "cb_stop":
        if cid and call_py:
            try:
                await call_py.leave_call(cid)
            except Exception:
                pass
        current_chat["playing"] = False
        current_chat["current_title"] = None
        await query.answer("Music stop kar diya gaya!")
        await query.message.reply("Music band karke Live se leave kar diya.", reply_markup=control_buttons())

    elif data == "cb_queue":
        await query.answer()
        now = current_chat.get("current_title") or "Kuch nahi"
        text = f"Abhi chal raha hai: **{now}**\n\n**Queue ({len(song_queue)} songs):**\n"
        if not song_queue:
            text += "Queue khali hai."
        else:
            for i, item in enumerate(song_queue[:15], start=1):
                label = item.get("title") or item.get("value")
                text += f"{i}. {label}\n"
        await query.message.reply(text, reply_markup=control_buttons(), disable_web_page_preview=True)

    elif data == "cb_clear":
        song_queue.clear()
        await query.answer("Queue clear ho gaya!")
        await query.message.reply("Queue ke saare songs delete kar diye gaye.", reply_markup=control_buttons())


async def handle_web(request):
    return web.Response(text="Music Bot is Running!")


async def main():
    app = web.Application()
    app.router.add_get("/", handle_web)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    await bot.start()
    print("Main Bot start ho gaya!", flush=True)

    if assistant and call_py:
        await assistant.start()
        await call_py.start()
        print("Assistant aur Voice Chat engine bhi start ho gaya!", flush=True)

    await asyncio.Event().wait()


if __name__ == "__main__":
    loop = asyncio.get_event_loop()
    loop.run_until_complete(main())
