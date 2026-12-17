#the parts of the scraper and tournament list that don't need leaguepedia
import re
import sqlite3

from flaskr import scraper
from flaskr.game import event_order, parse_tournament
from flaskr.tournaments import STAGES, tournament_urls


def test_normalize_matches_the_database():
    assert scraper.normalize("Kai'Sa") == 'kaisa'
    assert scraper.normalize('Nunu & Willump') == 'nunu&willump'
    assert scraper.normalize('Dr. Mundo') == 'drmundo'
    assert scraper.normalize('') == 'none' and scraper.normalize(None) == 'none'


def test_stage():
    assert scraper.stage('LCK/2025 Season/Cup_Playoffs Round 1_3', 'LCK/2025 Season/Cup') == 'Playoffs Round 1'
    assert scraper.stage('LCK/2025 Season/Cup_Week 2_7', 'LCK/2025 Season/Cup') == 'Week 2'
    assert scraper.stage("LPL/2026 Season/Grand Finals_Knight's Road_1", 'LPL/2026 Season/Grand Finals') == "Knight's Road"


def test_group_stages_are_left_out():
    cup = STAGES['2026 LCK Cup Playoffs']
    keep = ['Playoffs Round 1', 'Playoffs Round 4', 'Finals']
    drop = ['Week 1', 'Play-In Round 2', 'Swiss Round 3', 'Last Chance']
    assert all(re.fullmatch(cup, s) for s in keep) and not any(re.fullmatch(cup, s) for s in drop)
    assert STAGES['2026 LCS Lock-In Playoffs'] == cup
    assert '2024 LCK Summer Playoffs' not in STAGES
    lpl = STAGES['2026 LPL Summer Playoffs']
    assert all(re.fullmatch(lpl, s) for s in ('Round 1', 'Round 4', 'Finals'))
    assert not any(re.fullmatch(lpl, s) for s in ('Play-In', 'Play-In Round 2', "Knight's Road"))


def test_2025_and_2026_formats():
    urls = tournament_urls(2025, 2026)
    assert 'LTA/2025_Season/Regional_Championship' in urls['2025 LTA Regional Championship']
    assert '2026 LTA Winter Playoffs' not in urls and '2026 LTA_North Spring Playoffs' not in urls
    assert 'LCS/2026_Season/Lock-In' in urls['2026 LCS Lock-In Playoffs']
    assert 'LCS/2026_Season/Summer_Playoffs' in urls['2026 LCS Summer Playoffs']
    assert 'Versus_Playoffs' in urls['2026 LEC Versus Playoffs'] and '2026 LEC Winter Playoffs' not in urls
    #no regional finals or lec season finals any more, except the lpl's
    assert [n for n in urls if 'Regional Finals' in n or 'Season Finals' in n] == ['2025 LPL Regional Finals', '2026 LPL Regional Finals']
    #the new names parse into the lcs pool and sort at the start of the season
    assert parse_tournament('2026 LCS Lock-In Playoffs') == (2026, 'LCS', 'Lock-In Playoffs')
    assert event_order('2026 LEC Versus Playoffs') < event_order('2026 LEC Spring Playoffs')
    assert event_order('2026 LCS Lock-In Playoffs') < event_order('2026 LCS Spring Playoffs')


def test_respell_keeps_the_database_spelling():
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE game(id INT, tournament TEXT, red TEXT, blue TEXT, vod TEXT)')
    for side in ('blueTeam', 'redTeam'):
        conn.execute(f'CREATE TABLE {side}(id INT, topPlayer TEXT, jgPlayer TEXT, midPlayer TEXT, adcPlayer TEXT, supPlayer TEXT)')
    conn.execute("INSERT INTO game VALUES (1, 't', 'T1', 'Dplus KIA', '0')")
    conn.execute("INSERT INTO blueTeam VALUES (1, 'Kingen', 'Lucid', 'ShowMaker', 'Aiming', 'Lehends')")
    conn.execute("INSERT INTO redTeam VALUES (1, 'Doran', 'Oner', 'Faker', 'Gumayusi', 'Keria')")
    game = {'blue': 'Dplus Kia', 'red': 'Gen.G', 'blue_row': ['x'] * 10 + ['Kingen', 'lucid', 'ShowMaker', 'Aiming', 'Lehends'],
            'red_row': ['x'] * 10 + ['Kiin', 'Canyon', 'Chovy', 'Ruler', 'Duro']}
    scraper.respell(game, scraper.known_spellings(conn))
    assert (game['blue'], game['red']) == ('Dplus KIA', 'Gen.G')
    assert game['blue_row'][11] == 'Lucid' and game['red_row'][10:] == ['Kiin', 'Canyon', 'Chovy', 'Ruler', 'Duro']


def test_nationalities_not_birthplace():
    from flaskr.hintdata import nationalities
    #Dhokla was born in India but plays as an American, Busio holds two passports
    assert nationalities({'country': 'India', 'nationality': 'United States'}) == 'United States'
    assert nationalities({'country': 'United States', 'nationality': 'United States,Poland'}) == 'United States,Poland'
    assert nationalities({'country': 'South Korea', 'nationality': ''}) == 'South Korea'
    assert nationalities({'country': '', 'nationality': ''}) is None


def test_hint_stats_rows():
    from flaskr import hintdata
    row = {'len': '31:04', 'win': '1', 'kills1': '21', 'kills2': '4', 'gold1': '60508', 'gold2': '50130.0',
           'towers1': '8', 'towers2': '3', 'dragons1': '', 'p1': "K'Sante,Maokai", 'p2': 'Nunu & Willump,Ahri'}
    stats = hintdata.stats_row(row)
    assert stats['winner'] == 'blue' and stats['blueKills'] == 21 and stats['redGold'] == 50130
    assert stats['blueDragons'] is None and stats['length'] == '31:04'
    #leaguepedia listing the game with the teams the other way round
    swapped = hintdata.stats_row(row, swapped=True)
    assert swapped['winner'] == 'red' and swapped['redKills'] == 21 and swapped['blueTowers'] == 3
    assert hintdata.picks_key(row) == scraper.draft_key(['ksante', 'maokai'], ['nunu&willump', 'ahri'])
    conn = sqlite3.connect(':memory:')
    hintdata.create_tables(conn)
    hintdata.save_stats(conn, 7, stats)
    assert conn.execute('SELECT winner, blueKills, redBarons FROM gameStats WHERE id = 7').fetchone() == ('blue', 21, None)


def test_post_game_player_rows():
    from flaskr import hintdata
    assert hintdata.item_name('Trinity Force (0.9.25.21 - 10.22)') == 'Trinity Force'
    assert hintdata.item_name("Mercury's Treads - Distortion") == "Mercury's Treads - Distortion"
    rows = [{'side': '1', 'role': 'Mid', 'kills': '3', 'deaths': '', 'items': 'Sheen;;Doran\'s Ring', 'trinket': ''},
            {'side': '2', 'role': 'Support', 'kills': '0', 'items': ''}]
    players = hintdata.match_players(rows, swapped=True)
    assert set(players) == {('red', 2), ('blue', 4)}
    assert players[('red', 2)]['items'] == "Sheen;;Doran's Ring;;;" and players[('red', 2)]['deaths'] is None
    assert players[('blue', 4)]['items'] is None and players[('blue', 4)]['trinket'] is None
