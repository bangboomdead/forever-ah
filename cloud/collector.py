#!/usr/bin/env python3
"""Download the WoW Forever US PvP Horde auction house (house 113) from Blizzard's Game Data API.

Cloud version of collect.ps1 (runs in GitHub Actions). Standard library only.
Needs env BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET (repo Actions secrets).
Writes into the data folder:
  history/<snapshot>.csv.gz   one file per new Blizzard snapshot (same columns as the PC version)
  ladder-commodities.json, ladder-items.json   cheapest 15 price tiers per item (Buy pane)
  names.csv                   item names (Forever item data, then Retail; unknowns retried daily)
  state.json                  Last-Modified of the last saved snapshot per kind
Prints changed=true/false to $GITHUB_OUTPUT.
"""
import re
import argparse, base64, csv, gzip, io, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

REGION = 'us'
API = f'https://{REGION}.api.blizzard.com'
NS = f'dynamic-forever-{REGION}'
HOUSE = 113          # Horde PvP (110/113/116 = PvP Alliance/Horde/Blackwater)
RULESET = 1
KEEP_DAYS = 45       # hourly history kept in the data branch
UA = {'User-Agent': 'forever-ah-tracker'}


def log(msg):
    print(datetime.now(timezone.utc).strftime('%H:%M:%S'), msg, flush=True)


def token():
    cid, sec = os.environ.get('BLIZZARD_CLIENT_ID', '').strip(), os.environ.get('BLIZZARD_CLIENT_SECRET', '').strip()
    if not cid or not sec:
        sys.exit('Missing BLIZZARD_CLIENT_ID / BLIZZARD_CLIENT_SECRET secrets')
    basic = base64.b64encode(f'{cid}:{sec}'.encode()).decode()
    req = urllib.request.Request('https://oauth.battle.net/token', data=b'grant_type=client_credentials',
                                 headers={**UA, 'Authorization': f'Basic {basic}', 'Content-Type': 'application/x-www-form-urlencoded'})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)['access_token']


def get(url, tok, if_modified=None, retries=3):
    """GET JSON. Returns (data, last_modified) or (None, None) on 304 Not Modified."""
    h = {**UA, 'Authorization': f'Bearer {tok}', 'Accept-Encoding': 'gzip'}
    if if_modified:
        h['If-Modified-Since'] = if_modified
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=180) as r:
                raw = r.read()
                if r.headers.get('Content-Encoding') == 'gzip':
                    raw = gzip.decompress(raw)
                return json.loads(raw), r.headers.get('Last-Modified')
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return None, None
            if e.code in (404,) or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries - 1:
                raise
        time.sleep(5 * (attempt + 1))


def summarize(auctions):
    """item id -> sorted [(unit price, qty)], listing count."""
    g, n = {}, {}
    for a in auctions:
        iid = int(a['item']['id']); q = max(1, int(a.get('quantity') or 1))
        if 'unit_price' in a:
            p = float(a['unit_price'])
        elif a.get('buyout'):
            p = float(a['buyout']) / q
        else:
            continue  # bid-only
        d = g.setdefault(iid, {})
        d[p] = d.get(p, 0) + q
        n[iid] = n.get(iid, 0) + 1
    return {k: sorted(v.items()) for k, v in g.items()}, n


def rnd(x):
    return int(round(x))


def rows_and_ladder(snap_s, kind, g, n):
    rows, lad = [], {}
    for iid, tiers in g.items():
        total = sum(q for _, q in tiers)
        mn = tiers[0][0]; p10 = p25 = p50 = None; cum = 0
        for p, q in tiers:
            cum += q
            if p10 is None and cum >= 0.10 * total: p10 = p
            if p25 is None and cum >= 0.25 * total: p25 = p
            if p50 is None and cum >= 0.50 * total: p50 = p; break
        rows.append([snap_s, HOUSE, kind, iid, rnd(mn), rnd(p10), rnd(p25), rnd(p50), total, n[iid]])
        lad[str(iid)] = [[rnd(p), q] for p, q in tiers[:15]]
    return rows, lad


def load_json(path, default):
    try:
        return json.load(open(path, encoding='utf-8'))
    except (OSError, ValueError):
        return default


QUALITY = ['POOR', 'COMMON', 'UNCOMMON', 'RARE', 'EPIC', 'LEGENDARY', 'ARTIFACT', 'HEIRLOOM']


def lookup_item(iid, tok):
    """Name, source, quality index and icon name: Forever's item data first, then Retail's."""
    for ns in (f'static-forever-{REGION}', f'static-{REGION}'):
        try:
            d, _ = get(f'{API}/data/wow/item/{iid}?namespace={ns}&locale=en_US', tok, retries=1)
        except Exception:
            continue
        if not d or not d.get('name'):
            continue
        q = (d.get('quality') or {}).get('type', '')
        ql = str(QUALITY.index(q)) if q in QUALITY else ''
        icon = ''
        for mns in (ns, f'static-{REGION}', f'static-classic-{REGION}'):   # icon: Forever media first, then Retail / Classic
            try:
                m, _ = get(f'{API}/data/wow/media/item/{iid}?namespace={mns}', tok, retries=1)
            except Exception:
                continue
            for asset in (m or {}).get('assets', []):
                v = asset.get('value') or ''
                if asset.get('key') == 'icon' and re.fullmatch(r'https://[a-z0-9-]+\.worldofwarcraft\.com/[A-Za-z0-9_./-]+', v):
                    icon = v    # full Blizzard render URL; Forever icons are numeric file ids, not Wowhead names
            if icon:
                break
        cls = str((d.get('item_class') or {}).get('id', ''))
        slot = (d.get('inventory_type') or {}).get('name', '') or ''
        sub = (d.get('item_subclass') or {}).get('name', '') or ''
        req = str(d.get('required_level') or '')
        ilvl = str(d.get('level') or '')
        return d['name'], ('forever' if 'forever' in ns else 'retail'), ql, icon, cls, slot, sub, req, ilvl
    return '', 'unknown', '', '', '', '', '', '', ''


DETAIL_SINCE = '2026-12-14T21:30:00Z'   # rows checked before this predate the type/level columns


def update_names(data, tok, budget_s=420):
    """names.csv columns: item_id,name,source,checked_utc,quality,icon,meta_checked_utc"""
    from concurrent.futures import ThreadPoolExecutor
    path = os.path.join(data, 'names.csv')
    names = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8-sig', newline='') as f:
            for r in csv.reader(f):
                if len(r) >= 2 and r[0].strip().isdigit():
                    r = (r + [''] * 12)[:12]
                    names[int(r[0])] = r[1:12]
                    names[int(r[0])][1] = r[2] or 'tsm'
    seen = set()
    for fp in sorted(os.listdir(os.path.join(data, 'history'))):
        full = os.path.join(data, 'history', fp)
        opener = gzip.open(full, 'rt', encoding='utf-8') if fp.endswith('.gz') else open(full, encoding='utf-8-sig')
        with opener as f:
            for line in f:
                c = line.split(',', 4)
                if len(c) > 3 and c[3].isdigit():
                    seen.add(int(c[3]))
    now = datetime.now(timezone.utc)
    stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    retry_before = (now - timedelta(hours=24)).strftime('%Y-%m-%dT%H:%M:%SZ')
    unnamed = lambda i: names[i][0] in ('', '?')
    pending = sorted(i for i in seen if i not in names)
    pending += sorted(i for i in seen if i in names and unnamed(i) and names[i][2] < retry_before)
    has_icon = lambda i: names[i][4].startswith('https://')
    pending += sorted(i for i in seen if i in names and not unnamed(i) and (
        (not has_icon(i) and (names[i][4] or names[i][5] < retry_before))
        or (not names[i][8] and (names[i][5] < retry_before or names[i][5] < DETAIL_SINCE))))   # class/type/level not recorded yet
    pending = list(dict.fromkeys(pending))
    stats = {'looked_up': 0, 'forever': 0, 'retail': 0, 'unknown': 0}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for start in range(0, len(pending), 200):
            if time.time() - t0 > budget_s:
                break
            batch = pending[start:start + 200]
            for iid, (nm, src, ql, icon, cls, slot, sub, req, ilvl) in zip(batch, pool.map(lambda i: lookup_item(i, tok), batch)):
                old = names.get(iid)
                if old and not unnamed(iid) and not nm:
                    old[5] = stamp            # had a name already; only the icon lookup failed
                else:
                    names[iid] = [nm or (old[0] if old else '?'), src if nm else (old[1] if old else src), stamp, ql, icon, stamp, cls, slot, sub, req, ilvl]
                stats['looked_up'] += 1; stats[src] += 1
    with open(path, 'w', encoding='utf-8', newline='') as f:
        w = csv.writer(f, lineterminator='\r\n')
        w.writerow(['item_id', 'name', 'source', 'checked_utc', 'quality', 'icon', 'meta_checked_utc', 'item_class', 'slot', 'subclass', 'required_level', 'item_level'])
        for iid in sorted(names):
            w.writerow([iid] + names[iid])
    stats['left'] = sum(1 for i in seen if i not in names or unnamed(i))
    stats['no_icon'] = sum(1 for i in seen if i in names and not has_icon(i))
    return stats


def prune(data):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).strftime('%Y-%m-%d')
    hist = os.path.join(data, 'history')
    for fp in os.listdir(hist):
        if fp.startswith('legacy-'):           # migrated monthly files from the PC: legacy-YYYY-MM...
            old = fp[7:14] < cutoff[:7]
        else:                                  # snapshot files: YYYY-MM-DDTHH-MM-SSZ.csv.gz
            old = fp[:10] < cutoff
        if old:
            os.remove(os.path.join(hist, fp)); log(f'pruned {fp}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', required=True)
    a = ap.parse_args()
    os.makedirs(os.path.join(a.data, 'history'), exist_ok=True)
    state = load_json(os.path.join(a.data, 'state.json'), {})
    tok = token()
    changed = False
    errors = []
    for kind in ('commodities', 'items'):
        url = f'{API}/data/wow/ruleset/{RULESET}/auctions/{HOUSE}' + ('/commodities' if kind == 'commodities' else '') + f'?namespace={NS}&locale=en_US'
        try:
            d, lm = get(url, tok, state.get(kind))
        except Exception as e:
            errors.append(f'{kind} download failed: {e}'); log(errors[-1]); continue
        if d is None or (lm and state.get(kind) == lm):
            log(f'{kind}: no new snapshot'); continue
        snap = parsedate_to_datetime(lm).astimezone(timezone.utc) if lm else datetime.now(timezone.utc)
        s = snap.strftime('%Y-%m-%dT%H:%M:%SZ')
        g, n = summarize(d.get('auctions') or [])
        rows, lad = rows_and_ladder(s, kind, g, n)
        buf = io.StringIO(); w = csv.writer(buf, lineterminator='\r\n')
        w.writerow(['snapshot_utc', 'house_id', 'kind', 'item_id', 'min', 'p10', 'p25', 'median', 'qty', 'listings'])
        w.writerows(rows)
        with gzip.open(os.path.join(a.data, 'history', s.replace(':', '-') + f'-{kind}.csv.gz'), 'wt', encoding='utf-8', newline='') as f:
            f.write(buf.getvalue())
        with open(os.path.join(a.data, f'ladder-{kind}.json'), 'w', encoding='utf-8') as f:
            json.dump({'snap': s, 'tiers': lad}, f, separators=(',', ':'))
        state[kind] = lm
        changed = True
        log(f'{kind}: snapshot {s}, {len(g)} items, {len(d.get("auctions") or [])} listings')
    try:
        ns = update_names(a.data, tok)
        if ns['looked_up']:
            changed = True
            log(f"names: looked up {ns['looked_up']} (Forever {ns['forever']}, Retail {ns['retail']}, unknown {ns['unknown']}); {ns['left']} unnamed, {ns['no_icon']} without icon")
    except Exception as e:
        errors.append(f'name lookup failed: {e}'); log(errors[-1])
    if changed:
        prune(a.data)
    json.dump(state, open(os.path.join(a.data, 'state.json'), 'w'), indent=1)
    out = os.environ.get('GITHUB_OUTPUT')
    if out:
        with open(out, 'a') as f:
            f.write(f"changed={'true' if changed else 'false'}\n")
    if errors and not changed:
        sys.exit('; '.join(errors))


if __name__ == '__main__':
    main()
