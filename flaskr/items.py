#downloads the icon of every item in the post-game data (playerStats) from leaguepedia into static/images/items/
#run from the project root after python -m flaskr.hintdata: python -m flaskr.items
#files that already exist are skipped, so it is safe to run again
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse

from .game import team_slug
from .logos import API, BATCH, DATABASE, ROOT, extension, get

ITEMS_DIR = os.path.join(ROOT, 'static', 'images', 'items')
ICON_SIZE = 64  # px, shown at 24px


def item_names():
    conn = sqlite3.connect(DATABASE)
    names = set()
    for items, trinket in conn.execute('SELECT items, trinket FROM playerStats'):
        names.update(i for i in (items or '').split(';') + [trinket] if i)
    conn.close()
    return sorted(names)


def spelling(item):
    """the scoreboards' spelling -> the icon's, 'Spear Of Shojin' -> 'Spear of Shojin', 'X (Item)' -> 'X'"""
    item = re.sub(r'\s*\(Item\)$', '', item)
    return re.sub(r' (Of|The|And) ', lambda m: f' {m.group(1).lower()} ', item)


#leaguepedia names most item icons 'ItemSquare<item>.png' (removed items included), a few only '<item>.png'
ICON_TITLES = (lambda item: f'File:ItemSquare{spelling(item)}.png', lambda item: f'File:{spelling(item)}.png')


def icon_urls(items):
    """item name -> image url, trying each of ICON_TITLES for the items not found yet"""
    found = {}
    for title in ICON_TITLES:
        found.update(_icon_urls([i for i in items if i not in found], title))
    return found


def _icon_urls(items, title_of):
    found = {}
    for i in range(0, len(items), BATCH):
        batch = items[i:i + BATCH]
        titles = {title_of(item): item for item in batch}
        query = urllib.parse.urlencode({
            'action': 'query', 'prop': 'imageinfo', 'iiprop': 'url', 'iiurlwidth': ICON_SIZE,
            'redirects': 1, 'format': 'json', 'titles': '|'.join(titles),
        })
        data = json.loads(get(f'{API}?{query}'))['query']
        forward = {s['from']: s['to'] for s in data.get('normalized', []) + data.get('redirects', [])}
        images = {p['title']: p['imageinfo'][0].get('thumburl') or p['imageinfo'][0]['url']
                  for p in data['pages'].values() if 'imageinfo' in p}
        for title, item in titles.items():
            seen = set()
            while title in forward and title not in seen:
                seen.add(title)
                title = forward[title]
            if title in images:
                found[item] = images[title]
        time.sleep(1)
    return found


def main():
    os.makedirs(ITEMS_DIR, exist_ok=True)
    items = item_names()
    have = {name.rsplit('.', 1)[0] for name in os.listdir(ITEMS_DIR)}
    todo = [i for i in items if team_slug(i) not in have]
    print(f'{len(items)} items, {len(items) - len(todo)} icons already downloaded')
    if not todo:
        return
    urls = icon_urls(todo)
    for n, item in enumerate(sorted(urls), 1):
        try:
            image = get(urls[item])
            with open(os.path.join(ITEMS_DIR, team_slug(item) + extension(image)), 'wb') as f:
                f.write(image)
        except OSError as e:
            print(f'  failed {item}: {e}', file=sys.stderr)
        if n % 50 == 0:
            print(f'  {n}/{len(urls)}')
        time.sleep(0.2)
    missing = sorted(set(todo) - set(urls))
    print(f'downloaded {len(urls)}, no icon found for {len(missing)}')
    for item in missing:
        print('  ' + item)


if __name__ == '__main__':
    main()
