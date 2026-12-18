let current=null, busy=false, timer=null, generation=0, editing=false;
const $=id=>document.getElementById(id);
const active=s=>['queued','running'].includes(s);
async function api(path,body){const r=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});let data;try{data=await r.json()}catch{throw Error('Сервер недоступен. Попробуйте ещё раз чуть позже.')}if(!r.ok){const message=typeof data.detail==='string'?data.detail:Array.isArray(data.detail)?data.detail.map(x=>x.msg).join('; '):'Не удалось выполнить действие';const error=Error(message);error.status=r.status;throw error}return data}
function locking(value){for(const b of document.querySelectorAll('#brief-form button,#project button,#projects button'))b.disabled=value;$('activity').hidden=!value}
async function safe(fn){if(busy)return;busy=true;locking(true);$('error').textContent='';try{await fn()}catch(e){$('error').textContent=e.message||'Нет связи с сервером. Повторите действие.'}finally{busy=false;locking(false)}}
function focusPanel(){const panel=$('project');panel.scrollIntoView({behavior:'smooth',block:'start'});panel.focus({preventScroll:true})}
function remember(id){if(id)localStorage.setItem('filipp-project',id);else localStorage.removeItem('filipp-project');const url=new URL(location.href);if(id)url.searchParams.set('project',id);else url.searchParams.delete('project');history.replaceState(null,'',url)}
function markActive(){for(const b of $('projects').querySelectorAll('button'))b.setAttribute('aria-current',String(b.dataset.project===current?.project_id))}
function input(){const form=new FormData($('brief-form')),fields={};for(const [k,v]of form){if(k==='text'||k==='work_day')continue;if(['hard_preferences','soft_preferences','excluded_work'].includes(k)){fields[k]=v.split('\n').map(x=>x.trim()).filter(Boolean);continue}if(!v)continue;if(k==='budget_rub'){const s=v.replace(',','.');if(!/^\d+(\.\d{1,2})?$/.test(s))throw Error('Введите бюджет в рублях, максимум два знака после запятой');const [whole,fraction='']=s.split('.');const n=BigInt(whole)*100n+BigInt(fraction.padEnd(2,'0'));if(n>BigInt(Number.MAX_SAFE_INTEGER))throw Error('Бюджет слишком велик');fields.budget_minor=Number(n)}else fields[k]=v}const days=form.getAll('work_day').map(Number);if(days.length)fields['calendar.work_weekdays']=days;return {text:form.get('text'),fields};}

function schedulePoll(){clearTimeout(timer);if(!current||!active(current.status)||editing)return;const g=generation,id=current.project_id;timer=setTimeout(async()=>{try{const next=await api('/api/projects/'+id);if(g===generation&&current?.project_id===id&&next.state_version>=current.state_version){$('error').textContent='';render(next);if(!active(next.status))await projects()}}catch(e){if(g===generation){$('error').textContent='Связь с сервером прервалась. Пробуем обновить статус…';schedulePoll()}}},1000)}
function renderRevision(changes) {
    $('revision-changes').hidden = !changes.length;
    $('revision-list').replaceChildren();
    for (const change of changes) {
        const row = document.createElement('div');
        row.className = 'row';
        const label = document.createElement('span');
        label.textContent = change.label;
        const values = document.createElement('span');
        values.textContent = change.before_display + ' → ' + change.after_display;
        if (change.impact) {
            const impact = document.createElement('small');
            impact.textContent = change.impact;
            values.append(document.createElement('br'), impact);
        }
        if (change.source) {
            const source = document.createElement('details');
            const title = document.createElement('summary');
            title.textContent = 'Источник изменения';
            const text = document.createElement('p');
            text.textContent = change.source;
            source.append(title, text);
            values.append(source);
        }
        row.append(label, values);
        $('revision-list').append(row);
    }
}
function render(s){generation++;current=s;editing=false;remember(s.project_id);$('editor').hidden=true;$('save-edit').hidden=true;$('project').hidden=false;$('status').textContent=s.status_label;$('project-description').textContent=s.inputs[s.active_input_start||0]?.text||s.inputs[0]?.text||'Ваша комната';$('problem').textContent=[s.error?.message,...(s.warnings||[])].filter(Boolean).join(' ');$('completion').textContent=s.next_action;$('scope').textContent=s.scope_notice;$('next-step').hidden=s.status!=='confirmed'||!!s.plan_limit;$('open-plan').href='/plan?project='+encodeURIComponent(s.project_id);
$('open-plan-label').textContent = s.plan_resolution ? 'К пересчёту выбранного варианта' : 'К концепциям и плану';
renderRevision(s.revision_changes || []);
$('review').replaceChildren();for(const row of s.review){const el=document.createElement('div');el.className='row';const a=document.createElement('span'),b=document.createElement('span');a.textContent=row.label;b.textContent=row.display_value;if(row.proposed)b.className='proposal';el.append(a,b);$('review').append(el)}
$('answers').replaceChildren();if(s.status==='waiting_input'){for(const q of s.draft.questions){const label=document.createElement('label');label.textContent=q.message;const el=document.createElement('input');el.name=q.id;label.append(el);$('answers').append(label)}const b=document.createElement('button');b.textContent='Ответить на вопросы';$('answers').append(b)}
$('confirm').hidden=s.status!=='ready_to_confirm';$('cancel').hidden=!active(s.status);$('retry').hidden=!['failed','cancelled','interrupted'].includes(s.status);$('edit').hidden=false;markActive();locking(busy);schedulePoll()}
async function command(kind,extra={}){const g=++generation,id=current.project_id;const next=await api('/api/projects/'+id+'/'+kind,{action_id:crypto.randomUUID(),expected_version:current.state_version,...extra});if(g===generation&&current?.project_id===id){render(next);focusPanel()}await projects()}
async function projects(){const items=await api('/api/projects');$('projects').replaceChildren();if(!items.length){const p=document.createElement('p');p.className='empty';p.textContent='Здесь появится ваша первая комната. Начните с пожеланий справа.';$('projects').append(p)}for(const p of items){const b=document.createElement('button');b.type='button';b.dataset.project=p.project_id;const name=document.createElement('span'),state=document.createElement('span');name.className='project-name';state.className='project-state';name.textContent=(p.inputs[p.active_input_start||0]?.text||p.inputs[0]?.text||'Комната').slice(0,80);state.textContent=p.status_label+' →';b.append(name,state);b.onclick=()=>safe(async()=>{const g=++generation;const next=await api('/api/projects/'+p.project_id);if(g===generation){render(next);focusPanel()}});$('projects').append(b)}markActive();locking(busy)}
async function submitBrief(){if(!$('brief-form').reportValidity())return;if(editing)return command('edit',{input:input()});const g=++generation;const next=await api('/api/projects',{action_id:crypto.randomUUID(),input:input()});if(g===generation){render(next);focusPanel()}await projects()}
$('brief-form').onsubmit=e=>{e.preventDefault();safe(submitBrief)};
$('save-edit').onclick=()=>safe(submitBrief);
$('answers').onsubmit=e=>{e.preventDefault();safe(()=>{const answers=[...new FormData(e.target)].filter(([,text])=>text.trim()).map(([question_id,text])=>({question_id,text}));if(!answers.length)throw Error('Введите хотя бы один ответ');return command('answers',{answers})})};
for(const k of ['confirm','cancel','retry'])$(k).onclick=()=>safe(()=>command(k));
$('edit').onclick=()=>{generation++;clearTimeout(timer);editing=true;const form=$('brief-form'),latest=current.inputs[current.active_input_start||0];form.reset();form.elements.text.value=latest.text;for(const [k,v]of Object.entries(current.draft.values)){const key=k==='budget_minor'?'budget_rub':k;const el=form.elements.namedItem(key);if(el)el.value=v==null?'':k==='budget_minor'?String(v/100):(Array.isArray(v)?v.join('\n'):v)}for(const el of document.querySelectorAll('[name=work_day]'))el.checked=(current.draft.values['calendar.work_weekdays']||[]).includes(Number(el.value));$('editor-title').textContent='Изменить требования';$('editor').hidden=false;$('project').hidden=true;$('save-edit').hidden=false;$('submit-brief').hidden=true;$('cancel-edit').hidden=false;$('editor').scrollIntoView({behavior:'smooth',block:'start'});form.elements.text.focus({preventScroll:true})};
$('cancel-edit').onclick=()=>{render(current);focusPanel()};
$('new-project').onclick=()=>{generation++;editing=false;clearTimeout(timer);current=null;remember(null);$('brief-form').reset();$('save-edit').hidden=true;$('submit-brief').hidden=false;$('cancel-edit').hidden=true;$('project').hidden=true;$('editor').hidden=false;$('editor-title').textContent='Расскажите о ремонте';$('error').textContent='';markActive();$('editor').scrollIntoView({behavior:'smooth',block:'start'});$('brief-form').elements.text.focus({preventScroll:true})};
safe(async()=>{const g=generation;await projects();if(g!==generation)return;const id=new URLSearchParams(location.search).get('project')||localStorage.getItem('filipp-project');if(id){try{const s=await api('/api/projects/'+encodeURIComponent(id));if(g===generation)render(s)}catch(e){if(e.status===404){remember(null);$('error').textContent='Этот проект больше не доступен. Выберите другой или создайте новый.'}else throw e}}});
