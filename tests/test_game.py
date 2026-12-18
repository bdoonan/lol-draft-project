import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import pytest

from flaskr import create_app, hintdata
from flaskr.game import (
    EPOCH, GAMES, daily_game_id, external_vod_site, flag_code, gold_label, hints_unlocked, parse_tournament,
    side_feedback, team_slug, vod_start, year_feedback, youtube_id
)

ROLES = ('top', 'jg', 'mid', 'adc', 'sup')
DAY = '2025-01-01'
YEARS = range(2013, 2021)
TOURNAMENT_NAMES = {
    'LCK': 'LCK Spring Playoffs', 'OGN': 'OGN Summer Playoffs', 'LPL': 'LPL Spring Playoffs',
    'LEC': 'LEC Summer Playoffs', 'LCS': 'LCS Spring Playoffs', 'LTA_North': 'LTA_North Spring Playoffs',
    'Worlds': 'Worlds', 'MSI': 'MSI', 'First': 'First Stand',
}


def fixture_games():
    """(id, tournament, red, blue): two games per league per year, three teams per league per year"""
    rows = []
    for league, name in TOURNAMENT_NAMES.items():
        for year in YEARS:
            a, b, c = (f'{league}{year}Team{i}' for i in 'ABC')
            rows.append((len(rows), f'{year} {name}', b, a))
            rows.append((len(rows), f'{year} {name}', a, c))
    #a year with worlds but no msi, like 2013, 2014 and 2020 in the real data
    rows.append((len(rows), '2012 Worlds', 'Worlds2012TeamB', 'Worlds2012TeamA'))
    return rows


GAME_ROWS = fixture_games()
#a ScoreboardGames row as the cargo api returns it, team 2 (red) won
STATS_ROW = {'len': '31:04', 'lennum': '31.07', 'win': '2', 'kills1': '4', 'kills2': '21', 'gold1': '50130',
             'gold2': '60508', 'towers1': '3', 'towers2': '8', 'dragons1': '0', 'dragons2': '4', 'barons1': '1',
             'barons2': '', 'p1': 'Ahri', 'p2': 'Ahri'}
#ScoreboardPlayers rows: every player 2/1/3 with 200 cs and 10k gold, blue's top has items, nobody has damage
PLAYER_ROWS = [{'side': side, 'role': role, 'kills': '2', 'deaths': '1', 'assists': '3', 'gold': '10000', 'cs': '200',
                'damage': '', 'vision': '', 'items': "Infinity Edge;;Rod of Ages (0.0 - 12.21)" if (side, role) == ('1', 'Top') else '',
                'trinket': 'Oracle Lens'}
               for side in ('1', '2') for role in ('Top', 'Jungle', 'Mid', 'Bot', 'Support')]


@pytest.fixture
def app(tmp_path):
    path = tmp_path / 'test.db'
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE game(id INT PRIMARY KEY, tournament TEXT, red TEXT, blue TEXT, vod TEXT)')
    cols = ', '.join([f'{r} TEXT' for r in ROLES] + [f'ban{i} TEXT' for i in range(1, 6)] +
                     [f'{r}Player TEXT' for r in ROLES])
    for table in ('blueTeam', 'redTeam'):
        conn.execute(f'CREATE TABLE {table}(id INT, {cols})')
    hintdata.create_tables(conn)
    for gid, tourney, red, blue in GAME_ROWS:
        conn.execute('INSERT INTO game VALUES (?,?,?,?,?)', (gid, tourney, red, blue, '0'))
        for table in ('blueTeam', 'redTeam'):
            conn.execute(f'INSERT INTO {table} VALUES ({",".join("?" * 16)})',
                         (gid, *['ahri'] * 10, *[f'{table}Player{gid}x{i}' for i in range(5)]))
        #every game has post-game stats except game 1, and every player but the supports a nationality
        if gid != 1:
            hintdata.save_stats(conn, gid, hintdata.stats_row(STATS_ROW))
            hintdata.save_players(conn, gid, hintdata.match_players(PLAYER_ROWS, swapped=False))
        for table in ('blueTeam', 'redTeam'):
            for i in range(4):
                #every jungler is a dual national
                country = 'United States,Poland' if i == 1 else 'South Korea'
                conn.execute('INSERT INTO playerInfo VALUES (?, ?, ?)', (f'{table}Player{gid}x{i}', country, 2013))
    conn.commit()
    conn.close()
    return create_app({'TESTING': True, 'SECRET_KEY': 'test', 'DATABASE': str(path), 'FORCE_DAY': DAY})


@pytest.fixture
def client(app):
    return app.test_client()


def answer(app, slug):
    from flaskr.answer import todays_id
    with app.test_request_context():
        gid = todays_id(slug)
    _, tournament, red, blue = GAME_ROWS[gid]
    return {'tournament': tournament, 'year': int(tournament[:4]), 'blue': blue, 'red': red}


def win(client, app, slug):
    a = answer(app, slug)
    if client.post(f'/api/{slug}/guess', json={'year': a['year']}).json['stage'] == 'event':
        client.post(f'/api/{slug}/guess', json={'event': a['tournament']})
    client.post(f'/api/{slug}/guess', json={'team': a['blue'], 'side': 'blue'})
    return client.post(f'/api/{slug}/guess', json={'team': a['red']})


#---------- pure logic ----------
def test_daily_pick_is_deterministic_and_cycles_without_repeats():
    ids = list(range(10))
    day = date(2025, 3, 1)
    assert daily_game_id(ids, day, 'lck') == daily_game_id(list(reversed(ids)), day, 'lck')
    cycle_start = EPOCH + timedelta(days=10 * 7)
    picks = [daily_game_id(ids, cycle_start + timedelta(days=i), 'lck') for i in range(10)]
    assert sorted(picks) == ids
    assert daily_game_id([1, 2], day, 'x', avoid=daily_game_id([1, 2], day, 'x')) != daily_game_id([1, 2], day, 'x')


def test_parse_tournament():
    assert parse_tournament('2019 LCK Spring Playoffs') == (2019, 'LCK', 'Spring Playoffs')
    assert parse_tournament('2019 Worlds') == (2019, 'International', 'Worlds')
    assert parse_tournament('2025 LTA_North Spring Playoffs') == (2025, 'LTA North', 'Spring Playoffs')


def test_feedback():
    assert year_feedback(2020, 2019)[0]['result'] == 'lower'
    assert year_feedback(2018, 2019)[0]['result'] == 'higher'
    assert year_feedback(2019, 2019)[0]['result'] == 'same'
    assert side_feedback('A', 'blue', 'A', 'B')[0]['result'] == 'same'
    assert side_feedback('B', 'blue', 'A', 'B')[0]['result'] == 'inbetween'
    assert side_feedback('C', 'red', 'A', 'B')[0]['result'] == 'notSame'


def test_youtube_links():
    #the url shapes found in the scraped data
    assert youtube_id('https://youtu.be/C8aOmmu9BLQ?si=-Dwz9M2t&t=186') == 'C8aOmmu9BLQ'
    assert vod_start('https://youtu.be/C8aOmmu9BLQ?si=-Dwz9M2t&t=186') == 186
    assert youtube_id('https://www.youtube.com/live/-tucUfEwqpg?feature=share&t=3024') == '-tucUfEwqpg'
    assert vod_start('http://www.youtube.com/watch?v=4I20u64ULxg&t=2m20s') == 140
    assert vod_start('http://www.youtube.com/watch?v=MMbuK7Oq7_c#t=4m52s') == 292
    assert youtube_id('http://www.youtube.com/watch?v=Y_Uq022i2bQ&list=UUvq') == 'Y_Uq022i2bQ'
    assert youtube_id('http://www.twitch.tv/ongamenet/b/1?t=2h') is None
    assert youtube_id('0') is None and youtube_id('') is None
    assert external_vod_site('https://archive.org/download/a/b.mp4') == 'archive.org'
    assert external_vod_site('https://ia800.us.archive.org/a/b.mp4') == 'archive.org'
    assert external_vod_site('https://notarchive.org/x') is None
    assert external_vod_site('0') is None and external_vod_site('http://www.twitch.tv/x') is None


def test_vod_info_checks_youtube_once(app, monkeypatch):
    from flaskr import answer as views
    calls = []

    def fake_status(video_id):
        calls.append(video_id)
        return {'alive': 200, 'dead': 404, 'offline': None}[video_id]

    monkeypatch.setattr(views, '_oembed_status', fake_status)
    monkeypatch.setattr(views, '_vod_alive', {})
    with app.test_request_context():
        vod = views.vod_info('https://youtu.be/alive?t=90')
        assert vod['watch'] == 'https://www.youtube.com/watch?v=alive&t=90s' and vod['start'] == 90
        assert 'youtube-nocookie.com/embed/alive' in vod['embed'] and vod['thumb'].endswith('/alive/hqdefault.jpg')
        views.vod_info('https://youtu.be/alive')
        assert views.vod_info('https://youtu.be/dead') is None
        #youtube unreachable: still shown, and asked again next time
        assert views.vod_info('https://youtu.be/offline') is not None
        views.vod_info('https://youtu.be/offline')
        assert views.vod_info('http://www.twitch.tv/x/b/1') is None and views.vod_info('0') is None
        #other sites that still host old vods are a plain link, without asking youtube
        archive = 'https://archive.org/download/OGNWinter13-14/x.mp4#t=1550'
        assert views.vod_info(archive) == {'watch': archive, 'site': 'archive.org', 'start': 1550}
        assert views.vod_info('https://www.bilibili.com/video/BV1fd4y1K7Ej?p=2')['site'] == 'Bilibili'
        assert views.vod_info('https://game.naver.com/esports/videos/55595')['site'] == 'Naver'
        assert views.vod_info('http://v.qq.com/boke/page/x.html') is None
        assert views.vod_info('http://vods.leaguepedia.com/?p=19291') is None
        assert 'embed' not in views.vod_info(archive) and views.vod_info('https://youtu.be/alive')['site'] == 'YouTube'
    assert calls == ['alive', 'dead', 'offline', 'offline']


#---------- pools ----------
def test_pools(app):
    from flaskr import db
    with app.test_request_context():
        lck = {GAME_ROWS[i][1].split(' ')[1] for i in db.pool('lck')}
        assert lck == {'LCK', 'OGN'}
        assert {GAME_ROWS[i][1].split(' ')[1] for i in db.pool('lcs')} == {'LCS', 'LTA_North'}
        assert set(db.pool('worlds')) < set(db.pool('international'))
        assert db.tournaments('lck', 2015) == ['2015 LCK Spring Playoffs', '2015 OGN Summer Playoffs']
        assert db.tournaments('international', 2015) == ['2015 First Stand', '2015 MSI', '2015 Worlds']
        assert db.tournaments('lcs', 2015) == ['2015 LCS Spring Playoffs', '2015 LTA_North Spring Playoffs']
        assert db.tournaments('worlds', 2015) == ['2015 Worlds']
        assert db.tournament_teams('2015 OGN Summer Playoffs') == [f'OGN2015Team{i}' for i in 'ABC']


def test_international_never_matches_worlds(app):
    for offset in range(60):
        app.config['FORCE_DAY'] = (date(2025, 1, 1) + timedelta(days=offset)).isoformat()
        assert answer(app, 'international') != answer(app, 'worlds')


#---------- pages and api ----------
def test_home_lists_every_game(client):
    html = client.get('/').get_data(as_text=True)
    for g in GAMES:
        assert f'/play/{g["slug"]}' in html
    assert client.get('/play/nope').status_code == 404


def test_play_page_does_not_leak_answer(client, app):
    a = answer(app, 'lck')
    html = client.get('/play/lck').get_data(as_text=True)
    assert 'TeamPlayer' not in html
    assert a['blue'] not in html and a['red'] not in html and a['tournament'] not in html


def test_win_flow_lock_and_other_games_untouched(client, app):
    a = answer(app, 'lpl')
    wrong_year = 2013 if a['year'] != 2013 else 2014
    r = client.post('/api/lpl/guess', json={'year': wrong_year})
    assert r.json['attemptsLeft'] == 4 and 'teams' not in r.json
    #a team guess is rejected while still on the year stage
    assert client.post('/api/lpl/guess', json={'team': a['blue']}).status_code == 400
    r = client.post('/api/lpl/guess', json={'year': a['year']})
    assert r.json['stage'] == 'team' and r.json['year'] == a['year'] and 'blueTeam' not in r.json
    assert all(t.startswith(f'LPL{a["year"]}') for t in r.json['teams'])
    #before a side is found the guess has to say which side it's for
    assert client.post('/api/lpl/guess', json={'team': a['blue']}).status_code == 400
    assert client.post('/api/lpl/guess', json={'team': a['blue'], 'side': 'green'}).status_code == 400
    #the red team guessed for blue is yellow and costs an attempt
    r = client.post('/api/lpl/guess', json={'team': a['red'], 'side': 'blue'})
    assert r.json['guesses'][-1] == {'kind': 'blue', 'cells': [{'text': a['red'], 'result': 'inbetween'}]}
    assert r.json['stage'] == 'team' and r.json['attemptsLeft'] == 3
    r = client.post('/api/lpl/guess', json={'team': a['blue'], 'side': 'blue'})
    assert r.json['stage'] == 'red' and r.json['blueTeam'] == a['blue'] and r.json['attemptsLeft'] == 3
    assert 'redTeam' not in r.json
    #the blue team can't be guessed again for red
    assert client.post('/api/lpl/guess', json={'team': a['blue']}).status_code == 400
    r = client.post('/api/lpl/guess', json={'team': a['red']})
    assert r.json['stage'] == 'won' and r.json['result']['attempts'] == 3
    assert r.json['result']['tournament'] == a['tournament']
    assert client.post('/api/lpl/guess', json={'year': a['year']}).status_code == 409
    #the other games are still open
    assert client.post('/api/lec/guess', json={'year': answer(app, 'lec')['year']}).json['stage'] == 'team'
    home = client.get('/').get_data(as_text=True)
    assert 'Won in 3' in home and 'In progress' in home


def test_requests_that_change_nothing_dont_resend_the_cookie(client, app):
    client.post('/api/lck/guess', json={'year': answer(app, 'lck')['year']})
    #a refused hint and a page view mustn't send a cookie back: one sent alongside a guess would undo the guess
    r = client.post('/api/lck/hint', json={})
    assert r.status_code == 403 and 'Set-Cookie' not in r.headers
    assert 'Set-Cookie' not in client.get('/play/lck').headers


def test_junk_request_bodies_are_rejected_not_crashing(client):
    for body in ['"text"', '[1, 2]', '42', 'null', 'not json', '{"team": {}, "side": []}', '{"year": [2015]}',
                 '{"day": [1]}', '{"event": {"a": 1}}']:
        for endpoint in ('guess', 'hint'):
            r = client.post(f'/api/lck/{endpoint}', data=body, content_type='application/json')
            assert r.status_code < 500, (endpoint, body, r.status_code)


def test_red_side_first(client, app):
    a = answer(app, 'lpl')
    client.post('/api/lpl/guess', json={'year': a['year']})
    r = client.post('/api/lpl/guess', json={'team': a['red'], 'side': 'red'})
    #the rest of the guesses are for blue, whatever side the request says
    assert r.json['stage'] == 'blue' and r.json['redTeam'] == a['red'] and 'blueTeam' not in r.json
    assert r.json['redLogo'] is None
    assert client.post('/api/lpl/guess', json={'team': a['red'], 'side': 'red'}).status_code == 400
    r = client.post('/api/lpl/guess', json={'team': a['blue'], 'side': 'red'})
    assert r.json['guesses'][-1]['kind'] == 'blue'
    assert r.json['stage'] == 'won' and r.json['result']['attempts'] == 1


def test_old_blue_stage_session_becomes_team_stage(client, app):
    a = answer(app, 'lpl')
    with client.session_transaction() as s:
        s['games'] = {'day': DAY, 'lpl': {'stage': 'blue', 'guesses': [a['year'], ['blue', 'X']], 'hints': 0},
                      'lec': {'stage': 'red', 'guesses': [2015, ['blue', 'Y']], 'hints': 0}}
    assert '"stage": "team"' in client.get('/play/lpl').get_data(as_text=True)
    #'red' meant the blue side was found, which is still what it means
    assert '"stage": "red"' in client.get('/play/lec').get_data(as_text=True)


def test_invalid_team_guesses(client, app):
    a = answer(app, 'lck')
    assert client.post('/api/lck/guess', json={'year': 'abc'}).status_code == 400
    client.post('/api/lck/guess', json={'year': a['year']})
    assert client.post('/api/lck/guess', json={'team': a['blue']}).status_code == 400  # still on the event step
    assert client.post('/api/lck/guess', json={'event': '2015 LPL Spring Playoffs'}).status_code == 400
    client.post('/api/lck/guess', json={'event': a['tournament']})
    assert client.post('/api/lck/guess', json={'team': 'LPL2015TeamA'}).status_code == 400
    assert client.post('/api/lck/guess', json={'team': None}).status_code == 400


def test_event_step(client, app):
    a = answer(app, 'international')
    r = client.post('/api/international/guess', json={'year': a['year']})
    assert r.json['stage'] == 'event' and 'teams' not in r.json
    assert {e['text'] for e in r.json['events']} == {'Worlds', 'MSI', 'First Stand'}
    wrong = next(e['value'] for e in r.json['events'] if e['value'] != a['tournament'])
    r = client.post('/api/international/guess', json={'event': wrong})
    assert r.json['guesses'][-1]['cells'][0]['result'] == 'notSame' and r.json['attemptsLeft'] == 4
    r = client.post('/api/international/guess', json={'event': a['tournament']})
    assert r.json['stage'] == 'team' and r.json['event'] == a['tournament'][5:]
    #teams are narrowed to that one tournament
    assert len(r.json['teams']) == 3 and a['blue'] in r.json['teams']
    #the worlds tab only has one event per year, so it goes straight to the teams
    assert client.post('/api/worlds/guess', json={'year': answer(app, 'worlds')['year']}).json['stage'] == 'team'


def test_international_asks_the_event_in_worlds_only_years(app):
    from flaskr import db
    from flaskr import answer as views
    with app.test_request_context():
        #msi is offered even though only worlds happened, so the step isn't skipped
        assert db.tournaments('international', 2012) == ['2012 MSI', '2012 Worlds']
        assert views.next_stage('international', 'year', {'year': 2012}) == 'event'
        #the worlds tab still goes straight to the teams
        assert db.tournaments('worlds', 2012) == ['2012 Worlds']
        assert views.next_stage('worlds', 'year', {'year': 2012}) == 'team'
        #region tabs don't get extra options
        assert db.tournaments('lck', 2015) == ['2015 LCK Spring Playoffs', '2015 OGN Summer Playoffs']


def test_loss_spread_across_steps(client, app):
    a = answer(app, 'lcs')
    wrong_years = [y for y in YEARS if y != a['year']][:2]
    for y in wrong_years:
        client.post('/api/lcs/guess', json={'year': y})
    r = client.post('/api/lcs/guess', json={'year': a['year']})
    wrong_event = next(e['value'] for e in r.json['events'] if e['value'] != a['tournament'])
    client.post('/api/lcs/guess', json={'event': wrong_event})
    r = client.post('/api/lcs/guess', json={'event': a['tournament']})
    other = next(t for t in r.json['teams'] if t not in (a['blue'], a['red']))
    client.post('/api/lcs/guess', json={'team': other, 'side': 'blue'})
    client.post('/api/lcs/guess', json={'team': a['blue'], 'side': 'blue'})
    r = client.post('/api/lcs/guess', json={'team': other})
    assert r.json['stage'] == 'lost' and r.json['attemptsLeft'] == 0


def test_old_both_teams_session_is_restarted(client, app):
    with client.session_transaction() as s:
        s['games'] = {'day': DAY, 'lck': {'stage': 'teams', 'guesses': [2015, ['A', 'B']], 'hints': []}}
    assert '"stage": "year"' in client.get('/play/lck').get_data(as_text=True)


def test_loss_after_five_misses(client, app):
    a = answer(app, 'worlds')
    wrong = [y for y in YEARS if y != a['year']]
    client.post('/api/worlds/guess', json={'year': wrong[0]})
    assert client.post('/api/worlds/guess', json={'year': wrong[0]}).status_code == 400  # repeat is free
    for y in wrong[1:5]:
        r = client.post('/api/worlds/guess', json={'year': y})
    assert r.json['stage'] == 'lost' and r.json['result']['blueTeam'] == a['blue']


def test_hint_helpers():
    assert [hints_unlocked(m) for m in range(6)] == [0, 0, 1, 2, 3, 3]
    assert flag_code('South Korea') == 'kr' and flag_code('Atlantis') is None and flag_code(None) is None
    assert gold_label(62431) == '62.4k' and gold_label(None) == '?'


def test_hints_unlock_in_tiers(client, app):
    wrong = [y for y in YEARS if y != answer(app, 'lec')['year']]
    assert client.post('/api/lec/hint', json={}).status_code == 403
    client.post('/api/lec/guess', json={'year': wrong[0]})
    r = client.post('/api/lec/guess', json={'year': wrong[1]})
    assert r.json['hintsAvailable'] == 1 and r.json['hints'] == {}
    #hint 1: the post-game stats, the old side parameter is ignored
    r = client.post('/api/lec/hint', json={'side': 'blue'})
    assert set(r.json['hints']) == {'stats'} and r.json['hintsUsed'] == 1
    stats = r.json['hints']['stats']
    assert stats['length'] == '31:04' and stats['winner'] == 'red'
    assert stats['blue']['kills'] == 4 and stats['red']['kills'] == 21
    #deaths and assists only come from the player lines
    assert (stats['blue']['deaths'], stats['blue']['assists']) == (5, 15)
    assert stats['blue']['rows']['gold'] == '50.1k' and stats['red']['rows']['towers'] == 8
    assert stats['red']['rows']['barons'] is None and stats['red']['rows']['voidgrubs'] is None
    top = stats['blue']['players'][0]
    assert (top['kills'], top['cs'], top['gold'], top['damage']) == (2, 200, '10.0k', None)
    assert [i and i['name'] for i in top['items']] == ['Infinity Edge', None, 'Rod of Ages', None, None, None]
    assert top['trinket']['name'] == 'Oracle Lens' and stats['red']['players'][0]['items'] == []
    assert 'TeamPlayer' not in str(stats) and 'Team' not in str(stats)
    assert client.post('/api/lec/hint', json={}).status_code == 403
    #hint 2: nationality and debut year of all ten players
    client.post('/api/lec/guess', json={'year': wrong[2]})
    r = client.post('/api/lec/hint', json={})
    assert set(r.json['hints']) == {'stats', 'roster'} and 'TeamPlayer' not in str(r.json['hints'])
    assert r.json['hints']['roster']['blue'][0] == {'countries': [{'name': 'South Korea', 'flag': 'kr'}], 'debut': 2013}
    assert r.json['hints']['roster']['blue'][1]['countries'] == [{'name': 'United States', 'flag': 'us'},
                                                                  {'name': 'Poland', 'flag': 'pl'}]
    assert r.json['hints']['roster']['red'][4] == {'countries': [], 'debut': None}
    #hint 3: one player per side
    client.post('/api/lec/guess', json={'year': wrong[3]})
    r = client.post('/api/lec/hint', json={})
    assert r.json['hints']['names']['blue']['name'].startswith('blueTeamPlayer')
    assert r.json['hints']['names']['red']['name'].startswith('redTeamPlayer')
    assert r.json['hintsUsed'] == 3 and r.json['hintsAvailable'] == 0
    #the hints are kept on reload
    assert '"hintsUsed": 3' in client.get('/play/lec').get_data(as_text=True)
    #misses in one game don't unlock hints in another
    assert client.post('/api/lcs/hint', json={}).status_code == 403


def test_finished_game_shows_every_hint(client, app):
    r = win(client, app, 'lck')
    assert set(r.json['hints']) == {'stats', 'roster', 'names'} and r.json['hintsUsed'] == 0


def test_hints_without_hint_data(client, app):
    """games the hint data hasn't been filled for, or a database without the tables"""
    from flaskr import answer as views, db
    with app.test_request_context():
        game = db.get_game(1)
        assert views.stats_hint(game) is None
        #totals added up from the player lines when leaguepedia has none for the team (most 2013-15 games)
        db.get_db().execute('UPDATE gameStats SET blueKills = NULL, blueGold = NULL WHERE id = 2')
        stats = views.stats_hint(db.get_game(2))
        assert stats['blue']['kills'] == 10 and stats['blue']['rows']['gold'] == '50.0k'
        for table in ('gameStats', 'playerInfo', 'playerStats'):
            db.get_db().execute(f'DROP TABLE {table}')
        assert db.game_stats(2) is None and db.player_info(['x']) == {} and db.player_stats(2) == {}


def test_old_hint_list_session_is_migrated(client, app):
    with client.session_transaction() as s:
        s['games'] = {'day': DAY, 'lck': {'stage': 'year', 'guesses': [], 'hints': ['blue']}}
    html = client.get('/play/lck').get_data(as_text=True)
    assert '"hintsUsed": 1' in html and '"stats"' in html


def test_new_day_resets_every_game(client, app):
    win(client, app, 'lck')
    app.config['FORCE_DAY'] = '2025-01-02'
    assert '"guesses": []' in client.get('/play/lck').get_data(as_text=True)


def test_session_cookie_stays_small(client, app):
    for g in GAMES:
        wrong = [y for y in YEARS if y != answer(app, g['slug'])['year']]
        for y in wrong[:4]:
            client.post(f'/api/{g["slug"]}/guess', json={'year': y})
        win(client, app, g['slug'])
    cookie = client.get_cookie('session')
    assert len(cookie.value) < 4000


def test_logos(client, app, tmp_path, monkeypatch):
    from flaskr import answer as views
    assert team_slug("Anyone's Legend") == 'anyone-s-legend'
    #point the static folder at a temp copy holding one team logo and one league logo
    static = tmp_path / 'static'
    (static / 'images' / 'teams').mkdir(parents=True)
    (static / 'images' / 'leagues').mkdir(parents=True)
    monkeypatch.setattr(views, '_oembed_status', lambda video_id: 404)
    a = answer(app, 'lpl')
    (static / 'images' / 'teams' / f'{team_slug(a["blue"])}.webp').write_bytes(b'x')
    (static / 'images' / 'leagues' / 'lck.png').write_bytes(b'x')
    app.static_folder = str(static)

    home = client.get('/').get_data(as_text=True)
    assert home.count('game-card-logo') == 1 and '/static/images/leagues/lck.png' in home

    client.post('/api/lpl/guess', json={'year': a['year']})
    r = client.post('/api/lpl/guess', json={'team': a['blue'], 'side': 'blue'})
    assert r.json['blueLogo'].endswith(f'{team_slug(a["blue"])}.webp')
    r = client.post('/api/lpl/guess', json={'team': a['red']})
    assert r.json['result']['blueLogo'] and r.json['result']['redLogo'] is None
    assert r.json['result']['vod'] is None  # fixture vods are '0'


def test_draft_order_matching():
    from flaskr.draftorder import match_orders, normalize
    assert normalize("Kai'Sa") == 'kaisa' and normalize('Nunu & Willump') == 'nunu&willump'
    assert normalize('Dr. Mundo') == 'drmundo'
    blue = ['renekton', 'sejuani', 'azir', 'kaisa', 'rakan']  # top, jg, mid, adc, sup
    red = ['aatrox', 'maokai', 'jayce', 'xayah', 'alistar']
    games = [(7, blue, red), (8, ['a', 'b', 'c', 'd', 'e'], ['f', 'g', 'h', 'i', 'j'])]
    row = {'Team1Pick1': 'Sejuani', 'Team1Pick2': "Kai'Sa", 'Team1Pick3': 'Rakan', 'Team1Pick4': 'Azir',
           'Team1Pick5': 'Renekton', 'Team2Pick1': 'Jayce', 'Team2Pick2': 'Xayah', 'Team2Pick3': 'Maokai',
           'Team2Pick4': 'Aatrox', 'Team2Pick5': 'Alistar'}
    assert match_orders(games, [row]) == {7: ([1, 3, 4, 2, 0], [2, 3, 1, 0, 4])}
    #sides swapped on the wiki still match, the right way round
    swapped = {f'Team{3 - t}Pick{n}': row[f'Team{t}Pick{n}'] for t in (1, 2) for n in range(1, 6)}
    assert match_orders(games, [swapped]) == {7: ([1, 3, 4, 2, 0], [2, 3, 1, 0, 4])}
    #a different champion means no match
    assert match_orders(games, [dict(row, Team1Pick5='Gnar')]) == {}


def test_draft_order_on_the_board(client, app):
    from flaskr.answer import todays_id
    with app.test_request_context():
        gid = todays_id('lck')
    html = client.get('/play/lck').get_data(as_text=True)
    assert 'id="view-toggle" class="view-toggle" hidden' in html and 'pick-badge' not in html
    conn = sqlite3.connect(app.config['DATABASE'])
    conn.execute('CREATE TABLE pickOrder(id INT PRIMARY KEY, blue TEXT, red TEXT)')
    conn.execute('INSERT INTO pickOrder VALUES (?, ?, ?)', (gid, '1,3,4,2,0', '2,3,1,0,4'))
    conn.commit()
    conn.close()
    html = client.get('/play/lck').get_data(as_text=True)
    assert 'id="view-toggle" class="view-toggle" hidden' not in html
    #the jungler was blue's first pick and the top laner their last
    assert 'data-role="1" data-pick="1"' in html and 'data-role="0" data-pick="5"' in html
    assert '>B1<' in html and '>R5<' in html


def test_day_turns_over_at_the_visitors_midnight(app, client, monkeypatch):
    from datetime import datetime, timezone
    from flaskr import answer as ans

    class Fixed(datetime):  # 20:00 utc on the 17th
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 17, 20, 0, tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setattr(ans, 'datetime', Fixed)
    app.config['FORCE_DAY'] = None

    def day(cookie=None):
        headers = {'Cookie': f'tzoffset={cookie}'} if cookie is not None else {}
        with app.test_request_context(headers=headers):
            return ans.today().isoformat(), ans.next_reset()
    assert day() == ('2026-12-17', '2026-12-18T00:00:00+00:00')  # no cookie yet: utc
    assert day(540) == ('2026-12-18', '2026-12-19T00:00:00+09:00')  # Korea is already on the 18th
    assert day(-300)[0] == '2026-12-17'  # New York, 15:00
    assert day(99999)[0] == '2026-12-18' and day(-99999)[0] == '2026-12-17'  # clamped to +14h / -12h
    assert day('abc')[0] == '2026-12-17'
    #the page tells the browser which offset it was made with, so it only reloads when that's wrong
    client.set_cookie('tzoffset', '540')
    assert 'minutes === 540' in client.get('/').get_data(as_text=True)


def test_match_in_progress_survives_a_reshuffle(client, app, monkeypatch):
    from flaskr import answer as ans
    a = answer(app, 'lck')
    wrong = next(y for y in YEARS if y != a['year'])
    client.post('/api/lck/guess', json={'year': wrong})
    #new games are added mid-day and the rotation now lands on a match from another year
    with app.test_request_context():
        other = next(g for g in ans.db.pool('lck') if ans.db.get_game(g)['year'] != a['year'])
    monkeypatch.setattr(ans, 'todays_id', lambda slug: other)
    #the started game is still scored against the original match
    assert client.post('/api/lck/guess', json={'year': a['year']}).json['year'] == a['year']
    #a game not started yet gets the new pick
    with client.session_transaction() as s:
        s['games'] = {'day': s['games']['day']}
    with app.test_request_context():
        other_year = ans.db.get_game(other)['year']
    assert client.post('/api/lck/guess', json={'year': other_year}).json['year'] == other_year


def test_three_bans_before_2017(app):
    from flaskr.answer import draft
    def board(year):
        team = {'picks': ['ahri'] * 5, 'bans': ['jax', 'lulu', 'zed', 'none', 'none']}
        with app.test_request_context():
            return draft({'year': year, 'pick_order': None, 'blue': team, 'red': team})
    assert [len(board(2016)[s]['bans']) for s in ('blue', 'red')] == [3, 3]
    assert [len(board(2017)[s]['bans']) for s in ('blue', 'red')] == [5, 5]


def test_production_settings(app, monkeypatch):
    monkeypatch.delenv('SECRET_KEY', raising=False)
    monkeypatch.delenv('FLASK_DEBUG', raising=False)
    database = app.config['DATABASE']
    with pytest.raises(RuntimeError):
        create_app({'DATABASE': database})
    prod = create_app({'SECRET_KEY': 'long-random-value', 'DATABASE': database, 'FORCE_DAY': DAY})
    c = prod.test_client()
    r = c.post('/api/lck/guess', json={'year': 2013})
    cookie = r.headers['Set-Cookie']
    assert 'Secure' in cookie and 'SameSite=Lax' in cookie and 'HttpOnly' in cookie
    assert c.get('/static/styles.css').headers['Cache-Control'] == 'public, max-age=604800'


def test_splash_fallback_uses_data_dragon_capitals(app, tmp_path):
    from flaskr import answer as views
    app.static_folder = str(tmp_path)  # no local images at all, like the server was
    with app.test_request_context():
        assert views.splash_url('leesin').endswith('/centered/LeeSin_0.jpg')
        assert views.splash_url('ksante').endswith('/centered/KSante_0.jpg')
        assert views.splash_url('wukong').endswith('/centered/MonkeyKing_0.jpg')
        assert views.splash_url('nunu&willump').endswith('/centered/Nunu_0.jpg')
        assert views.splash_url('ahri').endswith('/centered/Ahri_0.jpg')


def test_css_and_js_urls_are_versioned(client):
    html = client.get('/').get_data(as_text=True)
    assert re.search(r'/static/styles\.css\?v=\d{9,}', html) and re.search(r'/static/scripts\.js\?v=\d{9,}', html)


def test_analytics_script_only_when_configured(client, app):
    assert 'goatcounter' not in client.get('/').get_data(as_text=True)
    app.config['GOATCOUNTER_CODE'] = 'loldraftle'
    for url in ('/', '/play/lck'):
        assert 'data-goatcounter="https://loldraftle.goatcounter.com/count"' in client.get(url).get_data(as_text=True)


def test_session_cookie_survives_closing_the_browser(client):
    r = client.post('/api/lck/guess', json={'year': 2013, 'day': DAY})
    cookie = r.headers['Set-Cookie']
    #an expiry date makes it a persistent cookie, without one browsers delete it when they close
    expires = parsedate_to_datetime(re.search(r'Expires=([^;]+)', cookie).group(1))
    assert timedelta(days=1, hours=23) < expires - datetime.now(timezone.utc) <= timedelta(days=2)


def test_guess_from_a_page_loaded_before_the_reset(client, app):
    #page loaded yesterday, guess sent after midnight utc
    r = client.post('/api/lck/guess', json={'year': 2013, 'day': '2024-12-31'})
    assert r.status_code == 409 and r.json['newDay'] is True
    assert client.post('/api/lck/hint', json={'side': 'blue', 'day': '2024-12-31'}).json['newDay'] is True
    #nothing was saved for today
    assert '"guesses": []' in client.get('/play/lck').get_data(as_text=True)
    assert client.post('/api/lck/guess', json={'year': 2013, 'day': DAY}).status_code == 200


def test_countdown_gets_the_server_time(client):
    assert '"serverNow": "' in client.get('/play/lck').get_data(as_text=True)
    assert 'data-server-now="' in client.get('/').get_data(as_text=True)


def test_site_icon(client):
    html = client.get('/').get_data(as_text=True)
    assert '/static/icons/favicon.ico' in html and 'apple-touch-icon.png' in html
    r = client.get('/favicon.ico')
    assert r.status_code == 200 and r.data[:4] == b'\x00\x00\x01\x00'  # ico file header
    assert client.get('/static/icons/site.webmanifest').status_code == 200


def test_referrer_policy_header(client):
    assert client.get('/').headers['Referrer-Policy'] == 'strict-origin-when-cross-origin'


def test_old_urls_redirect(client):
    for url in ('/correct', '/incorrect', '/answer.html'):
        assert client.get(url).status_code == 302
