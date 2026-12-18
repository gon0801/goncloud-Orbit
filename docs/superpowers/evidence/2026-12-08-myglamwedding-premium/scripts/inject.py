import json,subprocess,sys,re
A='/Users/gon/dev/tgw-ab.sh'
def ab(*a): return subprocess.run([A,'work',*a],capture_output=True,text=True).stdout.strip()
page=open('out/A-cart.html').read(); drawer=open('out/A-cart-drawer.html').read()
page=re.sub(r'<script>.*?</script>','',page,flags=re.S)
for vw,vh in ((360,800),(390,844),(1440,1000)):
    ab('set','viewport',str(vw),str(vh)); ab('open','https://myglamwedding.com/cart')
    ab('eval',"document.getElementById('PBarNextFrameWrapper')?.remove(); document.getElementById('MainContent').innerHTML="+json.dumps(page))
    r=json.loads(ab('a11y','--json'))['data']
    ids=ab('eval','JSON.stringify((()=>{const m={};document.querySelectorAll("[id]").forEach(e=>m[e.id]=(m[e.id]||0)+1);return Object.entries(m).filter(([k,v])=>v>1)})())')
    q=ab('eval','JSON.stringify({inputH:document.querySelector(".cart-qty input").getBoundingClientRect().height,label:document.querySelector("label[for^=cart-quantity-]").innerText,sw:document.documentElement.scrollWidth})')
    print(vw,'axe',[(v['id'],v['nodeCount']) for v in r['violations']],'ids dup',ids,q)
