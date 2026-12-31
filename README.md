# WorkBuddy 桌宠：脚本版 0.3.7

0.3.7 修好“更新了版本，双击快捷方式跑的还是旧版”这件事。原因是单实例互斥：旧版本的宿主进程还占着锁，新版本一启动就被顶回去，用户看到的始终是那个旧进程。现在启动器在拉起新实例之前，先把别的版本目录下的宿主停掉并等它和采集器退出，再启动当前版本——从新包运行 Start.vbs 才会切换版本；已有快捷方式直接启动其指向的版本。同一版本重复双击时提示会直接报出正在运行的版本号，不用再猜。

0.3.6 的提醒修复保持不变：审计日志里各类确认事件命名不统一（`file-safety.needs-approval`、`network.ask-matched`、`sensitive-protection.detected`），旧版只认第一种；现已按后缀识别待确认与已决定事件，挂起期延长到 24 小时并连前一天日志一起读，会话结束（completed/archived/error）后用状态收尾，避免客户端崩溃留下的孤儿确认一直挂着。

0.3.5 把今日积分消耗按登录账号分开统计：用 `sessions.user_id` 把会话归到账号，每个账号独立增量记账；面板只显示当前登录账号的今日消耗（如"教育公益版今日 12.5 积分"），鼠标悬停可看统计起点。当前账号取自客户端切换登录时会刷新的 `~/.workbuddy/storage/skeleton/account-snapshot.json`，读不到时退回最近活动会话所属账号。**升级后旧的单账本会重建，各账号今日消耗从升级时刻重新起算**，不再把两个账号混在一起。

0.3.4 把面板上的会话标题换成你最近发给 WorkBuddy 的那条消息正文：压成一行、最多 200 字，超出部分由面板省略号裁掉，鼠标悬停可看全。正文来自本机 `~/.workbuddy/projects/<项目>/<会话ID>.jsonl`，只增量读新增行，不联网、不写回、不进诊断包；读不到时回退到原来的会话标题。0.3.3 适配 WorkBuddy 5.12 主进程改名 `WorkBuddy-app.exe`（新旧名称都认，不再卡在"等待 WorkBuddy"），0.3.2 的空闲自动隐藏（默认 30 分钟，1–240 分钟可调，右键可关）和 0.3.1 修复的进度条比例、面板透明度、角色缩放取整保持不变。更新时退出旧桌宠，从新完整包的 Start.vbs 启动一次；托盘版本应显示 0.3.7-script。

当前主分支使用 Windows PowerShell 5.1 / WPF 界面和 Python 后台采集。之前的 C#/.NET 实现保留在 Git 提交历史中。

## 使用

1. 先从托盘退出旧版桌宠。
2. 完整解压 ZIP，双击 Start.vbs。系统禁用 VBS 时可用 Start.cmd。
3. 首次会复制到当前用户 LocalAppData/Programs/WbPetScript/0.3.7，并创建“WorkBuddy 桌宠（脚本版）”桌面快捷方式。以后从这个快捷方式启动。

不需要安装 Python、.NET SDK 或运行时，不需要购买签名，不申请管理员权限。自己的界面和采集代码是可阅读的 ps1/py 文件，没有生成自己的 WbPet.exe。随包的 Python 解释器保留供应方签名；SQLite 版本固定为 3.53.4。

功能：现有形象和气泡、任务状态/用量/积分、完成和待确认提醒、缺少 unread 字段兼容、拖动、字号/角色大小/面板透明度、总在最前、显示隐藏与托盘、空闲自动隐藏、自动查找启动 WorkBuddy、诊断 ZIP。隐藏时停止动画。普通配置和积分记录沿用原 WbPet 数据目录。WorkBuddy 已运行后关闭时，桌宠会在启动宽限期过后跟随退出；未打开 WorkBuddy 时会显示等待。右键可关闭自动启动 WorkBuddy。

自动隐藏只认两类信号：有任务正在跑，或者有等你确认的请求。这两样都没有、且连续 30 分钟（可调）没变化，桌宠才收起来。任务开跑或冒出新的确认请求时自动露面，用 `ShowActivated = false` 显示，不抢键盘焦点；任务完成、有未读结果的托盘气泡照旧，但不会把桌宠从收起状态弹出来。读数中断、WorkBuddy 没开、正在操作右键菜单时一律不判定，免得因为采不到数误藏或误弹。

脚本版不等于 Windows 免检版。系统策略仍可能禁止脚本或 DLL；未知环境的 SmartScreen/Smart App Control 提示无法保证全部消失。目标电脑需实际验证，不能把本机测试当成跨机认证。不要为此全局关闭防护。

代码不联网、不使用 WorkBuddy 登录凭据，只读 WorkBuddy 本地数据库、审计日志、会话正文文件（仅取当前会话最新一条用户提问，增量读、不写回）以及账号快照与按账号命名的目录名（用于判定当前账号和显示简称）。诊断 ZIP 只包含版本与路径等诊断信息，不含会话正文或数据库副本。第一次启动会读取自己的配置；配置保存失败会记录为错误，不修改对方数据库。

完整验证记录见 VERIFY.md。原始源码位于 app/ 和 Launch.ps1。此包优先为当前用户的自用场景验证；公开分发时请遵循 NOTICE.md 的形象许可，并使用占位图。

## 开发与打包

仓库随带应用局部 Python 运行时。直接下载并完整解压源代码即可运行，无需在系统安装 Python 或 .NET SDK。公开仓库与默认发布包只提供中性占位图；私人形象 `app/Assets/mascot.local.png` 不提交。

```bat
runtime\python.exe -I -S -m unittest discover -s tests -p test_*.py -v
powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File tests\Test-Ui.ps1
runtime\python.exe -I -S tools\package.py
```

打包会生成 SHA256 清单和完整 ZIP。私有形象默认排除；仅个人打包时可显式增加 `--include-local-artwork`，该个人 ZIP 不应上传到公开仓库。

想用官方形象不必互相传图：在目标机器上执行 `powershell -NoProfile -ExecutionPolicy Bypass -File tools\Sync-Mascot.ps1`，它从本机 WorkBuddy 客户端取出官方 mascot，写入 `app\Assets\mascot.local.png`，并同步更新 MANIFEST 里该文件的哈希（不更新哈希，启动器会判包被改而拒绝启动）。脚本自己找安装目录（运行进程 → 卸载注册表 → App Paths → 各盘 Program Files），也可以用 `-InstallRoot` 指定；`-DryRun` 只列候选不写盘；本机没装客户端时用 `-Source <png>` 指定现成图片。写完后从托盘退出旧桌宠，重新跑 Start.vbs。

修改代码后，运行打包命令刷新 MANIFEST.json；启动器会拒绝校验不匹配的源文件。随后退出旧桌宠，从 Start.vbs 重新启动以部署新版。Make-Shortcut.ps1 是可选的原地运行入口，直接指向当前目录。

正式版请到 [Releases](https://github.com/h3y12/WorkBuddy-Pet/releases) 下载带有 `win-x64.zip` 后缀的完整包。若尚无正式版，可从 [Actions](https://github.com/h3y12/WorkBuddy-Pet/actions/workflows/build.yml) 最近成功的构建下载临时产物（保留 30 天）。完整包自带 Python，首次启动也无需联网。

维护者可在 Actions → script-win-x64 → Run workflow 选择 main，勾选 Publish 后运行。测试和打包通过后，工作流核对 ZIP 的 SHA256 和版本号，发布对应的版本标签、完整包与校验文件。日常推送只做验证，已发布版本不会自动覆盖。
