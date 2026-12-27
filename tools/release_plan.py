"""Select native builders and enforce the same exact inventory before publication."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = {
    "windows-x64": ("windows-2022", ("-setup.exe", ".zip")),
    "linux-amd64": ("ubuntu-22.04", (".deb",)),
    "macos-arm64": ("macos-15", (".dmg",)),
    "macos-x86_64": ("macos-15-intel", (".dmg",)),
}


def release_tag(version: str, pushed_tag: str | None) -> str:
    """Reject malformed versions and mismatched tag builds before dispatch. @codex-comment"""
    tag = f"v{version}"
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) or pushed_tag not in (None, tag):
        raise ValueError("Release tag and version must agree")
    return tag


def platforms(tag: str) -> tuple[str, ...]:
    """Only explicitly approved tags exclude macOS; all others require signed DMGs. @codex-comment"""
    return ("windows-x64", "linux-amd64") if tag in {"v1.4.0", "v1.4.1", "v1.4.2", "v2.0.0"} else tuple(PLATFORMS)


def matrix(tag: str) -> list[dict[str, str]]:
    """Build the Actions include list for the verified tag or preview. @codex-comment"""
    return [{"runner": PLATFORMS[key][0], "platform": key} for key in platforms(tag)]


def write_checksums(folder: Path, tag: str) -> None:
    """Hash only the complete expected set, refusing extra paths and empty files. @codex-comment"""
    names = [f"UniversalVideoDownloader-{tag}-{key}{suffix}"
             for key in platforms(tag) for suffix in PLATFORMS[key][1]]
    # Windows Path equality folds case; the manifest must match the literal uploaded names.
    if {path.name for path in folder.iterdir()} != set(names):
        raise ValueError("Unexpected release inventory")
    lines = []
    for name in names:
        path = folder / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError("Invalid release file")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        lines.append(f"{digest.hexdigest()}  {name}\n")
    (folder / f"SHA256SUMS-{tag}.txt").write_text("".join(lines), encoding="ascii", newline="\n")


def main() -> None:
    """Print a preview matrix or validate downloaded assets on a tag run. @codex-comment"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", type=Path)
    args = parser.parse_args()
    version = json.loads((ROOT / "browser_extension/manifest.json").read_text(encoding="utf-8"))["version"]
    pushed_tag = os.environ["GITHUB_REF_NAME"] if os.getenv("GITHUB_REF_TYPE") == "tag" else None
    tag = release_tag(version, pushed_tag)
    if args.verify:
        if not pushed_tag:
            raise SystemExit("Publication requires a version tag")
        write_checksums(args.verify, tag)
    else:
        print("matrix=" + json.dumps(matrix(tag)))


if __name__ == "__main__":
    main()
