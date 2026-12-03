#!/usr/bin/env python3
"""Download a photo and a short description of every species for the public web.

For each species in src/txori_kantua/species_names.json it asks Wikipedia (es,
falling back to en) for the article of the scientific name: the lead image, a
short plain-text introduction and the page URL. The photo's author and licence
come from Wikimedia Commons, so the web can credit them. Nothing is committed:
the files are written next to the web on the station.

    python3 tools/fetch_species_media.py --out /opt/txori-kantua/web/species

Writes <out>/<slug>.jpg and <out>/media.json. Runs with the standard library
only; re-running skips species that already have a photo (use --force).
"""
import argparse
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = ROOT / 'src' / 'txori_kantua' / 'species_names.json'
UA = 'txori-kantua-station/0.1 (educational bird-listening station; non-commercial)'
WIDTH = 800


def get(url, params=None, raw=False):
    if params:
        url += '?' + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={'User-Agent': UA})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read()
            return data if raw else json.loads(data)
        except urllib.error.HTTPError as exc:
            if attempt == 4 or exc.code not in (429, 500, 502, 503, 504):
                raise
            # Wikimedia rate limit: honour Retry-After, else back off exponentially.
            retry = exc.headers.get('Retry-After', '')
            time.sleep(int(retry) if retry.isdigit() else 5 * 2 ** attempt)
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2 * (attempt + 1))


def slug(name):
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')


def strip_html(text):
    return html.unescape(re.sub(r'<[^>]+>', '', text or '')).strip()


def article(lang, title):
    data = get(f'https://{lang}.wikipedia.org/w/api.php', {
        'action': 'query', 'format': 'json', 'formatversion': 2, 'redirects': 1, 'titles': title,
        'prop': 'pageimages|extracts|info', 'piprop': 'thumbnail|name', 'pithumbsize': WIDTH,
        'exintro': 1, 'explaintext': 1, 'exsentences': 3, 'inprop': 'url'})
    pages = data.get('query', {}).get('pages', [])
    if not pages or pages[0].get('missing'):
        return None
    return pages[0]


def credit(file_name):
    data = get('https://commons.wikimedia.org/w/api.php', {
        'action': 'query', 'format': 'json', 'formatversion': 2, 'titles': 'File:' + file_name,
        'prop': 'imageinfo', 'iiprop': 'extmetadata|url'})
    pages = data.get('query', {}).get('pages', [])
    info = (pages[0].get('imageinfo') or [{}])[0] if pages else {}
    meta = info.get('extmetadata', {})
    return {'author': strip_html(meta.get('Artist', {}).get('value')) or 'Wikimedia Commons',
            'license': strip_html(meta.get('LicenseShortName', {}).get('value')),
            'source': info.get('descriptionurl', 'https://commons.wikimedia.org/wiki/File:' + file_name)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--first', nargs='*', default=[], metavar='NAME',
                        help='scientific names to fetch before the rest (e.g. species already detected)')
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    index_path = args.out / 'media.json'
    index = json.loads(index_path.read_text(encoding='utf-8')) if index_path.exists() else {}
    names = json.loads(NAMES.read_text(encoding='utf-8'))
    missing = []
    reviewed = json.loads((NAMES.parent / 'bird_names.json').read_text(encoding='utf-8'))
    first = [n for n in [*args.first, *sorted(reviewed)] if n in names]
    order = list(dict.fromkeys(first + sorted(names)))
    for number, scientific in enumerate(order, 1):
        entry = index.get(scientific, {})
        image = args.out / f'{slug(scientific)}.jpg'
        if entry.get('image') and image.exists() and not args.force:
            continue
        entry = {}
        for lang in ('es', 'en'):
            try:
                page = article(lang, scientific)
            except Exception as exc:
                print(f'  {scientific}: {lang} failed: {exc}', file=sys.stderr)
                continue
            if not page:
                continue
            if not entry.get('text') and page.get('extract'):
                entry.update(text=page['extract'].strip(), text_lang=lang, page=page.get('fullurl'))
            if not entry.get('image') and page.get('thumbnail') and page.get('pageimage'):
                try:
                    image.write_bytes(get(page['thumbnail']['source'], raw=True))
                    entry.update(image=image.name, **{'credit': credit(page['pageimage'])})
                except Exception as exc:
                    print(f'  {scientific}: image failed: {exc}', file=sys.stderr)
            if entry.get('text') and entry.get('image'):
                break
        if not entry.get('image'):
            missing.append(scientific)
        index[scientific] = entry
        print(f'[{number}/{len(names)}] {scientific}: {"photo" if entry.get("image") else "NO PHOTO"}'
              f'{", text" if entry.get("text") else ""}', flush=True)
        time.sleep(1.0)
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True), encoding='utf-8')
    print(f'done: {len(index)} species, {len(missing)} without photo {missing[:10]}')


if __name__ == '__main__':
    main()
