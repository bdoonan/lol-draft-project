# Deploying on PythonAnywhere

The live site only reads `test.db`. Every player's progress is in their session cookie and their stats are in their browser, so the server has no database to run and nothing to lose on a redeploy. A paid plan (Hacker, about $5/month) is needed for the custom domain and HTTPS.

## One-time setup

1. **Code and packages** (Bash console):
   ```
   git clone <your repo> ~/lol-draft-project
   cd ~/lol-draft-project
   mkvirtualenv draftle --python=python3.11
   pip install -r requirements.txt
   ```
   `test.db` and `flaskr/static/images/` must be in the repo, or uploaded to the same paths.

2. **Secret key.** Generate one locally with `python -c "import secrets; print(secrets.token_hex(32))"`. The app refuses to start in production without it.

3. **Web tab:**
   - Source code: `/home/<user>/lol-draft-project`
   - Virtualenv: `/home/<user>/.virtualenvs/draftle`
   - WSGI configuration file, replacing its contents:
     ```python
     import os, sys
     path = '/home/<user>/lol-draft-project'
     if path not in sys.path:
         sys.path.insert(0, path)
     os.environ['SECRET_KEY'] = '<the value from step 2>'
     os.environ['GOATCOUNTER_CODE'] = 'loldraftle'   # your goatcounter site code, leave out to turn analytics off
     from flaskr import create_app
     application = create_app()
     ```
   - Static files: URL `/static/` → directory `/home/<user>/lol-draft-project/flaskr/static`. PythonAnywhere then serves the images itself, without going through Flask.
   - Security: turn on **Force HTTPS**. The session cookie is marked secure, so it is only sent over https.

4. **Custom domain:**
   - Add the web app under your domain (e.g. `www.loldraftle.com`).
   - Point a CNAME record at the `webapp-XXXX.pythonanywhere.com` address shown on the Web tab.
   - Enable the free Let's Encrypt certificate.
   - To make the bare `loldraftle.com` work too, set your registrar's domain forwarding to `https://www.loldraftle.com`.

## Updating the data

On your own machine (needs `pip install -r requirements-scripts.txt`):
```
python -m flaskr.scraper 2027   # after adding the new tournaments to flaskr/tournaments.py (--dry-run to preview)
                                # also fills the hint data for the new games (python -m flaskr.hintdata does it on its own)
python -m flaskr.draftorder     # pick order for the new games
python -m flaskr.logos          # logos for any new teams
python -m flaskr.items          # icons for any new items in the post-game hint
python -m pytest tests
git add test.db flaskr/static/images && git commit -m "Add <tournament>" && git push
```
Then on PythonAnywhere: `cd ~/lol-draft-project && git pull`, and press **Reload** on the Web tab.

Adding games to a league reshuffles that league's daily rotation as soon as it's live, so you can update at any time of day. Games already started aren't affected, because each player's match is saved with their first guess. Only players who haven't started yet get the new pick, so for the rest of that day two players may get different matches for the same league.

## Analytics

Analytics use [GoatCounter](https://www.goatcounter.com). It's free for non-commercial sites and uses no cookies, so no consent banner is needed. It only runs when `GOATCOUNTER_CODE` is set, so local runs aren't counted. Besides page views, the dashboard shows these events (marked "event"):

| Event | When |
|---|---|
| `start-<game>` | first guess in a game, e.g. `start-lck` |
| `finish-<game>-won-<n>` / `finish-<game>-lost` | the guess that ends a game, with attempts used |
| `hint-<game>-1` / `-2` / `-3` | a hint is used: 1 post-game stats, 2 nationalities and debut years, 3 one player per team |
| `vod-play-<game>` / `vod-youtube-<game>` | the VOD thumbnail or the YouTube link is clicked |
| `vod-external-<game>` | a link to a non-YouTube VOD (archive.org, Bilibili, Naver) is clicked |

Ad blockers stop the script for some visitors, so the numbers are a lower bound.

## Good to know

- **The daily matches change at each player's local midnight.** The browser sends its UTC offset in a `tzoffset` cookie, clamped to UTC−12 to UTC+14, so nobody can see more than one day ahead. Visitors without it (first page load, cookies off) are on UTC. Players in Asia are on the next day's match hours before the Americas. `FORCE_DAY` is only for testing; don't set it on the server.
- **Free accounts can only reach allowlisted websites.** If the YouTube check that hides deleted VODs can't connect, the VOD is simply shown as normal.
- **Static files are cached by browsers for a week.** `styles.css` and `scripts.js` get a `?v=` version from their last-modified time, so code changes reach players right away. If you replace an image under the same name (e.g. a new league logo), returning players may see the old one for a few days. Giving the file a new name avoids that.
- **If traffic ever spikes,** putting the domain behind Cloudflare's free plan caches the images and static files at the edge, with no change to the app.
