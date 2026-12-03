"""Restore only the eight reviewed Python source snapshots, using the standard library."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile
import os


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / 'backend/evaluation/reply_behavior_frozen_sources_20261203.zip'
ARCHIVE_SHA256 = '5c52d603d8d63c37bd4cc371c3afc6b01f61dc1b34c0ccfd84026c1e6fcb0090'
DEFAULT_DESTINATION = ROOT / 'backend/evaluations/reply-behavior-20261202'
EXPECTED_FILES = {prefix + arm + '-source.json' for prefix in ('', 'round2/', 'round3/', 'round4/')
                  for arm in ('baseline', 'candidate')}


def digest(contents):
    return sha256(contents).hexdigest()


def load_snapshots():
    contents = ARCHIVE.read_bytes()
    if digest(contents) != ARCHIVE_SHA256:
        raise ValueError('Frozen source ZIP SHA-256 does not match the published archive.')
    restored = {}
    with ZipFile(BytesIO(contents)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        if manifest['format'] != 1 or set(manifest['snapshots']) != EXPECTED_FILES:
            raise ValueError('Unexpected frozen snapshot manifest.')
        for name, entry in manifest['snapshots'].items():
            modules = {}
            for module, original_sha, blob_sha in entry['modules']:
                blob = archive.read('sources/' + blob_sha + '.py')
                if digest(blob) != blob_sha or original_sha not in (blob_sha, digest(blob.replace(b'\n', b'\r\n'))):
                    raise ValueError('Frozen module hash mismatch: ' + module)
                modules[module] = {'sha256': original_sha, 'source': blob.decode('utf-8')}
            # The original snapshots were written as indented UTF-8 JSON on Windows.
            data = json.dumps(modules, ensure_ascii=False, indent=2).replace('\n', '\r\n').encode('utf-8')
            if digest(data) != entry['file_sha256']:
                raise ValueError('Frozen snapshot hash mismatch: ' + name)
            restored[name] = data
    return restored


def restore(destination):
    prepared = []
    root = destination.resolve()
    for name, data in load_snapshots().items():
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f'Snapshot target leaves destination: {path}')
        if path.exists() and path.read_bytes() != data:
            raise FileExistsError(f'Different file already exists: {path}')
        prepared.append((path, data))
    for path, data in prepared:
        if path.exists():
            continue
        path.parent.mkdir(exist_ok=True, parents=True)
        with NamedTemporaryFile(dir=path.parent, prefix='.frozen-', delete=False) as handle:
            temp = Path(handle.name)
            handle.write(data)
        try:
            # Publish a complete file exclusively; another concurrent restore may win the race.
            try:
                if os.name == 'nt':
                    os.rename(temp, path)  # Windows fails if the destination already exists.
                else:
                    os.link(temp, path)
            except FileExistsError:
                if path.read_bytes() != data:
                    raise
        finally:
            temp.unlink(missing_ok=True)
    for path, data in prepared:
        if path.read_bytes() != data:
            raise OSError(f'Post-restore verification failed: {path}')
    return len(prepared)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, default=DEFAULT_DESTINATION)
    args = parser.parse_args()
    count = restore(args.destination)
    print(f'Verified {count} byte-identical frozen snapshots in {args.destination.resolve()}')
