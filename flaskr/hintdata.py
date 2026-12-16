#fills the data behind the hints from leaguepedia's cargo api:
#  gameStats  - each game's post-game scoreboard (length, kills, gold, towers, dragons, barons, winner)
#  playerInfo - each player's nationality and debut year (first pro game leaguepedia has a scoreboard for)
#run from the project root after scraping (the scraper also runs it for the games it adds):
#  python -m flaskr.hintdata            fill whatever is missing
#  python -m flaskr.hintdata --refresh  look every player up again (e.g. after leaguepedia fixes a country)
import argparse
import sqlite3
import sys
import time

#works both as python -m flaskr.hintdata and python flaskr/hintdata.py
try:
    from .scraper import DATABASE, cargo, draft_key, normalize, page_filter
    from .tournaments import tournament_urls
except ImportError:
    from scraper import DATABASE, cargo, draft_key, normalize, page_filter
    from tournaments import tournament_urls

BATCH = 40  # names per query, keeps the url well under the api's length limit
SIDE_FIELDS = ('kills', 'gold', 'towers', 'dragons', 'barons')
#the scoreboard fields added to a ScoreboardGames (SG) query, also used by the scraper
SG_STAT_FIELDS = ('SG.Gamelength=len,SG.Gamelength_Number=lennum,SG.Winner=win,SG.Team1Picks=p1,SG.Team2Picks=p2,'
                  + ','.join(f'SG.Team{n}{f.capitalize()}={f}{n}' for f in SIDE_FIELDS for n in (1, 2)))
STAT_COLUMNS = ('length', 'winner') + tuple(f'{side}{f.capitalize()}' for f in SIDE_FIELDS for side in ('blue', 'red'))


def create_tables(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS playerInfo (name TEXT PRIMARY KEY, country TEXT, debut INTEGER)')
    conn.execute('CREATE TABLE IF NOT EXISTS gameStats (id INTEGER PRIMARY KEY, length TEXT, winner TEXT, '
                 + ', '.join(f'{c} INTEGER' for c in STAT_COLUMNS[2:]) + ')')


def _int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def stats_row(game, swapped=False):
    """a ScoreboardGames row -> {column: value} with team 1 as blue (or red when swapped)"""
    blue, red = ('2', '1') if swapped else ('1', '2')
    winner = {blue: 'blue', red: 'red'}.get((game.get('win') or '').strip())
    out = {'length': (game.get('len') or '').strip() or None, 'winner': winner}
    for f in SIDE_FIELDS:
        out[f'blue{f.capitalize()}'] = _int(game.get(f'{f}{blue}'))
        out[f'red{f.capitalize()}'] = _int(game.get(f'{f}{red}'))
    return out


def save_stats(conn, game_id, stats):
    cols = ('id',) + STAT_COLUMNS
    conn.execute(f'INSERT OR REPLACE INTO gameStats({", ".join(cols)}) VALUES ({", ".join("?" * len(cols))})',
                 (game_id, *(stats[c] for c in STAT_COLUMNS)))


def picks_key(game):
    return draft_key([normalize(c) for c in (game['p1'] or '').split(',')],
                     [normalize(c) for c in (game['p2'] or '').split(',')])


def fill_stats(conn, tournaments=None):
    """stats for every game that has none, matched to leaguepedia's games by the two drafts"""
    create_tables(conn)
    todo = {}
    for gid, tournament, *champs in conn.execute(
            'SELECT g.id, g.tournament, b.top, b.jg, b.mid, b.adc, b.sup, r.top, r.jg, r.mid, r.adc, r.sup FROM game g '
            'JOIN blueTeam b ON b.id = g.id JOIN redTeam r ON r.id = g.id '
            'WHERE g.id NOT IN (SELECT id FROM gameStats)'):
        if tournaments is None or tournament in tournaments:
            todo.setdefault(tournament, {})[draft_key(champs[:5], champs[5:])] = gid
    if not todo:
        print('game stats: nothing to fill')
        return 0
    years = [int(t.split(' ')[0]) for t in todo]
    urls = tournament_urls(min(years), max(years))
    filled = 0
    for tournament, drafts in sorted(todo.items()):
        if tournament not in urls:
            print(f'  {tournament}: no leaguepedia page known, {len(drafts)} games skipped')
            continue
        try:
            games = cargo(tables='ScoreboardGames=SG', fields='SG.GameId=gid,' + SG_STAT_FIELDS,
                          where=page_filter(urls[tournament]))
        except RuntimeError as e:
            print(f'  {tournament}: {e}, skipped')
            continue
        #a remake can share a draft with the real game, the longer one is the real one
        games.sort(key=lambda g: float(g.get('lennum') or 0))
        found = {}
        for g in games:
            key = picks_key(g)
            if key in drafts:
                found[drafts[key]] = stats_row(g)
            elif key[::-1] in drafts:
                found[drafts[key[::-1]]] = stats_row(g, swapped=True)
        with conn:
            for game_id, stats in found.items():
                save_stats(conn, game_id, stats)
        filled += len(found)
        missing = len(drafts) - len(found)
        print(f'  {tournament}: {len(found)} games' + (f', {missing} not matched' if missing else ''))
        time.sleep(1)
    print(f'game stats: filled {filled}')
    return filled


def db_players(conn):
    """every player name in the database -> the first year they appear in it"""
    first = {}
    for side in ('blueTeam', 'redTeam'):
        for tournament, *names in conn.execute(
                f'SELECT g.tournament, t.topPlayer, t.jgPlayer, t.midPlayer, t.adcPlayer, t.supPlayer '
                f'FROM game g JOIN {side} t ON t.id = g.id'):
            year = int(tournament.split(' ')[0])
            for name in names:
                if name:
                    first[name] = min(year, first.get(name, year))
    return first


def _or(field, values):
    return ' OR '.join(f'{field}="{v}"' for v in values)


def lookup_players(names):
    """name -> (country, debut year) from leaguepedia, following renames through PlayerRedirects"""
    names = [n for n in names if '"' not in n]
    page_of = {}
    for i in range(0, len(names), BATCH):
        for r in cargo(tables='PlayerRedirects=PR', fields='PR.AllName=alias,PR.OverviewPage=page',
                       where=_or('PR.AllName', names[i:i + BATCH])):
            page_of[r['alias'].lower()] = r['page']
        time.sleep(1)
    pages = sorted({p for p in page_of.values() if '"' not in p})
    country, debut = {}, {}
    for i in range(0, len(pages), BATCH):
        batch = pages[i:i + BATCH]
        for r in cargo(tables='Players=P', fields='P.OverviewPage=page,P.Country=country',
                       where=_or('P.OverviewPage', batch)):
            country[r['page'].lower()] = r['country'] or None
        time.sleep(1)
        #every name the player has played under counts, so a renamed player keeps their real debut
        for r in cargo(tables='ScoreboardPlayers=SP,PlayerRedirects=PR', join_on='SP.Link=PR.AllName',
                       fields='PR.OverviewPage=page,MIN(SP.DateTime_UTC)=first',
                       where=_or('PR.OverviewPage', batch), group_by='PR.OverviewPage'):
            if r.get('first'):
                debut[r['page'].lower()] = int(r['first'][:4])
        time.sleep(1)
    out = {}
    for name in names:
        page = (page_of.get(name.lower()) or '').lower()
        out[name] = (country.get(page), debut.get(page))
    return out


def fill_players(conn, refresh=False):
    """nationality and debut year for every player without them"""
    create_tables(conn)
    first_seen = db_players(conn)
    have = {r[0] for r in conn.execute('SELECT name FROM playerInfo')}
    todo = sorted(first_seen if refresh else set(first_seen) - have)
    if not todo:
        print('players: nothing to fill')
        return 0
    print(f'players: looking up {len(todo)}')
    found = lookup_players(todo)
    with conn:
        for name in todo:
            country, debut = found.get(name, (None, None))
            #leaguepedia's scoreboards don't go back to everyone's first game, the database itself is a floor
            debut = min(d for d in (debut, first_seen[name]) if d)
            conn.execute('INSERT OR REPLACE INTO playerInfo(name, country, debut) VALUES (?, ?, ?)',
                         (name, country, debut))
    no_country = [n for n in todo if not found.get(n, (None,))[0]]
    print(f'players: filled {len(todo)}, {len(no_country)} without a country on leaguepedia')
    for name in no_country:
        print('  ' + name)
    return len(todo)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Fill the hint data (game stats, player nationality and debut).')
    parser.add_argument('--refresh', action='store_true', help='look every player up again')
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    conn = sqlite3.connect(DATABASE)
    fill_stats(conn)
    fill_players(conn, refresh=args.refresh)
    conn.close()


if __name__ == '__main__':
    main()
