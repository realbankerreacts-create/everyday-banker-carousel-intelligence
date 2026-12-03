const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'index.html'));
const cache=new Map();const pending=new Map();
function json(res,code,obj){res.writeHead(code,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});res.end(JSON.stringify(obj));}
async function thread(id){
 if(cache.has(id)&&Date.now()-cache.get(id).time<120000)return cache.get(id).data;
 if(pending.has(id))return pending.get(id);
 const task=(async()=>{const r=await fetch('https://api.fxtwitter.com/2/thread/'+id,{signal:AbortSignal.timeout(20000),headers:{Accept:'application/json'},redirect:'error'});if(!r.ok)throw Error('Thread provider returned '+r.status+'. Check that the thread is public and try again.');
 const j=await r.json();const a=j.status?.author||j.author;if(!a||!Array.isArray(j.thread)||!j.thread.length)throw Error('No thread posts returned.');
 if(a.screen_name.toLowerCase()!=='_everydaybanker')throw Error('This studio is configured for @_EverydayBanker threads only.');
 const seen=new Set();const posts=j.thread.filter(t=>t.author?.id===a.id&&!seen.has(t.id)&&seen.add(t.id)).map(t=>({id:t.id,text:typeof t.text==='string'?t.text:'',photos:(t.media?.photos||t.media?.all||[]).filter(m=>m.type==='photo'&&typeof m.url==='string').map(m=>m.url),unsupported:(t.media?.all||[]).some(m=>m.type!=='photo')}));
 if(!posts.length)throw Error('No matching author posts returned.');
 const data={name:a.name,handle:'@'+a.screen_name,avatar:a.avatar_url,verified:!!a.verification?.verified,posts};
 if(cache.size>=50)cache.delete(cache.keys().next().value);cache.set(id,{time:Date.now(),data});return data;})();
 pending.set(id,task);try{return await task;}finally{pending.delete(id);}
}
http.createServer(async(req,res)=>{try{const u=new URL(req.url,'http://localhost');if(req.method!=='GET')return json(res,405,{error:'Method not allowed'});
 if(u.pathname==='/health')return json(res,200,{ok:true,version:2});
 if(u.pathname==='/api/thread'){const id=u.searchParams.get('id')||'';if(!/^\d{10,25}$/.test(id))return json(res,400,{error:'Invalid X post ID.'});return json(res,200,await thread(id));}
 if(u.pathname==='/api/image'){const target=new URL(u.searchParams.get('url')||'');if(target.protocol!=='https:'||target.hostname!=='pbs.twimg.com'||target.port||target.username||target.password||!/^\/(profile_images|media)\//.test(target.pathname))return json(res,400,{error:'Only original X profile and post photos are supported.'});
 const r=await fetch(target,{signal:AbortSignal.timeout(20000),redirect:'error'});const type=r.headers.get('content-type')||'';if(!r.ok||!/^image\/(jpeg|png|webp|gif)(;|$)/i.test(type))throw Error('Original X image unavailable.');
 const max=12*1024*1024;let size=0;const chunks=[];for await(const chunk of r.body){size+=chunk.length;if(size>max)throw Error('Image exceeds 12 MB.');chunks.push(Buffer.from(chunk));}
 res.writeHead(200,{'Content-Type':type,'Cache-Control':'public, max-age=3600','X-Content-Type-Options':'nosniff'});return res.end(Buffer.concat(chunks));}
 if(u.pathname==='/'){res.writeHead(200,{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'});return res.end(html);}return json(res,404,{error:'Not found'});
 }catch(e){if(!res.headersSent)json(res,502,{error:e.message||'Request failed. Try again.'});else res.end();}}).listen(Number(process.env.PORT)||10000,'0.0.0.0');