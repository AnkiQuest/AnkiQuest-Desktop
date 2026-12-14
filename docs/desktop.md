# Desktop compatibility and packages

AnkiQuest supports Anki 24.11 and newer with Qt 6. The add-on manifest sets
`min_point_version` to `241100`. For security fixes, use the current stable
Anki release. [Anki release notes](https://github.com/ankitects/anki/releases/latest)

## Run the checks

Run the add-on and screenshot tests with Anki 26.9.4 and Python 3.12.
The pinned `aqt[qt]` extra supplies its matching Qt, WebEngine and SIP.

CI compares each screenshot with the stored drawing of its exact base commit.
When the Anki or Qt pin changes, CI redraws that same base with the new renderer
and compares every screen and pixel with the PR. The `screenshot-renderer-baselines`
artifact contains the original and redrawn images for review.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r tests/requirements-anki-26.9.4.txt
ankiquest-ci server-data
cargo run --locked --manifest-path tools/package-addon/Cargo.toml -- art
cargo run --locked --manifest-path tools/package-addon/Cargo.toml -- rules
python -m pyflakes addon
PYTHONTZPATH="" QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
cargo run --manifest-path tools/package-addon/Cargo.toml -- --output ankiquest.ankiaddon
```

On Windows, activate `.venv\Scripts\Activate.ps1` and set
`$env:QT_QPA_PLATFORM = "offscreen"` before running the tests. Both CI jobs
set `PYTHONTZPATH` to an empty string so Python uses the pinned time zone
data for the rollover and daylight saving tests.

**Desktop (Anki 24.11)** reads the official 24.11 release files on a current
Python interpreter. It verifies the hashes of the Anki and Qt wheels, then
reads the Python source and Qt declarations as data. It checks add-on syntax
against Python 3.9's grammar, host imports, hook names, main-window services
and the timer and collection signatures used in the smoke test. It also
runs the add-on tests that use stand-ins on Python 3.9, with the shared
server fixtures, companion pictures and signed heatmap rules. This includes
importing every add-on module with stand-ins for Anki and Qt. CI does not
run Anki 24.11 itself.
The current Anki release covers real host behaviour and rendering.

```sh
python -m unittest discover -s tests -p anki_24_11_api.py -v
ankiquest-ci server-data
cargo run --locked --manifest-path tools/package-addon/Cargo.toml -- art
cargo run --locked --manifest-path tools/package-addon/Cargo.toml -- rules
python3.9 -m pip install -r tests/requirements-timezone.txt
PYTHONTZPATH="" python3.9 tests/without_anki.py -v
```

For an offline run, set `ANKIQUEST_24_11_WHEELS` to a directory containing
the four files listed in `tests/anki-24.11-sources.sha256`.

**Desktop (Anki 26.9.4)** uses the release packager and runs the following checks.

- Every add-on unit test, including real Qt dialogs in separate processes.
- The whole packaged add-on, installed through Anki's real `AddonManager` into
  a temporary profile with a real collection, task manager, progress manager,
  menus and main window. The smoke checks the add-on's `gui_hooks` and direct
  `mw` attribute paths, renders the deck-list entry and calls the scheduler,
  timebox and timer APIs. It does not start Chromium or claim to test a full
  interactive Anki session.
- Recorded server responses in `test_desktop_contract.py`, plus the activity,
  board and social fixture tests. These exercise profile/upload day verdicts,
  rank/share words, every board shape, notifications, activity, goals, decks,
  capabilities and conquered-card actions. `wins.json` cross-checks the win
  IDs used by notification shares and card-image URLs; desktop does not list
  `/api/wins` itself. The recordings come from AnkiQuest-Server master (see
  [Server data](#server-data)), where the server regenerates and verifies
  them.
- Upload/reconcile/refresh regressions in `test_deck_completion.py` and
  `test_addon_uploads.py`; feedback, conquest paths and web navigation in
  `test_desktop_board.py`; clipboard text in `test_addon_sharing.py` and
  `qt_moments.py`.

The **Add-on archive** job publishes `ankiquest-addon` as a downloadable PR
artifact. PR and release builds use the same packager, `tools/package-addon`;
`--ankiweb` builds the AnkiWeb upload. Archives omit local
`meta.json`, caches, tests and hidden files, and include `version.json`,
`build.json` and a manifest `human_version`. The latter is verified through Anki's installed
metadata, and Settings shows the same version. A source checkout says
**Local copy**. For a stable release, hill or Aldana creates the `addon-N` tag.

When Anki releases a new version, update the current requirements, runtime job
and both screenshot jobs together. Verify the release's own Qt extra, the
full add-on suite, the 24.11 source checks and a normal interactive study
session before claiming support. Add an upper version bound only for a
reproduced incompatibility.

## Server data

The add-on tests run against AnkiQuest-Server `master`. They read:

- `tests/fixtures/*.json`: Server's `tests/fixtures/`, the rules both
  clients test against.
- `tests/api-examples/*.json`: Server's `docs/api/examples/`.

Neither is committed. AnkiQuest/Infra's `ankiquest-ci` copies them from a
shallow, sparse clone of `master`. Both Desktop jobs do this before the
tests:

```sh
cargo install --locked --git https://github.com/AnkiQuest/Infra ankiquest-ci
ankiquest-ci server-data
```

To test a server change before it reaches `master`, copy from its
checkout instead:

```sh
ankiquest-ci server-data --from ../AnkiQuest-Server
```

Never add a fixture or example here: change Server first. A server change
that breaks these tests is fixed in the same change, or the add-on is
updated right after.

## Companion pictures

The add-on's pictures (`addon/art/<name>.png`, faces included) and
Anki-tan's licence for hers
(`addon/art/LICENSE-Anki-tan.md`) are not committed. They come from the
`addon-art.zip` asset of the [AnkiQuest-Art](https://github.com/AnkiQuest/AnkiQuest-Art)
release that `ankiquest-art.json` pins, with its SHA-256. AnkiQuest/Infra
updates the pin when Art publishes a release; don't edit it by hand.

The packager unpacks the pictures and the licence into `addon/` before
every build, replacing those of an earlier run, and fails if the licence
is missing. To run the add-on or its tests from a
checkout, fetch them once, and again after the pin changes:

```sh
cargo run --locked --manifest-path tools/package-addon/Cargo.toml -- art
```

The asset is downloaded with `curl` into `ANKIQUEST_ART_CACHE`, by default
`ankiquest-art` in the user's cache folder, under its SHA-256, so later
builds work offline. Every use checks the hash against the pin. To try a
release that is not published yet, set `ANKIQUEST_ART_DIR` to a folder
holding its assets (from AnkiQuest-Art's `tools/release/build.sh`); they
are checked against the pin the same way.

CI keeps that folder in the Actions cache, keyed by the SHA-256 of
`ankiquest-art.json`, so each pin is downloaded once. Pull requests and
merge groups only restore it; the add-on archive job on `master` saves it.

Where a companion has no master for a pose, the add-on shows the fallback
the pinned AnkiQuest-Art release's `poses.json` (copied beside the code by
`-- art`) names; a core pose not drawn yet shows the core pose its
`core_fallbacks` name, read by `addon/moods.py`.

## Shared rules module

The heatmap's colour levels come from the shared rules' WebAssembly module
(`addon/rules/ankiquest_rules.wasm`), AnkiQuest-Server's `crates/rules`
built for the pages Anki shows in Qt WebEngine (`docs/shared-rules.md` in
AnkiQuest-Server). `addon/rules.py` inlines it into a page, which compiles
it and calls its exports; every Anki the add-on supports has a WebEngine
that runs WebAssembly, so there is no Python copy of those rules.

The module is not committed. The add-on uses AnkiQuest-Server `master`,
so the packager takes the newest `rules-<N>` release at every build: it
lists AnkiQuest-Server's releases (with `GITHUB_TOKEN` when set, for the
API's rate limit), downloads the release's `SHA256SUMS` and the module,
checks the module against it and against the release's build provenance
attestation, and writes the tag and hash to `addon/rules/release.json`,
which the archive carries. Downloads are cached by SHA-256 in
`ANKIQUEST_RULES_CACHE`, by default `ankiquest-rules` in the user's cache
folder, and only once their attestation verified; a cached asset is used
again without network. For a checkout:

```sh
cargo run --locked --manifest-path tools/package-addon/Cargo.toml -- rules
```

To rebuild an archive with the rules it shipped, set `ANKIQUEST_RULES_TAG`
to the tag in its `rules/release.json`. To try a release that is not
published yet, set `ANKIQUEST_RULES_DIR` to a folder with its assets and
`SHA256SUMS` (from AnkiQuest-Server's `crates/rules-wasm/build.sh`).

The attestation is the release's `ankiquest_rules.sigstore.json`, a
Sigstore bundle. The packager runs the GitHub CLI on each downloaded asset:

```sh
gh attestation verify <asset> --bundle ankiquest_rules.sigstore.json --repo AnkiQuest/AnkiQuest-Server \
  --cert-identity https://github.com/AnkiQuest/AnkiQuest-Server/.github/workflows/rules-release.yml@refs/heads/master \
  --cert-oidc-issuer https://token.actions.githubusercontent.com
```

It accepts an asset only when the bundle verifies against Sigstore's
public trust root, its certificate was issued to AnkiQuest-Server's
release workflow on `master`, and the asset's SHA-256 is one of its
subjects. `SHA256SUMS` alone can be replaced together with the assets.
With the bundle given as a file, `gh` needs no login and no API call, but
it must be installed (GitHub's runners have it). A folder in
`ANKIQUEST_RULES_DIR` is trusted as it is, without an attestation.

`tests/qt_heatmap_rules.py` runs the fixture's `intensity_cases` through
the module in WebEngine, with the loader the pages use.

Rules Python needs synchronously, outside a page, use the same crate as a
UniFFI library: today's day verdict (`addon/day_verdict.py`), with deck
names to follow. The release carries the library of each platform Anki
24.11 and newer run on (Linux x86_64 and aarch64, Windows x86_64, macOS
arm64 and x86_64) and its Python bindings; the packager takes them from
the same release as the module, checks them against its `SHA256SUMS`,
writes each library to `addon/rules/<platform>/` with a copy of the
bindings, and lists them in `release.json`. `addon/native_rules.py` loads
the one for the running platform. The bindings load the library with
`ctypes`, so one library serves every Python version. Windows locks a
loaded library's file, which would stop Anki from updating the add-on, so
there it is loaded from a copy in the temporary folder. On another platform
the day verdict is unknown. `tests/test_day_verdicts.py` runs
`day_verdicts.json` through the library.

## API audit

The original audit exercised both installed releases. CI now runs the smoke
test on 26.9.4 and checks the 24.11 source declarations.

| API | Finding |
| --- | --- |
| `QNetworkCookie` | The add-on imports it directly from `PyQt6.QtNetwork`. CI checks the declaration on 24.11 and the import on the current release. |
| `mw.progress.timer` | Both accept `repeat` and `parent`. The smoke calls that signature; the old `TypeError` fallbacks are removed. |
| `mw.col.startTimebox()` | Both expose this collection API; the smoke calls it on a real collection. |
| `col.get_config("rollover", 4)` | Both map this legacy key to scheduling preferences. The smoke sets a non-default rollover of 7 through `set_preferences()` and reads 7 through this call. |
| `gui_hooks` / `mw` | The smoke checks names collected from the add-on source against real objects. Timers and collection behavior have additional regression coverage. |

## Update ownership and AnkiWeb

The packager writes the update source into the archive's `build.json`:
`--updates github` for the GitHub release and nightly archives, `none` for
`--ankiweb` (AnkiWeb updates add-ons itself) and for every build that does not
ask (`--ankiweb --updates github` is refused). The add-on reads it once into
`updates.UpdateSource`. With `none` there is no daily check, no **Check for
updates** entry, no channel picker and no download or install; Settings shows
**Updates: none**. A missing or unknown `build.json`, as in a source copy, is
`none`. Anki identifies AnkiWeb installations by their numeric add-on
directory; those are `none` whatever `build.json` says.

GitHub builds show **Updates: github** and keep the stable/nightly choice and
daily checks. The live [AnkiWeb listing](https://ankiweb.net/shared/info/414948448)
uses code **414948448**. CI publishes an `ankiquest-ankiweb-addon` artifact
with that numeric package ID and a conflict with the GitHub `ankiquest`
package; the GitHub artifact declares the reverse conflict. Repeat updates
never declare their own package as a conflict.

GitHub builds are published under names that carry their minimum Anki
(`updates.BUILDS`). A copy reads the names for the newest minimum its Anki
meets and falls back to older ones, so raising the minimum publishes the new
builds under new names only and leaves the old names on the last build for the
old minimum. The 24.11 builds are `ankiquest-24.11.ankiaddon` and
`addon-nightly-24.11.json`; `ankiquest.ankiaddon` and `addon-nightly.json`
are the 23.10 builds. This matters because Anki's installer replaces an
add-on's files before it reports the archive incompatible; copies since #400
also check the manifest first.

Anki preserves a disabled installation when updating it. Remove the other
copy before switching channels, restart, and sign in with the same account
and server. Account upload checkpoints live in the Anki profile, so they
survive the installation-directory change. Keep a collection backup.
See the [listing update procedure](ankiweb-listing.md#updating-the-listing).

References: [Anki add-on sharing](https://docs.ankiweb.net/addons/sharing.html),
[Anki 26.9.4](https://github.com/ankitects/anki/releases/tag/26.09.4),
[aqt package metadata](https://pypi.org/project/aqt/26.9.4/).

## Language and shared wording

Desktop follows Anki's selected language, including Qt's localized short
date and time formats for inbox messages, last upload, reminder-hour
pickers and closing-week clocks. Timestamps still use the computer's local time zone. Integer
counts share a private plural helper: French uses the singular for zero
and one; English, Spanish, German and European Portuguese use it for one.
These are the [CLDR integer rules](https://unicode.org/cldr/charts/50/supplemental/language_plural_rules.html).

The Portuguese table uses European Portuguese (`Guardar`, `Partilhar`,
`tu`), matching the server and Android settings/sharing wording. Anki's
Brazilian Portuguese selection continues to use this table; date and time
formats follow its selected region. A separate Brazilian catalog would
need a complete translation, not isolated switches to `Salvar`.

`tests/fixtures/desktop-wording.json` records reviewed Android strings for
the same settings groups, moments and sharing screens, with the source
commit. The translation test checks these across all four languages.
After reviewing Android changes, update the fixture in AnkiQuest-Server
and the desktop wording together (see [Server data](#server-data)); CI
does not fetch a moving Android branch. Positional Android
placeholders are normalized to Python placeholders. Identical English
labels in different contexts (such as a noun versus a reply button) are
not automatically copied.

One generated catalog was considered. Keep the per-feature Python tables
for now: Android resource keys/plurals, server message contexts and the
add-on's English keys are not interchangeable. A JSON runtime catalog
alone would still duplicate the other two. The small shared-wording
fixture makes deliberate alignment reviewable without changing package
loading or replacing every translation key.

## Background request ownership

Every callback must still own its starting profile and account before it
changes UI or saved state. A newer request owns its own slot, so an old
completion cannot clear it. Profile close and sign-out invalidate pending
work; collection work keeps the original collection instead of reading a
new `mw.col` when its queued worker starts.

Home shares its private request owner across goal, capability and address
requests. Copies shares one owner across polling, sending and offer actions,
with a dialog lifetime for imports and dismissals. Preview owns both its
collection and its cache. Inbox additionally owns a filter/row revision.
Keep these private implementations separate: one cross-module helper would
need optional dialog, cache, query and row-revision rules and would hide the
different lifetimes it is meant to protect.

Regressions in `test_home_request_ownership.py`, `qt_copies.py`,
`test_addon_preview_lifecycle.py` and `qt_activity.py` delay replies through
account/profile changes, overlapping requests and closed/deleted windows.
Cancelled downloads remove their temporary package and never open an
importer in a different profile.
