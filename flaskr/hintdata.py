#fills the data behind the hints from leaguepedia's cargo api:
#  gameStats   - each game's post-game team totals (length, winner, kills, gold, towers, dragons, barons, ...)
#  playerStats - each player's line on the post-game screen (k/d/a, gold, cs, damage, vision, items)
#  playerInfo  - each player's nationalities (',' separated) and debut year (first top-league split, see TIER1_LEAGUES)
#run from the project root after scraping (the scraper also runs it for the games it adds):
#  python -m flaskr.hintdata            fill whatever is missing
#  python -m flaskr.hintdata --refresh  look every player up again (e.g. after leaguepedia fixes a country)
#then python -m flaskr.items downloads the icons of any new items
import argparse
import re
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
#team totals: our name -> leaguepedia's ScoreboardGames field (Team1<field> / Team2<field>).
#older games are missing some (no voidgrubs before 2024, no kills or gold for most 2013-15 games), those are NULL
SIDE_FIELDS = {'kills': 'Kills', 'gold': 'Gold', 'towers': 'Towers', 'inhibitors': 'Inhibitors', 'dragons': 'Dragons',
               'elders': 'Elders', 'barons': 'Barons', 'heralds': 'RiftHeralds', 'voidgrubs': 'VoidGrubs',
               'atakhans': 'Atakhans'}
SG_STAT_FIELDS = ('SG.Gamelength=len,SG.Gamelength_Number=lennum,SG.Winner=win,SG.Team1Picks=p1,SG.Team2Picks=p2,'
                  + ','.join(f'SG.Team{n}{lp}={f}{n}' for f, lp in SIDE_FIELDS.items() for n in (1, 2)))
STAT_COLUMNS = ('length', 'winner') + tuple(f'{side}{f.capitalize()}' for f in SIDE_FIELDS for side in ('blue', 'red'))
#each player's line on the post-game screen, from ScoreboardPlayers (SP)
SP_FIELDS = ('SP.GameId=gid,SP.Side=side,SP.Role=role,SP.Kills=kills,SP.Deaths=deaths,SP.Assists=assists,SP.Gold=gold,'
             'SP.CS=cs,SP.DamageToChampions=damage,SP.VisionScore=vision,SP.Items=items,SP.Trinket=trinket')
PLAYER_NUMBERS = ('kills', 'deaths', 'assists', 'gold', 'cs', 'damage', 'vision')
ROLES = ('Top', 'Jungle', 'Mid', 'Bot', 'Support')  # the database's role order
#a player's debut is their first split in a region's top league (or an international event), so academy, tier 2,
#qualifiers / promotion and side cups like Demacia Cup, NEST or KeSPA Cup don't count.
#these are leaguepedia's Tournaments.League names
TIER1_LEAGUES = (
    'LoL Champions Korea', 'LoL The Champions', 'Tencent LoL Pro League', 'LoL EMEA Championship',
    'Europe League Championship Series', 'League of Legends Championship Series',
    'North America League Championship Series', 'League of Legends Championship of The Americas North',
    'League of Legends Championship of The Americas South', 'League of Legends Championship Pacific',
    'LoL Master Series', 'Pacific Championship Series', 'Garena Premier League', 'Vietnam Championship Series',
    'Circuit Brazilian League of Legends', 'LoL Japan League', 'Turkish Championship League', 'LoL Continental League',
    'Oceanic Pro League', 'LoL Circuit Oceania', 'Liga Latinoamerica', 'Liga Latinoamérica Norte',
    'Copa Latinoamérica Sur', 'Copa Latinoamérica Norte',
    'World Championship', 'Mid-Season Invitational', 'First Stand',
)
#players leaguepedia has no nationality for, filled in by hand. only used when leaguepedia has nothing
MANUAL_NATIONALITIES = {
    'BAKA': 'Vietnam',
    'Doran (Choi Hyeon-joon)': 'South Korea',
    'Taeyoon': 'South Korea',
    'Inori': 'Canada',
}
TIER1_WHERE ='(' + ' OR '.join(f'T.League="{league}"' for league in TIER1_LEAGUES) + ') AND T.IsQualifier="0"'


def create_tables(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS playerInfo (name TEXT PRIMARY KEY, country TEXT, debut INTEGER)')
    conn.execute('CREATE TABLE IF NOT EXISTS gameStats (id INTEGER PRIMARY KEY, length TEXT, winner TEXT)')
    #columns added after the table was first made are added to existing databases here
    have = {r[1] for r in conn.execute('PRAGMA table_info(gameStats)')}
    for column in STAT_COLUMNS[2:]:
        if column not in have:
            conn.execute(f'ALTER TABLE gameStats ADD COLUMN {column} INTEGER')
    conn.execute('CREATE TABLE IF NOT EXISTS playerStats (id INTEGER, side TEXT, role INTEGER, '
                 + ', '.join(f'{c} INTEGER' for c in PLAYER_NUMBERS)
                 + ', items TEXT, trinket TEXT, PRIMARY KEY (id, side, role))')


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
    for f in SIDE_FIELDS:  # the query names these <field>1 / <field>2
        out[f'blue{f.capitalize()}'] = _int(game.get(f'{f}{blue}'))
        out[f'red{f.capitalize()}'] = _int(game.get(f'{f}{red}'))
    return out


def save_stats(conn, game_id, stats):
    cols = ('id',) + STAT_COLUMNS
    conn.execute(f'INSERT OR REPLACE INTO gameStats({", ".join(cols)}) VALUES ({", ".join("?" * len(cols))})',
                 (game_id, *(stats[c] for c in STAT_COLUMNS)))


def item_name(name):
    """leaguepedia marks versions of reworked items with a patch range, 'Rod of Ages (0.0 - 12.21)' -> 'Rod of Ages'"""
    return re.sub(r'\s*\([\d. -]+\)$', '', (name or '').strip())


def player_row(p):
    """a ScoreboardPlayers row -> {column: value}, items as 6 ';' separated slots (empty slots kept)"""
    out = {c: _int(p.get(c)) for c in PLAYER_NUMBERS}
    items = [item_name(i) for i in (p.get('items') or '').split(';')]
    out['items'] = ';'.join((items + [''] * 6)[:6]) if any(items) else None
    out['trinket'] = item_name(p.get('trinket')) or None
    return out


def save_players(conn, game_id, players):
    """players: {(side, role index): player_row}"""
    cols = ('id', 'side', 'role') + PLAYER_NUMBERS + ('items', 'trinket')
    for (side, role), row in players.items():
        conn.execute(f'INSERT OR REPLACE INTO playerStats({", ".join(cols)}) VALUES ({", ".join("?" * len(cols))})',
                     (game_id, side, role, *(row[c] for c in cols[3:])))


def picks_key(game):
    return draft_key([normalize(c) for c in (game['p1'] or '').split(',')],
                     [normalize(c) for c in (game['p2'] or '').split(',')])


def match_players(players, swapped):
    """a game's ScoreboardPlayers rows -> {(side, role index): row}, with team 1 as blue (or red when swapped)"""
    sides = {'1': 'red' if swapped else 'blue', '2': 'blue' if swapped else 'red'}
    return {(sides[p['side']], ROLES.index(p['role'])): player_row(p)
            for p in players if p.get('side') in sides and p.get('role') in ROLES}


def fill_stats(conn, tournaments=None):
    """the post-game screen (team totals and every player's line) for every game that doesn't have it yet,
    matched to leaguepedia's games by the two drafts"""
    create_tables(conn)
    todo = {}
    for gid, tournament, *champs in conn.execute(
            'SELECT g.id, g.tournament, b.top, b.jg, b.mid, b.adc, b.sup, r.top, r.jg, r.mid, r.adc, r.sup FROM game g '
            'JOIN blueTeam b ON b.id = g.id JOIN redTeam r ON r.id = g.id '
            'WHERE g.id NOT IN (SELECT id FROM gameStats) OR g.id NOT IN (SELECT id FROM playerStats)'):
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
        where = page_filter(urls[tournament])
        try:
            games = cargo(tables='ScoreboardGames=SG', fields='SG.GameId=gid,' + SG_STAT_FIELDS, where=where)
            time.sleep(1)
            #ScoreboardPlayers has the same OverviewPage / DateTime_UTC fields the page filter uses
            players = cargo(tables='ScoreboardPlayers=SP', fields=SP_FIELDS, where=where.replace('SG.', 'SP.'))
        except RuntimeError as e:
            print(f'  {tournament}: {e}, skipped')
            continue
        by_game = {}
        for p in players:
            by_game.setdefault(p['gid'], []).append(p)
        #a remake can share a draft with the real game, the longer one is the real one
        games.sort(key=lambda g: float(g.get('lennum') or 0))
        found = {}
        for g in games:
            key = picks_key(g)
            for swapped, k in ((False, key), (True, key[::-1])):
                if k in drafts:
                    found[drafts[k]] = (stats_row(g, swapped), match_players(by_game.get(g['gid'], []), swapped))
                    break
        with conn:
            for game_id, (stats, game_players) in found.items():
                save_stats(conn, game_id, stats)
                save_players(conn, game_id, game_players)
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


def nationalities(player):
    """a Players row -> its nationalities, ',' separated ('United States,Poland').
    leaguepedia's Country is where the player was born (Dhokla: India), Nationality is the passport(s) they hold
    (Dhokla: United States). Nationality is only filled in when it differs or there are several, else Country is it"""
    nat = [n.strip() for n in (player.get('nationality') or '').split(',') if n.strip()]
    return ','.join(nat) or (player.get('country') or '').strip() or None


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
        for r in cargo(tables='Players=P', fields='P.OverviewPage=page,P.Country=country,P.Nationality=nationality',
                       where=_or('P.OverviewPage', batch)):
            country[r['page'].lower()] = nationalities(r)
        time.sleep(1)
        #first game in a top league (TIER1_LEAGUES). every name the player has played under counts,
        #so a renamed player keeps their real debut
        for r in cargo(tables='ScoreboardPlayers=SP,PlayerRedirects=PR,Tournaments=T',
                       join_on='SP.Link=PR.AllName,SP.OverviewPage=T.OverviewPage',
                       fields='PR.OverviewPage=page,MIN(SP.DateTime_UTC)=first',
                       where=f'({_or("PR.OverviewPage", batch)}) AND {TIER1_WHERE}', group_by='PR.OverviewPage'):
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
            country = country or MANUAL_NATIONALITIES.get(name)
            #leaguepedia's scoreboards don't go back to everyone's first game, the database itself is a floor
            debut = min(d for d in (debut, first_seen[name]) if d)
            conn.execute('INSERT OR REPLACE INTO playerInfo(name, country, debut) VALUES (?, ?, ?)',
                         (name, country, debut))
    no_country = [n for n in todo if not found.get(n, (None,))[0] and n not in MANUAL_NATIONALITIES]
    print(f'players: filled {len(todo)}, {len(no_country)} without a nationality '
          '(add them to MANUAL_NATIONALITIES in hintdata.py)')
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
