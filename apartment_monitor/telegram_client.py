"""Read the configured apartment bot via Telegram's user-account API."""
import asyncio
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
from io import BytesIO
import os
from pathlib import Path
import re
import time

from .telegram_import import BOT, BOTS, alert_identity


def require_source_fetch_enabled():
    if os.environ.get('TELEGRAM_SOURCE_FETCH_ENABLED', '').strip().lower() != 'true':
        raise RuntimeError('Telegram source fetching is disabled for @aptapt_finder2_bot and @Rent_tlv_bot. Set TELEGRAM_SOURCE_FETCH_ENABLED=true in .env to resume.')


def credentials():
    api_id = os.environ.get('TELEGRAM_API_ID', '').strip()
    api_hash = os.environ.get('TELEGRAM_API_HASH', '').strip()
    if not api_id.isdigit() or int(api_id) <= 0 or not re.fullmatch(r'[a-fA-F0-9]{32}', api_hash):
        raise ValueError('Set TELEGRAM_API_ID and TELEGRAM_API_HASH in the local .env (from my.telegram.org/apps)')
    return int(api_id), api_hash


@contextmanager
def session_lock(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    lock = directory / 'reader.lock'
    with lock.open('a+') as stream:
        lock.chmod(0o600)
        try: fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError('Another Telegram API import is already running') from None
        try: yield
        finally:
            # Telethon's session contains an account login; keep every SQLite sidecar private too.
            for path in directory.glob('reader.session*'): path.chmod(0o600)
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def resize_photo(blob):
    from PIL import Image, ImageOps, UnidentifiedImageError
    if not blob or len(blob) > 5_000_000: return None
    try:
        with Image.open(BytesIO(blob)) as image:
            if image.width * image.height > 20_000_000: return None
            image = ImageOps.exif_transpose(image).convert('RGB')
            image.thumbnail((1000, 1000))
            output = BytesIO(); image.save(output, 'JPEG', quality=80)
    except (UnidentifiedImageError, OSError, ValueError): return None
    result = 'data:image/jpeg;base64,' + base64.b64encode(output.getvalue()).decode('ascii')
    from .telegram_import import photo_data
    return photo_data(result)


def message_urls(message):
    urls = []
    # Telethon slices entity offsets correctly even when emoji use UTF-16 surrogate pairs.
    for entity, text in message.get_entities_text():
        if getattr(entity, 'url', None): urls.append(entity.url)
        elif entity.__class__.__name__ == 'MessageEntityUrl': urls.append(text)
    urls.extend(re.findall(r'https://[^\s<>]+', message.raw_text or ''))
    for row in message.buttons or []:
        for button in row:
            if getattr(button, 'url', None): urls.append(button.url)
    return list(dict.fromkeys(urls))


async def read_history(client, *, bot=BOT, max_messages=50, days=7, now=None):
    if not 1 <= max_messages <= 200 or days < 1: raise ValueError('Use 1–200 messages and a positive day window')
    if bot not in BOTS: raise ValueError('Unknown Telegram source')
    entity = await client.get_entity(bot)
    if str(entity.id) != BOTS[bot] or not entity.bot:
        raise RuntimeError('Telegram bot identity differs from the configured source; import stopped')
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    records = []
    async for message in client.iter_messages(entity, limit=max_messages):
        if not message.date: continue
        if message.date < cutoff: break
        if message.out or message.sender_id != entity.id or message.chat_id != entity.id: continue
        urls = message_urls(message)
        if not alert_identity(dict(bot=bot,peer=BOTS[bot],id=str(message.id),text=message.raw_text or '',urls=urls)): continue
        photo = None
        if message.photo:
            # Fetch a bounded photo variant, not unrelated files or videos.
            sizes = [size for size in message.photo.sizes if getattr(size, 'w', 0) and getattr(size, 'h', 0)
                     and max(size.w, size.h) <= 1280 and getattr(size, 'size', 0) <= 5_000_000]
            if sizes:
                thumb = max(sizes, key=lambda size: size.w * size.h)
                try:
                    photo = resize_photo(await client.download_media(message, file=bytes, thumb=thumb.type))
                except (OSError, asyncio.TimeoutError):
                    print(f'Photo unavailable for Telegram message {message.id}; keeping the text.', flush=True)
        records.append(dict(id=str(message.id), bot=bot, peer=BOTS[bot], timestamp=int(message.date.timestamp()),
                            text=message.raw_text or '', urls=urls, photo=photo))
    return records


async def authorize(client, directory, *, login=False, timeout=180):
    from telethon.errors import SessionPasswordNeededError
    if await client.is_user_authorized(): return
    if not login:
        raise RuntimeError('Telegram API needs a one-time login. Rerun with --login to display a QR code.')
    import qrcode
    qr = await client.qr_login()
    deadline = time.monotonic() + timeout
    path = Path(directory) / 'login-qr.png'
    panel = Path(directory) / 'login.html'
    panel.write_text("""<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Apartment Finder · Telegram API login</title><style>body{font:18px system-ui;background:#f2f6f5;color:#173b36;text-align:center;margin:40px auto;padding:24px;max-width:600px}img{display:block;width:min(100%,450px);margin:24px auto;background:white}p{line-height:1.6}</style>
<h1>Link the Telegram API reader</h1><p>Telegram on your phone → Settings → Devices → Link Desktop Device.</p>
<img id="qr" src="login-qr.png" alt="Telegram login QR code"><p id="status">Scan this QR code. It updates automatically while the login command is running.</p>
<script>const qr=document.getElementById('qr');qr.onerror=()=>{qr.style.visibility='hidden';document.getElementById('status').textContent='This code is no longer active. Check the command or return to Codex.'};qr.onload=()=>qr.style.visibility='visible';setInterval(()=>qr.src='login-qr.png?t='+Date.now(),3000);</script></html>""",encoding='utf-8')
    panel.chmod(0o600)
    opened = False
    waiter = None
    try:
        while time.monotonic() < deadline:
            # Register the approval handler BEFORE publishing the QR or opening a browser.
            waiter = asyncio.create_task(qr.wait(timeout=min(30, deadline - time.monotonic())))
            await asyncio.sleep(0)
            qrcode.make(qr.url).save(path); path.chmod(0o600)
            print(f'Telegram API login QR ready: {path}', flush=True)
            if not opened:
                import webbrowser
                await asyncio.to_thread(webbrowser.open, panel.resolve().as_uri()); opened = True
            try:
                await waiter
                print('Telegram API login complete.', flush=True)
                return
            except asyncio.TimeoutError:
                if time.monotonic() < deadline: await qr.recreate()
            except SessionPasswordNeededError:
                import getpass, sys
                if not sys.stdin.isatty():
                    raise RuntimeError('Telegram requires your two-step verification password. Run this command in Terminal with --login; enter the password there.') from None
                await client.sign_in(password=getpass.getpass('Telegram two-step verification password: '))
                print('Telegram API login complete.', flush=True)
                return
        raise RuntimeError('Telegram API QR login expired. Rerun with --login for a fresh code.')
    finally:
        if waiter and not waiter.done():
            waiter.cancel()
            try: await waiter
            except asyncio.CancelledError: pass
        path.unlink(missing_ok=True)


async def fetch_messages(directory, *, bots=None, max_messages=50, days=7, login=False):
    require_source_fetch_enabled()
    from telethon import TelegramClient
    from telethon.errors import FloodWaitError, RPCError
    bots = tuple(bots or BOTS)
    if not bots or any(bot not in BOTS for bot in bots): raise ValueError('Unknown Telegram source')
    bots = tuple(dict.fromkeys(bots))
    api_id, api_hash = credentials()
    directory = Path(directory)
    with session_lock(directory):
        client = TelegramClient(str(directory / 'reader'), api_id, api_hash,
                                device_model='Apartment Finder Reader', receive_updates=login,
                                request_retries=2, connection_retries=2, flood_sleep_threshold=0)
        try:
            await client.connect()
            await authorize(client, directory, login=login)
            await client.set_receive_updates(False)
            # No send_message, read acknowledgment, or chat-wide update subscription.
            records = []
            for bot in bots:
                messages = await read_history(client,bot=bot,max_messages=max_messages,days=days)
                print(f'Telegram @{bot}: {len(messages)} recent listing alert(s).',flush=True)
                records.extend(messages)
            return records
        except FloodWaitError as exc:
            raise RuntimeError(f'Telegram rate limit: wait {exc.seconds} seconds before retrying.') from None
        except RPCError as exc:
            raise RuntimeError(f'Telegram API request failed ({type(exc).__name__}). Check credentials, login, and chat access.') from None
        finally:
            await client.disconnect()
