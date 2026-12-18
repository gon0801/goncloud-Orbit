import json,subprocess,statistics,sys
A='/Users/gon/dev/tgw-ab.sh'
def ab(s,*a): return subprocess.run([A,s,*a],capture_output=True,text=True).stdout.strip()
JS='''new Promise(r=>{let lcp=0,cls=0;new PerformanceObserver(l=>{for(const e of l.getEntries())lcp=e.startTime}).observe({type:"largest-contentful-paint",buffered:true});new PerformanceObserver(l=>{for(const e of l.getEntries())if(!e.hadRecentInput)cls+=e.value}).observe({type:"layout-shift",buffered:true});setTimeout(()=>{const n=performance.getEntriesByType("navigation")[0];const fcp=performance.getEntriesByName("first-contentful-paint")[0];const res=performance.getEntriesByType("resource");const bad=res.filter(x=>x.responseStatus>=400).map(x=>x.responseStatus+" "+x.name.slice(0,90));const dup=Object.entries(res.reduce((m,x)=>(m[x.name]=(m[x.name]||0)+1,m),{})).filter(([k,v])=>v>1).length;r(JSON.stringify({ttfb:Math.round(n.responseStart),fcp:Math.round(fcp?fcp.startTime:0),lcp:Math.round(lcp),cls:+cls.toFixed(4),bad,dup,reqs:res.length}))},2500)})'''
pages=['/','/collections/arras','/products/arras-matrimoniales-bano-oro-24k-caoba-boda-wedding-unity-coins','/cart']
out={}
for s in ('base','work'):
    ab(s,'set','viewport','390','844')
    for p in pages:
        runs=[]
        for i in range(3):
            ab(s,'open','https://myglamwedding.com'+p)
            runs.append(json.loads(json.loads(ab(s,'eval',JS))))
        out[(s,p)]=runs
for p in pages:
    for s in ('base','work'):
        r=out[(s,p)]
        print(s,p[:30],'FCP',statistics.median(x['fcp'] for x in r),'LCP',statistics.median(x['lcp'] for x in r),'CLS',max(x['cls'] for x in r),'TTFB',statistics.median(x['ttfb'] for x in r),'reqs',r[-1]['reqs'],'dupRes',r[-1]['dup'],'4xx',sorted(set(b for x in r for b in x['bad']))[:3])
