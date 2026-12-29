# 版本记录

## 0.8.3 / build 32 — 术语提取上限档位、解析并发透明提示、跨栏续句翻译、详情按钮自动折行与中文行高字重优化

- 升级文档自动术语提取能力：Windows 与 macOS 均开放 `60 / 100 / 150 / 200` 条上限档位与「重新提取」，Windows 同步补齐「全选 / 全不选 / 已选计数」并串行化取消/重提流程；macOS 取消任务立即终止底层引擎进程；引擎在切片前先排除已知术语（含单复数与目标术语表置顶去重），超过 100 条自动分两批筛选（支持 CJK 与稀疏拉丁文错位抽样），并加入前导 `<think>` 剥离、含花括号截断 JSON 抢救与原子批量写入。（#43）
- 新增 MinerU 本地解析并发路数实时透明提示：当实际并发低于设定值时，进度文案直接说明原因（如「实开 2/6 路：本批共 2 页」或「实开 4/6 路：可用内存 12.4 GiB，按 3 GiB/路预留」），并在双端翻译设置中明确 3–4 GiB/路内存预留说明、移除 Windows 端无关硬件提示。（#43）
- 新增双栏与跨页断句连续翻译：新增 `reading_continuations` 检测模块，自动识别浮动图注、页眉页脚、侧边水印及图内原生文字避免阻断续句；同页跨栏在不合并 `bbox`、严格锚定逐块 `[[PBM_...]]` 公式与数字归属的前提下执行双 ID 联合翻译，跨页与含链接块提供只读系统级邻块上下文并拦截上下文泄漏；校对批次通过 `continuesFromId` 精准关联同批前驱块。（#43）
- 修复 Windows 段落详情弹窗右侧按钮裁切问题：放宽 `DetailsFlyout` 容器上限至 `580 px`，引入零依赖自研 `WrapPanel`（含几何单测）使顶部操作栏、译文编辑按钮行、术语表语言行与性能设置行自动折行，彻底解决窄窗口下「重新翻译 / 重试此段」按钮被裁切；macOS 详情弹窗同步升级为 `ViewThatFits` 自适应双行排布。（#43）
- 优化中文字重与行高可读性：三端及 PDF 导出统一升级为「原字号优先三级自适应行高」（CJK 正文 `1.45x–1.50x → 1.34x → 1.18x/1.20x`），优先维持舒朗行距并在紧框下先逐级降行高再缩字号；Windows 译文正文切换为等线 Regular（`Segoe UI, DengXian, Microsoft YaHei`），优化 `explicit_font_weight`（支持 `Bd/BoldMT` 与样式后缀 `Roman/Book`、混排 `>= 50%` 投票）并按原 PDF 实时修正旧阅读稿误标粗体。（#43）

**English**

- Upgrade automatic terminology extraction: expose `60 / 100 / 150 / 200` limit presets and re-extract on both Windows and macOS, add Select All / Clear / selected count plus serialized cancellation on Windows, tie Swift `Task` cancellation to worker process termination on macOS, exclude known glossary entries (including singular/plural forms, with target glossary prioritized) before candidate slicing, auto-batch `> 100` limits across two calls (including disjoint-sample CJK batches), salvage truncated JSON safely, and write glossary entries atomically. (#43)
- Surface real-time MinerU parse concurrency diagnostics: report actual vs. requested workers and clamp reasons (page count, available RAM at 3–4 GiB/worker, or logical CPU cores) in progress messages, and align translation sheet guidance on both platforms. (#43)
- Add cross-column and cross-page continuation translation (`reading_continuations`): transparently skip floating figure captions, running headers/footers, side watermarks, and figure-internal native text; jointly translate same-page cross-column pairs without merging bboxes while strictly preserving per-block inline-math markers and numbers; supply system-level read-only boundary context with leak guards across page breaks and linked blocks; and scope proofreading continuity via `continuesFromId`. (#43)
- Fix clipped action buttons in the Windows paragraph details flyout: raise `FlyoutPresenter` `MaxWidth` to `580` and add a zero-dependency `WrapPanel` (backed by geometry tests) across details actions, editor actions, glossary language rows, and service performance controls; align macOS with a `ViewThatFits` two-row popover header. (#43)
- Improve CJK reading leading and font weight across Windows, macOS, and PDF export: adopt scale-1.0-first 3-tier adaptive leading (`1.45x–1.50x → 1.34x → 1.18x/1.20x`) so body prose stays airy before shrinking glyphs; switch Windows body font to DengXian Regular (`Segoe UI, DengXian, Microsoft YaHei`); refine PostScript font-weight detection (`Bd`/`BoldMT`, suffix-only `Roman`/`Book`, `>= 50%` coverage voting); and retroactively override stale `sourceBold` flags on saved drafts. (#43)

## 0.8.2 / build 31 — 修复 Windows 翻译服务修改名称或模型时误丢已保存 API Key 的问题

- 修复 Windows「翻译服务」编辑已保存配置（如仅修改配置名称、模型 ID、代理、超时或并发数）且 API Key 留空时，仍错误提示「请填写对应厂商的 API Key。」的问题：移除易被 WinUI 3 异步 `TextBox.TextChanged` 回调误触发的 `credentialInvalidated` 锁死标志，改为按 `(provider, kind, 归一化 baseURL)` 与系统凭据存在状态（`saved_key_ids`）无状态判断密钥复用；编辑自定义服务地址时不再误清空已输入的密码框，并同步统一后端测试连接与获取模型的末尾斜杠归一化比对。（#41）

**English**

- Fix Windows Translation Service settings falsely prompting for an API key when editing only a saved profile's name, model, proxy, timeout, or concurrency while leaving the API key blank: replace the brittle `credentialInvalidated` latch (which was tripped by WinUI 3's asynchronous `TextBox.TextChanged` event after loading a profile) with stateless destination comparison against `(provider, kind, normalized baseURL)` plus vault-backed `saved_key_ids`; stop clearing the typed API key box while editing a custom Base URL, and align trailing-slash normalization in backend `probe`/`list_models` key reuse. (#41)

## 0.8.1 / build 30 — 结构化阅读排版可读性升级、双栏滚轮缩放与双语 PDF 导出体积压缩

- 升级结构化阅读页与译文 PDF 的公式、字重与行距排版：新增确定性白名单线性科学符号解析（兼容 MinerU 空格分词公式），将 `OD₆₀₀`、`37°C`、`10 μl`、`τ = 100`、`|λ - 1| ≤ 0.01` 等行内上下标与希腊字母直出为清晰矢量文本并对齐基线（已保存旧译稿无需重译即可自动生效），复杂二维分式与根式升级为 288 DPI 高清裁切并保持基线下沉；修正 CFF 粗体判定阈值，Windows 阅读页改用 `Segoe UI, Microsoft YaHei` 并限制正文字重为常规，全端统一两阶段自适应行距与像素级安全底部空间扩展（`layoutBottomEdges`），移除遮挡正文的悬浮橙色溢出方块。（#38）
- 统一双栏阅读缩放交互：Windows 原文与译文双栏均支持 `Ctrl + 滚轮` 连续缩放与 `Ctrl + 0` 重置（光栅渲染上限提升至 2800 px 并加入防抖）；macOS 双栏统一支持触控板双指捏合、`⌘` / `⌃` + 滚轮缩放及 `⌘=` / `⌘-` / `⌘0` 快捷键。（#38）
- 修复双语导出 PDF 残留重复图像对象导致体积偏大的问题：交错双语导出跨页复用 `graft_map`，并排双语导出预先建页以保留前向页内跳转链接；导出保存升级为最多 4 轮带页面 xref、链接与目录语义校验的 `garbage=4` 收敛压缩，实测多图论文双语 PDF 体积减少约 43% 且重复图像对象清零。（#39）

**English**

- Upgrade structured-reading and translated-PDF typography for inline scientific notation, font weight, and line spacing: parse linear scientific formulas (including space-tokenized MinerU LaTeX such as `OD₆₀₀`, `37°C`, `10 μl`, `τ = 100`, and `|λ - 1| ≤ 0.01`) into crisp baseline-aligned vector text—retroactively upgrading saved drafts without re-translation—while rendering complex 2D equations at 288 DPI with proper baseline descent; tighten CFF bold detection, cap body weight to regular with `Segoe UI, Microsoft YaHei` on Windows, unify two-stage adaptive leading and pixel-verified bottom breathing room (`layoutBottomEdges`), and remove the opaque floating orange overflow square. (#38)
- Unify dual-pane zoom controls: add `Ctrl + MouseWheel` zoom and `Ctrl + 0` reset across both panes on Windows (raising raster render width up to 2800 px with debounce), and unify trackpad pinch, `⌘` / `⌃` + scroll wheel, and `⌘=` / `⌘-` / `⌘0` across both panes on macOS. (#38)
- Eliminate duplicate image streams in bilingual PDF exports: share a single `graft_map` across interleaved bilingual pages, pre-create spreads so forward internal links survive 2-up side-by-side export, and run bounded multi-pass `garbage=4` compaction with `/Page` xref, link, and TOC invariants—cutting image-heavy bilingual PDF size by ~43% with zero duplicate image objects. (#39)

## 0.8.0 / build 29 — 大文档渐进出稿、并排双语／Markdown 导出、原页编辑与跨端全面提速

- 修复 Windows 打开「翻译服务设置」与「组件与缓存」固定延迟 2–3 秒的问题：面板和弹窗改为立即显示加载态并异步填数，「组件与缓存」支持原地刷新；服务配置与缓存统计统一复用常驻本地会话，避免重复冷启动 Python；缓存统计移出文档库文件锁，并改用 `os.scandir` 与按 `ready.json` 失效的 `.venv` 体积缓存，在毫秒级响应的同时保留完整的 MinerU 本地组件占用统计。（#35）
- 优化 Windows 桌面端翻页流畅度与稳定性：为 PDF/阅读稿增加按文件元数据失效的有界哈希与解析缓存，常驻本地通道改为 4 KB 缓冲读取并将请求/响应上限提升至 1 MB / 16 MB（术语表按行截断且支持大术语表）；翻页读取译稿时按需省略原始矢量路径数组；修复仅限制编辑、打开无需密码的 PDF 在 Windows 无法导入或批注的问题；加固 WinUI 3 窗口关闭、弹窗、连续阅读布局更新与选区事件异常保护。
- 增强翻译引擎容错、扫描件排版与导出效率：对 HTTP `429/502/503/504/529` 与瞬时网络中断增加有界重试，兼容推理模型 `<think>` 标签剥离与 Markdown 代码块包裹的审校 JSON；统一 macOS / Windows / 翻译引擎请求 `User-Agent` 为 `PageBridge/<版本>`；按并发解析路数自动限制 MinerU 单路线程避免 CPU 过载；扫描件纸面与空白检测支持轻度 JPEG/扫描噪点容差；多页 PDF 导出改为最终一次性全局字体子集化。
- 加固发布与工程保障：COS 发布清理默认保留当前与上一版本产物避免切版期间下载 404；CI 增加 Windows `GeometryChecks` 与发布前后端/几何回归校验；更新 `SECURITY.md` 说明更新源与 Windows 默认启动检查策略。
- 根治 macOS 密钥与指纹高频弹窗：本机构建自动识别本地 `Apple Development` 证书进行稳定离线签名（避免每次重编触发钥匙串重授权）；`⌘W` 关闭窗口后保持进程驻留 Dock 保留内存密钥与页面缓存；翻译服务设置新增显式「密钥保护」选项（支持一键切换至「登录钥匙串静默使用」，新建配置默认选用），Touch ID 模式下支持 5 分钟会话复用，并修复合盖（Clamshell）模式无法覆盖保存密钥的问题。
- 大幅优化 macOS 打开、切换与滚动响应速度：进入/离开「翻译服务设置」（`⌘,`）不再销毁阅读器与页面缓存；原文校验与批注载入移出主线程并增加元数据失效缓存；双栏共享缓存 PDF 页面几何尺寸，消除主线程重复全页扫描；新增 TextKit 译文排版缓存与提前收敛、扩充页面缓存至 192 MB、`O(1)` 页码索引并消除切文档双重渲染闪白；批注/书签保存仅刷新变更页；macOS「组件与缓存」即时渲染分类列表并移植 `ready.json` 键控 `.venv` 体积缓存；Windows 读路径移出文档库锁且懒加载段落弹窗。
- 升级跨端阅读与翻译工作流：macOS 与 Windows 均支持段落详情内直接手动编辑并即时保存译文（保留行内公式占位符且硬链接复原背景图）、放开任意已译段落重新翻译、译文顶栏一键「重试未译段落（N）」，单段重译跳过冗余二次审校耗时减半；四端同步新增 `gpt-6.3-astra` 与 GPT-6 系列预设及 Windows 非对话模型过滤，macOS 术语表合并对齐 10 万字符按行截断；修复 Windows 只读限制 PDF 打开页面时的 `page_info` 遗漏判断。
- 推进 Wave 3 恢复安全、渐进出稿与跨端一致性：显式 Touch ID 保护在合盖模式下拒绝静默降级、重译失败自动保留原译文与 `editedByUser` 手改标记、手改原未译块自动同步背景覆盖、`strip_thinking` 改用 Unicode 安全正则；新增 0-based `retryPages` 与 `retryBlockIds` 协同重解析恢复及「重新解析本页」入口；大文档全面开放「全部页面」并按 6 页首批渐进出稿、双端零闪烁逐批渲染与单调总进度；建立共享 `engine/model-capabilities.json` 能力契约与 `engine/rate_limit.py` 全局 429 冷却协调器；术语表升级为 4 级文档相关性优先裁剪与截断透明提示；全文搜索后台化并支持原文/译文双栏搜索高亮，旧译稿 `reading_layout` 首次测量后原子落盘持久化，并新增隐私安全的构建签名/运行身份诊断栏与硬链接缓存去重统计。
- 推进 Wave 4 数据安全加固、全能导出与深度双语阅读工作流：修复 Windows 文内搜索 RPC 入口与自定义页码范围意外扩充问题，指定页码严格限定在所选范围内自动渐进分批；强化候选重译隔离（首轮失败恢复的旧译文不再进入二次校对、有效机译遇原样返回不退化、页级重解析自动迁移或保护手改段落）与 429 冷却预算耗尽熔断暂停自动续译；旧版排版缓存改为不可变 `layout-cache.json` 侧车文件避免多文件哈希失步，打通目标页正文驱动的 4 级术语表裁剪与批间术语表关联保留；新增矢量「并排双语 PDF」（2-up 保留矢量、链接与目录）与离线「双语／译文 Markdown（含阅读笔记）」导出；双端文内搜索升级为连续上下跳转（`↑`/`↓`、`⌘G`/`⇧⌘G`/`F3`、`Esc`）与范围筛选；打通段落手改「保存并加术语…」闭环、零费用术语影响预览与一键复制译文／Markdown 笔记；文档助手支持从 `reading.json` 回退读取扫描件 OCR 文本，并支持从任意段落或原文选区一键发起提问。

**English**

- Fix the 2–3 second delay when opening Translation Settings and Components & Cache on Windows: both surfaces now open immediately with a loading state and populate asynchronously, with in-place refresh in Components & Cache; service profile and cache actions now reuse the persistent local bridge session instead of cold-starting Python; and storage usage scanning now runs outside the library lock using `os.scandir` with `ready.json`-keyed caching for `.venv` so full MinerU footprint accounting completes in milliseconds. (#35)
- Improve Windows desktop paging responsiveness and stability: add bounded stat-keyed SHA-256, reading artifact, and background verification caches; replace 1-byte bridge reads with 4 KB buffered framing and raise request/response limits to 1 MB / 16 MB with line-boundary glossary trimming; omit unused raw decoration vectors when rendering translated pages; allow owner-password edit-restricted PDFs without an open password to be imported and annotated on Windows; and harden WinUI 3 window close, dialog, continuous-layout, and pointer selection handlers against unhandled exceptions and layout re-entrancy.
- Harden translation engine resilience, scanned-page placement, and export performance: add bounded retries for HTTP `429/502/503/504/529` and transient transport errors, strip `<think>` blocks safely, and parse Markdown-fenced review JSON; send a unified `PageBridge/<version>` User-Agent across macOS, Windows, and the engine; cap MinerU per-worker OpenMP/ONNX threads by worker count; tolerate mild JPEG/scanner noise when detecting flat paper and clear margins; and run PDF font subsetting once globally per exported document instead of per page.
- Strengthen release and CI checks: keep the previous COS release alongside the current one during pruning to prevent in-flight download 404s; run `PageBridge.GeometryChecks` in Windows CI and both `BackendChecks` and `GeometryChecks` before Windows release builds; and update `SECURITY.md` to reflect update feeds and Windows startup checks.
- Fix frequent macOS Keychain and Touch ID prompts: local builds now auto-detect installed `Apple Development` signing identities (offline `--timestamp=none`) to maintain stable Keychain code identity across rebuilds; closing the last window keeps the app warm in the Dock; Translation Settings adds an explicit Credential Protection choice (`Login Keychain` silent unlock vs. `Touch ID`, defaulting new profiles to Login Keychain); Touch ID mode reuses authenticated `LAContext` sessions for 5 minutes across profiles; and overwriting keys in clamshell mode no longer fails.
- Speed up macOS launch, switching, scrolling, and cache views: keep the reader and page caches mounted behind Translation Settings (`⌘,`), move PDF hashing and annotation loading off `@MainActor` with stat-keyed SHA-256 caching, share cached PDF page dimensions across both panes, cache fitted TextKit layouts with early-exit convergence and a 192 MB page cache, add `O(1)` page lookup and prevent `nil`-metadata double renders, restrict annotation refreshes to affected pages, and render macOS Components & Cache immediately with `ready.json`-keyed `.venv` size caching; also move Windows read-only `render`/`reading_page`/`page_info` calls outside `library_lock` and lazily construct block flyouts.
- Upgrade cross-platform reading and translation workflows: support instant in-place manual translation editing (preserving inline-math tokens and hardlinking page backgrounds), re-translating any block, one-click batch retry of all untranslated blocks, and a single-request fast path for single-block retries; sync `gpt-6.3-astra` and GPT-6 presets across all four client/engine targets with non-chat OpenAI model filtering on Windows; align macOS 100k-character line-boundary glossary trimming; and fix the remaining `is_encrypted` check in Windows `page_info`.
- Deliver Wave 3 recovery safety, progressive first-batch reading, and cross-platform consistency: fail closed instead of silently downgrading explicit Touch ID profiles in clamshell mode, preserve existing/user-edited translations when a retry fails, synchronize background masks when manually editing previously untranslated blocks, and fix Unicode offset handling in `<think>` stripping; add 0-based `retryPages` + `retryBlockIds` combined parse-failed page recovery and per-page re-parse actions; unlock All Pages for large PDFs with 6-page viewport-anchored progressive first-batch commits, zero-flicker live batch rendering on macOS and Windows, and monotonic overall progress; unify model presets and filters via `engine/model-capabilities.json` and coordinate concurrent HTTP 429 cooldowns via `engine/rate_limit.py`; upgrade glossaries to 4-tier document-aware priority packing with truncation notices; move full-text search off the main thread with translated-text search highlights, atomically persist legacy `reading_layout` upgrades, deduplicate hardlinked cache sizes by `(dev, ino)`, and surface privacy-safe runtime/signing diagnostics.
- Deliver Wave 4 data-safety hardening, rich exports, and deep bilingual reading workflows: fix the Windows `search_document` RPC dispatch and enforce strict custom page-range isolation during progressive batching; strengthen candidate-safe retranslation (restored backups skip second-pass review, existing valid translations stay intact when the model echoes source text, and page re-parsing safely migrates or preserves `editedByUser` blocks) with a latched 429 circuit breaker that auto-pauses multi-batch runs; move legacy layout caching to an immutable `layout-cache.json` sidecar, wire target-page text into 4-tier glossary compilation while preserving mid-run glossary links, and guard macOS credential migration saves; add vector 2-up Side-by-Side Bilingual PDF export (preserving links and TOC) plus offline Bilingual/Translated Markdown export with reading notes; upgrade dual-pane search with continuous next/previous hit stepping (`⌘G`/`⇧⌘G`/`F3`/`Esc`) and scope filters; connect manual edits directly to dual-context Add-to-Glossary with zero-cost impact previews and 1-click copy for translations/Markdown notes; and make Paper Assistant draft-aware so scanned/OCR'd PDFs and individual translated blocks can be queried directly.

## 0.7.10 / build 28 — 修复 MinerU 模型下载，支持按需更新

- 修复 MinerU 官方更新表格模型后，首次翻译反复提示下载失败的问题。新安装从固定快照下载，已有的两版表格模型均可继续离线使用。（#32）
- macOS 和 Windows 可在「翻译服务设置 → 组件与缓存 → MinerU 本地组件」点击「更新模型」。已有完整旧版模型时只需下载约 7.8 MB，下载中断后仍可使用原模型。

**English**

- Fix repeated download failures after MinerU replaced its table model. New installations download from pinned snapshots. Both verified versions of the table model work offline. (#32)
- Update MinerU models from component settings on macOS and Windows. A complete installation with the older table model needs only a 7.8 MB download and remains usable if the update is interrupted.

## 0.7.9 / build 27 — 修复翻译退出、钥匙串提示和 PDF 导入

- macOS 打开翻译设置、修改模型或并发数时不再读取 API Key。使用同一服务连续翻译、测试连接或获取模型时，共用本次启动后首次读取密钥的授权。
- Touch ID 可用时，首次使用在线翻译服务会自动迁移该配置已有的钥匙串密钥。使用登录钥匙串的 Mac 在升级后首次翻译时，系统可能再次要求授权。
- 修复 macOS 导入本地 PDF 或下载文献时，误将仅限制编辑、打开无需密码的 PDF 当作已锁定文件的问题。
- 修复 macOS 翻译时选择「取消翻译并退出」后，任务已取消但程序仍留在 Dock 中的问题。

**English**

- On macOS, opening translation settings or changing the model or concurrency no longer reads the API key. Translations, connection tests and model requests share one key authorization per service profile per app session.
- When Touch ID is available, the first use of an online translation profile migrates its existing Keychain key to biometric protection. Macs using the login Keychain may ask for authorization again after an app update.
- Import local PDFs and download papers on macOS when editing is restricted but opening the file requires no password.
- Fix a hang on macOS where choosing to cancel a translation and quit left PageBridge running in the Dock after the job had stopped.

## 0.7.8 / build 26 — 长 PDF 分批翻译与缓存管理

- 修复长 PDF 翻译结束后可能因阅读稿超过 64 MiB 无法保存的问题。逐页背景独立保存，阅读时按需加载。macOS 在保存到文档库失败时会保留引擎已生成的阅读稿。
- macOS 在本次运行中复用已授权读取的 API 密钥，减少重复的钥匙串密码提示。
- 支持 Touch ID 的 Mac 可用指纹解锁已保存的 DeepSeek API Key，每次启动后只验证第一次读取。
- 新译和追加任务每批最多翻译 50 页，长文档可快速选取下一批未译页面。
- 长文档可选自动完成后续未译页，每批独立保存。若有部分内容保留原文，保存后仍会继续处理下一批。
- 整理 macOS 和 Windows 的翻译窗口。选项可滚动，底部操作始终可见，追加时沿用已有阅读稿的语言和表格设置。
- 修复 macOS 阅读封面比正文窄的 PDF 时，「适合宽度」仍会裁掉正文两侧的问题。
- 修复缺字框没有可见笔画时，整段已有译文仍显示原文的问题。macOS 可在本机重新排版已有译文。
- MinerU 自动模式最多同时解析 3 页，手动可选 1–8 路。每路使用 4 个推理线程，同一批复用已加载的模型。解析结束后显示本批耗时。
- macOS 和 Windows 新增缓存与存储设置，可查看当前和历史译稿、任务文件、搜索缓存及本机共用的 MinerU 占用。确认已有完整保存副本的任务文件可清理。
- 修复 macOS 打开段落详情时可能因文本布局反复更新而退出的问题。

**English**

- Fix a save failure after translating long PDFs whose reading drafts exceeded 64 MiB. Page backgrounds are stored separately and loaded on demand. macOS retains the generated draft if saving to the library fails.
- Reuse authorized API keys in the current macOS session to avoid repeated Keychain password prompts.
- On a Mac with Touch ID, unlock a saved DeepSeek API key with a fingerprint on the first use in each app session.
- Limit full and appended translation jobs to 50 new pages per batch, with a shortcut to select the next untranslated pages.
- Optionally continue through the remaining pages, saving each batch and continuing past passages that retain their source text.
- Scroll through translation options on macOS and Windows with the action buttons kept in view. Appending uses the existing draft's languages and table setting.
- Fix fit-to-width clipping in the macOS reader when the PDF cover is narrower than the following pages.
- Show translated paragraphs in place when their source includes blank missing-glyph boxes. On macOS, rebuild an existing draft's layout locally.
- Choose automatic MinerU parallelism (up to three pages) or a manual limit of one to eight. Each worker keeps four inference threads. The batch's elapsed parsing time is shown after parsing.
- View local storage usage and manage caches and historical drafts in macOS and Windows settings. MinerU usage follows the shared parser installation. Staged files with a verified saved copy can be cleared.
- Fix a macOS crash when opening a paragraph whose popover repeatedly invalidated text layout.

## 0.7.7 / build 25 — 翻译代理设置与 GPT-6.2 兼容

- 修复 Windows 使用系统代理时连接测试成功、PDF 翻译却超时的问题。Windows 和 macOS 可为每个翻译服务选择跟随系统、直连或手动 HTTP 代理。本机模型直接连接。（#28）
- 支持 OpenAI GPT-6.2 Sol 和 Astra 的推理强度设置。自动模式为这两个模型使用低推理强度，未识别的 OpenAI 模型使用服务端默认值，也可手动选择强度。（#24）

**English**

- Fix PDF translation timeouts on Windows when connection tests succeed through a system proxy. Each translation service on Windows and macOS offers system, direct, and manual HTTP proxy modes. Local models connect directly. (#28)
- Support reasoning settings for OpenAI GPT-6.2 Sol and Astra. Auto uses low effort for these models. Unrecognized OpenAI models can use the provider default or a manually selected effort. (#24)

## 0.7.6 / build 24 — 改进原页译文、表格和 PDF 阅读

- 改善译文与原文重叠的问题。清理可识别的文字轮廓时保留列表标记，短标题和目录项可利用行内空白排版。译文直接写回对应页面，导出页数与原 PDF 一致。
- 对照 PDF 的可见文字补回解析遗漏的段落，并结合相邻内容复核译文。已有阅读稿可通过“重新翻译”应用这些改进。
- 新建阅读稿默认翻译表格。可定位的文字按原单元格对齐，同一表格中的重复标签使用一致译法，数值和格线保留原位。
- 改善 Mac 阅读多图 PDF 时的连续滚动。Windows 修复点开译文片段时可能发生的闪退，并在原文、对照和译文之间切换时保留阅读位置。

**English**

- Reduce overlapping source and translated text. Preserve list markers when removing outlined text, and use available space on the line for short headings and contents entries. Translated PDF exports place the text on its source page and retain the original page count.
- Recover paragraphs missed by the parser from visible PDF text and review translations in context. Use Translate Again to apply these improvements to an existing reading draft.
- Enable table translation by default for new drafts. Align translated labels in their source cells, use consistent translations for repeated labels within a table, and preserve numbers and grid lines.
- Improve continuous scrolling in image-heavy PDFs on Mac. Fix a Windows crash when opening a translated passage and retain the reading position when switching between original, side-by-side and translated views.

## 0.7.5 / build 23 — 改善 Windows 稳定性与 OpenAI 兼容性

- MinerU 依赖安装优先使用清华镜像，失败后依次尝试官方 PyPI 和阿里云镜像。错误提示会区分网络、依赖版本、磁盘空间和目录权限问题。（#19）
- 修复 Windows 的 PDF 导入和术语表导入、导出时可能出现的文件选择器错误。（#18）
- Windows 改善界面进度回调的异常处理并记录诊断信息。#20 的闪退仍在排查。
- 修复 GPT-6 Astra 和 GPT-6.1 Sol 因推理强度不兼容而返回 HTTP 400 的问题。Windows 和 macOS 可为受支持的模型选择推理强度，设置用于连接测试、翻译和文档助手。（#24）

**English**

- MinerU dependency installation tries official PyPI and the Aliyun mirror if the Tsinghua mirror fails. Error messages distinguish network, dependency version, disk space, and directory permission issues. (#19)
- Fix Windows file picker errors that could affect PDF imports and glossary imports or exports. (#18)
- Handle exceptions in Windows UI progress callbacks and record diagnostic details. The crash reported in #20 is still under investigation.
- Fix HTTP 400 errors caused by an unsupported reasoning setting for GPT-6 Astra and GPT-6.1 Sol. Windows and macOS offer reasoning settings for supported models and use the saved setting for connection tests, translation, and the document assistant. (#24)

## 0.7.4 / build 22 — 启动自动检查更新

- Mac 开启“自动检查更新”后，每次启动都会在后台检查一次；只有发现新版才提示，关闭自动检查的设置继续生效。
- Windows 新增“启动时自动检查更新”选项，默认开启。设置会保留，只有发现新版才提示，下载和安装仍由你确认。
- Mac 的 COS 更新包接入已有的四路并行下载，并保留签名校验。

**English**

- Check for updates in the background on each Mac launch when automatic checks are enabled. Only a newer release triggers a notification; disabling automatic checks remains effective.
- Add a Windows option to check for updates on launch, enabled by default. Preserve the setting and only show a prompt when a newer release is available; downloads and installation still require confirmation.
- Route Mac COS update archives through the existing four-range downloader while retaining signature verification.

## 0.7.3 / build 21 — 修复 PDF 图像文字重影

- 修复带图像文字和可搜索文字层的 PDF 中，删去文字层后仍把译文叠在图像原文上的重影。对确认是平色背景的重复文字区域补充清理，阅读稿和导出 PDF 使用相同处理；照片背景继续保留原图。
- Windows 阅读视图等待译文背景图片加载成功后再显示译文；背景加载失败时保留原页并显示错误，避免把译文叠在尚未清除的原文上。
- Windows 右下角“同步滚动”开关与文字水平居中对齐。
- 安装包、网站下载和两端 OTA 改用腾讯云 COS。旧版更新入口继续兼容；COS 验证并切换到新版后清理旧包，只保留最新版。
- 已有阅读稿请在升级后点击“重新翻译”并重新生成，新的背景清理才会生效。
- Mac 和 Windows 的应用内更新支持四路并行下载，并在下载过程中实时显示进度。

**English**

- Clear duplicated image text on verified uniform paper when removing the searchable text layer alone leaves the original words visible. Reading drafts and PDF exports use the same cleanup; photographic backgrounds retain their original pixels.
- The Windows reader waits for the cleared background image to load before displaying translations. If loading fails, it keeps the original page and reports the error instead of drawing translations over the original text.
- Center the Windows sync scrolling switch vertically beside its label.
- Serve installers, website downloads and both OTA feeds from Tencent COS. Existing update entry points remain compatible. Remove older COS packages only after verifying and activating the newest release.
- After upgrading, regenerate existing reading drafts using Translate Again to apply the background cleanup.
- In-app updates on Mac and Windows download with four concurrent ranges and show progress while the download is running.

## 0.7.2 / build 20 — 下载与更新加速

- 官网安装包、Mac 和 Windows 的签名更新改由 Cloudflare 提供。旧版 Windows 仍可通过原更新入口升级。
- 首次准备阅读模式时，复用安装包自带的 Python 3.12，从清华大学 PyPI 镜像安装依赖；识别模型继续优先从 ModelScope 下载。

**English**

- The website and both desktop updaters now download releases from Cloudflare. Older Windows installations can still upgrade through the existing signed feed.
- First-time reading setup uses the bundled Python interpreter and installs dependencies from Tsinghua University’s PyPI mirror. Model downloads continue to prefer ModelScope.

## 0.7.1 / build 19 — 原页排版、表格与行内公式

- Mac 和 Windows 新建或重新翻译时，默认保留表格、表题和表注原文。可在翻译窗口开启“自动翻译表格”。追加页与重试沿用阅读稿设置。
- 原页版式阅读和 PDF 导出沿用原文可识别的小标题字重。导出的行内公式按实际图像高度排版，分式为分母和下一行正文留出空间。
- 带文字层的 PDF 会按原文单词边界纠正行内公式裁图。模型回复截断、为空或公式标记不完整时，自动重试该段一次。
- 列表开头使用独立字体的项目符号保留原样。模型原样返回的段落计入“保留原文”，可在段落详情重试。
- 翻译正文和表格时，明确要求模型按所选的简体或繁体中文书写。
- 阅读稿和导出的 PDF 沿用原文可识别的段落首行缩进，顶格段落继续顶格。
- 修复 macOS 对照视图中，短页原文与译文上下错位的问题。

**English**

- New translations preserve tables, captions and table notes by default. Enable table translation in the translation dialog. Appended pages and retries inherit the draft’s setting.
- The reader and PDF exporter follow the source’s first-line indents and heading weights. Inline fractions reserve their full height. In PDFs with native text, formula crops can recover letters that belong to adjacent words.
- Empty or truncated replies and replies with incorrect formula markers get one automatic retry. Segments returned verbatim remain available for manual retry. List markers drawn in a separate font retain their original appearance.
- Chinese translations follow the selected Simplified or Traditional script. Short pages align vertically in the Mac side-by-side reader.

## 0.7.0 / build 18 — 术语表、边读边加术语、追加页和全库搜索

- 术语表：内置九个英文→简体中文领域术语表（工业自动化、电子与嵌入式、机械、通信、汽车电子、机器学习、统计、医学、学术论文）；可新建、复制、修改、导入导出（TXT／CSV），设置语言对，翻译时可同时选用多个。同一术语在整份阅读稿中译法一致。
- 边读边加术语：在段落详情或原文选区把词加入术语表，只重译阅读稿中含这个词的段落。
- 提取术语：从当前文档统计候选术语，由所选模型给出常用译法，核对后加入术语表。
- 追加页：已有阅读稿时选择“指定页面”，只翻译尚未翻译的页并合并进去，长手册可以分章翻译。
- 全库搜索：在所有文档的原文和译文中查找文字，点击结果打开到对应页。
- 用中文问英文文档时，文档助手借术语表找到相关的原文页。

**English**

- Glossaries: nine built-in English→Simplified Chinese glossaries (industrial automation, electronics and embedded, mechanical, communications, automotive electronics, machine learning, statistics, medicine, academic writing); create, copy, edit, import and export (TXT/CSV), set language pairs, and combine several in one translation. A term is rendered the same way across the whole reading draft.
- Add terms while reading: add a word from a paragraph's details or a source selection, and only the paragraphs containing it are re-translated.
- Term extraction: candidate terms are counted in the current document and the selected model suggests their usual translation for review.
- Append pages: with an existing reading draft, choosing specific pages translates only the pages not yet translated and merges them in, so long manuals can be translated chapter by chapter.
- Library search: find text in the originals and translations of every document and open a hit at its page.
- For a Chinese question about an English document, the assistant uses the glossaries to find the relevant source pages.

## 0.6.1 / build 17 — 批注可右键删除和撤销

- 在原文的高亮、下划线或笔记上右键即可“删除批注”，不必再打开笔记面板。
- 添加、删除批注和修改笔记都可以撤销与重做：Mac 用 `⌘Z` / `⇧⌘Z`（也在“编辑”菜单中），Windows 用 `Ctrl+Z` / `Ctrl+Y`。

**从 0.5.x 升级请先阅读：0.6.0 的变更**

0.6.0 把翻译统一为原页版式阅读稿一种方式，并让阅读稿可以导出为 PDF。

优点：

- 阅读稿可导出译文 PDF（页数与原文相同，未翻译的页不变）和双语 PDF（每个已翻译的页紧跟在原页之后）。译文是可选择、可搜索的文字，放不下时缩小字号，不截断；导出在本机完成，不需要翻译服务。
- 应用大幅变小：Mac ZIP 约 230 MB → 60 MB，安装后约 670 MB → 150 MB；Windows 安装器约 200 MB → 90 MB，安装后约 830 MB → 330 MB。
- 参考文献、脚注、页脚等小字的译文最多缩到原字号的 85%，“放不下”的蓝色标记明显减少。
- 扫描页和文字页使用同一套解析与翻译流程。

缺点（不兼容变更）：

- 移除“重排 PDF”模式。0.5.x 用该模式生成的译文不再显示（文件保留到删除该文档），需要用阅读模式重新翻译。
- 译文一侧不能高亮、下划线或加批注，批注只能加在原文 PDF 上；0.5.x 加在译文 PDF 上的批注不再显示。
- 有文字层的 PDF 也要先下载约 4 GB 的本地识别组件才能翻译。
- 导出的 PDF 按 PageBridge 自己的排字规则生成，与屏幕上的阅读稿相近，但不逐像素一致。

**English**

- Right-click a highlight, underline or note on the original to delete it, without opening the notes panel.
- Adding or deleting annotations and editing notes can be undone and redone: `⌘Z` / `⇧⌘Z` on the Mac (also in the Edit menu), `Ctrl+Z` / `Ctrl+Y` on Windows.

**Upgrading from 0.5.x? Read the 0.6.0 changes first**

0.6.0 made the original-layout reading draft the only translation mode and lets reading drafts be exported as PDF.

Advantages:

- Export reading drafts to a translated PDF (same page count, untranslated pages unchanged) or a bilingual PDF (each translated page right after its original). The translation is real, selectable, searchable text, shrunk to fit rather than truncated; export runs locally without a translation service.
- Much smaller apps: Mac ZIP about 230 → 60 MB, installed about 670 → 150 MB; Windows installer about 200 → 90 MB, installed about 830 → 330 MB.
- Small print (references, footnotes, footers) may shrink to 85% of its original size, so far fewer blocks show the blue "doesn't fit" marker.
- Scanned and text pages go through the same parsing and translation path.

Disadvantages (breaking changes):

- The Reflowed PDF (重排 PDF) mode is removed. Translations made in that mode by 0.5.x are no longer shown (their files stay until the document is deleted); translate again in reading mode.
- The translation side cannot be highlighted, underlined or annotated; annotations go on the original PDF only, and 0.5.x annotations on translated PDFs are no longer shown.
- PDFs with a text layer also need the roughly 4 GB local recognition component before translating.
- Exported PDFs use PageBridge's own typesetting: close to the on-screen reading draft, but not pixel-identical.

## 0.6.0 / build 16 — 只保留原页版式阅读，阅读稿可导出 PDF

本版把翻译统一为原页版式阅读稿一种方式，并让阅读稿可以导出为 PDF。

**优点**

- 阅读稿可导出译文 PDF（页数与原文相同，未翻译的页不变）和双语 PDF（每个已翻译的页紧跟在原页之后）。译文是可选择、可搜索的文字，放不下时缩小字号，不截断；导出在本机完成，不需要翻译服务。
- 应用大幅变小：Mac ZIP 约 230 MB → 60 MB，安装后约 670 MB → 150 MB；Windows 安装器约 200 MB → 90 MB，安装后约 830 MB → 330 MB。
- 参考文献、脚注、页脚等小字的译文最多缩到原字号的 85%，“放不下”的蓝色标记明显减少（实测 224 段中由 58 段降到 7 段）。
- 扫描页和文字页使用同一套解析与翻译流程，表格、公式和图片的处理更一致。

**缺点（不兼容变更）**

- 移除“重排 PDF”模式。0.5.x 用该模式生成的译文不再显示（文件保留到删除该文档），需要用阅读模式重新翻译。
- 译文一侧不能高亮、下划线或加批注，批注只能加在原文 PDF 上；0.5.x 加在译文 PDF 上的批注不再显示。
- 有文字层的 PDF 也要先下载约 4 GB 的本地识别组件才能翻译。
- 导出的 PDF 按 PageBridge 自己的排字规则生成，与屏幕上的阅读稿相近，但不逐像素一致。

**English**

Translation now has a single mode, the original-layout reading draft, and reading drafts can be exported as PDF.

**Advantages**

- Export reading drafts to a translated PDF (same page count, untranslated pages unchanged) or a bilingual PDF (each translated page right after its original). The translation is real, selectable, searchable text, shrunk to fit rather than truncated; export runs locally without a translation service.
- Much smaller apps: Mac ZIP about 230 → 60 MB, installed about 670 → 150 MB; Windows installer about 200 → 90 MB, installed about 830 → 330 MB.
- Small print (references, footnotes, footers) may shrink to 85% of its original size, so far fewer blocks show the blue "doesn't fit" marker (58 of 224 measured blocks down to 7).
- Scanned and text pages go through the same parsing and translation path, so tables, formulas and images are handled consistently.

**Disadvantages (breaking changes)**

- The Reflowed PDF (重排 PDF) mode is removed. Translations made in that mode by 0.5.x are no longer shown (their files stay until the document is deleted); translate again in reading mode.
- The translation side cannot be highlighted, underlined or annotated; annotations go on the original PDF only, and 0.5.x annotations on translated PDFs are no longer shown.
- PDFs with a text layer also need the roughly 4 GB local recognition component before translating.
- Exported PDFs use PageBridge's own typesetting: close to the on-screen reading draft, but not pixel-identical.

## 0.5.1 / build 15 — MinerU 模型下载修复

修复首次使用阅读模式时一直停在“正在下载 MinerU 模型”的问题。

- 模型优先从 ModelScope 下载（国内直连，实测约 1 分钟），失败或 2 分钟内没有收到数据时自动改用 Hugging Face。
- 下载时显示进度“正在下载 MinerU 模型：x / 818 MB”；两个来源都失败时提示检查网络或代理。
- 使用说明新增电脑配置要求。

**English**

Fixes reading mode getting stuck on "downloading MinerU models" on first use.

- Models now download from ModelScope first (about a minute in tests), switching to Hugging Face if it fails or receives nothing for 2 minutes.
- Download progress is shown as "x / 818 MB"; if both sources fail, the error asks you to check your network or proxy.
- The docs now list the system requirements.

## 0.5.0 / build 14 — 原页版式对照阅读

- 翻译窗口默认生成原文与译文对照阅读稿，使用 MinerU 4.0.12 Basic / ONNX CPU 在本机解析文本或扫描页，再调用已配置的 Ollama 或 OpenAI 兼容服务翻译。首次使用按需下载独立识别环境和模型；安装包不含这些模型权重。
- 阅读稿保持原页尺寸、分栏和图表位置。译文放在原段落区域内，超出区域可点击展开；原生文字页只移除对应原文字形，保留照片、水印、色块和细线。混色标题保留原图，点击查看译文。
- 原生文字表格保留数字、行列和格线，在实际文字坐标翻译标签，修复财表错位、漏行和背景覆盖。扫描表格保留原图并提供辅助译文。
- 已识别行内公式使用原页裁图作为文字附件，公式占位符只对真实附件发送；某段失败时保留该段原文，可单独重试，不阻止其余内容阅读。
- 原文与译文支持双向连续同步滚动、统一顶部与缩放比例；可关闭同步分别阅读。取消或整体失败保留上次阅读稿，重新生成会替换阅读稿及本次页范围。
- Windows 阅读稿恢复同步开关，标题字号参照原页字体；页面提示移到既有标题栏，长译文详情按弹层宽度换行；修复长文档关闭详情后误退到前页的像素取整问题。修复首次打包时临时 DLL 占用造成的目录迁移失败。
- 现有重排 PDF 模式继续提供译文和交替页双语 PDF 导出；阅读稿与重排 PDF 分别保存。原 PDF 不改写。

已知边界：阅读稿暂不支持自身全文搜索、批注或 PDF 导出；阿语扫描页无阿语文本层时保留原页并提示组件不支持。密集文字可能需展开，部分复杂公式、页脚和专业术语仍可能误识别或误译，应结合原文核对。

## 0.4.0 / build 13 — Mac 与 Windows 双平台发行

- 新增 Windows 11 x64 正式安装器及便携包，使用 WinUI 3，复用锁定的 PDFMathTranslate-next / BabelDOC 引擎；随包提供 Python、.NET 与所需 WinUI 运行库，无需用户单独安装这些运行时。
- Windows 安装器支持当前用户安装、选择安装目录、快捷方式及卸载入口；默认位于 `%LOCALAPPDATA%\Programs\PageBridge`，卸载保留独立文档库、配置和系统凭据。
- Windows 接入 OpenAlex 搜索、Sci-Hub／公开 PDF 来源、直接 DOI、应用内 WebView2 验证页和下载校验。重复导入复用已有文档，保留原分类、译文和笔记。
- Windows 提供侧栏折叠、连续滚动、页面／目录／书签导航、文内搜索与链接、缩放快捷键，以及文件夹新建／重命名／删除和资源管理器定位。
- Windows 增加文字选择、高亮、下划线、页笔记的新增／编辑／删除、书签和批注 PDF／Markdown 导出；批注按 PDF 哈希区分原文、译文及重译版本。
- Windows 文档助手复用已配置的模型，支持四种范围、有限上下文、引用核对、取消、清空和回答存笔记。
- Mac 与 Windows 同步压缩助手布局：文件名与清空留在顶部，对话占据中间，模型和范围同排放在底部，快捷问题收进菜单；移除重复说明，必要的目的地与范围信息保留在提示和引用片段中。
- 修复 Windows 主题混用、页码基线、笔记多行编辑、空助手滚动位置，以及取消时后台进程清理相关问题。
- 两平台版本统一为 `0.4.0 / build 13`，新增联合发布所需的 Windows 资产及校验。Mac 继续使用 Sparkle 签名 OTA；Windows 新增手动检查、用户确认下载／安装、进度和取消，校验 Ed25519 更新清单及安装包 SHA-256，并在翻译或助手忙碌时阻止安装。便携版的 OTA 同样启动安装向导，不原地替换便携文件。Windows 尚无 Authenticode 签名；Mac 仍为 ad-hoc 签名，尚未完成 Apple 公证。

发行资产为 `PageBridge-0.4.0-macOS-arm64.zip`、`PageBridge-0.4.0-windows-x64-setup.exe`、`PageBridge-0.4.0-windows-x64.zip`、项目源码和第三方对应源码 ZIP，各附 SHA-256；另提供 Mac 签名 appcast 和 Windows 签名 `windows-update.json`，共 12 项发布资产。

## 0.3.0 / build 12 — 在线文献检索、应用更新与开源发布

- 新增“搜索在线文献”，使用 OpenAlex 按标题、关键词、DOI 或 DOI 链接检索，支持开放获取筛选及分页。
- 全文来源默认 Sci-Hub，可切换为公开 PDF；通过 DOI 解析页面提供的 PDF 地址，再沿用文档库下载、校验和阅读流程。已有 DOI 时提供不依赖 OpenAlex 结果的直接打开入口。
- 支持配置 Sci-Hub HTTPS 地址。遇到网站验证，可打开临时 WebKit 窗口自行完成，再把页面提供的 PDF 交回阅读器；不自动点击验证码、不导出浏览器凭据。
- 公开 PDF 下载校验后加入本机文档库并直接阅读；相同文件复用已有记录，保留笔记和译文。没有公开 PDF 时提供原文页面入口。
- 下载支持取消、100 MB 上限、无效文件清理，以及本机 TUN 代理的合成 DNS 地址；保持 HTTPS 验证和匿名请求。
- 修复侧栏添加菜单图标重叠、排序菜单交互和深色主题箭头颜色。
- 站点窗口拒绝不支持的主页面跳转时，结束加载状态并说明原因，避免继续按钮保持禁用。
- 版本号集中到 `VERSION.json`；新增 AGPL-3.0 许可证、第三方说明、贡献与安全指南，提供项目源码包及锁定 AGPL 上游源码材料。应用包内包含完整许可文件。
- 新增归档脚本，包含工作区的新文件、生成源码哈希清单和 SHA-256 文件，并拒绝覆盖既有归档。
- 加入 Sparkle 2.10.0 应用内更新：“检查更新…”与“自动检查更新”菜单，保留自动检查首次同意流程，不静默下载或安装，不上报系统配置画像；翻译期间暂缓检查和安装。
- 更新 feed 与 ZIP 使用 HTTPS 和 Ed25519 签名，公钥随应用分发，私钥仅用于受限发布签名。
- 增加 GitHub CI 与标签发布工作流：测试、构建、三类归档、哈希和签名 feed，draft 资产校验通过后公开。

发行文件为 `PageBridge-0.3.0-macOS-arm64.zip`、`PageBridge-0.3.0-source.zip` 和 `PageBridge-0.3.0-third-party-sources.zip`，各自附 SHA-256，并提供签名 `appcast.xml`。下载见 [v0.3.0 Release](https://github.com/txp666/PageBridge/releases/tag/v0.3.0)。

## 0.2.3 / build 10 — 通用文档助手与紧凑阅读布局

- 压缩阅读区顶部标题和工具栏，长文件名按可用空间截断；右侧助手与笔记铺满阅读区，顶部工具与底部输入／导出区固定，不再整体垂直居中。
- 将当前产品定位和助手文案扩展为通用 PDF 文档阅读，适用于手册、报告、教材、合同与论文等；保留实际论文示例和历史验证记录。
- 文档助手可从已保存的服务配置中独立选择模型，在本机记住选择，不改变翻译模型。所选配置被删除时优先回退到当前翻译服务，再回退到首个可用配置。
- 打开助手或切换模型不发送请求；点击发送或快捷问题时才使用所选模型、当前范围和有限的近期对话。
- 文档问答增加概述、目的、要求、步骤和注意事项等章节定位，保留摘要、结论、分页引用及上下文限制。

仅本地构建，未公开发布。

## 0.2.2 / build 9 — 修复图表论文翻译误判

- 修复参考文献 `pp.35–41` 页码紧邻句点时漏计起始页码，以及跨行网址中的 `d3` 被误当正文标识符、合并域名后紧邻中文的访问年份被网址识别吞掉的问题；实际数字、公式和网址更改仍受完整性校验。
- 恢复旧字体项目符号的独立列表排版；访问日期不再干扰参考文献编号识别。对明确被单张图版页隔开的断词句头，按原字形归属组成完整翻译输入，保留公式、引用与原页面目标框。
- 失败后保留不含正文、提示词、模型响应或密钥的诊断摘要；错误提示区分首次失败和存在旧译文的情况，显示实际段落计数。

## 0.2.1 / build 8 — 修复批注弹窗

- 页面便笺点击接入应用笔记编辑器，修复 PDFKit 原生弹窗在当前系统深色外观下内容不可见、编辑未接入持久化的问题。
- 高亮、下划线通过右键“编辑批注笔记…”或侧栏编辑；摘录与笔记分开展示。保留高亮区域的正常拖选，并避让 PDF 链接与表单。
- 明确文本框颜色、滚动与输入焦点；Return 换行、⌘ Return 保存、Esc 取消。输入法组合文字交给系统处理。
- 页面显示不再生成高亮旁的原生评论气泡；导出仍写入完整标准 PDF 批注内容。仅识别当前文档实际持有的批注对象，避免误改重新导入文件中的原有注释。

仅本地构建，未公开发布。

## 0.2.0 / build 7 — 论文阅读工作区

- 增加文件夹、收藏、最近文档和可恢复回收站，支持名称搜索、排序、移动与重命名；分类写入独立 `library.json`，保留旧 `documents.json` 格式。
- 增加文档首页预览、异步页面缩略图、PDF 内置目录与个人页书签；恢复上次阅读页码，并处理 PDFKit 首次布局覆盖进度的问题。
- 增加原文／译文的高亮、下划线和阅读笔记，按文档与 PDF 哈希隔离保存；支持导出带批注 PDF 与 Markdown 笔记，不覆盖工作 PDF。
- 增加论文助手，复用已配置的服务、模型与钥匙串密钥；支持论文片段问答、当前页、选中文字和自由提问。
- 助手明确限制本机提取和请求上下文范围，展示已提供的页码片段，并标记无法核对的引用；回答可复制或存为阅读笔记。打开面板不自动发送，快捷问题按当前范围立即发送。

仅本地构建，未公开发布。

## 0.1.4

- 增加厂商预设、模型选择与主动获取模型列表；常用在线服务只需选择模型并填写 API Key。
- 增加五份公开示例 PDF、应用内示例入口与来源、许可、哈希清单。
- 增加 PageBridge 软件图标与 macOS ICNS 构建。
- 改进普通英文漏译检查，恢复被数字、图号或换行粘连的正文；保留人名、网址和技术标识。
- 按源字形恢复编号标题、项目列表、悬挂缩进、跨栏及跨页短语；对满足严格条件的双栏断句进行一次整句翻译，在两个原文本框连续排版。
- 将姓名与原始重音符号绑定为不可拆分的字形组，区分普通冠词、叠印正文与真实公式。
- 保护公式、上下标、数值、单位及其源文档关系；为已确认的参数归属、预测时间方向、类别连接词和输入／输出定义错误增加校验与有限重试。
- 改进重排后的 URI、文内跳转、图号及引用链接映射；带源链接的段落不参与双框整句合并，避免扩大可点击范围。
- 为本机模型设置响应长度上限并拒绝截断响应；无法恢复时阻止提交，保留上次成功结果。
- 增加源码完整重译、最终包烟测与结果接纳工具，绑定输入、引擎、输出哈希；隔离验证材料，保留旧结果。
- 初始化本地 Git，补齐使用、开发、架构、第三方与验证文档。

仅本地构建，未公开发布。

## 0.1.3

- 对模型返回的样式/公式占位符增加校验、重试与原结构恢复；失败时阻止提交并保留已有结果。
- 修复已确认的公式脚标、平方单位与变量跨行问题，保护目录、索引及原始数学字形。
- 完整重译并检查原有 6 页与 68 页文档。

## 0.1.2

- 裁剪未使用的网页界面、服务 SDK、测试与开发资源，保留私有 Python、PDF 解析与排版能力。
- 通过本机 Ollama 和本机 OpenAI 兼容接口的真实翻译、结果读取及导出复制检查。

## 0.1.1

- 修复顶部双击放大/还原行为。
- 改进长文档双栏同步滚动，并用 68 页文档检查跨页、缩放和末页行为。

## 0.1.0

- 完成 SwiftUI / AppKit / PDFKit 原生应用与独立 Python worker。
- 接入 PDFMathTranslate-next、本机 Ollama 和自定义 API，支持导入、翻译、对照阅读、历史记录与系统导出。
