// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
/* FoilPage WebView2：pywebview 桥接封装。浏览器调试时降级为 mock。 */
'use strict';

window.AppApi = (() => {
  const {errorInfo} = globalThis.FoilPageContract;
  /* pywebview 的注入发生在页面加载早期，可能晚于本脚本执行：
     inWebview 必须每次调用时动态判定，不能一次性缓存。 */
  function bridgeReady() {
    return typeof window.pywebview !== "undefined"
      && !!window.pywebview.api
      && typeof window.pywebview.api.get_bootstrap === "function";
  }

  class AppApiError extends Error {
    constructor(code, message, operation, options = {}) {
      super(message);
      this.name = "AppApiError";
      this.code = code;
      this.category = errorInfo(code, options.status).category;
      this.operation = operation;
      this.retryable = options.retryable === true;
      this.diagnostic = {operation, stage: "bridge", error_code: code, category: this.category};
      if (Number.isInteger(options.status) && options.status >= 100 && options.status <= 599) {
        this.status = options.status;
        this.diagnostic.status = options.status;
      }
    }
  }

  function normalizeFailure(name, failure) {
    if (failure instanceof AppApiError) return failure;
    const suppliedCode = failure && typeof failure.code === "string" ? failure.code : "";
    const code = /^[A-Za-z0-9_.-]{1,64}$/.test(suppliedCode)
      ? suppliedCode
      : failure && failure.name === "AbortError" ? "cancelled" : "bridge_error";
    return new AppApiError(
      code,
      code === "cancelled" ? "操作已取消" : "应用操作未完成，请重试",
      name,
      {status: failure && failure.status, retryable: code !== "bridge_error" && failure && failure.retryable === true},
    );
  }

  async function call(name, ...args) {
    try {
      if (bridgeReady()) {
        return await window.pywebview.api[name](...args);
      }
      if (window.__MOCK__ && typeof window.__MOCK__[name] === "function") {
        return await window.__MOCK__[name](...args);
      }
    } catch (failure) {
      throw normalizeFailure(name, failure);
    }
    throw new AppApiError("bridge_unavailable", "bridge unavailable: " + name, name);
  }

  return {
    productNotifications: () => call("get_product_notifications"),
    pickVideoDirectory: () => call("pick_video_scan_directory"),
    openUrl: (url) => call("open_url", url),
    openAuthorWebsite: () => call("open_author_website"),
    agentActivity: () => call("get_agent_activity"),
    videoScanStatus: () => call("get_video_scan_status"),
    cancelVideoScan: () => call("cancel_video_scan"),
    failedTaskRetention: () => call("get_failed_task_retention"),
    get inWebview() { return bridgeReady(); },
    bootstrap: () => call("get_bootstrap"),
    tasks: () => call("get_tasks"),
    taskCover: (id) => call("get_task_cover", id),
    taskGallery: (id) => call("get_task_gallery", id),
    videos: (forceScan = false) => call("get_downloaded_videos", forceScan),
    videoPreview: (id) => call("get_video_preview", id),
    openVideoLocation: (id) => call("open_video_location", id),
    deleteVideo: (id) => call("delete_video", id),
    removeMissingVideos: () => call("remove_missing_videos"),
    relinkVideo: (id, candidatePath) => call("relink_video", id, candidatePath),
    transcribeVideo: (id) => call("transcribe_video", id),
    windowChrome: () => call("get_window_chrome"),
    windowMinimize: () => call("minimize_window"),
    windowToggleMaximize: () => call("toggle_maximize_window"),
    windowHide: () => call("hide_window"),
    windowStartResize: (edge) => call("start_window_resize", edge),
    summary: () => call("get_summary"),
    settings: () => call("get_settings"),
    glossary: () => call("get_glossary"),
    saveGlossaryEntry: (wrong, right) => call("save_glossary_entry", wrong, right),
    deleteGlossaryEntry: (wrong) => call("delete_glossary_entry", wrong),
    archiveDocumentToCorpus: (taskId) => call("archive_document_to_corpus", taskId),
    batchArchiveToCorpus: (ids) => call("batch_archive_to_corpus", ids),
    archiveSynthesisToCorpus: (title, markdown, sourceTitles = []) =>
      call("archive_synthesis_to_corpus", title, markdown, sourceTitles || []),
    synthesizeDocuments: (ids, mode = "compare", question = "") =>
      call("synthesize_documents", ids, mode, question),
    synthesisStatus: () => call("get_synthesis_status"),
    agentSetupGuide: () => call("get_agent_setup_guide"),
    agentControlConfig: (allowWrite = false) => call("get_agent_control_config", allowWrite),
    worker: () => call("get_worker"),
    saveSettings: (changes) => call("save_settings", changes),
    subscriptionPlans: () => call("get_subscription_plans"),
    subscriptionStatus: () => call("get_subscription_status"),
    beginSubscription: (planId, period = 'month') => call("begin_subscription", planId, period),
    redeemOrder: (orderNo) => call("redeem_subscription_order", orderNo),
    redeemBetaCard: (cardCode) => call("redeem_beta_card", cardCode),
    wechatLoginStart: () => call("wechat_login_start"),
    emailLoginStart: (email) => call("email_login_start", email),
    emailLoginVerify: (email, code, intent = 'login') => call("email_login_verify", email, code, intent),
    googleLoginStart: (intent = 'login') => call("google_login_start", intent),
    googleLoginCancel: () => call("google_login_cancel"),
    webLoginStart: () => call("web_login_start"),
    webLoginPoll: () => call("web_login_poll"),
    webLoginCancel: () => call("web_login_cancel"),
    webLoginReopen: () => call("web_login_reopen"),
    wechatLoginPoll: () => call("wechat_login_poll"),
    accountLogout: () => call("account_logout"),
    updateAccountProfile: (displayName, avatar = null) => call("update_account_profile", displayName, avatar),
    accountDevices: () => call("get_account_devices"),
    unbindAccountDevice: (device) => call("unbind_account_device", device),
    completeAccountLogin: () => call("complete_account_login"),
    cancelAccountLogin: () => call("cancel_account_login"),
    buyerVerificationStart: () => call("buyer_verification_start"),
    buyerVerificationPoll: () => call("buyer_verification_poll"),
    buyerVerificationStop: () => call("buyer_verification_stop"),
    activateSubscriptionDemo: (planId) => call("activate_subscription_demo", planId),
    subscriptionContract: () => call("get_subscription_contract"),
    checkSubscriptionService: () => call("check_subscription_service"),
    refreshSubscription: () => call("refresh_subscription"),
    manualPaymentConfig: () => call("get_manual_payment_config"),
    manualPaymentRequests: () => call("list_manual_payment_requests"),
    createManualPayment: (planId, period, clientRequestId) => call("create_manual_payment_request", planId, period, clientRequestId),
    submitManualPayment: (requestId, transactionId) => call("submit_manual_payment_request", requestId, transactionId),
    manualPaymentStatus: (requestId) => call("get_manual_payment_request", requestId),
    cancelManualPayment: (requestId) => call("cancel_manual_payment_request", requestId),
    alipayPaymentConfig: () => call("get_alipay_payment_config"),
    alipayOrders: () => call("list_alipay_orders"),
    createAlipayOrder: (planId, period, clientRequestId) => call("create_alipay_order", planId, period, clientRequestId),
    alipayOrder: (orderId, resumePayment = false) => call("get_alipay_order", orderId, resumePayment),
    queryAlipayOrder: (orderId) => call("query_alipay_order", orderId),
    openAlipayCashier: (orderId) => call("open_alipay_cashier", orderId),
    runSubscriptionAcceptance: () => call("run_subscription_acceptance"),
    documents: (query, filter) => call("get_documents", query, filter),
    libraryClips: () => call("list_library_clips"),
    addLibraryClip: source => call("add_library_clip", source),
    updateLibraryClip: (clipId, revision, topic, note) => call("update_library_clip", clipId, revision, topic, note),
    removeLibraryClip: (clipId, revision) => call("remove_library_clip", clipId, revision),
    searchDocuments: (query, offset, limit) => call("search_documents", query, offset, limit),
    transcriptTimeline: (taskId) => call("get_transcript_timeline", taskId),
    transcriptExcerpt: (taskId, revision, indices, save = false) =>
      call("transcript_excerpt", taskId, revision, indices, save),
    reader: (taskId, tab, full = false, versionId = "") =>
      (full || versionId)
        ? call("get_reader", taskId, tab, Boolean(full), versionId || "")
        : call("get_reader", taskId, tab),
    updateReaderText: (taskId, tab, text, revision, versionId = "") =>
      versionId
        ? call("update_reader_text", taskId, tab, text, revision, versionId)
        : call("update_reader_text", taskId, tab, text, revision),
    recordDocumentOpen: (taskId) => call("record_document_open", taskId),
    setTags: (taskId, tags) => call("set_job_tags", taskId, tags),
    batchUpdateTags: (ids, addTags = [], removeTags = [], replaceTags = null) =>
      call("batch_update_tags", ids, addTags || [], removeTags || [], replaceTags),
    tagIndex: () => call("get_tag_index"),
    exportSubtitles: (taskId, fmt, path) => call("export_subtitles", taskId, fmt, path),
    transcriptClip: (taskId, start, end) => call("get_transcript_clip", taskId, start, end),
    importFiles: (paths) => call("import_files", paths),
    pickImport: () => call("pick_and_import"),
    pickFolderImport: () => call("pick_folder_and_import"),
    cancel: (ids) => call("cancel_tasks", ids),
    requeue: (ids) => call("requeue_tasks", ids),
    retranscribe: (ids, mode = "default", editingLevel = "") => call("retranscribe_tasks", ids, mode, editingLevel),
    retryDownloads: (ids) => call("retry_downloads", ids),
    resolveFailedTranscription: (id, action) => call("resolve_failed_transcription", id, action),
    retryRefinement: (id, stage) => call("retry_refinement_stage", id, stage),
    openVideoPage: (id) => call("open_video_page", id),
    openChromeExtensions: () => call("open_chrome_extensions"),
    batchAgentTranslate: (ids, editingLevel = "", profile = "") => call("batch_agent_translate", ids, editingLevel, profile),
    translateText: (id, direction = "auto") => call("translate_text", id, direction),
    translationStatus: (id) => call("get_translation_status", id),
    distillText: (id, mode = "essence", targetChars = 0, profile = "", instruction = "", selection) =>
      selection === undefined ? call("distill_text", id, mode, targetChars, profile, instruction)
        : call("distill_text", id, mode, targetChars, profile, instruction, selection),
    distillStatus: (id) => call("get_distill_status", id),
    verifyText: (id) => call("verify_transcript_text", id),
    verifyStatus: (id) => call("get_verify_status", id),
    resolveVerifyIssue: (id, issueIndex = -1, action = "dismiss", replacement = "") =>
      call("resolve_verify_issue", id, issueIndex, action, replacement),
    stripDoubtSection: (id) => call("strip_doubt_section", id),
    batchClearDoubts: (ids) => call("batch_clear_doubts", ids),
    batchAgentStatus: () => call("get_batch_agent_status"),
    transcribeDownload: (id) => call("transcribe_download", id),
    deleteTasks: (ids) => call("delete_tasks", ids),
    deleteTexts: (ids) => call("delete_texts", ids),
    deleteLibraryItems: (ids, removeRecords) => call("delete_library_items", ids, removeRecords),
    deleteFiles: (ids) => call("delete_files", ids),
    deleteTaskVideos: (ids) => call("delete_task_videos", ids),
    cleanFailedTasks: ids => call("clean_failed_tasks", ids),
    cleanEmptyShellJobs: () => call("clean_empty_shell_jobs"),
    clearCompleted: ids => call("clear_completed", ids),
    setCategory: (ids, cat) => call("set_category", ids, cat),
    workerToggle: () => call("worker_toggle"),
    resourceStatus: (includeHistory = true) => includeHistory ? call("get_resource_status") : call("get_resource_status", false),
    curbResources: (mode = "") => call("curb_resources_now", mode),
    wakeServices: () => call("wake_local_services"),
    armServiceWindow: (minutes, mode = "") => call("arm_service_window", minutes, mode),
    setLaunchAtStartup: (enabled) => call("set_launch_at_startup", enabled),
    pickSettingDir: (key) => call("pick_setting_dir", key),
    pickNotificationSound: (kind) => call("pick_notification_sound", kind),
    previewNotificationSound: (kind, pack = "", customPath = "") => call("preview_notification_sound", kind, pack, customPath),
    models: () => call("get_models"),
    downloadModel: (name) => call("download_model", name),
    deleteModel: (name) => call("delete_model", name),
    deleteAllModels: () => call("delete_all_models"),
    setupCheck: () => call("get_setup_check"),
    applySetupFixes: () => call("apply_setup_fixes"),
    pickGpuPack: () => call("pick_gpu_pack"),
    installGpuPack: (path) => call("install_gpu_pack", path || ""),
    cacheStatus: () => call("cache_status"),
    cleanupCache: () => call("cleanup_cache"),
    storageOverview: () => call("get_storage_overview"),
    listCleanupCandidates: (kind = "videos", filterMode = "all", sortBy = "size_desc", tagFilter = "") =>
      call("list_cleanup_candidates", kind, filterMode, sortBy, tagFilter),
    slimStorage: (options = null) => call("slim_storage", options),
    autoCleanupPreview: () => call("get_auto_cleanup_preview"),
    runAutoCleanupNow: () => call("run_auto_cleanup_now"),
    openPath: (p) => call("open_path", p),
    openDir: (p) => call("open_directory", p),
    playMedia: (t) => call("play_media", t),
    openOutput: () => call("open_output_dir"),
    browserStatus: () => call("browser_status"),
    beginBrowserPairing: () => call("begin_browser_pairing"),
    systemNotify: (title, message) => call("system_notify", title || "", message || ""),
    downloadFromUrl: (url, title, transcribe, quality = "") => (quality
      ? call("download_from_url", url, title || "", Boolean(transcribe), quality)
      : call("download_from_url", url, title || "", Boolean(transcribe))),
    deinterlaceVideo: (mediaId, mode = "") => (mode
      ? call("deinterlace_video", mediaId, mode)
      : call("deinterlace_video", mediaId)),
    repairVideo: (mediaId, options = {}) => call("repair_video", mediaId, options || {}),
    detectVideoCombing: (mediaId, force = false) => call("detect_video_combing", mediaId, Boolean(force)),
    checkUpdate: () => call("check_update"),
    downloadAndLaunchUpdate: (url, sha256) => call("download_and_launch_update", url, sha256 || ""),
    batchTranscribeVideos: (ids) => call("batch_transcribe_videos", ids),
    batchDeleteVideos: (ids) => call("batch_delete_videos", ids),
    exportDocumentsZip: (ids, path, plainText) => call("export_documents_zip", ids || [], path, Boolean(plainText)),
    dataReconcile: () => call("data_reconcile"),
    cleanupOrphans: (outputs, downloads) => call("cleanup_orphans", outputs, downloads),
    pickSaveFile: (name) => call("pick_save_file", name),
    pickOpenFile: () => call("pick_open_file"),
    exportBackup: (path) => call("export_backup", path),
    importBackup: (path) => call("import_backup", path),
    exportDiagnostics: (path) => call("export_diagnostics", path),
    quit: () => call("quit_app"),
    setNativeTheme: (theme) => call("set_native_theme", theme),
  };
})();
