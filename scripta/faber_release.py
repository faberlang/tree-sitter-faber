"""Resolve the pinned public Faber release binary used as the contract oracle.

Downloads the release tarball for the host platform from the public
`faberlang/releases` repository (unauthenticated), verifies it against the
published `.sha256` sidecar, and extracts only the `bin/faber` entry into a
gitignored cache. An unverified download is never executed.

The release tag is pinned once, here (`PINNED_RELEASE_TAG`), and must move
together with `PINNED_FABER_SHA` in `radix_vocab.py`: the two pins must name
contemporaneous states of the language (the release's own export commit), and
the contract oracle command is `faber debug lex` (the top-level `lex` command
was removed after 1.24; it lives on under `faber debug`).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tarfile
import time
import urllib.error
import urllib.request
import platform
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# The oracle ships in the public release archive. One explicit tag; it must
# move together with the export pin (see the README maintainer section).
RELEASE_REPO = "faberlang/releases"
PINNED_RELEASE_TAG = "faber-v1.35.0"

# Release assets published per tag (see `gh release view <tag>`). Platforms
# without a published asset fail loudly instead of guessing.
TARGET_TRIPLES = {
    ("Darwin", "arm64"): "aarch64-apple-darwin",
    ("Linux", "x86_64"): "x86_64-unknown-linux-gnu",
}
DOWNLOAD_TIMEOUT = 30
DOWNLOAD_ATTEMPTS = 3
MAX_TARBALL_BYTES = 512 * 1024 * 1024
MAX_BINARY_BYTES = 512 * 1024 * 1024
MEMBER_PATH = "bin/faber"

# Derived data only; safe to delete. Override with $FABER_BIN_CACHE (CI or
# tests) to keep the cache out of the working tree.
DEFAULT_BIN_CACHE_ROOT = REPO_ROOT / ".faber-bin"
VERIFIED_MARKER = ".verified"

_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


class ReleaseBinaryError(RuntimeError):
    """The pinned release binary is missing, undownloadable, or unverified."""


def bin_cache_root() -> Path:
    env = os.environ.get("FABER_BIN_CACHE")
    root = Path(env) if env else DEFAULT_BIN_CACHE_ROOT
    return root.resolve()


def target_triple() -> str:
    key = (platform.system(), platform.machine())
    triple = TARGET_TRIPLES.get(key)
    if triple is None:
        supported = ", ".join(f"{system}/{machine} -> {value}" for (system, machine), value in sorted(TARGET_TRIPLES.items()))
        raise ReleaseBinaryError(
            f"no Faber release asset is pinned for platform {key}; "
            f"supported: {supported}"
        )
    return triple


def asset_name(triple: str | None = None) -> str:
    triple = triple or target_triple()
    if not PINNED_RELEASE_TAG.startswith("faber-v"):
        raise ReleaseBinaryError(f"unexpected release tag {PINNED_RELEASE_TAG!r}")
    version = PINNED_RELEASE_TAG[len("faber-v") :]
    return f"faber-v{version}-{triple}.tar.gz"


def download_url(name: str) -> str:
    return f"https://github.com/{RELEASE_REPO}/releases/download/{PINNED_RELEASE_TAG}/{name}"


def _fetch_url(url: str, dest: Path) -> None:
    """Stream url to dest (atomic replace) with retries; no credentials."""
    last: Exception | None = None
    for attempt in range(DOWNLOAD_ATTEMPTS):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "tree-sitter-faber-contract"}
            )
            with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
                data = response.read(MAX_TARBALL_BYTES + 1)
            if len(data) > MAX_TARBALL_BYTES:
                raise ReleaseBinaryError(f"{url}: larger than {MAX_TARBALL_BYTES} bytes")
            staging = dest.with_suffix(dest.suffix + ".part")
            staging.write_bytes(data)
            staging.replace(dest)
            return
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            last = err
            if attempt < DOWNLOAD_ATTEMPTS - 1:
                time.sleep(2 * (attempt + 1))
    raise ReleaseBinaryError(f"could not fetch {url}: {last}") from last


def _expected_digest(sidecar_path: Path, asset: str) -> str:
    text = sidecar_path.read_text(encoding="utf-8").strip()
    match = _SHA256_LINE_RE.match(text)
    if match is None:
        raise ReleaseBinaryError(f"{sidecar_path.name}: not a `<sha256>  <name>` sidecar")
    digest, name = match.group(1).lower(), match.group(2)
    if name != asset:
        raise ReleaseBinaryError(
            f"{sidecar_path.name}: digest names {name!r}, expected {asset!r}"
        )
    return digest


def _extract_faber(tarball: Path, dest: Path) -> None:
    """Extract exactly the MEMBER_PATH regular file out of the verified tarball."""
    try:
        with tarfile.open(tarball, "r:gz") as archive:
            matches = [info for info in archive.getmembers() if info.name == MEMBER_PATH]
            if len(matches) != 1 or not matches[0].isfile():
                raise ReleaseBinaryError(
                    f"{tarball.name}: expected exactly one regular file {MEMBER_PATH!r} inside"
                )
            member = archive.extractfile(matches[0])
            if member is None:
                raise ReleaseBinaryError(
                    f"{tarball.name}: could not read {MEMBER_PATH!r}"
                )
            data = member.read(MAX_BINARY_BYTES + 1)
            if len(data) > MAX_BINARY_BYTES:
                raise ReleaseBinaryError(
                    f"{tarball.name}: {MEMBER_PATH} larger than {MAX_BINARY_BYTES} bytes"
                )
    except tarfile.TarError as err:
        raise ReleaseBinaryError(f"{tarball.name}: unreadable tarball: {err}") from err
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.with_suffix(dest.suffix + ".part")
    staging.write_bytes(data)
    staging.chmod(0o755)
    staging.replace(dest)


def pinned_faber_binary() -> Path:
    """Verified cached binary, downloading and checking the digest if needed."""
    triple = target_triple()
    asset = asset_name(triple)
    cache_dir = bin_cache_root() / PINNED_RELEASE_TAG / triple
    binary = cache_dir / "bin" / "faber"
    marker = cache_dir / VERIFIED_MARKER

    if binary.is_file() and marker.is_file():
        return binary

    cache_dir.mkdir(parents=True, exist_ok=True)
    tarball = cache_dir / asset
    sidecar = cache_dir / f"{asset}.sha256"
    print(
        f"fetching contract oracle: {RELEASE_REPO}@{PINNED_RELEASE_TAG} ({triple})",
        file=sys.stderr,
    )
    _fetch_url(download_url(f"{asset}.sha256"), sidecar)
    _fetch_url(download_url(asset), tarball)
    expected = _expected_digest(sidecar, asset)
    actual = hashlib.sha256(tarball.read_bytes()).hexdigest()
    if actual != expected:
        raise ReleaseBinaryError(
            f"{asset}: sha256 mismatch (expected {expected}, got {actual}); "
            "refusing to execute an unverified download"
        )
    _extract_faber(tarball, binary)
    marker.write_text(f"{actual}  {asset}\n", encoding="utf-8")
    return binary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        print(pinned_faber_binary())
    except ReleaseBinaryError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
