// Copyright (c) 2026 Ansel
// SPDX-License-Identifier: MPL-2.0
'use strict';
window.AppIcons = (() => {
  const paths = {
    edit: '<path d="M4 16 16.5 3.5a2.8 2.8 0 0 1 4 4L8 20l-5 1 1-5Zm10-10 4 4M13 21h8"/>',
    select: '<rect x="3" y="4" width="13" height="13" rx="3"/><path d="m6 10 2.5 2.5 4-5M8 21h10a3 3 0 0 0 3-3V8"/>',
    sweep: '<path d="m20 3-8 8m-4 0 3-1 4 4-1 3-4 4H3v-7l5-3Zm-2 2 6 6M3 18l3 3m9 0h6"/>',
    tasks: '<rect x="4" y="3" width="16" height="18" rx="3"/><path d="m8 9 1 1 2-2m-3 7 1 1 2-2m3-5h3m-3 6h3"/>',
    library: '<path d="M5 4h14v17H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm0 13h14M8 8h7m-7 4h5"/>',
    browser: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 9h18M7 6.5h.01m3 0h.01M9 13l-2 2 2 2m6-4 2 2-2 2"/>',
    link: '<path d="m10 13 4-4m-5 7-1 1a4 4 0 0 1-6-6l4-4a4 4 0 0 1 6 0m0 4a4 4 0 0 0 6 0l4-4a4 4 0 0 0-6-6l-1 1" transform="translate(1 2) scale(.9)"/>',
    import: '<path d="M12 3v12m-4-8 4-4 4 4M4 14v5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/>',
    settings: '<path d="M4 7h16M4 17h16"/><circle cx="9" cy="7" r="3"/><circle cx="16" cy="17" r="3"/>',
    read: '<path d="M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1Zm0 0v14"/>',
    check: '<path d="m5 12 4.5 4.5L19 7"/>',
    pending: '<path d="M20 12a8 8 0 1 1-8-8"/>',
    retry: '<path d="M4 9a8 8 0 1 1 0 6m0-11v5h5"/>',
    tidy: '<path d="M5 6h14M5 12h9M5 18h11m3-8 1 3 3 1-3 1-1 3-1-3-3-1 3-1Z"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
    trash: '<path d="M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7"/>',
    archive: '<rect x="3" y="3" width="18" height="5" rx="1"/><path d="M5 8v13h14V8m-9 5h4"/>',
    more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
    copy: '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    folder: '<path d="M3 7V5h7l2 3h9v12H3Z"/>',
    play: '<path d="m8 5 11 7-11 7Z"/>',
    video: '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="m10 9 5 3-5 3Z"/>',
    document: '<path d="M6 3h8l4 4v14H6ZM14 3v5h4M9 12h6m-6 4h6"/>',
    download: '<path d="M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
    verify: '<path d="m12 3 8 3v6c0 4.4-3.6 7.4-8 9-4.4-1.6-8-4.6-8-9V6zM8.5 12l2.3 2.3L16 9"/>',
    translate: '<path d="M3 6h12M9 3v3m4 0c0 5-4 10-10 12M6 9l6 6m1 6 4-11 4 11m-6.6-4h5.2"/>',
    back: '<path d="m14 5-7 7 7 7M7 12h14"/>',
  };
  return (name) => `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${paths[name] || paths.more}</svg>`;
})();
