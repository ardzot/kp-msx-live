import os
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault('SQLITE_URL', ':memory:')
os.environ.setdefault('MSX_HOST', 'https://portal.test')

from models.Content import Content
from models.DeviceSettings import DeviceSettings


def serial(seasons):
    return Content({
        'id': 77, 'title': 'Сериал', 'type': 'serial',
        'seasons': [{'number': number, 'id': number,
                     'episodes': [{'number': episode, 'title': f'Серия {episode}',
                                   'watched': int(watched),
                                   'files': [{'quality_id': 1, 'url': {'hls4': f'https://video.test/{number}/{episode}.m3u8'}}]}
                                  for episode, watched in entries]}
                    for number, entries in seasons],
    })


def buttons(content):
    return [item for item in content.to_msx_content(device_settings=DeviceSettings({}))['pages'][0]['items']
            if item.get('type') == 'button']


def url_query(action):
    return parse_qs(urlsplit(action.split(':', 1)[1]).query)


class SerialSelectionTest(unittest.TestCase):
    def test_next_episode_and_separate_season_episode_selectors(self):
        content = serial([(2, [(2, True), (1, True)]), (1, [(2, True), (1, True)]),
                          (3, [(1, False), (2, False)])])
        result = buttons(content)
        self.assertIn('С3Э1', result[0]['label'])
        self.assertIn('3%2F1.m3u8', result[0]['action'])
        self.assertIn('season=3', result[0]['properties']['trigger:ready'])
        self.assertIn('episode=1', result[0]['properties']['trigger:ready'])
        self.assertEqual(url_query(result[1]['action'])['content_id'], ['77'])
        self.assertEqual(url_query(result[2]['action'])['season'], ['3'])
        self.assertIn('/msx/seasons', result[1]['action'])
        self.assertIn('/msx/episodes', result[2]['action'])

    def test_first_episode_before_anything_watched(self):
        result = buttons(serial([(1, [(1, False), (2, False)])]))
        self.assertIn('С1Э1', result[0]['label'])
        self.assertEqual(url_query(result[2]['action'])['season'], ['1'])

    def test_all_watched_still_offers_last_episode_and_both_selectors(self):
        result = buttons(serial([(1, [(1, True)]), (2, [(1, True)])]))
        self.assertIn('С2Э1', result[0]['label'])
        self.assertIn('/msx/seasons', result[1]['action'])
        self.assertIn('/msx/episodes', result[2]['action'])
    def test_episode_completion_requests_next_episode_across_seasons(self):
        content = serial([(1, [(1, True), (2, False)]), (2, [(1, False)])])
        episode = content.seasons[0].episodes[1]
        trigger = episode.msx_properties(DeviceSettings({}))['trigger:complete']
        self.assertTrue(trigger.startswith('execute:'))
        self.assertEqual(url_query(trigger)['season'], ['1'])
        self.assertEqual(url_query(trigger)['episode'], ['2'])
        following = content.next_episode(1, 2)
        self.assertEqual((following.season, following.n), (2, 1))
        self.assertIsNone(content.next_episode(2, 1))

    def test_autoplay_skips_watched_and_never_wraps(self):
        content = serial([(1, [(1, False), (2, False), (3, True)]), (2, [(1, True), (2, False)])])
        following = content.next_episode(1, 2)
        self.assertEqual((following.season, following.n), (2, 2))
        self.assertIsNone(content.next_episode(2, 2))
        done = serial([(1, [(1, False), (2, True)])])
        self.assertIsNone(done.next_episode(1, 1))


class WatchedMarkingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import api
        from models.KinoPub import KinoPub
        self.api = api
        api._WATCHED_MARKS.clear()
        api._WATCHED_LOCKS.clear()
        self.state = {1: -1}
        self.toggles = 0

        async def upstream(kp, path, params=None, method='GET'):
            if path == '/watching/toggle':
                self.toggles += 1
                ep = params['video']
                self.state[ep] = -1 if self.state[ep] == 1 else 1
                return {'watched': int(self.state[ep] == 1)}
            if path.startswith('/items/'):
                return {'item': {'id': 77, 'type': 'serial', 'seasons': [{'number': 1, 'episodes': [
                    {'number': n, 'watched': w} for n, w in self.state.items()]}]}}
            return {}

        self.patch = patch.object(KinoPub, 'api', upstream)
        self.patch.start()

        class FakeDevice:
            id = 'watched-test'
            kp = KinoPub('t', 'r')
        self.device = FakeDevice()

    async def asyncTearDown(self):
        self.patch.stop()

    async def test_repeated_reports_mark_once(self):
        for _ in range(4):
            await self.api.mark_watched_once(self.device, 77, 1, 1)
        self.assertEqual(self.state[1], 1)
        self.assertEqual(self.toggles, 1)

    async def test_already_watched_is_not_flipped_back(self):
        self.state[1] = 1
        await self.api.mark_watched_once(self.device, 77, 1, 1)
        self.assertEqual(self.state[1], 1)
        self.assertEqual(self.toggles, 0)

    def test_threshold_is_ninety_percent(self):
        self.assertEqual(self.api.WATCHED_THRESHOLD, 0.9)


if __name__ == '__main__':
    unittest.main()
