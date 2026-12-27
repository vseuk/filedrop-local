'use strict';
const $ = s => document.querySelector(s);
const $$ = s => document.querySelectorAll(s);
let queue = [], files = [], upload = null, tab = 'send', notesDirty = false;
let selected = new Set(), fileSignature = '', lastNotes = '';
const fmt = bytes => { const units=['B','KB','MB','GB','TB']; let i=0;
    while(bytes>=1024 && i<units.length-1){bytes/=1024;i++;}
    return bytes.toFixed(i?1:0)+' '+units[i]; };
function toast(sel,text,ok){ const el=$(sel); el.textContent=text; el.className='msg show '+(ok?'ok':'err'); }
function online(ok){ const el=$('.network-state'); el.classList.toggle('offline',!ok);
    el.lastChild.textContent=ok?' В этой сети':' Нет связи'; }
function showLock(){ $('#lock').classList.remove('hidden'); }
async function api(url, data){
    const r=await fetch(url, data===undefined?{cache:'no-store'}:{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
    online(true);
    if(r.status===401){showLock();throw Error('Введите PIN');}
    const d=await r.json(); if(!r.ok) throw Error(d.error||'Ошибка запроса');
    return d;
}
function report(sel,e){toast(sel,e.message||'Нет соединения',false);}
$$('.tab').forEach(t=>t.onclick=()=>{
    tab=t.dataset.tab; $$('.tab').forEach(x=>x.classList.toggle('active',x===t));
    ['send','receive','notes'].forEach(n=>$('#tab-'+n).classList.toggle('hidden',n!==tab));
    if(tab==='receive') loadFiles(); if(tab==='notes') loadNotes();
});
const dz=$('#dropZone'), fi=$('#fileInput');
dz.onclick=()=>{if(!upload) fi.click();};
dz.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();dz.click();}};
dz.ondragover=e=>{e.preventDefault(); if(!upload) dz.classList.add('over');};
dz.ondragleave=()=>dz.classList.remove('over');
dz.ondrop=e=>{e.preventDefault();dz.classList.remove('over');addFiles(e.dataTransfer.files);};
document.addEventListener('dragover',e=>e.preventDefault());
document.addEventListener('drop',e=>e.preventDefault());
fi.onchange=()=>{addFiles(fi.files);fi.value='';};
function addFiles(list){if(upload)return; for(const f of list) queue.push(f);renderQueue();}
function renderQueue(){
    const q=$('#queue');q.replaceChildren();
    const meta=$('#queueMeta');meta.classList.toggle('hidden',!queue.length);
    meta.textContent='Выбрано: '+queue.length+' · '+fmt(queue.reduce((n,f)=>n+f.size,0));
    queue.forEach((f,i)=>{
        const li=document.createElement('li');
        li.innerHTML='<span class="q-name"></span><span class="q-size"></span><button class="q-del" aria-label="Убрать файл">✕</button>';
        li.querySelector('.q-name').textContent=f.name;li.querySelector('.q-size').textContent=fmt(f.size);
        const b=li.querySelector('button');b.disabled=!!upload;b.onclick=()=>{queue.splice(i,1);renderQueue();};
        q.appendChild(li);
    });
    $('#sendBtn').disabled=!!upload||!queue.length;
    $('#cancelBtn').classList.toggle('hidden',!upload);
    dz.setAttribute('aria-disabled',String(!!upload));
}
$('#sendBtn').onclick=()=>{
    if(upload||!queue.length)return;
    const batch=queue.slice(),fd=new FormData();
    batch.forEach(f=>fd.append('file',f));
    const xhr=new XMLHttpRequest();upload=xhr;renderQueue();
    const start=performance.now(), progress=$('#uploadProgress');
    progress.classList.remove('hidden');$('#uploadBar').value=0;
    $('#uploadStats').textContent='Подготовка…';$('#msg').textContent='';
    xhr.upload.onprogress=e=>{
        if(e.lengthComputable){
            const speed=e.loaded/Math.max(.1,(performance.now()-start)/1000);
            const pct=Math.min(100,Math.round(e.loaded/e.total*100));
            $('#uploadBar').value=pct;
            $('#uploadStats').textContent=pct===100?'Проверяем сохранение…':
                pct+'% · '+fmt(speed)+'/с · '+Math.ceil((e.total-e.loaded)/Math.max(speed,1))+' с';
        }
    };
    function finish(text,ok){upload=null; progress.classList.add('hidden');renderQueue();toast('#msg',text,ok);}
    xhr.onload=()=>{
        let d={};try{d=JSON.parse(xhr.responseText);}catch(_){}
        if(xhr.status===200&&d.ok){queue=[];finish('Отправлено: '+d.files.length,true);}
        else {if(xhr.status===401)showLock();finish(d.error||'Не удалось отправить',false);}
    };
    xhr.onerror=()=>{online(false);finish('Связь прервана. Проверьте список файлов перед повтором.',false);};
    xhr.onabort=()=>finish('Отменено. Если отправка уже завершилась, проверьте список файлов.',false);
    xhr.open('POST','/upload');xhr.send(fd);
};
$('#cancelBtn').onclick=()=>{if(upload)upload.abort();};
document.addEventListener('paste',e=>{
    if(tab!=='send'||upload||!e.clipboardData)return;
    for(const item of e.clipboardData.items){const f=item.getAsFile();if(f&&f.type.startsWith('image/')) {
        addFiles([new File([f],'screenshot_'+Date.now()+'.'+(f.type.split('/')[1]||'png'),{type:f.type})]);
    }}
});
const IMG=/\.(png|jpe?g|gif|webp|bmp)$/i, TXT=/\.(txt|md|log|json|csv|xml|ini|yml|yaml|js|py|css|html?|svg)$/i;
async function loadFiles(quiet=false){
    try{
        const d=await api('/api/files'), sig=JSON.stringify(d.files);
        if(sig!==fileSignature){files=d.files;fileSignature=sig;
            selected=new Set([...selected].filter(n=>files.some(f=>f.name===n)));renderFiles();}
        $('#fileMsg').textContent='';
    }catch(e){if(!quiet)report('#fileMsg',e);}
}
function renderFiles(){
    const ul=$('#fileList');ul.replaceChildren();
    if(!files.length){ul.innerHTML='<li class="empty">Пока нет файлов</li>';updateBulk();return;}
    files.forEach(f=>{
        const li=document.createElement('li'),canPreview=IMG.test(f.name)||TXT.test(f.name);
        li.innerHTML='<input type="checkbox" class="f-check"><div class="f-meta"><span class="f-name"></span><span class="f-size"></span></div><div class="f-act">'+
            (canPreview?'<button class="pv">Просмотр</button>':'')+'<a class="dl" download>Скачать</a></div>';
        li.querySelector('.f-name').textContent=f.name;
        li.querySelector('.f-size').textContent=f.human;
        const c=li.querySelector('input');c.checked=selected.has(f.name);c.setAttribute('aria-label',f.name);
        c.onchange=()=>{if(c.checked)selected.add(f.name);else selected.delete(f.name);updateBulk();};
        li.querySelector('.dl').href='/dl?name='+encodeURIComponent(f.name);
        if(canPreview)li.querySelector('.pv').onclick=()=>preview(f);
        ul.appendChild(li);
    });updateBulk();
}
function updateBulk(){
    $('#bulkBar').classList.toggle('hidden',!selected.size);
    $('#selAll').checked=!!files.length&&selected.size===files.length;
    $('#selAll').indeterminate=selected.size>0&&selected.size<files.length;
    $('#zipBtn').textContent=selected.size===1?'Скачать файл':'Скачать ZIP ('+selected.size+')';
}
$('#selAll').onchange=e=>{selected=new Set(e.target.checked?files.map(f=>f.name):[]);renderFiles();};
$('#refreshBtn').onclick=()=>loadFiles();
$('#zipBtn').onclick=()=>{
    const names=[...selected];if(!names.length)return;
    if(names.length>1){
        const form=document.createElement('form');form.method='POST';form.action='/dl-zip';
        for(const name of names){const input=document.createElement('input');input.type='hidden';input.name='name';input.value=name;form.appendChild(input);}
        document.body.appendChild(form);form.submit();form.remove();return;
    }
    const link=document.createElement('a');
    link.href='/dl?name='+encodeURIComponent(names[0]);
    link.download='';document.body.appendChild(link);link.click();link.remove();
};
$('#delBtn').onclick=async()=>{
    if(!confirm('Убрать выбранные файлы из обмена? Несохранённые принятые файлы будут удалены.'))return;
    try{for(const name of selected)await api('/api/delete',{name});selected.clear();await loadFiles();}
    catch(e){await loadFiles(true);report('#fileMsg',e);}
};
async function preview(f){
    const body=$('#viewerBody');body.replaceChildren();
    const url='/preview?name='+encodeURIComponent(f.name);
    $('#viewer').classList.remove('hidden');
    if(IMG.test(f.name)){const img=document.createElement('img');img.alt=f.name;img.src=url;body.appendChild(img);}
    else {const pre=document.createElement('pre');pre.textContent='Загрузка…';body.appendChild(pre);
        try{const r=await fetch(url,{headers:{Range:'bytes=0-199999'}});if(!r.ok)throw Error('Нет доступа');
            pre.textContent=(await r.text())+(f.size>200000?'\n\n… Показано начало файла.':'');}
        catch(e){pre.textContent=e.message;}}
}
function closeViewer(){$('#viewer').classList.add('hidden');$('#viewerBody').replaceChildren();}
$('#viewerClose').onclick=closeViewer;
$('#viewer').onclick=e=>{if(e.target.id==='viewer')closeViewer();};
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeViewer();});
$('#notesArea').oninput=()=>{notesDirty=true;};
async function loadNotes(quiet=false){
    try{const d=await api('/api/notes');
        if(!notesDirty){if(lastNotes!==d.text||$('#notesArea').value!==d.text)$('#notesArea').value=d.text;lastNotes=d.text;}
        else if(lastNotes!==d.text)toast('#notesMsg','Заметка изменена на другом устройстве; ваш текст не затронут.',false);
    }catch(e){if(!quiet)report('#notesMsg',e);}
}
$('#notesSave').onclick=async()=>{try{const text=$('#notesArea').value;await api('/api/notes',{text});
    lastNotes=text;notesDirty=$('#notesArea').value!==text;toast('#notesMsg','Сохранено',true);}
    catch(e){report('#notesMsg',e);}};
$('#pinBtn').onclick=async()=>{
    try{const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin:$('#pinInput').value})});
        if(!r.ok){$('#pinError').textContent=r.status===429?'Слишком много попыток. Подождите.':'Неверный код';return;}
        $('#lock').classList.add('hidden');$('#pinError').textContent='';$('#pinInput').value='';
        if(tab==='receive')loadFiles();if(tab==='notes')loadNotes();
    }catch(e){$('#pinError').textContent='Нет соединения';}
};
$('#pinInput').onkeydown=e=>{if(e.key==='Enter')$('#pinBtn').click();};
async function heartbeat(){
    try{const d=await api('/api/auth-required');
        $('#lock').classList.toggle('hidden',!d.required||d.authorized);
        if((!d.required||d.authorized)&&!document.hidden){
            if(tab==='receive')await loadFiles(true);if(tab==='notes')await loadNotes(true);
        }
    }catch(_){online(false);}
    finally{setTimeout(heartbeat,3000);}
}
heartbeat();
