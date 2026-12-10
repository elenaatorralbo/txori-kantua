#!/usr/bin/env python3
"""Download a photo, names and a short description of every species for the public web.

For every species in src/txori_kantua/species_names.json:

1. English Wikipedia resolves the scientific name (redirects) to its article,
   its Wikidata item and its lead image.
2. Wikidata gives the common name in Spanish, Basque and English and the
   titles of the Spanish and Basque articles.
3. Each Wikipedia (es, eu, en) gives a short plain-text introduction.
4. Wikimedia Commons gives the photo's author and licence and a thumbnail at a
   standard width (non-standard widths are rate limited by Wikimedia).

The API calls are batched (20-50 titles per request), so a full run is a few
dozen requests plus one download per photo. Nothing is committed: the files
are written next to the web on the station.

    python3 tools/fetch_species_media.py --out /opt/txori-kantua/web/species

Writes <out>/<slug>.jpg and <out>/media.json. Existing photos are kept unless
--force. Runs with the standard library only.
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
UA = 'txori-kantua-station/0.2 (educational bird-listening station; non-commercial)'
WIDTH = 960  # a standard Wikimedia thumbnail step
LANGS = ('es', 'eu', 'en')


def get(url, params=None, raw=False):
    if params:
        url += '?' + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={'User-Agent': UA})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read()
            return data if raw else json.loads(data)
        except urllib.error.HTTPError as exc:
            if attempt == 5 or exc.code not in (429, 500, 502, 503, 504):
                raise
            retry = exc.headers.get('Retry-After', '')
            wait = int(retry) if retry.isdigit() else 5 * 2 ** attempt
            print(f'  HTTP {exc.code}, waiting {wait}s', file=sys.stderr, flush=True)
            time.sleep(wait)
        except (urllib.error.URLError, TimeoutError):
            if attempt == 5:
                raise
            time.sleep(3 * (attempt + 1))


def chunks(items, size):
    items = list(items)
    for start in range(0, len(items), size):
        yield items[start:start + size]


def slug(name):
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')


def strip_html(text):
    return html.unescape(re.sub(r'<[^>]+>', '', text or '')).strip()


def wiki_query(lang, titles, **extra):
    """Pages keyed by the requested title (following normalisation and redirects)."""
    params = {'action': 'query', 'format': 'json', 'formatversion': 2, 'redirects': 1,
              'titles': '|'.join(titles), **extra}
    result, cont = {}, {}
    while True:
        data = get(f'https://{lang}.wikipedia.org/w/api.php', {**params, **cont})
        query = data.get('query', {})
        alias = {t: t for t in titles}
        for item in query.get('normalized', []) + query.get('redirects', []):
            for original, target in alias.items():
                if target == item['from']:
                    alias[original] = item['to']
        pages = {page['title']: page for page in query.get('pages', []) if not page.get('missing')}
        for original, final in alias.items():
            if final in pages:
                merged = result.setdefault(original, {})
                for key, value in pages[final].items():
                    merged.setdefault(key, value)
        if 'continue' not in data:
            return result
        cont = data['continue']


def extracts(lang, titles):
    out = {}
    for batch in chunks(titles, 20):  # TextExtracts serves at most 20 per request
        for title, page in wiki_query(lang, batch, prop='extracts|info', exintro=1, explaintext=1,
                                      exsentences=2, exlimit=20, inprop='url').items():
            if page.get('extract'):
                out[title] = {'text': page['extract'].strip(), 'page': page.get('fullurl')}
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--force', action='store_true', help='download photos again')
    parser.add_argument('--names', type=Path, default=NAMES, help='species_names.json to cover')
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    index_path = args.out / 'media.json'
    species = sorted(json.loads(args.names.read_text(encoding='utf-8')))

    print('1/4 English Wikipedia: articles, Wikidata items, lead images', flush=True)
    en = {}
    for batch in chunks(species, 50):
        en.update(wiki_query('en', batch, prop='pageprops|pageimages', ppprop='wikibase_item',
                             piprop='name', pilimit=50))
    qids = {sci: page['pageprops']['wikibase_item'] for sci, page in en.items()
            if page.get('pageprops', {}).get('wikibase_item')}

    print(f'2/4 Wikidata: names and article titles ({len(qids)} items)', flush=True)
    entities = {}
    for batch in chunks(sorted(set(qids.values())), 50):
        data = get('https://www.wikidata.org/w/api.php', {
            'action': 'wbgetentities', 'format': 'json', 'ids': '|'.join(batch),
            'props': 'labels|sitelinks', 'languages': '|'.join(LANGS), 'sitefilter': 'eswiki|euwiki|enwiki'})
        entities.update(data.get('entities', {}))

    print('3/4 Wikipedia es/eu/en: short descriptions', flush=True)
    texts = {}
    for lang in LANGS:
        titles = {}
        for sci, qid in qids.items():
            link = entities.get(qid, {}).get('sitelinks', {}).get(f'{lang}wiki')
            if link:
                titles[link['title']] = sci
        for title, value in extracts(lang, list(titles)).items():
            texts.setdefault(titles[title], {})[lang] = value

    print('4/4 Commons: photo credits and downloads', flush=True)
    files = {sci: page['pageimage'] for sci, page in en.items() if page.get('pageimage')}
    infos = {}
    for batch in chunks(sorted(set(files.values())), 50):
        data = get('https://commons.wikimedia.org/w/api.php', {
            'action': 'query', 'format': 'json', 'formatversion': 2,
            'titles': '|'.join('File:' + name for name in batch), 'redirects': 1,
            'prop': 'imageinfo', 'iiprop': 'extmetadata|url', 'iiurlwidth': WIDTH})
        query = data.get('query', {})
        alias = {item['from']: item['to'] for item in query.get('normalized', [])}
        by_title = {page['title']: page for page in query.get('pages', [])}
        for name in batch:
            page = by_title.get(alias.get('File:' + name, 'File:' + name))
            if page and page.get('imageinfo'):
                infos[name] = page['imageinfo'][0]

    index, missing = {}, []
    for number, sci in enumerate(species, 1):
        entry = {'names': {}, 'text': {}, 'page': {}}
        labels = entities.get(qids.get(sci, ''), {}).get('labels', {})
        for lang in LANGS:
            if lang in labels:
                entry['names'][lang] = labels[lang]['value']
            if lang in texts.get(sci, {}):
                entry['text'][lang] = texts[sci][lang]['text']
                entry['page'][lang] = texts[sci][lang]['page']
        info = infos.get(files.get(sci))
        image = args.out / f'{slug(sci)}.jpg'
        if info:
            meta = info.get('extmetadata', {})
            entry['credit'] = {
                'author': strip_html(meta.get('Artist', {}).get('value')) or 'Wikimedia Commons',
                'license': strip_html(meta.get('LicenseShortName', {}).get('value')),
                'source': info.get('descriptionurl')}
            if args.force or not image.exists():
                try:
                    image.write_bytes(get(info.get('thumburl') or info['url'], raw=True))
                    time.sleep(0.5)
                except Exception as exc:
                    print(f'  {sci}: download failed: {exc}', file=sys.stderr, flush=True)
        if image.exists():
            entry['image'] = image.name
        else:
            missing.append(sci)
        index[sci] = entry
        if number % 20 == 0 or number == len(species):
            index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True), encoding='utf-8')
            print(f'  {number}/{len(species)} species, {len(missing)} without photo so far', flush=True)
    print(f'done: {len(index)} species, {len(index) - len(missing)} with photo; without: {missing}')


if __name__ == '__main__':
    main()
