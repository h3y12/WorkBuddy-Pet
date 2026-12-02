# 脚本版验证记录

## 0.3.7，2026-12-02

修“更新版本后双击快捷方式仍跑旧版”。根因不是快捷方式指错，而是单实例互斥：`Local\WbPet.SingleInstance.v1` 被旧版本的宿主占着，`Launch.ps1` 铺完新文件、改完快捷方式，再启动新实例时被顶回去，用户看到的始终是那个没变过的旧进程。

新增 `tools/Stop-StalePet.ps1`：按命令行里的 `WbPetScript\<版本>\app\Pet.ps1` 找出运行中的宿主，只停版本目录与目标不一致的那些，然后轮询到宿主和它拉起的 `worker.py` 都消失（采集器每 0.8 秒查一次父进程，宿主没了才退）。同版本一律不动，避免杀掉用户正在用的实例。

验证：

- 用假版本目录 `WbPetScript\9.9.9\app\Pet.ps1`（内容只有 `Start-Sleep`）模拟“旧版在跑”。`-DryRun` 只报告 `would stop 9.9.9`，没有列出正在运行的 0.3.6。
- 实际执行：两个 9.9.9 进程被停，耗时 757 ms，0.3.6 宿主（PID 22032）与采集器仍在。
- 同版本场景直接返回，不做任何停止动作。

未验证：跨版本真实升级的端到端（要停掉用户正在使用的实例才能测）；`worker.py` 卡在采集环节时会比 0.8 秒更晚退出，等待上限 8 秒后放弃，此时新实例可能报 `collector_port_busy`。

## 0.3.6，2026-12-02

修"等你确认"提醒失效（表现为面板回落到"待命"）。逐条核对了本机审计日志 72 个文件、147 条待确认事件后确认是四个叠加原因，不是单一 bug。

- 事件名不统一：除 `file-safety.needs-approval`、`file-safety.bulk-delete.needs-approval` 外，还有 `network.ask-matched`（联网确认）和 `sensitive-protection.detected`（敏感信息确认）两类等待事件。旧代码只判 `.needs-approval`，后两类从来没进过提醒。改为按后缀集合 `PENDING_SUFFIXES` 识别，"已决定"按 `DECIDED_SUFFIXES`（`approved`/`denied`/`rejected`/`expired`/`approval-resolved`/`approval-timeout`/`protection-applied`）加 `DECIDED_VALUES` 识别。
- "已决定"判定过宽：旧逻辑只要 `decision` 不是 `info/none/空` 就算已处理，于是 `allowed`（`allow-listed`、`sandbox-executed`）也会清掉挂起项。实测历史日志中 `allowed` 与待确认事件的 `toolCallId` 没有重合，所以这条不是本次的实际触发原因，但仍是错误逻辑，已收窄；新增测试锁定"`allowed` 不清 pending、`denied` 清 pending"。
- 15 分钟过期窗口：挂起超过 15 分钟的确认会从提醒里消失，而客户端界面上仍在等。改为 `APPROVAL_TTL_MS = 24h`，用真实日志验证 60 分钟后仍能报出。
- 跨零点丢失：旧逻辑只读当天文件，23:5x 发起、00:0x 仍未处理的确认在跨天后直接消失。改为 `_audit_files()` 同时读今天与昨天的主日志、轮转分段（`2026-11-30.1.jsonl`）和 `spool/*{day}*.jsonl`。
- 孤儿确认收尾：历史上有 6 条待确认事件因客户端中途退出而没有结果事件，所属会话现在是 archived/completed/active。新增 `session_status` 判据：会话状态为 `completed/archived/error/deleted` 或已不存在时不再提醒；`working/active` 保留。状态表在只读事务里全表查 `SELECT id, user_id, status FROM sessions`，不受 `LIMIT 12` 限制。
- 标签更可读：联网确认显示域名（`python123.io`），文件确认显示文件名，批量删除显示目标目录名，敏感信息显示脱敏预览；命令类超长时截 40 字。
- 38 项 Python 测试（新增 9 项：超 15 分钟仍提醒、`allowed` 不清 pending、`denied` 清 pending、`ask-matched` 识别与配对、`detected` → `approval-resolved`、批量删除识别、会话结束丢弃、spool 段读取、collect 端到端 pending）+ 39 项界面检查通过。
- 真实数据验证（只读、写路径指向临时目录）：当前库 `pending=0` 正确（01:29 那条已审批）；把 11-20 真实日志副本当作当天日志回放，`network.ask-matched` 被识别为 `python123.io`，60 分钟后仍为 1 条。核对结果为"待确认事件全部有配对决策"，说明当前无挂起项。
- 版本升到 0.3.6-script，安装目录 `WbPetScript\0.3.6`，右键菜单版本号同步。

未验证：`network.ask-matched` 在用户点"拒绝"时的结果事件名（历史日志中只有 `approved`）；`sensitive-protection.detected` 存在 `toolCallId` 为空的情况（这类事件无法配对，按设计跳过）。

## 0.3.5，2026-11-30

按登录账号分开统计今日积分消耗。起因：本机 `sessions.user_id` 明确分两个账号（教师公益版 10 个会话 / 个人版 140 个会话），而旧 `update_daily_credits()` 把全部会话的累计消耗增量混进一个 `today`，切账号后互相串账。

- 分组：在只读事务里全表查 `SELECT id, user_id FROM sessions`（`session_usage` 遍历的是全部会话，不能只靠 `LIMIT 12` 的列表）；缺 `user_id` 列时全部归 `unknown`，不报错。
- 当前账号：`~/.workbuddy/storage/skeleton/account-snapshot.json` 的 `primary.uid`，该文件每次切换登录会刷新 `savedAt`（实测 11-30 15:18 更新）；读不到时依次退回 `plugin-account-state/*.json` 中 mtime 最新的 uid、最近活动会话的 user_id。
- 账号简称：当前账号用 `enterpriseName` 去掉 "WorkBuddy" 前缀（→"教育公益版"）；其他账号按 `~/.workbuddy/user-<uid>-personal` / `-<企业ID>` 目录后缀标"个人版"/"企业版"；都没有则用 uid 前 8 位。
- `credits-day.json` 结构从单账本 `date/base/today/since` 改为 `date/accounts/<uid>/{base,today,since}`。读到旧结构时整份重建，不把合并的 999 之类旧 today 归给任何账号；各账号今日消耗从升级时刻起算，`since` 如实标注，面板 ToolTip 显示。
- 面板 UsageText 改为"上下文 X% · <账号>今日 Y 积分"，无账号信息时回退到原来的"已观测使用"。state 里另附 `accounts` 各账号摘要，供诊断查看。
- 29 项 Python 测试（新增分账号互不串账、旧账本重建、快照/兜底判定、目录名标签、collect 端到端分组）+ 39 项界面检查通过。真实库隔离账本自检：两个 uid 各自成账，当前账号识别为 `12668ef7…`/教育公益版。
- 版本升到 0.3.5-script，安装目录 `WbPetScript\0.3.5`，右键菜单版本号同步。

未验证：客户端在同一天反复快速切换账号时快照刷新的即时性；`user_id` 为 NULL 的历史会话会归到 `unknown` 独立成账。

## 0.3.4，2026-11-29

把面板标题行的会话名称换成最近一条用户提问正文。数据源是 `~/.workbuddy/projects/<项目>/<会话ID>.jsonl`，结构为每行一条记录：`type=message`、`role=user`、`content[]` 里 `input_text.text` 是正文。

- 项目目录用 `sessions.cwd` 转 slug 定位（如 `E:/codes/wb-pet` → `e-codes-wb-pet`），找不到再按会话 ID 在 `projects/*/` 下搜。
- 清洗规则：优先取 `<user_query>...</user_query>` 之间的内容；没有该标签时剥掉 `<system-reminder>` 块；空白压成单行，截断到 200 字。避免把注入的上下文当成用户消息显示。
- 增量读：每个会话记住文件偏移，只读新增的完整行；文件被截断时从头重读；解析失败保留上次正文。只读打开，不写回。
- 面板 `TitleText` 已有 `TextTrimming=CharacterEllipsis` 和 ToolTip，长正文自动裁剪、悬停看全。新增界面检查两项：有 `prompt` 时显示正文、无 `prompt` 时回退标题。
- 诊断 ZIP 只写 `diagnostic.json`，不含 `state.json`，正文不会进诊断包。
- 23 项 Python 测试 + 38 项界面检查通过。版本升到 0.3.4-script，安装目录 `WbPetScript\0.3.4`，右键菜单版本号同步。

未验证：WorkBuddy 改变会话 jsonl 的存放路径或消息结构后需要重新适配。

## 0.3.3，2026-11-29

适配 WorkBuddy 5.12.1 主进程改名 `WorkBuddy-app.exe`。实测本机进程为 `WorkBuddy-app`（`D:\Program Files\WorkBuddy\versions\5.12.1\WorkBuddy-app.exe`），旧代码在 `collector._workbuddy_running()` 与 `Pet.ps1` 的 `Get-Process -Name WorkBuddy` 两处精确匹配 `workbuddy.exe`，导致 `state.json` 里 `app_running=false`，界面显示"等待 WorkBuddy"，且 90 秒后采集器自行退出。

- 用真实本机库做只读取证：`collector.py --once` 能正常读到当前会话、用量与 `db_ok=true`，仅 `app_running=false`，确认账号切换后数据库路径 `~/.workbuddy/workbuddy.db` 未变，问题只在进程名判定。
- 修复：`collector.py` 用 `WORKBUDDY_PROCESS_NAMES` 同时识别新旧进程名；`Pet.ps1` 改为 `Get-Process -Name WorkBuddy,WorkBuddy-app`。不误认 `WorkBuddyUpdateService.exe`。
- 新增 Python 测试 `test_workbuddy_process_names_old_and_new`，覆盖新旧名称、大小写与干扰进程；随包运行时全量测试与界面检查通过。
- 版本升到 0.3.3-script，安装目录改到 `WbPetScript\0.3.3`，快捷方式登记制照旧就地更新。

未验证：其他 WorkBuddy 后续版本再次改名的情况。

## 0.3.2，2026-11-20

新增空闲自动隐藏：默认 30 分钟没有新任务就把桌宠收起，来了新任务或等你确认的请求再自动露面。时长 1–240 分钟可调，右键菜单可整体关闭，开关和时长写进配置文件。

写这个功能时发现 0.3.0/0.3.1 的“隐藏到托盘”实际等于退出程序：主窗口用 `ShowDialog()` 打开，模态循环碰上 `Hide()` 会直接返回，脚本随后进 finally 把托盘和采集进程都清理掉。改用 `Application.Run($window)`（`ShutdownMode = OnMainWindowClose`）后隐藏与恢复才真正可用，进程只在 Close 时退出。

验证方式：

- 最小 WPF 实验对比两种宿主。`ShowDialog()` 下 `Hide()` 之后模态循环立即返回，即使同帧再 `Show()` 也回不来；`Application.Run()` 下 `Hide()` → 下一帧仍存活 → `Show()` 恢复、`ShowActivated = false` 生效、`Close()` 才结束循环。两次实验的窗口参数（无边框、透明、不进任务栏）与桌宠一致。
- 界面检查从 30 项增至 36 项。新增检查包含：空闲超时隐藏、新任务与确认请求露面、连续工作时任务 ID 变化、请求数量不变但内容变化、无效时间戳暂停空闲计时、时长归一化、45 分钟滑块与配置持久化。
- 判定逻辑抽成 `Get-AutoHideAction`，用构造的时间戳推进测试，不需要真实等 30 分钟。函数会更新空闲计时和上一条任务状态。
- 2026-11-21 复核：19 项 Python 采集测试和 36 项 WPF 检查通过。补上读取配置后的时长校验，以及菜单、托盘菜单、设置打开时暂停自动隐藏的判断。
- `tests/Test-Tools.ps1` 使用独立临时目录验证快捷方式重复启动不重写、移动后升级、不复活已删除入口、不覆盖同名其他程序；验证换图 DryRun、压缩 JSON 清单、损坏 PNG 拒绝、清单被锁时恢复旧图，以及嵌套 ASAR、未打包邻项、长元数据与越界拒绝。测试不修改真实桌面或真实客户端资源。
- GitHub 英文 Windows 环境发现 WSH 直接保存中文快捷方式文件名失败；改由 WSH 读写临时 ASCII 文件名，再用 .NET 复制到中文路径，兼容现有中文入口。

未验证：真实满 30 分钟的空闲计时（只验证判定与时间推进）；多显示器/多 DPI 下隐藏后重显的位置；同时开着 0.3.1 时新版会因单例互斥与采集端口占用而拒绝启动，必须先从托盘退出旧版。

## 0.3.1，2026-10-27

复现了 26.3% 被绘制为 0%、56% 被绘制为 100% 的问题。原因是 PowerShell 在 Math.Min/Max 的整数边界下选择整数重载，将小数比例取整。改用 double 边界，并修复透明度与角色缩放中的相同写法。

更新后的 30 项界面检查通过。其中新增的 15 项使用实际 WPF 布局宽度验证 0%、26.3%、50%、56%、100%，覆盖 10、11、18 三种字号；同时校验显示文字与比例一致。另校验控件实际透明度为 0.7、实际角色缩放为 0.6，而不仅检查保存配置中的数值。此前只检查状态和设置数值，没有检验进度条像素宽度，因此漏掉了这一问题。

本轮没有修改数据库采集逻辑，不将本机布局验证等同于所有 DPI/显示器组合的实机验收。

## 0.3.0，2026-10-25

日期：2026-10-25。验证平台为当前开发机；尚未在另一台 Windows 11 主机验收。

## 已验证

- Windows PowerShell 5.1 可加载纯 XAML 的 WPF 界面，不现场编译 C#，不使用 .NET 10 应用宿主。
- 13 项界面/设置检查：工作、待命、未读、待确认、任务错误、过期状态隐藏用量、恢复、完成事件、错误事件、三个设置滑块及保存、诊断 ZIP、托盘 ICO、隐藏时停止动画。
- 10 项随包运行时采集测试：Python 与 SQLite 可加载、特殊字符路径与只读数据库保持不变、缺少 unread、正常 unread、完成事件保留、缺库恢复、SQL 错误信息、端口占用不覆盖状态及接手、父进程退出清理、持续采集异常后恢复。
- SQLite 实际加载版本为 3.53.4。随包解释器使用隔离的标准库与扩展目录，不依赖本机 Python PATH、pip、Codex 或 WorkBuddy 自带的开发环境。
- 首次复制与重复复制测试使用工作区内的独立目标目录；每个文件按 manifest SHA256 校验，不复制源 ACL/SACL。没有替用户执行真实安装、修改现有桌面快捷方式或停止原桌宠。
- 随包 python.exe、pythonw.exe、python312.dll 保持供应方原始二进制，开发机验证签名有效，签名主体 OpenAI OpCo, LLC。供应方签名不代表对本项目的背书，也不保证所有系统策略都放行。

## 范围与限制

这次去掉的是自制 WbPet.exe 和 .NET 10 自包含运行时；界面与采集代码分别是 PowerShell 和 Python 脚本。包内仍有供应方解释器、原生 DLL，仍需要普通用户读写自己的数据目录。

未完成：目标 Win11 上的真实点击启动、长时间 CPU/内存对比、实际多显示器/DPI 拖动测试、所有企业安全策略验证。界面沿用旧版 XAML 与形象，动画限制为 20 FPS；这不等于已经测得特定性能数字。

VBS、PowerShell 和原生 DLL 都可能被系统策略限制。启动器只为本次 PowerShell 进程指定 ExecutionPolicy Bypass，保持 Windows 的全局策略、Defender、SmartScreen 和原目录权限不变。不能承诺“任何主机绝对无提示”。

发布包不生成自己的未知发布者 EXE，不要求用户购买代码签名，不要求安装 SDK、Python 或额外 .NET 运行时。此结论与目标机器是否允许脚本执行是不同事项。

代码可在包内直接查看，原 C# 仓库未被本次重构覆盖。个人配置兼容原 WbPet 配置，第一次使用前需从托盘退出旧桌宠以释放共享单例与端口。


## 2026-12-02 审查补充

旧数据库缺少账号归属时保留未归属的已观测积分，不套用当前账号名称。升级停止旧进程限制在当前 Windows 会话内，并跳过启动器自身。仅新包 Start.vbs 执行升级接管，快捷方式仍直接启动其指向的版本。
