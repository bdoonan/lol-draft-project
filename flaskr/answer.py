import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from flask import (
    Blueprint, abort, current_app, has_request_context, jsonify, redirect, render_template, request,
    send_from_directory, session, url_for
)
from . import db
from .game import (
    AVOID_SAME, GAMES, GAMES_BY_SLUG, HINT_AFTER, HINT_TIERS, MAX_ATTEMPTS, MAX_HINTS, daily_game_id, event_feedback,
    event_label, external_vod_site, flag_code, gold_label, hint_index, hints_unlocked, side_feedback, team_slug,
    tournament_year, vod_start, year_feedback, youtube_id
)

bp = Blueprint('answer', __name__)

SIDES = ('blue', 'red')
FINISHED = ('won', 'lost')
#year -> event -> the two teams, each a separate guess
#the event step is skipped when the year only has one tournament in the pool (always the case for worlds).
#'team': neither side found yet, the player picks which side each guess is for.
#'blue' / 'red': the other side has been found, only this side is left
NEXT_STAGE = {'year': 'event', 'event': 'team'}
TEAM_STAGES = ('team',) + SIDES
#short labels for the role tag on each pick, in the db's column order
ROLE_NAMES = ('TOP', 'JNG', 'MID', 'BOT', 'SUP')
FIVE_BANS_FROM = 2017  # the first season with 5 bans per team
#db champion names that don't match the image file names
SPLASH_ALIASES = {'wukong': 'MonkeyKing', 'nunu&willump': 'Nunu', 'renataglasc': 'Renata'}
#data dragon ids are case sensitive, these are the ones that aren't just a capitalized first letter
#(checked against data dragon 16.21.1, new champions so far have all been single words)
#FiddleSticks is his old id, the centered splash images still use it
DDRAGON_IDS = {i.lower(): i for i in (
    'AurelionSol', 'DrMundo', 'FiddleSticks', 'JarvanIV', 'KSante', 'KogMaw', 'LeeSin', 'MasterYi',
    'MissFortune', 'MonkeyKing', 'RekSai', 'TahmKench', 'TwistedFate', 'XinZhao',
)}
ICON_ALIASES = {'anivia': 'anivi', 'nunu&willump': 'nunu'}


#---------- images ----------
def _scan(folder):
    """lowercase file stem -> real file name, so lookups work on case sensitive hosts (linux) too"""
    if not os.path.isdir(folder):
        return {}
    return {name.rsplit('.', 1)[0].lower(): name for name in os.listdir(folder)}


_scan_cached = lru_cache(maxsize=None)(_scan)


def _files(folder):
    #rescan every time in debug so newly added logos show up without a restart
    return _scan(folder) if current_app.debug else _scan_cached(folder)


def _static_image(subfolder, stem):
    """url of static/images/<subfolder>/<stem>.<any extension>, or None if there is no such file"""
    name = _files(os.path.join(current_app.static_folder, 'images', subfolder)).get(stem.lower())
    return url_for('static', filename=f'images/{subfolder}/{name}') if name else None


def team_logo_url(team):
    """downloaded by python -m flaskr.logos"""
    return _static_image('teams', team_slug(team))


def league_logo_url(slug):
    """added by hand to static/images/leagues/"""
    return _static_image('leagues', slug)


def splash_url(champ):
    key = SPLASH_ALIASES.get(champ, champ)
    name = _files(os.path.join(current_app.static_folder, 'images', 'centered')).get(f'{key}_0'.lower())
    if name:
        return url_for('static', filename=f'images/centered/{name}')
    #champions released after the images were downloaded, or the images missing on the server
    ddragon_id = DDRAGON_IDS.get(key.lower(), key[:1].upper() + key[1:])
    return f'https://ddragon.leagueoflegends.com/cdn/img/champion/centered/{ddragon_id}_0.jpg'


def icon_url(champ):
    key = ICON_ALIASES.get(champ, champ)
    name = _files(os.path.join(current_app.static_folder, 'images')).get(key.lower())
    if name:
        return url_for('static', filename=f'images/{name}')
    return f'https://cdn.communitydragon.org/latest/champion/{key}/square'


#---------- vods ----------
#video id -> still on youtube, checked at most once per video while the server runs
_vod_alive = {}


def _oembed_status(video_id):
    """youtube's oembed answers 404/401 for deleted, private or non-embeddable videos"""
    url = 'https://www.youtube.com/oembed?format=json&url=' + urllib.parse.quote(
        f'https://www.youtube.com/watch?v={video_id}', safe='')
    try:
        with urllib.request.urlopen(url, timeout=3) as res:
            return res.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def vod_info(url):
    """what the result screen needs to show a vod, or None if there isn't a working one.
    youtube vods get the embedded player, the few other sites that still host old vods just get a link"""
    video_id = youtube_id(url)
    if not video_id:
        site = external_vod_site(url)
        return {'watch': url, 'site': site, 'start': vod_start(url)} if site else None
    if video_id not in _vod_alive:
        status = _oembed_status(video_id)
        if status is None:
            return _vod_dict(video_id, url)  # youtube unreachable, show it and don't remember
        _vod_alive[video_id] = status not in (401, 403, 404)
    return _vod_dict(video_id, url) if _vod_alive[video_id] else None


def _vod_dict(video_id, url):
    start = vod_start(url)
    return {
        'thumb': f'https://i.ytimg.com/vi/{video_id}/hqdefault.jpg',
        'embed': f'https://www.youtube-nocookie.com/embed/{video_id}?autoplay=1&start={start}',
        'watch': f'https://www.youtube.com/watch?v={video_id}&t={start}s',
        'start': start,
        'site': 'YouTube',
    }


@bp.app_template_global()
def asset_url(filename):
    """static url with ?v=<last modified time>, so the week long browser cache is skipped as soon as the file changes"""
    path = os.path.join(current_app.static_folder, filename)
    version = int(os.path.getmtime(path)) if os.path.exists(path) else 0
    return url_for('static', filename=filename, v=version)


@bp.after_app_request
def referrer_policy(response):
    #youtube's player needs to know which site embeds it, a missing referrer shows "video unavailable"
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    return response


#---------- daily picks ----------
#the day turns over at each visitor's own midnight: base.html stores their utc offset (minutes east of utc,
#e.g. 540 for Korea, -300 for New York) in this cookie. real offsets run from -12h to +14h, so clamping to that
#keeps everyone within a day of utc: changing your clock can show tomorrow's match early, never one further ahead
TZ_COOKIE = 'tzoffset'  # also written out in base.html
MIN_OFFSET, MAX_OFFSET = -12 * 60, 14 * 60


@bp.app_template_global()
def utc_offset():
    """the visitor's utc offset in minutes, 0 (utc) until their browser has sent it"""
    if not has_request_context():
        return 0
    try:
        minutes = int(request.cookies.get(TZ_COOKIE, 0))
    except ValueError:
        return 0
    return max(MIN_OFFSET, min(MAX_OFFSET, minutes))


def local_zone():
    return timezone(timedelta(minutes=utc_offset()))


def today():
    forced = current_app.config.get('FORCE_DAY')
    return date.fromisoformat(forced) if forced else datetime.now(local_zone()).date()


def next_reset():
    """the visitor's next midnight"""
    return datetime.combine(today() + timedelta(days=1), time(), local_zone()).isoformat()


def server_now():
    """sent with the countdown so it runs on the server's clock, not the visitor's (which can be minutes off)"""
    return datetime.now(timezone.utc).isoformat()


def todays_id(slug):
    day = today()
    other = AVOID_SAME.get(slug)
    avoid = daily_game_id(db.pool(other), day, other) if other else None
    return daily_game_id(db.pool(slug), day, slug, avoid)


def match_id(slug, state):
    """the player's match for today: the one saved in their game once they've started it (so adding games to the
    database mid-day, which reshuffles the rotation, doesn't swap a game in progress), today's pick otherwise"""
    saved = state.get('id')
    if saved is not None and saved in db.pool(slug):
        return saved
    return todays_id(slug)


def answer_summary(slug, state):
    """just what's needed to score guesses, without loading the whole draft"""
    _, tournament, blue, red = db.game_row(match_id(slug, state))
    return {'year': tournament_year(tournament), 'tournament': tournament, 'blue_team': blue, 'red_team': red}


def get_slug_or_404(slug):
    if slug not in GAMES_BY_SLUG:
        abort(404)
    return GAMES_BY_SLUG[slug]


#---------- player state ----------
#session['games'] = {'day': 'YYYY-MM-DD', '<slug>': {'stage', 'guesses', 'hints' (how many hint tiers are shown),
#                                                     'id' (the match, saved with the first guess, see match_id)}}
#guesses are stored raw (a year int, or ['event', tournament] / ['blue', team] / ['red', team])
#and scored when sent, which keeps the cookie under 4KB
def load_games():
    #the single game state from the first version. only touched when it's there: popping marks the session as changed,
    #which re-sends the cookie, and a request that changed nothing could then undo one sent at the same time
    if 'game' in session:
        session.pop('game')
    day = today().isoformat()
    games = session.get('games')
    if not games or games.get('day') != day:
        games = {'day': day}
    #restart any game saved by the version that guessed both teams at once
    for slug, state in list(games.items()):
        if slug != 'day' and (state['stage'] == 'teams' or any(
                isinstance(g, list) and g[0] not in ('event',) + SIDES for g in state['guesses'])):
            del games[slug]
        #hints used to be a list of the sides whose player was shown, now it's how many hint tiers are shown
        elif slug != 'day' and isinstance(state.get('hints'), list):
            state['hints'] = min(len(state['hints']), MAX_HINTS)
    #the blue side always used to come first, so an old 'blue' stage means no side was found yet
    #(now 'blue' means red was found first, which needs a red guess)
    for slug, state in games.items():
        if slug != 'day' and state['stage'] == 'blue' and not any(
                isinstance(g, list) and g[0] == 'red' for g in state['guesses']):
            state['stage'] = 'team'
    return games


def save_games(games):
    #permanent = the cookie gets an expiry date (PERMANENT_SESSION_LIFETIME) instead of being deleted when
    #the browser closes, which phones do in the background and which looked like the game resetting
    session.permanent = True
    session['games'] = games


def new_state():
    return {'stage': 'year', 'guesses': [], 'hints': 0}


def is_correct(guess, answer):
    if isinstance(guess, int):
        return guess == answer['year']
    kind, value = guess
    if kind == 'event':
        return value == answer['tournament']
    return value == answer[f'{kind}_team']


def other_side(side):
    return 'red' if side == 'blue' else 'blue'


def next_stage(slug, stage, answer, side=None):
    """the stage after a correct guess (side: which side a correct team guess was for)"""
    if stage in TEAM_STAGES:
        #the first side found leaves the other one, the second one wins
        return other_side(side) if stage == 'team' else 'won'
    stage = NEXT_STAGE[stage]
    if stage == 'event' and len(db.tournaments(slug, answer['year'])) < 2:
        stage = 'team'
    return stage


def found_sides(state, answer):
    """the sides whose team has been guessed right"""
    return {g[0] for g in state['guesses'] if isinstance(g, list) and g[0] in SIDES and is_correct(g, answer)}


def misses(state, answer):
    return sum(not is_correct(g, answer) for g in state['guesses'])


def hints_available(state, answer):
    return max(0, hints_unlocked(misses(state, answer)) - state['hints'])


#the team rows of the post-game screen, in order: (gameStats column suffix, label)
POSTGAME_ROWS = (('Gold', 'Gold'), ('Towers', 'Turrets'), ('Inhibitors', 'Inhibitors'), ('Dragons', 'Drakes'),
                 ('Elders', 'Elder dragons'), ('Barons', 'Barons'), ('Heralds', 'Rift heralds'),
                 ('Voidgrubs', 'Voidgrubs'), ('Atakhans', 'Atakhan'))


def item_url(name):
    """downloaded by python -m flaskr.items"""
    return _static_image('items', team_slug(name)) if name else None


def _total(players, key):
    """a team total from its players' lines, None unless all five have it"""
    values = [p.get(key) for p in players]
    return sum(values) if len(values) == 5 and None not in values else None


def stats_hint(game):
    """the post-game screen without team or player names, or None if it isn't in the database:
    the result and game time, team totals, and each champion's k/d/a, cs, gold, damage and items"""
    stats = db.game_stats(game['id'])
    lines = db.player_stats(game['id'])
    if not stats and not lines:
        return None
    stats = stats or {}
    out = {'length': stats.get('length'), 'winner': stats.get('winner')}
    for side in SIDES:
        players = [lines.get((side, i)) or {} for i in range(5)]
        team = {
            #most 2013-15 games only have kills and gold per player, so the totals are added up from them
            'kills': stats.get(f'{side}Kills') if stats.get(f'{side}Kills') is not None else _total(players, 'kills'),
            'deaths': _total(players, 'deaths'),
            'assists': _total(players, 'assists'),
        }
        gold = stats.get(f'{side}Gold') if stats.get(f'{side}Gold') is not None else _total(players, 'gold')
        rows = {key.lower(): stats.get(f'{side}{key}') for key, _ in POSTGAME_ROWS}
        rows['gold'] = gold_label(gold) if gold is not None else None
        team['rows'] = rows
        team['players'] = [{
            'champion': icon_url(champ),
            **{k: p.get(k) for k in ('kills', 'deaths', 'assists', 'cs', 'damage', 'vision')},
            'gold': gold_label(p['gold']) if p.get('gold') is not None else None,
            'goldValue': p.get('gold'),
            'items': [{'name': i, 'icon': item_url(i)} if i else None for i in (p.get('items') or '').split(';')]
                     if p.get('items') else [],
            'trinket': {'name': p['trinket'], 'icon': item_url(p['trinket'])} if p.get('trinket') else None,
        } for champ, p in zip(game[side]['picks'], players)]
        out[side] = team
    out['rowLabels'] = [[key.lower(), label] for key, label in POSTGAME_ROWS]
    return out


def roster_hint(game):
    """every player's nationalities (several for dual nationals) and debut year, in role order"""
    info = db.player_info([p for s in SIDES for p in game[s]['players']])
    def player(name):
        country, debut = info.get(name, (None, None))
        countries = [c for c in (country or '').split(',') if c]
        return {'countries': [{'name': c, 'flag': flag_code(c)} for c in countries], 'debut': debut}
    return {s: [player(p) for p in game[s]['players']] for s in SIDES}


def hint_data(slug, state, game):
    """the hint tiers that have been revealed (all of them once the game is over), nothing beyond"""
    shown = MAX_HINTS if state['stage'] in FINISHED else state['hints']
    tiers = HINT_TIERS[:shown]
    out = {}
    if 'stats' in tiers:
        out['stats'] = stats_hint(game)
    if 'roster' in tiers:
        out['roster'] = roster_hint(game)
    if 'names' in tiers:
        out['names'] = {side: {'index': hint_index(today(), slug, side),
                               'name': game[side]['players'][hint_index(today(), slug, side)]} for side in SIDES}
    return out


def public_state(slug, state, game):
    """everything the page is allowed to know, the answer is only included once the game is over"""
    def scored(guess):
        if isinstance(guess, int):
            return {'kind': 'year', 'cells': year_feedback(guess, game['year'])}
        kind, value = guess
        if kind == 'event':
            return {'kind': kind, 'cells': event_feedback(value, game['tournament'])}
        return {'kind': kind, 'cells': side_feedback(value, kind, game['blue_team'], game['red_team'])}

    out = {
        'slug': slug,
        'name': GAMES_BY_SLUG[slug]['name'],
        'day': today().isoformat(),
        'stage': state['stage'],
        'guesses': [scored(g) for g in state['guesses']],
        'maxAttempts': MAX_ATTEMPTS,
        'attemptsLeft': MAX_ATTEMPTS - misses(state, game),
        'hints': hint_data(slug, state, game),
        'hintsUsed': state['hints'],
        'hintsAvailable': hints_available(state, game),
        'hintAfter': HINT_AFTER,
        'maxHints': MAX_HINTS,
        'nextReset': next_reset(),
        'serverNow': server_now(),
    }
    if state['stage'] != 'year':
        out['year'] = game['year']
        out['events'] = [{'value': t, 'text': event_label(t)} for t in db.tournaments(slug, game['year'])]
    if state['stage'] not in ('year', 'event'):
        out['event'] = event_label(game['tournament'])
        out['teams'] = db.tournament_teams(game['tournament'])
    #the sides found so far
    for side in found_sides(state, game) if state['stage'] not in FINISHED else ():
        out[f'{side}Team'] = game[f'{side}_team']
        out[f'{side}Logo'] = team_logo_url(game[f'{side}_team'])
    if state['stage'] in FINISHED:
        out['result'] = {
            'tournament': game['tournament'],
            'blueTeam': game['blue_team'],
            'redTeam': game['red_team'],
            'blueLogo': team_logo_url(game['blue_team']),
            'redLogo': team_logo_url(game['red_team']),
            'players': {side: game[side]['players'] for side in SIDES},
            'attempts': misses(state, game) + 1,
            'vod': vod_info(game['vod']),
        }
    return out


def draft(game):
    """the board: picks in role order, each with its role and (when known) its place in the draft"""
    order = game['pick_order']
    out = {'has_order': bool(order)}
    #before 2017 each team only had 3 bans, the database's 4th and 5th are empty placeholders
    ban_count = 3 if game['year'] < FIVE_BANS_FROM else 5
    for side in SIDES:
        place = {role: n for n, role in enumerate(order[side], 1)} if order else {}
        out[side] = {
            'picks': [{'url': splash_url(champ), 'role': i, 'role_name': ROLE_NAMES[i], 'pick': place.get(i)}
                      for i, champ in enumerate(game[side]['picks'])],
            'bans': [icon_url(c) for c in game[side]['bans'][:ban_count]],
        }
    return out


#---------- pages ----------
@bp.route('/')
def home():
    games = load_games()
    cards = []
    for g in GAMES:
        state = games.get(g['slug']) or new_state()
        answer = answer_summary(g['slug'], state)
        cards.append({**g, 'stage': state['stage'], 'started': bool(state['guesses']),
                      'logo': league_logo_url(g['slug']),
                      'attemptsLeft': MAX_ATTEMPTS - misses(state, answer),
                      'attempts': misses(state, answer) + 1})
    return render_template('home.html', cards=cards, next_reset=next_reset(), server_now=server_now())


@bp.route('/play/<slug>')
def play(slug):
    info = get_slug_or_404(slug)
    state = load_games().get(slug) or new_state()
    game = db.get_game(match_id(slug, state))
    return render_template('play.html', game_name=info['name'], draft=draft(game), years=db.years(slug),
                           state=public_state(slug, state, game))


#---------- api ----------
def json_body():
    """the request's json object, {} for anything else (no body, bad json, or json that isn't an object)"""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def stale_page(data):
    """the page was loaded before the daily reset: its guess belongs to yesterday's match, so the page
    is told to reload instead (older pages that don't send a day are let through)"""
    day = data.get('day')
    if day and day != today().isoformat():
        return jsonify(error='New matches are out.', newDay=True), 409
    return None


@bp.post('/api/<slug>/guess')
def guess(slug):
    get_slug_or_404(slug)
    data = json_body()
    if stale := stale_page(data):
        return stale
    games = load_games()
    state = games.setdefault(slug, new_state())
    game = db.get_game(match_id(slug, state))
    state['id'] = game['id']  # this is the player's match for the rest of the day
    if state['stage'] in FINISHED:
        return jsonify(error="This game is already finished for today."), 409

    if state['stage'] == 'year':
        try:
            value = int(data.get('year'))
        except (TypeError, ValueError):
            value = None
        if value not in db.years(slug):
            return jsonify(error='Pick a year from the list.'), 400
    elif state['stage'] == 'event':
        event = data.get('event')
        if event not in db.tournaments(slug, game['year']):
            return jsonify(error='Pick an event from the list.'), 400
        value = ['event', event]
    else:
        #before either side is found the player says which side the guess is for, after that it's the other side
        side = data.get('side') if state['stage'] == 'team' else state['stage']
        if side not in SIDES:
            return jsonify(error='Pick blue or red side.'), 400
        team = data.get('team')
        if team not in db.tournament_teams(game['tournament']):
            return jsonify(error='Pick a team from the list.'), 400
        other = other_side(side)
        if other in found_sides(state, game) and team == game[f'{other}_team']:
            return jsonify(error=f"That's the {other} side team, pick the {side} side team."), 400
        value = [side, team]

    if value in state['guesses']:
        return jsonify(error='You already guessed that.'), 400

    state['guesses'].append(value)
    if is_correct(value, game):
        state['stage'] = next_stage(slug, state['stage'], game, value[0] if isinstance(value, list) else None)
    elif misses(state, game) >= MAX_ATTEMPTS:
        state['stage'] = 'lost'
    save_games(games)
    return jsonify(public_state(slug, state, game))


@bp.post('/api/<slug>/hint')
def hint(slug):
    get_slug_or_404(slug)
    data = json_body()
    if stale := stale_page(data):
        return stale
    games = load_games()
    state = games.setdefault(slug, new_state())
    game = db.get_game(match_id(slug, state))
    if state['stage'] in FINISHED or hints_available(state, game) == 0:
        return jsonify(error=f'The first hint unlocks after {HINT_AFTER} wrong guesses, '
                             'then one more per wrong guess.'), 403
    state['hints'] += 1
    save_games(games)
    return jsonify(public_state(slug, state, game))


#---------- debug / old urls ----------
@bp.route('/debug/reset')
def debug_reset():
    """only with flask run --debug: ?game=<slug> replays one game (all games without it), stats=1 also wipes its stats"""
    if not current_app.debug:
        abort(404)
    slug = request.args.get('game')
    games = load_games()
    if slug:
        get_slug_or_404(slug)
        games.pop(slug, None)
    else:
        games = {'day': games['day']}
    save_games(games)
    script = ''
    if request.args.get('stats'):
        script = (f"var s=JSON.parse(localStorage.getItem('lolStats')||'{{}}');delete s[{json.dumps(slug)}];"
                  "localStorage.setItem('lolStats',JSON.stringify(s));" if slug
                  else "localStorage.removeItem('lolStats');")
    target = url_for('answer.play', slug=slug) if slug else url_for('answer.home')
    return f"<script>{script}location.replace('{target}');</script>"


@bp.route('/favicon.ico')
def favicon():
    #some browsers and link previews ask for /favicon.ico directly instead of reading the <link> tags
    return send_from_directory(os.path.join(current_app.static_folder, 'icons'), 'favicon.ico',
                               mimetype='image/vnd.microsoft.icon')


#old multi page urls, kept so bookmarks still land on the site
@bp.route('/answer.html')
@bp.route('/correct')
@bp.route('/incorrect')
def old_pages():
    return redirect(url_for('answer.home'))
