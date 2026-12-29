const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const root=path.join(__dirname,'..'),html=fs.readFileSync(path.join(root,'index.html'),'utf8');
const script=[...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].map(m=>m[1]).sort((a,b)=>b.length-a.length)[0];
const stop=script.indexOf("document.getElementById('dockClose').onclick=closeDock;")
assert(stop>0);
const el={};
const ctx=vm.createContext({document:{querySelector:()=>el},console,window:{},localStorage:{getItem:()=>null}});
vm.runInContext(script.slice(0,stop),ctx);
const sources=fs.readdirSync(path.join(root,'briefings')).filter(x=>x.endsWith('.md'));
for(const file of sources){
 ctx.testSource=fs.readFileSync(path.join(root,'briefings',file),'utf8');
 const result=vm.runInContext(`(()=>{const chapters=chapterSections(testSource),lang=languageSection(testSource);return {n:chapters.map(x=>x.n),last:chapters[5]?.body,lang}})()`,ctx);
 assert.deepStrictEqual(Array.from(result.n),[1,2,3,4,5,6],file);
 assert(!/^#{2,3}\s+(?:Kiswahili|Muhtasari|Kurze Zusammenfassung auf einfachem Kiswahili)/im.test(result.last),file);
 assert(result.lang && typeof result.lang.body==='string' && result.lang.body.length>50,file);
 if(/Vokabelhilfe/i.test(ctx.testSource))assert(result.lang.vocab.includes('Vokabelhilfe'),file);
 assert(!/^#{2,4}\s+Vokabelhilfe/im.test(result.lang.sentences),file);
 console.log(file, result.lang.sentences.length,result.lang.vocab.length)
}
assert.equal(sources.length,11);
console.log('All 11 chapter/language parsers passed; archive metadata and knowledge route tested separately.');
