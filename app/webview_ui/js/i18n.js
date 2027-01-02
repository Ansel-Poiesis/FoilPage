// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* Interface localization only. User titles, tags, prompts, inputs and documents
 * are never translated. Detailed legal/source documents retain their own language. */
'use strict';
window.I18n = (() => {
  const en = new Map(Object.entries({
    '双击正文留白':'Double-click reader margin',
    "本轮待核对":"Pending",
    "AI 重整":"AI refinement",
    "返回阅读":"Back to reading",
    "撤销上一步":"Undo last",
    "核对原文":"Review passage",
    "暂跳过":"Skip",
    "保留原文":"Keep text",
    "手动修改":"Edit manually",
    "采纳建议":"Apply suggestion",
    "保存并继续":"Save and continue",
    "待核对文稿":"Review list",
    "本轮已核对完":"Review complete",
    "只记录本轮处理进度，原核验标记保留。":"Review progress applies to this session. Original flags remain.",
    "未找到唯一对应的原句，请手动核对。":"The quoted text could not be matched uniquely. Check the draft manually.",
    "核验摘句":"Flagged quote",
    "核验建议":"Suggestion",
    "仅供核对，当前文稿不可编辑。":"Read-only document.",
    "缺少可定位的原句，请核对全文。":"No matching passage. Review the document.",
    "仅显示部分文稿，暂不可编辑。":"This is a preview. Editing is unavailable.",
    "文稿已更新，请重新读取后再核对。":"Document changed. Reload it to continue.",
    "正在保存，请稍候。":"Saving. Please wait.",
    "文稿已更新，未撤销之前的修改。":"Document changed. The previous edit was not undone.",
    "未能撤销修改":"Could not undo the edit",
    "已保留原文":"Original text kept",
    "修改已保存":"Edit saved",
    "已撤销上一步":"Last step undone",
    "返回核对":"Back to review",
    "未能读取文稿":"Could not load document",
    "查找操作":"Find a command",
    "搜索操作或跳转页面":"Search commands or pages",
    "没有匹配的操作":"No matching commands",
    "专注阅读":"Focus reading",
    "退出专注阅读":"Exit focus",
    "取消编辑":"Cancel editing",
    "选段":"Selection",
    "重试/重新转写":"Retry / retranscribe",
    "取消选择":"Deselect",
    "批量整理":"Refine selection",
    "失败/取消":"Failed / canceled",
    "仅删除所选任务对应的托管原视频，保留文稿":"Delete only managed videos for these tasks and keep documents",
    "仅删除所选任务生成的文稿，保留视频与记录":"Delete documents for these tasks and keep videos and records",
    "删除所选任务及相关文件（快捷键 Delete）":"Delete selected tasks and related files (Delete)",
    "FoilPage 扩展":"FoilPage extension",
    "请粘贴视频链接":"Paste a video link",
    "粘贴 B 站、YouTube、X 或抖音链接":"Paste a Bilibili, YouTube, X or Douyin link",
    "默认画质可在设置的数据页调整":"Change default quality under Settings → Data",
    "抖音链接识别失败时，可从浏览器视频页直接添加。":"If the Douyin link is not recognized, add it from the video page in your browser.",
    "留空自动获取标题":"Leave blank to use the original title",
    "可选多个文件，自动去重，原文件保留在原位置。":"Choose multiple files. Duplicates are skipped and original files stay in place.",
    "加入队列后，可在任务页查看转写进度。":"Follow transcription progress in Tasks.",
    "配对后可在 B 站、抖音、YouTube 和 X 视频页下载或转写。":"After pairing, download or transcribe from Bilibili, Douyin, YouTube and X video pages.",
    "正在提交…":"Submitting…",
    "复制路径":"Copy path",
    "点击扩展完成配对":"Finish pairing in the extension",
    "加载本地扩展（只需一次）":"Load the local extension once",
    "固定扩展目录":"Extension folder",
    "进入任务 →":"Go to Tasks →",
    "下一步 →":"Next →",
    "列表视图":"List view","按日期":"By date","按主题":"By topic","日期未知":"Unknown date",
    "尚未点开":"Unopened","更新于":"Updated",
    "已筛选":"Filtered",
    "筛选":"Filter",
    "标签与排序":"Tags and sort",
    "批量操作":"Batch actions",
    "摘录":"Clips",
    "探索":"Explore",
    "核对存疑文稿":"Review flagged drafts",
    "仅提炼选中文字":"Process selected text only",
    "提炼全文":"Distill full draft",
    "请重新选择要提炼的文字":"Select text to distill",
    "退出核对":"Exit review",
    "更多":"More",
    '查看存疑文稿并选择重整范围':'Review flagged documents and choose which to refine',
    '多选':'Select',
    '当前文稿操作':'Document actions',
    '管理文本库':'Library actions',
    '任务详情':'Task details',
    '阅读':'Read',
    '字号预览':'Type preview','声音笔记':'Sound notes','雨停了，檐下还有水声。':'The rain has stopped. Water still drips from the eaves.',
    '试听失败':'Sound preview failed','选择成功提示音':'Choose a success sound','试听成功提示音':'Preview the success sound',
    '选择失败提示音':'Choose a failure sound','试听失败提示音':'Preview the failure sound',
    '准备':'Setup','任务':'Tasks','视频':'Videos','文本库':'Library','常见问题':'Help',
    '原声回听':'Original audio', '点击原话或时间码回听':'Click the transcript or a timestamp to listen.',
    '回听时间码附近的原声':'Listen around this timestamp', '回听标注片段':'Listen to this clip',
    '重听':'Replay', '前扩 3 秒':'Start 3s earlier', '后扩 3 秒':'End 3s later', '停止回听':'Stop',
    '复制原话':'Copy quote', '已复制原话与出处':'Quote and source copied',
    '正在读取原声…':'Loading audio…', '正在回听':'Playing', '回听结束':'Finished',
    '缺少可用的转写时间轴，暂不能逐句回听。':'There are no reliable timestamps for this transcript.',
    '正文与时间轴不一致，已关闭逐句回听。':'The transcript no longer matches the timestamps. Playback is unavailable.',
    '未找到原始媒体，重新关联后可回听。':'Relink the missing source media to listen.',
    '原始媒体已改变，无法确认对应片段。':'The source media changed. This clip cannot be verified.',
    '时间码超出原始媒体范围。':'This timestamp is outside the source media.',
    '正在处理其他片段，请稍后再听。':'Other clips are loading. Try again shortly.',
    '无法播放这段原声，请检查源文件。':'Cannot play this clip. Check the source file.',
    '通过网页登录':'Sign in on the web','恢复登录':'Restore sign-in',
    '正在通过浏览器登录…':'Signing in through your browser…','正在验证…':'Verifying…',
    '登录已失效，请重新登录':'Your session has expired. Sign in again.',
    '暂时无法恢复登录，请重试':'Unable to restore sign-in. Try again.',
    '订阅':'Subscription','使用与订阅':'Usage & subscription','设置':'Settings','工具':'Tools',
    '浏览器':'Browser','链接下载':'Download link','导入媒体':'Import media','界面':'Appearance',
    '识别':'Transcription','文本整理':'Text processing','Agent 控制':'Agent control','模型':'Models',
    '数据':'Data','启动':'Startup','关于':'About','外观':'Appearance','主题':'Theme',
    '界面语言':'Interface language','与转写识别语言独立':'Independent of the transcription language',
    '深色':'Dark','白岩':'Light (White Rock)','纸白':'Light (White Rock)',
    '暗夜德古拉 Dracula':'Dracula','东京夜 Tokyo Night':'Tokyo Night','诺德极夜 Nord':'Nord',
    '奶咖摩卡 Catppuccin Mocha':'Catppuccin Mocha','黄土复古 Gruvbox':'Gruvbox',
    '玫瑰松林 Rosé Pine':'Rosé Pine','拿铁 Catppuccin Latte':'Catppuccin Latte','诺德雪 Nord Light':'Nord Light',
    '背景':'Background','素面':'Plain','柔光':'Soft glow','细纹':'Texture','界面强调色':'Accent color',
    '绿色':'Green','玫瑰':'Rose','靛蓝':'Indigo','墨色':'Ink','界面字号':'Interface text size',
    '界面动效':'Animations','删除前确认':'Confirm before deleting','任务排序':'Task order',
    '最新在前':'Newest first','最早在前':'Oldest first','已保存':'Saved','设置已保存':'Settings saved',
    "松绿":"Pine green",
    "霞红":"Rose red",
    "建议：NVIDIA 独显且显存充足（≥ 4 GB）选 GPU；无独显或显存不足时选 CPU。":"Choose GPU if your NVIDIA graphics card has at least 4 GB of dedicated memory. Otherwise, choose CPU.",
    "英文":"English",
    "最大尝试次数":"Maximum attempts",
    "下载后自动转写":"Transcribe after downloading",
    "默认只下载不转写；纯视觉无文本的视频建议保持关闭，需要时可对单个任务手动转写":"Downloads run without transcription by default. For visual-only videos, leave this off. You can transcribe a task later.",
    "转写完成后删除视频":"Delete video after transcription",
    "转写成功后自动删除 FoilPage 下载的视频文件；手动导入的本地媒体不受影响。删除后无法再对原视频重新转写":"After a successful transcription, delete the video downloaded by FoilPage. Locally imported files are kept. Deleting the video prevents retranscription from the original.",
    "转写完成后删除过程文件":"Delete intermediate files after transcription",
    "转写成功后删除提取的中间音频与原始转写稿，只保留最终文本与元数据":"After a successful transcription, delete extracted audio and the raw transcript. Keep the final text and metadata.",
    "AI 整理正文":"Edit transcripts with AI",
    "AI 优化标题":"Refine titles with AI",
    "AI 调用方式":"AI connection",
    "FoilPage 托管（积分）":"FoilPage hosted (credits)",
    "自带密钥（BYOK）":"Use your own key (BYOK)",
    "复制给 Agent":"Copy for agent",
    "托管服务":"Hosted service",
    "托管已就绪":"Hosted service ready",
    "检查服务":"Check service",
    "托管模型":"Hosted model",
    "按积分计费的托管整理模型":"Hosted editing model billed in credits",
    "默认（服务端仅此模型）":"Default (only model available)",
    "默认（服务端推荐）":"Default (recommended)",
    "默认策略":"Default strategy",
    "自动分类":"Auto-classify",
    "情感文案":"Emotional copy",
    "咨询":"Consultation",
    "知识科普":"Educational content",
    "启用字幕视觉校对":"Verify subtitles against video frames",
    "托管目前仅支持文本；视觉核对需切换到自带密钥":"The hosted service supports text only. Use your own key to verify video frames.",
    "整理完成后删除视频":"Delete video after editing",
    "标题模型与规则":"Title model and rules",
    "标题模型":"Title model",
    "托管使用服务端模型；此项仅对自带密钥生效":"The hosted service chooses its model. This setting applies when using your own key.",
    "标题 skill":"Title skill",
    "内置 concise-accurate-title：准确、简洁、无引流措辞，可追加要求":"The built-in concise-accurate-title skill produces accurate, concise titles without promotional wording. You can add your own rules.",
    "同步到任务标题":"Use the refined title in the task list",
    "将优化后的标题同步到任务列表；关闭标题生成时保留原标题":"Update the task list with the refined title. Turning off title generation keeps the original title.",
    "自带密钥模型与连接设置":"Model and connection for your own key",
    "切换预设自动填入接口与模型；MiMo/OpenAI 可读取视频帧字幕辅助纠错":"Choosing a preset fills in the endpoint and model. MiMo and OpenAI can use on-screen subtitles to correct transcription errors.",
    "模型温度":"Model temperature",
    "高级参数，与整理力度无关":"An advanced sampling setting. Editing intensity is controlled separately.",
    "超时（秒）":"Timeout (seconds)",
    "视觉模型":"Vision model",
    "留空跟随主模型":"Leave blank to follow the main model",
    "留空跟随主模型；多模态主模型（如 deepseek-flash、mimo-v2.6-flash）自动启用，纯文本模型可另填同厂商视觉模型":"Leave blank to follow the main model. Multimodal models (such as deepseek-flash or mimo-v2.6-flash) work automatically; text-only models can specify a same-provider vision model.",
    "视觉帧数":"Video frame limit",
    "每条任务最多发送的字幕候选帧，越高越容易覆盖字幕变化":"Maximum subtitle frames sent per task. A higher limit captures more subtitle changes.",
    "自定义 Agent":"Custom agents",
    "＋ 添加自定义 Agent":"＋ Add custom agent",
    "阅读配置指南":"Read setup guide",
    "复制配置指南给 Agent":"Copy setup guide for agent",
    "检查托管服务":"Check hosted service",
    "可追加命名要求，如保留关键专名、优先使用对象与核心问题":"Add naming rules, such as keeping proper names or emphasizing the subject and its central question.",
    "标题附加规则":"Additional title rules",
    "发现视频帧字幕时，优先用画面核对含糊词；无法确认时保留原词并记入文末存疑清单":"Use on-screen subtitles to check ambiguous words. Keep the original wording and list uncertain terms under the doubts section at the end.",
    "deepseek-flash 托管档支持画面核对；默认档为纯文本，此开关不生效":"Hosted deepseek-flash supports on-screen caption checks; the default hosted model is text-only and ignores this toggle.",
    "留空使用整理模型；每条转写额外请求一次":"Leave blank to use the editing model. Title generation adds one request per transcript.",
    "模型与连接设置":"Model and connection",
    "连接 Agent":"Connect an agent",
    "启用本地 API":"Enable local API",
    "监听端口":"Listening port",
    "完整 MCP":"Full-access MCP",
    "只读 MCP":"Read-only MCP",
    "控制状态":"Control status",
    "Agent 模型已启用":"Agent model enabled",
    "最近保存":"Last saved",
    "尚无保存记录":"No saves yet",
    "最近活动":"Recent activity",
    "尚无 Agent 活动":"No agent activity yet",
    "推理引擎":"Inference engine",
    "运行状态":"Runtime status",
    "转写模型":"Transcription model",
    "模型缓存":"Model cache",
    "未设置":"Not set",
    "Hugging Face 镜像":"Hugging Face mirror",
    "模型库":"Model library",
    "下载完成后即可选择模型。":"Models become available after download.",
    "下载建议":"Download tips",
    "下载建议：small（488 MB）日常够用；medium/large-v3 体积大、耗时久，建议网络稳定时下载，并优先在「Hugging Face 镜像」填入 hf-mirror.com 加速。下载中断后重试会从断点继续。":"For everyday use, small (488 MB) is sufficient. Download larger models such as medium or large-v3 on a stable connection. To speed up downloads, enter hf-mirror.com under Hugging Face mirror. Retrying resumes an interrupted download.",
    "缓存盘剩余空间":"Free space on cache drive",
    "目录":"Folders",
    "Chrome 下载目录":"Chrome download folder",
    "视频读取":"Video sources",
    "默认目录":"Default folder",
    "读取子目录":"Include subfolders",
    "额外目录":"Additional folders",
    "添加目录":"Add folder",
    "仅读取默认下载目录":"Only the default download folder is included",
    "失败记录清理":"Failed task cleanup",
    "保留天数":"Days to keep",
    "0 为关闭；只清理无正文、无文件的空失败记录":"Set to 0 to turn off cleanup. Only failed tasks with no text or files are removed.",
    "检查间隔（小时）":"Check interval (hours)",
    "下载封面":"Download cover images",
    "下载视频时同步保存平台封面，任务列表与详情显示缩略图；封面获取失败不影响下载":"Save cover images with downloaded videos to show thumbnails in the task list and details. Downloads continue if the cover is unavailable.",
    "下载限速（KiB/s）":"Download speed limit (KiB/s)",
    "等待浏览器超时（分钟）":"Browser timeout (minutes)",
    "默认等待 120 分钟，超时后任务标记为失败，可重试。视频地址可能更早失效。":"By default, a task waiting for the browser times out after 120 minutes and can be retried. Video URLs may expire sooner.",
    "最低空闲空间（GiB）":"Minimum free space (GiB)",
    "网络策略":"Network routing",
    "B 站/抖音直连最稳（VPN 用户常见 412/无法解析的根因）；YouTube 等境外内容需要代理时可切换":"Direct connections work best for Bilibili and Douyin. A VPN can cause 412 errors or link resolution failures. Switch to a proxy for sites such as YouTube when needed.",
    "自动（国内直连，境外走系统代理）":"Automatic (direct in China, system proxy elsewhere)",
    "全部直连（忽略系统代理）":"Direct connections only",
    "全部走系统代理":"Use system proxy for all sites",
    "自定义代理（全部走指定地址）":"Use custom proxy for all sites",
    "代理地址":"Proxy address",
    "SOCKS 仅对 yt-dlp 通道生效；抖音 CDN 直提通道会自动直连":"SOCKS applies only to yt-dlp. Direct Douyin CDN downloads bypass the proxy.",
    "队列节奏":"Queue timing",
    "轮询间隔（秒）":"Polling interval (seconds)",
    "心跳间隔（秒）":"Heartbeat interval (seconds)",
    "租约超时（秒）":"Lease timeout (seconds)",
    "数据自检与备份":"Data checks and backups",
    "运行数据自检":"Run data check",
    "未发现可清理的残留文件。":"No files available for cleanup.",
    "默认勾选范围":"Default cleanup selection",
    "每次数据自检后预选符合范围的项目，可在清理前调整。":"These items are preselected after each data check. Change the selection before cleanup.",
    "清理残留前确认":"Confirm before cleaning up",
    "关闭后，点击「清理所选」直接清理已勾选的项目。":"When off, Clean up selected removes checked items immediately.",
    "转写残留":"Transcription leftovers",
    "下载残留":"Download leftovers",
    "两类残留":"Both types",
    "不预选":"None",
    "取消全选":"Deselect all",
    "清理所选":"Clean up selected",
    "正在清理…":"Cleaning up…",
    "已选 {count} 项":"Selected: {count}",
    "已将 {count} 条超时任务标记为可重试":"Timed-out tasks marked for retry: {count}",
    "永久删除选中的 {count} 项残留？FoilPage 会在删除前重新核对文件。":"Permanently delete the selected items ({count})? FoilPage will recheck each file before deleting it.",
    "部分文件未被清理，请重新自检后重试":"Some files could not be removed. Run the data check and try again.",
    "导出备份":"Export backup",
    "导入备份":"Import backup",
    "导出诊断包":"Export diagnostics",
    "缓存清理":"Clear cache",
    "清理转写/下载中断遗留的临时文件与轮转日志（正常使用可随时清理）；模型缓存为已下载的完整模型，删除后需重新下载。":"Temporary files from interrupted jobs and rotated logs can be cleared at any time. Clearing the model cache removes complete models and requires downloading them again.",
    "无法读取缓存状态":"Cache status unavailable",
    "http://127.0.0.1:7890（仅「自定义代理」模式使用）":"http://127.0.0.1:7890 (custom proxy only)",
    "启动与托盘":"Startup and tray",
    "开机静默启动":"Start silently at sign-in",
    "启动时唤起工程 CI 服务":"Start the project CI service on launch",
    "本机装有 CI Runner 服务时自动拉起（开发机功能）":"Start the CI Runner service if it is installed on this development machine.",
    "关闭窗口后驻留托盘":"Keep running in the tray when the window closes",
    "任务完成通知":"Task notifications",
    "下载、转写完成或失败时提醒":"Notify when downloads or transcriptions finish or fail",
    "通知检查":"Notification test",
    "Windows 免打扰可能隐藏系统提醒":"Windows Do Not Disturb may hide notifications",
    "测试通知":"Test notification",
    "启动应用时运行 Worker":"Start the worker when FoilPage opens",
    "自动恢复转写服务":"Automatically recover the transcription service",
    "产品":"Product",
    "更新":"Updates",
    "暂无新通知":"No new notifications",
    "新手引导":"Getting started",
    "重新阅读新手引导":"View getting started guide",
    "反馈与诊断":"Feedback and diagnostics",
    "反馈渠道":"Contact",
    "邮箱 aachuan@foxmail.com，QQ 2029774968；遇到问题或建议都欢迎":"Send questions and suggestions to aachuan@foxmail.com or QQ 2029774968.",
    "复制邮箱":"Copy email",
    "复制 QQ":"Copy QQ number",
    "邮件反馈":"Email feedback",
    "诊断包":"Diagnostics",
    "前往导出":"Go to export",
    "运行时摘要":"Runtime overview",
    "任务总数":"Total tasks",
    "应用":"Application",
    "退出":"Quit",
    "退出 FoilPage":"Quit FoilPage",
    "@玩家川行出品":"Created by @玩家川行",
    "刷新通知":"Refresh notifications",
    "托管暂未开放，请检查服务配置":"Hosted access is unavailable. Check the service configuration.",
    "暂时无法连接托管服务":"Cannot connect to the hosted service",
    "正在检查托管服务…":"Checking hosted service…",
    "尚无可用模型":"No models available",
    "检查缓存目录，或在准备页下载模型":"Check the cache folder or download a model in Setup.",
    "正在读取模型状态…":"Loading model status…",
    "重试读取模型":"Retry loading models",
    "下载中…":"Downloading…",
    "准备中…":"Preparing…",
    "连接您的 Agent":"Connect your agent",
    "复制 MCP 配置":"Copy MCP configuration",
    "可管理内容、模型与转写提示词，并控制任务":"Manage content, models, transcription prompts and tasks",
    "仅查询任务、文稿与配置":"Read tasks, transcripts and configuration",
    "请先安装包含 Agent 控制程序的新版 FoilPage":"Install a newer version of FoilPage that includes agent controls.",
    "配置读取失败":"Could not load configuration",
    "Agent 模型未启用":"Agent model disabled",
    "暂时无法读取":"Temporarily unavailable",
    "运行中":"Running",
    "已停止":"Stopped",
    "正在读取缓存状态…":"Loading cache status…",
    "临时文件与日志":"Temporary files and logs",
    "清理":"Clean up",
    "未完成":"Incomplete",
    "前往下载":"Go to download",
    "检查中…":"Checking…",
    "未收到保存确认，请重试":"Save was not confirmed. Try again.",
    "未收到密钥清空确认，请重试":"Key removal was not confirmed. Try again.",
    "旧 API Key 已清空，请重新填写":"The previous API key was removed. Enter a new key.",
    "设置已更新，当前输入已保留。":"Settings changed. Your current input has been kept.",
    "更新显示":"Show updated settings",
    "目录保存失败":"Could not save folder",
    "目录已更新":"Folder updated",
    "无法打开":"Unable to open",
    "尝试次数需为 1-20":"Enter between 1 and 20 attempts.",
    "待复制的配置指南":"Setup guide to copy",
    "配置指南已复制":"Setup guide copied",
    "复制未完成，请在指南中选择复制":"Copy did not complete. Select the text in the guide and copy it.",
    "配置指南暂时无法读取，请重试":"Cannot load the setup guide. Try again.",
    "Agent 配置与修复指南":"Agent setup and troubleshooting",
    "复制这份指南给 Agent":"Copy this guide for your agent",
    "已切换服务商，旧 API Key 已清空，请重新填写":"Provider changed. Enter a new API key.",
    "已切换为自定义服务商":"Switched to custom provider",
    "创造性需在 0-2 之间":"Enter a temperature from 0 to 2.",
    "超时需至少 5 秒":"Enter a timeout of at least 5 seconds.",
    "视觉帧数需为 1-12":"Enter a frame limit from 1 to 12.",
    "自定义 Agent 名称":"Custom agent name",
    "启用自定义 Agent":"Enable custom agent",
    "系统提示词":"System prompt",
    "自定义 Agent 系统提示词":"Custom agent system prompt",
    "定义这个 Agent 的行为与输出要求":"Describe how the agent should behave and what it should produce.",
    "自定义 Agent 模型":"Custom agent model",
    "模型（留空跟随默认）":"Model (blank uses default)",
    "创造性（留空跟随默认）":"Temperature (blank uses default)",
    "自定义 Agent 创造性":"Custom agent temperature",
    "未收到操作确认":"Action was not confirmed",
    "Worker 已启动":"Worker started",
    "无法读取模型状态，请重试":"Could not load model status. Try again.",
    "无法读取模型状态":"Could not load model status",
    "删除失败":"Deletion failed",
    "模型下载失败":"Model download failed",
    "未知":"Unknown",
    "数据自检失败，请重试":"Data check failed. Try again.",
    "未发现孤儿产物。":"No files without a matching task.",
    "孤儿产物（无任务记录，可安全清理）：":"Files without a matching task (safe to remove):",
    "清理失败，请重试":"Cleanup failed. Try again.",
    "文件未被清理，请重新自检后重试":"The file was not removed. Run the check again and retry.",
    "已清理":"Cleaned up",
    "转写/下载中断遗留与日志轮转备份：无":"No interrupted-job files or rotated logs",
    "已下载的转写模型，删除后需重新下载：无":"No downloaded transcription models",
    "确定清理临时缓存与轮转日志？不影响任何任务记录与文本产物。":"Clear temporary files and rotated logs? Tasks and transcripts will be kept.",
    "没有可清理的缓存":"No cache to clear",
    "清理失败":"Cleanup failed",
    "全部删除":"Delete all",
    "本地 API 设置已保存":"Local API settings saved.",
    "MCP 配置已复制":"MCP configuration copied",
    "复制失败，请手动选择配置":"Copy failed. Select and copy the configuration manually.",
    "正在读取…":"Loading…",
    "请选择本机绝对路径":"Choose an absolute path on this computer.",
    "此目录已在读取范围内":"This folder is already included.",
    "最多添加 20 个目录":"You can add up to 20 folders.",
    "目录添加失败":"Could not add folder",
    "保留天数需为 0–3650 的整数":"Enter a whole number from 0 to 3650 days.",
    "检查间隔需为 1–720 的整数小时":"Enter a whole number from 1 to 720 hours.",
    "限速需为非负整数":"Enter a whole number of 0 or more.",
    "悬挂时限需为 5–1440 的整数分钟":"Enter a whole number from 5 to 1440 minutes.",
    "数值无效":"Invalid value",
    "代理地址需形如 http://127.0.0.1:7890 或 socks5://host:1080":"Enter a proxy address such as http://127.0.0.1:7890 or socks5://host:1080.",
    "轮询间隔需在 0.5-60 秒":"Enter a polling interval from 0.5 to 60 seconds.",
    "心跳间隔需至少 1 秒":"Enter a heartbeat interval of at least 1 second.",
    "租约超时需至少 10 秒":"Enter a lease timeout of at least 10 seconds.",
    "自检中…":"Checking…",
    "自检完成":"Data check complete",
    "自检失败":"Data check failed",
    "导出失败":"Export failed",
    "导入备份会覆盖当前设置与任务库，导入前会自动备份现状。确定继续？":"Importing a backup will replace your settings and tasks. FoilPage will first back up the current data. Continue?",
    "导入完成，请重启 FoilPage":"Import complete. Restart FoilPage.",
    "导入失败":"Import failed",
    "正在导出…":"Exporting…",
    "诊断包已导出":"Diagnostics exported",
    "诊断包导出失败，请重试":"Could not export diagnostics. Try again.",
    "未收到保存确认":"Save was not confirmed",
    "已注册开机自启":"Startup at sign-in enabled",
    "已取消开机自启":"Startup at sign-in disabled",
    "选择失败":"Selection failed",
    "提示音已更新":"Notification sound updated",
    "FoilPage（通知测试）":"FoilPage (notification test)",
    "完成下载或转写时，会在这里提醒你。":"Download and transcription notifications will appear here.",
    "已发送，若未显示请检查 Windows 通知设置":"Notification sent. If it does not appear, check Windows notification settings.",
    "系统通知暂不可用":"System notifications are unavailable",
    "查看更新":"View update",
    "暂时无法打开更新页面":"Cannot open the update page",
    "无法连接更新服务":"Cannot reach the update service",
    "已复制邮箱 aachuan@foxmail.com":"Copied aachuan@foxmail.com",
    "已复制 QQ 2029774968":"Copied QQ number 2029774968",
    '保存':'Save','保存修改':'Save changes','取消':'Cancel','关闭':'Close','确定':'Confirm',
    '打开':'Open','更改':'Change','选择':'Select','重试':'Retry','刷新':'Refresh','复制':'Copy',
    '复制成功':'Copied','已复制':'Copied','返回':'Back','删除':'Delete','移除':'Remove',
    '全选':'Select all','清空':'Clear','搜索':'Search','全部':'All','全部任务':'All tasks',
    '进行中':'In progress','已完成':'Completed','失败':'Failed','已失败':'Failed','等待中':'Queued',
    '等待':'Waiting','暂停':'Pause','继续':'Resume','开始':'Start','处理中':'Processing',
    '暂无任务':'No tasks yet','暂无文本':'No documents yet','暂无文稿':'No documents yet',
    '搜索文本':'Search documents','搜索任务':'Search tasks','搜索视频':'Search videos',
    '按标签筛选':'Filter by tag','全部标签':'All tags','文本列表':'Documents','清空文本筛选':'Clear document filters',
    '当前文稿不在筛选结果中':'Current document is outside filtered results',
    '搜索全文、标题或标签':'Search text, titles or tags','清空搜索词':'Clear search',
    '原声时间轴':'Transcript cues','字幕原句（只读）':'Subtitle text (read only)',
    '复制时间轴原句':'Copy transcript text','已复制时间轴原句':'Transcript text copied',
    '正文未定位，请重新搜索':'Passage not found. Search again.',
    '上一匹配':'Previous hit','下一匹配':'Next hit','关闭定位':'Dismiss match',
    '切换可用性筛选即可查看其他视频。':'Switch availability filter to view other videos.',
    '查看全部视频':'Show all videos','视频可用性':'Video availability','可播放':'Playable','位置待恢复':'Missing files',
    '添加内容':'Add content','添加方式':'Add method','粘贴链接下载':'Download from link',
    '粘贴 B 站、YouTube、X 或抖音链接（Ctrl+Enter 快速提交）':'Paste a Bilibili, YouTube, X, or Douyin link (Ctrl+Enter to submit)',
    '选择本机视频或录音文件加入转写队列；原媒体保留在原位置。':'Choose local video or audio files to add to the transcription queue. Original files stay where they are.',
    '想直接在视频页一键采集？':'Want one-click capture directly on video pages?',
    '导入本地音视频':'Import local media','粘贴链接':'Paste link','导入本地媒体':'Import local media',
    '加入任务':'Add to queue','前往浏览器配对':'Pair browser','文稿排序':'Sort documents',
    '最近更新':'Newest first','最早更新':'Oldest first','仅原始转写':'Transcript only',
    '没有找到文本':'No matching documents','还没有文稿':'No documents yet','清除筛选':'Clear filters',
    '重新读取':'Reload','重新加载':'Reload','正在查找文稿':'Searching documents','读取文本失败':'Unable to read documents',
    '读取文本列表失败':'Unable to load the document list','读取失败，显示上次结果':'Load failed. Showing previous results.',
    '拖动调整宽度':'Drag to resize','返回文本列表':'Back to documents','整理稿':'Edited draft',
    '原稿':'Transcript','源文件':'Source file','标签':'Tags','标签：':'Tags: ',
    '原始转写':'Transcript','仅有整理稿':'Edited draft only','仅有原始转写':'Transcript only',
    '文稿列表':'Documents','文稿列表宽度':'Document list width','返回任务':'Back to Tasks','返回视频':'Back to Videos',
    '返回文本库':'Back to Library',
    '拖动或按左右方向键调宽，双击恢复':'Drag or use the arrow keys to resize. Double-click to reset.',
    '来源':'Source','没有记录源文件':'No source file recorded','源文件已移动或不可用':'The source file was moved or is unavailable',
    '任务已归档或移除':'Task archived or removed','正在读取文本':'Loading document',
    '对照改动':'Compare changes','退出对照':'Exit comparison','对照原稿与整理稿':'Compare the transcript and the edited draft',
    '对照读取失败':'Unable to load comparison','上一处':'Previous change','下一处':'Next change',
    '显示相同段落':'Show unchanged paragraphs','仅看改动':'Changes only','两版相同':'Unchanged',
    '复制整理稿':'Copy edited draft','复制原始转写':'Copy transcript','复制译文':'Copy translation',
    '导出转写字幕…':'Export transcript subtitles…','导出转写字幕':'Export transcript subtitles',
    '导出 SRT（通用字幕）':'Export SRT subtitles','导出 VTT（Web 字幕）':'Export WebVTT subtitles',
    '这篇文稿没有转写时间轴，重新转写后可导出字幕':'This document has no subtitle timeline. Transcribe it again to export subtitles.',
    '字幕已导出':'Subtitles exported','在资源管理器中显示':'Show in File Explorer',
    '正在保存':'Saving','未保存':'Unsaved','未改动':'Unchanged',
    '待核对版本':'Review version','修改尚未写入，可以重试':'Changes were not written. You can try again.',
    '保存结果待确认，请查看当前稿件':'The save result is unknown. Check the current document.',
    '复制草稿':'Copy draft','查看最新稿':'View latest','最新稿件':'Latest version',
    '当前草稿已保留。回到编辑器合并后再保存。':'Your draft is kept. Return to the editor and merge the changes before saving.',
    '暂时无法读取完整的最新稿，草稿仍在':'The full latest version is unavailable. Your draft is still here.',
    '返回编辑并合并':'Return and merge','请合并所需改动后保存':'Merge the changes you need, then save.',
    '请先保存或取消当前文稿的修改':'Save or cancel changes to this document first.',
    '添加标签':'Add tag','编辑标签':'Edit tags','复制全文':'Copy all text','复制文本':'Copy text',
    '当前显示部分文稿':'Showing part of the document','展开完整文稿':'Load full document','复制可见部分':'Copy visible text',
    '定位完整文稿':'Locate full document','已复制可见部分':'Visible text copied',
    '关闭通知':'Dismiss notification','查看文稿':'Open document','查看任务':'Open task','查看视频':'Open videos',
    '下载成功':'Downloaded','下载失败':'Download failed','转写成功':'Transcribed','转写失败':'Transcription failed',
    '正文与标题转写成功':'Text and title ready','正文转写成功':'Text ready','标题转写成功':'Title ready',
    'AI 提炼与改写':'AI Distill & Rewrite','提取精华':'Extract Essence','按字数重写':'Rewrite to Length','微调重跑':'Refine & Rerun','复制纯文本':'Copy plain text',
    '核验转写':'Verify transcript','重新核验':'Re-verify','正在核验转写…':'Verifying transcript…','已核验：准确':'Verified: Accurate','核验存疑':'Needs review','核验异常（建议复核）':'Issues found (review needed)','建议复核':'Review needed','低置信度':'Low confidence','收起':'Hide',
    '下载完成系统提醒':'Desktop alert on download','转写完成系统提醒':'Desktop alert on transcription','二次改写、翻译与核验提醒':'Desktop alert on rewrite/verify','启用转写二次核验':'Auto-verify transcriptions',
    '默认下载画质':'Default download quality','下载画质':'Download quality','原画最高（YouTube 开放 2K/4K）':'Best available (up to 2K/4K on YouTube)','1080p 优先（MP4 兼容）':'1080p preferred (MP4 compatible)','720p 省流':'720p data saver','480p 轻量':'480p compact','仅下载音频':'Audio only','去拉丝修复（导出副本）':'Deinterlace copy (fix combing)','去横纹修复（导出副本）':'De-comb copy (remove stripes)','正在去横纹…':'De-combing…','去横纹中…':'De-combing…','去横纹':'De-comb','切换去横纹播放':'Toggle de-comb playback','导出副本':'Export copy','导出中…':'Exporting…','画面修复':'Video repair','打开画面修复面板':'Open video repair panel','画质与声音':'Picture & audio','画面几何':'Geometry','HDR 转 SDR':'HDR to SDR','裁去黑边':'Crop black bars','单边声道修复':'Fix one-sided audio','音量增强':'Boost quiet audio','已检出':'Detected','旋转 90°':'Rotate 90°','旋转 180°':'Rotate 180°','旋转 270°':'Rotate 270°','左右镜像':'Flip horizontal','画面比例':'Aspect ratio','原始比例':'Original','重置':'Reset','导出修复副本':'Export repaired copy','修复中…':'Repairing…','正在修复…':'Repairing…','HDR 泛白':'HDR washed out','单边声道':'One-sided audio','音量偏小':'Quiet audio','检测到黑边':'Black bars','已去横纹':'De-combed','已转 SDR':'Converted to SDR','已裁黑边':'Bars cropped','已修音频':'Audio repaired','已调画面':'Geometry adjusted','已修复':'Repaired','原片已折叠':'Original folded','收起原片':'Hide original','收起旧版本':'Hide older versions','原片':'Original','已折叠的旧版本':'Folded older versions','检测到视频黑边':'Black bars detected','检测到 HDR 画面泛白':'HDR washout detected','检测到单边声道静音':'One-sided silent audio detected','检测到视频音量偏小':'Low audio volume detected','一键音频修复':'Fix audio','一键画质修复（导出副本）':'Auto repair copy','视频画质体检与修复':'Video health check & repair','下载或导入视频后自动检测横纹、HDR 泛白、黑边与单声道/音量过小；正常视频跳过无损耗，自动导出仅针对确定性硬伤并始终保留原片':'Automatically check videos for combing, HDR washout, black bars, and one-sided or quiet audio; clean videos are skipped losslessly, and auto-export applies only to deterministic defects while keeping originals','检出硬伤时自动导出修复副本（横纹/HDR/音频）':'Auto-export copy on hard defects (combing/HDR/audio)','仅自动检测并提示（播放器可一键修复）':'Detect and notify only (one-click preview in player)','正在生成修复预览，请稍候…':'Preparing repaired preview…','检测到画质问题，正在准备修复预览…':'Issue detected, preparing repaired preview…','正在裁剪黑边预览，请稍候…':'Cropping black bars preview…','正在检测画面黑边…':'Detecting black bars…','当前视频未检测到明显黑边':'No significant black bars detected','正在生成 HDR 转 SDR 预览，请稍候…':'Preparing HDR to SDR preview…','正在生成双声道修复预览…':'Preparing dual-channel audio preview…','正在生成音量增强预览…':'Preparing loudness-boosted preview…','修复预览暂时不可用，已切回原画面':'Repaired preview unavailable, switched back to original','已开始视频修复，完成后将自动加入视频库并通知你':'Video repair started. The repaired copy will appear in Videos when ready.','暂时无法启动视频修复，请重试':'Unable to start video repair. Please try again.','导出修复后的 MP4 副本（保留原视频）':'Export repaired MP4 copy (keeps original)','导出无横纹 MP4 副本（保留原视频）':'Export a de-combed MP4 copy (keeps original)','检测到横纹':'Stripes detected','检测到视频横纹':'Horizontal combing detected','开启去横纹':'Enable de-comb','正在生成去横纹预览，请稍候…':'Preparing de-combed preview…','检测到横纹，正在准备去横纹预览…':'Stripes detected, preparing de-combed preview…','正在切回兼容原画面…':'Switching back to original stream…','去横纹预览暂时不可用，已切回原画面':'De-combed preview unavailable, switched back to original','已开启强力去横纹预览（点击切回原画面）':'Rescaled de-comb preview active (click to switch back)','已开启去横纹预览（点击切回原画面）':'De-comb preview active (click to switch back)','开启去横纹实时预览（不改动原视频）':'Enable live de-comb preview (original untouched)','已开始去横纹修复，完成后将自动加入视频库并通知你':'De-combing started. The repaired copy will be added to Videos when ready.','暂时无法启动去横纹修复，请重试':'Unable to start de-combing. Please try again.','视频横纹检测与修复':'Video combing detection & repair','下载或导入视频后自动检测隔行拉丝与缩放横纹；正常视频直接跳过无损耗，修复始终导出副本保留原片':'Automatically check downloaded or imported videos for interlacing and rescaled horizontal stripes; clean videos are skipped losslessly, and repairs always export a copy keeping the original','检出横纹时自动导出修复副本':'Auto-export repaired copy when detected','仅自动检测并提示（播放器可一键去横纹）':'Detect and notify only (one-click preview in player)','仅手动触发（关闭自动检测）':'Manual only (disable auto-detection)',
    '无法定位文稿文件':'Unable to locate the document file',
    '复制格式':'Copy format','复制全部 Markdown':'Copy all Markdown','复制全文为纯文本':'Copy all as plain text',
    '复制译文为纯文本':'Copy translation as plain text','复制失败':'Copy failed','已复制选中文字':'Selection copied',
    '译文已复制':'Translation copied','Markdown 已复制':'Markdown copied','纯文本已复制（已去除 Markdown 符号）':'Plain text copied',
    '复制选中文字':'Copy selection','编辑':'Edit','编辑正文':'Edit document','导出':'Export',
    '导出文本':'Export text','打开文件位置':'Open file location','打开文件夹':'Open folder',
    '删除文稿':'Delete document','删除文本':'Delete document','删除此文本':'Delete document',
    '操作':'Actions','文本操作':'Document actions','关联内容':'Related items','确认删除':'Confirm deletion',
    '播放源文件':'Play source media','定位源文件':'Show source file','源文件无法播放':'Unable to play the source file',
    '复制 Markdown 地址':'Copy Markdown path','复制视频地址':'Copy video path',
    'Markdown 地址已复制':'Markdown path copied','视频地址已复制':'Video path copied',
    '重新转写…':'Transcribe again…','翻译…':'Translate…',
    '仅删除文稿':'Delete document only','删除文稿和下载视频':'Delete document and downloaded video',
    '删除文件并移除任务':'Delete files and remove task','文稿已删除':'Document deleted',
    '文件已删除，任务记录已保留':'Files deleted. Task record kept.',
    '任务及相关文件已删除':'Task and related files deleted',
    '原稿、整理稿、译文和转写过程文件将删除。视频和任务记录保留。':'The transcript, edited draft, translation, and intermediate files will be deleted. The video and task record will be kept.',
    '文稿、任务生成文件及未被其他任务使用的 FoilPage 下载视频将删除。任务记录和手动导入的源文件保留。':'The document and generated files will be deleted, along with videos downloaded by FoilPage that no other task uses. The task record and imported source file will be kept.',
    '任务记录、文稿、任务生成文件及未被其他任务使用的 FoilPage 下载视频将删除。手动导入的源文件保留。':'The task record, document, and generated files will be deleted, along with videos downloaded by FoilPage that no other task uses. The imported source file will be kept.',
    '删除未完成，请检查文件是否被占用后重试':'Deletion did not finish. Close any apps using the files and try again.',
    '保存文稿':'Save document','放弃修改':'Discard changes','撤销':'Undo','重做':'Redo',
    '选择一篇文本开始阅读':'Select a document to start reading','未找到匹配的文本':'No matching documents',
    '下载':'Download','下载中':'Downloading','正在下载':'Downloading','下载完成':'Downloaded',
    '转写':'Transcribe','转写中':'Transcribing','正在转写':'Transcribing','整理':'Refine',
    '转写完成':'Transcription complete','在文本库阅读':'Read in Library','在视频库定位':'Find in Videos',
    '定位媒体文件':'Show media file','定位文稿文件':'Show document file','文件不存在':'File not found',
    '媒体文件尚未生成或已移除':'The media file has not been created or was removed',
    '正在打开…':'Opening…','无法打开，请重试':'Unable to open. Try again.',
    '整理中':'Refining','优化标题':'Improve title','已归档':'Archived','归档':'Archive',
    '取消归档':'Unarchive','重新转写':'Transcribe again','重新整理':'Refine again',
    '本地转写':'Local transcription','链接':'Link','文件':'File','本地文件':'Local file',
    '已加入任务':'Added to tasks','粘贴视频链接':'Paste a video link','视频链接':'Video link',
    '已保存链接，配对浏览器连接后自动继续。':'Link saved. Download will resume when your paired browser connects.',
    '已保存链接，本地服务恢复后自动继续。':'Link saved. Download will resume when the local service returns.',
    '查看或取消任务':'View or cancel task',
    '请粘贴视频页链接，临时媒体地址不能保存':'Paste the video page link. Temporary media links cannot be saved.',
    '开始下载':'Start download','下载并转写':'Download & transcribe','添加任务':'Add task',
    '导入文件':'Import files','选择文件':'Choose files','选择文件夹':'Choose folder',
    '拖入文件或点击选择':'Drop files here or click to choose','批量导入':'Import multiple files',
    '扫描目录':'Scan folder','扫描':'Scan','停止扫描':'Stop scan','自动扫描':'Automatic scan',
    '已下载视频':'Downloaded videos','播放':'Play','播放视频':'Play video','重新下载':'Download again',
    '取消扫描':'Cancel scan','正在取消…':'Cancelling…','正在取消视频扫描':'Cancelling the video scan',
    '取消视频扫描':'Cancel video scan','正在取消扫描':'Cancelling video scan',
    '扫描已取消，已登记的视频保留':'Scan cancelled; indexed videos were kept',
    '正在停止扫描，已登记的视频会保留':'Stopping the scan; indexed videos will be kept',
    '无法取消扫描':'Unable to cancel the scan','无法取消扫描，请重试':'Unable to cancel the scan. Try again.',
    '移除记录':'Remove entry','删除视频':'Delete video','视频已删除':'Video deleted',
    '登录':'Sign in','退出登录':'Sign out','邮箱':'Email','邮箱地址':'Email address',
    '验证码':'Verification code','发送验证码':'Send code','验证并登录':'Verify & sign in',
    '验证':'Verify','账户':'Account','账户信息':'Account','昵称':'Display name','头像':'Avatar',
    '登录状态':'Sign-in status','已登录':'Signed in','未登录':'Not signed in',
    '配置登录服务':'Set up sign-in','登录 FoilPage':'Sign in to FoilPage','邮箱登录':'Sign in with email','进入任务':'Go to Tasks',
    '登录服务尚未配置（可直接使用游客模式）':'Sign-in is unavailable. You can continue as a guest.',
    '等待浏览器配对':'Not paired','正在检查配对…':'Checking…',
    '在扩展页开启右上角「开发者模式」，将打开的':'Enable Developer mode and drag the',
    '文件夹直接拖进扩展页（或点「加载已解压的扩展」并':'folder onto the extensions page. You can also choose “Load unpacked” and press',
    '粘贴路径）。':'to paste the path.',
    '点击下方「允许连接」，再点击浏览器右上角 FoilPage 图标 → 点击「连接 FoilPage」。':'Choose Allow connection, then open the FoilPage extension and select Connect FoilPage.',
    '环境检测':'Environment','模型下载':'Models','检查环境':'Check environment',
    '重新检查':'Check again','一键配置环境':'Configure environment','下载模型':'Download model',
    '默认模型':'Default model','识别模型':'Transcription model','识别语言':'Transcription language',
    '运行设备':'Compute device','设备':'Device','自动':'Auto','自动检测':'Auto-detect',
    '中文':'Chinese','英语':'English','日语':'Japanese','韩语':'Korean','已安装':'Installed',
    '未安装':'Not installed','正在下载模型':'Downloading model','安装 GPU 加速包':'Install GPU pack',
    '模型目录':'Model folder','模型缓存目录':'Model cache folder','下载目录':'Download folder',
    '视频保存目录':'Video folder','输出目录':'Output folder','保存目录':'Save folder',
    '数据目录':'Data folder','数据库':'Database','数据库路径':'Database path','浏览器下载目录':'Browser download folder',
    '打开数据目录':'Open data folder','清理缓存':'Clear cache','备份':'Backup','恢复':'Restore',
    '启动时运行':'Run at startup','开机启动':'Launch at sign-in','关闭时驻留托盘':'Close to tray',
    '任务通知':'Task notifications','转写完成通知':'Notify when transcription completes',
    'Worker 运行中':'Worker running','Worker 已停止':'Worker stopped','启动 Worker':'Start worker',
    '停止 Worker':'Stop worker','重启 Worker':'Restart worker','空闲':'Idle',
    '正文整理':'Draft refinement','标题优化':'Title refinement','启用正文整理':'Enable draft refinement',
    '启用标题优化':'Enable title refinement','自带 API':'Bring your own API','托管云端':'Hosted cloud',
    '服务商':'Provider','接口地址':'API endpoint','模型名称':'Model name','连接测试':'Test connection',
    '小米 MiMo（推荐，支持视觉）':'Xiaomi MiMo (recommended, vision)','OpenAI（支持视觉）':'OpenAI (vision)','OpenRouter（支持视觉）':'OpenRouter (vision)','阿里云百炼':'Alibaba Bailian','智谱 GLM':'Zhipu GLM',
    'Kimi 月之暗面':'Moonshot Kimi','硅基流动':'SiliconFlow','火山方舟':'Volcengine Ark','自定义':'Custom',
    '基础积分':'base credits','倍积分':'x credits','轻快整理':'light touch','重型整理':'heavy duty',
    '忠实整理':'faithful cleanup','润色优化':'polish pass',
    '测试连接':'Test connection','连接成功':'Connected','连接失败':'Connection failed',
    '轻度':'Light','均衡':'Balanced','结构化':'Structured',
    '提示词':'Prompt','自定义提示词':'Custom prompt','提示词配置':'Prompt profiles',
    '转写提示词':'Transcription prompts','初始提示词':'Initial prompt','热词':'Hotwords',
    '服务连接':'Service connection','管理与帮助':'Manage & help','积分':'Credits','余额':'Balance',
    "账户操作":"Account actions",
    "积分已同步":"Credits synced",
    "同步未完成":"Sync incomplete",
    "暂时无法同步积分":"Unable to sync credits right now.",
    "请先连接服务":"Connect to the service first.",
    "连接暂不可用，请重试":"Connection unavailable. Try again.",
    "正在更新服务状态…":"Updating service status…",
    "正在连接服务…":"Connecting…",
    "请输入完整的卡密":"Enter the complete code.",
    "输入卡密兑换云端托管权益，原有积分余额保留。":"Redeem a code for hosted editing. Your existing balance is preserved.",
    "输入卡密":"Enter code",
    "兑换卡密":"Redeem code",
    "正在兑换…":"Redeeming…",
    "正在兑换卡密…":"Redeeming code…",
    "卡密已兑换生效":"Code activated.",
    "订单报价已变更，请联系支持":"The order terms changed. Contact support.",
    "订单复核状态同步未完成":"Order review sync is incomplete.",
    "支付已确认，积分同步未完成":"Payment confirmed. Credit sync is incomplete.",
    "订单响应无效，请重试":"Invalid order response. Try again.",
    "暂时无法连接支付服务，请重试":"Payment service unavailable. Try again.",
    "无法打开收银台，请重试":"Unable to open checkout. Try again.",
    "订单与所选套餐报价不一致，请重新确认":"The order differs from your selection. Check the quote again.",
    "收银台暂不可用，请稍后重试":"Checkout unavailable. Try again later.",
    "支付宝暂不可用":"Alipay unavailable.",
    "订单读取失败，请重新打开":"Unable to load orders. Reopen the window.",
    "所选套餐暂不可购买，请返回刷新报价":"This offer is unavailable. Go back and refresh.",
    "所选套餐报价已变更，请返回重新确认":"The quote changed. Go back and confirm the new amount.",
    "已有订单报价与所选套餐不同，请从订单记录确认":"A pending order has different terms. Check your order history.",
    "本地转写免费，不消耗云端积分。旧套餐的正文与拟题分别计费。自带密钥由服务商计费。":"Local transcription is free. Legacy plans bill for editing and titles separately. Your provider bills you for your own API key.",
    "云端积分":"Cloud credits",
    "查看订单":"View orders",
    "支付宝":"Alipay",
    "支付宝支付":"Pay with Alipay",
    "支付宝订单":"Alipay orders",
    "支付宝套餐":"Alipay offer",
    "新订单":"New order",
    "前往支付":"Continue to Alipay",
    "继续支付":"Resume payment",
    "检查到账":"Check payment",
    "同步积分":"Sync credits",
    "待支付":"Awaiting payment",
    "已支付":"Paid",
    "已到账":"Credited",
    "订单复核中":"Under review",
    "已关闭":"Closed",
    "购买暂未开放":"Purchases unavailable",
    "正在读取订单…":"Loading orders…",
    "已打开收银台":"Checkout opened",
    "正在检查到账…":"Checking payment…",
    "暂未到账":"Payment pending",
    "积分已到账":"Credits received",
    "托管已暂停，积分记录保留":"Hosted editing paused. Credits preserved.",
    "编辑资料":"Edit profile",
    "切换账户":"Switch account",
    "请先登录":"Sign in first",
    "支付前请确认用户服务协议；退款联系 QQ 2029774968。":"Review the terms before paying. Refunds via QQ 2029774968.",
    "购买与兑换前请阅读条款，卡密兑换保留原有积分余额。退款及反馈：QQ 2029774968":"Read the terms before purchasing or redeeming a code. Existing credits are preserved. Refunds and feedback via QQ 2029774968.",
    "FoilPage 用户服务协议":"FoilPage terms of service",
    "FoilPage 免责声明":"FoilPage disclaimer",
    "FoilPage 用户须知与数据说明":"FoilPage user and data notice",
    "订单权益正在复核，托管已暂停，积分记录保留，请联系支持":"Orders are under review. Hosted editing is paused and credits are preserved. Contact support.",
    "标题优化的计费规则":"Title charges",
    "确认并切换":"Confirm and switch",
    "确认并开启":"Confirm and enable",
    "云端积分用完了怎么办？":"What happens when I run out of credits?",
    "付费与权益":"Payments and benefits",
    "都有哪些付费项目？":"What costs money?",
    "积分是怎么消耗的？":"How are credits charged?",
    "很长的视频能直接整理吗？":"Can I edit long transcripts?",
    "积分和套餐有效期多久？":"When do credits and plans expire?",
    "付款后没到账？":"What if my payment is missing?",
    "退款政策？":"How do refunds work?",
    "卡密兑换是什么权益？":"What does a code provide?",
    "转写并发数是多少？":"How many tasks can run at once?",
    "原有转写稿会保留。可改用自带密钥整理，或在「订阅」页查看当前可购买的积分。到账后重新发起整理，无需重新转写。":"Your transcript stays on this device. Use your own API key or check Subscription for available credits. Once credited, rerun editing without transcribing again.",
    "只有云端托管整理需要 FoilPage 积分。轻量包与常用包均按次购买，不自动续费。价格和开放状态以「订阅」页为准。本地转写、文本库、摘录和探索免费。自带密钥由模型服务商计费。":"Only hosted editing uses FoilPage credits. Light and Regular packs are one-time purchases. Check Subscription for prices and availability. Local transcription, library, excerpts and exploration are free. Your provider bills you for your own API key.",
    "积分包按原稿每 200 字符扣 0.1 分，向上取整，每项最低 0.5 分。正文含首次拟题，3,500 字符扣 1.8 分，14,000 字符扣 7 分。单独拟题最多扣 1 分。核验单独计费，双稿最多按 7,500 字符，单稿最多按 9,000 字符。":"Packs charge 0.1 credit per 200 input characters, rounded up, with a minimum of 0.5 per step. Editing includes the first title. A 3,500-character draft costs 1.8 credits and a 14,000-character draft costs 7. A standalone title costs up to 1. Checks are billed separately for up to 7,500 characters for two drafts or 9,000 for one.",
    "长转写稿会分段整理。若超过单次上限，可改用自带密钥。已预扣的积分在任务确认失败后退回，状态未确定时请先等待同步。":"Long transcripts are processed in sections. Use your own API key if you exceed the per-task limit. Reserved credits are released after a confirmed failure. If the result is pending, wait for synchronization.",
    "积分包不过期，购买新包不会延长旧套餐。旧套餐有效且余额足够时，优先按原规则扣旧积分。否则整项从积分包扣除，两种余额不合并。旧套餐到期只冻结剩余旧积分。":"Pack credits never expire. Buying a pack does not extend a legacy plan. An active legacy plan covers a whole step at its original rate when possible. Otherwise the pack covers it in full. Balances do not combine. Expiry only freezes unused legacy credits.",
    "在「订阅」页查看支付宝订单，点击「检查到账」或「同步积分」，请勿重复付款。若仍未到账，请向 QQ 2029774968 提供订单号。切勿发送支付密码、验证码或 API 密钥。":"Open Alipay orders in Subscription and choose Check payment or Sync credits. Do not pay twice. If needed, provide the order number to support at QQ 2029774968. Never send passwords, verification codes or API keys.",
    "请向 QQ 2029774968 提供订单号申请人工复核。积分包按原单实付金额和未使用积分比例申请退款。旧套餐按原订单约定处理，法定消费者权利不受影响。":"Provide your order number to QQ 2029774968 for manual review. Pack refund requests are based on the unused share of the original amount paid. Legacy orders retain their original terms. Statutory rights are unaffected.",
    "在「订阅」页输入有效卡密。内测免扣生效期间，云端整理和拟题保留原有积分，仍受并发与服务限额约束。自带密钥的费用由模型服务商收取。":"Redeem your code in Subscription. During the beta waiver, hosted editing and title generation preserve your credits. Concurrency and service limits still apply. Your own provider bills you for API key use.",
    "轻量包和常用包均可同时执行两个托管任务。有效旧套餐保留原有并发权益。本地语音识别另有并发上限，自动模式最多同时识别 2 路。":"Both packs allow two concurrent hosted tasks. Active legacy plans retain their original limits. Local speech recognition has a separate limit of two simultaneous streams in automatic mode.",
    '购买积分':'Buy credits','卡密兑换':'Redeem card','卡密已生效':'Card active','内测卡':'Redeem card','兑换':'Redeem','订单':'Orders','设备管理':'Devices',
    '联系与支持':'Contact & support','重新打开浏览器':'Reopen browser','重试连接':'Retry connection',
    '以游客模式继续（仅本地）':'Continue as guest (local only)',
    '登录可使用云端 AI 整理与积分；仅使用本地转写、链接下载或自带密钥，可直接以游客模式使用。':'Sign in for hosted cloud editing and credits, or continue as a guest for local transcription, downloads, and BYOK.',
    '批量管理':'Batch select','完成批量管理':'Done','退出管理':'Done','全选当前':'Select all','批量转写':'Batch transcribe','批量删除':'Batch delete',
    '正在准备兼容画面，请稍候…':'Preparing compatible playback…','当前视频编码不兼容，正在准备兼容画面…':'Incompatible video codec detected; preparing compatible playback…',
    '视频暂时无法在内置播放器解码，可尝试用系统播放器打开':'Unable to decode in the built-in player. Try opening with your system player.',
    '未检测到可显示的视频画面，可尝试用系统播放器打开':'No displayable video track detected. Try opening with your system player.',
    '未检测到可显示的视频画面':'No displayable video track detected',
    '复制纯文本（去格式）':'Copy plain text','批量导出文稿 (.zip)…':'Export documents (.zip)…','批量导出文稿':'Export documents','选择保存位置':'Choose save location',
    '下载并安装':'Download & install','前往发行页':'Open release page','键盘快捷键':'Keyboard shortcuts','查看快捷键':'View shortcuts','随时按 ? 键也可唤起速查表':'Press ? anytime to open this reference',
    '清理全部失效记录':'Clear all missing records','重新定位文件…':'Locate file…','用系统播放器打开':'Open in system player','复制文件路径':'Copy file path','复制原视频链接':'Copy video link','打开原视频网页':'Open source page',
    '打开扩展页并复制路径':'Open extensions & copy path','连接 FoilPage':'Connect FoilPage',
    '标准版':'Standard','专业版':'Pro','月付':'30 days','年付':'360 days','本地使用':'Local processing',
    '安装浏览器扩展':'Install browser extension','浏览器扩展':'Browser extension',
    '打开扩展目录':'Open extension folder','允许连接':'Allow connection','已配对':'Paired',
    '未配对':'Not paired','连接状态':'Connection status','扩展状态':'Extension status',
    '一键配置':'Quick pairing','完整配置':'Full access','只读配置':'Read-only access',
    '复制配置':'Copy configuration','配置与修复指南':'Setup & repair guide','阅读指南':'Read guide',
    '版本':'Version','当前版本':'Current version','检查更新':'Check for updates',
    '通知与更新':'Notifications & updates','正式版':'Stable','测试版':'Preview','更新记录':'Release notes',
    '打开 GitHub':'Open GitHub','问题反馈':'Report an issue','使用指南':'User guide',
    '复制诊断信息':'Copy diagnostics','最小化':'Minimize','最大化':'Maximize','还原':'Restore',
    '关闭窗口':'Close window','FoilPage 标志':'FoilPage logo','切换侧栏':'Toggle sidebar',
    '文本版本':'Document version','译文视图':'Translation view','复制 Markdown':'Copy Markdown',
    '译文':'Translation','原文':'Original','替换原文':'Replace original','逐段对照':'Compare paragraphs','整页译文':'Full translation',
    '译文阅读方式':'Translation display mode','译自整理稿':'Translated from the edited draft','译自原始转写':'Translated from the transcript',
    '译文来源版本未知':'Translation source version unknown','缺少逐段对照数据，正在显示整页译文':'Paragraph pairs are unavailable. Showing the full translation.',
    '正在翻译，可继续阅读':'Translation in progress. You can keep reading.','暂不能确认翻译结果':'Translation status unavailable',
    '刷新翻译状态':'Refresh translation status','本次翻译失败，仍可查看上次译文':'Translation failed. The previous translation is still available.',
    '翻译失败':'Translation failed','重新翻译':'Translate again','翻译已完成':'Translation complete','查看译文':'View translation',
    '翻译已完成，译文文件不可用':'Translation finished, but the translation file is unavailable.',
    '首选阅读方式':'Preferred display mode','翻译已开始，完成后可在文稿中查看':'Translation started. View it from the document when complete.',
    '编辑 Markdown':'Edit Markdown','导出 Markdown':'Export Markdown','原文件':'Source file',
    '精简稿':'Distilled','AI 提炼/改写':'AI Distill / Rewrite','AI 提炼 / 按字数改写…':'AI Distill / Rewrite…','复制精简稿':'Copy distilled draft','查看精简稿':'View distilled draft','精简稿已生成':'Distilled draft ready','精华速读':'Key Takeaways',
    '删除当前文本':'Delete this document','打开 Markdown 文件位置':'Open document folder',
    '展开侧栏':'Expand sidebar','收起侧栏':'Collapse sidebar','帮助':'Help','下一步':'Next',
    '上一步':'Previous','完成':'Finish','跳过':'Skip','重新开始':'Start over',
    '保存失败':'Save failed','加载失败':'Could not load','请重试':'Please try again',
    '正在加载…':'Loading…','加载中…':'Loading…','未配置':'Not configured','已配置':'Configured',
    '启用':'Enable','禁用':'Disable','开启':'On','关闭自动扫描':'Disable automatic scan',
  }));
  en.set('跳到主要内容','Skip to main content');
  // Only the five bundled model options have fixed labels; service-supplied names and errors are left intact.
  const modelStates = [
    ['已就绪', 'ready'], ['未下载', 'not downloaded'], ['下载中', 'downloading'],
    ['正在检查', 'checking'], ['检查失败', 'check failed'],
    ['缓存不完整，请重新下载', 'incomplete cache, download again'],
  ];
  const bundledModels = [
    ['tiny', '75 MB', '快速验证', 'quick checks', '快速验证与短音频', 'quick checks and short audio'],
    ['base', '145 MB', '日常轻量', 'lightweight', '日常轻量转写', 'lightweight everyday transcription'],
    ['small', '488 MB', '质量速度平衡', 'balanced', '质量与速度平衡', 'balanced speed and quality'],
    ['medium', '1.5 GB', '更高中文质量', 'higher quality for Chinese', '更高中文质量', 'higher transcription quality for Chinese'],
    ['large-v3-turbo', '1.6 GB', '高速高准确', 'fast & high accuracy', '高准确率且速度更快', 'high accuracy with faster speed'],
    ['large-v3', '3 GB', '最高质量', 'highest quality', '最高质量，耗时较长', 'highest quality, slower transcription'],
  ];
  for (const [name, size, shortZh, shortEn, detailZh, detailEn] of bundledModels) {
    const label = `${name}（约 ${size}，${shortZh}）`;
    const labelEn = `${name} (about ${size}, ${shortEn})`;
    const description = `约 ${size}，${detailZh}`;
    const descriptionEn = `About ${size}, ${detailEn}`;
    en.set(label, labelEn);
    en.set(description, descriptionEn);
    en.set(`${name}（正在检查）`, `${name} (checking)`);
    en.set(`${name}（已就绪）`, `${name} (ready)`);
    for (const [state, stateEn] of modelStates) {
      en.set(`${name}（约 ${size}，${state}）`, `${name} (about ${size}, ${stateEn})`);
      en.set(`${label}（${state}）`, `${labelEn} (${stateEn})`);
      en.set(`${label.slice(0, -1)}，${state}）`, `${labelEn.slice(0, -1)}, ${stateEn})`);
      if (state === '未下载' || state === '缓存不完整，请重新下载') {
        en.set(`${description}（${state}）`, `${descriptionEn} (${stateEn})`);
      }
    }
  }
  const setupTierModels = [
    ['tiny', '极速档', 'turbo tier', '75 MB'],
    ['base', '轻量档', 'lightweight tier', '145 MB'],
    ['small', '均衡档', 'balanced tier', '488 MB'],
    ['medium', '进阶档', 'advanced tier', '1.5 GB'],
    ['large-v3-turbo', '高速旗舰档', 'turbo flagship', '1.6 GB'],
    ['large-v3', '旗舰档', 'flagship tier', '3 GB'],
  ];
  const setupModelStates = [
    ['下载中', 'downloading'],
    ['缓存不完整', 'incomplete cache'],
    ['未下载', 'not downloaded'],
  ];
  for (const [name, tierZh, tierEn, size] of setupTierModels) {
    en.set(`${name}（${tierZh}，约 ${size}）`, `${name} (${tierEn}, about ${size})`);
    for (const [state, stateEn] of setupModelStates) {
      en.set(`${name}（${tierZh}，约 ${size}，${state}）`, `${name} (${tierEn}, about ${size}, ${stateEn})`);
    }
  }
  for (const [source, value] of Object.entries({
    '整理力度':'Editing level','智能（按内容自选）':'Smart (choose for the content)',
    '轻整理（原话排版）':'Light (faithful formatting)','适度整理（通顺易读）':'Balanced (readable prose)',
    '结构整理（清晰成篇）':'Structured (clear article)','精炼改写（自由发挥）':'Rewrite (flexible editing)',
    '轻整理（保真）':'Light (faithful)','适度整理（平衡）':'Balanced',
    '结构整理（成篇）':'Structured','精炼改写（自由）':'Rewrite (flexible)',
    "托管模式按订阅档位分配，切换至自带密钥后可调。":"Your plan sets this limit. Switch to your own key to edit it.",
    "0 为自动（默认 8 路），修改后重启转写服务生效。":"0 selects 8 slots by default. Restart the transcription service to apply changes.",
    "0 为自动（最多 2 路），实际不超过转写总并发。修改后重启转写服务生效。":"0 selects up to 2 slots, capped by worker concurrency. Restart the transcription service to apply changes.",
    "误听原词":"Misheard word",
    "正确写法":"Correction",
    "下载中断后可重试续传。":"You can retry to resume an interrupted download.",
    "导入文稿备份":"Import document backup",
    "导入文稿备份会覆盖当前文稿、设置与任务库，导入前会自动备份现状。备份不包含视频文件。确定继续？":"Importing replaces documents, settings and tasks after creating a backup. Videos are excluded. Continue?",
    "重试与转写":"Retry & transcribe",
    "已在队列中或原文件不可用":"Already queued or source unavailable",
    "已加入转写队列":"Queued for transcription",
    "已提交重新转写":"Retranscription queued",
    "开始转写":"Start transcription",
    "在任务中定位":"Locate in Tasks",
    "查看转写结果":"View transcript",
    "视频操作":"Video actions",
    "关联任务与媒体":"Related tasks and media",
    "标题换行":"Title wrapping",
    "自然换行":"Natural wrapping",
    "均衡换行":"Balanced lines",
    "单行省略":"Single line with ellipsis",
    "原稿与 AI 整理稿":"Transcript and AI article",
    "仅原稿":"Transcript only",
    "下次直接使用本次选择":"Remember these choices and skip this dialog",
    "生成原稿和整理稿，AI 整理会消耗额度。":"Creates a transcript and an article. AI editing uses credits.",
    "仅生成原稿，不使用 AI 整理。":"Creates only the transcript. AI editing is off.",
    "正在提交转写任务":"Submitting transcription",
    "批量重新转写":"Retranscribe selection",
    "开始批量转写":"Start batch",
    '沿用当前设置':'Use current settings','转写模式':'Transcription mode',
    '按当前设置（整理跟随全局开关）':'Use current settings (follow the editing switch)',
    '仅原稿（本次不跑 AI 整理，速度快）':'Transcript only (skip AI editing)',
    '原稿＋AI 整理稿（本次强制整理，消耗 AI 额度）':'Transcript and AI article (uses AI allowance)',
    '不再每次提醒，下次直接按本次选择执行':'Remember these choices and skip this dialog next time',
    '记住重新转写选项':'Remember retranscription options',
    '开启后按上次选择执行，关闭后每次确认':'Use the previous choices when on; turn this off to confirm every time',
    '提示音':'Notification sound','系统提示音':'System sound','无声':'Silent',
    '清脆（短促双音）':'Crisp (short double tone)','柔和（慢包络）':'Soft (gentle tone)',
    '低沉（厚重）':'Deep (low tone)','自定义音频（WAV）':'Custom audio (WAV)',
    '成功提示音':'Success sound','失败提示音':'Failure sound','试听':'Preview',
    '任务完成时播放的 WAV 文件':'WAV file played when a task completes',
    '任务失败时播放的 WAV 文件':'WAV file played when a task fails',
    '任务终态时播放；预设组或自定义 WAV 文件':'Choose a preset or custom WAV for task notifications',
    '原稿已保留，AI 处理未完成':'Transcript saved; AI processing is incomplete',
    'AI 服务鉴权失败，请到设置检查 API Key':'AI authentication failed; check the API key in Settings',
    'AI 模型不可用，请检查模型名称和接口地址':'AI model unavailable; check the model name and endpoint',
    'AI 服务限流，请稍后重试整理':'AI service rate limited; retry editing later',
    'AI 整理未完成，原稿已保留，请检查服务后重试':'AI editing is incomplete; the transcript is saved. Check the service and retry',
  })) en.set(source, value);
  for(const [source,value] of Object.entries({
    '需处理':'Needs attention','完成度':'Progress','导入':'Import','未开始':'Not started',
    '未选择':'Nothing selected','查看任务详情':'View task details',
    '在任务页搜索任务':'Search the task list','搜标题、平台或任务编号':'Title, platform, or task ID',
    '任务概览':'Task overview','没有匹配的任务':'No matching tasks','全选当前列表':'Select visible tasks',
    '回到原视频页':'Open original video page',
    '等待浏览器接手':'Waiting for browser','需要平台验证':'Platform verification needed',
    '未检测到人声':'No speech detected','音频噪声过多':'Excessive noise',
    '原稿可读，整理未完成':'Transcript ready, editing incomplete','按原因查看':'Review by cause',
    '下载未完成':'Download incomplete','转写未完成':'Transcription incomplete',
    '下载已保存':'Download saved','标题':'Title','无语音':'No speech','疑似噪声':'Possible noise',
    '文件缺失':'File missing','下载文件缺失':'Downloaded file missing','打开文件':'Open file',
    '只保留视频':'Keep video only','只保留音频':'Keep audio only','只重试转写':'Retry transcription only',
    '只重试整理':'Retry editing only','只重试标题':'Retry title only','阅读原稿':'Read transcript',
    '确认重试':'Confirm retry','已提交重试':'Retry submitted',
    '已保存链接。打开已配对的浏览器，连接后自动继续。':'Link saved. Open the paired browser to resume automatically.',
    '下载文件已移走，请先核对文件位置。':'The downloaded file has moved. Check its location.',
    '没有识别到语音。可以直接保留文件，或从原文件重试转写。':'No speech detected. Keep the file or retry transcription from the original.',
    '声音不清或重复过多。请先试听，确认有人声再重试。':'The audio is unclear or repetitive. Check for speech before retrying.',
    '原文件仍在本机，重试转写无需重新下载。':'The file is on this device. Retry transcription without downloading it again.',
    '仅重试未完成的步骤。托管模式消耗 AI 积分，自带密钥按服务商计费。':'Only the unfinished step will run. Hosted AI uses credits. Your own provider may charge for API use.',
    '处理完成后可在文本库查看结果。':'See the result in Library when processing finishes.',
    '无效的任务操作':'Invalid task action','未找到已完成的下载记录':'No completed download found',
    '任务状态已改变，请刷新后重试':'Task status changed. Refresh and try again.',
    '下载文件已移走或替换，请先核对原文件':'The downloaded file moved or changed. Check the original.',
    '无法核对下载记录，请刷新后重试':'Could not verify the download. Refresh and try again.',
    '请先在设置中启用标题优化':'Enable title optimization in Settings first.',
    '该任务不能仅保留下载或重试转写':'This download cannot be detached or transcribed again.',
    '最近文稿':'Recent documents','接着读':'Resume','近 7 天更新':'Updated in the last 7 days',
    '已出文稿':'Transcribed','仅下载完成':'Download only',
    '重新注册':'Register again','开机启动项未匹配':'Startup entry mismatch',
    '启动项缺失或仍指向其他路径，登录 Windows 后可能无法自动接收任务。':'Windows startup entry missing or pointing elsewhere. Background submissions may be unavailable after sign-in.',
    '仅统计工作台未归档的音视频任务，按最后更新时间计算':'Unarchived audio and video tasks on this page, by last update',
    '单击选择，再次单击取消；':'Click to select, click again to deselect;',
    '勾选多项，批量处理。':'Check multiple items for batch actions.',
    '单击选择，再次单击取消；勾选多项，批量处理。':'Click to select, click again to deselect; check multiple items for batch actions.',
    '选择一项查看进度与文件；勾选多项，批量处理。':'Select a task to see progress and files, or select several for batch actions.',
    '把链接变成收藏':'Keep a video from its link','自定义标题':'Custom title','下载后转写':'Transcribe after download',
    '抖音建议从浏览器视频页添加，识别更稳定。':'For Douyin, submit the video from the paired browser extension for more reliable identification.',
    '听过的，留下文字':'Keep what you heard as text','把视频或录音拖到这里':'Drop video or audio files here',
    '支持多文件，已导入的内容会自动去重。':'Import multiple files; previously imported files are detected automatically.',
    '加入队列后，切换页面也会继续转写':'Transcription continues in the queue when you switch pages.',
    '本次导入':'Current import','查看本次任务':'View imported tasks','返回导入':'Back to import',
    '本次未新增任务':'No new tasks were added',
    '任务列表中找不到本次导入的任务':'The imported tasks could not be found in the task list.',
    '部分导入任务当前不在任务列表':'Some imported tasks are currently missing from the task list.',
    '无法查看本次任务，请重试':'Unable to open imported tasks. Try again.',
    '连接浏览器':'Connect your browser','浏览器已配对':'Browser paired','加载扩展':'Load extension',
    '打开扩展':'Open extension','完成连接':'Finish pairing','重新配对':'Pair again',
    '先允许连接，再在浏览器扩展中点击「一键配置 FoilPage」。':'Allow a connection, then choose Quick pairing in the browser extension.',
    '放大示意图':'Enlarge illustration','在视频页提交下载与转写；升级后刷新已打开的视频页。':'Submit downloads and transcription from a video page. Refresh open video pages after an update.',
    '首次安装与后续更新':'Installation & updates',
    '首次选择「加载已解压的扩展」，加载下方固定目录；以后保留此路径。':'Choose Load unpacked and select the folder below. Keep this folder for future updates.',
    '以后随桌面升级更新扩展文件；任务完成、弹窗关闭后，插件空闲重载。已打开的视频页请刷新。':'Desktop updates replace the extension files. The extension reloads when idle, after tasks finish and its popup closes. Refresh open video pages.',
    '若版本仍不一致，请重新加载本页目录并配对。':'If the versions still differ, reload the extension from this folder and pair again.',
    '如需在多个浏览器或隔离窗口同时使用，在各窗口加载同一扩展目录并依次点「重新配对」即可共存。':'To use FoilPage across multiple browsers or isolated profiles simultaneously, load the same extension folder in each window and click Pair again.',
    '配对窗口已结束，原有配对仍有效；如需继续配对，请再点击「重新配对」。':'Pairing window ended; your existing browser connection remains active. Click Pair again to add or re-pair another browser.',
    '本地服务与资源收束':'Local services & resource curbing',
    '资源状态':'Resource status',
    '本地连接服务':'Local API',
    '接收浏览器扩展提交的任务':'Receives tasks from the browser extension',
    '正在尝试恢复连接，无需重复提交任务。':'Reconnecting automatically. You can leave submitted tasks in the queue.',
    '等待扩展':'Waiting for extension', '等待原视频':'Waiting for video',
    '恢复原任务':'Resume download', '打开原视频验证':'Open video to verify',
    '请先打开已配对的浏览器':'Open your paired browser first.',
    '请打开已配对的浏览器。扩展连接后会自动获取视频地址。':'Open your paired browser. The extension will fetch the video when connected.',
    '正在获取视频地址。如果需要登录或验证，请在原视频页完成。视频播放后会自动续下，无需再次提交。':'Fetching the video. If prompted, sign in or verify on the original page. Playback resumes the download automatically.',
    '请先在设置中启用本地连接服务':'Enable the local API in Settings first.',
    '同一视频正在下载':'This video is already downloading.',
    '在线':'Online', '无响应':'Not responding', '正在恢复':'Recovering', '已暂停':'Paused',
    '未启用':'Disabled', '正在检测':'Checking',
    '重启后停用':'Disables on restart', '重启后启用':'Enables on restart', '等待启动':'Starting soon',
    '本地连接服务仍在运行，重启 FoilPage 后停用。':'The local API is still running. Restart FoilPage to disable it.',
    '重启 FoilPage 后启用本地连接服务。':'Restart FoilPage to enable the local API.',
    '本地连接服务即将自动启动。':'The local API will start automatically.',
    '休眠与下载设置记录':'Sleep and download settings history',
    '更早记录':'Earlier records', '等待浏览器超时':'Browser timeout',
    '设置页':'Settings', '恢复备份':'Backup restore', '版本迁移':'Migration',
    '核对时发现':'Detected on check', '首次记录':'Initial value', '程序保存':'Application',
    '深度':'Deep', '标准':'Standard',
    '转写已休眠':'Transcription asleep',
    '新的转写任务会自动唤醒转写服务':'New transcription tasks wake the service automatically.',
    '正常待命':'Active standby',
    '限时运行中':'Timed window active',
    '等待任务结束后收束':'Will curb after active tasks finish',
    '已收束占用':'Resources curbed',
    '已深度收束':'Deeply curbed',
    '立即收束':'Curb now',
    '恢复服务':'Wake services',
    '闲置自动收束':'Auto-curb when idle',
    '标准模式按转写空闲时间释放内存和显存，下载或等待浏览器不会延长计时。':'Standard mode releases memory and VRAM when transcription is idle. Downloads and browser delays do not extend the timer.',
    '不自动收束':'Off',
    '5 分钟':'5 min',
    '10 分钟':'10 min',
    '15 分钟':'15 min',
    '15 分钟（推荐）':'15 min (recommended)',
    '30 分钟':'30 min',
    '60 分钟':'60 min',
    '2 小时':'2 hours',
    '收束范围':'Curb scope',
    '标准模式保留扩展连接。深度模式等任务结束并空闲后，也会暂停本地连接服务。':'Standard keeps the browser API online. Deep waits for all tasks to finish, then pauses the API after the idle period.',
    '标准（保留扩展 API）':'Standard (keep browser API)',
    '深度（暂停本地 API）':'Deep (also pause local API)',
    '限时保持活跃':'Timed active window',
    '仅本次生效，到时等任务结束再收束。':'Keep services active for this session, then wait for tasks to finish.',
    '取消限时':'Cancel timer',
    '自动收束已关闭（可在下方开启闲置收束或临时限时）':'Auto-curb is off (enable idle curbing or a timed window below)',
    '当前有进行中的任务，完成后将自动释放本地服务与占用':'Active tasks are running; local services will curb once they finish',
    '当前有进行中的任务，将在完成后自动收束本地服务与占用':'Active tasks are running; local services will curb once they finish',
    'Worker 与预览服务已休眠释放内存/显存，新转写任务会自动唤醒':'Worker and media preview are sleeping to free memory/VRAM; new transcriptions wake automatically',
    'Worker、预览服务与本地 API 已暂停；打开窗口或点击恢复即可重新启用':'Worker, media preview and local API are paused; reopen the window or wake services to resume',
    '已收束占用：Worker 与预览服务已休眠并回收内存，有新转写时会自动唤醒':'Resources curbed: Worker and preview are sleeping and will wake for new transcriptions',
    '已深度收束：Worker 与本地 API 已暂停并释放内存，打开窗口或点击恢复即可重新启用':'Deeply curbed: Worker and local API paused; reopen the window or wake services to resume',
    '已收束本地服务与占用':'Local services and resource usage curbed',
    '本地服务已恢复正常待命':'Local services resumed',
    '已取消限时收束':'Timed window cancelled',
    '收束操作失败':'Failed to curb resources',
    '恢复服务失败':'Failed to wake local services',
    '限时设置失败':'Failed to set timed window',
    '取消限时失败':'Failed to cancel timed window',
    'Worker 已休眠':'Worker sleeping',
    '已释放内存/显存，有新转写自动唤醒':'Memory/VRAM released; wakes on new transcription',
    '空间清理':'Space cleaner',
    '视频空间清理':'Video space cleaner',
    '正在扫描托管下载视频…':'Scanning managed downloads…',
    '清理失效索引':'Clean missing index',
    '筛选条件':'Filter',
    '全部托管':'All managed',
    '已转写完成':'Transcribed',
    '7 天前':'Older than 7d',
    '30 天前':'Older than 30d',
    '90 天前':'Older than 90d',
    '大于 100 MB':'Over 100 MB',
    '排序方式':'Sort order',
    '体积最大':'Largest first',
    '最旧优先':'Oldest first',
    '最新优先':'Newest first',
    '可清理的托管视频':'Managed videos eligible for cleanup',
    '清空选择':'Clear selection',
    '已选 0 项':'0 selected',
    '删除所选':'Delete selected',
    '批量清理':'Batch cleanup',
    '多选编辑':'Multi-select',
    '退出多选':'Exit selection',
    '横向':'Rows',
    '卡片':'Cards',
    '预览':'Preview',
    '预览正文':'Preview content',
    '删除此篇文稿':'Delete this document',
    '关闭预览':'Close preview',
    '仅删视频':'Videos only',
    '反选':'Invert',
    '处理':'Actions',
    '已选':'Selected',
    '存疑':'Doubts',
    '未读':'Unread',
    '无标签':'Untagged',
    '含视频':'Has video',
    'AI 整理':'AI organize',
    '清存疑':'Clear doubts',
    '重转写':'Retranscribe',
    '保存中…':'Saving…',
    '不改排序':'Keeps order',
    '添加':'Add',
    '替换':'Replace',
    '常用：':'Frequent: ',
    '收起部分标签':'Show fewer tags',
    '加入已选':'Add to selection',
    '仅操作此篇 ▸':'Single document ▸',
    '批量文本操作':'Batch document actions',
    '暂无已选文稿':'No selected documents',
    '查看全部':'Show all',
    '批量编辑标签':'Batch edit tags',
    '不改变文稿更新时间排序':'Preserves document sort order',
    '输入标签，逗号或顿号分隔，回车添加':'Add tags (comma-separated, press Enter)',
    '输入标签，逗号或顿号分隔，回车添加到全部所选':'Add tags (comma-separated, press Enter)',
    '批量添加':'Add to all',
    '统一替换':'Replace all',
    '常用标签：':'Frequent tags: ',
    '所选文稿暂无标签':'No tags on selected documents',
    '批量处理':'Batch actions',
    '批量 AI 整理…':'Batch AI organize…',
    '批量清除文末存疑':'Clear doubt sections',
    '优先移入系统回收站':'Moves files to Recycle Bin',
    '当前为永久删除模式':'Permanent delete mode',
    '仅删原视频':'Videos only',
    '删文稿和视频':'Docs & videos',
    '彻底删除':'Delete all',
    '收起列表':'Collapse',
    '今天':'Today',
    '昨天':'Yesterday',
    '搜索标题或标签…':'Search titles or tags…',
    '搜索标题或来源…':'Search titles or sources…',
    '批量清理文稿':'Batch clean documents',
    '批量清理文稿…':'Batch clean documents…',
    '全部文稿':'All documents',
    '含托管视频':'With managed video',
    '占用最大':'Largest first',
    '清理范围':'Cleanup scope',
    '可批量清理的文稿':'Documents eligible for cleanup',
    '清理空壳记录':'Clean empty records',
    '含关联下载视频':'With managed video',
    '删除范围':'Deletion scope',
    '仅删除文稿（保留视频与任务记录）':'Documents only (keep video & task record)',
    '删除文稿和托管下载视频（保留任务记录）':'Documents & managed videos (keep task record)',
    '删除文件并移除任务记录':'Delete files and remove task record',
    '仅删文稿（保留原视频与任务记录）':'Documents only (keep video & task record)',
    '删文稿及托管下载视频（保留任务记录）':'Documents & managed videos (keep task record)',
    '彻底删除文稿、视频与任务记录':'Documents, managed videos & task records',
    '清理失败与取消任务':'Clean failed/cancelled',
    '归档已完成转写':'Archive completed transcripts',
    '归档选中或当前列表中的已完成转写':'Archive completed transcripts in the selection or current list',
    '清理选中或当前列表中的失败和取消记录':'Clear failed and cancelled records in the selection or current list',
    '没有可清除的完成记录':'No completed transcripts to archive',
    '没有可清理的失败或取消任务':'No failed or cancelled tasks to clear',
    '仅删原视频（保留文稿）':'Delete video only (keep text)',
    '仅删视频（保留文稿）':'Delete videos (keep text)',
    '仅删文稿':'Delete texts only',
    '存储与软件瘦身':'Storage & slimming',
    '删除文件时优先移入回收站':'Move deleted files to Recycle Bin',
    '开启后删除托管视频与文稿会送入系统回收站便于找回；可再生缓存与临时文件始终直接清理':'Move deleted managed videos and documents to the system Recycle Bin when possible; regenerable caches are always removed directly',
    '正在盘点本地存储占用…':'Scanning local storage…',
    '一键瘦身':'Slim now',
    '正在瘦身…':'Slimming…',
    '清理大视频…':'Clean large videos…',
    '托管下载视频与音频':'Managed downloaded videos & audio',
    '空间清理…':'Space cleaner…',
    '预览转码与封面缓存':'Preview transcode & cover cache',
    '内置浏览器缓存':'Built-in browser cache',
    '数据库空间':'Database space',
    '压缩数据库':'Compact DB',
    '失效视频索引':'Missing video index',
    '清理索引':'Clean index',
    '失败任务与空壳记录':'Failed tasks & empty shells',
    '清理记录':'Clean records',
    '定时清理旧文件':'Scheduled old-file cleanup',
    '旧下载视频保留天数':'Managed video retention (days)',
    '0 为关闭；仅清理 FoilPage 下载目录中的托管视频与音频，绝不触碰手动导入的外部文件':'0 = off; cleans only FoilPage-managed downloads, never external imports',
    '视频自动清理范围':'Auto-cleanup video scope',
    '推荐保持默认，仅在文稿已留存后回收原视频':'Recommended: keep default to reclaim videos only after transcription completes',
    '仅已转写完成（保留文稿，默认）':'Transcribed only (keep text, default)',
    '全部托管下载文件':'All managed downloads',
    '下载目录容量上限（GiB）':'Downloads folder cap (GiB)',
    '0 为不限；超出上限时按最旧优先清理符合范围的托管下载':'0 = unlimited; removes oldest eligible managed downloads when exceeded',
    '可再生缓存保留天数':'Regenerable cache retention (days)',
    '0 为关闭；定时清理超过天数的预览转码、封面、临时文件与轮转日志':'0 = off; cleans preview transcodes, covers, temp files and rotated logs older than this',
    '自动清理孤儿残留与过程文件':'Auto-clean orphan residue & temp outputs',
    '清理无对应任务的孤立输出目录与中断下载残留，保留有效文稿':'Cleans orphan output folders and incomplete download residue while keeping valid documents',
    '旧文稿正文保留天数':'Old document text retention (days)',
    '0 为关闭（默认不自动删文稿）；开启后仅清理超过天数的旧文稿正文并遵循回收站设置':'0 = off (disabled by default); removes document texts older than this using Recycle Bin preference',
    '自动清理间隔（小时）':'Auto-cleanup interval (hours)',
    '后台定时巡检周期，支持 1–720 小时':'Background sweep interval (1–720 hours)',
    '预览本次将清理':'Preview cleanup',
    '正在计算…':'Calculating…',
    '立即执行一次':'Run now',
    '查看核验':'View review',
    '所选精简稿已不存在，请重新选择版本':'This draft is no longer available. Select another version.',
    '系统桌面通知与提示音总开关，关闭后仍在应用内显示结果':'Windows alerts and sounds. Results remain visible in the app.',
    '关闭后下载结束不再单独弹系统通知，适合开启下载后自动转写时减噪':'Suppress desktop alerts when downloads finish (reduces noise if auto-transcribe is enabled)',
    '语音转写与 AI 整理完成或失败时发送系统通知':'Show desktop alerts when transcription or AI editing completes or fails',
    'AI 提炼改写、翻译与转写核验完成或失败时发送系统通知':'Show desktop alerts when AI distillation, translation, or verification completes or fails',
    '转写与整理完成后自动核查疑似幻听、错词、漏段与编造（额外发起一次模型请求，托管模式计正文积分；超长文稿按头中尾抽样核验），结果标注在文本库，不覆盖原稿':'Automatically check transcripts for hallucinations, homophone errors, omissions, and fabrications after processing (adds one model request billed like editing in hosted mode; long documents use head/middle/tail sampling). Results are annotated in Library without altering the transcript.',
    '按平台可用档位向下就近匹配；B 站未登录上限常为 480p/720p，抖音按页面可用流保存；浏览器扩展一键下载同步遵循此项':'Matches the closest available tier below the selected cap. Logged-out Bilibili streams often cap at 480p/720p, and Douyin saves the page stream. Browser extension one-click downloads follow this setting.',
    '由 Agent 对照原始转写二次核验是否存在幻听、错词、漏段或编造':'Use an Agent to cross-check the transcript for hallucinations, homophones, omissions, or fabrications',
    '上次转写核验未完成':'Previous transcript verification did not complete',
    'Agent 核验转写…':'Verify transcript with Agent…',
    '核验通过':'Verified',
    '存在存疑项':'Issues flagged',
    '建议重点复核':'Review recommended',
    '已对照原始转写核查，未发现明显幻听、错词或事实偏差。':'Checked against the raw transcript with no obvious hallucinations, mishearings, or factual drift found.',
    '请结合下方问题列表对照原文复核。':'Review the flagged items below against the original transcript.',
    '疑似幻听':'Possible hallucination',
    '同音错词':'Homophone error',
    '疑似漏段':'Possible omission',
    '疑似编造':'Possible fabrication',
    '语种异常':'Language anomaly',
    '文本乱码':'Garbled text',
    '待确认':'Needs confirmation',
    '风险：':'Severity: ',
    '建议：':'Suggestion: ',
    '高':'High',
    '中':'Medium',
    '低':'Low',
    '原画最高':'Best available',
    '1080p 优先':'1080p preferred',
    '支持 B 站、YouTube、X 与抖音链接，可同时加入本地转写队列。':'Supports Bilibili, YouTube, X, and Douyin links, with optional automatic transcription.',
    '已删除，彻底确认':'Confirm permanent delete',
    '确认永久删除':'Confirm permanent delete',
    '再次点击永久删除所选（不可恢复）':'Click again to permanently delete (cannot be undone)',
    '请先保存或放弃当前编辑再进行批量清理':'Save or discard your current edits before bulk cleanup',
    '知识干货':'Knowledge brief',
    '专业咨询':'Consulting brief',
    '情绪叙事':'Narrative copy',
    '自定义风格':'Custom style',
    '适合口播':'Spoken-ready',
    '保留数字案例':'Keep numbers & cases',
    '结构分点':'Structured bullets',
    '通俗直白':'Plain & direct',
    '删除文件':'Delete files',
    '通知':'Notifications',
    '应用内通知':'In-app notifications',
    '跳转到文本库并聚焦筛选':'Jump to Library and focus filter',
    '核验未通过':'Verification flagged',
    '高速旗舰档':'Turbo flagship tier',
    'large-v3-turbo（高速旗舰档，约 1.6 GB）':'large-v3-turbo (turbo flagship, about 1.6 GB)',
    '采纳替换':'Apply fix',
    '忽略':'Dismiss',
    '全部忽略':'Dismiss all',
    '清除文末存疑':'Clear doubts',
    '已采纳替换并更新文稿':'Replacement applied to document',
    '已忽略全部存疑项':'All verification items dismissed',
    '已忽略该条存疑':'Verification item dismissed',
    '已清除文末存疑清单':'Doubt checklist removed',
    '当前文稿不含存疑清单':'No doubt checklist found',
    '所有核验存疑项均已确认处理完毕。':'All flagged items have been reviewed and resolved.',
    '已打开扩展页，但路径未能自动复制，请点击「复制路径」':'Opened extensions page, but the path could not be copied automatically. Click "Copy path".',
    '已打开扩展页':'Opened extensions page',
    '启用软字幕锚点':'Enable soft subtitle anchor',
    '启用离线说话人区分':'Enable offline speaker diarization',
    '启用个人词库自学习':'Enable auto-learning glossary',
    '个人易错词库':'Personal correction glossary',
    '添加词条':'Add term',
    '并发与吞吐':'Concurrency & throughput',
    '转写总并发槽位':'Worker concurrency slots',
    'ASR 并发上限':'ASR concurrency limit',
    '并行下载路数':'Concurrent downloads',
    '长文分段字数':'Long-form chunk size',
    '语料归档目录':'Corpus archive folder',
    '停止任务':'Stop tasks', '文件与管理':'Files and actions','处理文稿':'Process text','文件与导出':'Files and export',
    '删除选项':'Delete options','AI 提炼':'Distill','归档语料':'Archive to corpus',
    '保真降级':'Fidelity fallback',
    'AI 重整存疑文稿':'Review flagged documents for AI refinement',
    '软字幕锚点':'Subtitle anchor',
    '视觉校对':'Vision checked',
    '请先在「设置 → 数据」配置语料归档目录':'Configure a corpus archive folder in Settings -> Data first',
    '已加入个人词库':'Added to personal glossary',
    '已删除词条':'Glossary entry deleted',
    '将当前文稿附带 YAML 头信息一键归档到语料目录':'Archive this document as YAML-frontmatter Markdown to the corpus folder',
    '并行重新整理所有存在核验存疑、低置信度或保真降级的文稿':'Re-organize all flagged, low-confidence, or fallback documents in parallel',
    '联合提炼':'Synthesize',
    '跨篇对比':'Compare',
    '选题素材卡':'Research brief',
    '跨篇问答':'Cross-doc Q&A',
    '开始提炼':'Run synthesis',
    '复制结果':'Copy result',
    '补充聚焦方向（可选）':'Optional focus prompt',
    '请输入跨篇问题（必填）':'Question across selected documents (required)',
    '请选择 2–10 篇文稿进行跨篇联合提炼':'Select 2–10 documents to synthesize',
    '词级时间戳精细切分':'Word-level subtitle splitting',
    '按词级停顿把长字幕段拆成 2–6 秒短句，提升视觉抽帧、SRT 字幕与说话人切分精度':'Use pauses between words to split long captions into 2–6 second clips for frame selection, subtitles and speaker changes.',
    '自动提取同目录或视频内嵌软字幕作为专有名词拼写锚点，无字幕时自动跳过':'Use nearby or embedded subtitles as spelling hints for names when available.',
    '纯本地声学聚类标注多人对话轮次（说话人 A/B），单人口播自动跳过':'Label speakers locally in conversations. Single-speaker recordings are skipped.',
    '从视觉校准、自动复核与手动采纳中沉淀易错词，自动注入转写热词与整理提示':'Learn terms from visual checks, automatic reviews and accepted corrections to guide transcription and editing.',
    '自动监听导入目录':'Auto-watch import folder',
    '启用目录自动监听转写':'Auto-import from watched folder',
  }))en.set(source,value);
  const skip = 'script,style,[contenteditable],.reader-body > :not(.reader-heading,.reader-retry,.reader-edit-feedback),.doc-title,.job-title,.video-title,.video-card h3,.video-delete-title,.cleaner-row-title,#libTagFilter option:not([value=""]),[data-i18n-skip]';
  const textState = new WeakMap(), attrState = new WeakMap();
  const attributes = ['title','placeholder','aria-label','alt'];
  let language='zh-CN', observer=null, observing=false, hasTranslatedToEn=false;
  let flushScheduled=false;
  const pendingRoots=new Set(), pendingTexts=new Set(), pendingAttrs=new Set();
  function t(text) {
    if (language !== 'en' || typeof text !== 'string') return text;
    const trimmed=text.trim();
    if (en.has(trimmed)) return text.replace(trimmed,en.get(trimmed));
    const completed = trimmed.match(/^已完成 (\d+) 项(下载|转写)任务$/);
    if (completed) return completed[1] + (completed[2] === '下载' ? ' downloads complete' : ' transcriptions complete');
    const cleanup = trimmed.match(/^(归档|清理)(所选任务|当前列表)中的 (\d+) 条(?:已完成转写|失败或取消记录)？保留文稿和媒体文件。$/);
    const receipt = trimmed.match(/^(?:已归档 (\d+) 条完成记录|已清理 (\d+) 条失败\/取消任务)$/);
    const taskCount = cleanup?.[3] || receipt?.[1] || receipt?.[2];
    const plural = taskCount === '1' ? '' : 's';
    if (cleanup) {
      const scope = cleanup[2] === '所选任务' ? 'selection' : 'current list';
      const action = cleanup[1] === '归档' ? `Archive ${taskCount} completed transcript${plural}` : `Clear ${taskCount} failed or cancelled record${plural}`;
      return `${action} in the ${scope}? Documents and media will be kept.`;
    }
    if (receipt) {
      return receipt[1] ? `Archived ${taskCount} completed transcript${plural}` : `Cleared ${taskCount} failed or cancelled task${plural}`;
    }
    const foundDocs = trimmed.match(/^匹配 (\d+) 篇文稿$/);
    if (foundDocs) return foundDocs[1] + (foundDocs[1] === '1' ? ' document found' : ' documents found');
    const multiBrowser = trimmed.match(/^当前已同时连接 (\d+) 个浏览器窗口；在视频页提交下载与转写，升级后刷新已打开的视频页。$/);
    if (multiBrowser) return `${multiBrowser[1]} browser windows currently connected. Submit downloads and transcription from a video page; refresh open video pages after an update.`;
    const scanProgress=trimmed.match(/^正在(扫描|取消扫描)（已读取 (\d+) 个视频）$/);
    if(scanProgress)return scanProgress[1]==='扫描'
      ? `Scanning videos (${scanProgress[2]} visited)`
      : `Cancelling video scan (${scanProgress[2]} visited)`;
    const importReceipt = trimmed.match(/^(?:已加入 (\d+) 项转写任务|本次未新增任务)(?:，(\d+) 项已存在)?(?:，(\d+) 项未导入)?$/);
    if (importReceipt) {
      const [, queued, skipped, failed] = importReceipt;
      const parts = [queued ? `Added ${queued} transcription ${queued === '1' ? 'task' : 'tasks'}` : 'No new tasks were added'];
      if (skipped) parts.push(`${skipped} already present`);
      if (failed) parts.push(`${failed} failed to import`);
      return parts.join(', ');
    }
    const tags=trimmed.match(/^标签（(\d+)）$/);
    if(tags)return 'Tags: '+tags[1];
    const foldedOrigMulti=trimmed.match(/^原片等 (\d+) 个版本$/);
    if(foldedOrigMulti)return `Original & ${Math.max(1, Number(foldedOrigMulti[1]) - 1)} older`;
    const foldedOlderOnly=trimmed.match(/^(\d+) 个旧版本已折叠$/);
    if(foldedOlderOnly)return `${foldedOlderOnly[1]} older ${foldedOlderOnly[1]==='1'?'version':'versions'} folded`;
    const missingVideos=trimmed.match(/^(\d+) 个位置待恢复$/);
    if(missingVideos)return `${missingVideos[1]} ${missingVideos[1]==='1'?'missing file':'missing files'}`;
    const idleCurbSummary=trimmed.match(/^空闲 (\d+) 分钟后自动收束$/);
    if(idleCurbSummary)return `Auto-curb after ${idleCurbSummary[1]} min idle`;
    const transcriptionIdle=trimmed.match(/^转写空闲 (\d+) 分钟后休眠，其他任务继续运行$/);
    if(transcriptionIdle)return `Transcription sleeps after ${transcriptionIdle[1]} min idle. Other tasks continue running.`;
    const busyIdleSummary=trimmed.match(/^任务运行中；全部空闲 (\d+) 分钟后自动收束$/);
    if(busyIdleSummary)return `Tasks running; auto-curb after ${busyIdleSummary[1]} min idle`;
    const windowSummary=trimmed.match(/^约 (.+) 后自动收束本地服务与占用$/);
    if(windowSummary){
      const dur=windowSummary[1]
        .replace(/^不足 1 分钟$/,'under 1 min')
        .replace(/^(\d+) 小时 (\d+) 分钟$/,'$1 hr $2 min')
        .replace(/^(\d+) 小时$/,'$1 hr')
        .replace(/^(\d+) 分钟$/,'$1 min');
      return `Auto-curbing local services in ~${dur}`;
    }
    const windowArmed=trimmed.match(/^已开启限时运行：将在 (\d+) 分钟后自动收束本地服务与占用$/);
    if(windowArmed)return `Timed window set: local services will curb in ${windowArmed[1]} min`;
    const customMinutes=trimmed.match(/^(\d+) 分钟$/);
    if(customMinutes)return `${customMinutes[1]} min`;
    const followQuality=trimmed.match(/^跟随默认（当前：(.+)）$/);
    if(followQuality)return `Use default (${t(followQuality[1])})`;
    const verifyScore=trimmed.match(/^已核验：准确（(\d+)）$/);
    if(verifyScore)return `Verified: Accurate (${verifyScore[1]})`;
    const verifyWarn=trimmed.match(/^核验存疑（(\d+) 处）$/);
    if(verifyWarn)return `Needs review (${verifyWarn[1]})`;
    const verifyFail=trimmed.match(/^核验异常（(\d+) 处）$/);
    if(verifyFail)return `Issues found (${verifyFail[1]})`;
    const autoFixed=trimmed.match(/^自动修正 (\d+) 处$/);
    if(autoFixed)return `Auto-fixed ${autoFixed[1]}`;
    const doubtsCal=trimmed.match(/^校准 (\d+) 处$/);
    if(doubtsCal)return `Calibrated ${doubtsCal[1]}`;
    const visionNotes=trimmed.match(/^视觉校对 (\d+) 条$/);
    if(visionNotes)return `Vision verified (${visionNotes[1]})`;
    const speakers=trimmed.match(/^(\d+) 位说话人$/);
    if(speakers)return `${speakers[1]} speakers`;
    const reorgAlerts=trimmed.match(/^重整告警稿 \((\d+)\)$/);
    if(reorgAlerts)return `Re-organize alerts (${reorgAlerts[1]})`;
    const reorgCount=trimmed.match(/^重整 (\d+) 篇$/);
    if(reorgCount)return `Refine ${reorgCount[1]} ${reorgCount[1] === '1' ? 'document' : 'documents'}`;
    const archivedCorpus=trimmed.match(/^已归档语料：(.+)$/);
    if(archivedCorpus)return `Archived to corpus: ${archivedCorpus[1]}`;
    const glossaryCount=trimmed.match(/^个人易错词库（(\d+) 条）$/);
    if(glossaryCount)return `Personal correction glossary (${glossaryCount[1]})`;
    const batchArchived=trimmed.match(/^已归档 (\d+) 篇语料$/);
    if(batchArchived)return `Archived ${batchArchived[1]} documents to corpus`;
    const synthTitle=trimmed.match(/^跨篇联合提炼（(\d+) 篇）$/);
    if(synthTitle)return `Synthesize (${synthTitle[1]} docs)`;
    const synthRunning=trimmed.match(/^正在联合提炼 (\d+) 篇文稿…$/);
    if(synthRunning)return `Synthesizing ${synthRunning[1]} documents…`;
    const scorePts=trimmed.match(/^(\d+) 分$/);
    if(scorePts)return `${scorePts[1]} pts`;
    const remainVerify=trimmed.match(/^剩余 (\d+) 处待确认问题，建议重点抽查。$/);
    if(remainVerify)return `${remainVerify[1]} item(s) still need review.`;
    const replaceTip=trimmed.match(/^替换为「(.+)」$/);
    if(replaceTip)return `Replace with "${replaceTip[1]}"`;
    const selectedItems=trimmed.match(/^已选 (\d+) 项$/);
    if(selectedItems)return `${selectedItems[1]} selected`;
    const opened=trimmed.match(/^已点开 (\d+) 次$/);
    if(opened)return `Opened ${opened[1]} ${opened[1]==='1'?'time':'times'}`;
    const batchRetry=trimmed.match(/^已提交 (\d+) 篇重新转写(?:，跳过 (\d+) 篇)?$/);
    if(batchRetry)return `Retranscription queued for ${batchRetry[1]}` + (batchRetry[2] ? `, skipped ${batchRetry[2]}` : '');
    const batchTitle=trimmed.match(/^批量重新转写（(\d+) 篇）$/);
    if(batchTitle)return `Retranscribe selection (${batchTitle[1]})`;
    const skippedSources=trimmed.match(/^已跳过 (\d+) 篇缺少本机源文件的文稿。$/);
    if(skippedSources)return `Skipped ${skippedSources[1]} with missing source files.`;
    return text;
  }
  function translateTextNode(node) {
    if (!node || node.nodeType !== Node.TEXT_NODE) return;
    if (node.parentElement?.closest(skip + ',textarea,input')) return;
    let state = textState.get(node);
    if (!state || node.nodeValue !== state.rendered) state = { source: node.nodeValue };
    state.rendered = t(state.source);
    if (node.nodeValue !== state.rendered) node.nodeValue = state.rendered;
    textState.set(node, state);
  }
  function translateElementAttrs(el) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE || el.closest(skip)) return;
    const states = attrState.get(el) || {};
    let touched = false;
    for (const attr of attributes) {
      if (!el.hasAttribute(attr)) continue;
      const value = el.getAttribute(attr);
      let state = states[attr];
      if (!state || value !== state.rendered) state = { source: value };
      state.rendered = t(state.source);
      if (value !== state.rendered) el.setAttribute(attr, state.rendered);
      states[attr] = state;
      touched = true;
    }
    if (touched) attrState.set(el, states);
  }
  function translateSubtree(root) {
    if (!root) return;
    if (root.nodeType === Node.TEXT_NODE) {
      translateTextNode(root);
      return;
    }
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) translateTextNode(walker.currentNode);
    if (root.nodeType === Node.ELEMENT_NODE) translateElementAttrs(root);
    if (typeof root.querySelectorAll === 'function') {
      for (const el of root.querySelectorAll('[title],[placeholder],[aria-label],[alt]')) {
        translateElementAttrs(el);
      }
    }
  }
  function collectRecords(records) {
    for (const record of records) {
      if (record.type === 'characterData') {
        if (record.target) pendingTexts.add(record.target);
      } else if (record.type === 'attributes') {
        if (record.target) pendingAttrs.add(record.target);
      } else if (record.type === 'childList') {
        for (const node of record.addedNodes) {
          if (node.nodeType === Node.TEXT_NODE) pendingTexts.add(node);
          else if (node.nodeType === Node.ELEMENT_NODE) pendingRoots.add(node);
        }
      }
    }
  }
  function stopObserving() {
    if (observer && observing) {
      observer.takeRecords();
      observer.disconnect();
    }
    observing = false;
    pendingRoots.clear();
    pendingTexts.clear();
    pendingAttrs.clear();
    flushScheduled = false;
  }
  function flushPending() {
    flushScheduled = false;
    if (language !== 'en' || !document.body) {
      pendingRoots.clear();
      pendingTexts.clear();
      pendingAttrs.clear();
      return;
    }
    if (observer && observing) {
      collectRecords(observer.takeRecords());
      observer.disconnect();
      observing = false;
    }
    const roots = [...pendingRoots];
    const texts = [...pendingTexts];
    const attrs = [...pendingAttrs];
    pendingRoots.clear();
    pendingTexts.clear();
    pendingAttrs.clear();
    if (roots.length || texts.length || attrs.length) {
      for (const el of roots) { if (el.isConnected) translateSubtree(el); }
      for (const node of texts) { if (node.isConnected) translateTextNode(node); }
      for (const el of attrs) { if (el.isConnected) translateElementAttrs(el); }
    }
    startObserving();
  }
  function handleMutations(records) {
    if (language !== 'en') return;
    collectRecords(records);
    if (!flushScheduled && (pendingRoots.size || pendingTexts.size || pendingAttrs.size)) {
      flushScheduled = true;
      queueMicrotask(flushPending);
    }
  }
  function startObserving() {
    if (language !== 'en' || !document.body || observing) return;
    if (!observer) observer = new MutationObserver(handleMutations);
    observer.observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: attributes });
    observing = true;
  }
  function translate(root=document.body) {
    if (!root) return;
    if (language !== 'en' && !hasTranslatedToEn) return;
    if (observer && observing) {
      const queued = observer.takeRecords();
      if (language === 'en' && root !== document.body && queued.length) collectRecords(queued);
      observer.disconnect();
      observing = false;
    }
    if (root === document.body) {
      pendingRoots.clear();
      pendingTexts.clear();
      pendingAttrs.clear();
    }
    translateSubtree(root);
    if (language === 'en') {
      startObserving();
      if (!flushScheduled && (pendingRoots.size || pendingTexts.size || pendingAttrs.size)) {
        flushScheduled = true;
        queueMicrotask(flushPending);
      }
    }
  }
  function setLanguage(value) {
    const next = value === 'en' ? 'en' : 'zh-CN';
    if (next === language && (next !== 'en' || observing)) {
      document.documentElement.lang = language;
      return;
    }
    language = next;
    document.documentElement.lang = language;
    if (next === 'en') {
      hasTranslatedToEn = true;
      translate(document.body);
    } else {
      stopObserving();
      if (hasTranslatedToEn && document.body) {
        translateSubtree(document.body);
        hasTranslatedToEn = false;
      }
    }
  }
  document.addEventListener('DOMContentLoaded',()=>{
    if (language === 'en') {
      hasTranslatedToEn = true;
      translate(document.body);
    }
  });
  return {t,setLanguage,translate,get language(){return language;},get observing(){return observing;}};
})();
