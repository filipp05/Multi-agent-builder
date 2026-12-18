const $=id=>document.getElementById(id);let project=null,plan=null,epoch=0,timer=null,busy=false;
const labels={designing:'Дизайнер готовит варианты',choosing:'Выберите концепцию',planning:'Технолог рассчитывает работы',procurement:'Снабженец и сметчик',audit:'Планировщик и независимый контролёр',completed:'План прошёл проверки',constraints_unresolved:'План рассчитан: есть ограничения',failed:'Расчёт не завершён',interrupted:'Расчёт прерван'};
const active=s=>['designing','planning','procurement','audit'].includes(s);
async function api(path,body){let r=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});let d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:JSON.stringify(d.detail));return d}
function el(tag,text,parent){let x=document.createElement(tag);x.textContent=text;if(parent)parent.append(x);return x}
const units={set:'компл.',m2:'м²',l:'л'};
const verdicts={satisfied:'в пределах бюджета',exceeded:'превышен',violated:'превышен',unknown:'не определён',passed:'пройден',failed:'найдены ошибки',incomplete:'есть непроверенные условия'};
function date(x){return new Intl.DateTimeFormat('ru-RU',{dateStyle:'short',timeStyle:'short',timeZone:project?.artifact?.payload?.calendar?.timezone||'Europe/Moscow'}).format(new Date(x))}
function money(x){return x==null?'Неизвестно':new Intl.NumberFormat('ru-RU',{style:'currency',currency:'RUB'}).format(x/100)}

function canResumeResolution() {
    return project?.status === 'confirmed' && !!project.plan_resolution &&
        (!plan || plan.stale || ['failed', 'interrupted'].includes(plan.status));
}

function calendarDay(value) {
    return value.split('-').reverse().join('.');
}

function renderTradeoffs(report, brief, grid) {
    if (!report || report.state === 'not_needed') return;
    const box = panel('Варианты пересмотра плана', grid, 'wide tradeoffs');
    const notes = {
        missing_data: 'Для расчёта вариантов нужна подтверждённая сумма и дата завершения.',
        blocked_by_design: 'Выбранная концепция не покрывает обязательное пожелание. Сначала пересмотрите концепцию.',
        no_options: 'В проверенных корзинах изменение только бюджета или срока не устранило ограничения.',
        search_limited: 'Достигнут предел проверки корзин или вариантов. Показаны подтверждённые расчётом варианты, если они найдены.',
    };
    if (notes[report.state]) el('p', notes[report.state], box);
    if (!report.options.length) return;
    el('p', 'Каждый вариант рассчитан по учебному каталогу. Выбор откроет черновик требований для подтверждения.', box);
    const cards = el('div', '', box);
    cards.className = 'tradeoff-grid';
    for (const option of report.options) {
        const card = el('article', '', cards);
        card.className = 'tradeoff';
        const {budget_minor: budget, deadline} = option.patch;
        const title = budget && deadline ? 'Повысить бюджет и перенести срок' :
            budget ? 'Повысить бюджет' : 'Перенести срок';
        el('h3', title, card);
        if (budget) row('Лимит бюджета', money(brief.budget_minor) + ' → ' + money(budget), card);
        if (deadline) row('Дедлайн', calendarDay(brief.deadline) + ' → ' + calendarDay(deadline), card);
        row('Расчётная смета', money(option.total_minor), card);
        row('Окончание работ', date(option.finish_at), card);
        if (option.audit_status === 'incomplete') el('p', 'Смета и срок посчитаны. Окончательный план пока не подтверждён аудитом.', card);
        if (option.findings.length) {
            const details = el('details', '', card);
            el('summary', option.audit_status === 'incomplete' ? 'Что ещё требует проверки' : 'Замечания проверки', details);
            const list = el('ul', '', details);
            for (const finding of option.findings) el('li', finding.message, list);
        }
        const button = el('button', 'Рассмотреть: ' + title.toLowerCase(), card);
        button.type = 'button';
        button.dataset.tradeoff = option.id;
        button.onclick = () => safe(() => chooseTradeoff(option.id));
    }
}

async function chooseTradeoff(optionId) {
    const id = project.project_id;
    await api('/api/projects/' + id + '/plan/resolve', {
        action_id: crypto.randomUUID(), expected_version: project.state_version,
        run_id: plan.run_id, option_id: optionId,
    });
    location.assign('/?project=' + encodeURIComponent(id));
}

const stages={brief:'Требования',design_options:'Концепции',design_selection:'Ваш выбор',work_plan:'Работы',procurement:'Покупки',estimate:'Смета',schedule:'График',audit:'Проверка'};
function controls(){const running=active(plan?.status);$('design').disabled=busy||!project||project.status!=='confirmed'||!!project.plan_limit||running;$('new-concepts').hidden=!canResumeResolution();$('new-concepts').disabled=busy||running;$('cancel').hidden=!running;$('cancel').disabled=busy;$('projects').disabled=busy||!$('projects').options.length;$('activity').hidden=!(busy||running);for(const b of document.querySelectorAll('#concepts button, [data-tradeoff]'))b.disabled=busy||plan?.stale||running}
async function safe(fn){if(busy)return;busy=true;controls();$('error').textContent='';try{await fn()}catch(e){$('error').textContent=e.message||'Нет связи с сервером. Попробуйте ещё раз.'}finally{busy=false;controls();schedulePoll()}}
function schedulePoll(){clearTimeout(timer);if(active(plan?.status))timer=setTimeout(()=>safe(refresh),1500)}
async function refresh(){const e=epoch,id=project?.project_id;if(!id)return;const [p,s]=await Promise.all([api('/api/projects/'+id),api('/api/projects/'+id+'/plan')]);if(e!==epoch)return;project=p;plan=s;render()}
function panel(title,parent,cls=''){const section=el('section','',parent);section.className='result-card '+cls;el('h2',title,section);return section}
function row(label,value,parent){const r=el('div','',parent);r.className='result-row';el('span',label,r);el('b',value,r)}
function render(){window.renderExecution(project,plan);const id=project?.project_id;const back=id?'/?project='+encodeURIComponent(id):'/';$('back').href=back;$('edit-brief').href=back;$('brief').textContent=project?project.inputs[project.active_input_start||0]?.text||project.inputs[0].text:'Сначала опишите комнату и подтвердите требования.';$('concepts').replaceChildren();$('stages').replaceChildren();$('result').replaceChildren();$('result').hidden=true;$('technical').hidden=!plan;$('status').textContent=plan?labels[plan.status]||plan.status:project?.status==='confirmed'?'Комната готова к переменам':'Начните с требований';$('guidance').textContent=plan?'':'Подтвердите параметры комнаты на странице требований, затем вернитесь сюда.';$('design').textContent=canResumeResolution()?'Пересчитать выбранный вариант':plan?'Получить новые концепции':'Получить две концепции';$('step-plan').classList.toggle('current',!!plan?.selected_concept_id);$('step-concept').classList.toggle('current',!plan?.selected_concept_id);
if(project?.plan_limit){
    $('status').textContent='Площадь превышает предел расчёта';
    $('guidance').textContent=project.plan_limit;
    controls();
    return;
}
if(!plan){if(project?.status==='confirmed')$('guidance').textContent=canResumeResolution()?'Пересчитайте подтверждённый вариант.':'Нажмите «Получить две концепции». Сравните варианты и выберите подходящий.';controls();return}
const guidance={designing:'Собираем два варианта по вашим пожеланиям. Можно оставить страницу открытой или вернуться позже.',choosing:'Сравните палитры и способ укладки. Выбранная концепция определит состав работ и расход материалов.',planning:'Рассчитываем объёмы и порядок работ по выбранной концепции.',procurement:'Подбираем материалы из учебного каталога и считаем стоимость.',audit:'Составляем график и проверяем бюджет, сроки и совместимость документов.',completed:'План готов к обсуждению. Ниже — работы, стоимость, график и результат проверки.',constraints_unresolved:'Расчёт сохранён, но есть нерешённые условия. Прочитайте замечания проверки перед использованием плана.',failed:'Не удалось закончить расчёт. Уже полученные документы сохранены. Можно повторить выбор или запросить новые концепции.',interrupted:'Расчёт остановлен. Выберите концепцию снова или начните новый расчёт.'};$('guidance').textContent=guidance[plan.status]||'';
if (!plan.stale && plan.audit_conclusion && ['completed', 'constraints_unresolved'].includes(plan.status)) {
    $('status').textContent = plan.audit_conclusion.title;
    $('guidance').textContent = '';
}
if(plan.stale){$('status').textContent='Требования изменились';$('guidance').textContent=canResumeResolution()?'Новые требования подтверждены. Пересчитайте выбранную корзину и проверьте аудит.':'Ниже показан предыдущий расчёт. Подтвердите обновлённые требования и получите новые концепции.'}if(plan.error)$('error').textContent=plan.error;
const docs=plan.bundle.artifacts,by=Object.fromEntries(docs.map(d=>[d.kind,d]));for(const [kind,title]of Object.entries(stages)){const item=el('li',(by[kind]?'✓ ':'')+title,$('stages'));if(by[kind])item.className='done'}
for(const [index,c]of (by.design_options?.payload.concepts||[]).entries()){const selected=plan.selected_concept_id===c.id,card=el('article','',$('concepts'));card.className='card'+(selected?' selected':'');el('p',selected?'Выбранная концепция':'Вариант 0'+(index+1),card).className='concept-number';el('h2',c.name,card);el('p',c.description,card);const preview=plan.concept_previews?.find(p=>p.concept_id===c.id);if(preview?.choices){row('Смета и окончание',money(preview.total_minor)+' · '+date(preview.finish_at),card);el('p',preview.status==='feasible'?'Бюджет и срок сходятся. Окончательный аудит после выбора.':'Нужно пересмотреть бюджет или срок.',card)}else if(preview)el('p','Подтверждённый предварительный расчёт недоступен.',card);const palette=el('div','',card);palette.className='palette';el('p','Палитра концепции',palette);const chips=el('div','',palette);chips.className='color-chips';for(const color of c.colors){if(/^#[0-9a-f]{6}$/i.test(color)){const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 40 40');svg.setAttribute('role','img');svg.setAttribute('aria-label',color);const circle=document.createElementNS('http://www.w3.org/2000/svg','circle');circle.setAttribute('cx','20');circle.setAttribute('cy','20');circle.setAttribute('r','19');circle.setAttribute('fill',color);svg.append(circle);chips.append(svg)}else el('span',color,chips)}el('p',c.id==='accent'?'Диагональная укладка · запас пола 15% · 12 часов':'Прямая укладка · запас пола 10% · 8 часов',card).className='concept-meta';const button=el('button',selected?'Пересчитать этот вариант':'Выбрать и рассчитать',card);if(selected)button.className='secondary';button.onclick=()=>safe(()=>start(c.id));if(preview?.choices&&!selected){const exact=el('button','Использовать рассчитанную корзину',card);exact.className='secondary';exact.onclick=()=>safe(()=>start(c.id,false,true))}}
if(by.work_plan){$('result').hidden=false;el('h2','Ваш план ремонта',$('result')).className='result-heading';const grid=el('div','',$('result'));grid.className='result-grid';
if(plan.basket_attempts?.length){const history=panel('Проверка корзины',grid,'wide');if(plan.revision_note)el('p',plan.revision_note,history);const details=el('details','',history);el('summary','Варианты расчёта: '+plan.basket_attempts.length,details);for(const attempt of plan.basket_attempts){row('Вариант '+attempt.number,money(attempt.total_minor)+' · '+date(attempt.finish_at),details);el('p',attempt.reason,details);el('p',labels[attempt.status]||attempt.status,details)}}
if (by.audit && plan.audit_conclusion) {
    const audit = by.audit.payload, result = plan.audit_conclusion;
    const good = ['passed', 'advisory', 'checks_only'].includes(result.status);
    const tone = good ? ' verified' : result.status === 'blocked' ? ' has-errors' : ' needs-attention';
    const box = panel(result.title, grid, 'wide audit-card' + tone);
    for (const detail of result.details) el('p', detail, box);
    const remaining = audit.findings.filter(f => !result.details.includes(f.message));
    if (remaining.length) {
        const details = el('details', '', box);
        details.open = !good;
        el('summary', 'Замечания аудитора', details);
        const list = el('ul', '', details);
        for (const finding of remaining) el('li', finding.message, list);
    }
}
if(plan.feedback?.length){
    const box=panel('История исправлений',grid,'wide');
    for (const review of plan.feedback) {
        el('h3','Корзина '+review.basket,box);
        el('p',review.message,box);
        for (const {role,codes,messages,before,after} of review.attempts) {
            row(role,codes.join(', '),box);
            for (const message of messages || []) el('p',message,box);
            if (after) el('p',money(before.total_minor)+' → '+money(after.total_minor)+' · '+
                date(before.finish_at)+' → '+date(after.finish_at)+' · ошибок после проверки '+after.blocking.length,box);
        }
    }
}
if(!plan.stale && plan.status==='constraints_unresolved')renderTradeoffs(plan.tradeoffs,by.brief.payload,grid);
const work=panel('Состав работ',grid);for(const t of by.work_plan.payload.tasks)row(t.title,t.quantity.value+' '+(units[t.quantity.unit]||t.quantity.unit)+' · '+t.labor_hours+' ч',work);if(by.work_plan.assumptions.length){const details=el('details','',work);el('summary','Условия расчёта',details);for(const a of by.work_plan.assumptions)el('p',a,details)}
if(by.estimate){const box=panel('Стоимость ремонта',grid);el('p',money(by.estimate.payload.total_minor),box).className='amount';el('p','Бюджет: '+money(by.brief.payload.budget_minor)+' · '+(verdicts[by.estimate.payload.budget_status]||by.estimate.payload.budget_status),box);for(const l of plan.purchases?.lines||[]){const purchase=plan.purchases.purchases.find(p=>p.id===l.reference_id);const label=purchase?({preparation:'Комплект подготовки',paint:'Краска',laminate:'Ламинат'}[purchase.category]||purchase.category)+' · '+purchase.pack_count+' уп. по '+purchase.pack_quantity.value+' '+(units[purchase.pack_quantity.unit]||purchase.pack_quantity.unit):l.label;row(label,money(l.amount_minor),box)}row('Резерв '+by.estimate.payload.reserve_percent+'%',money(by.estimate.payload.reserve_minor),box);el('p','Цены из демонстрационного каталога.',box)}
if(by.schedule){const box=panel('График работ',grid,'wide');el('p','Плановое завершение: '+date(by.schedule.payload.finish_at),box);for(const item of by.schedule.payload.items){const r=el('div','',box);r.className='schedule-item';el('h3',by.work_plan.payload.tasks.find(t=>t.id===item.task_id)?.title||item.task_id,r);el('p',date(item.start_at)+' → '+date(item.finish_at),r)}}}
$('documents').textContent=JSON.stringify({run_id:plan.run_id,revision:plan.revision,model_log:plan.model_log,bundle:plan.bundle},null,2);controls()}
async function start(concept=null, resume=!concept&&canResumeResolution(), usePreview=false){const e=epoch,p=project;await api('/api/projects/'+p.project_id+'/plan',{action_id:crypto.randomUUID(),expected_version:p.state_version,concept_id:concept,expected_run:concept?plan.run_id:null,resume_resolution:resume,use_preview:usePreview});if(e===epoch){await refresh();$('status').scrollIntoView({behavior:'smooth',block:'center'})}}
$('design').onclick=()=>safe(()=>start());$('new-concepts').onclick=()=>safe(()=>start(null,false));$('cancel').onclick=()=>safe(async()=>{await api('/api/projects/'+project.project_id+'/plan/cancel',{});await refresh()});
function remember(id){if(id)localStorage.setItem('filipp-project',id);const url=new URL(location.href);if(id)url.searchParams.set('project',id);history.replaceState(null,'',url)}
$('projects').onchange=()=>safe(async()=>{epoch++;clearTimeout(timer);const id=$('projects').value;project=id?await api('/api/projects/'+id):null;remember(id);plan=null;render();await refresh()});
$('download').onclick=()=>{if(!plan)return;const a=document.createElement('a'),url=URL.createObjectURL(new Blob([JSON.stringify(plan.bundle,null,2)],{type:'application/json'}));a.href=url;a.download='renovation-'+plan.run_id+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)};
safe(async()=>{const projects=await api('/api/projects');for(const p of projects){const o=el('option',(p.inputs[p.active_input_start||0]?.text||p.inputs[0].text||'Комната').slice(0,70)+' · '+p.status_label,$('projects'));o.value=p.project_id}const requested=new URLSearchParams(location.search).get('project'),preferred=requested||localStorage.getItem('filipp-project');project=projects.find(p=>p.project_id===preferred)||(!requested?projects[0]:null)||null;if(project){$('projects').value=project.project_id;remember(project.project_id)}else{const o=el('option',requested?'Проект не найден':'Пока нет проектов',$('projects'));o.value='';$('projects').value='';if(requested)$('error').textContent='Этот проект не найден. Выберите другой или вернитесь к требованиям.'}render();await refresh()});
