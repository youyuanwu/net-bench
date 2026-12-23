"""Prepare the browser deck from local sources and pinned npm archives."""

import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
REVEAL = ("reveal.js", "6.0.2", "2f0c20bfb02447a198a1ebe8a8c097a5437d035caa38f2820bf4ba887a3eac91")
RUNTIME = ("LICENSE", "dist/reset.css", "dist/reveal.css", "dist/reveal.js",
           "dist/plugin/markdown.js", "dist/plugin/notes.js")
# These parsers are bundled into the plugins, but their notices ship separately.
NOTICES = (
    ("marked", "17.0.5", "1aebca0400d160cb1bedca2e271daad0e324503b7e0d0b4b23781ca3293bacce", "LICENSE.md"),
    ("marked-smartypants", "1.1.11", "6156609ee1a0ca7c16058c75a63190bb5bf75f903ca8f1cbda419377f3039780", "LICENSE"),
    ("smartypants", "0.2.2", "b0fa83d9de97a841f0cda22dbfa440ba039f074846e12207dc9f0d52c9dbab53", "LICENSE"),
)


def archive(cache, name, version, sha256):
    path = cache / f"{name}-{version}.tgz"
    url = f"https://registry.npmjs.org/{name}/-/{path.name}"
    cached = path.is_file()
    if cached:
        data = path.read_bytes()
    else:
        print(f"Downloading {url}", flush=True)
        with urlopen(url, timeout=60) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        if cached:
            raise ValueError(f"SHA-256 mismatch for {path}; remove it and rerun while online")
        raise ValueError(f"SHA-256 mismatch for {url}")
    if not cached:
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            download = Path(tmp) / path.name
            download.write_bytes(data)
            download.replace(path)
    return tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")


def prepare(root):
    cache = root / "build/deck-cache"
    cache.mkdir(parents=True, exist_ok=True)
    output = root / "build/deck"
    vendor = output / "vendor/reveal"
    (vendor / "dist/plugin").mkdir(parents=True, exist_ok=True)
    with archive(cache, *REVEAL) as package:
        for filename in RUNTIME:
            (vendor / filename).write_bytes(package.extractfile(f"package/{filename}").read())
    for name, version, digest, license_file in NOTICES:
        with archive(cache, name, version, digest) as package:
            (vendor / f"LICENSE.{name}").write_bytes(package.extractfile(f"package/{license_file}").read())

    # Keep edits visible on reload without serving the repository or other build output.
    for name in ("index.html", "slides.md", "theme.css", "results.js", "diagrams"):
        link = output / name
        target = Path("../../deck") / name
        if link.is_symlink():
            if link.readlink() != target:
                raise ValueError(f"Unexpected deck source link: {link}")
        else:
            link.symlink_to(target, target_is_directory=name == "diagrams")


if __name__ == "__main__":
    prepare(ROOT)
