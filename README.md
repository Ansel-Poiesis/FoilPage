<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/repo-hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/repo-hero-light.svg">
    <img src="docs/assets/repo-hero-light.svg" alt="FoilPage：把视频折进文字，再展开阅读。Windows 本地免登录转写、AI 精华提炼、浏览器扩展与 Agent MCP。" width="100%">
  </picture>
</p>

<p align="center">
  <strong>简体中文</strong> · <a href="README.en.md">English</a>
</p>

<p align="center">
  <a href="https://github.com/Ansel-Poiesis/FoilPage/releases/latest"><img src="https://img.shields.io/badge/Download-Windows%2010%2F11-245539?style=for-the-badge&logo=windows11&logoColor=white" alt="Download for Windows"></a>
  <a href="https://foilpage.keeppoiesis.com"><img src="https://img.shields.io/badge/Website-foilpage.keeppoiesis.com-326a45?style=for-the-badge" alt="FoilPage Website"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MPL--2.0-4a6b54?style=for-the-badge" alt="MPL-2.0 License"></a>
  <a href="https://www.bestpractices.dev/en/projects/16657/baseline-1"><img src="https://www.bestpractices.dev/projects/16657/baseline" alt="OpenSSF OSPS Baseline Level 1"></a>
</p>

<p align="center">
  <a href="docs/user-guide.md">使用指南</a> ·
  <a href="https://foilpage.keeppoiesis.com/app">网页免安装转写</a> ·
  <a href="CHANGELOG.md">更新日志</a> ·
  <a href="docs/agent-control.md">Agent / MCP</a> ·
  <a href="docs/bug-reporting.md">反馈与支持</a>
</p>

---

**FoilPage** 把视频和录音变成能反复阅读、检索和引用的文稿。用 Windows 电脑上的 Whisper 转写，在整理稿或精简稿中选一句话，回听原声、查看画面，或把原话和自己的批注留在本地摘录库。

点「核对事实」，按金额、日期、数字或专名逐处回听。整理稿和原始转写用词不同时，可对照相近片段。标记由本机规则生成，内容是否准确由你判断。

在「探索」里搜一句话，勾选不同文稿和摘录，点「并排对照」。可逐处查看上下文，回到原文找原声，或带出处复制片段。对照在本机完成。只选文稿时，还可以按需使用 AI「联合提炼」。

支持浏览器扩展与 Agent CLI / MCP。

源码版本 **0.4.2**，自有源码采用 **MPL-2.0** 开源许可。

## 核心能力

| 本地优先 · 免登录无限 | 三层文稿 · 二次精简 | 生态伴侣 · 随时接管 |
| --- | --- | --- |
| 游客模式开箱即用，无需登录即可本地导入音视频、按画质或仅音频下载公开链接、本机 Whisper（CPU / 可选 NVIDIA GPU）无限次转写，媒体与正文不出本机；支持闲置与限时自动收束、存储瘦身、定时清理与回收站保护。 | 同一条视频保留 **原始转写 / 整理稿 / 精简稿（含历史版本）** 三层视图；支持 **AI 提炼精华**、**按目标字数改写（100–10,000 字）**、按需 **转写二次核验**、一键复制纯文本与批量导出 ZIP。 | 配套 Chrome / Edge 本地扩展（抖音、B 站、YouTube、X 一键送入队列）、视频瀑布流空间清理与常驻去横纹检测/实时预览/副本修复，以及开放的 **Agent CLI / MCP** 控制接口。 |

## 界面预览

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/preview-library-dark.png" alt="FoilPage 暗色主题文本库与精简稿视图" width="100%">
      <p align="center"><sub>暗色松绿主题 · 文本库阅读区与「精简稿」视图</sub></p>
    </td>
    <td width="50%">
      <img src="docs/assets/preview-library-paper.png" alt="FoilPage 宣纸亮色主题文本库" width="100%">
      <p align="center"><sub>宣纸亮色主题 · 沉浸阅读与标签筛选</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/assets/preview-distill-dark.png" alt="AI 提炼精华与按字数改写弹窗" width="100%">
      <p align="center"><sub>AI 提炼精华 / 按字数改写（保留原稿与整理稿不覆盖）</sub></p>
    </td>
    <td width="50%">
      <img src="docs/assets/preview-videos-dark.png" alt="视频瀑布流与右键操作菜单" width="100%">
      <p align="center"><sub>视频墙 · 可播放隔离、批量转写与完整右键菜单</sub></p>
    </td>
  </tr>
</table>

## 快速开始（Windows 用户）

1. **下载安装**：前往 [Releases 最新版](https://github.com/Ansel-Poiesis/FoilPage/releases/latest) 下载 `FoilPage-Setup-*.exe`（自带 CPU 运行时，无需安装 Python 或 Node.js；NVIDIA 显卡用户可按需加装同版本 GPU 加速包）。
2. **第一次打开**　可先回听五秒示例，保存摘录并回到原句。也可直接导入素材，在「准备」下载 Whisper 模型。缺模型的转写会等待。登录用于托管整理、卡密和订阅。
3. **开始收集**：直接拖入本地音视频、粘贴视频链接，或在「浏览器」页按两步清单加载本地扩展（仅本地加载已解压目录，无需商店上架），完成后在「文本库」阅读、提炼、复制纯文本或导出。

<details>
<summary><strong>遇到 Windows SmartScreen 蓝色拦截提示？两步核验后安全放行</strong></summary>

开源发行包暂未购买商业代码签名证书，Windows 首次运行时可能提示「Windows 已保护你的电脑」。建议先核对发布页同版本的 `SHA256SUMS.txt`：

```powershell
Get-FileHash .\FoilPage-Setup-0.4.2.exe -Algorithm SHA256
```

确认哈希与官方发行页一致后，在 SmartScreen 窗口点击 **「更多信息」→「仍要运行」** 即可完成安装。也可以直接在下方按步骤从公开源码自行构建。

</details>

### 常用快捷键

- `Ctrl + K`：快速跳转并聚焦文本库筛选
- `Alt + 1 ~ 5`：在 任务 / 视频 / 文本库 / 浏览器连接 / 链接下载 间切换
- `?`：随时打开快捷键速查表

---

## 开发者指南（源码运行、测试与打包）

<details>
<summary><strong>获取源码与本地运行（Windows 10/11 · Python 3.11 · WebView2）</strong></summary>

环境要求为 Windows 10/11、Python 3.11、Microsoft Edge WebView2 Runtime；Node.js 22 用于开发验证；GPU 模式需兼容的 NVIDIA 驱动与运行库。

```powershell
git clone https://github.com/Ansel-Poiesis/FoilPage.git
cd FoilPage
git checkout v0.4.2

py -3.11 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-base.lock.txt
& .\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
& .\.venv\Scripts\python.exe -m app.desktop_web --data-dir .local-data
```

- 默认正式资料目录为 `%LOCALAPPDATA%\FoilPage`；上述开发命令使用被 Git 忽略的 `.local-data`，不会影响本机正式数据。
- **浏览器扩展（本地加载）**：启动桌面端后，在 Chrome / Edge 扩展管理页开启开发者模式 →「加载已解压的扩展程序」→ 选择仓库下的 `browser-extension` 目录，再在桌面端「浏览器」页点击允许连接完成配对。
- v0.1.3 起本仓库同时发布源码归档与对应的 Windows 安装器、GPU 包（同一标签，版本一致）。历史 1.x 安装版归档见 [FoilPage-releases](https://github.com/Ansel-Poiesis/FoilPage-releases)（已停发）。

</details>

<details>
<summary><strong>Agent CLI / MCP 接入</strong></summary>

Agent 使用独立 Python 虚拟环境：

```powershell
py -3.11 -m venv .agent-venv
& .\.agent-venv\Scripts\python.exe -m pip install --require-hashes -r requirements-agent.lock.txt
& .\.agent-venv\Scripts\python.exe -m pip install -r requirements-agent-build.txt
& .\.agent-venv\Scripts\python.exe -m agent.main --data-dir .local-data info
```

支持带 `revision` 并发保护的文稿读写、任务查询与应用控制；完整协议与 MCP 配置见 [Agent 控制说明](docs/agent-control.md)。

</details>

<details>
<summary><strong>开发验证与 Windows 打包（含可选 Authenticode 签名）</strong></summary>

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

完成上述两个 Python 环境与 Inno Setup 6 安装后，在干净 Git 工作树执行：

```powershell
.\build\release.ps1
```

产物位于 `dist` 与 `dist_installer`。如需自动对可执行文件与安装器进行 Authenticode 签名，可在执行前设置 `FOILPAGE_SIGN_COMMAND`（用 `{file}` 作为文件路径占位符）或 `FOILPAGE_SIGN_PFX`（配合可选 `FOILPAGE_SIGN_PASSWORD`、`FOILPAGE_SIGN_TIMESTAMP_URL`）。分发者须按 [第三方说明](THIRD_PARTY_NOTICES.md) 核对二进制许可与对应源码材料。

</details>

## 开源许可与服务边界

- 本仓库发布桌面端、引擎、扩展、Agent、测试与构建源码；自有源码遵循 **[MPL-2.0](LICENSE)**，分发修改版须提供受覆盖文件的对应源码与许可声明。FoilPage 名称与标志遵循 [品牌说明](TRADEMARKS.md)。
- 本地转写、本地导入、公开链接下载、自带 API（BYOK）与 Agent CLI/MCP 均不依赖官方托管付费服务；官方托管 AI 与卡密/订阅服务由独立后端运营，受对应服务条款约束。
- 历史发行关系见 [项目范围](docs/project-scope.md)；[OpenSSF OSPS Level 1 核对依据](docs/security-baseline.md)（[24 项公开自评](https://www.bestpractices.dev/en/projects/16657/baseline-1)）覆盖本仓库公开源码维护与源码发行流程。

---

<p align="center">
  <a href="CONTRIBUTING.md">贡献说明</a> ·
  <a href="SECURITY.md">私密安全报告</a> ·
  <a href="LICENSE">MPL-2.0 许可</a> ·
  <a href="THIRD_PARTY_NOTICES.md">第三方声明</a> ·
  <a href="https://keeppoiesis.com/">作者 Ansel (KeepPoiesis)</a>
</p>
