"""Finds newer add-on builds on GitHub: `addon-<n>` releases, or the rolling `addon-nightly` pre-release.
Only builds packaged with `--updates github` use it; see `SOURCE`."""

import hashlib
import json
import re
from enum import Enum
from http import HTTPStatus
from pathlib import Path
from typing import NamedTuple

from .links import REPO

RELEASES_URL = "https://api.github.com/repos/%s/releases?per_page=50" % REPO
NIGHTLY_URL = "https://github.com/%s/releases/download/addon-nightly/" % REPO
TAG = re.compile(r"addon-([1-9][0-9]*)")
SHA256 = re.compile(r"[0-9a-f]{64}")
SUM_LINE = re.compile(r"([0-9a-f]{64}) [ *]([A-Za-z0-9._-]+)")
SUMS = "SHA256SUMS"
DAY_MS = 86_400_000


class Build(NamedTuple):
    """The download names of the builds for one minimum Anki (its point version, as in manifest.json)."""

    minimum: int
    package: str
    metadata: str


# Newest minimum first. Raising the add-on's minimum Anki publishes its builds under new names
# only, so copies that cannot run them keep finding the last build for their Anki under the old
# names. Anki's installer replaces the files before it reports an archive incompatible.
BUILDS = (
    Build(241100, "ankiquest-24.11.ankiaddon", "addon-nightly-24.11.json"),
    Build(231000, "ankiquest.ankiaddon", "addon-nightly.json"),
)


def builds(point):
    """The builds Anki `point` can run, newest minimum first."""
    return [build for build in BUILDS if point >= build.minimum]


class UpdateSource(Enum):
    """Where this build looks for newer builds, as the packager wrote it into build.json."""

    GITHUB = "github"
    # AnkiWeb, local copies and builds without --updates github: never check, download or install.
    NONE = "none"


def source(addon_dir):
    """The build's update source; a missing or unknown build.json is NONE."""
    # Anki's AddonMeta.ankiweb_id() uses the numeric installation directory: AnkiWeb updates it,
    # even if a build meant for GitHub was uploaded there.
    if re.fullmatch(r"\d+", Path(addon_dir).name):
        return UpdateSource.NONE
    try:
        settings = json.loads((Path(addon_dir) / "build.json").read_text("utf-8"))
        return UpdateSource(settings["updates"])
    except (OSError, ValueError, TypeError, KeyError):
        return UpdateSource.NONE


# Read once: the build decides, nothing at run time changes it.
SOURCE = source(Path(__file__).parent)


def fetch(url, timeout=20):
    from .client import open_url

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ankiquest-addon"}
    with open_url(url, headers=headers, timeout=timeout) as response:
        return response.read()


def installed(addon_dir):
    """The packaged version, or None for a local copy, which never updates itself."""
    try:
        version = json.loads((Path(addon_dir) / "version.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    release, nightly = version.get("release"), version.get("nightly", 0)
    if not isinstance(release, int) or release <= 0 or not isinstance(nightly, int) or nightly < 0:
        return None
    return {"release": release, "nightly": nightly, "commit": str(version.get("commit", ""))}


def label(version):
    if version is None:
        return "local copy"
    if version["nightly"]:
        return "addon-%d nightly %d (%s)" % (version["release"], version["nightly"], version["commit"][:7])
    return "addon-%d" % version["release"]


def newer(candidate, current):
    return current is not None and candidate is not None and (
        (candidate["release"], candidate["nightly"]) > (current["release"], current["nightly"])
    )


def _package(release, point):
    """The asset of `release` built for the newest Anki that `point` can run, or None."""
    assets = {asset.get("name"): asset for asset in release.get("assets", [])}
    return next((assets[build.package] for build in builds(point) if build.package in assets), None)


def _asset_digest(asset):
    """GitHub's recorded digest can also verify older stable assets without a manifest."""
    digest = asset.get("digest")
    if digest is None:
        return None
    if isinstance(digest, str) and digest.startswith("sha256:") and SHA256.fullmatch(digest[7:]):
        return digest[7:]
    raise ValueError("the GitHub asset checksum is invalid")


def _manifest_digest(data, package):
    hashes = {}
    for line in data.decode("ascii").splitlines():
        match = SUM_LINE.fullmatch(line)
        if not match or match[2] in hashes:
            raise ValueError("the add-on checksum manifest is invalid")
        hashes[match[2]] = match[1]
    if package not in hashes:
        raise ValueError("the add-on checksum is missing")
    return hashes[package]


def latest_stable(point, get=fetch):
    best = None
    best_asset = best_sums = None
    for release in json.loads(get(RELEASES_URL)):
        match = TAG.fullmatch(release.get("tag_name", ""))
        if not match or release.get("draft") or release.get("prerelease"):
            continue
        asset = _package(release, point)
        if asset and (best is None or int(match.group(1)) > best["release"]):
            best = {"release": int(match.group(1)), "nightly": 0, "commit": "", "url": asset["browser_download_url"]}
            best_asset = asset
            best_sums = next((item for item in release.get("assets", []) if item.get("name") == SUMS), None)
    if best is not None:
        digest = _asset_digest(best_asset)
        if best_sums is not None:
            selected = _manifest_digest(get(best_sums["browser_download_url"]), best_asset["name"])
            if digest is not None and digest != selected:
                raise ValueError("the add-on checksum disagrees with GitHub")
            digest = selected
        best["sha256"] = digest
    return best


def _metadata(build, get):
    """The nightly metadata published for `build`, or None if it has not been published."""
    from .client import ServerError

    try:
        return get(NIGHTLY_URL + build.metadata)
    except ServerError as error:
        if error.status == HTTPStatus.NOT_FOUND:
            return None
        raise


def _nightly_data(point, get):
    """The newest nightly metadata Anki `point` can run, and its build; (None, None) if it runs none.

    A newer build's metadata may not be published yet (404), so the next one serves. The oldest
    build's metadata is always published, so its errors are reported."""
    runnable = builds(point)
    for build in runnable[:-1]:
        data = _metadata(build, get)
        if data is not None:
            return data, build
    if not runnable:
        return None, None
    return get(NIGHTLY_URL + runnable[-1].metadata), runnable[-1]


def latest_nightly(point, get=fetch):
    data, build = _nightly_data(point, get)
    if data is None:
        return None

    version = json.loads(data)
    release, nightly = version.get("release"), version.get("nightly")
    if not isinstance(release, int) or release <= 0 or not isinstance(nightly, int) or nightly < 0:
        return None
    # Bind the checksum to the advertised version, not the current contents of the rolling URL.
    return {"release": release, "nightly": nightly, "commit": str(version.get("commit", "")),
            "url": NIGHTLY_URL + build.package, "sha256": version.get("sha256")}


def available(channel, point, get=fetch):
    """The newest build on `channel` that Anki `point` (anki.utils.int_version()) can run."""
    return latest_nightly(point, get) if channel == "nightly" else latest_stable(point, get)


def due(last_checked_ms, now_ms):
    return not last_checked_ms or now_ms - last_checked_ms >= DAY_MS


# The profile key of the build Anki found incompatible, as (release, nightly, commit).
REFUSED_KEY = "ankiquestUpdateRefused"


def _identity(candidate):
    """The part of a build that says which one it is. Releases always carry an empty
    commit and nightly 0, so for a release the number alone says which build it is."""
    return (candidate.get("release"), candidate.get("nightly", 0), candidate.get("commit", ""))


def refused(profile, candidate, point):
    """Whether `profile` remembers `candidate` as incompatible under Anki `point`, so it
    is not offered again until a different build or Anki version appears. None is never
    refused."""
    if not candidate:
        return False
    remembered = profile.get(REFUSED_KEY)
    if not isinstance(remembered, (tuple, list)) or len(remembered) != 4:
        return False
    return tuple(remembered) == _identity(candidate) + (point,)


def remember_refused(profile, candidate, point):
    """Records `candidate` as the build Anki refused to install under `point`; upgrading
    Anki makes it eligible again."""
    profile[REFUSED_KEY] = _identity(candidate) + (point,)


def download(candidate, target, get=fetch):
    """Verify release bytes before writing them. Checksums do not authenticate the publisher."""
    digest = candidate.get("sha256")
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise ValueError("the add-on update has no valid SHA-256 checksum")
    data = get(candidate["url"], timeout=120)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("the add-on update checksum does not match")
    if not data.startswith(b"PK"):
        raise ValueError("the download is not an add-on package")
    Path(target).write_bytes(data)
    return target
