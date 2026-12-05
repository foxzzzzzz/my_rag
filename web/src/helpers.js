export function validReview(score, decision, target, reviewer) { const n=Number(score); return score !== '' && Number.isFinite(n) && n>=0 && n<=100 && !!reviewer.trim() && (decision !== 'approve' || n>=target); }
export const classificationTopicRequired = '有标签的资料至少需要一个主题。请选择主题，或清空标签。';
export const albumQuoteErrors = {
  album_image_limit: '图片数量超限',
  album_single_import_required: '需确认单篇导入',
  album_quote_over_run_budget: '单任务预算不足',
};
export function errorText(status, code) {
  if (Object.hasOwn(albumQuoteErrors, code)) return albumQuoteErrors[code];
  if (code==='classification_topic_required') return classificationTopicRequired;
  if (code==='trash_expired') return '这份资料已过撤销期限，等待定期维护清理。';
  if (code==='source_deleted') return '这份资料已移入回收站，请先到回收站恢复。';
  if (code==='wechat_recovery_not_available') return '原版本或审核状态已变化，当前无法重抓，请刷新任务查看。';
  if (code==='url_fee_changed') return '费用上限已变化，请刷新页面并重新确认。';
  if (code==='worker_busy') return '后台正在处理任务，请稍后再试。';
  if (code==='unknown_submission') return '模型请求结果未知，系统已阻止重发。原预算预留已保留。';
  if (code==='task_archived') return '任务已归档，请先取消归档。';
  if (code==='model_recovery_conflict') return '模型步骤或费用已更新，请刷新任务后重新确认。';
  if (code==='video_recovery_conflict'||code==='video_recovery_unavailable') return '此任务的可用操作已变化，请刷新任务并查看详情。';
  if (code==='budget_revision_conflict') return '累计上限已在别处修改，请刷新预算后再确认。';
  if (code==='invalid_budget_limit') return '请输入大于零、最多两位小数的预算金额。';
  if (code==='favorites_limits_conflict') return '收藏处理限制已在别处修改，请刷新预算后再确认。';
  if (code==='invalid_favorites_limits') return '请检查图片上限、每日条数及预算金额。金额最多两位小数。';
  if (code==='favorites_reauthorization_conflict') return '任务状态或预留金额已更新，请刷新页面后重新确认。';
  if (code==='favorites_reauthorization_media_unavailable') return '缺少可用于报价的原视频或媒体清单。';
  if (code==='favorites_reauthorization_strategy_changed') return '无法用当前视频处理策略继续原任务，请核对策略配置。';
  if (code==='favorites_reauthorization_unavailable') return '这条任务当前无法从费用预检处重试。';
  if (code==='budget_invalid_or_exceeded') return '所需预留超过单次上限或项目剩余额度。';
  if (code==='version_conflict') return '资料版本已更新，请在最新版本上重新操作。';
  if (code==='title_conflict') return '资料标题已在别处更新，请重新加载详情后再修改。';
  if (code==='invalid_title') return '资料标题过长或含换行等无效字符。';
  if (code==='favorites_price_changed') return '作品张数或费用上限已更新，请刷新收藏列表并重新确认。';
  if (code==='favorites_manual_disabled') return '当前无法启动手动付费转换。';
  if (code==='paid_consent_required') return '请先同意本次模型费用。';
  if (code==='favorites_budget_exceeded') return '此视频所需的费用预留超过已确认的上限。';
  if (code==='asr_upload_limit_exceeded') return '转写音频仍超过上传上限，请先调整导入与转换设置。';
  if (code==='too_large') return '文件超过当前上传限制，请查看导入与转换设置。';
  return status===409 ? '内容已有更新，请刷新后重新操作。' : `操作失败：${code || status || '网络连接异常'}`;
}
export function urlImportError(code) {
  const messages = {
    url_invalid:'请输入有效的 HTTP 或 HTTPS 网页链接。',
    url_import_disabled:'网页链接导入当前未启用。',
    url_fee_changed:'费用上限已变化，请刷新页面查看新上限后重新提交。',
    paid_consent_required:'需要同意本次模型费用后才能导入。',
  };
  if (Object.hasOwn(messages,code)) return messages[code];
  if (['source_deleted','worker_busy'].includes(code)) return errorText(400,code);
  return code ? '导入请求未能完成，请稍后重试。' : '提交结果未确认，请到任务页检查后再操作。';
}
export function isWechatArticleUrl(value) {
  try {
    const url = new URL(value.trim());
    return url.protocol === 'https:' && url.hostname === 'mp.weixin.qq.com' && !url.username && !url.password && !url.port
      && (/^\/s\/[A-Za-z0-9_-]+\/?$/.test(url.pathname) || (url.pathname === '/s' && ['__biz','mid','idx'].every(key=>!!url.searchParams.get(key))));
  } catch { return false; }
}
export function webUrlProvider(value) {
  return ({direct:'直接读取',litemarkdown:'LiteMarkdown',mp2md:'mp2md'})[value] || '未知渠道';
}
export function webUrlAttemptStatus(value) {
  return ({running:'读取中',pending:'等待读取',succeeded:'成功',success:'成功',failed:'失败',error:'失败',skipped:'已跳过'})[value] || '状态未知';
}
export function wechatFailureText(code) {
  return ({wechat_verification:'微信要求环境验证，未取得正文。',wechat_source_unavailable:'文章不可用，或需要登录、付费才能读取。',wechat_fallback_failed:'第三方渠道均未取得可用正文。',wechat_consent_required:'需要同意通过第三方读取微信文章。',wechat_attempt_interrupted:'本次读取中断。',wechat_provider_disabled:'第三方渠道未启用。',wechat_provider_timeout:'第三方读取超时。',wechat_provider_unavailable:'第三方服务暂不可用。',wechat_provider_rate_limited:'第三方服务限流。',wechat_provider_quota:'第三方免费额度已用完。',wechat_provider_payment:'第三方服务要求付费。',wechat_provider_verification:'第三方返回了验证页。',wechat_provider_empty:'第三方未返回可用正文。'})[code] || null;
}
export function textValue(v) { return typeof v === 'string' ? v : v == null ? '' : JSON.stringify(v,null,2); }
const bytesPerMiB = 1024 * 1024;
export function formatMediaSize(bytes) {
  return bytes < bytesPerMiB / 100 ? `${bytes} B` : `${Number((bytes / bytesPerMiB).toFixed(2))} MiB`;
}
export function uploadError(file, config) {
  const html = /\.html?$/i.test(file.name);
  if (!html && !/\.mp4$/i.test(file.name)) return '仅支持 HTML 和 MP4 文件';
  const limit = html ? config.max_html_bytes : config.max_upload_bytes;
  if (file.size > limit) return `文件大小 ${formatMediaSize(file.size)}，超过${html ? '网页' : '视频'}上传限制 ${formatMediaSize(limit)}。可查看导入与转换设置。`;
  return '';
}
export function progressText(p, status) { const terminal={succeeded:'处理完成',completed:'处理完成',failed:'处理失败',cancelled:'已取消',needs_attention:'等待确认'}; if(terminal[status]&&(!p||(p.completed_frames==null&&p.completed_stages==null)))return terminal[status]; if(status==='queued' && (!p || (p.completed_frames==null && p.completed_stages==null))) return '待开始'; if(!p)return '等待进度'; let a=[]; if(p.completed_frames!=null)a.push(`帧 ${p.completed_frames}${p.total_frames==null?'':` / ${p.total_frames}`}`); if(p.completed_stages!=null)a.push(`阶段 ${p.completed_stages}${p.total_stages==null?'':` / ${p.total_stages}`}`); return a.join(' · ')||'处理中'; }
export function statusText(s) { if (/^vision-\d+$/.test(s || '')) return `视觉分析 · 帧 ${s.slice(7)}`; return ({succeeded:'已完成',web_fetch:'读取网页',web_sync:'保存网页内容',web_duplicate:'已有网页资料',preparing_video:'准备视频',rebuilding_media:'重建媒体缓存',media_rebuilt:'媒体缓存已重建',extracting_html:'提取网页',asr_upload_policy:'获取上传凭证',asr_audio_upload:'上传音频',asr_upload_prepare:'准备音频上传（具体步骤未知）',asr_submit:'提交转录',asr_result:'获取转录结果',text:'生成文本','html-text':'整理网页文本',verifying_source:'校验来源',loading_provider_result:'读取处理结果',queued:'排队中',pending:'待处理',running:'处理中',completed:'已完成',failed:'失败',cancelled:'已取消',needs_attention:'需要关注',approve:'批准',reject:'拒绝',rework:'返工',extract:'提取',extracting:'提取中',transcribe:'转录',visual:'视觉分析',summarize:'生成摘要'})[s]||s||'等待处理'; }

export function formatDate(value, timeZone) { if (!value) return ''; const date = new Date(value); if (Number.isNaN(date.getTime())) return value; try { return new Intl.DateTimeFormat('zh-CN', {timeZone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(date); } catch { return value; } }

export function connectionText(state) { return ({connecting:'正在连接服务…',connected:'服务已连接',disconnected:'服务未连接'})[state]; }

const bodyPreviewPrefix = '正文预览：';
const sentenceSegmenter = typeof Intl.Segmenter === 'function'
  ? new Intl.Segmenter('zh', {granularity:'sentence'}) : null;
const sentenceEnd = /[。！？.!?]["'”’」』）】》)\]]*$/u;
const fallbackSentenceEnd = /[。！？]+["'”’」』）】》)\]]*|[.!?]+["'”’」』）】》)\]]*(?=\s|$)/gu;
const abbreviation = /(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|e\.g|i\.e)|\b[A-Z])$/u;

function endsWithAbbreviation(body, punctuation, mark) {
  return mark === '.' && abbreviation.test(body.slice(0, punctuation));
}

export function htmlBodyPreview(kind, {body, summary, provenance}) {
  if (kind !== 'html' || !['local_extraction', 'human_edited'].includes(provenance)
      || typeof body !== 'string' || typeof summary !== 'string'
      || !summary.startsWith(bodyPreviewPrefix)) return null;
  // The stored extract carries the length used when this version was created.
  const extract = summary.slice(bodyPreviewPrefix.length);
  if (!extract || !body.startsWith(extract)) return null;
  if (extract === body) return {text:body, omitted:false};

  let boundary = 0;
  for (const {segment, index} of sentenceSegmenter?.segment(body) ?? []) {
    const sentence = segment.trimEnd();
    const end = index + sentence.length;
    if (end > extract.length) break;
    const ending = sentence.match(sentenceEnd);
    if (ending && !endsWithAbbreviation(body, index + ending.index, ending[0][0])) boundary = end;
  }
  // ICU can join sentences when the next word begins with a lower-case letter, as in iPhone.
  for (const match of body.matchAll(fallbackSentenceEnd)) {
    const end = match.index + match[0].length;
    if (end > extract.length) break;
    if (end <= boundary) continue;
    if (sentenceSegmenter && !/^\s+["'“‘「『]*[a-z][A-Z]/u.test(body.slice(end))) continue;
    if (endsWithAbbreviation(body, match.index, match[0][0])) continue;
    boundary = end;
  }
  return {text:boundary ? body.slice(0, boundary) : extract.trimEnd(), omitted:true};
}

export function taskControls(task, selectedMode) {
  const actions = {queued:'start', needs_attention:'resume', failed:'retry', cancelled:'retry', running:'cancel'};
  const queuedForProcessing = ['queued','needs_attention','failed'].includes(task.status) && ['pending', 'working'].includes(task.dispatch?.state);
  const mode = actions[task.status] === 'start' && !queuedForProcessing
    ? selectedMode : task.dispatch?.processing_mode || selectedMode;
  const action = queuedForProcessing ? (task.status === 'queued' && !(task.web_url_import && task.stage === 'web_sync') ? 'cancel' : undefined) : actions[task.status];
  return {mode, action: task.archived || task.video_recovery || (action === 'resume' && task.resume_blocked_reason) || (action === 'retry' && task.retry_blocked_reason) ? undefined : action, queuedForProcessing};
}

export function uploadRecoveryText(task, problem) {
  if (!['asr_upload_policy', 'asr_audio_upload', 'asr_upload_prepare'].includes(task.stage) || task.resume_blocked_reason) return null;
  const failure = ({
    network_timeout: '网络请求超时',
    network_unconfirmed: '网络结果未确认',
    upload_interrupted: '后台任务中断',
    http_error: '服务端返回 HTTP 错误',
    invalid_policy: '上传凭证格式无效',
    upload_failed: '服务端未确认上传成功',
  })[problem] || '处理失败';
  const continuation = task.status === 'needs_attention' && !task.archived ? '，可重新上传并继续' : '';
  return `${statusText(task.stage)}：${failure}${continuation}。`;
}
export function taskActionLabel(task, action) {
  if (action === 'resume' && ['asr_upload_policy', 'asr_audio_upload', 'asr_upload_prepare'].includes(task.stage)) return '重新上传并继续';
  return null;
}
