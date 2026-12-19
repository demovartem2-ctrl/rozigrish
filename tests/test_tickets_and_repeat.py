import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web

os.environ.setdefault('SUPABASE_URL', 'https://unused.invalid')
os.environ.setdefault('SUPABASE_SERVICE_ROLE_KEY', 'unused')
os.environ.setdefault('BOT_TOKEN', '123:unused')
import join_api
import main


class PersonalRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        join_api.setup(app, lambda: None, 26)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.use(patch.object(join_api, 'verify', side_effect=lambda h: {'id': int(h)} if h in ('9', '26') else None))

    def use(self, patched):
        self.addCleanup(patched.stop)
        return patched.start()

    async def test_repeat_owner_only_and_not_published(self):
        gw = {'id': 42, 'creator_id': 9, 'chat_id': -1000000036, 'prize': 'Сюрприз', 'status': 'finished',
              'target_participants': 50, 'end_type': 'both', 'winners_count': 3, 'winners': [], 'message_id': 4,
              'required_channels': ['@TEST_ch', '@test_ch', 'https://t.me/+Private', 'https://bad.example'],
              'end_time': '2035-09-11', 'post_text': 'Не копируется', 'photo': 'не копируется'}
        fetch = self.use(patch.object(join_api, '_giveaway', return_value=gw))
        publish = self.use(patch.object(main.publisher, 'publish', new_callable=AsyncMock))
        result = await self.client.get('/api/my/repeat?g=42', headers={'X-Init-Data': '9'})
        self.assertEqual(await result.json(), {'channel': '-1000000036', 'prize': 'Сюрприз', 'type': 'random',
                                               'target': 50, 'endType': 'both', 'winners': 3,
                                               'channels': ['@test_ch', 'https://t.me/+Private']})
        self.assertEqual(result.headers['Cache-Control'], 'no-store')
        self.assertEqual((await self.client.get('/api/my/repeat?g=42', headers={'X-Init-Data': '26'})).status, 404)
        self.assertEqual((await self.client.get('/api/my/repeat?g=42&u=9&s='+join_api.sign(9))).status, 401)
        self.assertEqual((await self.client.get('/api/my/repeat?g=9223372036854775808', headers={'X-Init-Data': '9'})).status, 400)
        self.assertEqual(fetch.call_count, 2)
        publish.assert_not_called()

    async def test_ticket_auth_and_cursor(self):
        service = self.use(patch.object(join_api, '_my_tickets', return_value={'items': [], 'next': None}))
        response = await self.client.get('/api/tickets?before=999&u=26', headers={'X-Init-Data': '9'})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        service.assert_called_once_with(9, 999)
        self.assertEqual((await self.client.get('/api/tickets?u=9&s='+join_api.sign(9))).status, 401)
        self.assertEqual((await self.client.get('/api/tickets?before=-5', headers={'X-Init-Data': '9'})).status, 400)

    async def test_ticket_button_only_in_private_chat(self):
        answer = AsyncMock()
        await main.cmd_tickets(SimpleNamespace(chat=SimpleNamespace(type='group'), answer=answer))
        self.assertEqual(answer.await_args.kwargs, {})
        await main.cmd_tickets(SimpleNamespace(chat=SimpleNamespace(type='private'), answer=answer))
        self.assertTrue(answer.await_args.kwargs['reply_markup'].inline_keyboard[0][0].web_app.url.endswith('/tickets'))


class TicketPresentation(unittest.TestCase):
    def test_from_own_rows_only_and_minimal_output(self):
        tables = {name: Mock() for name in ('participants', 'giveaways')}
        p, g = (tables[k].select.return_value for k in ('participants', 'giveaways'))
        p.eq.return_value.order.return_value.limit.return_value.lt.return_value.execute.return_value.data = [
            {'id': 10000000000000001 - i, 'giveaway_id': 42+i} for i in range(21)]
        original = dict(id=42, prize='Тест', channel_title='Канал', user_id=987, status='finished')
        g.in_.return_value.execute.return_value.data = [dict(original, winners=[{'user_id': 9, 'username': 'private'}]),
                                                         dict(original, id=43, winners=[{'user_id': 26}]),
                                                         dict(original, id=44, winners=None),
                                                         dict(original, id=45, status='active', entries_closed=True),
                                                         dict(original, id=46, status='active')]
        with patch.object(join_api.db.supabase, 'table', side_effect=tables.__getitem__):
            result = join_api._my_tickets(9, 10000000000000002)
        p.eq.assert_called_once_with('user_id', 9)
        self.assertEqual([x['status'] for x in result['items']], ['won', 'finished', 'pending', 'paused', 'active'])
        self.assertEqual(result['next'], str(10000000000000001 - 19))
        self.assertEqual(result['items'][0]['ticket'], '10000000000000001')
        self.assertNotIn('private', str(result))
        self.assertNotIn('user_id', str(result))
