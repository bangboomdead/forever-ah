#!/usr/bin/env python3
"""Build the public dashboard (site/index.html) from the data folder.

Python port of AhBuild.cs. Reads data/history/*.csv[.gz], data/names.csv, data/ladder-*.json,
and writes <out>/index.html from cloud/dashboard-template.html. Standard library only.
"""
import argparse, csv, glob, gzip, io, json, math, os, re, statistics
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
WATCH = [248822, 248821, 248823, 13464, 13465, 13463, 13467, 13468, 12363, 12365, 12359]


def open_text(path):
    if path.endswith('.gz'):
        return io.TextIOWrapper(gzip.open(path, 'rb'), encoding='utf-8', newline='')
    return open(path, encoding='utf-8-sig', newline='')


def fnum(s):
    try:
        return float(s) if s != '' else math.nan
    except ValueError:
        return math.nan


def parse_t(s):
    try:
        return datetime.strptime(s.strip(), '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        return None


RENDER = 'https://render.worldofwarcraft.com/'
meta = {}  # item_id -> (quality index, icon path)


def read_names(path):
    names = {}
    if not os.path.exists(path):
        return names
    with open_text(path) as f:
        for row in csv.reader(f):
            if len(row) < 2 or not row[0].strip().isdigit():
                continue
            n = row[1].strip()
            if n and n != '?':
                names[int(row[0])] = n
            if len(row) >= 6:
                q, ic = row[4].strip(), row[5].strip()
                if not re.fullmatch(r'https://[a-z0-9-]+\.worldofwarcraft\.com/[A-Za-z0-9_./-]{1,200}', ic):
                    ic = ''
                elif ic.startswith(RENDER):
                    ic = ic[len(RENDER):]          # shorter in the page; the template adds the prefix back
                cl = row[7].strip() if len(row) >= 9 else ''
                sl = row[8].strip() if len(row) >= 9 else ''
                gear = cl in ('2', '4')                  # 2 = Weapon, 4 = Armor
                sl = sl if gear and re.fullmatch(r"[A-Za-z0-9 '\-]{1,40}", sl) else ''
                st = row[9].strip() if len(row) >= 12 and gear else ''
                st = st if re.fullmatch(r"[A-Za-z0-9 '\-]{1,40}", st) else ''
                rl = int(row[10]) if len(row) >= 12 and gear and row[10].strip().isdigit() else None
                il = int(row[11]) if len(row) >= 12 and gear and row[11].strip().isdigit() else None
                if q.isdigit() or ic or gear:
                    meta[int(row[0])] = (int(q) if q.isdigit() else None, ic, ('w' if cl == '2' else 'a') if gear else '', sl, st, rl, il)
    return names


def history_files(data):
    h = os.path.join(data, 'history')
    return sorted(glob.glob(os.path.join(h, '*.csv')) + glob.glob(os.path.join(h, '*.csv.gz')))


def N(v):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else int(round(v))


def build_data(data, days=21, gear_series=600, now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    names = read_names(os.path.join(data, 'names.csv'))
    watch = set(WATCH)
    rows, times = [], set()
    for f in history_files(data):
        with open_text(f) as fh:
            for line in fh:
                if not line or line[0] == 's':
                    continue
                c = line.rstrip('\r\n').split(',')
                if len(c) < 10:
                    continue
                t = parse_t(c[0])
                if t is None or t < cutoff:
                    continue
                rows.append((t, c)); times.add(t)
    snaps = sorted(times)
    sidx = {t: i for i, t in enumerate(snaps)}
    items = {}
    for t, c in rows:
        try:
            iid = int(c[3])
        except ValueError:
            continue
        it = items.get(iid)
        if it is None:
            it = items[iid] = {'id': iid, 'kind': '', 'pts': []}
        if c[2] != 'scan' and (it['kind'] in ('', 'scan') or c[2] == 'commodities'):
            it['kind'] = c[2]
        if it['kind'] == '':
            it['kind'] = c[2]
        mn, p10, p25, med = fnum(c[4]), fnum(c[5]), fnum(c[6]), fnum(c[7])
        try: q = int(c[8])
        except ValueError: q = 0
        try: l = int(c[9])
        except ValueError: l = 0
        it['pts'].append({'S': sidx[t], 'Min': mn, 'P10': p10, 'P25': p25, 'Med': med, 'Q': q, 'L': l,
                          'Price': mn if math.isnan(p10) else p10})
    for it in items.values():
        it['pts'].sort(key=lambda p: p['S'])
        merged = []
        for p in it['pts']:
            if merged and merged[-1]['S'] == p['S']:
                last = merged[-1]
                if p['Price'] < last['Price']:
                    p['Q'] += last['Q']; p['L'] += last['L']; merged[-1] = p
                else:
                    last['Q'] += p['Q']; last['L'] += p['L']
            else:
                merged.append(p)
        it['pts'] = merged
    latest = len(snaps) - 1
    gear = [it for it in items.values() if it['kind'] != 'commodities' and it['id'] not in watch]
    gear.sort(key=lambda it: -sum(p['L'] for p in it['pts']))
    with_series = {it['id'] for it in gear[:gear_series]}

    def price_at_or_before(it, t):
        for p in reversed(it['pts']):
            if snaps[p['S']] <= t:
                return p['Price']
        return math.nan

    out_items = []
    latest_t = snaps[latest] if snaps else now
    for it in items.values():
        pts = it['pts']
        if not pts:
            continue
        last = pts[-1]
        listed = last['S'] == latest
        base, ql = [], []
        for p in pts:
            t = snaps[p['S']]
            if latest_t - timedelta(hours=96) <= t <= latest_t - timedelta(hours=24):
                if not math.isnan(p['Price']): base.append(p['Price'])
                ql.append(p['Q'])
        o = {'id': it['id'], 'n': names.get(it['id'], ''),
             'k': 'c' if it['kind'] == 'commodities' else 'i' if it['kind'] == 'items' else 's',
             'on': 1 if listed else 0,
             'cur': N(last['Price']) if listed else None, 'min': N(last['Min']) if listed else None,
             'p25': N(last['P25']) if listed else None, 'med': N(last['Med']) if listed else None,
             'q': last['Q'] if listed else 0, 'l': last['L'] if listed else 0,
             'last': N(last['Price']),
             'p24': N(price_at_or_before(it, latest_t - timedelta(hours=23))),
             'p7': N(price_at_or_before(it, latest_t - timedelta(days=6.5))),
             'base': N(statistics.median(base)) if base else None,
             'qbase': N(statistics.median(ql)) if ql else None,
             'first': pts[0]['S'], 'lastS': last['S']}
        m = meta.get(it['id'])
        if m:
            if m[0] is not None: o['ql'] = m[0]
            if m[1]: o['ic'] = m[1]
            if m[2]: o['cl'] = m[2]
            if m[3]: o['sl'] = m[3]
            if len(m) > 4:
                if m[4]: o['st'] = m[4]
                if m[5] is not None: o['rl'] = m[5]
                if m[6] is not None: o['il'] = m[6]
        if it['kind'] == 'commodities' or it['id'] in watch or it['id'] in with_series:
            off = pts[0]['S']; j = 0; pr, mn, qs = [], [], []
            for s in range(off, last['S'] + 1):
                if j < len(pts) and pts[j]['S'] == s:
                    pr.append(N(pts[j]['Price'])); mn.append(N(pts[j]['Min'])); qs.append(pts[j]['Q']); j += 1
                else:
                    pr.append(None); mn.append(None); qs.append(None)
            o.update({'o': off, 'pr': pr, 'mn': mn, 'qs': qs})
        out_items.append(o)
    return {'generated': now.strftime('%Y-%m-%dT%H:%M:%SZ'), 'issues': None,
            'snaps': [int(t.timestamp()) for t in snaps], 'items': out_items}


def js(obj):
    """JSON that is safe to embed inside a <script> block."""
    s = json.dumps(obj, separators=(',', ':'), ensure_ascii=True)
    return s.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--days', type=int, default=21)
    a = ap.parse_args()
    data = build_data(a.data, a.days)
    lad = {}
    for k, key in (('commodities', 'c'), ('items', 'i')):
        p = os.path.join(a.data, f'ladder-{k}.json')
        lad[key] = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else None
    tpl = open(os.path.join(HERE, 'dashboard-template.html'), encoding='utf-8').read()
    html = tpl.replace('/*DATA*/null/*END*/', js(data)).replace('/*LADDER*/null/*LEND*/', js(lad)).replace('<body>', '<body data-public="1">')
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, 'index.html'), 'w', encoding='utf-8') as f:
        f.write(html)
    open(os.path.join(a.out, '.nojekyll'), 'w').close()
    print(f"built {len(data['items'])} items, {len(data['snaps'])} snapshots")


if __name__ == '__main__':
    main()
