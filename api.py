import asyncio
import re
import secrets
import time
import traceback

import uvicorn
from brotli_asgi import BrotliMiddleware
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, FileResponse, Response, HTMLResponse, RedirectResponse
from starlette.staticfiles import StaticFiles

import config
from models.Category import Category
from models.Content import Content
from models.Device import Device
from models.KinoPub import KinoPub
from util import db, msx, proxy, cache

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(BrotliMiddleware, minimum_size=1000)

ENDPOINT = '/msx'
UNAUTHORIZED = [
    ENDPOINT + '/start.json',
    ENDPOINT + '/proxy'
]


def extract_real_ip(request):
    real_ip = request.headers.get("cf-connecting-ip")
    if real_ip is None:
        real_ip = request.headers.get("x-forwarded-for")
    if real_ip is None:
        real_ip = request.headers.get("x-real-ip")
    return real_ip


_KINO_CACHE = {}


def cache_get(key, ttl):
    item = _KINO_CACHE.get(key)
    if item and time.time() - item[0] < min(ttl, item[2] if len(item) > 2 and item[2] else ttl):
        return item[1]
    return None


def cache_set(key, value, ttl=None):
    if len(_KINO_CACHE) > 80:
        _KINO_CACHE.clear()
    _KINO_CACHE[key] = (time.time(), value, ttl)


# Less than 10% left counts as watched.
WATCHED_THRESHOLD = 0.9
_WATCHED_MARKS = {}
_WATCHED_LOCKS = {}


async def mark_watched_once(device, cid, season=None, episode=None):
    """Mark as watched exactly once per playback, even with concurrent or repeated reports."""
    key = (device.id, str(cid), season, episode)
    lock = _WATCHED_LOCKS.setdefault(key, asyncio.Lock())
    async with lock:
        if time.time() - _WATCHED_MARKS.get(key, 0) < 6 * 3600:
            return
        if len(_WATCHED_MARKS) > 500:
            _WATCHED_MARKS.clear()
            _WATCHED_LOCKS.clear()
            _WATCHED_LOCKS[key] = lock
        try:
            if await device.kp.mark_watched(cid, season, episode):
                _WATCHED_MARKS[key] = time.time()
        except Exception as ex:
            print('[watched] mark failed:', ex)


def safe_int(value, default=1):
    """MSX may deliver literal {PAGE} on first content load - never crash on it."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@app.on_event("startup")
async def startup_event():
    cache.init_cache()
    print(f'[cache] initialized: {cache.get_cache_stats()}')


@app.middleware('http')
async def auth(request: Request, call_next):
    if request.method == 'OPTIONS':
        return await call_next(request)

    if request.url.path.startswith('/msx/'):

        device_id = request.query_params.get('id')

        if device_id is None and str(request.url.path) not in UNAUTHORIZED:
            result = JSONResponse({
                'response': {
                    'status': 200,
                    'data': {'action': 'warn:ID не может быть пустым'}
                }
            })
            result.headers['Access-Control-Allow-Credentials'] = 'true'
            result.headers['Access-Control-Allow-Origin'] = '*'
            return result

        if device_id == '{ID}' and str(request.url.path) not in UNAUTHORIZED:
            result = JSONResponse(msx.unsupported_version())
            result.headers['Access-Control-Allow-Credentials'] = 'true'
            result.headers['Access-Control-Allow-Origin'] = '*'
            return result


        request.state.device = Device.by_id(device_id)
        if request.state.device is None and device_id is not None:
            request.state.device = Device.create(device_id)
        if request.state.device is not None and request.state.device.user_agent is None and (ua := request.headers.get('user-agent')) is not None:
            request.state.device.update_user_agent(ua)

        try:
            real_ip = extract_real_ip(request)
            if real_ip is not None and request.state.device is not None:
                request.state.device.set_real_ip(real_ip)
        except Exception as ex:
            pass

    try:
        result = await call_next(request)
    except Exception as e:
        result = JSONResponse(msx.handle_exception())
        result.headers['Access-Control-Allow-Credentials'] = 'true'
        result.headers['Access-Control-Allow-Origin'] = '*'
        traceback.print_exc()
    return result

# Static files

@app.get(ENDPOINT + '/start.json')
async def start(request: Request):
    return msx.start()

# General endpoints

@app.get(ENDPOINT + '/menu')
async def menu(request: Request):
    if not request.state.device.registered():
        return msx.unregistered_menu()

    categories = await request.state.device.kp.get_content_categories()
    if categories is None:
        request.state.device.delete()
        return msx.unregistered_menu()
    categories += Category.static_categories()
    for category in categories:
        if category.id in request.state.device.settings.menu_blacklist:
            category.blacklisted = True
    return msx.registered_menu(categories)


HOME_TABS = [('pop', 'Популярное'), ('hot', 'Горячее'), ('new', 'Новинки'), ('hist', 'История')]


@app.get(ENDPOINT + '/home')
async def home(request: Request):
    device = request.state.device
    if not device.registered():
        return msx.unregistered_menu()
    hf = device.settings.home_filters or {}
    tab = hf.get('tab') or 'pop'
    try:
        page = int(request.query_params.get('page') or 1)
    except ValueError:
        page = 1

    items, tiles = [], []
    if page <= 1:
        for i, (code, label) in enumerate(HOME_TABS):
            btn = {'type': 'button', 'layout': f'{i * 3},0,3,1',
                   'label': label,
                   'action': msx.format_action('/msx/home_filter/set', params={'tab': code}, module='execute')}
            if code == tab:
                btn['stampColor'] = 'msx-blue'
                btn['stamp'] = '{ico:check}'
            items.append(btn)
        if tab != 'hist':
            filters_active = bool(hf.get('genre') or hf.get('year') or hf.get('rating'))
            items.append({'type': 'button', 'layout': '0,1,3,1',
                          'label': f"Жанр: {hf.get('genre_title') or 'все'}",
                          'action': msx.format_action('/msx/home_filter/genres', module='panel')})
            items.append({'type': 'button', 'layout': '3,1,3,1',
                          'label': f"Год: {hf.get('year') or 'все'}",
                          'action': msx.format_action('/msx/home_filter/years', module='panel')})
            rating_val = hf.get('rating')
            rating_label = f'{rating_val:g}+' if rating_val is not None else 'все'
            items.append({'type': 'button', 'layout': '6,1,3,1',
                          'label': f'Рейтинг: {rating_label}',
                          'action': msx.format_action('/msx/home_filter/ratings', module='panel')})
            if filters_active:
                items.append({'type': 'button', 'layout': '9,1,3,1', 'label': 'Сбросить',
                              'action': msx.format_action('/msx/home_filter/reset', module='execute')})

    if tab == 'hist':
        data = await device.kp.get_history(page)
        if isinstance(data, list):
            seen = set()
            uniq = []
            for c in data:
                if str(c.id) in seen:
                    continue
                seen.add(str(c.id))
                uniq.append(c)
            tiles = [c.to_msx(device_settings=device.settings) for c in uniq]
        else:
            tiles = []
    else:
        category = None if tab == 'new' else 'movie'
        sort = {'pop': 'views-', 'hot': 'rating-', 'new': 'created-'}[tab]
        ckey = f'shelf:{tab}:{hf.get("genre")}:{hf.get("year")}:{hf.get("rating")}:{page}'
        cached = cache_get(ckey, 9000)
        if cached is None:
            r = await device.kp.get_content(category=category, sort=sort, page=page,
                                            genre=hf.get('genre'), year=hf.get('year'), rating=hf.get('rating'))
            cached = []
            if isinstance(r, list):
                seen = set()
                for c in r:
                    if str(c.id) in seen:
                        continue
                    seen.add(str(c.id))
                    cached.append(c)
            # poison guard: a throttled/degenerate kino response must not be cached for 2.5h
            if len(cached) >= 5:
                cache_set(ckey, cached)
        tiles = [c.to_msx(device_settings=device.settings) for c in cached]

    root = {
        'type': 'list',
        'flag': 'home',
        'template': {'enumerate': False, 'type': 'separate', 'layout': '0,0,2,3', 'color': 'msx-glass', 'title': 'Title'},
        'items': tiles,
    }
    if page <= 1:
        root['header'] = {'items': items}
    return root


@app.api_route(ENDPOINT + '/home_filter/set', methods=['GET', 'POST'])
async def home_filter_set(request: Request):
    qp = request.query_params
    device = request.state.device
    hf = device.settings.home_filters or {}
    if qp.get('tab') is not None:
        hf['tab'] = qp.get('tab')
    if qp.get('genre') is not None:
        hf['genre'] = int(qp.get('genre'))
        hf['genre_title'] = qp.get('genre_title') or str(hf['genre'])
    if qp.get('year') is not None:
        yv = qp.get('year')
        if yv and re.match(r'^\d{4}(-\d{4})?$', yv):
            hf['year'] = yv
        else:
            hf.pop('year', None)
    if qp.get('rating') is not None:
        try:
            hf['rating'] = float(qp.get('rating'))
        except ValueError:
            hf.pop('rating', None)
    device.settings.home_filters = hf
    device.update_settings()
    replace_url = msx.format_action('/msx/home', params={'tab': hf.get('tab'), 'page': 1})
    return JSONResponse({'response': {'status': 200, 'data': {'action': f'replace:content:home:{replace_url}'}}})


@app.api_route(ENDPOINT + '/home_filter/reset', methods=['GET', 'POST'])
async def home_filter_reset(request: Request):
    device = request.state.device
    hf = device.settings.home_filters or {}
    device.settings.home_filters = {'tab': hf.get('tab') or 'pop'}
    device.update_settings()
    replace_url = msx.format_action('/msx/home', params={'tab': hf.get('tab'), 'page': 1})
    return JSONResponse({'response': {'status': 200, 'data': {'action': f'replace:content:home:{replace_url}'}}})


@app.get(ENDPOINT + '/home_filter/genres')
async def home_filter_genres(request: Request):
    genres = await request.state.device.kp.get_genres(category='movie')
    items = []
    if isinstance(genres, list):
        for g in genres:
            items.append({'type': 'button', 'label': g.title,
                          'action': msx.format_action('/msx/home_filter/set', params={'genre': g.id, 'genre_title': g.title}, module='execute')})
    return {'type': 'list', 'headline': 'Жанр', 'template': {'enumerate': False, 'type': 'button', 'layout': '0,0,4,1', 'stampColor': 'msx-glass'}, 'items': items}


@app.get(ENDPOINT + '/home_filter/years')
async def home_filter_years(request: Request):
    ranges = [('2024–2026', '2024-2026'), ('2021–2023', '2021-2023'), ('2018–2020', '2018-2020'),
              ('2015–2017', '2015-2017'), ('2012–2014', '2012-2014'), ('2009–2011', '2009-2011'),
              ('2004–2008', '2004-2008')]
    items = [{'type': 'button', 'label': 'Без года',
              'action': msx.format_action('/msx/home_filter/set', params={'year': ''}, module='execute')}]
    for label, value in ranges:
        items.append({'type': 'button', 'label': label,
                      'action': msx.format_action('/msx/home_filter/set', params={'year': value}, module='execute')})
    return {'type': 'list', 'headline': 'Год', 'template': {'enumerate': False, 'type': 'button', 'layout': '0,0,4,1', 'stampColor': 'msx-glass'}, 'items': items}


@app.get(ENDPOINT + '/home_filter/ratings')
async def home_filter_ratings(request: Request):
    items = [{'type': 'button', 'label': f'{r}+',
              'action': msx.format_action('/msx/home_filter/set', params={'rating': r}, module='execute')}
             for r in (9, 8, 7, 6, 5)]
    return {'type': 'list', 'headline': 'Рейтинг', 'template': {'enumerate': False, 'type': 'button', 'layout': '0,0,4,1', 'stampColor': 'msx-glass'}, 'items': items}


@app.get(ENDPOINT + '/registration')
async def registration(request: Request):
    if request.state.device.registered():
        return msx.already_registered()
    else:
        user_code, device_code = await KinoPub.get_codes()
        request.state.device.update_code(device_code)
        return msx.registration(user_code, request.state.device.ensure_login_code())


@app.post(ENDPOINT + '/check_registration')
async def check_registration(request: Request):
    if request.state.device.registered():
        return msx.restart()
    result = await KinoPub.check_registration(request.state.device.code)
    error = result.get('error') if isinstance(result, dict) else None
    silent = request.query_params.get('silent') == 'true'

    if error == 'expired_token':
        if silent:
            # silently rotate the code and redraw the registration screen
            user_code, device_code = await KinoPub.get_codes()
            request.state.device.update_code(device_code)
            return JSONResponse({'response': {'status': 200, 'data': {'action': msx.format_action('/msx/registration', module='content')}}})
        return msx.code_expired()
    if result is None or error is not None:
        return msx.delay_registration_check() if silent else msx.code_not_entered()

    request.state.device.update_tokens(result['access_token'], result['refresh_token'])
    await request.state.device.notify()
    return msx.restart()


def catalog_context(query, filter_request=False):
    category = query.get('category') or (query.get('type') if filter_request else None)
    context = {
        'category': category,
        'base_genre': query.get('base_genre' if filter_request else 'genre'),
        'extra': query.get('extra'),
        'sort': query.get('sort'),
    }
    return {key: value for key, value in context.items() if value not in (None, '', 'None')}


def catalog_filter_key(context):
    key = context.get('category') or 'all'
    for name in ('base_genre', 'sort'):
        if context.get(name):
            key += f'_{name}_{context[name]}'
    return key


def catalog_filter_replace(context):
    params = {('genre' if key == 'base_genre' else key): value for key, value in context.items()}
    # A new paging URL prevents the interaction plugin from restoring the previous filter result.
    params.update({'page': '{PAGE}', '_filters': secrets.token_hex(8)})
    action = msx.format_action('/msx/category', params=params, interaction='/paging.html')
    flag = f'cat_{catalog_filter_key(context)}'
    return JSONResponse({'response': {'status': 200, 'data': {'action': f'replace:content:{flag}:{action}'}}})


@app.get(ENDPOINT + '/category')
async def category(request: Request):
    device = request.state.device
    page = max(1, safe_int(request.query_params.get('page')))
    context = catalog_context(request.query_params)
    cat = context.get('category')
    extra = context.get('extra')
    genre_q = context.get('base_genre')
    sort = context.get('sort')
    cf_all = device.settings.catalog_filters or {}
    key = catalog_filter_key(context)
    cf = cf_all.get(key) or {}
    genre = cf.get('genre')
    if genre_q:
        genre = f'{genre_q}+{genre}' if genre and str(genre) != genre_q else genre_q
    year = cf.get('year')
    rating = cf.get('rating')

    ttl = 1800 if (sort == 'created-' or genre_q) else 9000
    ckey = f'cat:{cat}:{extra}:{genre}:{sort}:{year}:{rating}:{page}'
    entries = cache_get(ckey, ttl)
    if entries is None:
        result = await device.kp.get_content(category=cat, page=page, extra=extra, genre=genre, sort=sort,
                                             year=year, rating=rating)
        entries = result if isinstance(result, list) else []
        if len(entries) >= 5:
            cache_set(ckey, entries)

    return msx.content(entries, cat, page, extra=(extra or genre), device_settings=device.settings,
                       flag=f'cat_{key}', filters=dict(cf) if page == 1 else None,
                       show_filter_header=True, filter_context=context)


@app.api_route(ENDPOINT + '/catalog_filter/set', methods=['GET', 'POST'])
async def catalog_filter_set(request: Request):
    qp = request.query_params
    device = request.state.device
    context = catalog_context(qp, filter_request=True)
    key = catalog_filter_key(context)
    cf_all = device.settings.catalog_filters or {}
    cf = cf_all.get(key) or {}
    if qp.get('genre') is not None:
        gv = qp.get('genre')
        if gv and re.match(r'^\d+$', gv):
            cf['genre'] = int(gv)
            cf['genre_title'] = qp.get('genre_title') or str(cf['genre'])
        else:
            cf.pop('genre', None)
            cf.pop('genre_title', None)
    if qp.get('year') is not None:
        yv = qp.get('year')
        if yv and re.match(r'^\d{4}(-\d{4})?$', yv):
            cf['year'] = yv
        else:
            cf.pop('year', None)
    if qp.get('rating') is not None:
        rv = qp.get('rating')
        if rv and re.match(r'^\d+(\.\d+)?$', rv):
            cf['rating'] = float(rv)
        else:
            cf.pop('rating', None)
    cf_all[key] = cf
    device.settings.catalog_filters = cf_all
    device.update_settings()
    return catalog_filter_replace(context)


@app.api_route(ENDPOINT + '/catalog_filter/reset', methods=['GET', 'POST'])
async def catalog_filter_reset(request: Request):
    device = request.state.device
    context = catalog_context(request.query_params, filter_request=True)
    cf_all = device.settings.catalog_filters or {}
    cf_all[catalog_filter_key(context)] = {}
    device.settings.catalog_filters = cf_all
    device.update_settings()
    return catalog_filter_replace(context)


@app.get(ENDPOINT + '/catalog_filter/genres')
async def catalog_filter_genres(request: Request):
    context = catalog_context(request.query_params, filter_request=True)
    genres = await request.state.device.kp.get_genres(category=context.get('category'))
    items = [{'type': 'button', 'label': 'Все жанры',
              'action': msx.format_action('/msx/catalog_filter/set', params={**context, 'genre': ''}, module='execute')}]
    if isinstance(genres, list):
        for g in genres:
            items.append({'type': 'button', 'label': g.title,
                          'action': msx.format_action('/msx/catalog_filter/set', params={**context, 'genre': g.id, 'genre_title': g.title}, module='execute')})
    return {'type': 'list', 'headline': 'Жанр', 'template': {'enumerate': False, 'type': 'button', 'layout': '0,0,4,1', 'stampColor': 'msx-glass'}, 'items': items}


@app.get(ENDPOINT + '/catalog_filter/years')
async def catalog_filter_years(request: Request):
    context = catalog_context(request.query_params, filter_request=True)
    ranges = [('2024–2026', '2024-2026'), ('2021–2023', '2021-2023'), ('2018–2020', '2018-2020'),
              ('2015–2017', '2015-2017'), ('2012–2014', '2012-2014'), ('2009–2011', '2009-2011'),
              ('2004–2008', '2004-2008')]
    items = [{'type': 'button', 'label': 'Без года',
              'action': msx.format_action('/msx/catalog_filter/set', params={**context, 'year': ''}, module='execute')}]
    for label, value in ranges:
        items.append({'type': 'button', 'label': label,
                      'action': msx.format_action('/msx/catalog_filter/set', params={**context, 'year': value}, module='execute')})
    return {'type': 'list', 'headline': 'Год', 'template': {'enumerate': False, 'type': 'button', 'layout': '0,0,4,1', 'stampColor': 'msx-glass'}, 'items': items}


@app.get(ENDPOINT + '/catalog_filter/ratings')
async def catalog_filter_ratings(request: Request):
    context = catalog_context(request.query_params, filter_request=True)
    items = [{'type': 'button', 'label': f'{r}+',
              'action': msx.format_action('/msx/catalog_filter/set', params={**context, 'rating': r}, module='execute')}
             for r in (9, 8, 7, 6, 5)]
    return {'type': 'list', 'headline': 'Рейтинг', 'template': {'enumerate': False, 'type': 'button', 'layout': '0,0,4,1', 'stampColor': 'msx-glass'}, 'items': items}


@app.get(ENDPOINT + '/genres')
async def category(request: Request):
    cat = request.query_params.get('category')
    result = await request.state.device.kp.get_genres(category=cat)
    result = msx.genre_folders(cat, result)
    return result


@app.get(ENDPOINT + '/bookmarks')
async def bookmarks(request: Request):
    result = await request.state.device.kp.get_bookmark_folders()

    if len(result) == 0:
        await request.state.device.kp.create_bookmark_folder()
        result = await request.state.device.kp.get_bookmark_folders()

    result = msx.bookmark_folders(result)
    return result


@app.get(ENDPOINT + '/tv')
async def tv(request: Request):
    result = await request.state.device.kp.get_tv()

    result = msx.tv_channels(
        result,
        device_settings=request.state.device.settings
    )
    return result


@app.get(ENDPOINT + '/folder')
async def folder(request: Request):
    page = safe_int(request.query_params.get('page'))
    f = request.query_params.get('folder')
    result = await request.state.device.kp.get_bookmark_folder(f, page=page)
    result = msx.content(result, "folder", page, extra="wtf", device_settings=request.state.device.settings)
    return result


@app.get(ENDPOINT + '/content')
async def content(request: Request):
    result = await request.state.device.kp.get_single_content(request.query_params.get('content_id'))

    if result is None:
        return msx.does_not_exist()

    #return result.to_msx_panel(
    return result.to_msx_content(
        device_settings=request.state.device.settings
    )


@app.get(ENDPOINT + '/multivideo')
async def content_multivideo(request: Request):
    result = await request.state.device.kp.get_single_content(request.query_params.get('content_id'))
    return result.to_multivideo_msx_panel(
        device_settings=request.state.device.settings
    )


@app.get(ENDPOINT + '/content/bookmarks')
async def content_bookmarks(request: Request):
    result = await request.state.device.kp.get_single_content(request.query_params.get('content_id'))

    content_folders = await request.state.device.kp.get_content_folders(request.query_params.get('content_id'))
    result.update_bookmarks(content_folders)

    folders = await request.state.device.kp.get_bookmark_folders()

    if len(folders) == 0:
        await request.state.device.kp.create_bookmark_folder()
        folders = await request.state.device.kp.get_bookmark_folders()

    return result.to_bookmarks_msx_panel(folders)


@app.get(ENDPOINT + '/seasons')
async def seasons(request: Request):
    result = await request.state.device.kp.get_single_content(request.query_params.get('content_id'))
    panel = result.to_seasons_msx_panel()
    return panel


@app.get(ENDPOINT + '/episodes')
async def episodes(request: Request):
    result = await request.state.device.kp.get_single_content(request.query_params.get('content_id'))
    return result.to_episodes_msx_panel(
        int(safe_int(request.query_params.get('season'))),
        device_settings=request.state.device.settings
    )


@app.post(ENDPOINT + '/next_episode')
async def next_episode(request: Request):
    qp = request.query_params
    result = await request.state.device.kp.get_single_content(qp.get('content_id'))
    if result is None or not result.seasons:
        return msx.empty_response()
    following = result.next_episode(safe_int(qp.get('season')), safe_int(qp.get('episode')))
    if following is None:
        return msx.message('Это была последняя серия')
    return {
        'response': {
            'status': 200,
            'data': {
                'action': 'playlist:data',
                'data': {'type': 'list', 'items': [following.to_playlist_item(request.state.device.settings)]},
            }
        }
    }


@app.get(ENDPOINT + '/search_filters')
async def search_filters(request: Request):
    """kino.watch-style search: choose a field filter, then type the query."""
    fields = [
        ('title', 'Название', 'search:3|ru|Название'),
        ('description', 'Описание', 'text:100|ru|Описание'),
        ('cast', 'Актёр', 'text:100|ru|Имя актёра'),
        ('director', 'Режиссёр', 'text:100|ru|Имя режиссёра'),
        ('genres', 'Жанр', 'text:60|ru|Жанр'),
        ('countries', 'Страна', 'text:60|ru|Страна'),
        ('year', 'Год', 'text:10|ru|Год'),
    ]
    items = []
    for field, title, input_options in fields:
        items.append({
            'type': 'button',
            'label': title,
            'action': msx.format_action(
                '/msx/search/content',
                params={'q': '{INPUT}', 'field': field, 'page': '{PAGE}'},
                interaction='http://msx.benzac.de/interaction/input.html',
                options=input_options,
                module='content'
            ),
        })
    return {
        "type": "list",
        "headline": "Поиск",
        "template": {
            "enumerate": False,
            "type": "button",
            "layout": "0,0,4,1",
            "stampColor": "msx-glass",
        },
        "items": items
    }


@app.get(ENDPOINT + '/search')
async def search(request: Request):
    result = await request.state.device.kp.search(request.query_params.get('q'))
    result = msx.content(result, "search", 1, extra=request.query_params.get('q'), decompress=False,
                         device_settings=request.state.device.settings)
    return result


@app.get(ENDPOINT + '/search/content')
async def search_content(request: Request):
    page = safe_int(request.query_params.get('page'))
    result = await request.state.device.kp.search(request.query_params.get('q'), page=page, field=request.query_params.get('field'))
    result = msx.content(result, "search", page, extra=False, device_settings=request.state.device.settings)
    return result


@app.get(ENDPOINT + '/history')
async def history(request: Request):
    page = safe_int(request.query_params.get('page'))
    result = await request.state.device.kp.get_history(page=page)
    result = msx.content(result, "history", page, extra="wtf", device_settings=request.state.device.settings)
    return result


@app.get(ENDPOINT + '/watching')
async def watching(request: Request):
    device = request.state.device
    if not device.registered():
        return msx.unregistered_menu()
    try:
        page = int(request.query_params.get('page') or 1)
    except ValueError:
        page = 1
    wkey = f'watch:{page}'
    cached = cache_get(wkey, 600)
    if cached is None:
        response = await device.kp.api('/watching/serials', {'subscribed': 1, 'page': page})
        raw_items = response.get('items', []) if isinstance(response, dict) else []
        has_more = bool(response.get('_has_more')) if isinstance(response, dict) else False
        from models.Content import Content
        data = [Content(i) for i in raw_items]
        data.sort(key=lambda c: 0 if c.new_episodes else 1)
        cached = (data, has_more)
        if len(data) >= 5:
            cache_set(wkey, cached, ttl=600)
    else:
        data, has_more = cached
    items = [c.to_msx(device_settings=device.settings) for c in data]
    if has_more and data:
        items[-1]['live'] = {'type': 'setup', 'action': 'interaction:commit:message:extend'}
    return {
        'type': 'list',
        'template': {'enumerate': False, 'type': 'separate', 'layout': '0,0,2,3', 'color': 'msx-glass', 'title': 'Title'},
        'items': items,
        'cache': False,
    }


@app.get(ENDPOINT + '/collections')
async def collections(request: Request):
    page = safe_int(request.query_params.get('page'))
    sort = request.query_params.get('sort')
    result = await request.state.device.kp.get_collections(page=page, sort=sort)
    result = msx.collections(result, page=page, sort=sort, device_settings=request.state.device.settings)
    return result


@app.get(ENDPOINT + '/collection')
async def single_collection(request: Request):
    collection_id = request.query_params.get('collection_id')
    result = await request.state.device.kp.get_single_collection(collection_id)
    result = msx.content(result, "collection", 0, extra='wtf', device_settings=request.state.device.settings)
    return result


@app.post(ENDPOINT + '/play')
async def play(request: Request):
    # On playback start: register position in kino.watch (history entry).
    # NO watched toggle here - watching status is driven by real position.
    qp = request.query_params
    season = qp.get('season')
    episode = qp.get('episode')
    content_id = qp.get('content_id')
    try:
        await request.state.device.kp.highlight(
            content_id,
            int(season) if season is not None else None,
            int(episode) if episode is not None else None,
            0
        )
    except Exception as ex:
        print('[play] highlight failed:', ex)
    
    # Auto-cache: register current video + next episode (for serials)
    try:
        result = await request.state.device.kp.get_single_content(content_id)
        if result:
            if season is not None and episode is not None:
                # Serial: cache current + next episode
                s_num = int(season)
                e_num = int(episode)
                for s in result.seasons:
                    if s.n == s_num:
                        for e in s.episodes:
                            if e.n == e_num:
                                url, _ = e.pick_video(request.state.device.settings)
                                if url:
                                    cache.register_cache_entry(int(content_id), url, 'auto', s_num, e_num)
                            # Next episode
                            if e.n == e_num + 1:
                                url, _ = e.pick_video(request.state.device.settings)
                                if url:
                                    cache.register_cache_entry(int(content_id), url, 'auto', s_num, e_num + 1)
                        break
            elif result.videos:
                # Movie: cache entire video
                url, _ = result.videos[0].pick_video(request.state.device.settings)
                if url:
                    cache.register_cache_entry(int(content_id), url, 'auto')
    except Exception as ex:
        print('[play] auto-cache registration failed:', ex)
    
    return msx.empty_response()


@app.post(ENDPOINT + '/position')
async def position(request: Request):
    """Player reports playback position every 30s / on pause / end / close."""
    d = request.state.device
    try:
        body = await request.json()
        cid = int(body.get('cid'))
        pos = int(body.get('position') or 0)
        dur = int(body.get('duration') or 0)
        season = int(body['season']) if body.get('season') is not None else None
        ep = int(body['ep']) if body.get('ep') is not None else None
        if dur > 0 and pos >= dur * WATCHED_THRESHOLD:
            await mark_watched_once(d, cid, season, ep)
        else:
            await d.kp.highlight(cid, season, ep, pos)
    except Exception as ex:
        print('[position] bad report:', ex)
    return msx.empty_response()


@app.post(ENDPOINT + '/cache/download')
async def cache_download(request: Request):
    """Manual cache download."""
    qp = request.query_params
    content_id = qp.get('content_id')
    season = qp.get('season')
    episode = qp.get('episode')
    
    try:
        result = await request.state.device.kp.get_single_content(content_id)
        if not result:
            return msx.message('Контент не найден')
        
        url = None
        if season and episode:
            # Serial episode
            for s in result.seasons:
                if s.n == int(season):
                    for e in s.episodes:
                        if e.n == int(episode):
                            url, _ = e.pick_video(request.state.device.settings)
                            break
                    break
        elif result.videos:
            # Movie
            url, _ = result.videos[0].pick_video(request.state.device.settings)
        
        if url:
            cache.register_cache_entry(
                int(content_id), url, 'manual',
                int(season) if season else None,
                int(episode) if episode else None
            )
            return msx.message('Добавлено в очередь загрузки')
        else:
            return msx.message('Видео недоступно')
    except Exception as ex:
        print(f'[cache/download] error: {ex}')
        return msx.message('Ошибка кэширования')


@app.post(ENDPOINT + '/toggle_subscription')
async def toggle_subscription(request: Request):
    content_id = request.query_params.get('content_id')
    await request.state.device.kp.toggle_subscription(content_id)
    result = await request.state.device.kp.get_single_content(content_id)
    if request.query_params.get('scope') == 'tile':
        text = 'Добавлено в «Я смотрю»' if result.subscribed else 'Убрано из «Я смотрю»'
        return msx.message(text)
    return msx.update_content(Content.SUBSCRIPTION_BUTTON_ID, result.to_subscription_button())


@app.post(ENDPOINT + '/toggle_watched')
async def toggle_watched_route(request: Request):
    qp = request.query_params
    cid = qp.get('content_id')
    now = qp.get('watched') != '1'
    season = qp.get('season')
    episode = qp.get('episode')
    s = int(season) if season is not None else None
    e = int(episode) if episode is not None else None
    await request.state.device.kp.toggle_watched(cid, s, e)
    row = qp.get('row')
    if row:
        return msx.update_panel(row, {
            'stamp': '{ico:check}' if now else '{ico:blank}',
            'stampColor': 'msx-glass' if now else 'transparent'
        })
    if qp.get('scope') == 'movie':
        result = await request.state.device.kp.get_single_content(cid)
        if result is not None:
            result.watched = now
            return msx.update_content('watched_button', result.to_watched_button())
    return msx.empty_response()


@app.post(ENDPOINT + '/toggle_bookmark')
async def toggle_bookmark(request: Request):
    content_id = request.query_params.get('content_id')
    folder_id = safe_int(request.query_params.get('folder_id'), 1)
    await request.state.device.kp.toggle_bookmark(content_id, folder_id)
    result = await request.state.device.kp.get_single_content(content_id)

    content_folders = await request.state.device.kp.get_content_folders(request.query_params.get('content_id'))
    result.update_bookmarks(content_folders)

    upd = result.to_bookmark_stamp(folder_id)
    return msx.update_panel(str(folder_id), upd)

# Settings


@app.get(ENDPOINT + '/settings/screen')
async def settings_screen(request: Request):
    return msx.settings_screen(screen=True)


@app.get(ENDPOINT + '/settings')
async def settings(request: Request):
    return msx.settings_menu(request.state.device.settings)


@app.get(ENDPOINT + '/settings/menu_entries')
async def menu_entries(request: Request):
    categories = await request.state.device.kp.get_content_categories()
    categories += Category.static_categories()
    for category in categories:
        if category.id in request.state.device.settings.menu_blacklist:
            category.blacklisted = True

    entry = msx.menu_entries_settings_panel(categories)
    return entry

@app.get(ENDPOINT + '/settings/posters')
async def settings_posters(request: Request):
    results = await request.state.device.kp.get_content()
    entry = msx.poster_settings_panel([result.poster for result in results])
    return entry

@app.post(ENDPOINT + '/settings/toggle/{setting}')
async def settings_toggle_proxy(request: Request, setting: str):
    match setting:
        case msx.FOURK_ID:
            await request.state.device.toggle_4k()
            return msx.update_panel(msx.FOURK_ID, msx.stamp(request.state.device.settings.fourk))
        case msx.HDR_ID:
            await request.state.device.toggle_hdr()
            return msx.update_panel(msx.HDR_ID, msx.stamp(request.state.device.settings.hdr))
        case msx.HEVC_ID:
            await request.state.device.toggle_hevc()
            return msx.update_panel(msx.HEVC_ID, msx.stamp(request.state.device.settings.hevc))
        case msx.MIXED_PLAYLIST_ID:
            await request.state.device.toggle_mixed_playlist()
            return msx.update_panel(msx.MIXED_PLAYLIST_ID, msx.stamp(request.state.device.settings.mixed_playlist))
        case msx.SERVER_ID:
            new_label = await request.state.device.toggle_server()
            return msx.update_panel(msx.SERVER_ID, msx.label(new_label))
        case msx.PROXY_ID:
            await request.state.device.toggle_proxy()
            return msx.update_panel(msx.PROXY_ID, msx.stamp(request.state.device.settings.proxy))
        case msx.ALTERNATIVE_PLAYER_ID:
            await request.state.device.toggle_alternative_player()
            return msx.update_panel(msx.ALTERNATIVE_PLAYER_ID, msx.stamp(request.state.device.settings.alternative_player))
        case msx.QUALITY_ID:
            label = request.state.device.settings.cycle_quality()
            request.state.device.update_settings()
            return msx.update_panel(msx.QUALITY_ID, msx.label(label))
        case msx.PROTOCOL_ID:
            label = request.state.device.settings.cycle_protocol()
            request.state.device.update_settings()
            return msx.update_panel(msx.PROTOCOL_ID, msx.label(label))
        case msx.NATIVE_PLAYER_ID:
            request.state.device.settings.toggle_native()
            request.state.device.update_settings()
            return msx.update_panel(msx.NATIVE_PLAYER_ID, msx.stamp(request.state.device.settings.native_player))
        case _:
            return msx.empty_response()


@app.post(ENDPOINT + '/settings/toggle_menu_entry/{menu_entry}')
async def toggle_menu_entry(request: Request, menu_entry :str):
    current_state = request.state.device.toggle_menu_entry(menu_entry)
    update = msx.update_panel(menu_entry, msx.stamp(current_state))
    return update


@app.post(ENDPOINT + '/settings/poster/set/{poster_size}/{poster_proxy}')
async def set_poster_settings(request: Request, poster_size :str, poster_proxy: str):
    request.state.device.set_poster_settings(poster_size, poster_proxy)
    update = msx.restart()
    return update


@app.post(ENDPOINT + '/settings/reset_menu')
async def toggle_menu_entry(request: Request):
    request.state.device.reset_menu()
    return msx.restart()

# Errors

@app.get(ENDPOINT + '/error')
async def error_page(request: Request):
    return msx.handle_exception(error_page=True)

@app.get(ENDPOINT + '/too_old')
async def too_old(request: Request):
    return msx.unsupported_version()

# Browser login (token paste)

@app.get('/login')
async def login_page_redirect(request: Request):
    return RedirectResponse('/login.html', status_code=307)


@app.get('/web/auth')
async def web_auth(request: Request):
    qp = request.query_params
    login_code = (qp.get('login_code') or '').strip()
    token = (qp.get('token') or '').strip()
    refresh = (qp.get('refresh') or '').strip()
    if not login_code or not token:
        return HTMLResponse('<meta charset="utf-8"><h3>Заполни код входа и токен.</h3><a href="/login.html">Назад</a>')
    entry = db.get_device_by_login_code(login_code)
    if entry is None:
        return HTMLResponse('<meta charset="utf-8"><h3>Код входа не найден.</h3><p>На телевизоре открой «Регистрация» — там показан актуальный код входа.</p><a href="/login.html">Назад</a>')
    if not await KinoPub.validate_token(token):
        return HTMLResponse('<meta charset="utf-8"><h3>kino.watch не принял токен.</h3><p>Проверь, что скопировал его из консоли на странице kino.watch, где ты залогинен.</p><a href="/login.html">Назад</a>')
    device = Device(entry)
    device.update_tokens(token, refresh or None)
    return HTMLResponse('<meta charset="utf-8"><h2>Готово! Устройство привязано.</h2><p>Вернись к телевизору — он сам подхватит вход.</p>')


# Web client (TV browser)

def _web_device(request):
    wid = (request.query_params.get('id') or '').strip()
    ua = request.headers.get('user-agent')
    if wid:
        entry = db.get_device_by_id(wid)
        if entry is not None:
            d = Device(entry)
            if d.user_agent is None and ua:
                d.update_user_agent(ua)
            return d
    new_id = 'web-' + secrets.token_hex(8)
    Device.create(new_id)
    d = Device.by_id(new_id)
    if ua:
        d.update_user_agent(ua)
    return d


def _web_bound_or_code(device):
    if device.registered():
        return {'bound': True}
    regs = [e for e in db.get_registered_devices() if e['id'] != device.id]
    if len(regs) == 1 and regs[0].get('token'):
        src = Device(regs[0])
        device.update_tokens(src.token, src.refresh or None)
        return {'bound': True}
    return {'bound': False, 'login_code': device.ensure_login_code()}


def _web_tile(c, ds):
    footer = ''
    if c.media is not None and c.media.season > 0:
        footer = c.media.to_subtitle()
    elif c.year:
        footer = str(c.year)
    return {
        'id': c.id, 'title': c.title, 'year': c.year, 'rating': c.rating,
        'is4k': c.is_4k, 'footer': footer,
        'poster': c.poster.get(device_settings=ds), 'progress': c.progress()
    }


@app.get('/web')
async def web_redirect(request: Request):
    return RedirectResponse('/web.html', status_code=307)


@app.get('/web/api/state')
async def web_state(request: Request):
    d = _web_device(request)
    out = _web_bound_or_code(d)
    out['id'] = d.id
    return JSONResponse(out)


@app.get('/web/api/home')
async def web_home(request: Request):
    d = _web_device(request)
    if not d.registered():
        return JSONResponse({'bound': False, 'login_code': d.ensure_login_code()})
    hist, newest, watching = await asyncio.gather(
        d.kp.get_history(1),
        d.kp.get_content(sort='created-', page=1),
        d.kp.get_watching(subscribed=1),
        return_exceptions=True
    )

    def ok(v):
        return v if isinstance(v, list) else []

    shelves = []
    for title, data in (('Продолжить просмотр', hist), ('Новинки', newest), ('Я смотрю', watching)):
        if ok(data):
            shelves.append({'title': title, 'items': [_web_tile(i, d.settings) for i in ok(data)[:10]]})
    return JSONResponse({'bound': True, 'shelves': shelves})


@app.get('/web/api/item')
async def web_item(request: Request):
    d = _web_device(request)
    if not d.registered():
        return JSONResponse({'bound': False})
    result = await d.kp.get_single_content(request.query_params.get('cid'))
    if result is None:
        return JSONResponse({'error': 'not found'})
    out = {'id': result.id, 'title': result.title, 'plot': result.plot, 'year': result.year,
           'rating': result.rating, 'poster': result.poster.get(device_settings=d.settings), 'is4k': result.is_4k}
    if result.videos:
        out['videos'] = [{'index': i, 'title': v.title or 'Смотреть'} for i, v in enumerate(result.videos)]
    if result.seasons:
        out['seasons'] = [{'n': s.n, 'episodes': [{'n': e.n, 'title': e.title, 'watched': e.watched} for e in s.episodes]}
                          for s in result.seasons]
    return JSONResponse(out)


@app.get('/web/api/stream')
async def web_stream(request: Request):
    d = _web_device(request)
    if not d.registered():
        return JSONResponse({'bound': False})
    qp = request.query_params
    cid = qp.get('cid')
    result = await d.kp.get_single_content(cid)
    if result is None:
        return JSONResponse({'error': 'not found'})
    playable = None
    try:
        if qp.get('season') is not None and qp.get('ep') is not None:
            for s in result.seasons:
                if s.n == int(qp.get('season')):
                    for e in s.episodes:
                        if e.n == int(qp.get('ep')):
                            playable = e
                            break
                    break
        elif result.videos:
            playable = result.videos[int(qp.get('video', 0))]
    except Exception:
        playable = None
    if playable is None:
        return JSONResponse({'error': 'episode not found'})
    url, best = playable.pick_video(d.settings)
    if not url:
        return JSONResponse({'error': 'no video'})
    return JSONResponse({'url': url, 'quality': best.get('quality'), 'title': playable.player_title()})


# Proxy

@app.get(ENDPOINT + '/proxy')
async def proxy_req(request: Request):
    url = request.query_params.get('url')
    try:
        proxy.check_url(url)
        real_ip = extract_real_ip(request)
        
        # Try cache first (for .ts segments)
        if url.endswith('.ts'):
            code, content_type, contents = await cache.get_cached_or_stream(url, real_ip=real_ip)
        else:
            # .m3u8 playlists: always fetch fresh (they're small and change)
            code, content_type, contents = await proxy.get(url, real_ip=real_ip)
    except Exception as e:
        print(f'[proxy] error: {e}')
        return Response(status_code=403)
    return Response(contents, code, media_type=content_type)


# Static folders

app.mount('/player/', StaticFiles(directory='player', html=True), name='player')
app.mount("/", StaticFiles(directory="pages", html=True), name="pages")


if __name__ == '__main__':
    uvicorn.run(app, host='0.0.0.0', port=int(config.PORT))
