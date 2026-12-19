import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('SUPABASE_URL', 'https://unused.invalid')
os.environ.setdefault('SUPABASE_SERVICE_ROLE_KEY', 'unused')
os.environ.setdefault('BOT_TOKEN', '123:unused')
import giveaway_copy as copy
import main
import publisher
import scheduler


def post(**kw):
    p = dict(g_type='random', winners=3, prize='<Подарок & сюрприз>', post_text='Ваш <текст>',
             end_type='both', end_time='2026-12-20T15:00:00+00:00', target_part=50,
             req_channels=['@example', 'https://t.me/+Private'])
    return dict(p, **kw)


class CopyTests(unittest.IsolatedAsyncioTestCase):
    def test_post_variants(self):
        text = copy.post(post())
        self.assertIn('20.12.2026 в 18:00 МСК или при 50 участниках', text)
        self.assertIn('&lt;Подарок &amp; сюрприз&gt;', text)
        self.assertIn('Ваш &lt;текст&gt;', text)
        self.assertIn('href="https://t.me/+Private">Закрытый канал 2', text)
        self.assertIn('• <a', text)
        self.assertNotIn('Условия участия',copy.post(post(req_channels=[])))
        text = copy.post(post(g_type='fast_click', post_text='Участвуйте!'), compact=True)
        self.assertNotIn('Победителей', text)
        self.assertNotIn('Участвуйте!', text)
        self.assertIn('первым нажмёт', text)
        self.assertNotIn('• <a', text)

    def test_scheduled_caption_legacy_fallback_at_limit(self):
        values = post(photo=b'photo', post_text='x')
        legacy = copy.legacy_photo_post(values)
        values['post_text'] = 'x' * (1025 - copy.text_length(legacy))
        self.assertEqual(copy.text_length(copy.legacy_photo_post(values)), 1024)
        self.assertGreater(copy.text_length(publisher.build_text(values)), 1024)
        self.assertEqual(copy.text_length(publisher.build_text(dict(values, scheduled=True))), 1024)

    def test_result_escapes_and_fits(self):
        winners = [{'username': '<' * 100, 'user_id': 1234567890}] * 50
        for private in (True, False):
            value = copy.results('<Приз>', winners, private=private)
            self.assertLessEqual(copy.text_length(value), 4096)
            self.assertIn('&lt;Приз&gt;', value)
            self.assertIn('&lt;&lt;', value)
            self.assertEqual('ID <code>' in value, private)
        self.assertIn('победителей нет', copy.results('Приз', []))

    async def test_result_paths_respect_atomic_claim(self):
        bot = SimpleNamespace(send_message=AsyncMock())
        gw = dict(id=1, status='active', giveaway_type='random', prize='Приз', chat_id=2, message_id=3)
        with patch.object(publisher.db, 'claim_finish', side_effect=(True, False)), \
             patch.object(publisher.db, 'get_random_winners', return_value=[]) as select:
            await scheduler.finish_giveaway(bot,gw)
            self.assertIsNone(await publisher.finish_now(bot,gw))
        select.assert_called_once()
        bot.send_message.assert_awaited_once()
        self.assertEqual(bot.send_message.await_args.kwargs['reply_to_message_id'], 3)

    async def test_private_join_card_status_and_button(self):
        answer = AsyncMock()
        message = SimpleNamespace(chat=SimpleNamespace(type='private'), from_user=SimpleNamespace(id=9), answer=answer)
        with patch.object(main.join_api,'_giveaway',return_value=dict(status='active',prize='Подарок <3',channel_title='Тест')), \
             patch.object(main.join_api,'_ticket',return_value=8):
            await main.cmd_start(message,SimpleNamespace(args='join_42'))
        self.assertIn('Подарок &lt;3',answer.await_args.args[0])
        button=answer.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.text,'🎟 Посмотреть билет')
        self.assertIn('/join?g=42',button.web_app.url)
        answer.reset_mock()
        message.chat.type='group'
        await main.cmd_start(message,SimpleNamespace(args='join_42'))
        self.assertNotIn('reply_markup',answer.await_args.kwargs)
