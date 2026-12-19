"""Validate uploads, normalize still images, and keep scheduled media private."""
import asyncio
import io
import json
import logging
import re
import uuid
from functools import lru_cache

import httpx
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from storage3.exceptions import StorageApiError

import db

MAX_UPLOAD = 15 * 1024 * 1024
MAX_OUTPUT = 4 * 1024 * 1024
MAX_PIXELS = 36_000_000
BUCKET = 'rozigrish-scheduled-photos'
PREFIX = 'rozigrish:post:v1:'
FORMATS = ('JPEG', 'PNG', 'WEBP', 'GIF', 'BMP', 'TIFF', 'HEIF', 'AVIF')
BUSY = asyncio.Semaphore(1)
logger = logging.getLogger(__name__)
register_heif_opener(thumbnails=False, decode_threads=1)


class PhotoError(ValueError):
    pass


def as_jpeg(raw: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(raw), formats=FORMATS) as image:
            if image.width * image.height > MAX_PIXELS:
                raise PhotoError('Фото слишком большое: максимум 36 мегапикселей')
            if image.format == 'JPEG':
                image.draft('RGB', (1600, 1600))
            image.thumbnail((1600, 1600))
            picture = ImageOps.exif_transpose(image)
            if 'A' in picture.getbands() or 'transparency' in picture.info:
                rgba = picture.convert('RGBA')
                rgb = Image.new('RGB', rgba.size, 'white')
                rgb.paste(rgba, mask=rgba.getchannel('A'))
            else:
                rgb = picture.convert('RGB')
            # Pad panoramas and very narrow images without cropping. Telegram limits the ratio to 20:1.
            width, height = rgb.size
            w, h = max(1, width, (height + 18) // 19), max(1, height, (width + 18) // 19)
            # A fresh canvas discards EXIF, location and other metadata.
            clean = Image.new('RGB', (w, h), 'white')
            clean.paste(rgb, ((w - width) // 2, (h - height) // 2))
            with io.BytesIO() as output:
                clean.save(output, 'JPEG', quality=88, optimize=True)
                result = output.getvalue()
                if len(result) > MAX_OUTPUT:
                    raise PhotoError('Фото слишком большое после обработки')
                return result
    except PhotoError:
        raise
    except Image.DecompressionBombError as exc:
        raise PhotoError('Фото слишком большое: максимум 36 мегапикселей') from exc
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError, TypeError, RuntimeError) as exc:
        raise PhotoError('Не удалось открыть фото. Выберите исправный файл JPEG, PNG, WebP, HEIC или другой поддерживаемый формат') from exc


async def normalize(raw: bytes) -> bytes:
    if not raw:
        raise PhotoError('Файл фотографии пуст')
    if len(raw) > MAX_UPLOAD:
        raise PhotoError('Фото должно быть не больше 15 МБ')
    # Hold the permit until the worker finishes, even if the request disconnects.
    try:
        await asyncio.wait_for(BUSY.acquire(), timeout=3)
    except TimeoutError as exc:
        raise PhotoError('Сервер обрабатывает другое фото. Попробуйте ещё раз') from exc
    try:
        work = asyncio.create_task(asyncio.to_thread(as_jpeg, raw))
    except BaseException:
        BUSY.release()
        raise
    def release(task):
        BUSY.release()
        if not task.cancelled():
            task.exception()
    work.add_done_callback(release)
    return await asyncio.shield(work)


async def read_bounded(read_chunk, limit: int, error: str) -> bytes:
    buf = bytearray()
    while True:
        chunk = await read_chunk(65536)
        if not chunk:
            return bytes(buf)
        if len(buf) + len(chunk) > limit:
            raise PhotoError(error)
        buf.extend(chunk)


def pack_text(text, key=None):
    # Only photo posts (and text beginning with our marker) need an envelope.
    # This preserves compatibility with rows already scheduled in the live database.
    if key or text.startswith(PREFIX):
        return PREFIX + json.dumps({'text': text, 'photo': key}, ensure_ascii=False, separators=(',', ':'))
    return text


def unpack_text(stored):
    if isinstance(stored, str) and stored.startswith(PREFIX):
        try:
            payload = json.loads(stored[len(PREFIX):])
            text, key = payload['text'], payload['photo']
            if isinstance(text, str) and (key is None or is_key(key)):
                return text, key
        except (ValueError, KeyError, TypeError):
            pass
    return stored or 'Участвуйте!', None


def is_key(key):
    return isinstance(key, str) and bool(re.fullmatch(r'[a-f0-9]{32}\.jpg', key))


def _path(uid, key):
    if not is_key(key):
        raise PhotoError('Неверная ссылка на фото')
    return f'{int(uid)}/{key}'


@lru_cache(maxsize=1)
def private_bucket():
    storage = db.supabase.storage
    # The current storage3 get_bucket model rejects extra API response fields.
    url = f'{db.SUPABASE_URL.rstrip("/")}/storage/v1/bucket/{BUCKET}'
    headers = {'apikey': db.SUPABASE_KEY, 'Authorization': f'Bearer {db.SUPABASE_KEY}'}

    def get():
        return httpx.get(url, headers=headers, timeout=10)

    result = get()
    if result.status_code in (400, 404) and 'not found' in str(result.json().get('message', '')).lower():
        try:
            storage.create_bucket(BUCKET, options={'public': False, 'file_size_limit': MAX_OUTPUT,
                                                   'allowed_mime_types': ['image/jpeg']})
        except StorageApiError as exc:
            if str(exc.status) != '409' and exc.code not in ('Duplicate', 'BucketAlreadyExists'):
                raise
        result = get()
    result.raise_for_status()
    if result.json().get('public') is not False:
        raise PhotoError('Хранилище фото должно быть закрытым')
    return storage.from_(BUCKET)


def put_scheduled(uid, photo):
    key = uuid.uuid4().hex + '.jpg'
    private_bucket().upload(_path(uid, key), photo, {'content-type': 'image/jpeg', 'upsert': 'false'})
    return key


def get_scheduled(uid, key):
    image = private_bucket().download(_path(uid, key))
    if not image or len(image) > MAX_OUTPUT:
        raise PhotoError('Не удалось получить фото для публикации')
    return image


def delete_scheduled(uid, key):
    if key:
        try:
            private_bucket().remove([_path(uid, key)])
        except Exception as exc:
            logger.warning('Scheduled photo cleanup failed: %s', type(exc).__name__)
