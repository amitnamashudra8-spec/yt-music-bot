import os
import re
import asyncio
from aiohttp import web
import yt_dlp
from pyrogram import Client, filters
from pyrogram.errors import SessionPasswordNeeded
from pytgcalls import PyTgCalls
from pytgcalls.types import MediaStream, AudioQuality

API_ID = int(os.environ.get("API_ID"))
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN")
STRING_SESSION = os.environ.get("STRING_SESSION", "").strip()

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

saved_song = {"url": None}
login_states = {}


def extract_audio_url(youtube_url: str):
    ydl_opts = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    if os.path.exists("cookies.txt"):
        ydl_opts["cookiefile"] = "cookies.txt"

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(youtube_url, download=False)
        return info["url"], info.get("title", "YouTube Song")


async def play_in_vc(chat_id: int, youtube_url: str):
    audio_url, title = await asyncio.to_thread(extract_audio_url, youtube_url)
    await call_py.play(
        chat_id,
        MediaStream(
            audio_url,
            audio_parameters=AudioQuality.HIGH,
            video_flags=MediaStream.Flags.IGNORE,
        ),
    )
    return title


@bot.on_message(filters.private & filters.command("start"))
async def start_cmd(client, message):
    if not STRING_SESSION:
        await message.reply(
            "Bot abhi Setup Mode me hai!\n\n"
            "STRING_SESSION banane ke liye apna extra Telegram number bhejein:\n"
            "`/gen +919876543210`"
        )
    else:
        await message.reply(
            "Namaste! Mujhe kisi bhi YouTube song ka link bhejein.\n"
            "Fir apne group me Live (Voice Chat) start karein, main automatically join hoke play kar dunga!"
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
            "OTP aane par har number ke beech **space** lagakar aise bhejein:\n"
            "`/code 1 2 3 4 5`\n\n"
            "(Space lagana zaroori hai warna Telegram code block kar deta hai)"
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
            "Ab isse Render ke Environment Variables me `STRING_SESSION` naam se save kar dein!"
        )
    except SessionPasswordNeeded:
        state["need_pass"] = True
        await message.reply(
            "Aapke account par 2-Step Verification password laga hai.\n"
            "Apna password aise bhejein:\n`/pass aapka_password`"
        )
    except Exception as e:
        await message.reply(f"Error: {e}\nDobara try karne ke liye `/gen +91...` bhejein.")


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
            "Ye raha aapka STRING_SESSION (tap karke copy karein):\n\n"
            f"`{session}`\n\n"
            "Ab isse Render ke Environment Variables me `STRING_SESSION` naam se save kar dein!"
        )
    except Exception as e:
        await message.reply(f"Galat password ya error: {e}")


@bot.on_message(filters.private & filters.document)
async def save_cookies_doc(client, message):
    if message.document and message.document.file_name and message.document.file_name.endswith(".txt"):
        await message.download(file_name=os.path.abspath("cookies.txt"))
        await message.reply("cookies.txt save ho gaya hai! Ab YouTube link bhej kar test karein.")


@bot.on_message(filters.private & filters.text & ~filters.command(["start", "gen", "code", "pass"]))
async def save_youtube_link(client, message):
    if not STRING_SESSION:
        await message.reply("Pehle `/gen +91...` se STRING_SESSION bana kar Render me save karein!")
        return

    match = re.search(r"(https?://(?:www\.)?(?:youtube\.com|youtu\.be)/\S+)", message.text)
    if match:
        saved_song["url"] = match.group(1)
        await message.reply(
            "Song link save ho gaya hai!\n"
            "Ab apne group me Live (Voice Chat) start kijiye, bot automatically join hoke play kar dega."
        )
    else:
        await message.reply("Kripya sahi YouTube song ka link bhejein.")


@bot.on_message(filters.group & filters.video_chat_started)
async def auto_join_and_play(client, message):
    if not call_py:
        return
    if not saved_song["url"]:
        await message.reply(
            "Live start ho gaya hai, lekin abhi koi song link save nahi hai. Pehle bot ko DM me link bhejein!"
        )
        return

    await asyncio.sleep(2)
    try:
        title = await play_in_vc(message.chat.id, saved_song["url"])
        await message.reply(f"Live join kar liya! Playing: {title}")
    except Exception as e:
        await message.reply(f"Play karne me error aaya: {e}")


@bot.on_message(filters.group & filters.command("play"))
async def manual_play(client, message):
    if not call_py:
        await message.reply("Assistant abhi setup nahi hua hai!")
        return
    if len(message.command) < 2:
        await message.reply("Use karein: `/play <youtube_link>`")
        return
    url = message.command[1]
    saved_song["url"] = url
    msg = await message.reply("Song load ho raha hai...")
    try:
        title = await play_in_vc(message.chat.id, url)
        await msg.edit(f"Playing: {title}")
    except Exception as e:
        await msg.edit(f"Error: {e}")


@bot.on_message(filters.group & filters.command("stop"))
async def stop_vc(client, message):
    if not call_py:
        return
    try:
        await call_py.leave_call(message.chat.id)
        await message.reply("Song band karke Live se leave kar diya.")
    except Exception as e:
        await message.reply(f"Error: {e}")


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
