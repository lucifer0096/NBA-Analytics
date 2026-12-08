# The Dashboard

**Run**: `streamlit run app/app.py`. One Home page plus three left-nav
pages; dark theme ships in `.streamlit/config.toml`.

**Every page carries the same two-league switch**: top-level `NBA | WNBA`
tabs, each nesting that league's content (on Home, the four section
sub-tabs). `?league=wnba` renders the requested league's tab first
(`st.tabs` has no programmatic selection, so the reorder *is* the deep
link; labels are the map keys, so the caller's content stays matched).
The two leagues share every loader, widget, and fallback through a
`league="nba"` default argument -- widget keys are league-suffixed
because Streamlit renders *both* tabs' content in one script run.

## Design contract

- **Live-first, fallback-second.** Every loader in `app/shared.py` tries the
  free ESPN API first (60s `st.cache_data` TTL) and falls back to the
  committed `data/dashboard_*` file only when the call fails (the WNBA's
  carry `_wnba` after the `dashboard_` prefix -- one naming rule in
  `leagues.named_path` shared with the collector that writes them), so the
  same build renders correctly on a data machine, on Streamlit Cloud (no
  raw data, sometimes no direct ESPN reach), and fully offline (the test
  suite's condition).
- **Honest freshness.** Every tab shows a caption from `data_age_note()`:
  `Live (60s cache)` when the API answered, `Offline fallback` plus the
  committed `_generated_utc` stamp when it didn't. Tabs with no live API
  (Awards Ladder, Court View, All-Time Stats, GOAT Rankings, Player
  Profile) say the data was computed from collected box scores, with the
  stamp, instead of ever implying "live".
- **Honest empties, never borrowed data.** A season with no collected
  games never shows another season under its label: standings renders an
  empty state naming the season (or "not started yet" when the live table
  arrives all zeros), the Awards Ladder notes that the season has no
  collected games yet plus where the newest data is, and the Schedule tab
  shows its own committed rows for that season or an empty table,
  whichever is honest. The same rule applies *across* leagues: an NBA
  label never preselects a WNBA selector (the label shapes never collide,
  `2025-26` vs `2026`, so one `?season=` param serves both).
- **The reader's clock.** Every displayed game time converts into the
  browser's IANA time zone (`st.context.timezone`, falling back to UTC
  when the client reports none -- the tested condition): tip-off columns,
  fixture labels, game-detail times, Date columns, the *Next tip-off* card,
  the upcoming/postponed split and the freshness stamps rewritten at
  render. "Today's games" therefore fetches the ESPN `dates=` buckets that
  cover the **viewer's** local day and keeps only tips inside it, because
  ESPN counts a game by a US calendar date: a reader east of the US lives
  mostly under the PREVIOUS date's slate, which the old single-UTC-date ask
  never reached (it showed tomorrow's games or nothing). Streamlit's cache
  is shared across sessions, so the scoreboard's cache key carries the
  zone; committed CSV exports keep their raw UTC stamps (data, not
  display).
- **Offline is the tested state.** `app/test_app_offline.py` forces *every*
  ESPN call to fail (monkeypatches `espn_api._get_json`) and asserts every
  page still renders its league tabs, section tabs, KPI cards, and empty
  states. The deploy condition is the default test condition.

## Home (`app/app.py`)

Inside each league tab: the hero line (season pill, the reader's local
*Today* pill, and the consolidated data freshness -- the page's context,
framing the numbers below it, each note ending with its age, "(2 h
ago)", computed at render from the same stamp it shows), then the KPI
strip, then the four section sub-tabs -- **Schedule & Scores first**,
because the landing view leads with today's slate (reordered together by
`?tab=`). Every freshness note ends with its age ("(2 h ago)", computed
at render from the same stamp it shows) -- the hero line and every
`Source:` caption alike (`shared.source_caption`). Everything below exists once
per league, with that league's season and data.

1. **Sidebar**: one season selector per league -- NBA every season from
   2010-11 through 2026-27 (defaulting to the newest with collected
   games, 2025-26), WNBA every calendar year 2010 → current (its own
   inventory default, 2026); a single "Games collected" inventory
   expander carrying both leagues' per-season box-file counts as grouped
   lists under one grand total (honest 0 for 2026-27); and
   a "Model & History" expander carrying the validation
   headline (model MAE vs the naive rolling-5 baseline plus the
   validation season, or the train-first note when `models/metrics.json`
   is absent), captioned that the model is NBA-trained and the WNBA tab
   runs no projections. The model's full numbers stay in
   `models/metrics.json`.
2. **KPI strip**: three quiet metric tiles scoped to the selected season.
   *Games collected* (box-score files for that season, 0 shown honestly
   when none), *Next tip-off* (the first unplayed game from the viewer's
   local today onward, rendered with its local date AND time, otherwise
   "—" with help text for finished
   seasons), *Season scoring
   leader* (the leader's name on the tile with their per-game points as a
   muted delta -- rates are context, not movement -- from the committed
   awards payload, with
   season-aware help when no games are collected). The old Model
   validation KPI moved to the sidebar expander.
3. **Standings**: conference tables, W-L combined, Win%, GB, seed, streak,
   PF/g, PA/g, team **+/-** (signed per-game point differential) and
   **L10** (last-ten record) -- both parsed only when ESPN returns the
   stat, so a missing value renders blank, never a fabricated zero;
   playoff (🟢) and play-in (🟡) zone glyphs appear only when
   the table has real records (preseason all-zero tables get no marks);
   the WNBA pane marks its top-8 playoff field of 15 franchises with 🟢
   and has no play-in row. Standings are pinned to regular-season
   records (`seasontype=2`): October preseason scores never update the
   table (ESPN's default totals fold them in -- verified live Oct 2026,
   the 2026-27 table read 0-2 off preseason before tip-off), so a
   season whose regular season hasn't started says so; a failed live
   fetch over a mismatched committed copy shows no table at all, just a
   note naming both seasons. GB and Win% render as numbers (right-aligned
   beside the other numeric columns, header-click sorting numerically;
   ESPN's "-" leader mark becomes the 0.0 it means). A **Download
   standings CSV** button exports both
   conferences with exactly the columns on screen (blanks where ESPN
   omitted a stat, never zeros).
4. **Schedule & Scores**: live scoreboard for *today in the viewer's time
   zone* -- the covering ESPN date buckets are fetched and filtered to the
   reader's local day, the table leads with a zoned **Tip-off** column and
   keeps neither the internal game id, the raw UTC stamp, nor the raw
   `STATUS_*` enum (a live game's Status cell shows BOTH its real
   quarter and clock -- "Q3 4:32", "OT 1:02" past regulation -- parsed
   from the scoreboard's two period shapes (a bare int on the live
   feed, a `displayValue` dict elsewhere; ESPN's formatted
   `displayClock` preferred) on the 60s cache, and other
   states get words -- Scheduled / Final / Postponed -- with the enums
   kept in the CSV exports; scores render as numbers, so the columns
   right-align and header-click sorting is numeric; both of
   ESPN's `score` shapes parse -- bare string or `displayValue` dict --
   and a game that hasn't started shows a blank, never its placeholder
   zero; the table captions its source like every other section; empty +
   explanatory info note in the offseason, the normal
   Oct–Jun-less state), then the
   selected season from its own committed file under `data/schedules/`
   (`data/schedules_wnba/` in the WNBA pane; 17 files / 20,394 games for
   the NBA -- 19,194 with final scores -- and 17 years / 3,693 for the
   WNBA), regenerated from `data/raw*/schedule.csv` by
   `refresh_dashboard_fallbacks.py` (each file carries its own stamp and
   is rewritten only when rows change; a committed season missing locally
   is preserved). A season still running
   shows the 15 most recent results (local day, matchup, final score) and
   the next 25 fixtures with their local tip-off times, plus a count of
   rows the viewer's local date now puts in the past (postponed/canceled
   rows that never replayed) excluded from both. A finished season renders
   the full chronological
   table of every completed game with its final score. A toolbar above
   the tables filters the whole tab: **Team** (any club's fixtures, home
   or away) and **Venue** (home/away relative to that team once one is
   picked, or neutral-site games only) scoping the results, the fixtures,
   the game-detail picker and the export together, with a **Download
   schedule CSV** button taking exactly the selected rows and their
   statuses -- and zero matches says so plainly instead of an empty
   table. Immediately below sits the labeled **{season} postseason**
   section: that season's playoff and play-in rows from their own
   committed tree (`data/postseason/`, `data/postseason_wnba/`), a
   **bracket-ordered** rendering -- one bold-labeled table per round
   (Play-In first, the opening rounds with East before West,
   Semifinals, Conference Finals, Finals) off each row's `round` field,
   which the collector captures from ESPN's per-game note
   ('East 1st Round - Game 3' -> 'East 1st Round') and the display
   title-cases across eras ('EASTERN CONFERENCE 1st ROUND' ->
   'Eastern Conference 1st Round'); rows whose round ESPN never served
   group visibly under 'Round not recorded' and a file carrying no
   round data keeps the one plain chronological table -- a round is
   never guessed. Every table keeps the **Status** column (Final /
   Scheduled / In progress / Postponed -- same word mapping as today's
   slate), scoped by the same Team/Venue
   toolbar, with its own **Download postseason CSV** button (the Round
   column included) and a caption
   stating these rows are display-only -- standings, leaders, GOAT and
   the projection model stay regular-season-only. A season without a
   bracket (or without collected rows) says exactly that
   (`No postseason schedule for 2026-27: the bracket does not exist until
   the regular season ends, or it has not been collected yet`) instead of
   reusing another season's games. Playoff fixtures also join the
   game-detail picker below with a **(PO)** mark, since any event id
   resolves live from the same summary endpoint. Below the tables
   sits the **Game detail: box score & play-by-play** picker (the
   NBA-app-style view): any fixture of the season, finished or upcoming,
   resolves live from ESPN's summary endpoint (cached 15 minutes) into
   both teams' box-score lines (the basic line through the **+/-**
   column, DNP rows marked) plus a
   period/scoring-filterable play-by-play, a game IN PROGRESS renders its
   live box score and play-by-play the same way (the matchup line carries
   the status word so a half-played game never reads final), while a
   not-yet-played fixture
   shows tip-off, status, venue and TV instead of pretending a box score
   exists. Unreachable ESPN degrades to a caption saying why -- the
   committed schedule carries scores, never per-player lines or PBP.
   At the bottom of the tab sits **Rest & back-to-back edge**
   (`rest_edge()` in `app/shared.py`): team win rate and average point
   margin grouped by days off between a team's own consecutive games,
   over a selectable sample (Current season / Last 3 / Last 5 / All
   seasons). Days off are calendar days between UTC kickoff dates within
   the same season, so no timezone conversion can move a game across
   midnight and invent or erase a back-to-back; the first game of each
   season is excluded (no prior game exists to measure rest against),
   unplayed games are dropped (an unfilled score cell is never read as
   0-0), and postseason stays out (its own files above). The caption
   states it is an observed association only -- schedule strength, load
   management and tanking all move these numbers, so it never predicts a
   specific game. 17 seasons of committed schedules make this the one
   historical question the per-season files could already answer: across
   all of them, back-to-backs sit at 46.2% wins / -1.3 average margin vs
   52.1% / +0.8 after 3+ days off.
   Next to it, **Projection accuracy (projected vs final)**
   (`load_projection_accuracy()`): the near-term projections are no longer
   take-it-or-leave-it -- a ledger (`data/projection_ledger/{season}.csv`,
   written by the collector) keeps the last projection per game, player and
   horizon bucket (same day / 1-2 / 3-7 / 8-14 / 15-21 days out), and once a
   game's box score exists each stored projection moves to a settled trail
   (`data/projection_accuracy/{season}.csv`) with its real final, priced by
   the same `scoring.score_row` the model was trained on. The section shows
   per-bucket MAE, bias (mean actual − projected; negative = the model
   under-projects) and RMSE in points, with the scoring line read from the
   file's own `weights` (never restated from memory). A did-not-play row
   scores its real 0; a projected player absent from the box score is
   recorded with an empty actual and counted, never scored as 0 -- nobody
   can tell "didn't play" from "left the team" after the fact. The ledger is
   bounded by design: rows settle out, an emptied ledger file is deleted,
   and each bucket holds one row per player instead of one per run. Early
   on the section honestly says nothing has settled yet.
5. **Injuries**: ESPN's CURRENT injury report (site.api `/injuries`,
   live-first with a 600 s cache and `data/dashboard_injuries.json` as
   the committed fallback) as one table -- Status, Player, Team, Detail
   (ESPN's short report note; the long comment is dropped as noise),
   Updated (the report's own timestamp on the viewer's clock) -- sorted
   Out first by status severity, then team and player, with unknown
   status text kept and sorted last, never dropped. The endpoint has no
   per-season history, so a past season selected in the sidebar says
   exactly that instead of wearing today's report under its header; an
   empty answer between seasons is the honest empty (the refresh writes
   ESPN's own empty as such), while a failed fetch or an unrecognized
   shape keeps the committed report instead of blanking the tab.
6. **Awards Ladder**: opens with the selected season's **official
   season awards** headline (MVP, then Rookie of the Year, then Finals
   MVP, all off ESPN's award index, honest pending rows until
   announced), so the page leads with the actual winners. While the
   selected season is the one being played, the headline is followed by
   the **MVP progress tracker -- ESPN, live**: ESPN's leaderboards pick
   the candidate pool (the
   top 30 each of PTS/REB/AST, deduped by $ref id -- the deep WNBA
   boards answer past ESPN's own limit, so the per-category cap is what
   keeps one render from firing 150 athlete calls), their season
   totals from the season-scoped statistics endpoint feed the SAME
   committed formula at an in-season qualifier (half the busiest
   team's games, rounded up, floored at 1 so opening night still ranks
   whoever played), the live standings supply each team's win
   percentage (team ids mapped to row abbrevs by the committed teams
   file; a standings failure holds every team at a neutral 0.5 and says
   so), and each rendered row's name comes from the core athlete
   profile (ids only in the payloads; an unreachable profile keeps the
   id-based fallback). Movement arrows ride the committed daily race
   snapshots (the trend chart further down already covers the trend,
   so it never draws twice), the note always states candidates vs top
   ranked vs the qualifier, and ESPN unreachable renders its honest
   note instead of a race. A finished season skips the tracker
   entirely -- its race is the committed one below, never re-fetched.
   Beside it, under the SAME gate, the **ROY progress tracker -- ESPN,
   live**:
   each candidate's core athlete profile carries his **draft class**
   (rookie = drafted in the season's START year -- the 2025 draft plays
   2025-26, the 2026 WNBA draft plays 2026), and only the confirmed
   rookies' own season totals feed the committed ROY formula at the same
   in-season qualifier -- with no standings call at all (the formula
   scales by nothing but games played, so the burst stays leaders + one
   profile per candidate + one totals call per confirmed rookie; the
   draft profile also names each rendered row). The note states the
   draft class and the qualifier verbatim; an undrafted first-year
   player carries no draft year on ESPN, so his rookie status can't be
   confirmed -- skipped and said in the note, never guessed.
   Straight below sits the **Finals MVP calculator -- official vs
   formula**: the season MVP
   formula re-applied to the selected season's Finals series (per-game
   Game Score from the series' box scores -- live ESPN summaries, 15-min
   cache -- times the series-win multiplier, with the series standings
   and the games-played qualifier printed beside the ladder), beside
   the same official Finals MVP winner the headline just showed, in
   the verdict row (green ✓ agree / red ✗ differs / dash while
   undecided). It works WHILE the Finals are played, too: the NBA's
   series block names the Finals mid-series, and the WNBA's best-of-7
   slot (2025+) or the season's last committed series (season over)
   identifies it, so the formula ladder runs game by game as the
   series unfolds (qualifier: at least half the series' games, rounded
   up, floored at 1). A season whose Finals isn't in the record yet,
   an unreachable ESPN, a series with no completed games, or a
   pre-2025 WNBA best-of-5 mid-series (its generic block is
   indistinguishable from the semis) each render their honest note
   instead of a guess. Then, under **Calculated races -- the app's own
   math**, the selected season's MVP / ROY / DPOY / 6th Man / MIP races
   in two columns, then a stat-leaders
   strip behind a PTS/REB/AST/STL/BLK/**3PM**/**+/-** radio (top-10 per-game rates, each row
   carrying the FG/3P made-attempt splits + FG%). Every row is a real
   headshot over a team-logo CSS fallback with the race's stat line and
   score. Computed locally from the collected box scores
   (`src/collector/awards.py`, committed as `data/dashboard_awards.json`
   per league, keyed by season for every collected year NBA 2010-11 →
   present / WNBA 2010 → present); each
   race's caption prints its exact formula verbatim plus the "not
   official NBA voting" ("... WNBA voting" in the WNBA pane) disclaimer.
   An empty race names the missing prior
   season instead of inventing a winner, a payload that never carried the
   ROY race says so outright instead of pretending a qualifier gap
   (rookie identities need ESPN debut records -- the all-history index,
   plus a direct profile fetch for the season being played -- never
   guessed from first appearance in the collected window), the ROY
   race's own caption
   adds the **rookie-identity rule** beside the formula (first season in
   the league per ESPN debut records, confirmed live by the draft class),
   and a season with no collected
   games gets a "no collected games yet" note instead of substituted
   races. Ladder rows carry a **rank-movement arrow** (green ▲ / red ▼
   with the places gained or lost) comparing the last two daily race
   snapshots, and one **race trend** chart (a five-race selector:
   MVP / DPOY / 6th Man / MIP / ROY) draws the current
   leaders' scores across those snapshots (only for races the build
   carries; top 6 of the latest, absent scores
   left as gaps). With fewer than two snapshots it degrades to a caption
   saying exactly that -- movement and trends are never invented.
   After the stat-leaders strip sits the **hot-form board** ("🔥 Hot
   form"): each qualifying player's mean Game Score over his last up-to-10
   games against **his own** season mean, sorted hottest first, with the
   ▲/▼ delta under the headline number (always a self-comparison, never a
   league-wide ranking). The rolling window can't be rebuilt on Streamlit
   Cloud (it would need ~2,000 raw box-score files), so
   `refresh_dashboard_fallbacks.py` computes and commits it as
   `data/dashboard_hotform.json`, and every threshold in the caption --
   the window, the ≥5-GP season floor, the ≥3-games-in-window floor, the
   top-25 cap and the Game Score formula itself -- is read from that file
   so the UI can never imply a different bar than the collector used.
   The file carries exactly ONE season (the one being played), so
   selecting a finished season prints an honest note instead of showing
   another year's hot list under the wrong label, and a season where
   nobody meets the floor renders an empty board with that caption --
   never an invented ranking.
   Between the races and the stat leaders sits the
   **official-vs-algorithm scorecard**: one row per race (MVP, DPOY,
   6th Man, MIP, ROY) pairing the
   season's actual award winner from ESPN's award index ("Official:
   ...") with the race's homegrown #1 above ("Algorithm #1: ..."), and a
   verdict slot -- green ✓ agree / red ✗ differs, a dash while ESPN
   hasn't announced that season's award yet. The caption keeps both
   sides' provenance explicit (official = ESPN's award index,
   algorithm = the transparent formula, never official voting), and a
   season the index hasn't reached prints its honest gap instead of a
   name.
   Below the races, the tab also carries the **official Finals MVP
   tracker**: one race-row per season from ESPN's award index (trophy
   slot, real headshot, winner, franchise, `Finals MVP` score slot) --
   latest 10 seasons around the SELECTED one (its own row lives in the
   headline above, so the same winner never appears twice in one tab),
   with the current season rendered as an honest "not awarded yet"
   pending row when it isn't the selected one (offseason or Finals in
   progress, verified live Oct 2026: WNBA 2026 is 404 until the Finals
   end). The
   winners ride the committed `dashboard_players.json`'s `finals_mvp`
   map (written by `history.py` next to the honours), team names
   resolve off the committed franchise list (an unknown id keeps the
   row season-only), and the caption prints the index's season coverage
   and file age -- official ESPN award history, unlike the homegrown
   races above.
7. **Court View** (fifth tab, moved here from the deleted Model &
   History page): the selected stat's leaders on a CSS-only hardwood court
   (gradient markings, no images). Rank order fills a 2 G / 2 F / 1 C
   formation from the committed roster map, C row first under the basket;
   overflow and unmapped positions land on a bench strip rather than
   being forced into a slot. Follows that league tab's season selector
   (every collected season, roster map and positions per league). Hovering a card shows the player's full per-game
   line **including the FG/3P shooting splits** (CSS-only tooltip). The
   PuLP optimizer remains a backend component (`src/model/optimizer.py` +
   its tests); this tab moved, it didn't change.

## Left-nav pages

Each page opens on the same `NBA | WNBA` league tabs as Home; the
sidebar shows both leagues' game inventories.

### All-Time Stats (`app/pages/2_All-Time_Stats.py`)

Career totals across **all** collected seasons per league (NBA 2010-11 →
2025-26, WNBA 2010 → 2026; the window stated honestly: the collector
starts at its first year, so this is not
full league history) behind a rank-by radio over counting boards
(PTS/REB/AST/STL/BLK/3PM/+/-) and efficiency boards
(FG%/3P%/FT%/eFG%/TS%). The table shows the full parameter set: GP, MIN,
PTS, REB/ORB/DREB, AST, STL, BLK, TO, +/-, FG/3P/FT made-attempt
splits, and all five percentages. The +/- board and column sum only the
collected box scores (ESPN's career statistics carry no +/- at all): a
career the window never covered is left off that board and shows a
blank cell, never an invented zero. Qualified at ≥41 career GP; %
boards additionally require an attempts floor (≥5 FGA/g, 3P ≥2 3PA/g,
FT ≥1 FTA/g) so a 1-1 shooter can't top FG%.

### GOAT Rankings (`app/pages/3_GOAT_Rankings.py`)

A transparent career composite over **all league history** (one ladder per
league tab), not just this repo's collection window:

- **Data**: ESPN athlete career lines merged by `src/collector/history.py`
  through each league's full-history endpoints: 1,809 NBA players
  (career leaders + official-award winners + 1,382 collected players
  ≥41 GP, 2,562 honours across 20 award types) and 441 WNBA players
  (same recipe + 402 collected ≥41 GP, 807 honours across 15 award
  types), committed in the career sections of `data/dashboard_awards.json`
  (`dashboard_wnba_awards.json` for the WNBA) with the matching
  `..._players.json` carrying the same index for the Profile page. The
  source caption repeats the pool definition and the as-of stamp.
- **Formula** (printed verbatim above each ladder, every weight on
  screen, computed per league): **35%** production (each of career
  PTS/REB/AST/STL/BLK/3PM/+/- at its printed share, scored as a 50/50
  blend of career total and per-game rate vs the pool's best; a stat the
  career never had (impossible-zero totals, pre-1974 STL/BLK, pre-1980
  3PM, no collected-box-score game for +/-) is dropped from his blend
  with the rest rescaled; +/- comes only from this repo's collected box
  scores because ESPN's career statistics carry none -- so it starts with
  the window (2010-11 NBA, 2010 WNBA) and a negative career +/- scores
  zero, never negative credit), **30%** official honours (ESPN's award
  types at points per win: the NBA's 20, MVP 6.0 down to Sixth Man-tier
  0.5; the WNBA's own 15-type table), **25%** peak (best season's
  per-game impact), **10%** championships (title count vs the pool's
  most among qualified players: champion-season rows plus verified
  official-record counts -- for the WNBA that overlay fills the
  1997-2000 Comets and 2001-2002 Sparks titles ESPN's Finals-MVP detail
  omits). Each component normalizes 0–100 against the best qualified
  player; qualified at ≥82 career GP in both leagues.
- **Honours are ESPN's official award names only.** Championships
  score as their own bounded component (🏆×N, normalizing against the
  pool maximum so Russell's 11 sets the ceiling); a ringless career
  scores 0 there (a fact, not a gap), and a count no source can confirm
  drops out with the score rescaling. All-Star game selections don't
  exist in ESPN's awards API, so they're never shown or scored either.
- **Honest gaps.** A career ESPN can't fully cover shows `🏆 —` instead
  of a ring count and blanks seasons/peak with the reason (e.g. the
  champion index starts in 1970, or a career's season rows start too late
  to trust); a career the collector's window never covered drops the +/-
  input from the production blend (named in the row's "no data" line);
  a missing component drops out of the score and the result rescales
  over the weights that are available.
- Explicitly labeled **not an official NBA ranking** (the WNBA pane says
  "not an official WNBA ranking"). Each row carries honour chips
  heaviest-first (top 5, then "+N more") and the four component scores
  behind the headline number. Known ESPN quirks are captioned on the
  page: for the NBA, ABA/NBA totals merged, the mislabelled blocks
  category, late-starting pre-1977 season rows, and ESPN's missing
  rebounds for 11 pre-1974 legends patched from the verified official
  record on career lines and season rows (counted in the source
  caption); for the WNBA, careers whose season rows can't be trusted
  show blank peak/seasons.

### Player Profile (`app/pages/4_Player_Profile.py`)

Up to four players per league tab (defaults to that league's GOAT top
four; a `?player=` deep link preselects the name in every tab whose
index carries it, others honestly fall back), each section at full
width so nothing is squeezed or hidden:

- **Career cards** in a 2×2 grid as **2K-style collectible cards**:
  centred portrait (team-logo CSS fallback) over an uppercase name
  banner, seasons/debut meta, the headline **OVR /100** (the GOAT
  score rounded onto its documented scale -- components normalize 0-100
  against the pool's best and the weights sum to 100, so it needs no
  rescaling; only the ladder's top 25 at ≥82 career GP carry one, other
  careers show an honest dash), a tale-of-the-tape spec panel (RANK =
  GOAT rank, FIGHTS = career games, MVPs = official MVP wins, TITLES =
  championships, PTS and the window-only +/-, each an honest dash when
  the index carries nothing) and a REB/AST/honours footer, with 2K-style
  corners: position + jersey number top-left, every career team
  top-right. Both corners are free of extra requests -- position/jersey
  ride `history.py`'s identity fetch (stored on the entry, so pre-upgrade
  bundles refetch once) and the teams come from `seasons_log`'s own team
  column.
- **Official accolades** as a pivot: one row per ESPN award type at the
  GOAT formula's honour weight (sorted heaviest first), one column per
  selected player, cells = that player's wins with BLANK where he never
  won it (never a zero), and the height sized to the rows so every
  honour is visible -- no scrollbar hiding rows -- plus the "not in
  ESPN's API" honesty caption.
- **Career progression**: an interactive plotly chart with metrics
  PTS/REB/AST/STL/BLK/MIN/FG%/3P%, per-game or season totals
  (percentages ignore the toggle). The x-axis is a **categorical season
  axis** (plotly would otherwise parse `2003-04` as a date and tick every
  3 months), so every selected player's arc lines up per season. An
  **Axis** toggle switches that grid to **Career year**: each player's
  seasons numbered 1, 2, 3 ... from his first (by chronology, never the
  row order ESPN returned), so careers from different eras compare on one
  chart instead of sitting in non-overlapping decades. Hover carries
  season, team, GP and value for every player at once (the calendar
  season stays in the hover on the career grid); the legend toggles
  players off and on; drag to zoom, double-click to reset.
- Per-season rows come from ESPN's athlete statistics (`seasons_log` in
  `data/dashboard_players.json`, `data/dashboard_wnba_players.json`);
  seasons ESPN doesn't cover draw no
  point, and a caption names the affected players instead of
  interpolating. Headshots and the index itself follow the league
  (`/headshots/wnba/...` URLs in the WNBA pane).

## UI pass (presentation layer)

All styling is one CSS block in `shared.inject_css()`, CSS-only with no JS:

- basketball-orange accent (`#F58426`, pinned in
  `.streamlit/config.toml` on the dark arena base) with hardwood as the
  second mark: the hero strip carries pure-CSS court markings -- the
  three-point arc (a huge ring centred off-canvas so only its left arc
  shows), free-throw circle, lane lines, backboard, hoop, and hardwood
  plank lines -- all at low opacity so the pills stay the reading focus,
- accent-gradient page title, hero strip with season and
  reader-local-today pills plus the consolidated freshness note,
- quiet metric tiles, accent-underlined tabs (inactive ones faded),
  uppercase section labels on an accent bar with wide spacing,
- charts rendered through one quiet config (`shared.CHART_CONFIG`): no
  floating Plotly modebar, no Plotly logo,
- freshness notes ending with their age ("(2 h ago)" -- `freshness_age`,
  computed at render from the same stamp the note displays) on the hero
  AND every `Source:` caption (`shared.source_caption`),
- slot chips, award-race/leader rows as a calm divider list (hover
  restores the card fill), and court cards whose stat tooltips
  are pure CSS (`:hover`), including the image fallback (headshot `<img>`
  over a team-logo `background-image`, so a CDN 404 just shows the logo);
- every color derived from Streamlit's own theme tokens
  (`--primary-color`, `--secondary-background-color`, `--text-color`, plus
  the local `--na-accent`/`--na-gold`/`--na-hardwood` palette at the top of
  the block), so a theme change can't break contrast;
- icons everywhere a section starts: tab labels carry one each
  (📅 Schedule & Scores, 📊 Standings, 🩹 Injuries, 🏆 Awards Ladder,
  🏟️ Court View), as do the page titles and every `shared.section()`
  header -- but the icons are DISPLAY-only, so `?tab=Court View` and the
  internal `tabs[...]` lookup keys keep matching the plain names;
- small screens: nothing is fixed-width (every table/chart takes
  `width="stretch"` with native horizontal scroll), the hero/court/
  bench strips wrap (`flex-wrap`) and race rows carry `min-width: 0`
  bodies; the profile card's stat grid auto-fits
  (`repeat(auto-fit, minmax(84px, 1fr))`) instead of forcing three
  columns on a phone, the name banner wraps long names, and one
  `@media (max-width: 640px)` block trims the fixed paddings and the
  shot-chart card width -- audited in code, with contrast verified
  against the pinned dark theme (smallest captions ≈7:1); real-device
  QA remains in the backlog;
- all transitions/animations disabled under
  `prefers-reduced-motion: reduce`.

## Fallback files the pages read

Every file below exists once per league: the NBA's keep their historical
names, the WNBA's insert `_wnba` right after a `dashboard_` prefix
(`dashboard_teams.json` → `dashboard_wnba_teams.json`) or before the
extension when there is none (`history_cache.json` →
`history_cache_wnba.json`) -- one rule, `leagues.named_path()`, shared by
the collector that writes them and the loaders that read them (the
`data/races_wnba/`, `data/schedules_wnba/` and `data/postseason_wnba/`
directories are the same
rule applied to whole folders).

| File | Written by | Read by |
|---|---|---|
| `data/dashboard_teams.json` | `refresh_dashboard_fallbacks.py` (live) | Teams-source hero note, team labels |
| `data/dashboard_standings.json` | same (live, zero-record gated) | Standings tab |
| `data/dashboard_injuries.json` | same (live `/injuries` -- current-season only, kept on fetch failure or shape change) | Injuries tab |
| `data/schedules/{season}.json` | same (local `schedule.csv` files, one per season across all 17; the WNBA's under `data/schedules_wnba/`) | Schedule tab, KPI next tip-off |
| `data/postseason/{season}.json` | same (local `postseason.csv` files: playoffs + play-in, one per season with a bracket; the WNBA's under `data/postseason_wnba/`) | Schedule tab's Postseason section (its one consumer) |
| `data/dashboard_schedule.json` | same (thin season index: labels + game counts + current season) | Sidebar default season, schedule fallback messages |
| `data/dashboard_positions.json` | same (local position map) | Court View formation |
| `data/dashboard_awards.json` | same (local award math: every collected season's races/leaders, all-time boards, all-history GOAT ladder) | KPI scoring leader, Awards Ladder, Court View, All-Time Stats, GOAT Rankings |
| `data/dashboard_hotform.json` | same (who's-hot board: last-window Game Score vs each player's own season mean, current season only) | Awards Ladder "🔥 Hot form" |
| `data/dashboard_players.json` | same (`history.py` all-history index: careers, honours, GOAT ranks, position/jersey, per-season Finals MVP winners, official race winners) | Player Profile, Awards Ladder (Finals MVP tracker, official-vs-algorithm verdicts) |
| `data/races/{season}.json` | same (daily race snapshots: one per UTC day, written only while a race moves; a finished season freezes after its first) | Ladder movement arrows, race-trend chart (all five races) |
| `data/processed/dashboard_leaderboards.json` | same (local totals + shooting splits) | committed artifact only; no page reads it since Season Leaders was removed |
| `models/metrics.json`, `models/proj_model.txt` | `train.py` | Sidebar Model & History mention (headline) |
