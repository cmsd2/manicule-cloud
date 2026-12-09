"""unpack.sh against sample shards, unpacked into a directory instead of a
tmpfs (NO_MOUNT=1).  Needs bash 5, tar and zstd."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "instance" / "unpack.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(not shutil.which("zstd"), reason="needs zstd")


def make_shards(tmp: Path, count: int) -> tuple[Path, list[str]]:
    source = tmp / "source"
    files = [f"opt/lean/pkg/A/B{i}/M{j}.olean" for i in range(4) for j in range(5)]
    for name in files:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode() * 100)
    archive = tmp / "archive"
    archive.mkdir()
    for i in range(count):
        part = files[i::count]
        tar = subprocess.run(["tar", "-cf", "-", "-C", str(source), *part], check=True, capture_output=True).stdout
        subprocess.run(["zstd", "-q", "--long=27", "-o", str(archive / f"subset-{i}.tar.zst")], input=tar, check=True)
    (archive / "dirs.txt").write_text("\n".join(sorted({os.path.dirname(f) for f in files})) + "\n")
    return archive, files


def run(archive: Path, target: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "NO_MOUNT": "1", "MANICULE_ARCHIVE": str(archive), "MANICULE_FAST": str(target)}
    return subprocess.run([BASH, str(SCRIPT)], env=env, capture_output=True, text=True)


def test_unpacks_every_shard(tmp_path):
    archive, files = make_shards(tmp_path, 3)
    target = tmp_path / "fast"
    result = run(archive, target)
    assert result.returncode == 0, result.stderr
    for name in files:
        assert (target / name).read_bytes() == name.encode() * 100
    assert (target / ".ready").exists() and not (target / ".failed").exists()
    record = json.loads((target / ".unpack.json").read_text())
    assert record["shards"] == 3 and record["seconds"] >= 0


def test_a_corrupt_shard_marks_failure(tmp_path):
    archive, _ = make_shards(tmp_path, 2)
    (archive / "subset-1.tar.zst").write_bytes(b"not zstd")
    target = tmp_path / "fast"
    result = run(archive, target)
    assert result.returncode != 0
    assert (target / ".failed").exists() and not (target / ".ready").exists()


def test_no_archive_yet(tmp_path):
    (tmp_path / "archive").mkdir()
    result = run(tmp_path / "archive", tmp_path / "fast")
    assert result.returncode == 0 and not (tmp_path / "fast" / ".ready").exists()
