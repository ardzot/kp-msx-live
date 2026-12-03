import unittest
from urllib.parse import parse_qs, urlsplit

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


if __name__ == '__main__':
    unittest.main()
