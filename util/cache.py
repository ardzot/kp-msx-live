"""Video cache: transparent HLS segment caching + manual offline downloads."""
import os
import time
import hashlib
import asyncio
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
import aiofiles

# Avoid circular import: import db_sqlite directly
from util import db_sqlite

CACHE_DIR = Path('/opt/kp-msx/video_cache')
AUTO_CACHE_MAX_GB = 20
MANUAL_CACHE_MAX_GB = 20
AUTO_TTL = 48 * 3600  # 48 hours
MANUAL_TTL = 30 * 24 * 3600  # 30 days


def init_cache():
    """Create cache directory if missing."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def url_to_filename(url: str) -> str:
    """Convert URL to safe filesystem name (hash-based)."""
    parsed = urlparse(url)
    path_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
    ext = Path(parsed.path).suffix or '.bin'
    return f"{path_hash}{ext}"


def get_cache_entry(url: str):
    """Get cache entry by video URL, update last_access."""
    conn = db_sqlite.connection
    row = conn.execute('SELECT * FROM video_cache WHERE video_url = ?', (url,)).fetchone()
    if row is None:
        return None
    entry = dict(row)
    # touch last_access
    conn.execute('UPDATE video_cache SET last_access = ? WHERE id = ?', (int(time.time()), entry['id']))
    return entry


def register_cache_entry(content_id: int, video_url: str, cache_type: str, season: int = None, episode: int = None):
    """Register video for caching (auto or manual)."""
    conn = db_sqlite.connection
    existing = conn.execute('SELECT id FROM video_cache WHERE video_url = ?', (video_url,)).fetchone()
    if existing:
        return existing['id']
    
    file_path = str(CACHE_DIR / url_to_filename(video_url))
    now = int(time.time())
    conn.execute('''
        INSERT INTO video_cache (content_id, season, episode, video_url, file_path, cache_type, 
                                 download_complete, last_access, created_at, size_bytes)
        VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, 0)
    ''', (content_id, season, episode, video_url, file_path, cache_type, now, now))
    return conn.execute('SELECT last_insert_rowid()').fetchone()[0]


async def get_cached_or_stream(url: str, real_ip: str = None):
    """
    Returns (status, content_type, content_bytes) from cache or upstream.
    If not cached, downloads to cache while streaming to client.
    """
    entry = get_cache_entry(url)
    
    # Already cached and complete
    if entry and entry['download_complete'] and os.path.exists(entry['file_path']):
        async with aiofiles.open(entry['file_path'], 'rb') as f:
            content = await f.read()
        return 200, 'application/octet-stream', content
    
    # Not cached or incomplete: stream from upstream
    headers = {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36',
        'Accept-Encoding': 'br'
    }
    if real_ip:
        headers['X-Real-Ip'] = real_ip
    
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as session:
        async with session.get(url) as response:
            content = await response.read()
            content_type = response.headers.get('content-type', 'application/octet-stream')
            
            # Cache .ts segments only (not .m3u8 playlists)
            if entry and url.endswith('.ts'):
                try:
                    async with aiofiles.open(entry['file_path'], 'wb') as f:
                        await f.write(content)
                    db_sqlite.connection.execute(
                        'UPDATE video_cache SET download_complete = 1, size_bytes = ? WHERE id = ?',
                        (len(content), entry['id'])
                    )
                except Exception as e:
                    print(f'[cache] write failed for {url}: {e}')
            
            return response.status, content_type, content


def cleanup_cache():
    """Remove expired entries and enforce size limits (LRU)."""
    conn = db_sqlite.connection
    now = int(time.time())
    
    # Remove expired auto cache (48h)
    expired_auto = conn.execute('''
        SELECT id, file_path FROM video_cache 
        WHERE cache_type = 'auto' AND (? - last_access) > ?
    ''', (now, AUTO_TTL)).fetchall()
    
    for row in expired_auto:
        try:
            if os.path.exists(row['file_path']):
                os.remove(row['file_path'])
        except Exception:
            pass
        conn.execute('DELETE FROM video_cache WHERE id = ?', (row['id'],))
    
    # Remove expired manual cache (30d)
    expired_manual = conn.execute('''
        SELECT id, file_path FROM video_cache 
        WHERE cache_type = 'manual' AND (? - created_at) > ?
    ''', (now, MANUAL_TTL)).fetchall()
    
    for row in expired_manual:
        try:
            if os.path.exists(row['file_path']):
                os.remove(row['file_path'])
        except Exception:
            pass
        conn.execute('DELETE FROM video_cache WHERE id = ?', (row['id'],))
    
    # Enforce size limits (LRU)
    for cache_type, max_gb in [('auto', AUTO_CACHE_MAX_GB), ('manual', MANUAL_CACHE_MAX_GB)]:
        total_size = conn.execute(
            'SELECT COALESCE(SUM(size_bytes), 0) FROM video_cache WHERE cache_type = ?',
            (cache_type,)
        ).fetchone()[0]
        
        max_bytes = max_gb * 1024 ** 3
        if total_size > max_bytes:
            to_delete = conn.execute('''
                SELECT id, file_path, size_bytes FROM video_cache 
                WHERE cache_type = ? 
                ORDER BY last_access ASC
            ''', (cache_type,)).fetchall()
            
            removed = 0
            for row in to_delete:
                try:
                    if os.path.exists(row['file_path']):
                        os.remove(row['file_path'])
                except Exception:
                    pass
                conn.execute('DELETE FROM video_cache WHERE id = ?', (row['id'],))
                removed += row['size_bytes']
                if total_size - removed < max_bytes * 0.9:  # 10% headroom
                    break


def get_cache_stats():
    """Return cache statistics."""
    conn = db_sqlite.connection
    auto = conn.execute(
        'SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM video_cache WHERE cache_type = "auto"'
    ).fetchone()
    manual = conn.execute(
        'SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM video_cache WHERE cache_type = "manual"'
    ).fetchone()
    return {
        'auto': {'count': auto[0], 'size_gb': round(auto[1] / 1024**3, 2)},
        'manual': {'count': manual[0], 'size_gb': round(manual[1] / 1024**3, 2)}
    }
