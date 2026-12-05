import React, {useEffect, useMemo, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {RagPanel} from './rag';
import {hasOlderSourceReviews} from './rag-state';
import {guardedJson, logoutLocal, acquireWriter, releaseWriter, epochCurrent} from './auth-client';
import {latestReads, serialPoll, waitForReads, affectsLibrary, mutationGuard} from './polling';
import {ClassificationEditor, ObsidianPanel, DouyinPanel} from './management';
import {FavoritesPanel} from './favorites-panel';
import {CatalogManager} from './catalog-manager';
import {LibraryView} from './library-view';
import {MediaTypeBadge} from './media-type-badge';
import {TaskList} from './task-list';
import {BudgetPanel} from './budget-panel';
import {ProcessingSettings} from './processing-settings';
import {UrlImport} from './url-import';
import {isUnclassifiedSource, UNCLASSIFIED_TOPIC} from './management-helpers';
import {DocumentView, VideoNoteView} from './document-view';
import {connectionText, validReview, errorText, textValue, uploadError, statusText, formatDate, htmlBodyPreview, webUrlProvider} from './helpers';
import {draftKey, emptyReviewDraft, updateReviewDraft, saveReviewDraft, reviewDraftSaved, canSubmitReview} from './review-drafts';
import ui from './ui-config.json';
import './style.css';
import './reading-ui.css';
import './management-ui.css';

const fields = {summary:'摘要', notes:'笔记', body:'正文', transcript:'语音转录', visual:'画面证据'};
const isVideo = kind => ['video','mp4'].includes(kind);
const inputDraft = () => emptyReviewDraft(ui.default_reviewer);
const emptyLibraryFilters = {q:'',kind:'',review:'',tags:[]};
const detailPath = (id, versionId) => '/sources/'+id+(versionId?'?version_id='+encodeURIComponent(versionId):'');

function FramePreview({frames, initialPosition, sourceId, onClose}) {
  const dialog=useRef(null);
  const [position,setPosition]=useState(initialPosition);
  const [failed,setFailed]=useState(false);
  useEffect(()=>{dialog.current.showModal();},[]);
  const frame=frames[position];
  const url=frame.url||('/api/sources/'+sourceId+'/frames/'+(frame.index??position));
  return <dialog ref={dialog} className="frame-preview" aria-labelledby="frame-preview-title"
    onCancel={event=>{event.preventDefault();onClose();}}>
    <header className="frame-preview-header">
      <h2 id="frame-preview-title">关键帧 {position+1} / {frames.length} · {frame.seconds??0} 秒</h2>
      <button type="button" onClick={onClose}>关闭</button>
    </header>
    {failed?<p role="alert">图片加载失败，请稍后重试。</p>:<img key={url} src={url} alt={'关键帧 '+(position+1)} onError={()=>setFailed(true)}/>}
    <div className="actions">
      <button type="button" disabled={position===0} onClick={()=>{setFailed(false);setPosition(position-1);}}>上一张</button>
      <button type="button" disabled={position===frames.length-1} onClick={()=>{setFailed(false);setPosition(position+1);}}>下一张</button>
      {failed&&<button type="button" onClick={()=>setFailed(false)}>重新加载</button>}
    </div>
  </dialog>;
}

function FrameList({frames,sourceId,originalUrl,videoRef,active}) {
  const [preview,setPreview]=useState(null);
  const opener=useRef(null);
  useEffect(()=>{if(!active)setPreview(null);},[active]);
  function closePreview(){
    setPreview(null);
    requestAnimationFrame(()=>{if(opener.current?.isConnected)opener.current.focus({preventScroll:true});});
  }
  return <>
    <div className="frame-list" role="region" aria-label="关键帧列表" tabIndex={0}>{frames.map((frame,index)=>{
      const seconds=frame.seconds??0;
      const url=frame.url||('/api/sources/'+sourceId+'/frames/'+(frame.index??index));
      return <div className="frame-item" key={frame.index??index}>
        <button type="button" aria-label={'查看关键帧 '+(index+1)+'，'+seconds+' 秒'}
          onClick={event=>{opener.current=event.currentTarget;setPreview(index);}}>
          <img width={ui.frame_preview_width} loading="lazy" alt={'关键帧 '+(index+1)} src={url}/><span>{seconds} 秒</span>
        </button>
        {originalUrl&&<button type="button" className="text-button" aria-label={'跳到视频 '+seconds+' 秒'}
          onClick={()=>{if(videoRef.current)videoRef.current.currentTime=seconds;}}>跳到视频此处</button>}
      </div>;
    })}</div>
    {active&&preview!==null&&frames[preview]&&<FramePreview frames={frames} initialPosition={preview}
      sourceId={sourceId} onClose={closePreview}/>}
  </>;
}

function App() {
  const [session, setSession] = useState(null), [connection, setConnection] = useState('connecting');
  const [loginRequired,setLoginRequired]=useState(false), [password,setPassword]=useState(''), [authEnabled,setAuthEnabled]=useState(false);
  const [settingsOrigin, setSettingsOrigin] = useState('import'), [settingsFocus, setSettingsFocus] = useState(null);
  const [page, setPage] = useState('library'), [sources, setSources] = useState([]), [tasks, setTasks] = useState([]), [catalog, setCatalog] = useState([]);
  const [trash, setTrash] = useState({items:[], retention_days:null});
  const [detail, setDetail] = useState(null), [topic, setTopic] = useState('');
  const [selectedVersion, setSelectedVersion] = useState(null);
  const [libraryFilters,setLibraryFilters]=useState(emptyLibraryFilters);
  const [dataLoaded,setDataLoaded] = useState(false);
  const [reviewEpoch,setReviewEpoch] = useState(0), [reviewPending,setReviewPending] = useState(false);
  const [reviewFeedback,setReviewFeedback] = useState(null);
  const reviewHeadingRef=useRef(null);
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const [confirmation,setConfirmation] = useState(null);
  const dialogRef=useRef(null), dialogOpener=useRef(null);
  const [drafts, setDrafts] = useState({}), [edits, setEdits] = useState({}), [stale, setStale] = useState(false);
  const [titleEdits,setTitleEdits]=useState({});
  const [tab, setTab] = useState('summary'), [sourcePaid, setSourcePaid] = useState(false);
  const videoReprocessRequest = useRef(null);
  const [sourceManagementOpen,setSourceManagementOpen]=useState(false);
  const [files, setFiles] = useState([]), [rights, setRights] = useState(false), [uploads, setUploads] = useState([]);
  const draftRef = useRef(drafts), editRef = useRef(edits), detailRef = useRef(detail);
  const authEpoch=useRef(0), lastActivity=useRef(0);
  const reads=useRef(latestReads()), mutations=useRef(mutationGuard());
  const libraryScrollRef=useRef(null);
  const [importDock,setImportDock]=useState(null);
  const cache = useRef({}), openSequence = useRef(0), mainRef = useRef(null), videoRef = useRef(null), writing = useRef(null), lastSession = useRef(null);
  draftRef.current = drafts; editRef.current = edits; detailRef.current = detail;
  const source = detail?.source, current = detail?.current, result = current?.result || {};
  const librarySources=useMemo(()=>sources.filter(item=>item.current_version_id),[sources]);
  const hasUnclassified=librarySources.some(isUnclassifiedSource);
  const activeTopic=topic===UNCLASSIFIED_TOPIC&&!hasUnclassified?'':topic;
  const key = draftKey(source?.id, current?.id), draft = drafts[key] || inputDraft(), edit = edits[key];
  const titleEdit=titleEdits[source?.id];
  const titlePayload=titleEdit ? {display_title:titleEdit.value,expected_title_revision:titleEdit.revision} : {};
  const renderNavigation = openSequence.current;
  const hasWork = k => !!editRef.current[k] || !!draftRef.current[k] && (
    draftRef.current[k].score !== '' || draftRef.current[k].note !== '' ||
    draftRef.current[k].reviewer !== ui.default_reviewer || draftRef.current[k].decision !== 'approve');

  function clearPrivate() {
    ++authEpoch.current; mutations.current=mutationGuard(); writing.current=null; setBusy(false); ++openSequence.current; lastSession.current=null; cache.current={}; detailRef.current=null;
    lastActivity.current=0;
    setSession(null); setSources([]); setTasks([]); setTrash({items:[], retention_days:null}); setCatalog([]); setDetail(null); setSelectedVersion(null); setDrafts({}); setEdits({});setTitleEdits({});
    setDataLoaded(false); resetLibraryFilters(); setPage('library'); setFiles([]); setUploads([]); setRights(false);
    setSourcePaid(false); setConfirmation(null); setMessage('');
    setReviewEpoch(v=>v+1); setReviewPending(false); setReviewFeedback(null); setStale(false);
  }
  async function login(event) {
    event.preventDefault(); setError(''); setBusy(true);
    try {
      const response=await fetch('/api/auth/login',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({password})});
      setPassword('');
      if(!response.ok) {
        const data=await response.json().catch(()=>null);
        if(response.status===429)setError('尝试次数过多，请稍后再试。');
        else if([400,401].includes(response.status)&&data?.error==='invalid_credentials')setError('密码错误，请重试。');
        else if(response.status===413)setError('登录请求过大，请检查输入后重试。');
        else if(response.status>=500)setError('登录服务暂时不可用，请稍后重试。');
        else setError('登录请求未能完成，请刷新页面后重试。');
        return;
      }
      setAuthEnabled(true); setLoginRequired(false); await bootstrap();
    } catch {setConnection('disconnected');setError('无法连接服务。');} finally {setBusy(false);}
  }
  function requireLogin() {clearPrivate(); setAuthEnabled(true); setLoginRequired(true); setConnection('connected');}
  async function logout() {
    const token=session?.csrf_token;
    try {await logoutLocal(token,requireLogin);}
    catch {setError('退出请求未确认，请重新登录。');}
  }
  async function api(path, options={}) {
    const done=affectsLibrary(path,options.method)?mutations.current.begin():null;
    try {return await apiRequest(path,options);} finally {done?.();}
  }
  async function apiRequest(path, options={}) {
    const epoch=authEpoch.current;
    const {keepSessionOnNetworkError, isCurrent=()=>true, ...fetchOptions}=options;
    const valid=()=>epoch===authEpoch.current&&isCurrent();
    let response;
    try {
      response = await fetch('/api'+path, {credentials:'same-origin', ...fetchOptions, headers:{
        ...(options.body && !(options.body instanceof File) ? {'Content-Type':'application/json'} : {}),
        ...(options.method ? {'X-CSRF-Token':session?.csrf_token} : {}), ...options.headers}});
    } catch {
      if(epoch!==authEpoch.current)throw Error('LOGIN_REQUIRED');
      if(!valid()) throw Error('STALE_READ');
      if(!keepSessionOnNetworkError) {setSession(null); setConnection('disconnected'); setStale(true);}
      throw Error(errorText(0));
    }
    if(!valid()) throw Error('STALE_READ');
    if (!response.ok) {
      const data = await guardedJson(response,epoch,()=>valid()?epoch:NaN,()=>{if(valid())requireLogin();});
      if(!valid()) throw Error('STALE_READ');
      if(response.status === 401) {setSession(null); setConnection('disconnected'); setStale(true);}
      const error = Error(data.error==='login_required'?'LOGIN_REQUIRED':errorText(response.status, data.error));
      error.code = data.error;
      throw error;
    }
    const result=await guardedJson(response,epoch,()=>valid()?epoch:NaN,()=>{if(valid())requireLogin();});
    if(!valid()) throw Error('STALE_READ');
    return result;
  }
  useEffect(()=>{
    const interval=session?.config.session_activity_interval_ms;
    if(!interval)return;
    let timer=null; const sessionEpoch=authEpoch.current;
    const send=()=>{
      timer=null; if(sessionEpoch!==authEpoch.current)return; lastActivity.current=Date.now();
      const epoch=authEpoch.current;
      fetch('/api/auth/activity',{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':session.csrf_token}})
        .then(response=>{
          if(response.status!==401||epoch!==authEpoch.current)return;
          if(session.config.auth_enabled)requireLogin();
          else bootstrap();
        }).catch(()=>{});
    };
    const activity=event=>{
      if(!event.isTrusted || !event.target.matches('input, textarea, select, [contenteditable="true"]'))return;
      const remaining=interval-(Date.now()-lastActivity.current);
      if(remaining<=0){if(timer)clearTimeout(timer);send();}
      else if(!timer)timer=setTimeout(send,remaining);
    };
    document.addEventListener('input',activity);document.addEventListener('change',activity);
    return ()=>{clearTimeout(timer);document.removeEventListener('input',activity);document.removeEventListener('change',activity);};
  },[session]);
  async function refresh(options={}) {
    const epoch=authEpoch.current, current=reads.current.begin('library'), unchanged=mutations.current.current();
    const valid=()=>epoch===authEpoch.current&&unchanged()&&current()&&(options.isCurrent?.() ?? true);
    try {
      const [s,t,c] = await waitForReads(['/sources','/tasks','/classifications'].map(path=>api(path,{...options,isCurrent:valid})));
      if(!valid())return;
      setSources(previous=>hasOlderSourceReviews(previous,s.items)?previous:s.items);
      setTasks(t.items); setCatalog(c.items);setDataLoaded(true);
    } catch(e) {if(valid())throw e;}
  }
  function invalidateDetail(id) {reads.current.invalidate('detail:'+id);}
  async function readDetail(id, versionId=null, options={}) {
    const epoch=authEpoch.current, current=reads.current.begin('detail:'+id), unchanged=mutations.current.current();
    const valid=()=>epoch===authEpoch.current&&unchanged()&&current()&&(options.isCurrent?.() ?? true);
    try {
      const value=await api(detailPath(id,versionId),{...options,isCurrent:valid});
      if(!valid())return null;
      return value;
    } catch(e) {if(valid())throw e;return null;}
  }
  async function run(action) {
    const owner=acquireWriter(writing), epoch=authEpoch.current;
    if (!owner) return;
    reads.current.invalidate('library');
    if(detailRef.current?.source.id)invalidateDetail(detailRef.current.source.id);
    setBusy(true); setError(''); setMessage('');
    try {await action();} catch (e) {if(epochCurrent(epoch,authEpoch)&&e.message!=='LOGIN_REQUIRED')setError(e.message);} finally {if(releaseWriter(writing,owner))setBusy(false);}
  }
  async function bootstrap() {
    setConnection('connecting'); setError('');
    const epoch=authEpoch.current;
    try {const value=await api('/session');if(epoch!==authEpoch.current)return;lastSession.current=value;setSession(value);setAuthEnabled(!!value.config.auth_enabled);setConnection('connected');}
    catch (e) {if(e.message!=='LOGIN_REQUIRED') {setConnection('disconnected'); setError(e.message);}}
  }
  function showDetail(value) {detailRef.current=value;setDetail(value);if(!value.viewing_history)cache.current[value.source.id]=value;}
  function syncDetail(value) {
    const previous=detailRef.current;
    if (!previous || previous.source.id!==value.source.id) return;
    if (previous.current?.id!==value.current?.id && hasWork(draftKey(previous.source.id,previous.current?.id))) {setStale(true);return;}
    showDetail(value);
  }
  async function open(id, options=false) {
    const discard=options===true, versionId=options?.versionId||null;
    const sequence=++openSequence.current;
    setBusy(true);setError('');setMessage('');
    const prior=cache.current[id];
    try {
      const value=await readDetail(id,versionId,{...(options?.background?{}:{headers:{'X-PKB-Activity':'user'}}),isCurrent:()=>sequence===openSequence.current});
      if (!value||sequence!==openSequence.current) return;
      const conflict=!discard && !versionId && prior?.current?.id!==value.current?.id && hasWork(draftKey(id,prior?.current?.id));
      if(page!=='detail'||detailRef.current?.source.id!==id)setSourceManagementOpen(false);
      showDetail(conflict?prior:value);setSelectedVersion(versionId);setStale(!!conflict);setTab('summary');setSourcePaid(false);setPage('detail');
    } catch(e) {if(sequence===openSequence.current)setError(e.message);}
    finally {if(sequence===openSequence.current)setBusy(!!writing.current);}
  }
  function navigate(next) {openSequence.current++;setBusy(!!writing.current);setPage(next);setError('');setMessage('');}
  function openProcessingSettings(origin, key=null) {
    setSettingsOrigin(origin);
    setSettingsFocus(key);
    navigate('processing-settings');
  }
  async function refreshProcessingSettings() {
    const epoch = authEpoch.current;
    const next = await api('/session');
    if (!epochCurrent(epoch,authEpoch)) return;
    lastSession.current = next;
    setSession(next);
    await refresh();
  }
  function resetLibraryFilters() {
    setTopic('');
    setLibraryFilters({...emptyLibraryFilters});
  }
  async function changed() {
    const previous=detailRef.current, sequence=openSequence.current;
    await refresh();
    if(previous&&sequence===openSequence.current){
      const value=await readDetail(previous.source.id,selectedVersion,{isCurrent:()=>sequence===openSequence.current});
      if(value&&sequence===openSequence.current)syncDetail(value);
    }
  }
  const videoReprocessBusy = ['queued','running','needs_attention'].includes(detail?.task?.status)
    && detail?.task?.error_code !== 'version_conflict';
  async function obsidianApplied(id, originNavigation) {
    await refresh();
    if(!id)return;
    if(originNavigation===openSequence.current)await open(id,{background:true});
    else {
      const fresh=await readDetail(id);
      if(fresh)cache.current[id]=fresh;
    }
  }
  function patchDraft(patch) {
    setReviewFeedback(null);
    setDrafts(previous=>({...previous,[key]:updateReviewDraft(previous[key]||inputDraft(),patch)}));
  }
  function setEdit(value) {setEdits(previous=>({...previous,[key]:value}));}
  function clearTitleEdit() {setTitleEdits(previous=>{const next={...previous};delete next[source.id];return next;});}
  function editTitle(value) {
    const revision=titleEdit?.revision ?? source.title_revision;
    if (revision===source.title_revision && value===source.title) clearTitleEdit();
    else setTitleEdits(previous=>({...previous,[source.id]:{value,revision}}));
    if(draft.reviewId)patchDraft({reviewId:null});
  }
  async function saveTitle() {
    const payload=titleEdit?titlePayload:{display_title:source.display_title??'',expected_title_revision:source.title_revision};
    const saved=await api('/sources/'+source.id+'/title',{method:'PATCH',body:JSON.stringify({
      ...payload,expected_version_id:current.id})});
    clearTitleEdit();
    await changed();
    setMessage(saved.title_sync_status==='pending'?'资料标题已保存，笔记文件待同步。':'资料标题已保存。');
  }
  function confirmAction(title,text,action) {
    dialogOpener.current=document.activeElement;setConfirmation({title,text,action});
  }
  async function reloadDetail() {
    if(detail.viewing_history){await open(source.id,{versionId:current.id});return;}
    const action=async()=>{
      setDrafts(previous=>{const next={...previous};delete next[key];return next;});
      setEdits(previous=>{const next={...previous};delete next[key];return next;});
      clearTitleEdit();
      await open(source.id,true);
    };
    if(hasWork(key)||titleEdit)confirmAction('重新加载详情','这会放弃尚未保存的标题、评分和修订草稿。',action);
    else await action();
  }
  async function submitReview() {
    if (!canSubmitReview(draft,session.config.quality_target) || stale || edit) return;
    const epoch=authEpoch.current, sequence=openSequence.current, sourceId=source.id;
    function feedback(text,error=false) {
      if(epochCurrent(epoch,authEpoch)&&sequence===openSequence.current)setReviewFeedback({key,text,error});
    }
    const reviewId=draft.reviewId||crypto.randomUUID();patchDraft({reviewId});
    setReviewPending(true);setReviewEpoch(value=>value+1);
    try {
      invalidateDetail(sourceId);
      await api('/sources/'+sourceId+'/reviews',{method:'POST',keepSessionOnNetworkError:true,body:JSON.stringify({
        version_id:current.id,content_sha256:current.content_sha256,score:Number(draft.score),decision:draft.decision,
        reviewer:draft.reviewer,review_id:reviewId,note:draft.note,tags:[],...titlePayload})});
      clearTitleEdit();
      setDrafts(previous=>{const next={...previous};delete next[key];return next;});
      const [detailResult,listResult]=await Promise.allSettled([
        readDetail(sourceId,null,{keepSessionOnNetworkError:true,isCurrent:()=>sequence===openSequence.current}),
        refresh({keepSessionOnNetworkError:true})
      ]);
      const fresh=detailResult.value;
      if(fresh&&sequence===openSequence.current&&detailRef.current?.source.id===sourceId)showDetail(fresh);
      feedback(fresh&&listResult.status==='fulfilled'?'审核已提交。':'审核已提交，页面状态暂未刷新。');
    } catch(e) {
      if(e.message!=='LOGIN_REQUIRED')feedback(e.message===errorText(0)?'审核提交结果未确认。请先核对审核记录。':e.message,true);
    } finally {
      // The response may be lost after the server committed; never retain pre-submit references.
      if(epochCurrent(epoch,authEpoch)){setReviewEpoch(value=>value+1);setReviewPending(false);}
    }
  }
  async function upload() {
    const epoch=authEpoch.current, messages=[];
    const {config:uploadConfig} = await api('/session');
    for(const file of files) {
      if(!epochCurrent(epoch,authEpoch))return;
      setUploads([...messages,file.name+'：上传中']);
      try {
        const problem=uploadError(file,uploadConfig);if(problem)throw Error(problem);
        const value=await api('/imports?filename='+encodeURIComponent(file.name)+'&rights_confirmed=true',{
          method:'PUT',body:file,headers:{'Content-Type':'application/octet-stream'}});
        if(!epochCurrent(epoch,authEpoch))return;
        messages.push(file.name+'：'+(value.duplicate?'已存在':'已导入，请到任务页启动处理'));
      } catch(e) {if(!epochCurrent(epoch,authEpoch))return; messages.push(file.name+'：'+e.message);}
      setUploads([...messages]);
    }
    if(epochCurrent(epoch,authEpoch))await refresh();
  }
  useEffect(()=>{bootstrap();},[]);
  useEffect(()=>{
    if(!session)return;
    return serialPoll(async active=>{if(writing.current||mutations.current.active())return;try{await refresh({isCurrent:()=>active()&&!writing.current});}catch(e){if(active()&&e.message!=='LOGIN_REQUIRED'&&e.message!=='STALE_READ')setError(e.message);}},session.config.poll_interval_ms);
  },[session]);
  useEffect(()=>{
    if(page!=='detail'||!session||!source?.id)return;
    const id=source.id, sequence=openSequence.current;
    return serialPoll(async active=>{
      if(writing.current||mutations.current.active())return;
      try {const value=await readDetail(id,selectedVersion,{isCurrent:()=>active()&&!writing.current&&sequence===openSequence.current});if(value)syncDetail(value);}
      catch(e){if(active()&&sequence===openSequence.current&&e.message!=='LOGIN_REQUIRED'&&e.message!=='STALE_READ')setError(e.message);}
    },session.config.poll_interval_ms,false);
  },[page,session,source?.id,selectedVersion,renderNavigation]);
  useEffect(()=>{
    [...(mainRef.current?.querySelectorAll('[data-page-title]')||[])].find(element=>!element.closest('[hidden]'))?.focus({preventScroll:true});
  },[page,source?.id]);
  useEffect(()=>{
    if(libraryScrollRef.current)libraryScrollRef.current.scrollTop=0;
  },[activeTopic,libraryFilters]);
  useEffect(()=>{
    if(topic!==activeTopic)setTopic(activeTopic);
  },[topic,activeTopic]);
  useEffect(()=>{
    if(confirmation){if(!dialogRef.current.open)dialogRef.current.showModal();}
    else if(dialogRef.current?.open){dialogRef.current.close();if(dialogOpener.current?.isConnected)dialogOpener.current.focus();}
  },[confirmation]);

  const titleProps={'data-page-title':true,tabIndex:-1};
  const preview=useMemo(()=>htmlBodyPreview(source?.kind,result),[source?.kind,result]);
  const offlineHtml=source?.kind==='html'&&result.provenance==='local_extraction';
  const duplicateNotes=offlineHtml&&!!result.body&&result.notes===result.body;
  const availableTabs=Object.keys(fields).filter(name=>(isVideo(source?.kind)||(source?.kind==='douyin_album' && name==='visual')||!['transcript','visual'].includes(name))
    &&!(name==='notes'&&duplicateNotes));
  const selectedTab=availableTabs.includes(tab)?tab:'summary';
  const transcriptNotice=selectedTab==='transcript'&&({
    no_speech:'未检测到可转录语音。', no_audio:'原视频无音轨。', visual_only:'语音转录未完成，已按画面和原文继续。'
  })[result.transcript_status];
  useEffect(()=>{
    const video=videoRef.current;
    if(selectedTab!=='visual'&&video&&!video.paused)video.pause();
  },[selectedTab]);
  const libraryActive=!!session&&page==='library';
  const tasksActive=!!session&&page==='tasks';
  const catalogActive=!!session&&page==='catalog';
  const importActive=!!session&&page==='import';
  const sidebarTopics=catalog.filter(item=>item.kind==='topic');
  return <div className={libraryActive||tasksActive||catalogActive||importActive?'shell shell--list':'shell'}>
    <aside className="app-nav"><div className="app-brand"><span className="brand-mark" aria-hidden="true">知</span>个人知识库</div><nav aria-label="主导航">
      {ui.navigation.map(item=><button key={item.id} aria-current={(page===item.id||page==='detail'&&item.id==='library')?'page':undefined} onClick={()=>navigate(item.id)}><svg className="nav-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5"><path d={({library:"M4 5h6a3 3 0 0 1 3 3v12a3 3 0 0 0-3-3H4z M20 5h-4a3 3 0 0 0-3 3v12a3 3 0 0 1 3-3h4z",ask:"M4 5h16v11H9l-5 4z",import:"M4 14v5h16v-5 M12 3v11 M8 10l4 4 4-4",tasks:"M5 5h2 M10 5h9 M5 12h2 M10 12h9 M5 19h2 M10 19h9",budget:"M4 6h16v13H4z M4 10h16 M14 14h3",catalog:"M3 4h9l9 9-8 8-10-10z M7 8h.01"})[item.id]}/></svg>{item.label}</button>)}
    </nav>
    {session&&dataLoaded&&<div className="sidebar-topics" role="group" aria-label="主题筛选">
      <h2><button className="topics-heading" aria-label="主题，显示全部资料" title="显示全部资料"
        onClick={()=>{resetLibraryFilters();navigate('library');}}>主题</button></h2>
      {hasUnclassified&&<button aria-pressed={activeTopic===UNCLASSIFIED_TOPIC}
        onClick={()=>{setTopic(UNCLASSIFIED_TOPIC);navigate('library');}}>未分类</button>}
      {sidebarTopics.map(item=><button key={item.id} aria-pressed={activeTopic===item.id} onClick={()=>{setTopic(item.id);navigate('library');}}>{item.name}</button>)}
    </div>}
    <div className="sidebar-session">
      <span className="connection-status" data-connected={connection==='connected'&&!loginRequired} role="status">{loginRequired?'请登录':connectionText(connection)}</span>
      {authEnabled&&session&&<button className="logout-button" onClick={logout}>退出登录</button>}
    </div></aside>
    <main className={importActive?'workspace workspace--import':'workspace'} ref={mainRef}>
      {error&&<p className="app-feedback error" role="alert">{error}</p>}{message&&<p className="app-feedback" role="status">{message}</p>}
      {lastSession.current&&<div hidden={page!=='ask'||!session}><RagPanel onLoginRequired={requireLogin} api={api} sources={sources} catalog={catalog} session={session||lastSession.current} connected={!!session} active={page==='ask'&&!!session} reviewEpoch={reviewEpoch} reviewPending={reviewPending}/></div>}
      {!session&&loginRequired?<section className="login-panel"><h1 {...titleProps}>登录个人知识库</h1><form onSubmit={login}><label>密码<input type="password" autoComplete="current-password" value={password} onChange={e=>setPassword(e.target.value)} required /></label><button className="primary" disabled={busy}>登录</button></form></section>:!session?<section className="connection-panel"><h1 {...titleProps}>连接服务</h1><p>{connectionText(connection)}</p>{connection==='disconnected'&&<button onClick={bootstrap}>重试连接</button>}</section>:<>
        <div className="list-page" hidden={!libraryActive}>{dataLoaded?<LibraryView sources={librarySources} catalog={catalog} api={api} open={open} changed={changed} disabled={busy} topicId={activeTopic} filters={libraryFilters} setFilters={setLibraryFilters} onResetFilters={resetLibraryFilters} onImport={()=>navigate('import')} onTrash={()=>run(async()=>{setTrash(await api('/trash'));navigate('trash');})} listRef={libraryScrollRef} displayTimezone={session.config.display_timezone}/>:<section className="connection-panel"><h2 {...titleProps}>资料库</h2><p role="status">正在读取资料与分类…</p></section>}</div>
        {page==='trash'&&<><div className="page-heading"><h1 {...titleProps}>回收站</h1></div><section className="trash-panel">
          <button onClick={()=>navigate('library')}>返回资料库</button>
          <p className="muted">删除的资料保留 {trash.retention_days} 天，到期后由定期维护清理。已有备份副本按快照保留策略轮换。</p>
          {!trash.items.length&&<p>回收站为空。</p>}
          {trash.items.map(item=><article className="task-row" key={item.id}>
            <strong>{item.title||item.original_name}</strong>
            <p>删除时间 {formatDate(item.deleted_at,session.config.display_timezone)}</p>
            <p>到期时间 {formatDate(item.expires_at,session.config.display_timezone)}</p>
            {item.can_restore?<button disabled={busy} onClick={()=>run(async()=>{
              await api('/trash/'+item.id+'/restore',{method:'POST',body:'{}'});
              setTrash(await api('/trash'));await refresh();setMessage('资料已恢复。');
            })}>撤销删除</button>:<p className="muted">已到期，等待维护清理。</p>}
          </article>)}
        </section></>}
        {catalogActive&&<CatalogManager catalog={catalog} loaded={dataLoaded} api={api} changed={refresh} disabled={busy}/>}
        {importActive&&<><div className="import-scroll"><div className="page-heading"><h1 {...titleProps}>导入资料</h1><button type="button" onClick={()=>openProcessingSettings('import')}>导入与转换设置</button></div><section className="import-panel">
          <p className="muted">上传HTML或视频后，到任务页明确启动处理。导入不会自动调用模型。</p>
          <div className="drop" onDragOver={event=>event.preventDefault()} onDrop={event=>{event.preventDefault();setFiles([...event.dataTransfer.files]);}}>
            <label>选择文件<input type="file" multiple accept=".html,.htm,.mp4" onChange={event=>setFiles([...event.target.files])}/></label><p>也可将文件拖到这里</p></div>
          {files.map((file,i)=><p key={i}>{file.name}</p>)}<label><input type="checkbox" checked={rights} onChange={event=>setRights(event.target.checked)}/>我确认有权导入并处理这些文件</label>
          <div className="actions"><button className="primary" disabled={busy||!rights||!files.length} onClick={()=>run(upload)}>上传文件</button><button onClick={()=>navigate('tasks')}>查看任务</button></div>
          <div role="status">{uploads.map((value,i)=><p key={i}>{value}</p>)}</div>
          <UrlImport api={api} config={session.config.web_url_import} disabled={busy} onTasks={()=>navigate('tasks')} onOpen={open} onChanged={refresh}/>
          <details><summary>抖音分享链接</summary><DouyinPanel api={api} opened={open} pollInterval={session.config.poll_interval_ms} disabled={busy}/></details>
          <FavoritesPanel api={api} pollInterval={session.config.poll_interval_ms} disabled={busy} dock={importDock}/>
          <details><summary>上传Obsidian更新</summary><ObsidianPanel api={api} applied={id=>obsidianApplied(id,renderNavigation)} disabled={busy}/></details>
        </section></div><div className="import-dock" ref={setImportDock}/></>}
        {page==='processing-settings'&&<ProcessingSettings api={api} titleProps={titleProps} focusKey={settingsFocus} onBack={()=>navigate(settingsOrigin)} onSaved={refreshProcessingSettings}/>}
        {page==='budget'&&<BudgetPanel api={api} disabled={busy} titleProps={titleProps} displayTimezone={session.config.display_timezone} onSaved={refresh}/>}
        <TaskList api={api} onSaved={refresh} onRefreshSession={refreshProcessingSettings} active={tasksActive} loaded={dataLoaded} tasks={tasks} sources={sources} config={session.config} busy={busy} onBudget={()=>navigate('budget')} onProcessingSettings={key=>openProcessingSettings('tasks',key)}
          onConfirmRecovery={(id,version,fee)=>confirmAction('重抓微信文章',`单次模型费用上限 ¥${fee}。读取失败时可能将文章链接发送给 LiteMarkdown 或 mp2md；仅在正文通过校验后才进行可能产生费用的模型整理。旧版本和原费用账本会保留。`,()=>run(async()=>{await api('/tasks/'+id+'/recover-wechat',{method:'POST',body:JSON.stringify({expected_version_id:version,allow_paid:true,max_cost_cny:fee,allow_third_party:true})});await refresh();}))}
          open={open} onAction={(id,action,body)=>run(async()=>{
            await api('/tasks/'+id+'/'+action,{method:'POST',body:JSON.stringify(body)});
            await refresh();
          })}/>
        {page==='detail'&&detail&&<>
          <div className="source-heading">
            <button className="detail-back" type="button" onClick={()=>navigate('library')}><span aria-hidden="true">← </span>返回资料库</button>
            <div className="source-title-row">
              <h1 {...titleProps}>{source.title||result.title||source.original_name}</h1>
              {current&&!detail.viewing_history&&<button type="button" aria-expanded={sourceManagementOpen} aria-controls="source-management"
                onClick={()=>setSourceManagementOpen(open=>!open)}>资料管理</button>}
            </div>
            <p className="muted">
              <MediaTypeBadge kind={source.kind} includeWeb/> · {source.web_url_misimported?'误导入 · 仅保留历史':current?(!detail.viewing_history&&detail.eligible?'已批准，可用于知识库':detail.review?statusText(detail.review.decision):'待审核'):'待处理'}
              {detail.review&&` · ${detail.review.score} 分`} · {source.original_name}
            </p>
            {current&&!source.web_url_misimported&&<button type="button" className="review-jump" aria-controls="source-review-heading" onClick={()=>{
              reviewHeadingRef.current?.scrollIntoView({block:'start'});
              reviewHeadingRef.current?.focus({preventScroll:true});
            }}>{detail.viewing_history?'查看审核记录':'前往审核'}</button>}
            {source.original_title && source.original_title!==source.title && source.original_title!==source.original_name &&
              <p className="muted">原标题 {source.original_title}</p>}
            {source.web_origin&&<p className="muted">来源：{/^https?:\/\//i.test(source.web_origin.final_url||source.web_origin.url||'')?<a href={source.web_origin.final_url||source.web_origin.url} target="_blank" rel="noopener noreferrer">{source.web_origin.final_url||source.web_origin.url}</a>:'链接不可用'}{source.web_origin.fetched_at&&<> · 抓取时间 <time dateTime={source.web_origin.fetched_at}>{formatDate(source.web_origin.fetched_at,session.config.display_timezone)}</time></>}</p>}
            {source.web_origin?.provider&&<p className="muted">获取渠道：{webUrlProvider(source.web_origin.provider)}{source.web_origin.url&&source.web_origin.url!==source.web_origin.final_url&&/^https?:\/\//i.test(source.web_origin.url)&&<> · <a href={source.web_origin.url} target="_blank" rel="noopener noreferrer">原始文章链接</a></>}</p>}
            {current&&detail.versions?.length>1&&<label>查看版本 <select disabled={busy} value={detail.viewing_history?current.id:''} onChange={event=>open(source.id,{versionId:event.target.value||null})}><option value="">当前版本</option>{detail.versions.filter(version=>version.id!==source.current_version_id).slice().reverse().map(version=><option key={version.id} value={version.id}>{formatDate(version.created_at,session.config.display_timezone)} · {version.output_kind==='human_edited'?'人工修订':'处理结果'}{version.content_pruned_at?' · 内容已清理':''}</option>)}</select></label>}
            {detail.viewing_history&&<p className="notice">{current.content_pruned_at?'此历史版本的内容已清理，保留版本信息和审核记录。':<>正在查看历史版本，仅供阅读。 <a href={'/api/versions/'+current.id+'/export'}>下载此版本 Markdown 与证据</a></>}</p>}
            {!current?.content_pruned_at&&detail.media?.status==='removed'&&<p className="muted">原视频已超过保留期并清理，整理内容和证据仍可查看。</p>}
          </div>
          {!current?<section><p>尚未生成可审核内容。</p><button onClick={()=>navigate('tasks')}>到任务页处理</button></section>:<>
            {(stale||source.content_status&&source.content_status!=='synced')&&<p className="error" role="alert">{stale?'版本或连接状态已变化，旧草稿不会提交到新版本。':'长期内容尚未同步或校验失败，不能用于正式知识库。'} <button onClick={reloadDetail}>重新加载详情</button></p>}
            <div className="source-layout"><div className="source-reading">
              {!detail.viewing_history&&<section id="source-management" key={source.id} className="source-management" aria-label="资料管理" hidden={!sourceManagementOpen}>
                <div className="source-downloads"><a href={'/api/versions/'+current.id+'/export'}>下载Markdown与证据正文</a>{detail.original_url&&source.kind==='html'&&<a href={detail.original_url}>下载原HTML</a>}</div>
                <details><summary>分类</summary><ClassificationEditor key={source.id+'-classification'} source={source} catalog={catalog} api={api} changed={changed} disabled={busy}/></details>
                <details><summary>Obsidian 导出与更新</summary><ObsidianPanel key={source.id} sourceId={source.id} api={api} applied={id=>obsidianApplied(id,renderNavigation)} disabled={busy||!!titleEdit||hasWork(key)}/></details>
                <details open={!!edit}><summary>人工修订</summary>{edit?<>
                  {Object.keys(fields).filter(name=>isVideo(source.kind)||!['transcript','visual'].includes(name)).map(name=><label className="edit-field" key={name}>{fields[name]}<textarea disabled={busy} value={edit[name]} onChange={event=>setEdit({...edit,[name]:event.target.value})}/></label>)}
                  <button className="primary" disabled={busy||stale} onClick={()=>run(async()=>{
                    const sequence=openSequence.current,sourceId=source.id;
                    invalidateDetail(sourceId);
                    await api('/sources/'+sourceId+'/revisions',{method:'POST',body:JSON.stringify({expected_version_id:current.id,...edit})});setEdit(null);
                    const fresh=await readDetail(sourceId,null,{isCurrent:()=>sequence===openSequence.current});
                    if(fresh&&sequence===openSequence.current&&detailRef.current?.source.id===sourceId){showDetail(fresh);setSelectedVersion(null);setStale(false);setTab('summary');}
                    await refresh();setMessage('已生成新版本，请重新审核。');
                  })}>保存新版本</button>
                  <button disabled={busy} onClick={()=>confirmAction('放弃修订','此版本尚未保存的人工修订将被放弃。',()=>setEdit(null))}>放弃修订</button>
                </>:<button onClick={()=>setEdit(Object.fromEntries(Object.keys(fields).map(name=>[name,textValue(result[name])])))}>编辑内容</button>}</details>
                {source.kind==='html'&&!source.web_url_misimported&&<details><summary>重新整理网页</summary><label><input type="checkbox" checked={sourcePaid} onChange={event=>setSourcePaid(event.target.checked)}/>我同意本次网页模型整理费用</label><p className="muted">保留旧版本与评分，新结果需要重新审核。</p>
                  <button disabled={busy||!sourcePaid||!session.config.live_html_enabled||stale||['queued','running','needs_attention'].includes(detail.task?.status)} onClick={()=>run(async()=>{await api('/sources/'+source.id+'/process',{method:'POST',body:JSON.stringify({allow_paid:true,expected_version_id:current.id})});setSourcePaid(false);await changed();})}>生成新的模型整理版本</button></details>}
                {isVideo(source.kind)&&<details><summary>重新转写视频</summary>
                  <label><input type="checkbox" checked={sourcePaid} onChange={event=>setSourcePaid(event.target.checked)}/>我同意本次转写、画面识别和整理产生的模型费用</label>
                  <p className="muted">使用原视频生成待审核版本，保留旧版本及审核记录。</p>
                  {!detail.original_url&&<p className="muted">原视频不可用，无法重新转写。</p>}
                  {!session.config.live_video_enabled&&<p className="muted">视频处理当前未启用。</p>}
                  {videoReprocessBusy&&<p className="muted">已有任务，请前往任务页查看进度或处理异常。</p>}
                  <button disabled={busy||!!edit||!sourcePaid||!detail.original_url||!session.config.live_video_enabled||stale||videoReprocessBusy} onClick={()=>run(async()=>{
                    if (videoReprocessRequest.current?.key !== key) videoReprocessRequest.current = {key, id:crypto.randomUUID()};
                    await api('/sources/'+source.id+'/process',{method:'POST',body:JSON.stringify({allow_paid:true,expected_version_id:current.id,request_id:videoReprocessRequest.current.id})});
                    videoReprocessRequest.current = null;
                    setSourcePaid(false);setSelectedVersion(null);await changed();setMessage('重新转写任务已提交，请在任务页查看进度。');
                  })}>重新转写并生成新版本</button></details>}
                <details><summary>版本与技术信息</summary><pre>{JSON.stringify({source_id:source.id,version_id:current.id,content_sha256:current.content_sha256,content_status:source.content_status},null,2)}</pre></details>
                <details><summary>删除资料</summary><p>删除后资料将退出检索与问答，现有引用会失效。可在回收站保留期限内撤销。</p><button className="danger" disabled={busy} onClick={()=>confirmAction('删除资料','删除“'+(source.title||source.original_name)+'”后将退出知识库，现有引用失效。可在回收站保留期限内撤销。',()=>run(async()=>{
                  const sequence=openSequence.current,sourceId=source.id;await api('/sources/'+sourceId,{method:'DELETE'});delete cache.current[sourceId];
                  if(sequence===openSequence.current&&detailRef.current?.source.id===sourceId){detailRef.current=null;setDetail(null);navigate('library');}await refresh();
                }))}>确认删除资料</button></details>
              </section>}
              {current.content_pruned_at?<section aria-label="版本信息"><h2>版本信息</h2><p>版本 ID：{current.id}</p><p>创建时间：{formatDate(current.created_at,session.config.display_timezone)}</p><p>内容清理时间：{formatDate(current.content_pruned_at,session.config.display_timezone)}</p><p>内容 SHA-256：{current.content_sha256}</p></section>:<>
              {offlineHtml&&<p className="notice">离线正文预览，尚未调用模型整理。</p>}
              {source.kind==='douyin_album'&&result.processing&&<p className="muted">
                费用预留上限 ¥{result.processing.reserved_cny}
                {Number(result.processing.stats?.additional_reserved_cny)>0&&` · 手动追加预留 ¥${result.processing.stats.additional_reserved_cny}`}
                {result.processing.estimated_cost_cny!=null&&` · 已知用量估算 ¥${result.processing.estimated_cost_cny}`}
                {result.processing.stats?.unknown_attempts>0&&` · ${result.processing.stats.unknown_attempts} 次用量未知`}
              </p>}
              <div className="content-tabs" aria-label="阅读内容">{availableTabs.map(name=><button key={name} aria-pressed={selectedTab===name} className={selectedTab===name?'active':''} onClick={()=>setTab(name)}>{name==='summary'&&preview?'正文预览':fields[name]}</button>)}</div>
              {duplicateNotes&&<details key={current.id}><summary>笔记与正文相同</summary><button className="text-button" onClick={()=>setTab('body')}>查看完整正文</button></details>}
              {isVideo(source.kind)&&<section className="video-evidence" hidden={selectedTab!=='visual'} aria-label="视频原片与关键帧">
                <h2>视频原片</h2>
                {detail.original_url?<video ref={videoRef} controls preload={selectedTab==='visual'?'metadata':'none'} src={detail.original_url}
                  poster={selectedTab==='visual'?detail.frames?.[0]?.url:undefined}/>:<p className="muted">{detail.media?.status==='removed'?'原片已超过保留期并清理。':'原片已不可用。'}</p>}
                <h2>关键帧</h2>
                {detail.frames?.length?<FrameList key={source.id+':'+current.id} frames={detail.frames}
                  sourceId={source.id} originalUrl={detail.original_url} videoRef={videoRef}
                  active={page==='detail'&&selectedTab==='visual'}/>:<p className="muted">暂无可查看的关键帧。</p>}
              </section>}
              {source.kind==='douyin_album'&&selectedTab==='visual'&&<section className="album-evidence" aria-label="图文画面证据">
                <h2>图文原图</h2>
                {(result.images||[]).length ? <>
                  {result.images.map((_,index)=><figure key={index}>
                    <img loading="lazy" alt={'图 '+(index+1)} src={'/api/sources/'+source.id+'/album/'+(index+1)}/>
                    <figcaption>图 {index+1}</figcaption>
                  </figure>)}
                  <h2>图片解析</h2>
                  {result.images.map((item,index)=><section key={index} aria-label={'图 '+(index+1)+' 解析'}>
                    <h3>图 {index+1} 解析</h3>
                    {item.text ? <DocumentView value={item.text}/> : <p className="muted">暂无解析内容。</p>}
                  </section>)}
                </> : <p className="muted">暂无可查看的图片。</p>}
              </section>}
              {selectedTab==='visual'&&isVideo(source.kind)&&<h2 className="visual-text-heading">画面识别文字</h2>}
              {!(source.kind==='douyin_album'&&selectedTab==='visual')&&<div className={['summary','notes'].includes(selectedTab)?'source-prose':undefined}>
                {transcriptNotice?<p className="muted">{transcriptNotice}</p>:selectedTab==='notes'&&isVideo(source.kind)
                  ? <VideoNoteView key={current.id} value={textValue(result.notes)||'暂无此项内容'}/>
                  : <DocumentView structureSummary={selectedTab==='summary'&&!preview}
                  repairSplitTables={selectedTab==='body'&&['litemarkdown','mp2md'].includes(source.web_origin?.provider)}
                  summaryStructure={result.summary_structure}
                  value={(selectedTab==='summary'&&preview?preview.text:textValue(result[selectedTab]))||'暂无此项内容'}/>}
                {selectedTab==='summary'&&preview?.omitted&&<p className="muted">… 后续内容已省略，可切换到「正文」查看。</p>}
              </div>}
              {result.warnings&&<p className="notice">提示：{Array.isArray(result.warnings)?result.warnings.join('；'):textValue(result.warnings)}</p>}
              </>}
            </div>
            <aside className="review-panel" aria-label={detail.viewing_history?'历史版本审核记录':'审核当前版本'}><h2 id="source-review-heading" ref={reviewHeadingRef} tabIndex={-1}>{detail.viewing_history?'审核记录':'审核'}</h2><p>{detail.review?`${statusText(detail.review.decision)} · ${detail.review.score} 分`:'尚未审核'}</p>
              {!current?.content_pruned_at&&detail.media?.status==='removed'&&<p className="muted">原视频已超过保留期并清理，整理内容和证据仍可查看。</p>}
              {detail.review&&<><p className="muted">{detail.review.reviewer} · {formatDate(detail.review.created_at,session.config.display_timezone)}</p><p>审核意见：{detail.review.note||'无'}</p></>}
              {!detail.viewing_history&&!source.web_url_misimported&&<><p className="muted">批准门槛 {session.config.quality_target} 分。修改内容生成新版本后须重新审核。</p>
              <label>资料标题<input disabled={busy} placeholder="沿用默认标题" value={titleEdit?.value??source.title??''} onChange={event=>editTitle(event.target.value)}/></label>
              <button type="button" disabled={busy||stale||!titleEdit} onClick={()=>run(saveTitle)}>保存标题</button>
              {source.title_sync_status==='pending'&&<div className="actions"><p role="status">标题已保存，笔记文件待同步。</p><button type="button" disabled={busy||stale||!!titleEdit} onClick={()=>run(saveTitle)}>重试笔记同步</button></div>}
              <label>审核人<input disabled={busy} value={draft.reviewer} onChange={event=>patchDraft({reviewer:event.target.value})}/></label><label>评分<input disabled={busy} type="number" min="0" max="100" step={ui.review_score_step} value={draft.score} onChange={event=>patchDraft({score:event.target.value})}/></label>
              <label>决定<select disabled={busy} value={draft.decision} onChange={event=>patchDraft({decision:event.target.value})}><option value="approve">批准</option><option value="rework">返工</option><option value="reject">拒绝</option></select></label><label>审核意见<textarea disabled={busy} value={draft.note} onChange={event=>patchDraft({note:event.target.value})}/></label>
              <p className="muted">草稿仅保留在当前打开的页面，刷新会丢失；保存草稿不会批准资料。</p><div className="actions">
                <button disabled={busy||stale||!!edit||!validReview(draft.score,'rework',session.config.quality_target,draft.reviewer)} onClick={()=>{setDrafts(previous=>({...previous,[key]:saveReviewDraft(previous[key]||inputDraft())}));setReviewFeedback(null);}}>保存评分草稿</button>
                <button className="primary" disabled={busy||stale||!!edit||!canSubmitReview(draft,session.config.quality_target)} onClick={()=>run(submitReview)}>{titleEdit?'保存标题并提交':'提交'}{statusText(draft.decision)}</button></div>
              {reviewFeedback?.key===key?<p className={reviewFeedback.error?'error':'notice'} role={reviewFeedback.error?'alert':'status'}>{reviewFeedback.text}</p>
                :<p className="muted" role="status">{edit?'人工修订尚未提交，请先保存新版本或放弃修订。':reviewDraftSaved(draft)?'评分草稿已保存，请核对后明确提交。':'评分或意见尚未保存。'}</p>}</>}
            </aside></div>
          </>}
        </>}
      </>}
    </main>
    <dialog ref={dialogRef} aria-labelledby="confirmation-title" onCancel={event=>{event.preventDefault();setConfirmation(null);}}>
      <h2 id="confirmation-title">{confirmation?.title}</h2><p>{confirmation?.text}</p>
      <div className="actions"><button autoFocus onClick={()=>setConfirmation(null)}>取消</button>
        <button className={confirmation?.title==='删除资料'?'danger':'primary'} onClick={()=>{const action=confirmation?.action;setConfirmation(null);action?.();}}>确认操作</button></div>
    </dialog>
  </div>;
}
createRoot(document.getElementById('root')).render(<App/>);
