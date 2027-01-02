// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* Serialized into a fresh browser page; no user data or provider calls. */
module.exports = function installMock(options = {}) {
      const title = '从声音到文字：如何在保留原话、例子和限定条件的前提下，让一篇很长的访谈记录变得清晰易读——完整标题不应被截断';
      const docs = Array.from({length:9}, (_,i) => ({task_id:'job:'+i,title:i ? ['一次关于创作的谈话','把课堂笔记留给未来的自己','声音里的细节与表达'][i%3] : title,status:'done',has_final:true,has_raw:true,source_path:'demo.mp4',updated_at:'2026-09-19 12:00:00',tags:['阅读','创作']}));
      let settings = {theme:'dark',font_scale:1,accent:'green',agent_enabled:true,agent_editing_level:'balanced',agent_profile:'auto',agent_custom_profiles:[],close_to_tray:true,task_notifications:true,idle_curb_minutes:15,idle_curb_mode:'standard',onboarding_completed_version:'fixture',download_dir:'C:\\fixture\\downloads',worker_concurrency:0,asr_concurrency:0,download_concurrency:3,agent_byok_chunk_chars:5500,asr_word_timestamps_enabled:true,asr_glossary_enabled:true,asr_glossary:[],subtitle_anchor_enabled:true,speaker_diarization_enabled:true,knowledge_archive_dir:'',auto_watch_enabled:false,auto_watch_dir:''};
      settings.background_style = 'glow'; settings.setup_completed = false;
      // Existing suites model prior explicit consent; consent tests opt out.
      settings.terms_accepted_version = options.termsAccepted === false ? 0 : options.termsVersion ?? 2;
      settings.terms_cross_border_accepted_version = settings.terms_accepted_version;
      settings.terms_accepted_service = options.paymentServer || '';
      // Most suites isolate non-auth product behavior. Auth gate regressions
      // explicitly request denied/expired access instead of skipping the gate.
      settings.account_access={required:true,allowed:options.accountAccess!==false,expires_at:options.accountExpiry ?? Math.floor(Date.now()/1000)+3600,reason:options.accountAccess===false?'login_required':'verified',revision:0};
      const tasks = docs.map((d,i) => ({...d,display_title:d.title,kind:i%2?'download':'transcription',progress:i===1?.46:1,progress_text:i===1?'正在下载':'已完成',status:i===1?'downloading':'done',source:'本地转写',result_category:'阅读',raw_path:i%2?'':'raw.md',final_path:i%2?'':'final.md'}));
      // TASK-8.17：封面展示 opt-in 注入（下载中的任务带封面，其余不带）。
      if (options.taskCover) tasks[1].cover_path = 'C:\\fixture\\downloads\\cover-demo.jpg';
      // TASK-8.18：图集任务 opt-in 注入（该任务变为已完成的图文下载）。
      if (options.taskGallery) Object.assign(tasks[1], {
        is_gallery: true, status: 'done', progress: 1, progress_text: '图文已保存',
        kind: 'download', downloaded_path: 'C:\\fixture\\downloads\\gallery-demo',
      });
      window.__fixtureTitle = title;
      const windowChrome = {enabled:options.nativeChrome === true,maximized:false};
      window.__fixtureWindowChrome = windowChrome;
      window.__fixtureLaunchContext = {mode:options.launchMode || 'manual', sequence:options.launchSequence ?? 1};
      if (options.pendingNativeView) window.__pendingNativeView = options.pendingNativeView;
      const videoItems = options.videoItems || [
        {id:'download:one',title:'一次关于创作的谈话',source:'抖音',downloaded_at:'2026-10-04',duration_seconds:184,available:true,deletable:true,delete_label:'删除视频',deletion_note:'删除下载的视频文件，保留转写文本',
         thumbnail_url:'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAADwAAABpCAAAAABD1B/qAAAAf0lEQVR4nGNgYOHgERSVlFNS09Y3trBxcPX0DQqLik9OzykoqaxtbO3qmzR99vwlK9Zs3Lpz36Fjp89fvnHnwdOXbz99+/WfYVTzqOZRzaOaRzWPah7VPKp5VPOo5lHNo5pHNY9qHtU8qnlU86jmUc2jmkc1j2oe1TyqeZBqBgBmATaCT64IVgAAAABJRU5ErkJggg=='},
        {id:'download:two',title:'声音里的细节与表达',source:'B站',downloaded_at:'2026-10-03',duration_seconds:3661,available:true,deletable:true,delete_label:'删除视频',deletion_note:'删除下载的视频文件，保留转写文本',
         thumbnail_url:'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAKAAAABaCAAAAAAarQKOAAABKElEQVR4nO3O4SpDAQCA0SvSRIsmTZOIRLSsSUSLSEQiWSSytEUiEk1rskS0iEQkIpGIRCSaRJZoWhOJSDSJSDStSbyGH995giMIXt4+viI//wBxYJAkOEQaKgsLj4iMio6JjYtPkCcqlEnJKalp6aqMzKzsnNy8/ILCouKSUnVZeUVlVbWmRqurratvaGxqbmlt07cbjB2dpq7unt4+c//A4NDwyOjY+MTk1PTM7Nz8wuLS8srq2vrG5tb2jmV3b//g0Hp0fGI7tTvOzi8ur65vbu/uH5yPT88vr2/vH5+uL7fn++dXIEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAkSJEiQIEGCBAn+n+AfV/rqCpmW7FgAAAAASUVORK5CYII='},
        {id:'download:missing',title:'已清理的视频',source:'YouTube',downloaded_at:'2026-10-02',available:false,deletable:true,delete_label:'移除记录',deletion_note:'移除登记，保留转写文本'},
      ];
      let importRequest = 0;
      const importReply = async () => {
        const reply = options.importReplies?.[importRequest++];
        const delay = reply?.delay ?? options.importDelay;
        if (delay) await new Promise(resolve => setTimeout(resolve, delay));
        if (reply?.throws) throw new Error('fixture import rejected');
        return reply?.value ?? options.importResult ?? {ok:true,imported:1,enqueued:['fixture-job'],skipped:0,failed:0};
      };
      let resourceState = {
        curbed: false,
        curb_level: '',
        worker_running: true,
        worker_idle_suspended: false,
        local_api_running: true,
        local_api_idle_suspended: false,
        media_preview_running: false,
        busy: false,
        busy_reasons: [],
        pending_curb: false,
        pending_curb_mode: '',
        window_minutes: 0,
        window_remaining_seconds: 0,
        window_mode: '',
        curb_count: 0,
        ...(options.resourceState || {}),
      };
      const resourceSnapshot = () => {
        const idleMin = Number.isInteger(settings.idle_curb_minutes) ? settings.idle_curb_minutes : 15;
        const idleMode = settings.idle_curb_mode === 'deep' ? 'deep' : 'standard';
        let state = 'active', label = '正常待命', summary = idleMin > 0 ? `空闲 ${idleMin} 分钟后自动收束` : '自动收束已关闭（可在下方开启闲置收束或临时限时）';
        if (resourceState.pending_curb) {
          state = 'pending_curb'; label = '等待任务结束后收束';
          summary = '当前有进行中的任务，完成后将自动释放本地服务与占用';
        } else if (resourceState.curbed) {
          state = 'curbed';
          if (resourceState.curb_level === 'deep') {
            label = '已深度收束';
            summary = 'Worker、预览服务与本地 API 已暂停；打开窗口或点击恢复即可重新启用';
          } else {
            label = '已收束占用';
            summary = 'Worker 与预览服务已休眠释放内存/显存，新转写任务会自动唤醒';
          }
        } else if (resourceState.window_minutes > 0) {
          state = 'window_active'; label = '限时运行中';
          summary = `约 ${resourceState.window_minutes} 分钟后自动收束本地服务与占用`;
        }
        return {
          ...resourceState,
          state,
          idle_curb_minutes: idleMin,
          idle_curb_mode: idleMode,
          window_remaining_minutes: resourceState.window_minutes,
          idle_remaining_seconds: idleMin > 0 && !resourceState.curbed ? idleMin * 60 : 0,
          label,
          summary,
        };
      };
      const libraryClips = [];
      let nextClipId = 1;
      window.__MOCK__ = {
        get_product_notifications:()=>options.productNotifications || {ok:true,events:[],updates:[]},
        pick_video_scan_directory:()=>({ok:true,path:options.videoDirectory || 'D:\\Videos'}),
        open_url:(url)=>({ok:typeof url === 'string' && url.startsWith('https://github.com/Ansel-Poiesis/FoilPage-releases/releases/')}),
        get_bootstrap:()=>({tasks,release_channel:options.releaseChannel || 'formal',settings:{...settings},launch_context:{...window.__fixtureLaunchContext},window_chrome:windowChrome,worker:{running:resourceState.worker_running,label:resourceState.worker_running?'Worker 运行中':(resourceState.worker_idle_suspended?'Worker 已休眠':'Worker 已停止'),meta:resourceState.worker_running?'large-v3（GPU）':(resourceState.worker_idle_suspended?'已释放内存/显存，有新转写自动唤醒':'')},resources:resourceSnapshot(),summary:{total:9,active:1,terminal:8,completed:8,progress:8/9}}),
        get_resource_status:()=>({ok:true,...resourceSnapshot()}),
        curb_resources_now:(mode='')=>{
          const chosen = (mode === 'deep' || mode === 'standard') ? mode : (settings.idle_curb_mode === 'deep' ? 'deep' : 'standard');
          resourceState.window_minutes = 0; resourceState.window_remaining_seconds = 0; resourceState.window_mode = '';
          if (options.resourceBusy) {
            resourceState.pending_curb = true; resourceState.pending_curb_mode = chosen;
            return {ok:true,deferred:true,...resourceSnapshot(),message:'当前有进行中的任务，将在完成后自动收束本地服务与占用'};
          }
          resourceState.pending_curb = false; resourceState.pending_curb_mode = '';
          resourceState.curbed = true; resourceState.curb_level = chosen;
          resourceState.worker_running = false; resourceState.worker_idle_suspended = true;
          resourceState.local_api_running = chosen !== 'deep'; resourceState.local_api_idle_suspended = chosen === 'deep';
          resourceState.curb_count += 1;
          return {ok:true,deferred:false,...resourceSnapshot(),message:chosen==='deep'?'已深度收束：Worker 与本地 API 已暂停并释放内存，打开窗口或点击恢复即可重新启用':'已收束占用：Worker 与预览服务已休眠并回收内存，有新转写时会自动唤醒'};
        },
        wake_local_services:()=>{
          resourceState.curbed = false; resourceState.curb_level = '';
          resourceState.pending_curb = false; resourceState.pending_curb_mode = '';
          resourceState.window_minutes = 0; resourceState.window_remaining_seconds = 0; resourceState.window_mode = '';
          resourceState.worker_running = true; resourceState.worker_idle_suspended = false;
          resourceState.local_api_running = true; resourceState.local_api_idle_suspended = false;
          return {ok:true,woke_worker:true,woke_local_api:true,...resourceSnapshot(),message:'本地服务已恢复正常待命'};
        },
        arm_service_window:(minutes,mode='')=>{
          if (!Number.isInteger(minutes) || (minutes !== 0 && (minutes < 5 || minutes > 480))) {
            return {ok:false,error:'限时时长需在 5–480 分钟之间'};
          }
          if (minutes === 0) {
            resourceState.window_minutes = 0; resourceState.window_remaining_seconds = 0; resourceState.window_mode = '';
            resourceState.pending_curb = false; resourceState.pending_curb_mode = '';
            return {ok:true,...resourceSnapshot(),message:'已取消限时收束'};
          }
          const chosen = (mode === 'deep' || mode === 'standard') ? mode : (settings.idle_curb_mode === 'deep' ? 'deep' : 'standard');
          resourceState.curbed = false; resourceState.curb_level = '';
          resourceState.pending_curb = false; resourceState.pending_curb_mode = '';
          resourceState.worker_running = true; resourceState.worker_idle_suspended = false;
          resourceState.local_api_running = true; resourceState.local_api_idle_suspended = false;
          resourceState.window_minutes = minutes; resourceState.window_remaining_seconds = minutes * 60; resourceState.window_mode = chosen;
          return {ok:true,...resourceSnapshot(),message:`已开启限时运行：将在 ${minutes} 分钟后自动收束本地服务与占用`};
        },
        get_settings:()=>({...settings}),
        get_glossary:()=>({ok:true,enabled:settings.asr_glossary_enabled!==false,entries:(settings.asr_glossary||[]).slice()}),
        save_glossary_entry:(wrong,right)=>{
          const w=String(wrong||'').trim(),r=String(right||'').trim();
          if(w.length<2||r.length<2||w.toLowerCase()===r.toLowerCase())return {ok:false,error:'词条格式无效'};
          const list=(settings.asr_glossary||[]).filter(e=>String(e.wrong||'').toLowerCase()!==w.toLowerCase());
          list.unshift({wrong:w,right:r,count:1,source:'manual',updated_at:'2026-09-19T12:00:00'});
          settings.asr_glossary=list;
          return {ok:true,entries:list.slice(),changed:1};
        },
        delete_glossary_entry:(wrong)=>{
          const w=String(wrong||'').trim().toLowerCase();
          const before=(settings.asr_glossary||[]).length;
          settings.asr_glossary=(settings.asr_glossary||[]).filter(e=>String(e.wrong||'').toLowerCase()!==w);
          return {ok:true,entries:settings.asr_glossary.slice(),removed:settings.asr_glossary.length!==before};
        },
        archive_document_to_corpus:(taskId)=>{
          if(!settings.knowledge_archive_dir)return {ok:false,code:'archive_dir_unconfigured',error:'请先在「设置 → 数据」配置语料归档目录'};
          const fname=`2026-09-19-${String(taskId||'doc').replace(/[^a-zA-Z0-9_-]/g,'-')}.md`;
          return {ok:true,path:settings.knowledge_archive_dir+'\\'+fname,filename:fname};
        },
        batch_archive_to_corpus:(ids)=>{
          if(!settings.knowledge_archive_dir)return {ok:false,code:'archive_dir_unconfigured',error:'请先在「设置 → 数据」配置语料归档目录'};
          const count=Array.isArray(ids)?ids.length:0;
          return {ok:true,archived:count,skipped:0,failed:0,errors:[],target_dir:settings.knowledge_archive_dir};
        },
        archive_synthesis_to_corpus:(title,markdown)=>{
          if(!settings.knowledge_archive_dir)return {ok:false,code:'archive_dir_unconfigured',error:'请先在「设置 → 数据」配置语料归档目录'};
          return {ok:true,path:settings.knowledge_archive_dir+'\\2026-09-19-synth.md',filename:'2026-09-19-synth.md'};
        },
        synthesize_documents:(ids,mode='compare',question='')=>{
          if(!Array.isArray(ids)||ids.length<2||ids.length>10)return {ok:false,error:'请选择 2–10 篇已完成文稿进行联合提炼'};
          if(mode==='qa'&&!String(question||'').trim())return {ok:false,error:'跨篇问答需要输入具体问题'};
          window.__synthState={running:false,run_id:'synth-fixture',status:'done',mode,doc_count:ids.length,title:'跨篇联合提炼示例',markdown:'# 跨篇联合提炼示例\n\n## 核心共识\n\n来自所选文稿的综合摘要。\n',source_titles:ids.map(String),model:'fixture-model',error:''};
          return {ok:true,run_id:'synth-fixture',count:ids.length,mode};
        },
        get_synthesis_status:()=>window.__synthState||{running:false,run_id:'',status:'',mode:'',doc_count:0,title:'',markdown:'',source_titles:[],model:'',error:''},
        get_agent_activity:()=>options.agentActivity || {ok:true,enabled:true,last_saved_at:null,last_revision:'fixture',records:[]},
        get_video_scan_status:()=>({ok:true,scan:options.videoScan || {running:false,state:'ready',revision:1}}),
        get_failed_task_retention:()=>({ok:true,enabled:false,retention_days:0,jobs:[],downloads:[],files_deleted:0}),
        get_tasks:()=>tasks,
        get_task_gallery:async id=>{
          if (!options.taskGallery || !String(id).endsWith('1')) return {ok:false,error:'该任务不是图集'};
          return {ok:true,count:2,urls:['http://127.0.0.1:18765/v1/taskcover/fixture.jpg?key=f&i=0','http://127.0.0.1:18765/v1/taskcover/fixture.jpg?key=f&i=1']};
        },
        get_task_cover:async id=>{
          if (options.taskCoverFail) return {ok:false,error:'该任务没有封面'};
          if (!options.taskCover || !String(id).endsWith('1')) return {ok:false,error:'该任务没有封面'};
          return {ok:true,url:'http://127.0.0.1:18765/v1/taskcover/fixturecover.jpg?key=fixture'};
        },
        get_window_chrome:()=>windowChrome,
        minimize_window:()=>({ok:true}),
        toggle_maximize_window:()=>{windowChrome.maximized=!windowChrome.maximized;return {ok:true,maximized:windowChrome.maximized};},
        hide_window:()=>({ok:true}),
        start_window_resize:edge=>({ok:['n','s','e','w','nw','ne','sw','se'].includes(edge)}),
        get_downloaded_videos:async()=>{
          if (options.videoDelay) await new Promise(resolve=>setTimeout(resolve,options.videoDelay));
          return options.videosFail ? {ok:false,error:'读取视频失败'} : {ok:true,items:videoItems.slice(),total:videoItems.length};
        },
        get_agent_setup_guide:()=>({ok:true,markdown:'# 当前 FoilPage 实例\n\n版本与当前目录，基础配置与修复指南。',file_name:'FoilPage-Agent-Setup.md'}),
        open_video_location:()=>options.openVideoFail ? {ok:false,error:'视频目录暂时无法打开'} : {ok:true},
        deinterlace_video:async(id,mode)=>({ok:true,started:true,media_id:id,mode:mode||'auto',output_name:'fixture-去横纹.mp4',message:'已开始去横纹修复，完成后将自动加入视频库并通知你'}),
        repair_video:async(id,opts)=>({ok:true,started:true,media_id:id,options:opts||{},output_name:'fixture-已修复.mp4',message:'已开始视频修复，完成后将自动加入视频库并通知你'}),
        detect_video_combing:async(id,force)=>options.combingReport || {ok:true,media_id:id,detected:false,kind:'none',period_px:0,confidence:0,recommended_mode:'none',detail:'clean',hdr:{detected:false,transfer:''},black_bars:{detected:false,crop:'',bar_ratio:0},audio:{has_audio:true,one_sided:false,active_channel:'',low_volume:false,lufs:-15},issues:[],auto_repair_issues:[]},
        delete_video:async id=>{
          if(options.deleteVideoDelay) await new Promise(resolve=>setTimeout(resolve,options.deleteVideoDelay));
          if(options.deleteVideoFail) return {ok:false,error:'视频删除失败，请重试'};
          const index=videoItems.findIndex(item=>item.id===id);
          if(index>=0 && videoItems[index].deletable===false) return {ok:false,error:'视频仍被活动任务使用'};
          const item=index>=0 ? videoItems.splice(index,1)[0] : null;
          return {ok:true,message:item?.delete_label==='移除记录'?'记录已移除':'视频已删除',items:videoItems.slice()};
        },
        remove_missing_videos:async()=>{
          const before=videoItems.length;
          for(let i=videoItems.length-1;i>=0;i--){
            if(videoItems[i].available!==true && videoItems[i].deletable!==false) videoItems.splice(i,1);
          }
          const removed=before-videoItems.length;
          return {ok:true,removed,skipped:0,items:videoItems.slice(),tasks,message:removed?`已清理 ${removed} 条失效视频记录（文本库与任务已保留）`:'没有可清理的失效视频记录'};
        },
        relink_video:async(id,candidatePath)=>{
          const item=videoItems.find(entry=>entry.id===id);
          if(!item) return {ok:false,error:'媒体记录不存在'};
          item.available=true; item.source_path=candidatePath; item.delete_label='从视频库移除';
          return {ok:true,media_id:id,new_path:candidatePath,items:videoItems.slice(),tasks,message:'已重新关联原视频文件'};
        },
        transcribe_video:async id=>{
          const item=videoItems.find(entry=>entry.id===id);
          if(!item || item.available!==true) return {ok:false,error:'视频文件已移走或不存在，无法转写'};
          return {ok:true,created:['job:from-'+id],skipped:0,already:false,tasks};
        },
        get_video_preview:async id=>{
          if(options.previewDelay) await new Promise(resolve=>setTimeout(resolve,options.previewDelay));
          if(options.previewFail) return {ok:false,error:'视频文件已移除'};
          const meta = options.previewMeta || {};
          return {
            ok:true,
            title:videoItems.find(item=>item.id===id)?.title || '视频',
            preview_url:options.previewUrl || 'http://127.0.0.1:18765/v1/media/fixture/video.mp4',
            decomb_url:options.decombUrl === false ? '' : (options.decombUrl || 'http://127.0.0.1:18765/v1/media/fixture/video.mp4?decomb=1'),
            repair_url:options.repairUrl === false ? '' : (options.repairUrl || 'http://127.0.0.1:18765/v1/media/fixture/video.mp4?repair=1'),
            mime_type:'video/mp4',
            ...meta,
          };
        },
        get_documents:()=>docs,
        list_library_clips:()=>({ok:true, clips:structuredClone(libraryClips)}),
        add_library_clip:source=>{
          const existing = libraryClips.find(c=>['id','tab','versionId','translationView','text','index'].every(k=>c[k]===source[k]));
          if (existing) return {ok:true, created:false, clip:structuredClone(existing)};
          const clip = {...source,clipId:nextClipId++,revision:1,note:'',topic:''};
          libraryClips.push(clip);
          return {ok:true,created:true,clip:structuredClone(clip)};
        },
        update_library_clip:(id,rev,topic,note)=>{
          const clip=libraryClips.find(c=>c.clipId===id && c.revision===rev);
          if (!clip) return {ok:false,code:'revision_conflict'};
          Object.assign(clip,{revision:rev+1,topic,note});
          return {ok:true,clip:structuredClone(clip)};
        },
        remove_library_clip:(id,rev)=>{
          const i=libraryClips.findIndex(c=>c.clipId===id && c.revision===rev);
          if (i<0) return {ok:false,code:'revision_conflict'};
          libraryClips.splice(i,1);
          return {ok:true};
        },
        get_tag_index:()=>{
          const counts = new Map();
          docs.forEach(d => (d.tags || []).forEach(t => counts.set(t, (counts.get(t) || 0) + 1)));
          return [...counts.entries()].map(([tag, count]) => ({tag, count}));
        },
        batch_update_tags:(ids, addTags = [], removeTags = [], replaceTags = null)=>{
          const list = Array.isArray(ids) ? ids : [];
          const removeSet = new Set(Array.isArray(removeTags) ? removeTags : []);
          const toAdd = Array.isArray(addTags) ? addTags : [];
          const tagsById = {};
          let updated = 0;
          for (const id of list) {
            const doc = docs.find(d => d.task_id === id);
            if (!doc) continue;
            if (Array.isArray(replaceTags)) {
              doc.tags = [...new Set(replaceTags.map(t => String(t || '').trim()).filter(Boolean))];
            } else {
              const next = (doc.tags || []).filter(t => !removeSet.has(t));
              for (const t of toAdd) {
                const clean = String(t || '').trim();
                if (clean && !next.includes(clean)) next.push(clean);
              }
              doc.tags = next;
            }
            tagsById[id] = [...doc.tags];
            updated += 1;
          }
          return {ok:true, updated, skipped:list.length - updated, tags_by_id:tagsById};
        },
        batch_clear_doubts:(ids)=>{
          const list = Array.isArray(ids) ? ids : [];
          const updatedIds = [];
          for (const id of list) {
            const doc = docs.find(d => d.task_id === id);
            if (!doc) continue;
            doc.verify_verdict = 'pass';
            doc.verify_issue_count = 0;
            updatedIds.push(id);
          }
          return {ok:true, updated:updatedIds.length, stripped:0, skipped:0, updated_ids:updatedIds};
        },
        get_reader:()=>({ok:true,tab:'final',path:'C:\\fixture\\docs\\final.md',text:'# 从声音到文字\n\n## 先留下原话\n\n每一个例子都值得留下。**不改变原意**，也是整理的起点。\n\n## 给文字呼吸的空间\n\n分段、小标题与适当的重点，让长文更容易阅读。'}),
        play_media:()=>({ok:true}),
        save_settings:changes=>{Object.assign(settings,changes);return {...settings};},
        browser_status:()=>({ok:true,running:true,configured:true,extension_dir:'C:\\Programs\\FoilPage\\browser-extension',pairing_active:false,pairing_remaining_seconds:0,pairing_version:1,connected_clients:1}),
        begin_browser_pairing:()=>({ok:true,seconds:120,pairing_version:1}),
        pick_and_import:importReply, pick_folder_and_import:importReply,
        import_files:importReply,
        download_from_url:()=>({ok:true}),
        system_notify:()=>({ok:true}),
        get_models:()=>[],
        cache_status:()=>({ok:true,cleanable_bytes:0,model_bytes:0}),
        cleanup_cache:()=>({ok:true,freed_bytes:0,removed:[]}),
        get_storage_overview:()=>({
          ok:true,
          downloads:{bytes:0,count:0,managed_count:0,managed_bytes:0,video_bytes:0,audio_bytes:0,transcribed_count:0,transcribed_bytes:0},
          output:{bytes:0,count:0},video_compat:{bytes:0,count:0},video_covers:{bytes:0,count:0},
          webview_cache:{bytes:0,count:0},temp_and_logs:{bytes:0,count:0},logs:{bytes:0,count:0},
          database:{bytes:0,main_bytes:0,wal_bytes:0,reclaimable_bytes:0},models:{bytes:0,count:0},
          missing_videos_count:0,failed_tasks_count:0,empty_shell_jobs_count:0,
          total_app_data_bytes:0,reclaimable_now_bytes:0,disk_free_bytes:0,disk_total_bytes:0,
          delete_to_recycle_bin:settings.delete_to_recycle_bin!==false,last_auto_cleanup:{},
        }),
        list_cleanup_candidates:(kind='videos')=>({
          ok:true,kind,items:[],total:0,all_count:0,total_bytes:0,matched_bytes:0,
          missing_count:0,empty_shell_count:0,delete_to_recycle_bin:settings.delete_to_recycle_bin!==false,
        }),
        slim_storage:()=>({ok:true,freed_bytes:0,breakdown:{},db_before:0,db_after:0,db_freed:0,removed_missing_videos:0,removed_orphans:0,removed_failed_tasks:0,removed_empty_shells:0,skipped_locked:0,warnings:[]}),
        get_auto_cleanup_preview:()=>({ok:true,enabled:false,total_items:0,total_bytes:0,videos:{count:0,bytes:0,samples:[]},cache:{count:0,bytes:0},orphans:{count:0,bytes:0},documents:{count:0,bytes:0,samples:[]},last_run:{}}),
        run_auto_cleanup_now:()=>({ok:true,enabled:false,ran:false,freed_bytes:0,removed_videos:0,removed_cache_files:0,removed_orphans:0,removed_documents:0}),
        delete_task_videos:ids=>({ok:true,removed:Array.isArray(ids)?ids.slice():[],skipped:0,freed_bytes:0,tasks}),
        clean_failed_tasks:()=>({ok:true,removed:0,removed_jobs:0,removed_downloads:0,tasks}),
        clean_empty_shell_jobs:()=>({ok:true,removed:0,tasks}),
        get_subscription_status:()=>({hosted_agent_ready:options.orderReview ? false : window.__fixtureHostedReady ?? options.hostedReady === true,hosted_agent_reason:'托管模型尚未配置',active:false,plan_id:'free',plan:null,monthly_agent_units:0,max_concurrency:1,credit_balance:options.orderReview ? 500 : 0,agent_usage_remaining:0,order_review:{paused:options.orderReview===true,paused_orders:options.orderReview?1:0},entitlements:['transcribe','byok_agent','local_batch'],...options.subscriptionStatus}),
        get_trial_state:()=>({ok:true,active:true,days_left:5,started_at:'2026-09-21T00:00:00+00:00',expires_at:'2026-10-06T00:00:00+00:00',tampered:false}),
        get_software_access:()=>options.softwareAccess || {ok:true,status:'trial',allowed:true,trial_days:15,days_left:5,trial_expires_at:'2026-10-06T00:00:00+00:00',unlocked:false,price:'9.90',currency:'CNY',source:'signed_license'},
        create_software_unlock_order:()=>({ok:false,error:'测试不会创建真实解锁订单'}),
        get_subscription_plans:()=>[
          {id:'standard',name:'标准版',tier:1,audience:'个人高频用户',price:'¥19.8/月',annual_price:'¥190.08/年',monthly_agent_units:500,max_concurrency:2,unit_label:'积分',quota_note:'标准模型整理正文，每 2,000 个输入字符计 1 积分，不足 2,000 按 2,000 计。标题优化每条另计 1 积分。其他模型按所选倍率计算。',quota_examples:[['一分钟口播','≈400 字','1 积分'],['十分钟视频','≈3,500 字','2 积分'],['一小时长视频','14,000 字','7 积分']],description:'托管 Agent 500 积分/次，视觉校对与批量整理',features:['本地转写与自带密钥整理','500 积分/次，可重复购买','字幕视觉校对','批量整理任务','2 路并发转写'],entitlements:['transcribe','byok_agent','local_batch','hosted_agent','visual_proofread','batch_organize']},
          {id:'advanced',name:'专业版',tier:2,audience:'内容生产者',price:'¥49.8/月',annual_price:'¥766.08/年',monthly_agent_units:2000,max_concurrency:4,unit_label:'积分',quota_note:'标准模型整理正文，每 2,000 个输入字符计 1 积分，不足 2,000 按 2,000 计。标题优化每条另计 1 积分。其他模型按所选倍率计算。',quota_examples:[['一分钟口播','≈400 字','1 积分'],['十分钟视频','≈3,500 字','2 积分'],['一小时长视频','14,000 字','7 积分']],description:'托管 Agent 2,000 积分/次，支持4路并发转写',features:['包含标准版全部权益','2,000 积分/次，可重复购买','4 路并发转写'],entitlements:['transcribe','byok_agent','local_batch','hosted_agent','visual_proofread','batch_organize','export_enhanced','priority_support']},
        ],
      };
  if (options.settings) Object.assign(settings,options.settings);
  if (options.firstRun) settings.onboarding_completed_version = '';
  if (options.theme) settings.theme = options.theme;
  if (options.scale) settings.font_scale = options.scale;
  if (options.checkoutUrl) settings.subscription_checkout_url = options.checkoutUrl;
  if (options.paymentServer) settings.subscription_server_url = options.paymentServer;
  if (options.loggedIn) { settings.account_login_token = 'login-fixture'; settings.account_display_name = options.displayName || options.settings?.account_display_name || '微信用户'; settings.account_user_id = 'u-fixture'; }
  window.__fixtureCalls = [];
  window.__fixtureCallArgs = [];
  const setupModels = () => options.modelItems ? options.modelItems.map(item => ({...item})) : [
    { name:'tiny', size_label:'75 MB', description:'快速试用', verified:false, installed:false, ready:false, reason:'未下载', bytes_on_disk:0 },
    { name:'small', size_label:'488 MB', description:'日常转写', verified:!!options.installed, installed:!!options.installed, ready:!!options.installed, reason:options.installed?'':'未下载', bytes_on_disk:0 },
  ];
  const setupCheckPayload = () => ({ ok: true,
    cuda: {available:true, device_count:1, compute_types:['float16']},
    vram_mb: 8192, free_bytes: 20e9, cache_root: 'C:\\fixture\\hf',
    settings: { whisper_model: settings.whisper_model || (options.installed ? 'small' : 'tiny'), device:'cuda', hf_endpoint:'https://hf-mirror.com', model_dir:'', download_dir:settings.download_dir },
    rows: [
      {key:'gpu',label:'GPU / CUDA',status:'ok',value:'NVIDIA CUDA（1 台）',hint:''},
      {key:'vram',label:'显存',status:'info',value:'8 GB',hint:''},
      {key:'disk',label:'磁盘剩余',status:'ok',value:'18.6 GB',hint:''},
      {key:'mirror',label:'下载镜像',status:'ok',value:'https://hf-mirror.com',hint:''},
      {key:'cache_dir',label:'缓存目录',status:'ok',value:'C:\\fixture\\hf',hint:''},
      {key:'default_model',label:'默认模型',status:options.installed?'ok':'warn',value:options.installed?'small（已安装）':'tiny（未下载）',hint:options.installed?'':'转写前需先下载默认模型，或切到已安装的档位'},
    ],
    models: setupModels(),
    tiers: [
      {name:'tiny',tier:1,tier_label:'极速',verdict:'ready',detail:'GPU 可直接运行',recommended:false},
      {name:'small',tier:3,tier_label:'均衡',verdict:'ready',detail:'GPU 可直接运行',recommended:true},
    ],
    fixes: options.pendingFixes ? [{key:'mirror',label:'补默认下载镜像 https://hf-mirror.com',action:'set_endpoint'}] : [],
    download: {name:'',message:'',progress:null,error:''},
  });
  let contractRequest = 0;
  let setupRequest = 0;
  let managedLogin = false;
  let buyerVerified = options.buyerVerified === true;
  let buyerStopped = false;
  let buyerPollCount = 0;
  let accountDevices = options.deviceIds ? [...options.deviceIds] : ['device-fixture', 'device-old'];
  const deviceView = () => ({ok:true, user_id:settings.account_user_id || 'u-fixture',buyer_verified:buyerVerified,
    credit_balance:options.orderReview ? 500 : 0,order_review:{paused:options.orderReview===true,paused_orders:options.orderReview?1:0},
    devices:[...accountDevices], max_devices:2,
    current_device_id:managedLogin ? 'device-new' : 'device-fixture', device_management_only:managedLogin,
    device_details:accountDevices.map(id=>({device_id:id,first_seen:'2026-10-01T00:00:00+00:00'}))});
  Object.assign(window.__MOCK__, {
    get_models: async () => {
      if (options.modelDelay) await new Promise(resolve => setTimeout(resolve, options.modelDelay));
      return { ok: true, free_bytes: 20e9, models: setupModels() };
    },
    get_setup_check: async () => {
      const reply = options.setupReplies?.[setupRequest++];
      const snapshot = setupCheckPayload();
      const delay = reply?.delay ?? options.modelDelay;
      if (delay) await new Promise(resolve => setTimeout(resolve, delay));
      return reply?.value ? {...snapshot, ...reply.value} : snapshot;
    },
    apply_setup_fixes: async () => Object.assign(setupCheckPayload(), {applied: []}),
    download_model: async () => {
      if(options.downloadDelay) await new Promise(resolve=>setTimeout(resolve,options.downloadDelay));
      return {ok:false,error:'测试不会下载模型'};
    },
    pick_setting_dir: async () => {
      if(options.pickerDelay) await new Promise(resolve=>setTimeout(resolve,options.pickerDelay));
      if(options.pickerCancel) return {ok:false,cancelled:true};
      if(options.pickerFail) return {ok:false,error:'目录保存失败'};
      settings.download_dir=options.pickDirectory || 'C:\\fixture\\downloads-new';
      return {ok:true,settings:{...settings}};
    },
    delete_model: () => ({ok:false}),
    open_dir: () => ({ok:true}),
    batch_agent_translate: () => ({ok:false,error:'测试不会调用模型'}),
    distill_text: async (id, mode = 'essence', targetChars = 0) => ({ok: true, started: true, run_id: 'a'.repeat(24), task_id: id, mode, target_chars: targetChars}),
    get_distill_status: () => ({running: false, status: '', has_distill: false}),
    verify_transcript_text: async (id) => ({ok: true, started: true, run_id: 'b'.repeat(24), task_id: id}),
    get_verify_status: () => ({running: false, status: '', verdict: '', score: 0, summary: '', issues: []}),
    resolve_verify_issue: async (id, _idx = -1, action = 'dismiss') => ({
      ok: true, task_id: id, verify_status: 'done', verify_verdict: 'pass', verify_score: 95,
      verify_summary: '所有核验存疑项均已确认处理完毕。', verify_issues: [], issue_count: 0,
      ...(action === 'apply' ? {replaced_count: 1} : {}),
    }),
    strip_doubt_section: async (id) => ({
      ok: true, task_id: id, removed: false, text: '', revision: 'rev-strip', has_doubt_section: false,
    }),
    record_document_open: async (id) => {
      const counts = (window.__fixtureOpenCounts ||= {});
      counts[id] = (counts[id] || 0) + 1;
      return {ok: true, task_id: id, open_count: counts[id]};
    },
    batch_transcribe_videos: (ids = []) => ({ok: ids.length > 0, created: ids.map(id => 'job:' + id), skipped: 0, failed: 0, tasks: [], message: `已加入转写队列 ${ids.length} 条`}),
    batch_delete_videos: (ids = []) => {
      const set = new Set(ids);
      videoItems = videoItems.filter(item => !set.has(item.id));
      return {ok: ids.length > 0, removed: ids.length, skipped: 0, errors: [], items: structuredClone(videoItems), tasks: []};
    },
    export_documents_zip: (_ids, destPath) => ({ok: true, path: destPath || 'C:\\fixture\\foilpage-docs.zip', count: 1}),
    download_and_launch_update: () => ({ok: true, path: 'C:\\Temp\\FoilPage-Setup.exe', verified: true}),
    get_subscription_contract: async () => {
      const reply = options.contractReplies?.[contractRequest++];
      if (reply) {
        if (reply.delay) await new Promise(resolve => setTimeout(resolve, reply.delay));
        return reply.value;
      }
      if (options.contractDelay) await new Promise(resolve => setTimeout(resolve, options.contractDelay));
      if (options.contractThrows) throw new Error('fixture service unavailable');
      if (window.__fixtureContractOverride) return window.__fixtureContractOverride;
      const defaultCatalog = ['standard', 'advanced'].map((id, index) => ({
        id, status:'ready', purchasable:true,
        // Deliberately differ from legacy client prices to expose accidental fallback.
        offers:[
          {period:'month',months:1,credits:index ? 5000 : 500,amount:index ? '47.50' : '23.80',currency:'CNY',price:index ? '¥47.5/月' : '¥23.8/月',status:'ready',purchasable:true},
          {period:'year',months:12,credits:index ? 60000 : 6000,amount:index ? '510.00' : '259.00',currency:'CNY',price:index ? '¥510/年' : '¥259/年',status:'ready',purchasable:true},
        ],
      }));
      return {
        checkout_ready: !!(options.checkoutUrl || options.serviceReady) && options.serviceBlocked !== true && !options.serviceOffline,
        available_plans: options.availablePlans || ['standard', 'advanced'],
        configuration_ready: !!options.serviceReady && !options.serviceOffline,
        public_catalog: options.serviceOffline ? [] : (options.publicCatalog === undefined
          ? ((options.checkoutUrl || options.serviceReady) ? defaultCatalog : []) : options.publicCatalog),
        login_methods: options.serviceOffline ? {} : (options.loginMethods || {
          wechat: !!options.paymentServer && !options.loginUnavailable,
          google: !!options.paymentServer && !options.loginUnavailable,
          email: !!options.paymentServer && !options.emailUnavailable,
        }),
        buyer_verification: {required:options.buyerRequired === true,configured:options.buyerConfigured === true,provider:'afdian'},
        payments: {redeem:options.paymentsEnabled !== false},
        manual_payments: options.manualPayments || {configured:false,enabled:false,provider:'alipay_personal',catalog:[]},
        alipay_payments: options.alipayPayments || {configured:false,enabled:false,processing_enabled:false,provider:'alipay_page_pay',catalog:[]},
        gates: options.serviceBlocked ? ['爱发电方案未配置'] : ['真实登录和订单验收'],
      };
    },
    check_subscription_service: () => window.__MOCK__.get_subscription_contract(),
    get_alipay_payment_config: () => options.alipayPaymentConfig || {ok:true,...(options.alipayPayments || {
        configured:false,enabled:false,processing_enabled:false,provider:'alipay_page_pay',catalog:[],
      })},
    get_manual_payment_config: () => options.manualPaymentConfig || {ok:false,error:'人工确认尚未配置'},
    list_manual_payment_requests: () => ({ok:true,requests:options.manualRequests || []}),
    create_manual_payment_request: () => ({ok:false,error:'测试不会创建真实付款'}),
    submit_manual_payment_request: () => ({ok:false,error:'测试不会提交真实交易'}),
    get_manual_payment_request: () => ({ok:false,error:'测试不会读取真实支付申请'}),
    cancel_manual_payment_request: () => ({ok:false,error:'测试不会撤销真实支付申请'}),
    refresh_subscription: () => {
      if(options.refreshInvalid) {
        settings.account_login_token=''; settings.account_display_name=''; settings.account_user_id='';
        settings.account_access={required:true,allowed:false,expires_at:null,reason:'login_required',revision:(settings.account_access?.revision||0)+1};
        return {ok:false,error:'登录已失效，请重新登录'};
      }
      return {ok:true};
    },
    begin_subscription: async () => {
      if (options.checkoutDelay) await new Promise(resolve => setTimeout(resolve, options.checkoutDelay));
      return {ok:false};
    },
    wechat_login_start: () => options.loginUnavailable
      ? {ok:false, error:'微信登录未配置（需 WECHAT_APP_ID/WECHAT_APP_SECRET/服务端公网地址）'}
      : {ok:true, login_token:'login-fixture', auth_url:'https://open.weixin.qq.com/connect/qrconnect?appid=x'},
    email_login_start: async () => {
      if (options.emailDelay) await new Promise(resolve => setTimeout(resolve, options.emailDelay));
      return options.emailFail ? {ok:false, error:'验证码暂时无法发送',retry_after:options.emailRetryAfter}
        : {ok:true, dev_code:'123456', hint:'DEV 模式',resend_after_seconds:options.emailResendAfter ?? 60};
    },
    email_login_verify: async () => {
      if (options.emailDelay) await new Promise(resolve => setTimeout(resolve, options.emailDelay));
      if (options.deviceLimit) {managedLogin=true;return {ok:false,status:'device_limit',account:deviceView()};}
      if (!options.emailFail) {settings.account_login_token='login-email-fixture';settings.account_display_name='fixture用户';settings.account_user_id='u-email';settings.account_access={required:true,allowed:true,expires_at:Math.floor(Date.now()/1000)+3600,reason:'verified',revision:(settings.account_access?.revision||0)+1};}
      return options.emailFail ? {ok:false, error:'验证码不正确'}
        : {ok:true, login_token:'login-email-fixture', license_token:'', account:{user_id:'u-email', display_name:'fixture用户', active:true, plan_id:'standard', credit_balance:500, expires_at:'2026-10-26T00:00:00+00:00', identities:['email'], devices:['device-fixture'], trial:{active:false, days_left:0}}};
    },
    google_login_start: () => options.loginUnavailable
      ? {ok:false, error:'Google 登录未配置'}
      : {ok:true, login_token:'login-google-fixture', auth_url:'https://accounts.google.com/o/oauth2/v2/auth?client_id=x'},
    google_login_cancel:()=>({ok:true,status:'cancelled'}),
    web_login_start:()=>({ok:true,status:'pending',expires_in_seconds:600}),
    web_login_reopen:()=>({ok:true}),
    web_login_cancel:()=>({ok:true}),
    web_login_poll:()=>{
      if(options.webLoginPending)return{ok:true,status:'pending'};
      settings.account_login_token='web-authorized-fixture';settings.account_user_id='u-fixture';settings.account_display_name='网页账户';
      settings.account_access={required:true,allowed:true,expires_at:Math.floor(Date.now()/1000)+86400,reason:'verified',revision:(settings.account_access?.revision||0)+1};
      return{ok:true,status:'ok'};
    },
    wechat_login_poll: () => {
      if(options.loginUnavailable)return {ok:false,status:'invalid'};
      settings.account_login_token='verified-provider-session';settings.account_display_name='微信用户';settings.account_user_id='u-fixture';
      settings.account_access={required:true,allowed:true,expires_at:Math.floor(Date.now()/1000)+3600,reason:'verified',revision:(settings.account_access?.revision||0)+1};
      return {ok:true,status:'ok',login_token:settings.account_login_token,license_token:'',account:{user_id:'u-fixture',display_name:'微信用户',active:true,plan_id:'standard',credit_balance:500,expires_at:'2026-10-26T00:00:00+00:00',identities:['wechat'],devices:['device-fixture'],trial:{active:false,days_left:0}}};
    },
    account_logout: () => {
      if (options.logoutFail) return {ok:false,error:'退出暂时失败'};
      settings.account_login_token = '';
      settings.account_display_name = '';
      settings.account_access={required:true,allowed:false,expires_at:null,reason:'login_required',revision:(settings.account_access?.revision||0)+1};
      return {ok:true};
    },
    update_account_profile: async (displayName, avatar = null) => {
      if (options.profileDelay) await new Promise(resolve=>setTimeout(resolve, options.profileDelay));
      if (options.profileFail) return {ok:false,error:'资料保存失败'};
      if (!settings.account_login_token) return {ok:false,error:'请先登录'};
      settings.account_display_name = displayName;
      if (avatar !== null) settings.account_avatar = avatar;
      return {ok:true,account:{display_name:settings.account_display_name,avatar:settings.account_avatar || ''}};
    },
    get_account_devices: async () => {
      if (options.devicesDelay) await new Promise(resolve=>setTimeout(resolve,options.devicesDelay));
      return options.devicesFail ? {ok:false,error:'设备服务暂时不可达'} : deviceView();
    },
    unbind_account_device: async id => {
      if (options.devicesDelay) await new Promise(resolve=>setTimeout(resolve,options.devicesDelay));
      if (options.unbindFail) return {ok:false,error:'设备解绑失败'};
      accountDevices=accountDevices.filter(value=>value!==id);
      const local=id==='device-fixture' && !managedLogin;
      if (local) {settings.account_login_token='';settings.account_display_name='';settings.account_user_id='';}
      return {...deviceView(),current_device_unbound:local};
    },
    complete_account_login: () => {
      if (accountDevices.length>=2) return {ok:false,error:'设备数量已达上限'};
      managedLogin=false;accountDevices.push('device-new');
      settings.account_login_token='login-device-new';settings.account_display_name='设备用户';settings.account_user_id='u-new';
      return {ok:true,login_token:'login-device-new',account:{display_name:'设备用户',user_id:'u-new'}};
    },
    cancel_account_login: () => {managedLogin=false;return {ok:true};},
    buyer_verification_start: () => {buyerStopped=false;buyerPollCount=0;return options.buyerStartFail
      ? {ok:false,error:'买家验证未配置'} : {ok:true,status:'pending'};},
    buyer_verification_poll: async () => {
      if(options.buyerPollDelay) await new Promise(resolve=>setTimeout(resolve,options.buyerPollDelay));
      if(options.buyerPollFail) return {ok:false,status:'error',error:'买家验证未完成'};
      if(buyerStopped || buyerPollCount++ < (options.buyerPendingPolls || 0)) return {ok:true,status:'pending'};
      buyerVerified=true;return {ok:true,status:'verified',buyer_verified:true,account:deviceView()};
    },
    buyer_verification_stop: () => {buyerStopped=true;return {ok:true,status:'cancelled'};},
    redeem_subscription_order: async () => {
      if (options.redeemDelay) await new Promise(resolve=>setTimeout(resolve,options.redeemDelay));
      if (options.redeemAccount && !options.redeemFail) {
        settings.account_login_token='redeem-session-fixture';settings.account_display_name='兑换用户';settings.account_user_id='u-redeem';
      }
      return options.redeemFail
      ? {ok:false, error:'该订单已绑定其他设备'}
      : {ok:true, repeated:false, active:true, plan_id:'standard', plan:null, expires_at:'2026-10-26T00:00:00+00:00', credit_balance:500, monthly_agent_units:500, agent_usage_remaining:500, agent_usage_period:'2026-09', agent_usage_used:0, entitlements:['transcribe','byok_agent','local_batch','hosted_agent']};
    },
  });
  for (const key of Object.keys(window.__MOCK__)) {
    const fn = window.__MOCK__[key];
    window.__MOCK__[key] = (...args) => { window.__fixtureCalls.push(key); window.__fixtureCallArgs.push([key, ...args]); return fn(...args); };
  }
};
