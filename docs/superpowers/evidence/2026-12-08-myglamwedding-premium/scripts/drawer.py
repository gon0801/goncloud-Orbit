import json,subprocess,re
A='/Users/gon/dev/tgw-ab.sh'
def ab(*a): return subprocess.run([A,'work',*a],capture_output=True,text=True).stdout.strip()
d=open('out/A-cart-drawer.html').read()
ab('set','viewport','390','844'); ab('open','https://myglamwedding.com/')
print(ab('eval',"(()=>{document.getElementById('PBarNextFrameWrapper')?.remove();const t=document.createElement('div');t.innerHTML="+json.dumps(d)+";document.querySelector('[data-cart-drawer]').replaceWith(t.querySelector('[data-cart-drawer]'));window.__velaCart.open();return 'ok'})()"))
print('antes',ab('eval','JSON.stringify({err_hidden:document.querySelector("[data-cart-error]").hidden,qty:document.querySelector("[data-cart-qty]").value,co:document.querySelector("[data-cart-checkout]").getAttribute("aria-disabled"),focus:document.activeElement.className})'))
ab('set','offline','on')
ab('click','[data-cart-qty-step="1"]')
import time; time.sleep(1.2)
print('offline',ab('eval','JSON.stringify({err_hidden:document.querySelector("[data-cart-error]").hidden,msg:document.querySelector("[data-cart-error] p").innerText,qty:document.querySelector("[data-cart-qty]").value,co:document.querySelector("[data-cart-checkout]").getAttribute("aria-disabled"),btn:!!document.querySelector("[data-cart-retry]"),qtyBtnH:document.querySelector("[data-cart-qty-step]").getBoundingClientRect().height})'))
r=json.loads(ab('a11y','--json'))['data']; print('axe drawer abierto',[(v['id'],v['nodeCount']) for v in r['violations']])
ab('set','offline','off')
ab('press','Escape'); print('cerrado',ab('eval','JSON.stringify({open:document.querySelector("[data-cart-drawer]").classList.contains("cd-open"),focus:document.activeElement.getAttribute("data-cart-open")!==null})'))
