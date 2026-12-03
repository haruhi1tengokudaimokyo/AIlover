"""Reuse verified V3 train-only translations as a small read-only runtime overlay.

No extraction, training, API calls, database edits or source/archive replacement.
Japanese audio labels and all original runtime source rows remain untouched.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from text_corpus_v3_common import target_error

ROOT = Path(__file__).resolve().parents[1]


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def records(raw):
    return [json.loads(line) for line in raw.decode('utf-8').splitlines() if line.strip()]


def prepare_rows(slug, canonical, sources, originals, provenance):
    result, skipped = [], Counter()
    for sample in canonical:
        if sample.get('split') != 'train':
            skipped['heldout_split'] += 1
            continue
        ident = sample['target_id']
        base, source = originals.get(ident), sources.get(ident)
        if base is None:
            skipped['not_in_runtime_style'] += 1
            continue
        if (sample.get('source_type') != 'canonical' or source is None
                or sample.get('character') != slug or base.get('character') != slug or source.get('character') != slug
                or sample.get('source_file') != base.get('source_file') or source.get('source_file') != base.get('source_file')
                or source.get('source_location') != base.get('source_location')
                or source.get('jp_script_sha256') != base.get('source_sha256')
                or source.get('voice_id') != base.get('voice_id')):
            raise ValueError(f'Unconfirmed canonical source alignment: {slug}/{ident}')
        turns = sample.get('sample', {}).get('conversations', [])
        target = turns[-1] if turns else {}
        if target.get('from') != 'gpt' or target.get('value') != source.get('text'):
            raise ValueError(f'Target differs from original localization: {slug}/{ident}')
        text = source['text']
        if target_error(text):
            skipped['text_quality'] += 1
            continue
        result.append(dict(id=ident, character=slug, source_file=base['source_file'],
            base_source_sha256=base['source_sha256'], base_text_sha256=digest(base['text'].encode('utf-8')),
            text=text, text_language='zh', translation_review_status=sample['review_status'],
            translation_source=dict(**provenance, source_record_id=ident,
                zh_script_sha256=source['source_sha256'], split='train')))
    if len({row['id'] for row in result}) != len(result):
        raise ValueError('Duplicate localized source ID')
    return result, dict(skipped)


def build(materials, runtime, checks):
    path = runtime / 'dialogue_examples.jsonl'
    original_bytes = path.read_bytes()
    originals = {row['id']: row for row in records(original_bytes)}
    receipts = {row['file']: row['sha256'] for row in json.loads(checks.read_text(encoding='utf-8'))['packages']}
    all_rows, audits = [], []
    for slug, display in (('hika', 'Hika'), ('ayame', 'Ayame'), ('mugi', 'Mugi')):
        filename = f'AIlover_{display}_Text_V3.zip'
        found = list(materials.glob(f'*/中文文本/{filename}'))
        if len(found) != 1:
            raise ValueError(f'Expected one canonical archive: {filename}')
        archive = found[0]
        archive_sha = digest(archive.read_bytes())
        if archive_sha != receipts[filename]:
            raise ValueError(f'Archive checksum mismatch: {filename}')
        prefix = filename[:-4] + '/'
        with ZipFile(archive) as package:
            if package.testzip() is not None:
                raise ValueError('ZIP CRC failure')
            manifest = json.loads(package.read(prefix + 'manifest.json'))['files']
            def read(member):
                raw = package.read(prefix + member)
                expected = manifest[member]
                if digest(raw) != expected['sha256'] or len(raw) != expected['bytes']:
                    raise ValueError('Manifest mismatch: ' + member)
                return raw
            sources = {row['id']: row for row in records(read('source/records.jsonl'))}
            canonical = records(read('provenance/canonical.jsonl'))
            localized, skipped = prepare_rows(slug, canonical, sources, originals,
                dict(archive=filename, archive_sha256=archive_sha, member='source/records.jsonl',
                     member_sha256=manifest['source/records.jsonl']['sha256']))
            if not localized:
                raise ValueError('No confirmed source translations for ' + slug)
            all_rows.extend(localized)
            audits.append(dict(character=slug, archive=str(archive), sha256=archive_sha,
                              localized_records=len(localized), skipped=skipped))
    output = runtime / 'dialogue_localizations.jsonl'
    encoded = ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in all_rows).encode('utf-8')
    # Idempotent for the same sources; never silently replace a different build.
    if output.exists() and output.read_bytes() != encoded:
        raise ValueError('Different localization overlay already exists; preserve it before rebuilding')
    if not output.exists():
        with output.open('xb') as handle:
            handle.write(encoded)
    if path.read_bytes() != original_bytes:
        raise ValueError('Original runtime bundle changed unexpectedly')
    report = dict(original_runtime_sha256=digest(original_bytes), source_archives_unchanged=True,
        output=str(output), output_sha256=digest(encoded), bytes=len(encoded), characters=audits,
        interpretation='Style translations only; not reviewed lore, not Chinese audio labels. '
                       'Semantic translation correctness still requires human review. Heldout splits excluded.')
    (runtime / 'dialogue_localizations.report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--materials', type=Path, default=ROOT / '训练材料')
    parser.add_argument('--runtime', type=Path, default=ROOT / 'backend/story_data')
    parser.add_argument('--checks', type=Path, default=ROOT / 'AIlover_Text_Corpus_V3_Checks.json')
    args = parser.parse_args()
    print(json.dumps(build(args.materials, args.runtime, args.checks), ensure_ascii=True, indent=2))
