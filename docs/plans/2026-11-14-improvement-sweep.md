# Improvement Sweep — 2026-11-14

## Overview
Full-project review on branch `test` (three parallel read-only audits: backend, perf/ops/tests,
frontend/UX; load-bearing findings re-verified in source). The app is healthy — **422/422 tests
pass** in a throwaway container, and the 2026-09-11 audit's HIGH/MEDIUM security items and most
perf items are fixed. What remains is one backup-safety bug, a handful of scoping/MMR correctness
gaps, silent sync failures in the live game, a broken deck-editor print picker, and hygiene debt.

## Requirements
- Never lose data: backups for both channels must survive rotation.
- No cross-pod data exposure or mutation via the API.
- MMR must stay consistent when games are deleted, backdated, or played with borrowed decks.
- Live-game actions (life, flags, turn) must either reach the server or visibly fail.
- Follow CLAUDE.md conventions: unittest style, migrations in `run_schema_migrations()`, tokens in CSS,
  verify in the container, screenshot for life-counter UI changes.

---

## Wave 0 — Data safety (do first)  · risk: LOW code / HIGH if skipped

| ID | Finding | Location | Fix | Effort |
|---|---|---|---|---|
| O1 | **Backup rotation deletes the wrong files.** Cron prunes `commander-*.db`, which also matches `commander-test-*`; startup prunes `commander-` too, so cron and startup share one pool (startup keep=48 trims cron's 96). Verified: **0 test-DB backups** exist. | `scripts/backup_db.py:61`, `app.py:1414-1434` | Distinct prefixes (`cron-commander-`, `startup-commander-`, `startup-commander-test-`) with exact matching; regression test for rotation isolation. | S |
| O2 | 6,406 orphan `.db-shm` + 6,406 empty `.db-wal` (≈200 MB, 12.9k files) next to 101 `.db` backups. Integrity check opens WAL-mode copy, rotation deletes only `.db`. | `scripts/backup_db.py:49` | Set `journal_mode=DELETE` on the copy before checking; rotation removes sidecars. One-off cleanup of existing orphans **needs your sign-off**. | S |
| O3 | `APP_ENV=production` / `TRUST_PROXY=1` unset → `SESSION_COOKIE_SECURE` off; behind NPM all clients share one login rate-limit bucket (one attacker locks out everyone). | stable repo `docker-compose.yaml`, `app.py:87` | Set both on the **stable** service only (test stays HTTP). Prod config change — **needs sign-off**. | S |
| O4 | No compose `healthcheck`; a hung worker is never restarted. | `docker-compose.yaml` | Add healthcheck hitting a cheap route. | S |

## Wave 1 — Correctness & scoping (backend)  · risk: MEDIUM (touches MMR)

| ID | Finding | Location | Fix | Effort |
|---|---|---|---|---|
| B1 | **HIGH:** `POST /api/games` with `borrow=true` accepts *any* deck (other pods, retired, planned) and then mutates that deck's MMR. | `app.py:10727-10729` | Require deck owner in `allowed_player_ids`, reject retired/planned (mirror `app.py:9139`). | S |
| B2 | `/api/homepage` `total_games` and `last_game` are global — leaks another pod's winner/deck/art. | `app.py:8616, 8639` | Use `game_query_for_scope()`. | S |
| B3 | 5 unauthenticated, unthrottled endpoints trigger outbound Scryfall/Spellbook/gallery calls; `/api/card-art` writes to disk. | `app.py:4892-4896`, `8300` | Require login or add `@limiter.limit` each. | S |
| B4 | Deleting a game (web + API) never reverses MMR deltas or history → permanent drift. | `app.py:7195-7203`, `12939-12944` | Reverse `GameParticipant.mmr_delta`, drop history entries by `game_id`; plus a `scripts/recompute_mmr.py` (dry-run default) to repair existing drift. | M |
| B5 | MMR applied in insert order, history `date` = `utcnow()` not `game.date`; same deck twice in one game updates from a stale base. | `app.py:954-999` | Record `game.date`; reject duplicate deck per game; chronological replay via B4's script. | M |
| B6 | API-recorded games lose `borrowed_from_player_id`. | `app.py:10750-10753` | Carry it through `normalized_participants`. | S |
| B7 | `except Exception: pass` on ActiveGame delete — no rollback/log. | `app.py:9279, 9683` | Rollback + log. | S |
| B8 | Session without `session_version` is stamped rather than rejected; `GET /logout` CSRF-able. | `app.py:4911-4912` | Reject unversioned authenticated sessions; make logout POST (keep GET as confirm page). | S |

## Wave 2 — Live game reliability (frontend sync)  · risk: MEDIUM (game-night critical)

| ID | Finding | Location | Fix | Effort |
|---|---|---|---|---|
| F1 | Flag and turn pushes swallow errors (`catch(e){}`); `syncPushTurn` ignores `resp.ok`. A dropped pass-turn/monarch toggle silently never syncs. | `templates/life_counter.html:2272-2304` | Route through the same pending → confirm → backoff path life uses (`:2239`); show sync-failed indicator. | M |
| F2 | Phone panel `pushUpdate` retries unbounded; concurrent retry loops can resend a stale patch over a newer one. | `templates/player_panel.html:311-335` | Bounded retries + one latest-wins queue per field. | M |
| F3 | State poll returns full state every 2 s even when unchanged. | `app.py:9708` | `?since=<version>` → 204 (client already version-gates). | S |

UI verification: life-counter screenshot with all players (AGENTS.md checklist) + a forced-offline test.

## Wave 3 — UX polish  · risk: LOW

| ID | Finding | Location | Fix | Effort |
|---|---|---|---|---|
| U1 | **Print picker (bugs/ screenshots):** hover scales tile while selected uses hardcoded `#4a90d9`; preview sticks on last hover; basic lands fetch `unique=prints` first page only (175) → overwhelming/blank grid; `str(exc)` leaked to client; modal bg hardcoded `#1a1d2e`, stays dark in light theme. | `deck_editor.html:779-860`, `deck_editor.css:1097-1235`, `app.py:8417, 8443` | Unified hover/selected tokens, preview reverts on mouseleave, `unique=art` + cap with "show more", generic error, tokenized modal bg. | M |
| U2 | Touch targets <44px (commander-damage chips ~27px); missing aria-labels/labels. | `life_counter.css:1681`, `player_panel.html:54-57, 208-210`, `pods.html:39,94`, `admin_users.html:103,112`, `play_game.html:113-142` | Enlarge hit area; add labels. | S |
| U3 | Offline navigation shows browser error (pages never cached). | `static/sw.js:41-45` | Precache an offline page. | S |
| U4 | Hand-maintained `?v=` cache busting + SWR CSS → new HTML/old CSS after deploy. | `base.html:17-27` | Derive `v` from app version/file hash. | S |

## Wave 4 — Hygiene, perf, docs  · risk: LOW (except history rewrite)

| ID | Item | Fix | Effort |
|---|---|---|---|
| H1 | `.dockerignore` lists `static/mumei.jpg` etc. but files are at repo root (~3.2 MB shipped). | Fix paths. | S |
| H2 | Unreferenced tracked files: `app.py.bak`, `mumei.jpg`, `player-selection-mockup.png`, `saltmine-logo.png`, `static/bootstrap.zip`, `static/mtg-svg.zip`, `static/manifest.json.exclude`, `opencode.jsonc`, empty `OPEN_BUGS.md`. Move `MMR*.md` → `docs/`. | `git rm` after your OK. | S |
| H3 | `apk/` 1.1 GB / 64 APKs in git; `.git` ≈730 MB; 7 old 300–880 MB image tags. (TASKS R34) | Stop committing APKs (release storage/LFS); history purge **only with explicit sign-off**; prune old image tags. | M |
| H4 | CLAUDE.md drift (says ~5.5k lines/21 templates/3 tests; actual 13.4k/39/50, missing `browsing.py`, `commander_media.py`, `game_timers.py`). | Refresh. | S |
| H5 | `light_theme.css` has 9 `--stats-panel-*` tokens absent upstream; `browse.css` vs `browsing.css` overlap. | Sync to css-design; merge CSS. | S |
| H6 | ~400 hardcoded colors + 120 raw radii in per-page CSS (deck_editor 136, index 105, life_counter 103). | Tokenize incrementally, deck_editor first (with U1). | L |
| H7 | `/api/saltmine` full scan + parses every deck's tags globally. | Restrict to scoped deck ids; consider caching. | M |
| H8 | Untested: `/manual_game`, `/api/deck-import-preview`, password reset, all frontend sync JS. | Add unittest coverage alongside each wave. | M |
| H9 | TASKS R30 (notify co-participants), R31 (`added_by_user_id`), R32 (retention note), R33 (now has a consumer). | Decide keep/close; R33 likely closable. | S |

---

## Testing strategy
- TDD per item (RED first) in unittest style; run in a throwaway container from the built image
  (`--network none`, temp DB + `COMMANDER_ART_DIR`), never against `/data`.
- Rebuild test channel (`docker compose up --build -d commander-tracker-test` from stable repo) and smoke on :5001.
- B4/B5 recompute script: dry-run diff against a **fresh WAL-safe snapshot** of the test DB first; never prod without a hot backup taken immediately before.
- Wave 2/3: life-counter screenshot with all players; simulate network failure to confirm visible sync errors.

## Risks & mitigations
- **MMR repair changes historical numbers** → dry-run report first, user reviews diff, backup before apply.
- **Backup prefix change** orphans old-named files from new rotation → one-time migration/rename step, documented.
- **Sync queue rewrite** could regress game night → keep wire contract unchanged, feature-test with 4 clients.
- **Git history purge** is destructive and affects every clone → separate, explicitly approved step.

## Success criteria
- [ ] Both channels retain their own backup sets; no orphan sidecars accumulate
- [ ] Stable runs with secure cookies and per-client rate limiting
- [ ] No API path can touch decks/games outside the caller's pod
- [ ] Deleting a game leaves MMR identical to never having recorded it
- [ ] Failed flag/turn pushes are retried and visibly flagged
- [ ] Print picker usable for basic lands, consistent hover, correct in light theme
- [ ] Test suite stays green; new tests cover every fixed item
- [ ] CLAUDE.md matches reality

## Decisions needed from you
1. Approve the order (Wave 0 → 1 → 2 → 3 → 4), or reprioritize.
2. Sign-off for: orphan-sidecar cleanup (O2), stable compose env change (O3), removing stray tracked files (H2), APK/history strategy (H3).
3. B4/B5: reverse-on-delete only, or also run a full chronological MMR recompute over history?

---

## Status — 2026-11-14 (end of session)

Done on `test` (443+ tests green, verified on :5001):
`d163429` Wave 0 (O1, O2 code, O4) · `56b1e37` Wave 1 (B1–B7) · `d359507` Wave 2 (F1–F3, plus
public `/sw.js` + `/favicon.ico`) · `3a1190d` Wave 3 (U1–U4) · `0fad7f3` Wave 4 (H1, H4, H7).

Findings corrected during execution:
- F1: `syncPushFlagsForPlayer` is dead code — host flags are submitted at game end, not pushed live;
  only pass-turn was at risk.
- U1: the April screenshots predate the current picker; the blank Island grid no longer reproduces.
- U2: `admin_users.html` and `play_game.html` inputs were already labelled.
- B5 drift: a dry-run replay of a production snapshot found **0** decks differing (46 rated games).

Deliberately not done:
- B8: rejecting unversioned sessions (would log out old cookies and break the test-login pattern);
  logout-via-GET CSRF (impact is a forced logout only).
- H5 (needs a change in `~/mine/css-design`), H6 (large; do per page), H9 (product decisions).

Awaiting sign-off: O2 orphan sidecar cleanup in the stable backups dir, O3 stable env vars,
H2 `git rm` of stray files, H3 APK/history strategy, promotion of `test` → `main`
(the cron backup fix only takes effect once the stable checkout has the new `scripts/backup_db.py`).
