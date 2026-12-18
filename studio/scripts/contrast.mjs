import {preview} from "vite";
import {chromium} from "playwright";
const server=await preview({preview:{port:4283,strictPort:true,host:"127.0.0.1"}});
const browser=await chromium.launch({executablePath:process.env.CHROME_PATH,args:["--no-proxy-server"]});
try{
const page=await browser.newPage();
for(const route of ["home","forecast","analytics"]){
 await page.goto("http://127.0.0.1:4283/#"+route);
 await page.waitForTimeout(600);
 const samples=await page.locator(".recharts-cartesian-axis-tick-label tspan").evaluateAll(nodes=>nodes.map(el=>[getComputedStyle(el).fill,getComputedStyle(el.closest("section")).backgroundColor]));
 if(!samples.length)throw Error("Missing tick labels");
 const luma=s=>s.match(/[0-9]+/g).slice(0,3).reduce((sum,x,i)=>{
 const c=Number(x)/255;
 return sum+[.2126,.7152,.0722][i]*(c<=.04045?c/12.92:((c+.055)/1.055)**2.4);
 },0);
 const min=Math.min(...samples.map(([a,b])=>(luma(a)+.05)/(luma(b)+.05)));
 console.log(route,samples.length,"axis labels, minimum ratio against section background",min.toFixed(2),samples[0]);
 if(min<4.5)throw Error("Low contrast")
}
}finally{await browser.close();await server.close()}

