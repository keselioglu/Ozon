import json, sys, os, collections, openpyxl
sys.path.insert(0, r"C:\Git\mands-product-crawl"); os.chdir(r"C:\Git\mands-product-crawl")
import content_text
PACK = r"C:\Users\Tugberk\AppData\Local\Temp\ozon_seo_agent_test"
d = json.load(open(sys.argv[1], encoding="utf-8"))
prods = {p['offer_id']: p for p in json.load(open(os.path.join(PACK, 'products.json'), encoding='utf-8'))}
allowed = json.load(open(os.path.join(PACK, 'allowed_values.json'), encoding='utf-8'))
wb = openpyxl.load_workbook(os.path.join(PACK, 'Ozon_SEO_Rules_v2.xlsx'), read_only=True)
def sheet(name):
    rows = list(wb[name].iter_rows(values_only=True))
    return rows
q = sheet('Queries'); hi = next(i for i, r in enumerate(q) if r and 'x' == r[0])
qh = q[hi]; print('Queries header', qh)
qrows = [dict(zip(qh, r)) for r in q[hi+1:]]
c = sheet('Copy'); ci = next(i for i, r in enumerate(c) if r and 'x' == r[0]); ch = c[ci]; print('Copy header', ch)
copy_ids = {r[3]: r[6] for r in c[ci+1:] if r}
problems = []
support_bad = []
print('proposals', len(d['proposals']), 'offers match', {p['offer_id'] for p in d['proposals']} == set(prods))
st = collections.Counter(p['status'] for p in d['proposals']); print('status', dict(st))
for p in d['proposals']:
    o = p['offer_id']; src = prods[o]['source_page_content']; key = prods[o]['allowed_fields_key']
    a = allowed[key]
    fin = p['annotation'].get('final')
    if fin:
        try:
            r = content_text.validate(fin, source_text=json.dumps(src, ensure_ascii=False))
        except Exception as e:
            r = f'EXC {e}'
        if isinstance(r, str) and r.startswith('EXC'):
            problems.append((o, '4191 validate', r))
        if len(fin) != p['annotation'].get('chars'): problems.append((o, 'chars mismatch', len(fin), p['annotation'].get('chars')))
    cid = p['annotation'].get('copy_option_id')
    if cid and cid not in copy_ids: problems.append((o, 'copy id missing', cid))
    for fid, f in p['fields'].items():
        if fid not in a['active_fields'] and f.get('action') == 'change':
            problems.append((o, 'inactive field changed', fid))
        for v in f.get('values') or []:
            vals = {x['id']: x['value'] for x in a['dictionary_values'].get(fid, [])}
            if v['id'] not in vals: problems.append((o, 'id not in dict', fid, v))
            elif vals[v['id']] != v['value']: problems.append((o, 'id/name mismatch', fid, v, vals[v['id']]))
    pq = p['primary_query']
    if pq and pq.get('csv_row'):
        hits = [r for r in qrows if str(r.get('CSV row') or r.get('CSV Row') or '') == str(pq['csv_row'])]
        if not hits: problems.append((o, 'csv row not found', pq['csv_row']))
        else:
            h = hits[0]
            qtext = next((h[k] for k in h if k and 'uery' in str(k)), None)
            if (qtext or '').strip().lower() != pq['query'].strip().lower():
                problems.append((o, 'query text differs', pq['query'], qtext))
            if pq.get('popularity') is not None and abs(float(pq['popularity']) - float(h.get('Popularity') or 0)) > 0.5:
                problems.append((o, 'popularity differs', pq['popularity'], h.get('Popularity')))
            if pq.get('order_cvr') is not None and abs(float(pq['order_cvr']) - float(h.get('Order CVR') or 0)) > 0.0006:
                problems.append((o, 'order CVR differs', pq['order_cvr'], h.get('Order CVR')))
    for sq in p.get('supporting_queries') or []:
        if not sq.get('csv_row'): continue
        hits = [r for r in qrows if str(r.get('CSV row') or '') == str(sq['csv_row'])]
        qt = next((hits[0][k] for k in hits[0] if k and 'uery' in str(k)), None) if hits else None
        if not hits or (qt or '').strip().lower() != (sq.get('query') or '').strip().lower():
            support_bad.append((p['case'], sq.get('query'), sq.get('csv_row'), qt))
    print(p['case'], o, p['status'], '|', p['type_check'].get('verdict'), '|', (pq or {}).get('query'), (pq or {}).get('popularity'), '|', p['fields'].get('4180', {}).get('new') or '(title unchanged)')
print('PROBLEMS', len(problems))
print('SUPPORTING QUERIES not matching their CSV row', len(support_bad))
for x in support_bad: print('  ', x)
for x in problems: print(' ', x)
for p in d['proposals']:
    cid = p['annotation'].get('copy_option_id')
    if cid:
        txt = copy_ids.get(cid) or ''
        par = p['annotation'].get('paragraph') or ''
        print('COPY', p['case'], cid, 'exact' if txt.strip() == par.strip() else 'adapted', '|', txt[:120].replace('\n',' '), '||', par[:120].replace('\n',' '))
lens = [p['annotation'].get('chars') for p in d['proposals']]
print('chars', min(lens), max(lens))
print('title unchanged:', [p['case'] for p in d['proposals'] if p['fields'].get('4180',{}).get('action')!='change'])
print('4191 unchanged:', [p['case'] for p in d['proposals'] if p['fields'].get('4191',{}).get('action')!='change'])
