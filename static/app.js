'use strict';
const $=id=>document.getElementById(id);
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
let view='overview',reviewGroup='confirmed',page=1,currentSettings=null,mediaTotal=0,refreshId=null,mediaRequest=0,currentMedia=[],noticeTimer=null;
const date=t=>t?new Date(t*1000).toLocaleString('pt-BR'):'—';
const kinds={image:'Foto',video:'Vídeo',unknown:'Não identificado',folder:'Pasta'};
const categories={photo:'Fotografia',screenshot:'Captura de tela',illustration:'Ilustração',animation:'Animação',image:'Imagem',video:'Vídeo',recording:'Gravação',clip:'Clipe',folder:'Pasta',document:'Documento (indício)',audio:'Áudio (indício)',archive:'Compactado (indício)',software:'Software (indício)',unknown:'Não identificado'};
for(const [value,label] of Object.entries(categories)){const option=el('option',label);option.value=value;$('category-filter').append(option);}
const targetLabel=s=>s.replace('|image',' · Imagens').replace('|video',' · Vídeos');
const states={triage:'Triagem',review:'Revisar',approved:'Aprovada',available:'Disponível',pending:'Pendente',unavailable:'Indisponível'};
async function api(path,body){
  const cfg=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
  const res=await fetch('/api/'+path,cfg);const data=await res.json();
  if(res.status===401 && path!=='login'){showLogin();throw Error('Sessão expirada');}
  if(!res.ok)throw Error(data.error||'Não foi possível completar a ação.');
  return data;
}
function notify(text,error=false){clearTimeout(noticeTimer);$('notice').textContent=text;$('notice').className='notice'+(error?' error':'');$('notice').hidden=false;noticeTimer=setTimeout(clearNotice,error?8000:3200);}
function clearNotice(){clearTimeout(noticeTimer);$('notice').hidden=true;}
async function action(fn){clearNotice();try{await fn();}catch(e){notify(e.message,true);}}
function showLogin(){if($('preview-dialog').open)closePreview();if($('viewer-dialog').open)closeViewer();mediaRequest++;if(refreshId)clearInterval(refreshId);refreshId=null;$('app').hidden=true;$('login').hidden=false;}
async function showApp(){$('login').hidden=true;$('app').hidden=false;await go('overview');if(refreshId)clearInterval(refreshId);refreshId=setInterval(()=>{if(view==='overview')refresh().catch(e=>notify(e.message,true));else if(view==='review'||view==='catalog'||view==='triage')refreshBadge().catch(e=>notify(e.message,true));},3000);}
$('login-form').onsubmit=async e=>{e.preventDefault();$('login-error').textContent='';try{await api('login',{password:$('password').value});$('password').value='';await showApp();}catch(err){$('login-error').textContent=err.message;}};
$('logout').onclick=()=>action(async()=>{if($('preview-dialog').open)closePreview();await closeViewer();await api('logout',{});showLogin();});
const labels={overview:['Visão geral','Descoberta e catálogo de mídias'],catalog:['Catálogo','Fotos e vídeos aprovados'],triage:['Triagem','Metadados da busca; sem consulta ao provedor. Autorize apenas itens que tem direito de catalogar.'],review:['Revisar','Confirmação automática ou inspeção individual'],unavailable:['Indisponíveis','Links que não estão disponíveis'],settings:['Configurações','Agendamento e parâmetros de busca']};
async function go(v){mediaRequest++;view=v;reviewGroup='confirmed';page=1;currentMedia=[];mediaTotal=0;clearNotice();for(const n of document.querySelectorAll('.nav'))n.classList.toggle('active',n.dataset.view===v);$('heading').textContent=labels[v][0];$('subheading').textContent=labels[v][1];$('overview').hidden=v!=='overview';$('settings').hidden=v!=='settings';$('media').hidden=!['catalog','review','triage','unavailable'].includes(v);$('add-open').hidden=v!=='catalog';$('review-groups').hidden=v!=='review';if(v==='review')updateReviewGroups();const note=$('media-authorization');note.hidden=!['triage','review'].includes(v);note.textContent=v==='triage'?'Autorizar verificação confirma que você tem autorização para consultar e catalogar o item.':v==='review'?'Aprovação direta exige verificação recente. Nos demais itens, confira a mídia original antes de confirmar manualmente. Aprovar também confirma a autorização para catalogar.':'';if(v==='overview')await refresh();else if(v==='settings')await loadSettings();else { $('media-grid').replaceChildren(el('div','Carregando mídias…','empty')); $('search').value='';$('type-filter').value='';$('category-filter').value='';$('confidence-filter').value='';await loadMedia();}}
for(const n of document.querySelectorAll('.nav'))n.onclick=()=>action(()=>go(n.dataset.view));
function rows(target,items,render,empty){target.replaceChildren();if(!items.length)target.append(el('p',empty,'muted'));else for(const i of items)target.append(render(i));}
function updateReviewGroups(groups){
  for(const [key,id,label] of [['confirmed','review-confirmed','Confirmados'],['inspection','review-inspection','Precisam de inspeção'],['','review-all','Todos']]){
    const button=$(id);button.className=reviewGroup===key?'primary':'ghost';button.setAttribute('aria-pressed',String(reviewGroup===key));
    if(groups)button.textContent=label+(key?' ('+(groups[key]||0)+')':'');
  }
}
for(const [id,key] of [['review-confirmed','confirmed'],['review-inspection','inspection'],['review-all','']]){
  $(id).onclick=()=>{reviewGroup=key;page=1;updateReviewGroups();action(loadMedia);};
}
async function refreshBadge(){const d=await api('status');if(view==='review')updateReviewGroups(d.review_groups);$('review-badge').textContent=d.counts.review||'';$('triage-badge').textContent=d.counts.triage||'';if(['review','triage'].includes(view)&&!mediaTotal&&(view==='review'&&reviewGroup?d.review_groups?.[reviewGroup]:d.counts[view])&&!$('search').value&&!$('type-filter').value&&!$('category-filter').value&&!$('confidence-filter').value)await loadMedia();}
async function refresh(){const d=await api('status');$('image-count').textContent=d.types.image||0;$('video-count').textContent=d.types.video||0;$('available-count').textContent=d.counts.available||0;$('blacklist-count').textContent=d.blacklist_count||0;$('awaiting-count').textContent=d.counts.awaiting||0;$('review-count').textContent=d.counts.review||0;$('triage-count').textContent=d.counts.triage||0;$('triage-badge').textContent=d.counts.triage||'';$('review-badge').textContent=d.counts.review||'';$('job-state').textContent=d.job.running?'Em execução':'Parada';$('job-detail').textContent=[d.job.domain,d.job.page?'Página '+d.job.page:'',d.job.message].filter(Boolean).join(' · ');$('start').disabled=d.job.running;$('pause').disabled=!d.job.running;$('reset').disabled=d.job.running;
const schedule=d.schedule||{};$('schedule-detail').textContent=schedule.enabled?'Automático a cada '+schedule.hours+'h · Próxima execução: '+date(schedule.next_at):'Agendamento desativado';
const v=d.validation||{};$('validation-state').textContent=v.running?'Em execução':'Parada';$('validation-detail').textContent=[v.provider,v.message,typeof v.checked==='number'?v.checked+' verificados':''].filter(Boolean).join(' · ');$('validation-start').disabled=!!v.running;$('validation-pause').disabled=!v.running;
const queue=d.validation_queue||{};$('validation-queue').textContent='Fila de candidatos: '+[(queue.ready||0)+' liberados',(queue.suspended||0)+' suspensos',(queue.retry||0)+' aguardando nova tentativa'].join(' · ');
const blocked=$('validation-blocks');blocked.replaceChildren();for(const b of d.validation_blocks||[]){const tr=el('tr');tr.append(el('td',b.provider),el('td',b.reason),el('td',date(b.until)));blocked.append(tr);}$('validation-block-panel').hidden=!blocked.children.length;
rows($('provider-list'),d.providers,r=>{let n=el('div',undefined,'row-item');n.append(el('span',r.provider),el('strong',r.n));return n;},'Nenhuma mídia aprovada.');
$('checkpoints').replaceChildren();for(const r of d.checkpoints){let n=el('tr');n.append(el('td',targetLabel(r.domain)),el('td',r.page),el('td',(r.deferred||r.resume_next&&!r.done)?'Próximo ciclo'+(r.last_error?' · '+r.last_error:''):r.done?'Concluído':r.retry_at>Date.now()/1000?'Adiada até '+date(r.retry_at)+' · '+r.last_error:r.failures?'Retentativa pendente':'Pendente'));$('checkpoints').append(n);}if(!d.checkpoints.length){let r=el('tr');let t=el('td','Nenhuma busca iniciada.','muted');t.colSpan=3;r.append(t);$('checkpoints').append(r);}
const quality=d.quality||{};const conf=d.confidence||{};
$('confidence-summary').textContent=[(conf.confirmed||0)+' confirmados recentemente',(conf.manual||0)+' conferidos manualmente',(conf.probable||0)+' não confirmados',(conf.unknown||0)+' não identificados'].join(' · ');
function fillQuality(id,items,keys){const tbody=$(id);tbody.replaceChildren();for(const item of items||[]){const tr=el('tr');for(const k of keys)tr.append(el('td',item[k]??'—'));tbody.append(tr);}if(!tbody.children.length){const tr=el('tr'),td=el('td','Aguardando dados da próxima consulta.','muted');td.colSpan=keys.length;tr.append(td);tbody.append(tr);}}
fillQuality('engine-quality',quality.engines,['engine','hits','relevant','pages','warnings']);
fillQuality('provider-quality',quality.providers,['provider','pages','raw','eligible','triage','duplicates','discarded','deferred']);
const history=$('search-history');history.replaceChildren();
const phases={collecting:'Coleta',processing:'Tratamento',complete:'Concluída'};
for(const r of d.searches||[]){const tr=el('tr');const s=r.stats||{};tr.append(el('td',date(r.created)),el('td',phases[r.phase]+(r.domains_deferred?' · '+r.domains_deferred+' adiadas':'')+(!d.job.running&&r.phase!=='complete'?' pendente':'')),el('td',r.domains_done+'/'+r.domains_total),el('td',r.pages),el('td',r.processed+'/'+r.pages),el('td',r.results),...['eligible','triage','blocked','unqualified','invalid','duplicates'].map(k=>el('td',s[k]??'—')));history.append(tr);}
if(!history.children.length){const tr=el('tr'),td=el('td','Nenhuma rodada registrada.','muted');td.colSpan=12;tr.append(td);history.append(tr);}
renderEvents($('events'),d.events);renderEvents($('validation-events'),d.validation_events||[]);}
function renderEvents(events,items){const scroll=events.scrollTop;
rows(events,items,r=>{
  const warnings=r.warnings||[];
  const n=el('div',undefined,'event-row'+(r.kind==='warning'?' warning':'')+(warnings.length?' has-warnings':''));
  const content=el('div',undefined,'event-content');
  const line=el('div',undefined,'event-message');
  if(r.kind==='warning'||warnings.length||/\b[1-9][0-9]* avisos?\b/.test(r.message)){
    const icon=el('span','!','event-warning-icon');icon.setAttribute('aria-label','Aviso');line.append(icon);
  }
  line.append(el('span',r.message));content.append(line);
  if(warnings.length){
    const list=el('div',undefined,'engine-warnings');
    for(const w of warnings){
      const badge=el('span',undefined,'engine-warning');
      badge.append(el('strong',w.engine),el('span',' · '+w.reason));
      if(w.until){
        const t=Date.parse(w.until);
        badge.append(el('span',' até '+(Number.isFinite(t)?date(t/1000):w.until)));
      }
      list.append(badge);
    }
    content.append(list);
  }
  n.append(el('time',date(r.ts)),content);return n;
},'Nenhuma atividade.');events.scrollTop=scroll;}
$('start').onclick=()=>action(async()=>{await api('start',{});await refresh();});$('pause').onclick=()=>action(async()=>{await api('pause',{});await refresh();});$('reset').onclick=()=>action(async()=>{if(confirm('Redefinir a posição e descartar as páginas da rodada pendente? O catálogo já tratado será preservado.')){await api('reset',{});await refresh();}});
$('validation-start').onclick=()=>action(async()=>{await api('validation/start',{});await refresh();});$('validation-pause').onclick=()=>action(async()=>{await api('validation/pause',{});await refresh();});
function btn(text,fn,cls=''){const b=el('button',text,cls);b.type='button';b.onclick=async()=>{if(b.disabled)return;b.disabled=true;try{await action(fn);}finally{b.disabled=false;}};return b;}
function approvalControls(r,onApproved,onError=null){
  const wrap=el('div',undefined,'approval-controls');
  if(r.state!=='review')return wrap;
  const send=async payload=>{
    try{await api('review',{id:r.id,approve:true,authorized:true,...payload});await onApproved();}
    catch(e){if(onError)onError(e.message);else throw e;}
  };
  if(r.approval_ready){
    wrap.append(btn('Aprovar',()=>send({}),'primary'));return wrap;
  }
  if(!r.url||!r.access_authorized||!r.checked||!['pending','available'].includes(r.verification_result)||r.kind==='folder'){
    wrap.append(el('p','Aguardando verificação ou autorização de inspeção.','muted'));return wrap;
  }
  const details=el('details',undefined,'manual-review');
  details.append(el('summary','Confirmação manual'));
  details.append(el('p','Confira o arquivo original, não apenas o título ou a miniatura.','muted'));
  const type=el('select');type.setAttribute('aria-label','Tipo de mídia conferida');
  for(const [value,label] of [['','Selecione o tipo conferido'],['image','Foto / imagem'],['video','Vídeo']]){
    const option=el('option',label);option.value=value;type.append(option);
  }
  const label=el('label',undefined,'check');const check=el('input');check.type='checkbox';
  label.append(check,el('span','Conferi a mídia original e tenho autorização para catalogar.'));
  const approve=btn('Confirmar e aprovar',()=>{if(check.checked&&type.value)return send({inspected:true,media_kind:type.value});},'primary');
  approve.disabled=true;
  const sync=()=>{approve.disabled=!check.checked||!type.value;};
  type.onchange=check.onchange=sync;
  details.append(type,label,approve);wrap.append(details);return wrap;
}
let viewerSession=null,viewerEpoch=0,viewerTimer=null,viewerImageUrl=null,viewerInputBusy=false;
const viewerStatus=text=>$('viewer-status').textContent=text;
async function closeViewer(){
  const old=viewerSession;viewerSession=null;viewerEpoch++;viewerInputBusy=false;clearTimeout(viewerTimer);
  if(viewerImageUrl){URL.revokeObjectURL(viewerImageUrl);viewerImageUrl=null;}
  $('viewer-frame').removeAttribute('src');$('viewer-frame').hidden=true;
  if($('viewer-dialog').open)$('viewer-dialog').close();
  if(old)try{await api('viewer/close',old);}catch(e){}
}
async function openViewer(r){
  if($('viewer-dialog').open)await closeViewer();
  const epoch=++viewerEpoch;
  $('viewer-direct').href=r.url;$('viewer-frame').hidden=true;
  const approval=$('viewer-approval');approval.hidden=r.state!=='review';
  approval.replaceChildren(approvalControls(r,async()=>{await closeViewer();await loadMedia();notify('Mídia aprovada.');},viewerStatus));
  viewerStatus('Iniciando navegador isolado…');$('viewer-dialog').showModal();
  try{
    const info=await api('viewer/start',{id:r.id});
    const identity={id:r.id,handle:info.handle};
    if(epoch!==viewerEpoch){await api('viewer/close',identity);return;}
    viewerSession=identity;viewerStatus('Carregando página…');
    pullViewerFrame(epoch);
  }catch(e){if(epoch===viewerEpoch)viewerStatus(e.message);}
}
async function pullViewerFrame(epoch){
  if(!viewerSession||epoch!==viewerEpoch)return;
  if(viewerInputBusy){viewerTimer=setTimeout(()=>pullViewerFrame(epoch),400);return;}
  const session=viewerSession;
  try{
    const res=await fetch('/api/viewer/frame?'+new URLSearchParams(session),{cache:'no-store'});
    if(!res.ok){const e=await res.json();throw Error(e.error||'Sessão indisponível.');}
    const blob=await res.blob();
    if(epoch!==viewerEpoch||!viewerSession)return;
    const next=URL.createObjectURL(blob);
    const decoded=new Image();decoded.src=next;
    try{await decoded.decode();}catch(e){URL.revokeObjectURL(next);throw Error('Não foi possível decodificar o quadro.');}
    if(epoch!==viewerEpoch||!viewerSession){URL.revokeObjectURL(next);return;}
    $('viewer-frame').src=next;$('viewer-frame').hidden=false;
    if(viewerImageUrl)URL.revokeObjectURL(viewerImageUrl);
    viewerImageUrl=next;viewerStatus('Página carregada no servidor.');
    viewerTimer=setTimeout(()=>pullViewerFrame(epoch),1000);
  }catch(e){if(epoch===viewerEpoch){viewerStatus(e.message);clearTimeout(viewerTimer);}}
}
async function viewerAction(fields){
  if(!viewerSession||viewerInputBusy)return;
  const epoch=viewerEpoch;viewerInputBusy=true;
  try{await api('viewer/action',{...viewerSession,...fields});}
  catch(e){if(epoch===viewerEpoch)viewerStatus(e.message);}
  finally{if(epoch===viewerEpoch)viewerInputBusy=false;}
}
$('viewer-close').onclick=()=>closeViewer();
$('viewer-dialog').oncancel=e=>{e.preventDefault();closeViewer();};
$('viewer-frame').onclick=e=>{
  const b=e.currentTarget.getBoundingClientRect();
  viewerAction({action:'click',x:Math.min(1,Math.max(0,(e.clientX-b.left)/b.width)),y:Math.min(1,Math.max(0,(e.clientY-b.top)/b.height))});
};
$('viewer-frame').addEventListener('wheel',e=>{e.preventDefault();viewerAction({action:'scroll',delta:Math.max(-1200,Math.min(1200,Math.round(e.deltaY)))});},{passive:false});
$('viewer-up').onclick=()=>viewerAction({action:'scroll',delta:-600});
$('viewer-down').onclick=()=>viewerAction({action:'scroll',delta:600});
$('viewer-dialog').addEventListener('keydown',e=>{
  const key=e.key===' '?'Space':e.key;
  if(['ArrowUp','ArrowDown','ArrowLeft','ArrowRight','PageUp','PageDown','Home','End'].includes(key)){e.preventDefault();viewerAction({action:'key',key});}
});
window.addEventListener('pagehide',()=>{if(viewerSession&&navigator.sendBeacon)navigator.sendBeacon('/api/viewer/close',new Blob([JSON.stringify(viewerSession)],{type:'application/json'}));});
let previewItem=null,previewEpoch=0;
function clearPreviewMedia(){
  const content=$('preview-content');
  const video=content.querySelector('video');
  if(video){video.onerror=null;video.onloadedmetadata=null;video.pause();video.removeAttribute('src');video.load();}
  content.replaceChildren();
}
function closePreview(){
  previewEpoch++;previewItem=null;clearPreviewMedia();
  if($('preview-dialog').open)$('preview-dialog').close();
}
$('preview-close').onclick=closePreview;
$('preview-dialog').oncancel=e=>{e.preventDefault();closePreview();};
function previewNeighbors(){
  const authorized=currentMedia.filter(r=>r.url&&r.state!=='unavailable');
  const i=authorized.findIndex(r=>previewItem&&r.id===previewItem.id);
  return [i>0?authorized[i-1]:null,i>=0?authorized[i+1]||null:null];
}
function streamUrl(r,mode){return '/api/stream?'+new URLSearchParams({id:String(r.id),mode});}
function renderPreview(r,mode='normal'){
  const epoch=++previewEpoch;
  clearPreviewMedia();
  const content=$('preview-content'),status=$('preview-status');
  const fail=message=>{
    if(epoch!==previewEpoch)return;
    clearPreviewMedia();content.append(el('div',message,'preview-empty'));
    status.textContent='Abra o link original ou a página pelo servidor, se disponível.';
  };
  const image=(src,caption)=>{
    if(epoch!==previewEpoch)return;
    const img=el('img');img.alt=r.title;img.referrerPolicy='no-referrer';
    img.onload=()=>{if(epoch===previewEpoch){img.classList.add('loaded');status.textContent=caption;}};
    img.onerror=()=>fail('Não foi possível carregar esta imagem.');
    content.append(img);status.textContent='Carregando imagem…';img.src=src;
  };
  if(r.kind==='video'&&r.server_source&&(mode==='server'||!r.preview_url)){
    const video=el('video');video.controls=true;video.preload='metadata';video.playsInline=true;
    video.onloadedmetadata=()=>{if(epoch===previewEpoch)status.textContent='Vídeo pelo servidor.';};
    video.onerror=()=>{if(epoch!==previewEpoch)return;clearPreviewMedia();if(r.preview_url){image(r.preview_url,'Reprodução indisponível; mostrando miniatura.');}else fail('O provedor não retornou um vídeo reproduzível.');};
    content.append(video);status.textContent='Carregando vídeo…';video.src=streamUrl(r,'source');
  }else if(mode==='server'&&(r.server_preview||r.server_source&&r.kind==='image')){
    image(streamUrl(r,r.server_preview?'preview':'source'),'Imagem pelo servidor.');
  }else if(r.preview_url){
    image(r.preview_url,r.kind==='video'?'Miniatura do vídeo.':'Imagem carregada.');
  }else if(r.kind==='image'&&r.server_source){
    image(streamUrl(r,'source'),'Imagem pelo servidor.');
  }else{
    fail('Nenhuma prévia direta disponível para este link.');
  }
}
function openPreview(r){
  if(!r.url)return;
  previewItem=r;
  $('preview-title').textContent=r.metadata_name||r.title;
  $('preview-direct').href=r.url;
  $('preview-page').hidden=!r.server_page;
  $('preview-page').onclick=()=>{closePreview();openViewer(r);};
  $('preview-stream').hidden=!(r.server_source||r.server_preview);
  $('preview-stream').textContent=r.kind==='video'&&r.server_source?'Reproduzir pelo servidor':'Carregar pelo servidor';
  $('preview-stream').onclick=()=>renderPreview(r,'server');
  const [prev,next]=previewNeighbors();
  $('preview-prev').disabled=!prev;$('preview-next').disabled=!next;
  $('preview-prev').onclick=()=>{if(prev)openPreview(prev);};
  $('preview-next').onclick=()=>{if(next)openPreview(next);};
  const approval=$('preview-approval');approval.hidden=r.state!=='review';
  approval.replaceChildren(approvalControls(r,async()=>{closePreview();await loadMedia();notify('Mídia aprovada.');if(next){const item=currentMedia.find(x=>x.id===next.id);if(item&&item.url)openPreview(item);}},message=>$('preview-status').textContent=message));
  if(!$('preview-dialog').open)$('preview-dialog').showModal();
  renderPreview(r);
}
function mediaPreview(r){
  const box=el('div',undefined,'media-symbol');
  const placeholder=el('div',undefined,'media-placeholder');
  placeholder.append(el('strong',kinds[r.kind]||'Arquivo'),el('span',r.url?'Sem miniatura':'Prévia não liberada'));
  box.append(placeholder);
  if(r.preview_url&&r.state!=='unavailable'){
    const img=el('img');img.alt='';img.loading='lazy';img.decoding='async';img.referrerPolicy='no-referrer';
    img.onload=()=>{placeholder.hidden=true;img.classList.add('loaded');};
    img.onerror=()=>{img.remove();placeholder.hidden=false;placeholder.lastChild.textContent='Miniatura indisponível';};
    box.append(img);img.src=r.preview_url;
  }
  if(r.url&&r.state!=='unavailable'){
    if(r.preview_url||r.server_source||r.server_preview)box.append(btn('Visualizar',()=>openPreview(r),'preview-button'));
    else if(r.server_page)box.append(btn('Página pelo servidor',()=>openViewer(r),'preview-button'));
  }
  return box;
}
async function copyLink(url,input,details){
  try{if(navigator.clipboard){await navigator.clipboard.writeText(url);notify('Link copiado.');return;}}catch(e){}
  if(details)details.open=true;
  input.focus();input.select();
  try{if(document.execCommand('copy')){notify('Link copiado.');return;}}catch(e){}
  notify('Link selecionado. Pressione Ctrl+C para copiar.');
}
function externalLink(label,href){const link=el('a',label);link.href=href;link.target='_blank';link.rel='noopener noreferrer';return link;}
function renderMediaCard(r){
  const card=el('article',undefined,'media-card');card.dataset.id=r.id;card.mediaSignature=JSON.stringify(r);
  card.append(mediaPreview(r));
  const body=el('div',undefined,'media-body');
  const title=el('h2',r.metadata_name||r.title);title.title=r.metadata_name||r.title;body.append(title);
  const info=el('div',undefined,'media-meta');
  const confidence=r.approval_ready?'Confirmada por metadados':r.manual_verified_at?'Conferida manualmente':r.verification_result==='available'?'Verificação vencida':['image','video'].includes(r.kind)?'Não confirmada':'Não identificada';
  info.append(el('span',r.provider),el('span',kinds[r.kind]||'Arquivo'),el('span',confidence,'media-confidence'+(r.approval_ready?' confirmed':r.manual_verified_at?' manual':'')));
  body.append(info);
  if(r.category&&r.category!=='unknown')body.append(el('div',[categories[r.category],r.file_format&&r.file_format.toUpperCase()].filter(Boolean).join(' · '),'muted'));
  const details=el('details',undefined,'media-details');
  details.append(el('summary','Detalhes e link'));
  if(r.detail)details.append(el('p',r.detail));
  if(r.checked)details.append(el('p','Última verificação automática: '+date(r.checked),'muted'));
  if(r.manual_verified_at)details.append(el('p','Inspeção manual: '+date(r.manual_verified_at),'muted'));
  if(r.metadata_name&&r.title&&r.metadata_name!==r.title)details.append(el('p',r.title));
  const fields=[r.metadata_source,r.metadata_mime,r.classification_source];
  if(r.metadata_size!==null&&r.metadata_size!==undefined)fields.push(new Intl.NumberFormat('pt-BR',{maximumFractionDigits:1}).format(r.metadata_size/1048576)+' MB');
  if(fields.some(Boolean))details.append(el('p',fields.filter(Boolean).join(' · '),'muted'));
  const links=el('div',undefined,'actions media-links');
  if(r.url){
    const address=el('input');address.value=r.url;address.readOnly=true;address.className='media-url';address.setAttribute('aria-label','Link original');address.onclick=()=>address.select();
    details.append(address);
    links.append(externalLink('Abrir original',r.url),btn('Copiar link',()=>copyLink(r.url,address,details)));
    if(r.server_page)links.append(btn('Página pelo servidor',()=>openViewer(r)));
  }else details.append(el('p','Link disponível após autorização individual.'));
  body.append(details);
  if(links.children.length)body.append(links);
  const a=el('div',undefined,'actions media-actions');
  async function change(path,payload,message){
    await api(path,payload);await loadMedia();notify(message);
  }
  if(r.state==='triage'){
    a.append(btn('Autorizar verificação',()=>change('triage/authorize',{id:r.id,authorized:true},'Enviado à verificação.'),'primary'),
      btn('Descartar',()=>change('review',{id:r.id,approve:false},'Item descartado.'),'ghost'));
  }else if(r.state==='review'){
    if(!r.url)a.append(btn('Autorizar visualização',async()=>{
      await api('review/access',{id:r.id,authorized:true});await loadMedia();
      const item=currentMedia.find(x=>x.id===r.id);
      if(item&&item.url){if(item.preview_url||item.server_source||item.server_preview)openPreview(item);else if(item.server_page)openViewer(item);else notify('Link liberado. Abra o original no cartão.');}
    }));
    a.append(approvalControls(r,async()=>{await loadMedia();notify('Mídia aprovada.');}));
    if(!r.approval_ready)a.append(btn('Autorizar e reverificar',()=>change('review/requeue',{id:r.id,authorized:true},'Encaminhado à verificação; aguarda o prazo do provedor.')));
    a.append(btn('Descartar',()=>change('review',{id:r.id,approve:false},'Item descartado.'),'ghost'));
  }else{
    if(r.state!=='unavailable')a.append(btn('Verificar',async()=>{const result=await api('validate',{id:r.id});await loadMedia();notify(result.detail);}));
    const remove=btn('Remover',()=>{
      const confirmRow=el('div',undefined,'actions inline-confirm');confirmRow.append(el('span','Remover do catálogo?'),btn('Remover',()=>change('review',{id:r.id,approve:false},'Mídia removida.'),'danger'),btn('Cancelar',()=>{confirmRow.replaceWith(remove);},'ghost'));
      remove.replaceWith(confirmRow);
    },'ghost');
    a.append(remove);
  }
  body.append(a);card.append(body);return card;
}
async function loadMedia({jump=false}={}){
  const request=++mediaRequest,requestedView=view,requestedPage=page;
  const q=new URLSearchParams({view:requestedView,page:String(requestedPage),q:$('search').value,kind:$('type-filter').value,category:$('category-filter').value,confidence:$('confidence-filter').value});
  if(requestedView==='review')q.set('review_group',reviewGroup);
  const d=await api('media?'+q);
  if(request!==mediaRequest||requestedView!==view)return;
  const last=Math.max(1,Math.ceil(d.total/30));
  if(requestedPage>last){page=last;return loadMedia({jump});}
  mediaTotal=d.total;currentMedia=d.items;
  $('media-info').textContent=d.total+' resultado(s)';$('page-count').textContent='Página '+page+' de '+last;
  $('previous').disabled=page===1;$('next').disabled=page>=last;
  const grid=$('media-grid');
  const existing=new Map([...grid.querySelectorAll('.media-card')].map(card=>[card.dataset.id,card]));
  const anchor=!jump?[...existing.values()].find(card=>card.getBoundingClientRect().bottom>0&&card.getBoundingClientRect().top<innerHeight):null;
  const anchorTop=anchor?anchor.getBoundingClientRect().top:0;
  const nodes=d.items.map(r=>{
    const old=existing.get(String(r.id));return old&&old.mediaSignature===JSON.stringify(r)?old:renderMediaCard(r);
  });
  if(!nodes.length){
    grid.replaceChildren(el('div',view==='review'?(reviewGroup==='confirmed'?'Nenhum item confirmado recentemente. Veja os itens que precisam de inspeção.':'Nenhum item neste grupo de revisão.'):'Nenhuma mídia nesta visualização.','empty'));
  }else{
    const keep=new Set(nodes);
    for(const child of [...grid.children])if(!keep.has(child))child.remove();
    nodes.forEach((node,index)=>{if(grid.children[index]!==node)grid.insertBefore(node,grid.children[index]||null);});
  }
  if(jump)$('media').scrollIntoView({block:'start'});
  else if(anchor&&anchor.isConnected)window.scrollBy(0,anchor.getBoundingClientRect().top-anchorTop);
}
$('media-refresh').onclick=()=>action(loadMedia);
let searchTimer;$('search').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{page=1;action(loadMedia);},250);};$('type-filter').onchange=$('category-filter').onchange=$('confidence-filter').onchange=()=>{page=1;action(loadMedia);};$('previous').onclick=()=>{if(page>1){page--;action(()=>loadMedia({jump:true}));}};$('next').onclick=()=>{if(page*30<mediaTotal){page++;action(()=>loadMedia({jump:true}));}};
$('add-open').onclick=()=>$('add-dialog').showModal();$('add-close').onclick=()=>$('add-dialog').close();$('add-form').onsubmit=e=>{e.preventDefault();action(async()=>{await api('add',{title:$('add-title').value,url:$('add-url').value,thumbnail_url:$('add-thumbnail').value,kind:$('add-kind').value,authorized:$('authorized').checked});$('add-form').reset();$('add-dialog').close();await loadMedia();notify('Link adicionado à fila de verificação.');});};
const fields=[['auto_hours','Ciclo automático (horas)',1,168],['profile_pages','Páginas por perfil complementar',1,15],['interval_min','Intervalo mínimo (s)',15,3600],['interval_max','Intervalo máximo (s)',15,3600],['timeout','Timeout da API (s)',5,35],['pages','Máximo de páginas por consulta (0 = todas)',0,25],['batch_pages','Páginas consecutivas por consulta',1,25],['empty_pages','Páginas vazias ou repetidas consecutivas',1,5],['guard_port','Porta local do Guard',1024,65535]];
const validation=[['validation_timeout','Timeout de metadados (s)',5,30],['recheck_days','Prazo mínimo para reverificação (dias)',1,365],['retry_hours','Prazo mínimo após falha (horas)',1,168],['validation_block_hours','Suspensão por bloqueio (horas)',1,168],['validation_rate_hours','Suspensão por limite de requisições (horas)',1,168]];
function numeric(parent,defs,cfg){parent.replaceChildren();for(const [key,label,min,max] of defs){let l=el('label',label);let i=el('input');i.type='number';i.min=min;i.max=max;i.required=true;i.id='cfg-'+key;i.value=cfg[key];l.append(i);parent.append(l);}}
function control(parent,key,label,choices,cfg){let l=el('label',label),i=el(choices?'select':'input');i.id='cfg-'+key;if(choices){for(const [v,t] of choices){let o=el('option',t);o.value=v;i.append(o);}}i.value=cfg[key];l.append(i);parent.append(l);}
async function loadSettings(){const d=await api('settings');currentSettings=d.settings;const c=d.settings;$('auto-search').checked=c.auto_search;$('profile-image').checked=c.search_profiles.includes('image');$('profile-video').checked=c.search_profiles.includes('video');numeric($('settings-fields'),fields,c);control($('settings-fields'),'language','Idioma',[['all','Todos'],['pt-BR','Português (Brasil)'],['en-US','Inglês'],['es','Espanhol']],c);control($('settings-fields'),'time_range','Janela temporal',[['','Sem limite'],['day','24 horas'],['week','7 dias'],['month','30 dias'],['year','1 ano']],c);control($('settings-fields'),'terms','Termos complementares (opcional)',null,c);numeric($('validation-fields'),validation,c);const root=$('domain-fields');root.replaceChildren();for(const [provider,domains] of Object.entries(d.providers)){let div=el('div',undefined,'domain-group');div.append(el('strong',provider));for(const domain of domains.filter(x=>!x.startsWith('www.'))){let l=el('label',undefined,'check');let i=el('input');i.type='checkbox';i.value=domain;i.checked=c.domains.includes(domain);l.append(i,el('span',domain));div.append(l);const t=el('textarea');t.rows=Math.max(2,(c.search_prefixes[domain]||[]).length);t.dataset.domain=domain;t.value=(c.search_prefixes[domain]||[]).join('\n');t.setAttribute('aria-label','Consultas de '+domain);div.append(el('span','Prefixos (um por linha)','prefix-label'),t);}root.append(div);}}
$('settings-form').onsubmit=e=>{e.preventDefault();action(async()=>{const c={auto_search:$('auto-search').checked,search_profiles:['image','video'].filter(p=>$('profile-'+p).checked)};for(const [key] of fields.concat(validation))c[key]=Number($('cfg-'+key).value);for(const key of ['language','time_range','terms'])c[key]=$('cfg-'+key).value;c.domains=[...$('domain-fields').querySelectorAll('input:checked')].map(i=>i.value);c.search_prefixes={};for(const t of $('domain-fields').querySelectorAll('textarea[data-domain]'))c.search_prefixes[t.dataset.domain]=t.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);await api('settings',c);notify('Configurações salvas. Intervalos novos valem na próxima consulta; demais opções na próxima rodada.');await loadSettings();});};
api('status').then(showApp).catch(()=>showLogin());
