import { Liquid } from 'liquidjs';
import fs from 'fs';
const T=process.env.THEME||'/Users/gon/dev/myglamwedding-theme';
const mk=(g)=>{const e = new Liquid({ globals:g, root:[T+'/snippets',T+'/sections',T+'/templates'], extname:'.liquid', jsTruthy:false, strictVariables:false, strictFilters:false });
e.registerTag('schema',{parse(t,toks){ this.tpl=[]; let tok; while((tok=toks.shift())){ if(tok.name==='endschema')break; }}, render(){return ''}});
e.registerFilter('money',c=>'$'+(c/100).toLocaleString('en-US',{minimumFractionDigits:0}));
e.registerFilter('money_with_currency',c=>'$'+(c/100)+' MXN');
e.registerFilter('image_url',()=>'x.jpg');
e.registerFilter('image_tag',()=>'<img src="x.jpg" alt="">');
e.registerFilter('escape',v=>String(v??''));
return e;};
const item=(o)=>({key:o.key,quantity:o.q||1,final_line_price:o.price,image:null,url_to_remove:'/cart/change?id='+o.key+'&quantity=0',
  product:{title:o.title,url:'/products/x',tags:o.addon?['addon-placa']:[],handle:o.addon?'personalizacion-placa':'x'},
  variant:{title:o.vt||'Centenario',metafields:{}},options_with_values:o.addon?[]:[{value:o.vt||'Centenario'}],properties:o.props||{}});
const base={settings:{shipping_mx_amount:199},localization:{country:{iso_code:'MX'}},routes:{cart_url:'/cart',all_products_collection_url:'/collections/all'},
  collections:{arras:{url:'/collections/arras'}},section:{settings:{}}};
const scen={
 'A MX linked':{cart:{item_count:2,currency:{iso_code:'MXN'},requires_shipping:true,total_price:188900+10000,items:[item({key:'k1',title:'Estuche Caoba',price:188900,props:{_placa:'abc'}}),item({key:'k2',title:'Personalización de placa',price:10000,addon:true,props:{_placa:'abc'}})]}},
 'B orphan (placa sin estuche)':{cart:{item_count:1,currency:{iso_code:'MXN'},requires_shipping:true,total_price:10000,items:[item({key:'k2',title:'Personalización de placa',price:10000,addon:true,props:{_placa:'abc'}})]}},
 'B2 orphan (placa con ref distinta)':{cart:{item_count:2,currency:{iso_code:'MXN'},requires_shipping:true,total_price:198900,items:[item({key:'k1',title:'Estuche Caoba',price:188900,props:{_placa:'zzz'}}),item({key:'k2',title:'Placa',price:10000,addon:true,props:{_placa:'abc'}})]}},
 'F dos estuches con placa':{cart:{item_count:4,currency:{iso_code:'MXN'},requires_shipping:true,total_price:2*198900,items:[item({key:'k1',title:'Estuche Caoba',price:188900,props:{_placa:'aaa'}}),item({key:'k2',title:'Personalización de placa',price:10000,addon:true,props:{_placa:'aaa'}}),item({key:'k3',title:'Estuche Nogal',price:188900,props:{_placa:'bbb'}}),item({key:'k4',title:'Personalización de placa',price:10000,addon:true,props:{_placa:'bbb'}})]}},
 'G quitado uno':{cart:{item_count:2,currency:{iso_code:'MXN'},requires_shipping:true,total_price:198900,items:[item({key:'k3',title:'Estuche Nogal',price:188900,props:{_placa:'bbb'}}),item({key:'k4',title:'Personalización de placa',price:10000,addon:true,props:{_placa:'bbb'}})]}},
 'H mismo código, 1 cargo':{cart:{item_count:3,currency:{iso_code:'MXN'},requires_shipping:true,total_price:387800,items:[item({key:'k1',title:'Estuche Caoba',price:188900,props:{_placa:'aaa'}}),item({key:'k3',title:'Estuche Nogal',price:188900,props:{_placa:'aaa'}}),item({key:'k2',title:'Personalización de placa',price:10000,addon:true,props:{_placa:'aaa'}})]}},
 'C US/USD':{localization:{country:{iso_code:'US'}},cart:{item_count:1,currency:{iso_code:'USD'},requires_shipping:true,total_price:9900,items:[item({key:'k1',title:'Estuche Caoba',price:9900})]}},
 'D MX envío vacío':{settings:{shipping_mx_amount:''},cart:{item_count:1,currency:{iso_code:'MXN'},requires_shipping:true,total_price:188900,items:[item({key:'k1',title:'Estuche Caoba',price:188900})]}},
 'E vacío':{cart:{item_count:0,currency:{iso_code:'MXN'},requires_shipping:false,total_price:0,items:[]}},
};
fs.mkdirSync('out',{recursive:true});
for(const [name,s] of Object.entries(scen)){
  const ctx={...base,...s};
  for(const tpl of ['cart','cart-drawer']){
    const html=await mk(ctx).renderFile(tpl==='cart'?'cart':'cart-drawer',ctx);
    const slug=name.split(' ')[0]+'-'+tpl; fs.writeFileSync(`out/${slug}.html`,html);
    const txt=html.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ');
    const m=txt.match(/Subtotal.{0,160}/);
    console.log(`[${name}] ${tpl}: subtotal/total=`,m?m[0].slice(0,130):'(sin desglose)','| orphan:',/necesita un estuche/.test(txt),'| checkout bloqueado:',/cart-checkout"\s+disabled|class="cta cta-primary cta-block" disabled/.test(html),'| quitar placa:',/aria-label="Quitar Personalización de placa"|aria-label="Quitar Placa"/.test(html),'| $0:',/\$0 MXN/.test(txt),'| envío texto:',(txt.match(/Envío Express \$\d+ MXN/)||[''])[0]);
  }
}
