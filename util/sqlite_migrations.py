migrations = [
    # 0: initial schema (keep original field names for compatibility)
    """
    CREATE TABLE IF NOT EXISTS devices (
        id TEXT PRIMARY KEY,
        code TEXT,
        refresh TEXT,
        token TEXT,
        settings TEXT,
        user_agent TEXT
    );
    CREATE TABLE IF NOT EXISTS domains (domain TEXT PRIMARY KEY);
    """,
    # 1: video cache
    """
    CREATE TABLE IF NOT EXISTS video_cache (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER NOT NULL,
        season INTEGER,
        episode INTEGER,
        video_url TEXT NOT NULL UNIQUE,
        file_path TEXT NOT NULL,
        size_bytes INTEGER DEFAULT 0,
        cache_type TEXT CHECK(cache_type IN ('auto','manual')) NOT NULL,
        download_complete INTEGER DEFAULT 0,
        last_access INTEGER NOT NULL,
        created_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_cache_access ON video_cache(cache_type, last_access);
    CREATE INDEX IF NOT EXISTS idx_cache_content ON video_cache(content_id, season, episode);
    CREATE INDEX IF NOT EXISTS idx_cache_url ON video_cache(video_url);
    """
]


def get_migrations():
    return migrations
