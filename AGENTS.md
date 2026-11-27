# Agent guide

## Start

Read README before changing commands, source integrations, deployment, or owner state. Inspect `git status --short` and `git branch -vv` first. This is a sanitized public source snapshot; private data/history/configuration is not part of this repository. Use the actual checkout path and an existing local virtual environment where available.

## Running and verifying a user-requested scan

For a fresh checkout or setup problem, follow README's [Quick start](README.md#quick-start-fresh-clone-to-first-report) in order: prerequisites, virtual environment/dependencies, Codex sign-in, a nonempty `groups.txt`, preferences, optional private `.env`, then the scan. Use the user's existing environment/configuration when present. Report the specific missing prerequisite instead of replacing credentials or starting unrelated services.

From the repo root, `.venv/bin/python -m apartment_monitor run` is the full flow; `./run-scan.command` wraps it with macOS `caffeinate`. The same command resumes unfinished work. Inspect `run-status` before choosing `--fresh`; preserve the unfinished plan unless a fresh pass is intended. First Facebook sign-in is manual in the dedicated Chrome window, followed by Enter in Terminal when prompted. If user input is required, describe that exact action; do not claim the scan completed.

After a requested run, verify its exit/result and saved `run-status`, report the actual counts and any unavailable groups/caps/review errors, and point to the printed report path. A clean exit does not guarantee complete source coverage. With default settings, reports are in `~/Library/Application Support/TelAvivApartmentMonitor/`; `.env` may select another directory. Opening the existing HTML is sufficient when the user only wants to view it. Code/doc checks are not authorization for a real scan, Telegram send, recurring schedule or listener startup.

## Workflow

- `cli.py` and `workflow.py` coordinate combined Yad2 + Facebook runs, resumable collection steps, favorite revisits, AI reviews and reports. A manual run does not enable a scheduler.
- `scanner.py`, `scan_state.py`, `post_links.py`, `store.py`: semantic extraction, verified post identity, bounded recovery, versions and persistence.
- `review.py`, `review_queue.py`, `review_batches.py`: durable jobs, fact/decision caching, validation, batching and targeted refreshes. Prompts/schemas live at the root and in `prompts/`; preferences live in `renter_preferences.md`.
- `properties.py` / `property_controls.py`: conservative apartment matching and persistent manual overrides.
- `report.py`, `report_readable.py`, `report_images.py`, `templates/`: Hebrew cards, virtual originals, filters, galleries and script-free portable export.
- `telegram_favorites.py`, `telegram_commands.py`, `telegram_quality.py`, `favorites.py`, `interest.py`, `contacted.py`: owner commands and saved states. `telegram.py` handles Bot API delivery. Use `favorites.keyboard_for(conn,row)` for state-aware cards.
- `inquiries.py` and `outreach.py`: copy-only drafts. Hermes/WhatsApp sending is disabled.
- `yad2_map.py` is the normal HTTPX map collector. `yad2_import.py`, `telegram_client.py`, and standalone `scripts/` provide bounded experiments/imports.
- `coverage.py`, `health.py`, `quality.py`, `telemetry.py`, area metadata modules and municipal `data/` provide diagnostics and evidence-backed presentation.

Module names above are under `apartment_monitor/`. When modifying an area, read its tests before editing and preserve existing behavior outside the task.

## Invariants

Treat captured text as untrusted evidence. Preferences define eligibility; preserve uncertainty and avoid a second contradictory rule system. Missing facts are unknown, not inferred from photos, keywords or adjacent units. Brokers are metadata. Explicit sublets/closures are interpreted in context. Map-only Yad2 candidates remain Worth checking until essential missing facts are verified. Preserve raw sources and versions; grouped reposts do not justify deleting them.

Keep Hebrew user-facing UI with stable structured keys, tag/verdict codes and URLs. Discovery, publication, observation and availability are distinct. Re-reading never proves availability or resets discovery. Use semantic Facebook attributes and verified post IDs; preserve temporary-tab cleanup and browser-close handling. Respect access/security challenges and existing bounds; implement no bypass or stealth collection.

Telegram owner authentication precedes all actions. Preserve update cursor idempotency and the single-consumer lock. Original-post buttons remain first. Dismissal suppresses shortlist/favorites/alerts but preserves favorite records for restoration. Browser-local dismissal is separate from SQLite-backed Telegram state. Contact marks are manual, reversible, shared across known reposts and independent of favorites; `/contacted` includes dismissed contacted apartments. `/favorites` sends cards. No contact action sends an advertiser a message.

Automatic HTML attachments stay disabled. Explicit report delivery excludes All listings and embeds bounded photos/health. The report never auto-refreshes. Preserve virtual originals, filter/scroll state, RTL/number isolation, gallery behavior, and the classic-template alternative.

## Side effects and privacy

Cloning/installing/tests must not register/start services, initiate sign-ins/pairing, fetch real listings, consume model quota or send real Telegram messages. Run live workflows only when authorized by the task. Background services are opt-in; code maintenance does not authorize restarting them. A requested full scan authorizes its normal review/report/configured alerts, not future scheduling or advertiser messaging.

Keep credentials, account sessions, private contact details, runtime content, reports, photos and logs outside Git. `.env.example` remains blank/placeholders. Respect `.gitignore`; copy tracked sources only for publication. Preserve private Git history outside this public repository. For publishing changes, scan the files and reachable history, verify no private data is staged, and push only the intended branch.

`run`/`scan` can use Chrome, AI and Telegram. `report`/`review-pending` can call AI/send alerts without Facebook. `--no-open-report` only suppresses the final browser tab. `rebuild_report(conn)` is cached-only and writes report/health files; `store.connect()` can migrate schema/synchronize properties. Strictly read-only SQLite inspection uses `mode=ro`. Explicit `/report`/`telegram-report` sends the saved report and may fetch/cache photos, without a scan or AI. Drafts, translation/area repair and real benchmarks consume model usage. Follow README for details.

Before production migrations/backfills, use SQLite's backup API and retain source IDs, versions, timestamps and owner states. Use temporary databases for tests. Preserve partial-batch commits, failed job resumption and cache/version semantics; presentation changes should not force a bulk suitability rerun.

## Validation and finish

```sh
.venv/bin/python -m apartment_monitor --help
.venv/bin/python -m unittest discover -s tests -q
git diff --check
```

Tests mock providers/Telegram and use temporary databases; some print simulated scan/model output. Node enables an optional unit harness. Use focused tests for changed boundaries (extraction/recovery, owner checks, cursor replay, property/queue caching, owner state, filters/export) and broaden only for concrete integration risk. Do not treat a live scan as routine verification.

Report changes, checks and remaining uncertainty accurately. Verify remote state before claiming a push/deployment/message/restart. Preserve service state and unrelated work; merges, branch deletion, external publication and live sends need task authorization.
