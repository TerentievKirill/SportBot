import fs from 'node:fs/promises';
const file=process.env.SPORTBOT_SNAPSHOT_DIR + '/winline-line.json';
const sel='a.competitor-names[href*="/match/"]';
export async function get(b,u){
 const data=JSON.parse(await fs.readFile(file,'utf8'));
 if(await b.url()!==u)await b.goto(u);
 const ls=b.playwright.locator(sel);
 try{await ls.first().waitFor({state:'attached',timeout:8500});}catch{}
 let rows=new Map(),end=false;
 for(let i=0;i<10;i++){
  let x=await b.playwright.evaluate(()=>({blocked:/access denied|verify you are human|HTTP ERROR (403|429)/i.test(document.body.innerText.slice(0,1200)),rows:[...document.querySelectorAll('a.competitor-names[href*="/match/"]')].map(a=>{let e=a.closest('.event-item'),g=a.closest('.events-group-tournament,.sport-container__tournament'),raw=e?.innerText??'';return {url:a.href,names:a.innerText.split('\n'),time:raw.split('\n').find(t=>/^(?:(?:Сегодня|Завтра) |\d{1,2} [а-я]+ )\d{2}:\d{2}$/i.test(t)),league:g?.querySelector('[data-t="title-tournament"]')?.innerText,country:g?.querySelector('[data-t="title-category"]')?.innerText,raw,odds:[...(e?.querySelectorAll('.outcome-button__odds')??[])].map(x=>x.innerText)}}).filter(x=>x.time&&x.names.length===2)}));
  if(x.blocked)throw Error('Ограничение доступа');
  for(let r of x.rows)if(r.url.startsWith(u+'/'))rows.set(r.url,r);
  let n=await ls.count();if(!n||await b.url()!==u)break;
  try{await ls.last().press('PageDown',{timeout:3000});await ls.nth(n).waitFor({state:'attached',timeout:1600});}catch{end=true;break;}
 }
 let list=t=>b.playwright.locator('a[data-t="'+t+'"]').evaluateAll(es=>es.map(e=>[e.href,e.textContent.trim()]));
 if(rows.size||!data[u]?.rows.length)data[u]={at:new Date().toISOString(),rows:[...rows.values()],tournaments:await list('tournament'),countries:await list('category'),end,actual:await b.url()};
 await fs.writeFile(file,JSON.stringify(data));
 return [u,rows.size,end];
}
