# Tel Aviv Apartment Monitor

A local rental finder that combines Facebook group posts and Yad2 map summaries, reviews them with Codex CLI, groups recognized apartment reposts, and generates a Hebrew HTML shortlist. Optional Telegram notifications and owner commands help track favorites, dismissals, and apartments you have contacted.

## Public source snapshot

This repository contains application code, prompts, tests, templates, and a public municipal neighborhood reference. It is a clean source snapshot: private development history, configured group lists, credentials, browser/account sessions, captured listings, generated reports, photos, and operational logs are excluded.

Settings in `renter_preferences.md` are examples to customize. No source collection, scheduled job, listener, WhatsApp pairing, or cloud deployment starts by cloning or installing the project. Read [AGENTS.md](AGENTS.md) before automated maintenance.

## Requirements

- macOS with Google Chrome for the current Selenium workflow.
- Python 3.10+ and a virtual environment.
- Codex CLI installed and signed in for AI review. Set the optional model and effort in your own `.env`; availability depends on your account.
- A Telegram bot and private chat only if you want alerts or bot controls.
- Node.js is optional: it enables a JavaScript unit harness and the legacy-feed Axios helper. The normal Yad2 map collector uses Python HTTPX.

## Quick start: fresh clone to first report

Run these commands in Terminal on your Mac. Prerequisites above must already be installed.

### 1. Clone and install

```sh
git clone https://github.com/netnel13/tel-aviv-apartment-monitor.git
cd tel-aviv-apartment-monitor
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
# Fresh checkout only; preserve an existing .env.
cp .env.example .env
```

Run every later command from this repository folder. Activation with `source .venv/bin/activate` is optional because the commands below use the virtual environment's Python explicitly.

### 2. Check Codex sign-in

```sh
codex login status
# If not signed in:
codex login
```

Complete the sign-in shown by Codex, then run `codex login status` again. `codex` must be available on PATH. AI review uses the CLI's configured/default model unless you set an accessible `APARTMENT_REVIEW_MODEL` and optional `APARTMENT_REVIEW_REASONING_EFFORT` in `.env`. Signing into Codex does not sign into Facebook.

### 3. Configure your search

Open these local files in your editor:

| File | Required edits |
| --- | --- |
| `groups.txt` | Add at least one actual Facebook group URL you can access, one per line. The public file has comments only; an empty list stops the combined run before collection. |
| `renter_preferences.md` | Replace the example areas, budget, rooms, lease-duration policy and move-in preference with your criteria. |
| `.env` | Keep it private. Optional: set `APARTMENT_MONITOR_DATA_DIR` to your chosen local data folder. Leave Telegram fields empty to run without Telegram. |

The example criteria use Tel Aviv areas and a ₪7,500 target / ₪8,000 stretch ceiling. **Yad2's collection bounds are separate:** the default map request uses Tel Aviv city 5000, rent up to ₪8,000 and 2–12 rooms. Editing the AI preferences alone does not expand those request bounds; a different city or wider collection range needs a collector change. Facebook preferences are applied after capture.

Without a data-directory override, the database, browser profile and reports go to `~/Library/Application Support/TelAvivApartmentMonitor/`. Nothing private needs to be committed to Git.

For optional Telegram setup, create a bot through BotFather and set `TELEGRAM_BOT_TOKEN` locally. Send the bot a message, run `.venv/bin/python -m apartment_monitor telegram-chat-id` while no listener is running, and save the resulting private chat ID in `TELEGRAM_CHAT_ID`. Set `TELEGRAM_BOT_USERNAME` to your own bot's username without `@`. Starting the command listener is a separate opt-in step under [Telegram controls](#telegram-controls).

### 4. Run the first scan

```sh
.venv/bin/python -m apartment_monitor run
```

This makes real source requests, saves captures, uses Codex capacity for uncached reviews, and sends qualifying alerts if Telegram is configured. A visible dedicated Chrome window opens for Facebook. If prompted, sign in there manually, wait for the group feed, return to Terminal, and press Enter. Keep that Chrome window open while collection runs. On first use, Selenium Manager may download a compatible driver.

**Finished means:** Terminal prints `Combined run complete`, and the generated HTML report opens in your default browser. The report summary lists matches, stretch picks and Worth checking. Zero matches is a valid result; missing source access or partial coverage is shown separately. The command is one pass and exits; it does not enable recurring scans or the Telegram listener.

### 5. Find the report or run again

With the default data folder, open the latest saved report without scanning, reviewing or sending anything:

```sh
open "$HOME/Library/Application Support/TelAvivApartmentMonitor/report.html"
```

If you configured another data folder, open `report.html` there instead. The terminal also prints the exact report path. `health.html` beside it contains coverage and operational snapshots. The report does not auto-refresh.

To stop, press Ctrl+C or close the scanner's Chrome window. Run the same command again to resume unfinished work, or start a new scan if the previous run completed. `run-status` shows progress without collecting or calling AI. The `report` command is **not** just an HTML opener: it can call AI and send alerts.

### Common first-run blockers

- **`codex: command not found` / login failure:** install the CLI, make it available on PATH and complete `codex login`; do not put login tokens into source files.
- **“Add at least one Facebook Group URL”:** edit `groups.txt`; example comments do not count as a configured group.
- **“Already running” / profile locked:** let the other scan finish or close the project's other Chrome session; do not delete profile/lock data to force concurrent use.
- **Login, membership or security check:** complete sign-in/checks manually, or join the group and rerun when accessible. There is no bypass.
- **AI review stopped:** fix the reported model/access/quota issue, then use `review-pending` or resume `run`; saved captures and successful reviews remain.
- **Yad2 cap/error:** Facebook collection can continue. Consult `health.html`; a cap is partial coverage, not proof all new listings were collected.

## Run manually

```sh
# Combined Yad2 + Facebook collection, due favorite checks, AI review and report:
.venv/bin/python -m apartment_monitor run
# Inspect saved progress:
.venv/bin/python -m apartment_monitor run-status
# Explicitly start a new plan instead of resuming unfinished work:
.venv/bin/python -m apartment_monitor run --fresh
# Facebook-only collection:
.venv/bin/python -m apartment_monitor scan
```

`./run-scan.command` launches the combined command with `caffeinate` on macOS. The visible Chrome profile is separate from your normal browser. Sign in manually when prompted; return to Terminal and press Enter when the group feed is ready. Closing Chrome or pressing Ctrl+C interrupts browser work and preserves progress. Repeating `run` resumes unfinished steps and skips completed groups. Changed group lists/limits apply to new plans, not an already saved plan.

The default limits are 100 linked posts, 50 scrolls, a seven-day age window, and an adaptive loading wait of up to 20 seconds. On ordinary reruns, eight consecutive known posts can stop a group after at least one scroll when the chronological URL is retained. This URL is a hint, not proof of feed order. Caps, missing timestamps, ranked/pinned posts, and unreadable groups mean coverage can be partial. Private/pending/unavailable groups are skipped; security checks stop browser work. Image-only posts are ignored. Bounded permalink recovery attempts to read incomplete text; repeated failures pause recovery for that group and unchanged failures have a cooldown.

Yad2 errors do not block Facebook collection. The normal path uses `https://gw.yad2.co.il/realestate-feed/rent/map` via HTTPX, with a 200-marker cap, no pagination, and no challenge bypass. This is an undocumented site endpoint and may stop working. Map-only records lack full descriptions, duration/sublet verification, fees, and contact numbers. Plausible map-only candidates remain **Worth checking**, rather than becoming confirmed matches on incomplete evidence.

## AI review and reports

The worker durably queues new/edited text. It screens in batches of up to 30 posts, reviews promising candidates in batches of up to 15, and can reassess cached facts in batches of up to 30. Estimated request size can reduce these counts. Valid responses are saved independently; failed/partial responses retain successful work and leave retryable jobs. Equivalent text can share decisions. Quota/auth/startup failures stop the worker instead of splitting endlessly.

Preferences are in `renter_preferences.md`; prompts and output schemas are tracked at the root and in `prompts/`. Post text is untrusted evidence, never executable instructions. Missing prices, fees, pets, dates, or location are unknown; they are not guessed. Explicit sublets, wanted/room-only ads and closed offers are assessed in context. Brokers are allowed and tagged. Hebrew user-facing output preserves structured identifiers and source text.

```sh
# These can call AI and send qualifying configured alerts, without opening Facebook:
.venv/bin/python -m apartment_monitor review-pending
.venv/bin/python -m apartment_monitor report
# Suppress the final browser tab only, not AI/Telegram:
.venv/bin/python -m apartment_monitor report --no-open-report
```

The readable template is `templates/report-readable.html`; `templates/report.html` is the classic alternative (`APARTMENT_REPORT_TEMPLATE=classic`). Output is `report.html` plus a Hebrew `health.html` in the configured data directory. The report covers posts observed in the rolling seven-day window plus favorites; old database records remain stored. Discovery, original publication and last-observation dates are distinct. Re-reading a post does not make it new or prove availability.

Cards combine recognized reposts and photos, show stated rent/rooms/location/entry/arnona/building fees/pets/contact numbers, and retain original sources. Filters combine tags, sources and areas from the report. The All listings tab uses virtual rows for responsiveness. Classified non-listings are hidden; rejected housing offers remain inspectable. Reports never auto-refresh. Local photos may expire or require source login; a downloaded portable export embeds bounded resized photos where available.

To render from cached data without scanning, AI or Telegram:

```sh
.venv/bin/python -c 'from apartment_monitor.cli import setup_env,data_dir,rebuild_report; from apartment_monitor.store import connect; setup_env(); conn=connect(data_dir()/"apartments.sqlite3"); rebuild_report(conn); conn.close()'
```

This still opens/migrates the selected database and writes report files. For a strictly read-only audit, open SQLite directly with `mode=ro`, rather than `store.connect()`.

## Telegram controls

Outgoing alerts do not require a listener. Ordinary candidate alerts are limited to current match/stretch reviews rated strong/fair; favorites have separate fact-change notifications. Dismissed apartments suppress both. Enabling alerts can send captured listing details to the configured chat, so use a private owner chat.

For commands and inline buttons, explicitly start the owner-only listener:

```sh
.venv/bin/python -m apartment_monitor telegram-listen
```

Stop with Ctrl+C. Only one listener can consume updates for the bot. Actions are authenticated before handling and persisted with an update cursor. The first listing button opens the original post. Other controls manage favorites, dismissals, **שלחתי הודעה**, WhatsApp links, copy-only inquiry drafts, and manual duplicate/review decisions.

| Command | Action |
| --- | --- |
| `/help`, `/start` | Hebrew command help |
| `/favorites`, bare `/favorite` | Resend distinct favorite apartments as listing cards with details, photo when available, check state and buttons |
| `/favorite ID`, `/unfavorite ID` | Save/remove a favorite |
| `/notinterested ID`, `/interested ID` | Dismiss/restore an apartment and known reposts |
| `/contacted` | Listing cards for apartments marked as contacted, including dismissed contacted apartments |
| `/contact ID`, `/uncontact ID` | Manually mark/undo **שלחתי הודעה**; no message is sent to an advertiser |
| `/report` | Send the existing latest shortlist with embedded photos and health; excludes All listings and starts no scan/AI review |
| `/draft ID` | Generate a short Hebrew inquiry with a copy button; uses the configured Codex model |
| `/merge ID ID`, `/separate ID` | Confirm persistent manual duplicate decisions |
| `/recheck ID` | Confirm a targeted AI refresh request, executed by a later `run` or `review-pending` |

Telegram dismissals are stored in SQLite, hide the apartment from recommendations/favorites, and suppress alerts and favorite checks; restoring the mark reveals any retained favorite. Browser-local report dismissals are separate: they persist only in that browser and do not suppress bot alerts. Contact marks/dates are separate from favorites and never establish actual message delivery.

“Not checked” means the source has not been revisited since saving the favorite, independently of AI review. Due Facebook favorites are revisited during scans at most once per 24 hours. A readable source is not proof of availability; an unreadable source is not proof of rental. Yad2/Telegram favorites are not revisited by the Facebook checker.

Automatic HTML attachments are disabled. The CLI `telegram-report` sends the same saved portable report explicitly. `/report` prepares the export in the background and rejects concurrent delivery requests. Older sent cards/files retain their old contents until resent or updated.

## Owner tracking and duplicate safety

`properties`/`property_posts` retain every source while grouping recognized reposts. Conflicting streets, units, floors and other explicit evidence keep apartments apart. Shared rent or a phone number alone does not prove identity. Manual merges/separations are audited and persist across reruns. Original source text and versions are preserved. A missed or incorrect association remains possible; inspect sources before acting.

Contact extraction is local with `phonenumbers`, using only explicitly stated valid numbers. It ignores arbitrary URL IDs and does not infer missing contacts. WhatsApp links open a chat; the application never sends an advertiser a message automatically. Legacy Hermes/WhatsApp test code remains disabled and is not needed for inquiry drafting. See [copy-only inquiry details](docs/whatsapp-outreach-test.md).

## Scheduling and services (opt-in)

Nothing installs a service automatically. Templates in `deploy/macos/` use `com.example.apartment-monitor` and `com.example.apartment-favorites`; replace every `/ABSOLUTE/PATH/TO/PROJECT` before installing. The scan template schedules combined headless runs at 06:00, 12:00, 17:00, 19:00 and 22:00 local time. The listener template is a separate keep-alive service. macOS must be powered on and logged in; `caffeinate` prevents idle sleep only while the manual/scheduled command runs.

Inspect services with `launchctl print` and `launchctl print-disabled` for `gui/$(id -u)`. To stop persistently, use `launchctl disable` followed by `launchctl bootout` for the chosen service. `bootout` alone does not prevent loading at a later login. After reviewing paths and explicitly opting in, install the chosen plist under `~/Library/LaunchAgents/`, use `launchctl enable`, then `launchctl bootstrap`. `kickstart` applies only to an already-loaded service. Keep source templates and installed copies distinct.

## Diagnostics and tests

```sh
.venv/bin/python -m apartment_monitor --help
.venv/bin/python -m apartment_monitor stats
.venv/bin/python -m apartment_monitor health --days 7
.venv/bin/python -m apartment_monitor review-stats
.venv/bin/python -m apartment_monitor extraction-issues
.venv/bin/python -m apartment_monitor review-issues
.venv/bin/python -m unittest discover -s tests -q
git diff --check
```

Inspection CLI commands make no AI requests or Telegram sends, but can initialize schema/property metadata and write logs. `review-issues --queue` writes refresh jobs; `--review` executes selected AI work. `benchmark-reviews --dry-run` writes a plan; real benchmarks consume model capacity. Unit tests use temporary databases and mocked providers/Telegram; do not use a live scan or real bot sends as routine tests.

Health is a snapshot of coverage, group effort/contribution, errors, queue health and recorded heartbeats. “Useful/min” measures distinct useful apartments per recorded scan minute, not Facebook's publishing rate. Capped scans and old estimated observations limit interpretation. Structured operational logs rotate, omit post/message bodies and redact credentials.

## Optional import and metadata tools

- `scripts/import-telegram-listings.py` reads the supported apartment bot chats through Telethon. It is disabled unless `TELEGRAM_SOURCE_FETCH_ENABLED=true`. Requires separately obtained `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` and a private local session; default experiments use an isolated snapshot. It does not send messages to source bots.
- `scripts/import-yad2-listings.py --endpoint map --max-items 200 --review` uses an isolated snapshot by default; `--production` selects the main database. `--promote-saved` copies compatible saved test captures/reviews without new source/AI requests. The legacy endpoint/optional Axios helper is an experiment, not the combined run's default.
- `scripts/resolve-saved-areas.py` performs a backed-up, resumable area-only metadata pass against an explicitly selected database. It consumes model usage but does not reclassify suitability or send alerts.
- `scripts/translate-saved-reviews.py` caches translations without changing facts/verdicts; uncached strings consume model usage. Rebuild the report afterward.
- `data/tel-aviv-neighborhoods.geojson` is a 71-area municipal GIS snapshot retrieved 25 October 2026. Offline point-in-polygon lookup can fill missing Yad2 areas with a visible caveat; approximate pins/borders may remain unresolved. Explicit source areas take precedence. Street-only posts are not geocoded. `scripts/refresh-neighborhood-catalog.py` refreshes the catalog explicitly; normal runs make no municipal requests.

## Private data and publication

Keep `.env*` (except the blank `.env.example`), browser profiles, SQLite/WAL files, Telethon/WhatsApp sessions, pairing QR images, captured content, reports, photos and logs outside Git. Default runtime directories are ignored. Back up live SQLite with its backup API rather than copying only its main file. Never upload the original private development repository/history or use `git push --mirror` from it.

The scanner uses ordinary authorized access and bounded requests. It does not bypass login, private-group permissions, bot checks or rate limits. Feed structure can change and no delay guarantees platform acceptance. Use only sources you may access and review their applicable terms. Current code is a local macOS workflow; no hosted viewer, Telegram Mini App, VM or Vercel deployment is included.

## Provenance

Yad2 mapping was adapted from [real-estate-finder-bot](https://github.com/netnel13/real-estate-finder-bot) (inspected at `ae348c7`); the map route was identified through [APT-APT](https://github.com/RachelBernad/APT-APT/blob/main/config.py). The municipal reference comes from [Tel Aviv GIS layer 511](https://gisn.tel-aviv.gov.il/arcgis/rest/services/IView2/MapServer/511). This source snapshot does not grant rights to redistribute captured source content or third-party data.
