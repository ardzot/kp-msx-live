import json
import os
import unittest
from copy import deepcopy
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

os.environ['SQLITE_URL'] = ':memory:'
os.environ['MSX_HOST'] = 'https://portal.test'

import httpx

import api
from models.Device import Device
from models.KinoPub import KinoPub
from util import db


class CatalogFiltersTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.device_id = 'catalog-filter-test'
        self.calls = []
        api._KINO_CACHE.clear()
        KinoPub._types_cache = {'time': 0, 'items': None}
        db.delete_device(self.device_id)
        device = Device.create(self.device_id)
        device.update_tokens('test-token', 'test-refresh')
        device.settings.home_filters = {'genre': 8, 'year': '2024-2026', 'tab': 'hot'}
        device.update_settings()
        self.home_filters = deepcopy(device.settings.home_filters)

        async def upstream(kp, path, params=None, method='GET'):
            params = dict(params or {})
            self.calls.append((path, params))
            if path == '/types':
                return {'items': [
                    {'id': 'movie', 'title': 'Фильмы'},
                    {'id': 'serial', 'title': 'Сериалы'},
                    {'id': 'tvshow', 'title': 'ТВ-шоу'},
                    {'id': 'concert', 'title': 'Концерты'},
                    {'id': 'documovie', 'title': 'Документальные фильмы'},
                    {'id': 'docuserial', 'title': 'Документальные сериалы'},
                    {'id': '3d', 'title': '3D'},
                ]}
            if path == '/genres':
                return {'items': [
                    {'id': 1, 'title': 'Боевик'},
                    {'id': 8, 'title': 'Комедия'},
                    {'id': 23, 'title': 'Мультфильм'},
                    {'id': 25, 'title': 'Аниме'},
                ]}
            if path.startswith('/items'):
                page = params.get('page', 1)
                return {'items': [
                    {'id': page * 100 + i, 'title': f'Video {page}-{i}',
                     'type': params.get('type', 'movie'), 'year': 2022,
                     'posters': {'big': 'https://poster.test/video.jpg'}}
                    for i in range(50)
                ], 'pagination': {'current': page, 'total': 3, 'perpage': 50, 'total_items': 150}}
            raise AssertionError(f'Unexpected upstream path: {path}')

        self.upstream_patch = patch.object(KinoPub, 'api', upstream)
        self.upstream_patch.start()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url='https://portal.test')
        menu = (await self.client.get('/msx/menu', params={'id': self.device_id})).json()
        self.actions = {item['label']: item['data'] for item in menu['menu']}

    async def asyncTearDown(self):
        await self.client.aclose()
        self.upstream_patch.stop()
        db.delete_device(self.device_id)
        api._KINO_CACHE.clear()

    def action_url(self, action, page=1):
        url = action[action.index('https://portal.test'):].split('@', 1)[0]
        return url.replace('{PAGE}', str(page)).replace('{ID}', self.device_id)

    def query(self, action):
        return parse_qs(urlsplit(self.action_url(action, '{PAGE}')).query, keep_blank_values=True)

    async def load(self, action, page=1):
        response = await self.client.get(self.action_url(action, page))
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def execute(self, action):
        response = await self.client.post(self.action_url(action))
        self.assertEqual(response.status_code, 200)
        return response.json()['response']['data']['action']

    def header_button(self, data, label):
        matches = [item for item in data.get('header', {}).get('items', [])
                   if item.get('label', '').startswith(label)]
        self.assertTrue(matches, f'Missing header button: {label}')
        return matches[0]

    async def select_filter(self, data, label, option):
        panel = await self.load(self.header_button(data, label)['action'])
        button = next(item for item in panel['items'] if item['label'] == option)
        return await self.execute(button['action'])

    def assert_paging(self, data):
        self.assertIsInstance(data.get('template'), dict, data)
        self.assertIsInstance(data.get('items'), list)
        self.assertEqual(data['type'], 'list')

    async def test_catalog_menu_returns_valid_paging_start_with_filters(self):
        labels = ('Фильмы', 'Сериалы', 'ТВ-шоу', 'Концерты', 'Документальные фильмы',
                  'Документальные сериалы', '3D', 'Новинки', 'Мультфильмы', 'Аниме')
        for label in labels:
            with self.subTest(section=label):
                data = await self.load(self.actions[label])
                self.assert_paging(data)
                self.assertEqual(len(data['items']), 50)
                for prefix in ('Жанр:', 'Год:', 'Рейтинг:'):
                    self.assertTrue(any(item.get('label', '').startswith(prefix)
                                        for item in data.get('header', {}).get('items', [])), prefix)
                self.assertTrue(data.get('flag'))

    async def test_cartoon_year_filter_preserves_scope_and_next_page(self):
        data = await self.load(self.actions['Мультфильмы'])
        replacement = await self.select_filter(data, 'Год:', '2021–2023')
        self.assertTrue(replacement.startswith(f'replace:content:{data["flag"]}:request:interaction:'))
        self.assertTrue(replacement.endswith('@/paging.html') or replacement.endswith('@https://portal.test/paging.html'))
        self.assertEqual(self.query(replacement)['genre'], ['23'])
        self.assertEqual(self.query(replacement)['page'], ['{PAGE}'])
        self.assertNotIn('category', self.query(replacement))
        first = await self.load(replacement)
        self.assert_paging(first)
        self.assertEqual(self.header_button(first, 'Год:')['label'], 'Год: 2021-2023')
        self.assertEqual(self.calls[-1], ('/items', {'page': 1, 'genre': '23', 'year': '2021-2023'}))
        second = await self.load(replacement, page=2)
        self.assert_paging(second)
        self.assertNotIn('header', second)
        self.assertNotEqual(first['items'][0]['title'], second['items'][0]['title'])
        self.assertEqual(self.calls[-1], ('/items', {'page': 2, 'genre': '23', 'year': '2021-2023'}))

    async def test_cartoon_genre_panel_requests_genres_without_type(self):
        data = await self.load(self.actions['Мультфильмы'])
        panel = await self.load(self.header_button(data, 'Жанр:')['action'])
        self.assertEqual(self.calls[-1], ('/genres', {}))
        self.assertTrue(any(item['label'] == 'Боевик' for item in panel['items']))

    async def test_selected_genre_does_not_leave_cartoon_section(self):
        data = await self.load(self.actions['Мультфильмы'])
        replacement = await self.select_filter(data, 'Жанр:', 'Боевик')
        filtered = await self.load(replacement)
        self.assert_paging(filtered)
        self.assertEqual(self.calls[-1], ('/items', {'page': 1, 'genre': '23+1'}))
        self.assertEqual(self.header_button(filtered, 'Жанр:')['label'], 'Жанр: Боевик')

    async def test_filters_are_independent_and_do_not_modify_home(self):
        cartoons = await self.load(self.actions['Мультфильмы'])
        await self.select_filter(cartoons, 'Год:', '2021–2023')
        anime = await self.load(self.actions['Аниме'])
        self.assertEqual(self.header_button(anime, 'Год:')['label'], 'Год: все')
        cartoons = await self.load(self.actions['Мультфильмы'])
        self.assertEqual(self.header_button(cartoons, 'Год:')['label'], 'Год: 2021-2023')
        self.assertEqual(Device.by_id(self.device_id).settings.home_filters, self.home_filters)

    async def test_new_releases_filter_keeps_sort_and_refreshes_paging(self):
        data = await self.load(self.actions['Новинки'])
        first = await self.select_filter(data, 'Рейтинг:', '8+')
        self.assertEqual(self.query(first)['sort'], ['created-'])
        self.assertEqual(self.query(first)['page'], ['{PAGE}'])
        self.assertIn(':request:interaction:', first)
        filtered = await self.load(first)
        self.assertEqual(self.calls[-1], ('/items', {'page': 1, 'rating': 8, 'sort': 'created-'}))
        second = await self.select_filter(filtered, 'Рейтинг:', '7+')
        self.assertNotEqual(self.action_url(first), self.action_url(second))
        filtered = await self.load(second)
        self.assertEqual(self.calls[-1], ('/items', {'page': 1, 'rating': 7, 'sort': 'created-'}))

    async def test_reset_clears_filters_without_losing_fixed_genre(self):
        data = await self.load(self.actions['Мультфильмы'])
        original_items = data['items']
        replacement = await self.select_filter(data, 'Год:', '2021–2023')
        data = await self.load(replacement)
        replacement = await self.select_filter(data, 'Жанр:', 'Боевик')
        data = await self.load(replacement)
        replacement = await self.execute(self.header_button(data, 'Сбросить')['action'])
        self.assertEqual(self.query(replacement)['genre'], ['23'])
        self.assertEqual(self.query(replacement)['page'], ['{PAGE}'])
        self.assertIn(':request:interaction:', replacement)
        self.assertEqual(self.calls[-1], ('/items', {'page': 1, 'genre': '23+1', 'year': '2021-2023'}))
        api._KINO_CACHE.clear()
        data = await self.load(replacement)
        self.assertEqual(self.calls[-1], ('/items', {'page': 1, 'genre': '23'}))
        self.assertEqual(data['items'], original_items)
        self.assertEqual(self.header_button(data, 'Год:')['label'], 'Год: все')
        self.assertEqual(self.header_button(data, 'Жанр:')['label'], 'Жанр: все')
        self.assertFalse(any(i.get('label') == 'Сбросить' for i in data['header']['items']))
        self.assertEqual(Device.by_id(self.device_id).settings.home_filters, self.home_filters)

    async def test_type_filter_preserves_category_and_extra(self):
        data = await self.load(self.actions['Сериалы'])
        hot = self.header_button(data, 'Горячие')['action']
        data = await self.load(hot)
        replacement = await self.select_filter(data, 'Год:', '2021–2023')
        self.assertEqual(self.query(replacement)['category'], ['serial'])
        self.assertEqual(self.query(replacement)['extra'], ['hot'])
        self.assertIn(':request:interaction:', replacement)
        data = await self.load(replacement)
        self.assert_paging(data)
        self.assertEqual(self.calls[-1], ('/items/hot', {'page': 1, 'type': 'serial', 'year': '2021-2023'}))

    async def test_literal_page_placeholder_returns_start_document(self):
        for label in ('Сериалы', 'Мультфильмы'):
            with self.subTest(section=label):
                data = await self.load(self.actions[label], page='{PAGE}')
                self.assert_paging(data)
                self.assertTrue(self.header_button(data, 'Год:'))


if __name__ == '__main__':
    unittest.main()
