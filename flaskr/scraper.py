#adds tournaments to the database from leaguepedia's cargo api (lol.fandom.com/api.php)
#the match history pages it used to read are now behind a cloudflare check, the api isn't
#run from the project root:
#  python -m flaskr.scraper 2026            add the 2026 tournaments that aren't in the database yet
#  python -m flaskr.scraper 2025 --fill     also add games missing from tournaments already in it
#  python -m flaskr.scraper 2026 --dry-run  show what would be added without writing anything
#then run python -m flaskr.draftorder and python -m flaskr.logos for the new games
#(the hint data for them, flaskr/hintdata.py, is filled automatically)
import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

#works both as python -m flaskr.scraper and python flaskr/scraper.py
try:
    from .tournaments import STAGES, overview_page, tournament_urls
except ImportError:
    from tournaments import STAGES, overview_page, tournament_urls

API = 'https://lol.fandom.com/api.php'
HEADERS = {'User-Agent': 'lol-draftle scraper (fan project)'}
ROOT = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.environ.get('DATABASE', os.path.join(os.path.dirname(ROOT), 'test.db'))
ROLES = ('Top', 'Jungle', 'Mid', 'Bot', 'Support')
PAGE_SIZE = 500


def normalize(champ):
    """the champion names in the database: 'Kai'Sa' -> 'kaisa', 'Nunu & Willump' -> 'nunu&willump', missing -> 'none'"""
    champ = (champ or '').strip()
    return champ.replace(' ', '').replace('.', '').replace("'", '').lower() if champ else 'none'


def cargo(**params):
    """every row of a cargo query, a page at a time, waiting out leaguepedia's rate limit"""
    rows = []
    while True:
        query = dict(params, action='cargoquery', format='json', limit=PAGE_SIZE, offset=len(rows))
        url = f'{API}?{urllib.parse.urlencode(query)}'
        for attempt in range(6):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=30) as res:
                    data = json.loads(res.read())
            except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as e:
                data = {'error': {'info': str(e)}}
            if 'cargoquery' in data:
                break
            wait = 15 * (attempt + 1)
            print(f'  leaguepedia: {data.get("error", {}).get("info", data)!s:.120}, retrying in {wait}s', file=sys.stderr)
            time.sleep(wait)
        else:
            raise RuntimeError('leaguepedia api kept failing')
        batch = [r['title'] for r in data['cargoquery']]
        rows += batch
        if len(batch) < PAGE_SIZE:
            return rows
        time.sleep(1)


def page_filter(url):
    """the cargo where clause for a tournament's leaguepedia url.
    normal urls name the overview page, the old OGN ones are a match history query (tournament name + start date)"""
    page = overview_page(url)
    if page:
        return f'SG.OverviewPage="{page}"'
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    name = query['MHG[tournament]'][0]
    pages = [r['page'] for r in cargo(tables='Tournaments', fields='OverviewPage=page', where=f'Name="{name}"')]
    where = '(' + ' OR '.join(f'SG.OverviewPage="{p}"' for p in pages or [name]) + ')'
    if 'MHG[startdate]' in query:
        where += f' AND SG.DateTime_UTC >= "{query["MHG[startdate]"][0]}"'
    return where


def stage(match_id, overview):
    """'LCK/2025 Season/Cup_Playoffs Round 1_3' -> 'Playoffs Round 1'"""
    rest = match_id[len(overview) + 1:] if match_id.startswith(overview + '_') else match_id
    return re.sub(r'_\d+$', '', rest)


def fetch_games(name, url):
    """every game of a tournament, oldest first, in the database's format"""
    where = page_filter(url)
    games = cargo(
        tables='ScoreboardGames=SG,MatchScheduleGame=MSG', join_on='SG.GameId=MSG.GameId',
        fields='SG.GameId=gid,SG.OverviewPage=page,SG.MatchId=mid,SG.DateTime_UTC=dt,SG.Team1=blue,SG.Team2=red,'
               'SG.Team1Bans=bluebans,SG.Team2Bans=redbans,SG.VOD=sgvod,MSG.VodPB=vodpb,MSG.Vod=vod,'
               'MSG.VodGameStart=vodstart',
        where=where, order_by='SG.DateTime_UTC,SG.GameId')
    allowed = STAGES.get(name)
    if allowed:
        games = [g for g in games if re.fullmatch(allowed, stage(g['mid'], g['page']))]
    if not games:
        return []
    players = cargo(
        tables='ScoreboardPlayers=SP,ScoreboardGames=SG', join_on='SP.GameId=SG.GameId',
        fields='SP.GameId=gid,SP.Side=side,SP.Role=role,SP.Champion=champ,SP.Link=link',
        where=where)
    by_game = {}
    for p in players:
        by_game.setdefault(p['gid'], {})[(p['side'], p['role'])] = p
    out = []
    for g in games:
        sides = {}
        for side, bans in (('1', g['bluebans']), ('2', g['redbans'])):
            picks = [by_game.get(g['gid'], {}).get((side, role)) for role in ROLES]
            if not all(picks):
                print(f'  {name}: {g["gid"]} has no full {"blue" if side == "1" else "red"} roster, skipped', file=sys.stderr)
                break
            ban_list = [normalize(b) for b in (bans or '').split(',')][:5]
            sides[side] = ([normalize(p['champ']) for p in picks] + (ban_list + ['none'] * 5)[:5]
                           + [p['link'] for p in picks])
        else:
            #the match history's vod link (which starts at the draft) like the old scrape, then the other ones
            vod = next((v.strip() for v in (g['sgvod'], g['vodpb'], g['vodstart'], g['vod']) if v and v.strip()), '0')
            out.append({'gid': g['gid'], 'blue': g['blue'], 'red': g['red'], 'vod': vod,
                        'blue_row': sides['1'], 'red_row': sides['2']})
    return out


def draft_key(blue_champs, red_champs):
    return frozenset(blue_champs), frozenset(red_champs)


def existing_drafts(conn, tournament):
    """the drafts already in the database for a tournament, to skip games it already has"""
    return {draft_key(r[0:5], r[5:10]) for r in conn.execute(
        'SELECT b.top, b.jg, b.mid, b.adc, b.sup, r.top, r.jg, r.mid, r.adc, r.sup FROM game g '
        'JOIN blueTeam b ON b.id = g.id JOIN redTeam r ON r.id = g.id WHERE g.tournament = ?', (tournament,))}


def known_spellings(conn):
    """team and player names already in the database, keyed in lower case.
    leaguepedia's api sometimes capitalizes a name differently from the old scrape ('Dplus Kia' vs 'Dplus KIA',
    'Imp' vs 'imp'), and two spellings of one team would show up as two teams in the guess list"""
    names = {}
    #oldest first so the most recent spelling wins where the database already has several
    rows = conn.execute(
        'SELECT g.blue, g.red, b.topPlayer, b.jgPlayer, b.midPlayer, b.adcPlayer, b.supPlayer, '
        'r.topPlayer, r.jgPlayer, r.midPlayer, r.adcPlayer, r.supPlayer FROM game g '
        'JOIN blueTeam b ON b.id = g.id JOIN redTeam r ON r.id = g.id ORDER BY g.id')
    for row in rows:
        for name in row:
            if name:
                names[name.lower()] = name
    return names


def respell(game, names):
    """use the database's spelling of any team or player it already has"""
    same = lambda name: names.get(name.lower(), name)
    game['blue'], game['red'] = same(game['blue']), same(game['red'])
    for row in (game['blue_row'], game['red_row']):
        row[10:] = [same(p) for p in row[10:]]
    return game


def insert(conn, tournament, games, next_id):
    side_sql = ('INSERT INTO {}(id, top, jg, mid, adc, sup, ban1, ban2, ban3, ban4, ban5, '
                'topPlayer, jgPlayer, midPlayer, adcPlayer, supPlayer) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)')
    for offset, g in enumerate(games):
        gid = next_id + offset
        conn.execute('INSERT INTO game(id, tournament, red, blue, vod) VALUES (?, ?, ?, ?, ?)',
                     (gid, tournament, g['red'], g['blue'], g['vod']))
        conn.execute(side_sql.format('blueTeam'), (gid, *g['blue_row']))
        conn.execute(side_sql.format('redTeam'), (gid, *g['red_row']))
    return next_id + len(games)


def add_matches_for_year(start_year, end_year, fill=False, dry_run=False, only=None):
    """Add the tournaments of these years that aren't in the database.
    fill: also add games missing from tournaments that are (matched on each side's five champions).
    only: just these tournament names."""
    conn = sqlite3.connect(DATABASE)
    have = {r[0] for r in conn.execute('SELECT DISTINCT tournament FROM game')}
    next_id = (conn.execute('SELECT MAX(id) FROM game').fetchone()[0] or 0) + 1
    names = known_spellings(conn)
    added, touched = 0, set()
    for name, url in tournament_urls(start_year, end_year).items():
        if only and name not in only:
            continue
        if name in have and not fill:
            continue
        try:
            games = fetch_games(name, url)
        except RuntimeError as e:
            print(f'{name}: {e}, skipped')
            continue
        known = existing_drafts(conn, name)
        new = [respell(g, names) for g in games if draft_key(g['blue_row'][:5], g['red_row'][:5]) not in known]
        status = 'new tournament' if name not in have else f'{len(games) - len(new)} already in the database'
        print(f'{name}: {len(games)} games on leaguepedia, {status}, adding {len(new)}')
        if new and not dry_run:
            with conn:
                next_id = insert(conn, name, new, next_id)
            touched.add(name)
        added += len(new)
        time.sleep(2)
    print(f'done: {"would add" if dry_run else "added"} {added} games')
    if touched:
        #the hint data (post-game stats, player nationality and debut) for the new games
        try:
            from . import hintdata
        except ImportError:
            import hintdata
        hintdata.fill_stats(conn, touched)
        hintdata.fill_players(conn)
    conn.close()
    return added


def main(argv=None):
    parser = argparse.ArgumentParser(description='Add tournaments from Leaguepedia to the database.')
    parser.add_argument('start_year', type=int)
    parser.add_argument('end_year', type=int, nargs='?')
    parser.add_argument('--fill', action='store_true', help='also add games missing from tournaments already in the database')
    parser.add_argument('--dry-run', action='store_true', help="show what would be added, don't write")
    parser.add_argument('--only', action='append', help='only this tournament name, e.g. "2026 LCK Cup Playoffs" (repeatable)')
    args = parser.parse_args(argv)
    add_matches_for_year(args.start_year, args.end_year or args.start_year, args.fill, args.dry_run, args.only)


if __name__ == '__main__':
    main()
