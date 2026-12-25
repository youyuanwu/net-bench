"""Build the private Ubuntu 26.04 MANA CQ backport and rsocket-only librdmacm."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.request import urlopen

UBUNTU = "https://archive.ubuntu.com/ubuntu/pool/main/r/rdma-core/"
FIX = "2e9811b6e7feaa33db8b65ca652a6cbccbe7ce11"
OUTPUT = Path(__file__).resolve().parents[1] / "build/mana"


def fetch(directory, url, sha256):
    path = directory / url.rsplit("/", 1)[1]
    with urlopen(url, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError(f"SHA-256 mismatch for {url}")
    path.write_bytes(data)
    return path


def main():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        dsc = fetch(work, UBUNTU + "rdma-core_61.0-2ubuntu3.dsc",
                    "61420d113dd0a84389d1b91635e64fa204078f1ed747f0c904d51fdbfe199c21")
        fetch(work, UBUNTU + "rdma-core_61.0.orig.tar.gz",
              "340be509137103677ea30798d6ffe64a991148dae333b79a5bc0744e219fde2f")
        fetch(work, UBUNTU + "rdma-core_61.0-2ubuntu3.debian.tar.xz",
              "75418d1a85757045e3d6bbf01a21315c9e3f487dc24919efc590cad9f169eb9c")
        patch = fetch(work, f"https://github.com/linux-rdma/rdma-core/commit/{FIX}.patch",
                      "94bfa5e7e225d7cd158022d62057c099e3fc0b40a20d353644cf66a57806bf75")
        subprocess.run(["dpkg-source", "--no-check", "-x", dsc, "src"], cwd=work, check=True)
        for change in (patch, Path(__file__).resolve().with_name("mana_rsocket.patch")):
            subprocess.run(["patch", "--batch", "--fuzz=0", "-p1", "-i", change],
                           cwd=work / "src", check=True)
        # In v61 the CQE definition is not yet visible from doorbells.h.
        header = work / "src/providers/mana/doorbells.h"
        header.write_text(header.read_text().replace('#include "mana.h"',
                                                     '#include "mana.h"\n#include "gdma.h"'))
        subprocess.run(["cmake", "-S", "src", "-B", "out", "-DCMAKE_INSTALL_SYSCONFDIR=/usr/local/etc",
                        "-DCMAKE_SKIP_RPATH=ON", "-DNO_PYVERBS=1",
                        "-DNO_MAN_PAGES=1", "-DCMAKE_BUILD_TYPE=Release"], cwd=work, check=True)
        subprocess.run(["cmake", "--build", "out", "--target", "mana", "rdmacm", "-j", "2"],
                       cwd=work, check=True)
        OUTPUT.mkdir(parents=True, exist_ok=True)
        manifest = {"file": "libmana-2e9811b6-rdmav59.so"}
        for source, name, key in (("libmana-rdmav59.so", manifest["file"], "sha256"),
                                  ("librdmacm.so.1", "librdmacm.so.1", "rsocket_sha256")):
            target = OUTPUT / name
            shutil.copyfile(work / "out/lib" / source, target)
            manifest[key] = hashlib.sha256(target.read_bytes()).hexdigest()
            print(f"{target}: {manifest[key]}")
        (OUTPUT / "mana-libraries.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
