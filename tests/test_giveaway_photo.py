import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

from PIL import Image
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

os.environ.setdefault('SUPABASE_URL', 'https://unused.invalid')
os.environ.setdefault('SUPABASE_SERVICE_ROLE_KEY', 'unused')
os.environ.setdefault('BOT_TOKEN', '123:unused')
import giveaway_photo as media
import main
import publisher


def sample(fmt='PNG', size=(120, 80)):
    out = io.BytesIO()
    Image.new('RGB', size, 'navy').save(out, fmt)
    return out.getvalue()


class UploadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        bot = SimpleNamespace(id=24, get_chat=AsyncMock(return_value=SimpleNamespace(id=-100123, title='Test')),
                              get_chat_member=AsyncMock(return_value=SimpleNamespace(status='administrator')))
        self.bot = self.use(patch.object(main, 'bot', bot))
        self.use(patch.object(main.join_api, 'auth_strict', lambda r: {'id': 26} if r.headers.get('X-Test') else None))
        self.publish = self.use(patch.object(publisher, 'publish', new_callable=AsyncMock))
        app = web.Application()
        app.router.add_post('/create', main.handle_create_giveaway)
        app.router.add_post('/preview', main.handle_photo_preview)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def use(self, patched):
        self.addCleanup(patched.stop)
        return patched.start()

    async def send(self, image, *, auth=True, **extra):
        form = FormData()
        form.add_field('data', json.dumps(dict(channel='@example', prize='Приз', endType='manual', **extra)))
        form.add_field('photo', image, filename='test.png')
        response = await self.client.post('/create', data=form, headers={'X-Test': '1'} if auth else {})
        return await response.json()

    async def test_preview_and_publish(self):
        response = await self.client.post('/preview', data=sample(), headers={'X-Test': '1'})
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        result = await self.send(await response.read())
        self.assertEqual(result['status'], 'ok')
        self.assertTrue(self.publish.await_args.args[1]['photo'].startswith(b'\xff\xd8'))

    async def test_errors_never_publish(self):
        for image, args in [(b'not an image', {}), (sample(), {'auth': False}), (sample(), {'postText': 'x' * 1100})]:
            self.assertEqual((await self.send(image, **args))['status'], 'error')
        self.publish.assert_not_called()

    async def test_scheduled_photo_and_existing_row(self):
        key = 'f' * 32 + '.jpg'
        self.use(patch.object(media, 'put_scheduled', return_value=key))
        insert = self.use(patch.object(main.db, 'add_scheduled', return_value=1))
        result = await self.send(sample(), publishMode='at', publishTime='10:00', postText='Текст')
        self.assertTrue(result['scheduled'])
        row = dict(insert.call_args.args[0], id=1)
        self.assertEqual(media.unpack_text(row['post_text']), ('Текст', key))
        self.publish.assert_not_called()
        updates = self.use(patch.object(main.db, 'update_scheduled', return_value=True))
        get = self.use(patch.object(media, 'get_scheduled', return_value=sample('JPEG')))
        delete = self.use(patch.object(media, 'delete_scheduled'))
        self.bot.send_message = AsyncMock()
        self.publish.return_value = 42
        await publisher._run_scheduled(self.bot, row)
        get.assert_called_once_with(26, key)
        delete.assert_called_once_with(26, key)
        self.assertEqual(updates.call_args.args, (1, {'status': 'published', 'giveaway_id': 42}, 'publishing'))
        self.assertEqual(self.publish.await_args.args[1]['post_text'], 'Текст')
        self.assertIsNotNone(self.publish.await_args.args[1]['photo'])
        await publisher._run_scheduled(self.bot, dict(row, id=2, post_text='Старый пост'))
        self.assertIsNone(self.publish.await_args.args[1]['photo'])


class OutputTests(unittest.IsolatedAsyncioTestCase):
    async def test_publisher_photo_button_and_text_only_post(self):
        bot = SimpleNamespace(send_photo=AsyncMock(), send_message=AsyncMock(),
                              get_me=AsyncMock(return_value=SimpleNamespace(username='example_bot')),
                              edit_message_reply_markup=AsyncMock())
        data = dict(chat_id=1, channel_title='Канал', prize='<Приз>', g_type='random', winners=1,
                    end_type='manual', end_time=None, target_part=None, req_channels=['@example'], post_text='Текст', creator_id=26)
        with patch.object(publisher.db, 'create_giveaway', return_value=7):
            self.assertEqual(await publisher.publish(bot, dict(data, photo=sample('JPEG'))), 7)
            self.assertIn('&lt;Приз&gt;', bot.send_photo.await_args.kwargs['caption'])
            self.assertIn('join_7', bot.edit_message_reply_markup.await_args.kwargs['reply_markup'].inline_keyboard[0][0].url)
            bot.send_message.assert_not_called()
            self.assertEqual(await publisher.publish(bot, data), 7)
        bot.send_photo.assert_awaited_once()
        bot.send_message.assert_awaited_once()

    def test_formats_and_panorama(self):
        for fmt in ('PNG', 'JPEG', 'WEBP', 'GIF', 'BMP', 'TIFF', 'HEIF', 'AVIF'):
            with self.subTest(fmt=fmt):
                result = media.as_jpeg(sample(fmt, (1024, 10)))
                with Image.open(io.BytesIO(result)) as image:
                    self.assertEqual(image.format, 'JPEG')
                    self.assertLessEqual(max(image.size) / min(image.size), 20)
                    self.assertIsNone(image.info.get('exif'))


if __name__ == '__main__':
    unittest.main()
