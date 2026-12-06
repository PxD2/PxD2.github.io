/* PXD2 Safes sales assistant — instant answers, instant price, order straight to PXD2 */
(function(){
const PHONE="+19284576404",PH="(928) 457-6404",MAIL="chad@pxd2.com";
const fm=n=>n?"$"+n.toLocaleString():"call for price";
const css=`#pxa-btn{position:fixed;right:18px;bottom:78px;z-index:9999;background:#E07B24;color:#fff;border:0;border-radius:30px;padding:14px 20px;font:700 15px system-ui;box-shadow:0 6px 20px #0006;cursor:pointer}
#pxa{position:fixed;right:18px;bottom:78px;z-index:10000;width:min(380px,calc(100vw - 24px));height:min(600px,calc(100vh - 110px));background:#111;color:#eee;border:1px solid #333;border-radius:14px;display:none;flex-direction:column;font:15px/1.45 system-ui;box-shadow:0 10px 40px #000a}
#pxa.on{display:flex}#pxa header{padding:12px 14px;background:#E07B24;border-radius:14px 14px 0 0;display:flex;justify-content:space-between;align-items:center;font-weight:700}
#pxa header button{background:none;border:0;color:#fff;font-size:22px;cursor:pointer}
#pxa-log{flex:1;overflow:auto;padding:12px}.pxm{margin:0 0 10px;padding:9px 12px;border-radius:12px;max-width:88%}
.pxm.b{background:#222}.pxm.u{background:#E07B24;margin-left:auto}.pxm a{color:#ffc98f}
.pxq{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px}.pxq button{background:#1d1d1d;color:#fff;border:1px solid #555;border-radius:20px;padding:6px 12px;cursor:pointer;font:600 13px system-ui}
.pxq button:hover{border-color:#E07B24}#pxa form{display:flex;border-top:1px solid #333}
#pxa input{flex:1;background:#111;color:#fff;border:0;padding:12px;font:15px system-ui}#pxa form button{background:#E07B24;color:#fff;border:0;padding:0 16px;font-weight:700;cursor:pointer}
.pxo{background:#1a1a1a;border:1px solid #444;border-radius:10px;padding:10px;font-size:14px;white-space:pre-line}`;
document.head.insertAdjacentHTML("beforeend","<style>"+css+"</style>");
document.body.insertAdjacentHTML("beforeend",`<button id="pxa-btn">Instant quote · ask us</button>
<div id="pxa" role="dialog" aria-label="PXD2 Safes sales assistant"><header><span>PXD2 Safes — Ironman direct</span><button aria-label="Close">×</button></header><div id="pxa-log"></div>
<form><input placeholder="Ask anything — price, size, install…" aria-label="Your question"><button>Send</button></form></div>`);
const box=document.getElementById("pxa"),log=document.getElementById("pxa-log"),inp=box.querySelector("input");
let order={},step=null;
function say(t,who){const d=document.createElement("div");d.className="pxm "+(who||"b");d.innerHTML=t;log.appendChild(d);log.scrollTop=1e6}
function ask(opts){const d=document.createElement("div");d.className="pxq";opts.forEach(([l,f])=>{const b=document.createElement("button");b.type="button";b.textContent=l;b.onclick=()=>{d.remove();say(l,"u");f()};d.appendChild(b)});log.appendChild(d);log.scrollTop=1e6}
const vault=s=>V.find(x=>x.s==s),safe=s=>S.find(x=>x.s==s);
function home(){ask([["Vault door",vaultFlow],["Gun safe",safeFlow],["Price list",prices],["Talk to a person",human]])}
function start(){log.innerHTML="";order={};step=null;
 say("Hi! We sell only the finest vaults and safes, and those are <b>IRONMAN</b> — built in North Idaho, sold direct by PXD2. I can price your door or safe right now. What are you protecting?");home()}
function prices(){say("<b>Vault doors</b><br>"+V.map(x=>`${x.s} (${x.d.split(" · ")[0]}): ${fm(x.po)} out-swing · ${fm(x.pi)} in-swing`).join("<br>")+"<br><br><b>Gun safes</b><br>"+S.map(x=>`Model ${x.s} — ${x.t}: ${fm(x.p)}`).join("<br>")+"<br><br>Factory prices. Freight to your ZIP and tax are quoted with your order.");ask([["Vault door",vaultFlow],["Gun safe",safeFlow],["Order now",()=>collect()]])}
function human(){say(`Call or text Chad at PXD2: <a href="tel:${PHONE}">${PH}</a><br>Email: <a href="mailto:${MAIL}">${MAIL}</a>`);home()}
function vaultFlow(){say("Which opening are you working with?");ask([["Closet / basement (needs 33\"×75\" rough opening)",()=>pickV("7230")],["Walk-in room (needs 39\"×83\")",()=>pickV("8036")],["Not sure",()=>{say("No problem — use the vault planner on this page, or tell me the opening width and height and I'll pick for you. Rule of thumb: the 7230 fits a closet or basement gun room; the 8036 is full-height walk-in.");ask([["7230",()=>pickV("7230")],["8036",()=>pickV("8036")]])}]])}
function pickV(s){const v=vault(s);order={item:"Vault door "+s};say("Out-swing or in-swing?");ask([["Out-swing — "+fm(v.po),()=>{order.swing="Out-swing";order.price=v.po;wallQ()}],["In-swing — "+fm(v.pi),()=>{order.swing="In-swing";order.price=v.pi;wallQ()}]])}
function wallQ(){say("What wall is it going in? A vault door needs 8\"+ of poured concrete or reinforced block.");ask([["Poured concrete",()=>{order.wall="Poured concrete — clamshell frame";offer()}],["Reinforced block",()=>{order.wall="Reinforced block — clamshell frame";offer()}],["New build",()=>{order.wall="New build — pour-in frame";offer()}],["Wood frame",()=>{order.wall="Wood frame — needs block/concrete surround first";say("A wood-frame wall needs a concrete or block surround built first so the frame has something to anchor into. We can still lock in your door now.");offer()}]])}
function safeFlow(){say("How many long guns do you need to store?");ask([["Handguns, jewelry & papers",()=>pickS("1500")],["Starter (a few long guns)",()=>pickS("3000")],["Up to 24",()=>pickS("4000")],["Up to 44",()=>{say("Two good ways to hold 44:");ask([["Model 4200 — 60\" tall, wide ("+fm(safe("4200").p)+")",()=>pickS("4200")],["Model 5000T — 72\" tall ("+fm(safe("5000T").p)+")",()=>pickS("5000T")]])}],["Up to 60",()=>pickS("5800")],["More than 60",()=>{say("Past 60 guns, a vault room is the better buy — a whole room behind an Ironman door.");vaultFlow()}]])}
function pickS(s){const x=safe(s);order={item:"Model "+s,price:x.p};say(`<b>Model ${s}</b> — ${x.t}. ${x.d[0]}" W × ${x.d[1]}" D × ${x.d[2]}" H. Welded steel, fire rock lining, 2-hour fire rating, heat-expanding door seal.<br><b>${fm(x.p)}</b> + freight to your ZIP.`);offer()}
function offer(){say(`<b>${order.item}${order.swing?" "+order.swing:""}</b> — factory price <b>${fm(order.price)}</b>. Built to order; freight and tax quoted to your ZIP.`);ask([["Order this now",()=>collect()],["See other options",home],["I have a question",()=>{say("Type it below.");inp.focus()}]])}
const Q=[["name","Your name?"],["phone","Best phone number?"],["zip","Delivery ZIP code?"]];
function collect(i=0){if(!order.item){say("Which one? Pick a vault door or gun safe first.");home();return}step=i;say(Q[i][1]);inp.focus()}
function done(){step=null;const r="IM-"+new Date().toISOString().slice(2,10).replace(/-/g,"")+"-"+Math.random().toString(36).slice(2,6).toUpperCase();
 const txt=`PXD2 Safes order request ${r}\nItem: ${order.item}${order.swing?" ("+order.swing+")":""}\n${order.wall?"Wall: "+order.wall+"\n":""}Factory price: ${fm(order.price)}\nName: ${order.name}\nPhone: ${order.phone}\nDelivery ZIP: ${order.zip}`;
 say(`<div class="pxo">${txt.replace(/</g,"&lt;")}</div>`);
 say(`Last step — send it to PXD2. Chad replies with your freight-to-door total and lead time.<br><br><a href="sms:${PHONE}?&body=${encodeURIComponent(txt)}"><b>📱 Text it</b></a> &nbsp; <a href="mailto:${MAIL}?subject=${encodeURIComponent("Order request "+r+" — "+order.item)}&body=${encodeURIComponent(txt)}"><b>✉️ Email it</b></a> &nbsp; <a href="tel:${PHONE}"><b>📞 Call</b></a>`);
 ask([["Start over",start]])}
const A=[[/^\s*(hello|hi|hey|howdy|good (morning|afternoon|evening)|yo|sup)( there| guys| y'?all)?[\s!.,?]*$/,()=>{say("Hello and thanks for contacting PXD2 Safes! How can I help assist you today?");home()}],
 [/price|cost|how much|\$/,prices],
 [/wall|concrete|block|wood|drywall|stud/,()=>say("A vault door needs at least 8\" of poured concrete or reinforced cinder block. The frame anchors in with concrete bolts — the door is only as strong as the wall. Wood-frame rooms need a block or concrete surround first.")],
 [/install|contractor|put in/,()=>say("Most owners use a concrete or general contractor with Ironman's installation guide. A clamshell frame goes into a cut opening; a pour-in frame is set before the concrete is poured.")],
 [/how long|lead|when|ship time|wait/,()=>say(`Every door and safe is built to order — plan on several weeks. Call or text <a href="tel:${PHONE}">${PH}</a> for today's lead time.`)],
 [/deliver|freight|ship|crate|stairs|basement/,()=>say("Freight on a pallet in a plain crate, quoted to your ZIP. Tell us about stairs or tight spots and ask about inside placement when you order.")],
 [/locked in|inside|trapped|stuck/,()=>say("You can't get locked in — every Ironman vault door has an internal safety latch, so it always opens from the inside.")],
 [/combo|combination|lost|forgot/,()=>say("We don't keep your combination — by design. If it's lost, a safe technician opens and replaces the lock.")],
 [/fire/,()=>say("Ironman gun safes have fire rock lining, a 2-hour fire rating and a heat-expanding door seal.")],
 [/lock|keypad|dial|s&g|electronic/,()=>say("Choose an S&G dial lock or an electronic keypad — note it on your order.")],
 [/color|colour|black|white|silver|copper/,()=>say("Black, white, silver or copper — or ask about a custom finish.")],
 [/steel|thick|bolt|gauge|spec/,()=>say("Vault doors: ¼\" steel, eight 1\" bolts, S&G lock and an inside safety latch.")],
 [/size|which|fit|opening|dimension/,()=>{say("Vault doors: 7230 needs a 33\"×75\" rough opening; 8036 needs 39\"×83\". Want me to pick?");home()}],
 [/vault|door|room/,vaultFlow],[/safe|gun|rifle|pistol/,safeFlow],
 [/order|buy|purchase|reserve/,()=>order.item?collect():(say("Happy to — which one?"),home())],
 [/human|person|call|talk|chad|phone/,human]];
box.querySelector("form").onsubmit=e=>{e.preventDefault();const t=inp.value.trim();if(!t)return;inp.value="";say(t.replace(/</g,"&lt;"),"u");
 if(step!==null){order[Q[step][0]]=t;step+1<Q.length?collect(step+1):done();return}
 const hit=A.find(([re])=>re.test(t.toLowerCase()));
 if(hit)hit[1]();else{say(`Good question — Chad will answer that one directly. Text or call <a href="tel:${PHONE}">${PH}</a>, or email <a href="mailto:${MAIL}?subject=${encodeURIComponent("Question about Ironman")}&body=${encodeURIComponent(t)}">${MAIL}</a>.`);home()}};
document.getElementById("pxa-btn").onclick=()=>{box.classList.add("on");if(!log.children.length)start();inp.focus()};
box.querySelector("header button").onclick=()=>box.classList.remove("on");
})();
