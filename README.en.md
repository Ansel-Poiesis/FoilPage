<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/repo-hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/repo-hero-light.svg">
    <img src="docs/assets/repo-hero-light.svg" alt="FoilPage — Turn video into text you can revisit. Local-first Windows transcription, AI distillation, browser companion, and Agent MCP." width="100%">
  </picture>
</p>

<p align="center">
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

<p align="center">
  <a href="https://github.com/Ansel-Poiesis/FoilPage/releases/latest"><img src="https://img.shields.io/badge/Download-Windows%2010%2F11-245539?style=for-the-badge&logo=windows11&logoColor=white" alt="Download for Windows"></a>
  <a href="https://foilpage.keeppoiesis.com"><img src="https://img.shields.io/badge/Website-foilpage.keeppoiesis.com-326a45?style=for-the-badge" alt="FoilPage Website"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MPL--2.0-4a6b54?style=for-the-badge" alt="MPL-2.0 License"></a>
  <a href="https://www.bestpractices.dev/en/projects/16657/baseline-1"><img src="https://www.bestpractices.dev/projects/16657/baseline" alt="OpenSSF OSPS Baseline Level 1"></a>
</p>

<p align="center">
  <a href="docs/user-guide.md">User Guide (ZH)</a> ·
  <a href="https://foilpage.keeppoiesis.com/app">Try in Browser</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="docs/agent-control.md">Agent / MCP</a> ·
  <a href="docs/bug-reporting.md">Report an Issue</a>
</p>

---

**FoilPage** turns videos and recordings into documents you can read, search and cite. Transcribe locally with Whisper on Windows without an account. Select a passage in an edited draft or summary to find the original audio, check a video frame or save a clip with your own notes.

Choose **Check facts** to review amounts, dates, numbers and names against the recording. Local rules highlight possible items. If a sentence has changed or occurs more than once, you can compare the suggested passages and decide which to play.

Use **Explore** to search for a phrase across documents and clips. Choose **Compare** to read passages side by side, step through matches, open a source, find the recording or copy passages with their sources. Comparison runs locally. When you select only documents, you can also ask AI to synthesize them.

FoilPage also integrates with Chrome and Edge, and with agents via CLI and MCP.

Source version **0.4.2** · Licensed under **MPL-2.0**.

## Highlights

| Local-First · No Account Needed | Three-Layer Library · AI Distill | Browser Companion & Agent MCP |
| --- | --- | --- |
| Start immediately in **Guest Mode** — import local audio/video, download public links by quality tier or audio-only, and run unlimited local Whisper transcription (CPU included, NVIDIA GPU optional) without uploading media, with idle/timed resource curbing, storage slimmer, scheduled cleanup, and Recycle Bin protection. | Keep **Raw Transcript**, **Polished Draft**, and **Distilled (with version history)** views side by side. Distill key takeaways or rewrite to an exact target length (100–10,000 chars), optionally verify transcripts with AI, copy plain text, or batch-export ZIP archives. | Local unpacked Chrome/Edge companion extension for Douyin, Bilibili, YouTube, and X; waterfall video library with space cleaner, automatic combing detection, live de-comb playback, repair export, and file relinking; revision-safe **Agent CLI & MCP** server. |

## Preview

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/preview-library-dark.png" alt="FoilPage Dark Library and Distilled view" width="100%">
      <p align="center"><sub>Dark Forest theme · Document library &amp; distilled tab</sub></p>
    </td>
    <td width="50%">
      <img src="docs/assets/preview-library-paper.png" alt="FoilPage Paper Light theme" width="100%">
      <p align="center"><sub>Paper Light theme · Calm reading &amp; tag filters</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/assets/preview-distill-dark.png" alt="AI Essence and Target-Length Rewrite Modal" width="100%">
      <p align="center"><sub>AI essence extraction &amp; target-length rewrite (non-destructive)</sub></p>
    </td>
    <td width="50%">
      <img src="docs/assets/preview-videos-dark.png" alt="Video Library Waterfall and Context Menu" width="100%">
      <p align="center"><sub>Video wall · Playable isolation, batch queue &amp; context menu</sub></p>
    </td>
  </tr>
</table>

## Quick Start (Windows)

1. **Install**: Grab `FoilPage-Setup-*.exe` from [GitHub Releases](https://github.com/Ansel-Poiesis/FoilPage/releases/latest) (CPU runtime bundled; no Python or Node.js needed. Optional matching NVIDIA GPU pack available on the same release tag).
2. **Try a recording**. Play the five-second example, save a clip and follow it back to its source. You can also import your own media right away. Jobs wait until you install a Whisper model in Setup. Sign in for hosted processing, redemption or subscriptions.
3. **Collect & Distill**: Drag in local files, paste links, or load the bundled `browser-extension` locally in Chrome/Edge via the two-step Browser checklist.

<details>
<summary><strong>Windows SmartScreen prompt? Verify SHA-256 in two steps</strong></summary>

Community open-source installers without a commercial Authenticode certificate may trigger Windows SmartScreen on first launch. Verify the installer hash against `SHA256SUMS.txt` on the matching GitHub Release:

```powershell
Get-FileHash .\FoilPage-Setup-0.4.2.exe -Algorithm SHA256
```

Once verified, choose **More info → Run anyway**. You can also build directly from source below.

</details>

### Keyboard Shortcuts

- `Ctrl + K` — Jump to Library and focus filter
- `Alt + 1..5` — Switch between Tasks, Videos, Library, Browser, and Link Download
- `?` — Open the keyboard shortcuts reference modal

---

## Build & Verify from Source

<details>
<summary><strong>Development setup, tests, and Windows packaging</strong></summary>

Requires Windows 10/11 (64-bit), Python 3.11, Microsoft Edge WebView2 Runtime, and Node.js 22 (for tests).

```powershell
git clone https://github.com/Ansel-Poiesis/FoilPage.git
cd FoilPage
git checkout v0.4.2

py -3.11 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-base.lock.txt
& .\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
& .\.venv\Scripts\python.exe -m app.desktop_web --data-dir .local-data
```

Run the full check suite:

```powershell
npm ci
npx playwright install chromium
& .\.venv\Scripts\python.exe build/check_source.py
& .\.venv\Scripts\python.exe build/version.py --check
& .\.venv\Scripts\python.exe -m ruff check app engine agent tests
node build/sync-extension-main.cjs --check
& .\.venv\Scripts\python.exe -m pytest -q
npm test
npm run test:language
npm run test:ui
```

To package Desktop, Worker, Agent, extension, installer, and GPU pack (requires Inno Setup 6 and a clean Git tree):

```powershell
.\build\release.ps1
```

Optional Authenticode code signing can be enabled via `FOILPAGE_SIGN_COMMAND` (using `{file}` placeholder) or `FOILPAGE_SIGN_PFX` (with optional `FOILPAGE_SIGN_PASSWORD` and `FOILPAGE_SIGN_TIMESTAMP_URL`).

</details>

## License & Boundaries

- First-party code is licensed under **[MPL-2.0](LICENSE)**; third-party notices live in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md); brand marks follow [TRADEMARKS.md](TRADEMARKS.md).
- Local transcription, link download, BYOK API usage, and Agent CLI/MCP work locally without an account. Hosted cloud services are operated separately under their own service terms.
- See [docs/project-scope.md](docs/project-scope.md) and [docs/security-baseline.md](docs/security-baseline.md) for release boundaries and OpenSSF OSPS Level 1 self-assessment details.

---

<p align="center">
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="SECURITY.md">Security Policy</a> ·
  <a href="LICENSE">MPL-2.0 License</a> ·
  <a href="https://keeppoiesis.com/">by Ansel (KeepPoiesis)</a>
</p>
