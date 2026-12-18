//page behaviour for the home page (countdown) and the play pages
//on a play page the server sends the game state, this file draws it and sends guesses back without reloading
(function () {
  'use strict';

  const STATS_KEY = 'lolStats';
  //keys from the old single game stats formats, moved aside so they don't mix with per game stats
  const OLD_KEYS = ['streak', 'numGames', 'wins', 'failures', 'attempts1', 'attempts2', 'attempts3',
                    'attempts4', 'attempts5', 'done', 'completed'];
  const $ = id => document.getElementById(id);

  let state, yearPicker, eventPicker, teamPicker, chart, countdownTimer;
  //'team': neither side found yet and the player chooses the side, 'blue' / 'red': only that side is left
  const TEAM_STAGES = ['team', 'blue', 'red'];
  let chosenSide = 'blue';

  //the side the next team guess is for
  function guessSide() {
    return state.stage === 'team' ? chosenSide : state.stage;
  }

  //localStorage can throw in private windows or with blocked site data
  function storage() {
    try { return window.localStorage; } catch (e) { return null; }
  }

  function pretty(name) {
    return name.replace(/_/g, ' ');
  }

  //---------- searchable dropdowns (falls back to the plain select if Tom Select didn't load) ----------
  function picker(id) {
    const el = $(id);
    const ts = window.TomSelect ? new TomSelect(el, { maxOptions: null, create: false }) : null;
    return {
      setPlaceholder: text => {
        el.setAttribute('placeholder', text);
        if (ts) {
          ts.settings.placeholder = text;
          ts.control_input.placeholder = text;
        }
      },
      value: () => (ts ? ts.getValue() : el.value),
      clear: () => (ts ? ts.clear(true) : (el.value = '')),
      remove: value => {
        if (ts) ts.removeOption(value);
        else Array.from(el.options).filter(o => o.value === value).forEach(o => o.remove());
      },
      //takes plain strings or {value, text}, and keeps the current choice if it is still an option
      setOptions: items => {
        const current = ts ? ts.getValue() : el.value;
        const options = items.map(o => (typeof o === 'string' ? { value: o, text: o } : o));
        const keep = options.some(o => o.value === current) ? current : '';
        if (ts) {
          ts.clearOptions();
          ts.addOptions(options);
          ts.setValue(keep, true);
        } else {
          el.replaceChildren(new Option('', ''), ...options.map(o => new Option(o.text, o.value)));
          el.value = keep;
        }
      },
    };
  }

  //---------- server calls ----------
  //one request at a time: the game is kept in the session cookie, so two requests sent together (a hint click and a
  //guess, a double tap) would both start from the old cookie and the last answer would undo the other one,
  //and their answers could come back in the wrong order
  let queue = Promise.resolve();
  function post(url, body) {
    const run = queue.then(() => send(url, body));
    queue = run.catch(() => {});
    return run;
  }

  async function send(url, body) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      //day the page was loaded for, so a guess made after the reset isn't applied to the new match
      body: JSON.stringify(Object.assign({ day: state.day }, body)),
    });
    const data = await res.json().catch(() => ({}));
    //the page is from before the daily reset, show the new matches instead
    if (data.newDay) {
      window.location.reload();
      throw new Error('New matches are out, loading them…');
    }
    if (!res.ok) throw new Error(data.error || 'Something went wrong, try again.');
    return data;
  }

  async function submitGuess(event) {
    event.preventDefault();
    let body;
    if (state.stage === 'year') {
      const year = yearPicker.value();
      if (!year) return setStatus('Pick a year first.');
      body = { year: Number(year) };
    } else if (state.stage === 'event') {
      const event = eventPicker.value();
      if (!event) return setStatus('Pick the event first.');
      body = { event: event };
    } else if (TEAM_STAGES.includes(state.stage)) {
      const side = guessSide();
      const team = teamPicker.value();
      if (!team) return setStatus('Pick the ' + side + ' side team first.');
      body = { team: team, side: side };
    } else {
      return;
    }
    const button = $('submit-btn');
    button.disabled = true;
    try {
      state = await post('/api/' + state.slug + '/guess', body);
      //the server only accepts each guess once, so these fire once per game
      if (state.guesses.length === 1) track('start-' + state.slug, 'Started ' + state.name);
      if (state.stage === 'won') {
        track('finish-' + state.slug + '-won-' + state.result.attempts,
              state.name + ' won in ' + state.result.attempts);
      } else if (state.stage === 'lost') {
        track('finish-' + state.slug + '-lost', state.name + ' lost');
      }
      setStatus('');
      yearPicker.clear();
      eventPicker.clear();
      teamPicker.clear();
      render();
      //take the winner straight to the vod (only right after the winning guess, not when reopening a finished game)
      if (state.stage === 'won') {
        requestAnimationFrame(() => $('vod').scrollIntoView({ behavior: 'smooth', block: 'center' }));
      }
    } catch (e) {
      setStatus(e.message);
    } finally {
      button.disabled = false;
    }
  }

  async function useHint() {
    const button = $('hint');
    button.disabled = true;
    try {
      state = await post('/api/' + state.slug + '/hint', {});
      track('hint-' + state.slug + '-' + state.hintsUsed, state.name + ' hint ' + state.hintsUsed);
      setStatus('');
      render();
    } catch (e) {
      setStatus(e.message);
      button.disabled = state.hintsAvailable === 0;
    }
  }

  function setStatus(text) {
    $('status').textContent = text;
  }

  //---------- analytics ----------
  //sends a goatcounter event (shown in its dashboard as a path marked "event").
  //does nothing when analytics are off (no GOATCOUNTER_CODE) or the script is blocked
  function track(name, title) {
    try {
      if (window.goatcounter && window.goatcounter.count) {
        window.goatcounter.count({ path: name, title: title || name, event: true });
      }
    } catch (e) { /* never let analytics break the game */ }
  }

  //---------- drawing ----------
  function render() {
    const finished = state.stage === 'won' || state.stage === 'lost';
    const teamStage = TEAM_STAGES.includes(state.stage);
    let header = state.name + ' · ' + (state.year || '?');
    if (state.event) header += ' · ' + state.event;
    if (state.blueTeam || state.redTeam) header += ' · ' + (state.blueTeam || '?') + ' vs ' + (state.redTeam || '?');
    $('tourney-name').textContent = finished ? pretty(state.result.tournament) : header;
    if (state.blueTeam) showTeam('blue', state.blueTeam, state.blueLogo);
    if (state.redTeam) showTeam('red', state.redTeam, state.redLogo);
    renderAttempts();
    $('year-picker').hidden = state.stage !== 'year';
    $('event-picker').hidden = state.stage !== 'event';
    $('team-picker').hidden = !teamStage;
    $('play-panel').hidden = finished;

    state.guesses.filter(g => g.kind === 'year').forEach(g => yearPicker.remove(g.cells[0].text));
    if (state.stage === 'event') {
      const triedEvents = new Set(state.guesses.filter(g => g.kind === 'event').map(g => g.cells[0].text));
      eventPicker.setOptions(state.events.filter(e => !triedEvents.has(e.text)));
    }
    $('side-picker').hidden = state.stage !== 'team';
    if (teamStage) renderTeamPicker();

    renderHints(finished);
    renderHistory();
    if (finished) renderResult();
  }

  //options are that tournament's teams, minus a side already found and anything already guessed for this side
  function renderTeamPicker() {
    const side = guessSide();
    document.querySelectorAll('#side-picker button').forEach(b => b.classList.toggle('active', b.dataset.side === side));
    const tried = new Set(state.guesses.filter(g => g.kind === side).map(g => g.cells[0].text));
    teamPicker.setOptions(state.teams.filter(t => t !== state.blueTeam && t !== state.redTeam && !tried.has(t)));
    teamPicker.setPlaceholder(side === 'blue' ? 'Blue side team' : 'Red side team');
    $('team-picker').className = 'picker side-' + side;
  }

  //one circle per attempt, green until that guess is used up by a wrong answer, then red
  function renderAttempts() {
    const box = $('attempts');
    const wrong = state.maxAttempts - state.attemptsLeft;
    const dots = [];
    for (let i = 0; i < state.maxAttempts; i++) dots.push(el('span', 'attempt-dot' + (i < wrong ? ' used' : '')));
    box.replaceChildren(...dots);
    box.setAttribute('aria-label', 'Attempts remaining: ' + state.attemptsLeft + ' of ' + state.maxAttempts);
    box.title = 'Attempts remaining: ' + state.attemptsLeft;
  }

  //---------- hints (see HINT_TIERS in game.py) ----------
  const HINT_NAMES = ['Post-game stats', 'Nationalities & debut years', 'One player per team'];

  function renderHints(finished) {
    const hints = state.hints;
    if ('stats' in hints) renderPostStats(hints.stats);
    if (hints.roster) {
      ['blue', 'red'].forEach(side => hints.roster[side].forEach((p, i) => showPlayerInfo(side, i, p)));
    }
    if (hints.names) ['blue', 'red'].forEach(side => showPlayer(side, hints.names[side].index, hints.names[side].name));

    //one button for all the hints, greyed out until the next one is earned
    const button = $('hint');
    const used = state.hintsUsed;
    button.hidden = finished || used >= state.maxHints;
    button.disabled = state.hintsAvailable === 0;
    if (used >= state.maxHints) return;
    const next = 'Hint ' + (used + 1) + '/' + state.maxHints + ': ' + HINT_NAMES[used];
    const misses = state.maxAttempts - state.attemptsLeft;
    const needed = state.hintAfter + used - misses;
    button.textContent = button.disabled && needed > 0
      ? next + ' (after ' + needed + ' more wrong guess' + (needed === 1 ? '' : 'es') + ')'
      : next;
    button.title = 'The first hint unlocks after ' + state.hintAfter + ' wrong guesses, then one more per wrong guess';
  }

  //the post-game screen like the broadcast shows it, without team or player names:
  //result, kills and game time on top, team totals on the left, damage per champion on the right, item builds below.
  //old games don't have every stat on leaguepedia, anything missing for both sides is left out
  function renderPostStats(stats) {
    const box = $('poststats');
    box.hidden = false;
    if (!stats) {
      box.replaceChildren(el('div', 'ps-none', 'No post-game stats for this match'));
      return;
    }
    const has = v => v !== null && v !== undefined;
    const val = v => (has(v) ? String(v) : '?');
    const tone = s => (stats.winner === s ? ' ps-win' : '');
    const result = s => (stats.winner ? (stats.winner === s ? 'WIN' : 'LOSS') : '');

    //top bar: side, win/loss, kills | game time | kills, win/loss, side
    const header = el('div', 'ps-header');
    const sideBlock = s => {
      const b = el('div', 'ps-team ' + s);
      b.append(el('div', 'ps-team-name', s === 'blue' ? 'BLUE' : 'RED'), el('div', 'ps-team-sub', 'SIDE'));
      return b;
    };
    const time = el('div', 'ps-time');
    time.append(el('div', 'ps-time-value', stats.length || '?'), el('div', 'ps-time-label', 'GAMETIME'));
    header.append(sideBlock('blue'), el('div', 'ps-result' + tone('blue'), result('blue')),
                  el('div', 'ps-kills' + tone('blue'), val(stats.blue.kills)), time,
                  el('div', 'ps-kills' + tone('red'), val(stats.red.kills)),
                  el('div', 'ps-result' + tone('red'), result('red')), sideBlock('red'));

    //team totals
    const table = el('div', 'ps-table');
    const row = (b, label, r) => {
      const line = el('div', 'ps-row');
      line.append(el('span', 'ps-val' + tone('blue'), b), el('span', 'ps-label', label), el('span', 'ps-val' + tone('red'), r));
      table.append(line);
    };
    const kda = t => (has(t.kills) && has(t.deaths) && has(t.assists) ? t.kills + '/' + t.deaths + '/' + t.assists : null);
    if (kda(stats.blue) || kda(stats.red)) row(val(kda(stats.blue)), 'KDA', val(kda(stats.red)));
    stats.rowLabels.forEach(([key, label]) => {
      if (has(stats.blue.rows[key]) || has(stats.red.rows[key])) row(val(stats.blue.rows[key]), label, val(stats.red.rows[key]));
    });

    //bars per champion: damage to champions, or gold / cs for games from before leaguepedia had damage
    const all = stats.blue.players.concat(stats.red.players);
    const metric = [['damage', 'Damage dealt to champions'], ['goldValue', 'Gold earned'], ['cs', 'Minions killed']]
      .find(([key]) => all.every(p => has(p[key])));
    const body = el('div', 'ps-body');
    body.append(table);
    if (metric) {
      const [key, title] = metric;
      const most = Math.max(...all.map(p => p[key]), 1);
      const short = v => (v >= 1000 ? (v / 1000).toFixed(1) + 'K' : String(v));
      const bars = el('div', 'ps-bars');
      bars.append(el('div', 'ps-section-title', title));
      for (let i = 0; i < 5; i++) {
        const line = el('div', 'ps-bar-row');
        ['blue', 'red'].forEach(s => {
          const p = stats[s].players[i];
          const half = el('div', 'ps-bar-half ' + s);
          const fill = el('div', 'ps-bar-fill' + tone(s));
          fill.style.width = (p[key] / most * 100) + '%';
          const track = el('div', 'ps-bar-track');
          track.append(fill);
          const text = el('div', 'ps-bar-text');
          text.append(el('span', 'ps-bar-value', short(p[key])), track);
          half.append(champIcon(p.champion), text);
          line.append(half);
        });
        bars.append(line);
      }
      body.append(bars);
    }

    //item builds, each champion's line: k/d/a, cs, then six item slots and the trinket
    const builds = el('div', 'ps-builds');
    if (all.some(p => p.items.length || p.trinket)) {
      builds.append(el('div', 'ps-section-title', 'Item builds'));
      for (let i = 0; i < 5; i++) {
        const line = el('div', 'ps-build-row');
        ['blue', 'red'].forEach(s => {
          const p = stats[s].players[i];
          const half = el('div', 'ps-build ' + s);
          const info = el('div', 'ps-build-info');
          info.append(el('span', 'ps-build-kda', has(p.kills) ? p.kills + '/' + p.deaths + '/' + p.assists : ''),
                      el('span', 'ps-build-cs', has(p.cs) ? p.cs + ' CS' : ''));
          const items = el('div', 'ps-items');
          for (let slot = 0; slot < 6; slot++) items.append(itemIcon(p.items[slot]));
          items.append(itemIcon(p.trinket, 'trinket'));
          half.append(champIcon(p.champion), info, items);
          line.append(half);
        });
        builds.append(line);
      }
    }
    box.replaceChildren(header, el('div', 'ps-band', 'POST-GAME'), body, builds);
  }

  function champIcon(url) {
    const img = document.createElement('img');
    img.className = 'ps-champ';
    img.src = url;
    img.alt = '';
    return img;
  }

  //an empty slot, or the item's icon with its name on hover (just the name when the icon wasn't downloaded)
  function itemIcon(item, extra) {
    const slot = el('div', 'ps-item' + (extra ? ' ' + extra : ''));
    if (!item) return slot;
    slot.title = item.name;
    if (item.icon) {
      const img = document.createElement('img');
      img.src = item.icon;
      img.alt = item.name;
      img.onerror = () => { img.remove(); slot.textContent = item.name.slice(0, 2); };
      slot.append(img);
    } else {
      slot.textContent = item.name.slice(0, 2);
    }
    return slot;
  }

  function showPlayerInfo(side, index, player) {
    const box = $(side + '-info-' + index);
    //a flag for each nationality, dual nationals get both
    const countries = player.countries || [];
    const parts = countries.filter(c => c.flag).map(c => {
      const img = document.createElement('img');
      img.className = 'flag';
      img.src = 'https://flagcdn.com/w40/' + c.flag + '.png';
      img.alt = '';
      img.title = c.name;
      img.onerror = () => img.remove();
      return img;
    });
    const names = countries.map(c => c.name).join(' / ') || 'Unknown';
    parts.push(el('span', '', names + ' · ' + (player.debut ? 'Debut ' + player.debut : 'Debut ?')));
    box.replaceChildren(...parts);
    box.title = (countries.length ? names : 'Unknown nationality') + ', first top-league split in ' + (player.debut || '?');
    box.hidden = false;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  //fills the coloured team box above a side's picks, with the logo if one was downloaded
  function showTeam(side, name, logo) {
    const box = $(side + '-team-name');
    const label = document.createElement('span');
    label.textContent = name;
    if (logo) {
      const img = document.createElement('img');
      img.className = 'team-logo';
      img.src = logo;
      img.alt = '';
      img.onerror = () => img.remove();
      box.replaceChildren(img, label);
    } else {
      box.replaceChildren(label);
    }
  }

  function showPlayer(side, index, name) {
    const el = $(side + '-player-' + index);
    //leaguepedia tells players with the same name apart by their real name, 'Emperor (Kim Jin-hyun)' -> 'Emperor'
    el.textContent = name.replace(/\s*\(.*\)$/, '');
    el.title = name;
    el.hidden = false;
  }

  function renderHistory() {
    $('guess-history').replaceChildren(...state.guesses.map(guess => {
      const row = document.createElement('div');
      row.className = 'guess-row';
      const label = document.createElement('span');
      label.className = 'side-label ' + guess.kind;
      label.textContent = { year: 'Year', event: 'Event', blue: 'Blue', red: 'Red' }[guess.kind];
      row.append(label);
      guess.cells.forEach(cell => {
        const span = document.createElement('span');
        span.className = cell.result;
        span.textContent = cell.text;
        if (cell.result === 'higher' || cell.result === 'lower') span.title = 'The answer is ' + cell.result;
        row.append(span);
      });
      return row;
    }));
  }

  function renderResult() {
    const result = state.result;
    const won = state.stage === 'won';
    $('result').hidden = false;
    showTeam('blue', result.blueTeam, result.blueLogo);
    showTeam('red', result.redTeam, result.redLogo);
    ['blue', 'red'].forEach(side => result.players[side].forEach((name, i) => showPlayer(side, i, name)));

    const banner = $('result-banner');
    banner.className = 'result-banner ' + (won ? 'won' : 'lost');
    banner.textContent = won
      ? 'Congratulations you got the correct answer in ' + result.attempts + ' attempt(s)'
      : 'Sorry you did not get the correct answer';

    const stats = recordResult();
    const rate = stats.numGames ? (stats.wins / stats.numGames * 100).toFixed(2) : '0.00';
    $('winratio').textContent = state.name + ' win rate: ' + stats.wins + '/' + stats.numGames + ' (' + rate + '%)';
    $('streak').textContent = 'Current streak: ' + stats.streak;
    drawChart(stats);
    renderVod(result);
    startCountdown(state.nextReset, state.serverNow);
  }

  //youtube vods show a thumbnail first and only load youtube's player when clicked,
  //with a direct link underneath in case the embedded player refuses to play.
  //vods on other sites (archive.org, bilibili, naver) can't be embedded so they only get the link
  function renderVod(result) {
    const box = $('vod-embed');
    if (box.childElementCount || box.textContent) return;
    $('vod').hidden = false;
    const vod = result.vod;
    if (!vod) {
      box.classList.add('vod-none');
      box.textContent = 'No VOD available for this match';
      return;
    }
    if (!vod.embed) {
      box.classList.add('vod-none');
      box.textContent = 'This VOD isn\'t on YouTube, it opens on ' + vod.site + ' in a new tab';
      showVodLink(vod);
      return;
    }
    const play = document.createElement('button');
    play.type = 'button';
    play.className = 'vod-thumb';
    play.style.backgroundImage = 'url("' + vod.thumb + '")';
    play.setAttribute('aria-label', 'Play the VOD');
    play.addEventListener('click', () => {
      track('vod-play-' + state.slug, state.name + ' VOD played');
      const iframe = document.createElement('iframe');
      iframe.src = vod.embed;
      iframe.allow = 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share';
      iframe.referrerPolicy = 'strict-origin-when-cross-origin';
      iframe.allowFullscreen = true;
      box.replaceChildren(iframe);
    });
    box.append(play);
    showVodLink(vod);
  }

  function showVodLink(vod) {
    const link = $('vod-watch');
    link.href = vod.watch;
    const site = vod.site || 'YouTube';
    const key = site === 'YouTube' ? 'youtube' : 'external';
    link.addEventListener('click', () => track('vod-' + key + '-' + state.slug, state.name + ' VOD on ' + site));
    const s = vod.start;
    const at = s ? ' (starts at ' + Math.floor(s / 3600) + ':' + String(Math.floor(s / 60) % 60).padStart(2, '0') +
      ':' + String(s % 60).padStart(2, '0') + ')' : '';
    link.textContent = 'Watch on ' + site + ' ↗' + at;
    link.hidden = false;
  }

  function drawChart(stats) {
    if (!window.Chart) return;
    if (chart) chart.destroy();
    Chart.defaults.color = '#fff';
    chart = new Chart($('myChart'), {
      type: 'bar',
      data: {
        labels: ['1', '2', '3', '4', '5', 'X'],
        datasets: [{
          data: stats.dist.concat(stats.failures),
          backgroundColor: ['green', 'green', 'green', 'green', 'green', 'red'],
        }],
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { display: false }, title: { display: true, text: state.name + ' attempt history' } },
        scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
      },
    });
  }

  //counts down on the server's clock: offset corrects for a visitor's clock being minutes off
  function startCountdown(nextReset, serverNow) {
    if (countdownTimer) return;
    const target = Date.parse(nextReset);
    const offset = serverNow ? Date.parse(serverNow) - Date.now() : 0;
    //only reload when the reset happens while the page is open: a reset time that had already passed when the
    //page loaded (shouldn't happen, but e.g. FORCE_DAY set to a past day) would otherwise reload forever
    const resetAhead = target > Date.now() + offset;
    const tick = () => {
      const left = target - (Date.now() + offset);
      if (left <= 0) {
        clearInterval(countdownTimer);
        if (resetAhead) window.location.reload();
        else $('countdown').textContent = '';
        return;
      }
      const s = Math.floor(left / 1000);
      const pad = n => String(n).padStart(2, '0');
      $('countdown').textContent = 'Next matches in ' + pad(Math.floor(s / 3600)) + ':' +
        pad(Math.floor(s / 60) % 60) + ':' + pad(s % 60);
    };
    tick();
    countdownTimer = setInterval(tick, 1000);
  }

  //a tab left open in the background past the daily reset shows yesterday's matches,
  //so reload when it comes back into view after the reset
  function reloadWhenStale(nextReset, serverNow) {
    const target = Date.parse(nextReset);
    const offset = serverNow ? Date.parse(serverNow) - Date.now() : 0;
    if (target <= Date.now() + offset) return;  // already past when loaded, see startCountdown
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible' && Date.now() + offset >= target) window.location.reload();
    });
  }

  //---------- stats per game (kept in this browser only) ----------
  //lolStats = {<slug>: {numGames, wins, streak, dist, failures, lastRecordedDay}}
  function loadAllStats() {
    const ls = storage();
    if (!ls) return {};
    try {
      const saved = JSON.parse(ls.getItem(STATS_KEY)) || {};
      //the single game version stored one stats object here, keep it aside instead of mixing it in
      if ('numGames' in saved) {
        ls.setItem(STATS_KEY + 'Legacy', JSON.stringify(saved));
        return {};
      }
      return saved;
    } catch (e) {
      return {};
    }
  }

  function saveAllStats(all) {
    const ls = storage();
    if (!ls) return;
    try {
      ls.setItem(STATS_KEY, JSON.stringify(all));
      OLD_KEYS.forEach(key => ls.removeItem(key));
    } catch (e) { /* storage full or blocked */ }
  }

  //counts each game once per day, so refreshing the finished page never adds another game
  function recordResult() {
    const all = loadAllStats();
    const stats = Object.assign(
      { numGames: 0, wins: 0, streak: 0, dist: [0, 0, 0, 0, 0], failures: 0, lastRecordedDay: null },
      all[state.slug]);
    if (stats.lastRecordedDay !== state.day) {
      stats.numGames++;
      if (state.stage === 'won') {
        stats.wins++;
        stats.streak++;
        stats.dist[Math.min(state.result.attempts, 5) - 1]++;
      } else {
        stats.failures++;
        stats.streak = 0;
      }
      stats.lastRecordedDay = state.day;
      all[state.slug] = stats;
      saveAllStats(all);
    }
    return stats;
  }

  //---------- board layout: draft order or roles ----------
  //only offered when the game has pick order data (2017 onward), the choice is remembered in this browser
  function setupBoardView() {
    const toggle = $('view-toggle');
    if (toggle.hidden) return;
    const ls = storage();
    const apply = view => {
      document.querySelectorAll('.pick').forEach(card => {
        card.style.order = view === 'draft' ? card.dataset.pick : Number(card.dataset.role) + 1;
      });
      toggle.querySelectorAll('button').forEach(b => b.classList.toggle('active', b.dataset.view === view));
    };
    let view = 'draft';
    try { view = (ls && ls.getItem('boardView')) || 'draft'; } catch (e) { /* ignore */ }
    apply(view);
    toggle.addEventListener('click', event => {
      const button = event.target.closest('button[data-view]');
      if (!button) return;
      apply(button.dataset.view);
      try { if (ls) ls.setItem('boardView', button.dataset.view); } catch (e) { /* ignore */ }
    });
  }

  //---------- instructions modal ----------
  function setupModal() {
    const modal = $('instructionsModal');
    const close = () => {
      modal.style.display = 'none';
      const ls = storage();
      try { if (ls) ls.setItem('hasSeenInstructions', 'true'); } catch (e) { /* ignore */ }
    };
    const ls = storage();
    let seen = false;
    try { seen = Boolean(ls && ls.getItem('hasSeenInstructions')); } catch (e) { /* ignore */ }
    if (!seen) modal.style.display = 'block';
    document.querySelector('.close-modal').addEventListener('click', close);
    $('closeModalBtn').addEventListener('click', close);
    modal.addEventListener('click', event => { if (event.target === modal) close(); });
    document.addEventListener('keydown', event => { if (event.key === 'Escape') close(); });
    $('instructionsBtn').addEventListener('click', () => { modal.style.display = 'block'; });
  }

  //---------- start ----------
  setupModal();
  const stateEl = $('state');
  if (!stateEl) {
    //home page
    startCountdown($('countdown').dataset.nextReset, $('countdown').dataset.serverNow);
    reloadWhenStale($('countdown').dataset.nextReset, $('countdown').dataset.serverNow);
    return;
  }
  state = JSON.parse(stateEl.textContent);
  //keep guessing the side the player last guessed for
  const lastTeamGuess = state.guesses.filter(g => g.kind === 'blue' || g.kind === 'red').pop();
  if (lastTeamGuess) chosenSide = lastTeamGuess.kind;
  reloadWhenStale(state.nextReset, state.serverNow);
  //the first version kept guess history in sessionStorage, it is all on the server now
  try { window.sessionStorage.clear(); } catch (e) { /* ignore */ }
  yearPicker = picker('year-select');
  eventPicker = picker('event-select');
  teamPicker = picker('team-select');
  setupBoardView();
  $('guess-form').addEventListener('submit', submitGuess);
  $('hint').addEventListener('click', useHint);
  document.querySelectorAll('#side-picker button').forEach(b => b.addEventListener('click', () => {
    chosenSide = b.dataset.side;
    renderTeamPicker();
  }));
  render();
})();
