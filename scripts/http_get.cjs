/* 單次HTTPS GET。預設TLS驗證、無登入、無重新導向、無持久Cookie。 */
const https = require('node:https');
const fs = require('node:fs');
const input = JSON.parse(fs.readFileSync(0,'utf8'));
const url = new URL(input.url);
if(url.protocol!=='https:' || url.username || url.password || (url.port && url.port!=='443')) throw new Error('HTTPS required');
const limit=input.limit;
if(!Number.isInteger(limit) || limit<1 || limit>10*1024*1024) throw new Error('Invalid byte limit');
const request=https.get(url,{agent:false,rejectUnauthorized:true,headers:input.headers},response=>{
 const chunks=[];let size=0;
 response.on('data',chunk=>{size+=chunk.length;if(size>limit){response.destroy(new Error('response_too_large'));return;}chunks.push(chunk);});
 response.on('error',error=>fail(error,'response_error'));
 response.on('end',()=>{
  clearTimeout(hardTimer);
  if(size>limit) return;
  const headers={};
  for(const key of ['content-type','etag','last-modified','location','retry-after']) if(response.headers[key]) headers[key]=response.headers[key];
  process.stdout.write(JSON.stringify({status:response.statusCode,headers,body:Buffer.concat(chunks).toString('base64')}));
 });
});
request.setTimeout(20000,()=>request.destroy(new Error('request_timeout')));
request.on('error',error=>fail(error,'request_error'));
// setTimeout 只管 socket 閒置；慢速滴流的回應另外用總時間擋。
const hardTimer=setTimeout(()=>{const error=new Error('request_timeout');fail(error,'request_error');request.destroy(error);process.exit(1);},20000);
hardTimer.unref();
// 只寫出第一個錯誤；逾時固定寫 request_timeout，讓呼叫端分得出來。
let failed=false;
function fail(error,fallback){
 clearTimeout(hardTimer);
 process.exitCode=1;
 if(failed) return;
 failed=true;
 process.stderr.write(error.message==='request_timeout'?'request_timeout':error.code||fallback);
}
