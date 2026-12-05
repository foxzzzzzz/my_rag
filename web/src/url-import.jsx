import React, {useRef, useState} from 'react';
import {urlImportError, isWechatArticleUrl} from './helpers';

export function UrlImport({api, config, disabled, onTasks, onOpen, onChanged}) {
  const [url,setUrl]=useState(''), [working,setWorking]=useState(false), [feedback,setFeedback]=useState(null);
  const pending=useRef(false);
  const fee=config?.max_cost_cny;
  const ready=config?.enabled===true&&typeof fee==='number'&&Number.isFinite(fee)&&fee>=0;
  const thirdParty=config?.wechat_fallback_enabled===true&&isWechatArticleUrl(url);
  async function submit(event) {
    event.preventDefault();
    if(pending.current||!ready)return;
    let parsed;
    try {parsed=new URL(url.trim());} catch {setFeedback({error:urlImportError('url_invalid')});return;}
    if(!['http:','https:'].includes(parsed.protocol)){setFeedback({error:urlImportError('url_invalid')});return;}
    pending.current=true;setWorking(true);setFeedback(null);
    try {
      const result=await api('/imports/url',{method:'POST',body:JSON.stringify({url:url.trim(),allow_paid:true,max_cost_cny:fee,...(thirdParty?{allow_third_party:true}:{})})});
      setFeedback({result});
      await onChanged().catch(()=>{});
    } catch(e) {
      setFeedback({error:urlImportError(e.code)});
    } finally {pending.current=false;setWorking(false);}
  }
  return <section className="url-import" aria-labelledby="url-import-heading">
    <h2 id="url-import-heading">普通网页链接</h2>
    <form onSubmit={submit} noValidate>
      <label htmlFor="url-import-input">文章或文档链接</label>
      <input id="url-import-input" type="url" inputMode="url" value={url} onChange={event=>setUrl(event.target.value)} placeholder="https://example.com/article" aria-describedby={thirdParty?'url-import-consent url-import-third-party':'url-import-consent'}/>
      <p id="url-import-consent" className="muted">{ready?<>单次网页模型费用上限为 ¥{fee}。提交即确认您有权处理该网页，并同意本次上限内的模型费用。</>:'网页链接导入当前不可用。'}</p>
      {thirdParty&&<p id="url-import-third-party" className="muted">微信文章直接读取失败时，可能将文章链接发送给 LiteMarkdown 或 mp2md 获取正文。提交即同意第三方处理链接；第三方解析不收费。</p>}
      <button className="primary" type="submit" disabled={disabled||working||!ready||!url.trim()}>{working?'正在提交…':'导入并整理'}</button>
    </form>
    {feedback?.error&&<p role="alert" className="error">{feedback.error}</p>}
    {feedback?.result&&<div role="status"><p>{feedback.result.duplicate?'该链接已有任务或资料，未重复导入。':'任务已入队，可离开此页面，处理将在后台继续。'}</p>
      <div className="actions"><button type="button" onClick={onTasks}>查看任务</button>{feedback.result.source_id&&<button type="button" onClick={()=>onOpen(feedback.result.source_id)}>查看资料</button>}</div>
    </div>}
  </section>;
}
