"""Build src/txori_kantua/species_names.json from BirdNET V2.4 label files.

Covers every species the Bizkaia filter can let through (any month) plus the
reviewed LCD catalogue. Reviewed translations in bird_names.json win over the
BirdNET labels; Basque names exist only where they were reviewed.

    python tools/build_species_names.py --labels <birdnet-v2.4/fp32/labels>
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'src' / 'txori_kantua'
OUT = PKG / 'species_names.json'


def read_labels(path):
    names = {}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        scientific, _, common = line.partition('_')
        if scientific.strip():
            names[scientific.strip()] = (common or scientific).strip()
    return names


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--labels', required=True, type=Path, help='directory with es.txt and en_uk.txt')
    args = parser.parse_args(argv)
    es, en = read_labels(args.labels / 'es.txt'), read_labels(args.labels / 'en_uk.txt')
    reviewed = json.loads((PKG / 'bird_names.json').read_text(encoding='utf-8'))
    species = set(reviewed)
    for path in (PKG / 'audio' / 'filters').glob('*.json'):
        for months in json.loads(path.read_text(encoding='utf-8'))['seasons'].values():
            for names in months.values():
                species.update(names)
    result = {}
    for name in sorted(species):
        entry = {'es': es.get(name, name), 'en': en.get(name, name)}
        entry.update(reviewed.get(name, {}))
        result[name] = entry
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    print(f'{len(result)} species -> {OUT.relative_to(ROOT)}')


if __name__ == '__main__':
    main()
