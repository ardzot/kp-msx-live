#!/usr/bin/env python3
"""Periodic cache cleanup cron job."""
import sys
import os

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from util import cache

if __name__ == '__main__':
    print('[cache-cleanup] Starting cleanup...')
    cache.cleanup_cache()
    stats = cache.get_cache_stats()
    print(f'[cache-cleanup] Done. Stats: {stats}')
