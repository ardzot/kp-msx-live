from models.DeviceSettings import DeviceSettings
from models.Folder import Folder
from models.Poster import Poster
from models.Season import Season
from models.Video import Video
from util import msx


class Content:

    def __init__(self, data, media=None):
        self.media = media

        self.id = data.get('id')
        self.title = data.get('title')
        self.type = data.get('type')
        self.plot = data.get('plot')
        self.voice = data.get('voice')
        self.cast = data.get('cast')
        self.director = data.get('director')
        self.year = data.get('year')
        self.subscribed = data.get('subscribed')
        self.imdb = data.get('imdb')

        #if self.voice:
        #    self.plot += f'\n\nОзвучки: {self.voice}'
        #if self.cast:
        #    self.plot += f'\n\nВ ролях: {self.cast}'

        self.poster = Poster((data.get('posters') or {}))

        self.rating = data.get('imdb_rating') or data.get('kinopoisk_rating')
        self.kinopoisk_rating = data.get('kinopoisk_rating') or data.get('kinopoisk')
        self.imdb_rating = data.get('imdb_rating')
        self.ac3 = bool(data.get('ac3'))
        self.quality_h = data.get('quality')
        self.is_4k = data.get('quality') == 2160
        self.is_4k = data.get('quality') == 2160

        self.bookmarks = data.get('bookmarks')
        if self.bookmarks is not None and isinstance(self.bookmarks, list):
            self.bookmarks = [Folder(i).id for i in self.bookmarks]

        self.watched = data.get('watched') == 1
        self.time = data.get('time')
        self.duration = data.get('duration')
        self.finished = data.get('finished')

        self.videos = None

        if (videos := data.get('videos')) is not None:
           self.videos = [Video(i, self.id, self.title) for i in videos]

        self.seasons = None

        if (seasons := data.get('seasons')) is not None:
            self.seasons = [Season(i, self.id) for i in seasons]

        self.new_episodes = data.get('new')

        self.trailer = (data.get('trailer') or {}).get('url')

    def update_bookmarks(self, folders):
        self.bookmarks = [i.id for i in folders]

    def progress(self):
        try:
            if self.time and self.duration and 0 < self.time < self.duration:
                return round(min(self.time / self.duration, 0.99), 2)
        except Exception:
            pass
        return None

    def to_msx(self, device_settings: 'DeviceSettings' = None):
        entry = {
            'title': self.title,
            'image': self.poster.get(device_settings=device_settings),
            'imageFiller': 'cover',
            'truncation': 'title|titleFooter',
            "action": msx.format_action('/msx/content', params={'content_id': self.id}, module='content')
        }
        if self.media is not None and self.media.season > 0:
            entry['titleFooter'] = self.media.to_subtitle()
        else:
            footer = ''
            if self.year:
                footer = str(self.year)
            if self.new_episodes is not None:
                footer += (' · ' if footer else '') + f'+{self.new_episodes} эп.'
            if self.finished:
                footer += (' · ' if footer else '') + 'завершён'
            entry['titleFooter'] = footer
        # kino.watch card parity: quality+AC3 badges top-right, KP/IMDb ratings bottom-right
        tags = []
        if self.quality_h:
            tags.append('4K' if self.quality_h >= 2160 else ('HD' if self.quality_h >= 1080 else 'SD'))
        if self.ac3:
            tags.append('AC3')
        if tags:
            entry['tag'] = ' · '.join(tags)
            entry['tagColor'] = 'msx-glass'
        parts = []
        if self.kinopoisk_rating:
            parts.append(f'★{self.kinopoisk_rating}')
        if self.imdb_rating:
            parts.append(f'IMDb {self.imdb_rating}')
        if parts:
            entry['stamp'] = ' '.join(parts)
            entry['stampColor'] = 'msx-glass'
        p = self.progress()
        if p is not None:
            entry['progress'] = p
            entry['progressColor'] = 'msx-blue'
        # quick actions on menu button (options work on content pages, not panels)
        options = [{
            'type': 'button',
            'label': ('Убрать из' if self.subscribed else 'Добавить в') + ' «Я смотрю»',
            'action': msx.format_action('/msx/toggle_subscription', params={'content_id': self.id, 'scope': 'tile'}, module='execute'),
        }]
        if not self.seasons:
            options.append({
                'type': 'button',
                'label': 'Не просмотрено' if self.watched else 'Просмотрено',
                'action': msx.format_action('/msx/toggle_watched', params={'content_id': self.id, 'watched': int(bool(self.watched)), 'scope': 'movie'}, module='execute'),
            })
        entry['options'] = {'items': options}
        return entry

    def msx_action(self, device_settings: 'DeviceSettings' = None):
        if self.videos is not None:
            if len(self.videos) == 1:
                return self.videos[0].msx_action(device_settings=device_settings)
            else:
                return msx.format_action('/msx/multivideo', params={'content_id': self.id}, module='panel')
        if self.seasons is not None:
            return msx.format_action('/msx/seasons', params={'content_id': self.id}, module='panel')

    SUBSCRIPTION_BUTTON_ID = "subscription_button"
    BOOKMARK_BUTTON_ID = "bookmark_button"
    WATCH_BUTTON_ID = "watch_button"
    TRAILER_BUTTON_ID = "trailer_button"
    WATCHED_BUTTON_ID = "watched_button"
    CACHE_BUTTON_ID = "cache_button"

    def to_cache_button(self, season=None, episode=None):
        """Button for manual offline caching."""
        return {
            "id": self.CACHE_BUTTON_ID,
            "label": "{ico:msx-white:download} Сохранить",
            "action": msx.format_action('/msx/cache/download', 
                                        params={'content_id': self.id, 'season': season, 'episode': episode}, 
                                        module='execute')
        }

    def to_watched_button(self):
        label = '{ico:msx-green:check} Просмотрено' if self.watched else 'Не просмотрено'
        return {
            "id": self.WATCHED_BUTTON_ID,
            "type": "button",
            "layout": "8,5,1,1",
            "label": label,
            'action': msx.format_action('/msx/toggle_watched', params={'content_id': self.id, 'watched': int(bool(self.watched)), 'scope': 'movie'}, module='execute'),
        }

    def to_subscription_button(self, in_content=False):
        if self.subscribed:
            label = "{ico:msx-yellow:new-releases} В «Я смотрю»"
        else:
            label = "{ico:msx-white:new-releases} В «Я смотрю»"
        button = {
            "id": self.SUBSCRIPTION_BUTTON_ID,
            "type": "button",
            "layout": f"6,5,1,1" if not in_content else f"10,5,1,1",
            "label": label,
            'action': msx.format_action('/msx/toggle_subscription', params={'content_id': self.id}, module='execute'),
        }

        return button

    def to_bookmark_button(self, in_content=False):
        if self.in_bookmarks():
            label = "{ico:msx-yellow:bookmark}"
        else:
            label = "{ico:msx-white:bookmark}"

        button = {
            "id": self.BOOKMARK_BUTTON_ID,
            "type": "button",
            "layout": f"7,5,1,1" if not in_content else f"11,5,1,1",
            "label": label,
            'action': msx.format_action('/msx/content/bookmarks', params={'content_id': self.id}, module='panel')
        }

        return button


    def to_trailer_button(self, qty=0, device_settings: 'DeviceSettings' = None, in_content=False):
        props = {
            'trigger:background': 'player:button:eject:execute'
        }

        props.update(msx.DEFAULT_PLAY_BUTTON_PROPS)

        button = {
            "id": self.TRAILER_BUTTON_ID,
            "type": "button",
            "layout": f"{7-qty},5,1,1" if not in_content else f"6,5,1,1",
            "label": '{ico:msx-white:movie}',
            "playerLabel": f'Трейлер {self.title}',
            'properties': props,
            'action': msx.play_action(self.trailer, device_settings=device_settings, disable_proxy=True),
        }

        return button

    def to_msx_panel(self, device_settings: 'DeviceSettings' = None):

        buttons = [self.to_bookmark_button()]

        if self.seasons:
            buttons.append(self.to_subscription_button())

        if self.trailer:
            buttons.append(self.to_trailer_button(len(buttons), device_settings=device_settings))

        watch_button = {
            "id": self.WATCH_BUTTON_ID,
            "type": "button",
            "layout": f"4,5,{4-len(buttons)},1",
            "label": "Смотреть" if len(buttons) <= 2 else "{ico:msx-white:play-circle-outline}",
            "playerLabel": self.title,
            'focus': True,
            'action': self.msx_action(device_settings=device_settings),
        }

        if self.videos is not None and len(self.videos) == 1:
            watch_button['properties'] = self.videos[0].msx_properties(device_settings=device_settings)

        buttons = [watch_button] + buttons

        stamp = ''
        if self.rating:
            stamp += f' {{ico:stars}} {self.rating}'
        if self.year:
            stamp += f' {{ico:calendar-month}} {self.year}'
        if self.is_4k:
            stamp += f' {{ico:4k}}'

        stamp = stamp.strip()
        if len(stamp) == 0:
            stamp = None

        return {
            "type": "pages",
            "headline": self.title,
            "pages": [
                {
                    "items": [
                        {
                            'id': 'teaser',
                            "type": "teaser",
                            "layout": "0,0,4,6",
                            "image": self.poster.get(device_settings=device_settings),
                            "imageFiller": "height-left",
                            'action': 'focus:plot',
                            'stamp': stamp
                        },
                        {
                            "type": "default",
                            "layout": "4,0,8,3",
                            "text": self.plot,
                            'action': 'focus:plot'
                        }
                    ] + buttons
                }, {
                    'items': [
                        {
                            'id': 'plot',
                            "type": "default",
                            "layout": "0,0,8,6",
                            "text": self.plot,
                            'action': 'focus:teaser'
                        }
                    ]
                }
            ]

        }

    def to_msx_content(self, device_settings: 'DeviceSettings' = None,):

        # Select the first unwatched episode after the latest watched one.
        continue_episode = None
        if self.seasons:
            episodes = sorted(((s, e) for s in self.seasons for e in s.episodes),
                              key=lambda pair: (pair[0].n, pair[1].n))
            watched = [(s, e) for s, e in episodes if e.watched]
            last_watched = watched[-1] if watched else None
            if last_watched is None:
                continue_episode = next(((s, e) for s, e in episodes if not e.watched), None)
            else:
                continue_episode = next(((s, e) for s, e in episodes
                                         if (s.n, e.n) > (last_watched[0].n, last_watched[1].n)
                                         and not e.watched), None)
            if continue_episode is None and episodes:
                continue_episode = episodes[-1]

        # action pad: two columns of 4-wide buttons under the plot
        def action_button(label, action, col, row, focus=False, props=None, player_label=None):
            btn = {
                "type": "button",
                "layout": f"{4 + col * 4},{row},4,1",
                "label": label,
                'focus': focus,
                'action': action,
            }
            if props:
                btn['properties'] = props
            if player_label:
                btn['playerLabel'] = player_label
            return btn

        green_play = '{ico:msx-green:play_arrow}'
        play_props = (self.videos[0].msx_properties(device_settings=device_settings)
                      if self.videos is not None and len(self.videos) == 1 else None)
        buttons = []

        if self.seasons:
            season_number = continue_episode[0].n if continue_episode else self.seasons[0].n
            def series_button(label, action, col, row, width=4, focus=False, props=None, player_label=None):
                button = action_button(label, action, col, row, focus=focus,
                                       props=props, player_label=player_label)
                button['layout'] = f'{4 + col * 2},{row},{width},1'
                return button

            if continue_episode is not None:
                s, e = continue_episode
                buttons.append(series_button(
                    f'{green_play} Следующая · С{s.n}Э{e.n}',
                    e.msx_action(device_settings=device_settings), 0, 3, focus=True,
                    props=e.msx_properties(device_settings=device_settings),
                    player_label=e.player_title()))
            else:
                buttons.append(series_button(
                    f'{green_play} Смотреть',
                    self.msx_action(device_settings=device_settings), 0, 3, focus=True,
                    player_label=self.title))
            buttons.append(series_button(
                'Сезоны',
                msx.format_action('/msx/seasons', params={'content_id': self.id}, module='panel'),
                2, 3, width=2))
            buttons.append(series_button(
                'Выбрать серию',
                msx.format_action('/msx/episodes',
                                  params={'content_id': self.id, 'season': season_number}, module='panel'),
                3, 3, width=2))
            sub = self.to_subscription_button(in_content=True)
            buttons.append(series_button(sub['label'], sub['action'], 0, 4))
            bm = self.to_bookmark_button(in_content=True)
            buttons.append(series_button('{ico:msx-white:bookmark} Закладка', bm['action'], 2, 4))
            if continue_episode:
                s, e = continue_episode
                cb = self.to_cache_button(season=s.n, episode=e.n)
                buttons.append(series_button(cb['label'], cb['action'], 0, 5))
            if self.trailer:
                tr = self.to_trailer_button(in_content=True, device_settings=device_settings)
                buttons.append(series_button(tr['label'], tr['action'], 2, 5))
        else:
            buttons.append(action_button(
                f'{green_play} Смотреть',
                self.msx_action(device_settings=device_settings), 0, 3, focus=True,
                props=play_props, player_label=self.title))
            wb = self.to_watched_button()
            buttons.append(action_button(wb['label'], wb['action'], 1, 3))
            buttons.append(action_button('{ico:msx-white:bookmark} Закладка',
                                         self.to_bookmark_button(in_content=True)['action'], 0, 4))
            if self.trailer:
                tr = self.to_trailer_button(in_content=True, device_settings=device_settings)
                buttons.append(action_button(tr['label'], tr['action'], 1, 4))
            # Manual cache button for movies
            cb = self.to_cache_button()
            buttons.append(action_button(cb['label'], cb['action'], 0, 5))

        stamp = ''
        if self.rating:
            stamp += f' {{ico:stars}} {self.rating}'
        if self.year:
            stamp += f' {{ico:calendar-month}} {self.year}'
        if self.is_4k:
            stamp += f' {{ico:4k}}'

        stamp = stamp.strip()
        if len(stamp) == 0:
            stamp = None

        pages = [
            {
                "items": [
                    {
                        "type": "space",
                        "layout": "0,0,4,6",
                        "image": self.poster.get(device_settings=device_settings),
                        "imageFiller": "height-left",
                        'stamp': stamp
                    },
                    {
                        "type": "space",
                        "layout": "4,0,8,3",
                        "text": self.plot,
                    }
                ] + buttons
            }
        ]

        def section_title(title):
            return {
                'layout': '0,0,3,1',
                'enumerate': False,
                'type': "space",
                'title': title,
                'alignment': 'right',
                'centration': 'title',
                'color': 'transparent'
            }

        def action_button(i, title, field):
            x = (i + 1) % 4
            y = (i + 1) // 4
            return {
                'type': 'button',
                'layout': f'{x*3},{y},3,1',
                'enumerate': False,
                'label': title,
                'action': msx.format_action('/msx/search/content', params={'q': title, 'field': field, 'page': '{PAGE}'}, interaction='/paging.html', module='content'),
             }


        if self.director is not None and self.director != '':
            items = [section_title('Режиссер')]
            items += [action_button(i, val.strip(), 'director') for i, val in enumerate(self.director.split(',')[:23])]
            pages.append({'items': items})

        if self.cast is not None and self.cast != '':
            items = [section_title('В ролях')]
            items += [action_button(i, val.strip(), 'cast') for i, val in enumerate(self.cast.split(',')[:23])]
            pages.append({'items': items})

        return {
            "type": "list",
            "headline": self.title,
            "pages": pages
        }


    def to_seasons_msx_panel(self):
        entry = {
            "type": "list",
            "headline": self.title,
            "template": {
                'enumerate': False,
                "type": "button",
                'layout': "0,0,2,1",
                'stampColor': 'msx-glass',
            },
            "items": []
        }

        active_n = None
        for season in self.seasons:
            if any(e.watched for e in season.episodes):
                active_n = season.n

        for season in self.seasons:
            entry['items'].append({
                "label": f"Cезон {season.n}",
                'stamp': '{ico:check}' if season.watched else None,
                'focus': season.n == active_n if active_n is not None else season.n == self.seasons[0].n,
                "action": msx.format_action('/msx/episodes', params={'content_id': self.id, 'season': season.n}, module='content')
            })
        return entry

    def to_multivideo_msx_panel(self, device_settings: 'DeviceSettings' = None):
        entry = {
            "type": "list",
            "headline": self.title,
            'template': {
                'enumerate': False,
                "type": "button",
                "layout": f"0,0,8,1",
                'stampColor': 'msx-glass',
                'playerLabel': self.title,
            },
            "items": [i.to_multivideo_entry(device_settings=device_settings) for i in self.videos]
        }
        return entry

    def next_episode(self, season_number, episode_number):
        episodes = sorted(((s.n, e.n, e) for s in (self.seasons or []) for e in s.episodes),
                          key=lambda item: (item[0], item[1]))
        return next((e for s, n, e in episodes
                     if (s, n) > (season_number, episode_number) and not e.watched), None)

    def to_episodes_msx_panel(self, season_number, device_settings: 'DeviceSettings' = None) -> dict:
        for season in self.seasons:
            if season.n == season_number:
                break
        entry = {
            "type": "list",
            "headline": f'{self.title} — Сезон {season.n}',
            'template': {
                "type": "button",
                "layout": f"0,0,8,1",
                'stampColor': 'msx-glass',
            },
            "items": season.to_episode_pages(device_settings=device_settings)
        }
        return entry

    def in_bookmarks(self):
        return self.bookmarks is not None and len(self.bookmarks) > 0

    def to_bookmark_stamp(self, folder_id):
        return {
            'stampColor': 'msx-glass' if folder_id in self.bookmarks else 'transparent',
            'stamp': '{ico:check}' if folder_id in self.bookmarks else '{ico:blank}'
        }

    def to_bookmarks_msx_panel(self, folders: 'list[Folder]'):
        entry = {
            "type": "list",
            "headline": 'Закладки',
            "template": {
                'enumerate': False,
                "type": "button",
                'layout': "0,0,4,1",
            },
            "items": []
        }
        for folder in folders:
            subentry = {
                "id": str(folder.id),
                "label": folder.title,
                "action": msx.format_action('/msx/toggle_bookmark', params={'content_id': self.id, 'folder_id': folder.id}, module='execute')
            }
            subentry.update(self.to_bookmark_stamp(folder.id))
            entry['items'].append(subentry)
        return entry

