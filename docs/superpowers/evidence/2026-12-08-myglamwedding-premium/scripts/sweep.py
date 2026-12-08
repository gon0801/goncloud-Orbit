#!/usr/bin/env python3
"""uso: sweep.py <base|work> <salida> [paginas...]  -> axe por viewport + capturas 390/1440 + id de tema"""
import json, subprocess, sys, os, re
sess, out = sys.argv[1], os.path.abspath(sys.argv[2])
extra = sys.argv[3:]
env = dict(os.environ)
exec(open('/Users/gon/dev/.tgw-env').read().replace('export ','').replace('"','').replace("'",'').split('\n')[0] and '')
WORK = '194219147562'; BASE = '194147516714'
want = int(WORK if sess == 'work' else BASE)
CAOBA = 'arras-matrimoniales-bano-oro-24k-caoba-boda-wedding-unity-coins'
pages = extra or ['/', '/collections', '/collections/all', '/collections/arras', f'/products/{CAOBA}', '/products/personalizacion-placa', '/cart']
os.makedirs(out, exist_ok=True)
def ab(*a, timeout=90):
    r = subprocess.run(['/Users/gon/dev/tgw-ab.sh', sess, *a], capture_output=True, text=True, timeout=timeout)
    return r.stdout.strip()
if sess == 'work':
    ab('open', f'https://myglamwedding.com/?preview_theme_id={WORK}')
res = {}
for p in pages:
    slug = re.sub(r'[^a-z0-9]+', '-', p.lower()).strip('-')[:40] or 'home'
    for vw, vh in ((360, 800), (390, 844), (1440, 1000)):
        ab('set', 'viewport', str(vw), str(vh))
        ab('open', 'https://myglamwedding.com' + p)
        tid = ab('eval', 'window.Shopify?.theme?.id')
        ok = tid.strip('"') == str(want)
        ab('eval', "document.getElementById('PBarNextFrameWrapper')?.remove()")
        a = ab('a11y', '--json')
        try:
            d = json.loads(a)['data']
            v = [(x['id'], x['nodeCount']) for x in d['violations']]
        except Exception as e:
            v = [('ERR', a[:100])]
        sw = ab('eval', 'document.documentElement.scrollWidth')
        res[f'{p}@{vw}'] = {'theme_ok': ok, 'violations': len(v), 'ids': v, 'scrollWidth': sw}
        if vw in (390, 1440):
            ab('eval', "(async()=>{document.getElementById('PBarNextFrameWrapper')?.remove();for(let y=0;y<document.body.scrollHeight;y+=600){scrollTo(0,y);await new Promise(r=>setTimeout(r,120))}scrollTo(0,0);await new Promise(r=>setTimeout(r,500));return 1})()")
            ab('screenshot', '--full', f'{out}/{slug}-{vw}.png')
json.dump(res, open(f'{out}/axe.json', 'w'), indent=1, ensure_ascii=False)
for k, v in res.items(): print(k, v['theme_ok'], v['violations'], v['ids'], v['scrollWidth'])
