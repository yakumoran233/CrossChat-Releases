> 📢 **软件交流群 QQ 群号：1138019894**（开源免费 · 使用交流 · 问题反馈）

# 更好的聊天互通（CrossChat）—— 方舟：生存飞升（ASA）跨服聊天 + QQ 群互通

> 软件现名「**更好的聊天互通**」，exe 文件名仍为 `CrossChat.exe`，方便直接覆盖旧版。
> 开源仓库：<https://github.com/yakumoran233/CrossChat-Releases> · 许可证：MIT

## 下载与快速开始（v1.9.3）

- **最新发布页**：<https://github.com/yakumoran233/CrossChat-Releases/releases/latest>
  - `CrossChat-<版本号>.exe`：**精简本体**（约 13.5 MiB，内置 `CrossChat.dll`，单文件免 Python）。
  - `CrossChat-mapdata-<版本号>.zip`：**地图数据包**（约 10.2 MiB，资源分布 / 龙刷新密度图按需下载）。
- **地图数据包按需一键部署**：本体首次打开默认不带分布图数据。需要时打开面板 →「资源分布 / 龙刷新密度图」卡片 → 点「**一键下载部署地图数据包**」，程序会自动从 GitHub Releases + 国内加速镜像（`gh-proxy.com` / `ghproxy.net` / `ghfast.top`）下载并校验 SHA-256、解压热加载并自动开启功能，无需重启；也可把 `CrossChat-mapdata-*.zip` 放到 exe 同目录实现**离线一键安装**。
- **分布数据不受后续一键更新影响**：地图数据装在 exe 同级的 `mapdata\` 目录（与 `config.json` 同为外部数据）。面板右上角「检查更新」一键下载新版本体时只替换 `CrossChat.exe`（自动留 `.bak` 备份），绝不触碰 `mapdata\`、`map_cache\` 和 `config.json`。
- **面板在线自更新**：顶栏 QQ 连接状态左侧有「检查更新」按钮（有新版时橙色高亮），可查看更新日志、一键下载自动替换重启，QQ 与 SnowLuma 保持后台在线不掉线。发布脚本见 `scripts/publish_release.py`（GitHub 凭据从本机 `git credential` 或 `GITHUB_TOKEN` 环境变量读取，不写死）。
- **ARK 官方更新 Discord 预填**：默认预填官方 ARK Discord 的「ASA PC 补丁」频道 `735188487615283232`。填入 Bot Token 后若机器人不在官方大群（403/404），把官方补丁频道「关注(Follow)」到自己服务器的频道，再点面板上「自动识别我的接收频道」即可自动填好你自己的接收频道 ID，无需手动复制。

## 从源码构建

```bash
python -m pip install -r bridge/requirements.txt pyinstaller
# 方式一：直接双击 build_exe.bat（自动打精简本体，不含 mapdata）
# 方式二：一键构建 + 发布 GitHub Release（需本机已登录 git/GitHub 凭据）
python scripts/publish_release.py
```


针对“方舟：飞升 服务器管理器”的多地图实例（`D:\asmdata\Servers\ServerN`、每张地图一个 `ArkAscendedServer.exe` 进程）设计的跨服聊天方案：

- **跨地图公屏聊天互通**：A 地图公屏说话，所有其它地图的玩家聊天栏都能看到（`[[地图名]] [部落] 玩家: 内容`）。
- **跨服聊天颜色可自选**：面板「跨服聊天颜色」里用选色器（或直接填 RGBA）分别设置 **地图名 / 玩家名 / 部落名 / 消息内容** 四种颜色，通过游戏内 `<RichColor>` 富文本生效；VIP / 称号颜色不处理，可一键恢复默认或整体关闭。
- **QQ 群 ↔ 游戏 双向聊天**：游戏公屏 → QQ 群；QQ 群消息 → 所有地图聊天栏（`[[群]] 昵称: 内容`）。
- **多 QQ 机器人账号绑定**：面板「QQ 机器人账号绑定」可添加多条 OneBot 连接（每条对应一个登录的 QQ 机器人号），每个机器人号各自设置要发送的群号；连接成功后会自动查询实际登录的 QQ 号并在面板显示；「绑定 QQ」填了预期号而实际登录不一致时，该连接自动暂停并告警，避免用错号发错群。
- **游戏内绑定 + 群里查信息 / 踢下线**：在游戏公屏输入 `/bdqq 123456789`、`bdqq123456789`、`bd123456789`、`绑定123456789` 等都能绑定（带不带 `/`、有没有空格都识别），`/bdqq 解绑`、`绑定解绑` 解除；在 QQ 群里发「我的信息」，机器人 @ 你并返回角色卡片（默认只显示角色名字/等级/部落名称/所在地图/角色ID/累计在线/最后上线，部落ID/SteamID/绑定方式/绑定时间/归属地默认不显示，可在面板「功能开关 → 我的信息卡片显示内容」逐个打开）；在群里发「下线」，服务器通过 RCON 把该角色强制踢下线。
- **定时清野 / 存档**：面板里可设每日时刻或每隔 N 分钟自动执行 `DestroyWildDinos`（清理野生恐龙，不影响已驯服的龙）和/或 `SaveWorld`（存档），支持到点前倒计时公告（如提前 10/5/1 分钟在目标地图公屏广播，`{minutes}` 替换为剩余分钟）；可立即手动执行一次。RCON 端口/密码既可手填，也会自动读取各实例的 `GameUserSettings.ini`（`RCONEnabled` / `RCONPort` / `ServerAdminPassword`）。
- **游戏事件 → QQ 群**：上线 / 下线 / 驯服恐龙（支持数字或中文部落名，如 `Human of Tribe 无敌测试 Tamed a Karkinos - Lvl 7`）/ 玩家被击杀 / 己方恐龙被击杀（显示成「<部落名>部落的龙」，如 `无敌测试部落的巨蟹 - Lvl 7 被 可憎雪人 - Lvl 150 击杀了`）/ 冰冻（收龙）。**自己人杀自己龙**（同部落玩家击杀己方恐龙）默认**不播报**，可在功能开关里单独勾选「自己人杀自己龙也要通知」；自己骑着龙杀自己龙本来就不会播报。**开服器名字识别**：读取实例根目录同级 `Profiles\*.profile` 的 `ProfileName`（JB、WE 等），在「地图与日志」里显示每张地图对应开服器哪个标签页（如 `Server6 → WE`），可一键「按开服器名字填入显示名」；显示名留空时 QQ/跨服消息自动用 JB、WE 这些名字代替 ServerN。
- **服务器开服提醒（QQ 群）**：监听各实例 `ShooterGame.log`，出现 `Server has completed startup and is now advertising for join`（服务器启动完成、可以进服）时自动发群，默认文案 `[[地图名]] 服务器已开服，可以进服啦`；日志里的服务器名也可用 `{server}` 占位符。旧日志（超过 `server_started_max_age_sec` 秒）不会误发；服务器重启后日志被改名备份 / 重建也能继续监听；地图日志路径留空时会按 `servers_root\<地图标识>` 自动推导。
- **自动开服监控（可选，默认关闭）**：**默认用「本机检测」**——枚举 `ArkAscendedServer.exe` 进程 + 读各实例 `ShooterGame.log`，按开服器图标语义给出 🟢 运行中 / 🟡 正在开服或关闭中 / 🔴 没开服（不联网、不需要买网页面板）；检测到 🔴 时可按开关发 QQ 群**停服提醒**（模板 `server_stopped`，同一次停服只发一次）。「小灰灰 web 管理」网页面板是**别人的收费功能**，仅作**可选方式**：自己购买了并在开服器启用后，可在面板把检测方式改为「网页面板 API」并**自行填写**面板地址和网页管理员密码，发现 `Stopped` 时自动调用 `POST /api/server/start` 重新开服（带冷却、只监控指定服务器名、立即检测一次、401 提示）；**选了网页面板就只查网页面板，不再检测本机开服器**。出厂默认不预填任何面板地址/密码（`base_url`、`key` 均为空）。
- **生物名称中英文可切换**：内置 396 条生物中英文对照（数据来自 <https://www.ark.run/dinos> 导出表 + 少量活动变体人工补充），击杀/驯服/冰冻通知里的龙名可选 **中文 / English / 中英双语**，面板保存即生效。
- **ARK 官方更新公告订阅（可选，默认关闭）**：移植自 `ark_patch_watch`，在面板「功能开关」勾选「订阅 ARK 官方更新公告」即可：定时监测 dinoindex 补丁追踪和官方论坛 Server 帖（免费、免登录、服务器不用装任何客户端）；可选填 Discord Bot Token + 接收频道 ID（最快，官方 Discord 小版本补丁）和本机 SteamCMD 路径（查 ASA 服务端 buildid，常比文字公告更早）。检测到版本变化自动发 QQ 群（同版本跨源去重，不会重复刷屏）；**推送到面板里单独填写的「更新公告推送群号」窗口**（中英文逗号分隔可填多个群，留空 = 不推送，不会发到机器人绑定群）；首次只记录当前版本为基线，不推送；「立即检测更新」可手动测试。**服务器不需要安装 Discord 客户端**，只要能出站 HTTPS 访问 `discord.com`；Discord 只在自己电脑上配置一次即可。
- **民间汉化补丁更新监控（v1.8.2，默认关闭）**：面板独立卡片「民间汉化补丁更新监控」定时读取飞书汉化补丁更新日志（默认 <https://my.feishu.cn/wiki/Uoa2wrkEVi7S5skfpZuc2To2nBd>），自动识别最新 `heading4` 版本标题与 bullet 更新条目，检测到新版本时把更新日志 + 更新文件下载链接（默认 <https://my.feishu.cn/wiki/ZipZwbSwZipThMkiFrHcibeCn6e>）发到**汉化补丁专属推送群号**（`hanhua_update.group_ids`，与官方更新群、资源分布群互不影响）。支持独立开关、检测间隔（秒，30~86400，默认 300）、立即检测、测试推送（支持未保存的草稿群号）；首次只记录基线不推送，发群失败保留基线下轮重试。
- **资源分布 / 龙刷新密度图（v1.8.2，数据升级为 Wikily，个人 QQ 号即可用）**：在 QQ 群里发 `/分布 畸变 聚合物` 查资源、`/分布 龙国 麒麟` 查龙刷新点（`/刷龙` 已去掉，统一用 `/分布`），机器人直接把分布图（JPEG 图片 + 一行摘要）发回群里；**红 = 刷新最多、橙 = 中等、绿 = 少量**；也可以 `@机器人 龙国 水晶`、`@机器人 gd 聚合物` 省掉「分布」两个字。支持 10 张飞升（ASA）地图：孤岛、焦土、畸变、灭绝、中心岛、仙境、瓦尔盖罗、**失落之地（Lost Colony，`lost-colony`）**、龙之国度、**星耀（Astraeos，繁星）**；英文与简称都认（gd 孤岛 / jt 焦土 / mj 灭绝 / 瓦而·瓦儿·瓦盖 = 瓦尔盖罗 / 失落·sld = 失落之地 / **xy·fx = 星耀**）；俗称也认（白珍珠 = 硅珍珠，树脂 = 树脂，**南巨·南方 = 南方巨兽龙，马纳·玛娜·玛纳·跳跳 = 玛纳迦尔姆**）。`/地图` 看全部支持的地图，`@机器人` 看指令菜单。数据来自 **Wikily**（<https://wikily.gg/zh-cn/ark-survival-ascended>，底图瓦片 + 精确资源点位 + 刷怪权重矩形）。v1.9.0 起地图数据拆成独立数据包，面板一键部署后**本地离线可查、出图不联网**；后续更新本体 exe 不影响已部署的数据。**只需要目前登录的个人 QQ 号（NapCat / OneBot）即可，不需要官方 QQ 机器人审核**。资源分布有**单独的群号窗口**：只有在面板「资源分布 / 龙刷新 专用群号」里填写并保存的群，发 `/分布`、`@机器人`、`/地图` 才会响应，其它群（包括机器人绑定群）发这些指令不会理；面板里也能直接选地图/资源/龙名生成预览图，再一键发送到这些群（带缓存与发送记录）。功能本身还有独立开关「资源分布 / 龙刷新密度图查询」，可随时关闭。
- **QQ 接入方式二选一**：①「用自带 NapCat 一键部署 + 手机扫码登录」（默认，离线框架包已内置）；②「使用服务器上已登录好的 QQ 机器人框架」——复用其它 NapCat / Lagrange / go-cqhttp 等 OneBot v11 WebSocket 服务端，**不启动自带 NapCat、不用扫码**；面板提供「检测本机已登录的 QQ 机器人」自动扫描常见端口并识别 QQ 号，也可手动填 OneBot 地址 / Token / 群号。
- **Web 管理面板**：浏览器里改功能开关、消息模板、跨服颜色、机器人绑定、地图与 RCON、定时任务、插件部署，点「保存并应用」即时生效（不用重启）。
- **CrossChat.dll 面板一键部署（DLL 已内置）**：`CrossChat.exe` 里已打包好用 MSVC x64 + AsaApi 2.11 编译好的 `CrossChat.dll`，不用编译、不用上传。面板「游戏插件 CrossChat.dll 一键部署」带 **「🔍 自动寻找服务器路径」** 按钮：会读取开服器（ARK Server Manager）的 `userconfig.json` / `*.profile`、地图日志路径并浅扫磁盘，自动找出放各实例的文件夹（如 `G:\asmdata\Servers` 或 `D:\asmdata\Servers`）填好并保存；然后自动扫描该目录下所有装了 AsaApi 的实例，点一下就安装，把 `CrossChat.dll`、`CrossChat.dll.arkapi`、`PluginInfo.json` 复制过去，并为每个实例生成独立 `config.json`（已有配置不覆盖）；不装 AsaApi 的实例会跳过并说明。
- **运行日志**：程序运行日志**始终**写入 `logs\crosschat.log`（单文件 4MB × 4 份自动轮转；启动、插件连接/断开、QQ 连接、识别到的 QQ 号、清野/存档、群内下线、配置错误和未捕获异常都会记进去）。面板底部「运行日志」卡片可查看最近 200~2000 行、每 8 秒自动刷新、一键下载日志文件——服务器上测试报错时把日志发回来就能定位。
- **QQ 机器人一键部署（支持离线框架包）**：面板顶部「接入 QQ 群」卡片内置大按钮，点一下自动安装并配好 NapCat 本体（约 36MB，**不会下载 QQ**）。**发布压缩包内已附带 `frameworks\NapCat.Shell.zip`（v4.18.42）**：解压后和 `CrossChat.exe` 放在同一目录，点「一键部署 QQ 机器人」会直接用离线包安装（完全不用联网下载）；没有离线包时才自动联网下载。电脑上的 QQ 由用户自己安装（面板会检测电脑里是否已装 QQ，没装就给出官网下载按钮和「我已装好 QQ，继续」），装好后点启动自动写好 OneBot 配置、弹出手机 QQ 扫码二维码，扫码后自动显示「已连接」。不用 QQ 机器人可跳过这步。
- **双击即用的程序 `CrossChat.exe`**：已打包成单个 Windows 程序（v1.9.3 精简本体约 14 MiB，内置 Python、依赖与游戏插件 DLL；地图数据包约 10 MiB 按需一键部署），**不用装 Python、不用敲任何命令**。双击后浏览器自动弹出管理面板，在里面点按钮调参数即可；再次双击只会重新打开面板，不会重复启动；面板右上角有「退出程序」。最新 exe 请到 [Releases](https://github.com/yakumoran233/CrossChat-Releases/releases) 下载，或用 `build_exe.bat` / `scripts/publish_release.py` 自行打包。
- **命令行一键部署脚本**：`deploy\deploy_plugin.ps1` 同样可以扫描管理器下所有实例安装插件并合并机器人配置（不想用面板上传 DLL 时可以用它）。

> ⚠️ 交付说明：**`CrossChat.dll`（v1.1.0）已用 GitHub Actions（MSVC x64 + AsaApi 2.11）实际编译通过**，并已打包进 `CrossChat.exe`、项目根目录也随附一份，拿到后**不需要自己编译**。Python 机器人与面板部分已通过端到端自动化测试（`tests/test_e2e.py` 全部通过，覆盖颜色/RichColor、多机器人 QQ 绑定与自动识别、`/bdqq`/「我的信息」/「下线」、定时清野与倒计时公告、RCON 读取、DLL 上传与一键部署、运行日志接口，以及 v1.8.2 的 `/分布` 统一查资源与龙刷新、`@机器人` 省指令词、地图简称/俗称、资源分布/更新公告各自独立群号窗口、面板出图/发送/缓存接口等），打包出的 `CrossChat.exe` 也已在本机干净目录实测（内置 DLL 被识别、一键部署成功写入各实例文件、无 ArkApi 的实例跳过、重复双击重启面板、端口被占自动换端口、退出）。**尚未在真实 ARK 服务器里加载运行过**：游戏内颜色显示、真实 RCON 清野/踢人、多 QQ 号同时登录、插件加载是否报错需要你在服务器上实测，有问题把 `logs\crosschat.log` 和 AsaApi 日志发回来即可。

![管理面板预览](docs/ui-preview.png)

---

## 1. 架构

```
┌─────────────────────────── 游戏服务器（同一台 Windows 机器） ───────────────────────────┐
│                                                                                          │
│  地图A (Server2)            地图B (Server3)            地图C (Server4)                 │
│  ArkAscendedServer.exe      ArkAscendedServer.exe      ArkAscendedServer.exe            │
│   └ AsaApi                  └ AsaApi                  └ AsaApi                          │
│      └ Plugins\CrossChat\      └ Plugins\CrossChat\      └ Plugins\CrossChat\           │
│         CrossChat.dll            CrossChat.dll            CrossChat.dll                 │
│         config.json              config.json              config.json                   │
│              │  TCP 127.0.0.1:10101 (JSON 行协议)                                        │
│              └──────────────┬───────────────┴───────────────┘                           │
│                             ▼                                                            │
│                  crosschat-bot（Python，单进程）                                          │
│                  ├─ Hub：接收插件聊天 / 下发跨服与 QQ 消息（含 /bdqq 私聊回执）          │
│                  ├─ OneBot v11 多机器人客户端（WS）── NapCat / Lagrange 等 ── QQ 群     │
│                  │   （每条绑定一个机器人 QQ 号，自动识别登录号、只发各自绑定的群）     │
│                  ├─ RCON 客户端：定时清野 DestroyWildDinos / 存档 SaveWorld / 踢人       │
│                  ├─ 日志监听：各实例 ShooterGame\Saved\Logs\ShooterGame.log              │
│                  ├─ 玩家档案 player_bindings.json（/bdqq 绑定、在线时长、角色卡片）     │
│                  ├─ 插件部署器：上传/查找 CrossChat.dll → 一键复制到各实例 ArkApi       │
│                  └─ Web 管理面板 http://127.0.0.1:8080（颜色/绑定/定时/部署/运行日志）  │
└──────────────────────────────────────────────────────────────────────────────────────────┘
```

**为什么聊天走插件、事件走日志？**

- 聊天必须实时拦截和注入，只能由游戏内插件完成（Hook `AShooterPlayerController.ServerSendChatMessage_Implementation` 上报，`SendChatMessageToAll` 显示；跨服颜色用 `<RichColor>` 富文本；`/bdqq` 在插件里拦截，不广播到本地图、不进 QQ，只上报给机器人处理，机器人回执带 `target_eos` 只发给本人）。
- 上线/驯服/击杀这些内容游戏本来就会写进服务器日志（管理器命令行的 `-servergamelog -servergamelogincludetribelogs` 已经在写），直接用 Python 解析日志即可，插件只需要依赖 AsaApi 最稳定的几个接口，**兼容性和稳定性最好**。
- 清野/存档/踢人走游戏自带的 RCON 协议（`DestroyWildDinos` / `SaveWorld` / `KickPlayer`），不需要额外插件接口；RCON 没开时面板会明确提示，不影响聊天功能。
- 插件和机器人之间只有一条本机 TCP 长连接，断线自动重连；机器人挂了也不影响游戏本身。

---

## 2. 目录结构

```
CrossChat/
├─ CrossChat.exe                打包好的单文件程序（双击即用，不用装 Python，已内置 CrossChat.dll）
├─ build_exe.bat                重新打包 exe（需要本机 Python 3.9+）
├─ config.json / logs/ / player_bindings.json / napcat/  首次运行 CrossChat.exe 后自动生成在 exe 旁边
├─ CrossChat.dll                已编译好的 AsaApi 插件（已内置进 exe；单独放这里供命令行脚本或手动替换用）
├─ plugin/                      AsaApi 插件（C++）
│  ├─ src/Main.cpp              全部插件逻辑（聊天上报/下行、颜色、/bdqq 拦截、角色档案上报）
│  ├─ CMakeLists.txt            构建脚本（MSVC x64）
│  ├─ build.bat                 Windows 一键构建（自动拉取 AsaApi 头文件与 AsaApi.lib）
│  └─ configs/
│     ├─ PluginInfo.json        AsaApi 插件信息
│     └─ config.example.json    插件配置示例
├─ bridge/                      QQ 机器人 / 跨服中转 / 管理面板（Python 源码）
│  ├─ bot.py                    主程序（Hub、多机器人 OneBot、RCON、定时任务、插件部署、面板 API）
│  ├─ web/index.html            管理面板页面（颜色/绑定/地图/定时/插件部署/运行日志等全部卡片）
│  ├─ icon.ico                  程序图标（同时用于 exe）
│  ├─ version_info.txt          exe 的版本信息（右键属性里显示的说明）
│  ├─ dinosaur_names.json       内置生物中英文对照表（可自行增改）
│  ├─ requirements.txt          aiohttp
│  ├─ config.example.json       配置示例（含全部新字段：chat_colors / bindings / tasks / servers_root 等）
│  ├─ start_bot.bat             源码方式启动（自动建 venv、装依赖、打开管理面板）
│  ├─ napcat/                   用 start_bot.bat 时下载 QQ 机器人的默认目录（自动生成）
│  ├─ logs/crosschat.log        源码方式运行时的日志（自动生成，轮转保存）
│  ├─ player_bindings.json      角色档案与 QQ 绑定（自动生成，/bdqq 的绑定关系存这里）
│  └─ crosschat_napcat.json     QQ 机器人下载/安装状态记录（自动生成）
├─ deploy/
│  └─ deploy_plugin.ps1         命令行一键部署：扫描管理器所有实例 → 安装插件 + 合并配置
├─ tests/
│  └─ test_e2e.py               端到端测试（mock OneBot/RCON/插件、假 NapCat、颜色/绑定/清野/部署/日志）
├─ docs/ui-preview.png          管理面板预览（截图较早，最新面板见下文功能说明）
├─ dist/CrossChat.exe           打包输出（与根目录的 CrossChat.exe 相同）
└─ .github/workflows/build-plugin.yml   GitHub Actions 云端编译插件 DLL
```

---

## 3. 快速开始

### 第 0 步：拿到 `CrossChat\CrossChat.exe`（已经打包好，不用装 Python）

`CrossChat\CrossChat.exe` 就是管理面板 + 机器人程序的单文件版，**直接双击就能用**：

1. 双击 `CrossChat\CrossChat.exe`；
2. 稍等 1～3 秒，默认浏览器会自动弹出管理面板（就是上面截图那个画面）；
   - 如果浏览器没弹出：手动打开 <http://127.0.0.1:8080/>；如果 8080 被别的软件占用，程序会自动改用 8081（或 8082…）并把面板打开到对应地址，不用你操心；
3. 在面板里点按钮、改参数，改完点右下角「保存并应用」即可（菜单项都有中文说明）；
4. 用完后直接关掉浏览器页面不影响后台继续运行；想彻底退出就点面板右上角的 **「退出程序」**；
5. 下次再双击 `CrossChat.exe` 就行——如果它已经在后台运行，双击不会重复启动，只会把管理面板重新打开一次。

首次运行会在 `CrossChat.exe` 同目录自动生成：

- `config.json` —— 所有设置都存在这里（面板里保存即写入）；
- `logs\crosschat.log` —— 运行日志（面板底部「运行日志」可看可下载，出问题时把这个文件发给助手就能定位）；
- `player_bindings.json` —— 玩家角色档案与 QQ 绑定记录（`/bdqq` 绑定后出现，可删除重置）；
- `napcat\` —— 点面板「一键下载并安装 QQ 机器人」后才会出现；
- 面板上传的 `CrossChat.dll` 也保存在这里（用于一键部署到各实例）。

> 整个 `CrossChat` 文件夹可以复制到服务器上任意位置直接用，目标电脑**不需要安装 Python**。
> 如果 Windows 弹出蓝色提示「Windows 已保护你的电脑」（未签名程序的 SmartScreen 提示），点「更多信息」→「仍要运行」即可。
> 想自己重新打包（改了源码之后）：在装了 Python 3.9+ 的电脑上双击 `CrossChat\build_exe.bat`，完成后会生成新的 `CrossChat\CrossChat.exe`。

### 第 1 步：`CrossChat.dll` 已内置，无需编译

`CrossChat.exe` 里已打包用 **MSVC x64 + AsaApi 2.11** 编译好的 `CrossChat.dll`（v1.1.0，282 KB；也随项目根目录附了一份），打开面板就能直接点「一键部署到各服务器实例」。**不用上传、不用装 VS、不用 GitHub**。

只有下面两种情况才需要重新编译（改了插件源码，或你服务器的 AsaApi 版本不是 2.11 导致插件加载失败）：
- **GitHub Actions 云端编译**：把 `CrossChat` 目录推到 GitHub 仓库 → Actions → `build-crosschat-plugin` → Run workflow → 下载产物 `CrossChat-plugin-win64` 里的 `CrossChat.dll` → 在面板插件卡片里上传替换（或放到 `CrossChat.exe` 旁边）。工作流顶部的 `ASAAPI_TAG` 改成你的 AsaApi 版本号（如 `2.1`、`2.03`）。
- **本机 VS2022 编译**（需要 VS2022「使用 C++ 的桌面开发」+ CMake）：`cd CrossChat\plugin` 后运行 `build.bat`（自动克隆 `ArkServerApi/AsaApi`、下载 `AsaApi.lib`、CMake 编译），产物在 `plugin\build\Release\CrossChat.dll`；在面板上传它，或复制到 `CrossChat\CrossChat.dll` 后重新运行 `build_exe.bat` 把它内置进新 exe。
  - 注：插件编译选项为 C++20（`/std:c++20`），`plugin/shim/fmt/format.h` 是给 AsaApi 自带 fmt 做转发的头文件，不要删。

### 第 2 步：一键部署插件到管理器各实例（面板按钮，或命令行脚本）

**方式 A：管理面板里点按钮（推荐，不用敲命令）**

打开面板 → 找到底部 **「游戏插件 CrossChat.dll 一键部署」** 卡片：

1. 点 **「🔍 自动寻找服务器路径」**：程序会先读你输入框里的路径（开服器程序目录也行，它会读其中的 `userconfig.json` 找 `DataDir`/`Profiles`）、配置里各地图的日志路径，找不到再浅扫各磁盘（深度 4 层、跳过系统目录），把找到的「服务器实例根目录」填进输入框并自动保存；状态表会列出找到的实例。
   - 实例根目录 = 放 `Server1`、`Server2` 这些实例文件夹的上一级。用 ARK Server Manager 开服器时，默认就是数据目录下的 `Servers`（本机实测是 `G:\asmdata\Servers`，你服务器上大概率是 `D:\asmdata\Servers`）；**不要填开服器程序目录本身，也不要填 `ShooterGame\Saved` 存档目录**。
   - 也可以手动填；填完不用点底部「保存并应用」，直接点部署也会用输入框里的路径。
2. 卡片顶部会显示 **「DLL 已就绪（程序内置）」**，不用管；只有你自行编译了新版本才需要点「选择文件」→「⬆ 上传 CrossChat.dll（替换用）」替换（校验 MZ 头、大小 2KB~64MB，保存到 `CrossChat.exe` 旁边）；
3. 卡片里的状态表会列出扫到的实例（是否装了 `ArkApi`、是否已安装插件、插件是否在线）；点 **「刷新状态」** 可重新扫描；
4. 点 **「一键部署到各服务器实例」** 并确认 —— 如果根目录为空、填错或扫不到实例，程序会再自动寻找一次并用找到的目录；然后给每个实例：
   - 把 `CrossChat.dll`、`CrossChat.dll.arkapi` 复制到 `<实例>\ShooterGame\Binaries\Win64\ArkApi\Plugins\CrossChat\`；
   - 写入 `PluginInfo.json`；
   - 若该实例还没有插件 `config.json`，自动生成一份：`MapName` = 实例文件夹名（如 `Server2`），`HubPort` = 面板「连接设置」里的插件接入端口（默认 `10101`），`Token` 同面板设置，`ForwardModes = [0]`（已存在的 `config.json` 不会被覆盖）；
   - 没有 `ArkApi` 目录（未装 AsaApi）的实例会跳过并在结果里用红字说明。
5. 部署完按面板里的提示重启对应地图实例（或等 AsaApi 自动重载）生效。

> 如果某些实例的文件夹名不是 `Server2` 这种，部署后到面板「地图与日志」里核对每行的「地图标识」；它必须和插件 `config.json` 里的 `MapName` 一致（部署时自动用文件夹名作为 `MapName`，并在面板「运行状态」里能看到插件是否连上）。

**方式 B：命令行脚本（PowerShell，可在服务器上批量装）**

在服务器上以**管理员 PowerShell** 运行（路径按你的管理器实际安装位置修改，截图中是 `D:\asmdata\Servers\Server2`）：

```powershell
cd CrossChat\deploy
.\deploy_plugin.ps1 -ServersRoot "D:\asmdata\Servers"
```

> 若提示「在此系统上禁止运行脚本」（PowerShell 执行策略限制），改用：
> `powershell -ExecutionPolicy Bypass -File .\deploy_plugin.ps1 -ServersRoot "D:\asmdata\Servers"`

脚本会：

1. 找出 `D:\asmdata\Servers` 下所有包含 `ShooterGame\Binaries\Win64` 的实例（`Server1`、`Server2` …）；
2. 把 `CrossChat.dll`、`CrossChat.dll.arkapi`、`PluginInfo.json` 复制到
   `<实例>\ShooterGame\Binaries\Win64\ArkApi\Plugins\CrossChat\`；
3. 为该地图生成独立 `config.json`：`MapName` = 实例文件夹名（如 `Server2`），`HubPort` = `10101`；
4. 把每个实例的地图与日志路径合并进 `bridge\config.json`（已有条目不会被覆盖）。

> 用 `CrossChat.exe` 时配置文件在 `CrossChat\config.json`（不是 `bridge\config.json`），脚本合并的是源码方式的配置；exe 方式建议直接用上面「方式 A」的面板部署，或在面板里补填地图。

可选参数：

| 参数 | 说明 |
| --- | --- |
| `-HubPort 10101` | 插件连接的机器人接入端口（与机器人配置一致） |
| `-Token "xxx"` | 插件接入令牌；机器人面板里也要填同一个 |
| `-UpdatePluginConfig` | 强制重写各插件的 `config.json`（会保留地图标识） |
| `-Uninstall` | 只删除各实例的 `Plugins\CrossChat` 目录 |

> 前提：每个实例已经装好 **AsaApi**（即 `Binaries\Win64\ArkApi` 目录存在，管理器日志里的 `[API][info] SERVER ID` 说明已装）。
> 若实例缺少 `ArkApi` 目录，脚本会跳过并提示。

### 第 3 步：启动 CrossChat 机器人

**方式 A（推荐，不用装 Python）**：直接双击 `CrossChat\CrossChat.exe` —— 稍等 1～3 秒浏览器会自动弹出管理面板，同时开始监听插件接入端口 `127.0.0.1:10101`。配置存在 `CrossChat\config.json`。

**方式 B（源码运行，需要 Python 3.9+）**：

```bat
cd CrossChat\bridge
start_bot.bat
```

首次会自动创建虚拟环境并安装 `aiohttp`，启动后同样自动打开管理面板（<http://127.0.0.1:8080>）。配置存在 `bridge\config.json`。

> 两种方式二选一即可（读取的配置文件位置不同：exe 用 `CrossChat\config.json`，bat 用 `bridge\config.json`）；同一台电脑同时只能开一个（插件接入端口 10101 只能被一个程序占用）。

### 第 4 步：在面板里下载 QQ 机器人（只下机器人，不下载 QQ）

> 想用 QQ 群互通再做这步；暂时不用 QQ 群可以直接跳过，跨地图聊天照样能用。

**需要你先自己装好电脑版 QQ**（QQNT，官网 <https://im.qq.com/> 下载，一路点「下一步」即可；装完最好打开登录一次）。本程序**不会自动下载 QQ**（省掉约 2GB 的下载，也避免 QQ 下载源失效导致失败）。

打开管理面板，在最上面的 **「接入 QQ 群」** 卡片里先选 **「QQ 接入方式」**：
- 服务器上已经有登录着 QQ 的机器人框架（如其它 NapCat / Lagrange / go-cqhttp），想直接复用它：选 **「使用服务器上已登录好的 QQ 机器人框架（不扫码、不装 NapCat）」**，填它的 OneBot WS 地址/Token/群号（或点「检测本机已登录的 QQ 机器人」自动查找），保存即可，跳过下面自带 NapCat 的扫码流程；
- 没有其它框架、想用本程序自带 NapCat：保持 **「用自带 NapCat 一键部署 + 手机扫码登录」**，按下面步骤走：

先选好接入方式后，跟着大按钮走：

1. **点「⚡ 一键部署 QQ 机器人」**（没带离线包时按钮是「⬇ 下载 QQ 机器人程序（很小，不下载 QQ）」）
   发布压缩包内已附带 `frameworks\NapCat.Shell.zip`（v4.18.42，约 34MB）：解压后保持 `frameworks` 文件夹和 `CrossChat.exe` 在同一目录，面板会检测到并显示「已附带离线框架，不用下载」，点按钮直接从本地离线包安装（几秒钟完成，完全不联网）。如果没有离线包，则自动联网下载 NapCat 本体（约 36MB，通常 1～3 分钟；页面显示进度、MB 和速度，下载不顺会自动换线路、换仓库重试）。
2. **看卡片接下来提示什么：**
   - 电脑上还没装 QQ：卡片变成「还差一步：电脑上还没有安装 QQ」→ 点 **「① 去官网下载电脑版 QQ」**，装好后回到页面点 **「② 我已装好 QQ，继续」**（如果提示还没检测到，等 5 秒再点一次；QQ 装在非默认位置时，展开下面「高级选项」，在「QQ 程序路径」里填 `QQ.exe` 的完整路径并保存）；
   - 已经装了 QQ：卡片显示「✅ QQ 机器人程序已准备好」→ 点 **「▶ 启动 QQ 机器人并显示二维码」**。
3. **用手机 QQ 扫一扫登录**
   启动几秒后卡片上会直接出现**手机 QQ 扫一扫的二维码**。建议用**专门的小号**扫码（别用主号，第三方协议端有风控风险）。二维码过期会自动刷新；卡片上没出二维码时也会给出一个「网页登录」链接。
4. **扫码成功后卡片变绿「QQ 机器人已连接，大功告成！」**
   把机器人小号拉进你的群（并设为管理员，发群消息更稳），然后到下方 **「QQ 机器人账号绑定」** 卡片里，在第一行（备注名如「机器人 1」）填好 **目标群号**，点「保存并应用」；再点面板上的「发送测试消息到群」，群里收到消息就说明通了。这行里的「绑定 QQ」留 `0` 就行（程序会自动识别这个机器人实际登录的 QQ 号，在下面「实时连接状态」里显示出来）。

不用敲命令、不用自己找 NapCat、也不用改 OneBot 配置文件——`127.0.0.1:3001` 的 WebSocket 地址和令牌都是面板自动写好并和机器人对齐的。

**如果有多个 QQ 机器人号（多个号各发各的群）：**

- 在「QQ 机器人账号绑定」点 **「＋ 添加机器人」** 增加一行，每行填：备注名、该机器人的 OneBot WebSocket 地址（每个机器人号要用各自独立的端口，例如 `ws://127.0.0.1:3001`、`ws://127.0.0.1:3002`…，通常是再起一个 NapCat / Lagrange / go-cqhttp 实例并改成对应端口）、Access Token（可空）、**绑定 QQ**（填这个机器人登录的 QQ 号；填 `0` = 自动识别当前实际登录的号）、**目标群号**（这个机器人要发送的群，填 `0` 表示暂不发送）、是否启用；
- 连接建立后程序会调用 OneBot 的 `get_login_info` 自动识别实际登录的 QQ 号，实时显示在「实时连接状态」表里（状态列：已连接 / 未连接 / 登录 QQ 与绑定不一致已暂停 / 未启用）；
- 如果你在「绑定 QQ」里填了预期的 QQ 号，而实际登录的是另一个号，这条连接会自动**暂停收发**并在面板和运行日志里告警，防止拿错号发错群；把绑定改成实际号或换回对应 QQ 重新扫码即可恢复；
- 同一个机器人/同一个群只会接收发给它的消息；游戏→群的事件和聊天、定时公告会发给**每个已连接且填了群号**的机器人各自的群（在哪个群都能看到；不想让某个机器人发，就停用该行或把它的群号填 0）；群里发的消息只处理来自该机器人自己绑定的那个群的。

> 面板一键下载的 NapCat 只负责第一条绑定（默认 `127.0.0.1:3001`）。需要多号同时在线时，其它机器人号要自己再准备一个 OneBot 实现（第二个 NapCat 目录或 Lagrange 等），并把各自端口填到对应行里。只用一个小号的话，保持一行即可。

**其他要在面板里确认的：**

1. **地图与日志** → 确认每张地图的「显示名」（如 `Server2` → `龙域`）与「日志文件」路径是否正确（部署脚本/面板部署会自动填好）；要使用定时清野/存档或群里「下线」，还需要该地图的 **RCON** 可用（看「运行状态」表里的 RCON 列，显示「就绪」即可；未就绪时看悬停提示或运行日志里的原因，可在「地图与日志」里手填 RCON 主机/端口/密码）；
2. 点底部 **保存并应用** → 点 **发送测试消息到群**，群里能收到即表示 QQ 侧打通。

**关于下载源与高级选项：**
官方仓库 `NapNeko/NapCatQQ` 已在 2026-11 停止维护并清空了发布包，所以面板内置的是社区归档/续作仓库（默认 `XueyuanPang-Google/NapCatQQ` 等，失败自动换下一个）。万一这些源以后也失效，展开卡片底部的「高级选项」可以：
- 点「刷新下载源」重新探测，或在「下载源」下拉里手动换一个可用仓库；
- 在 `config.json` 的 `napcat.source` 里填其它 GitHub 仓库的 `作者/仓库名`（或完整 `https://github.com/作者/仓库` 地址），重启程序生效；
- 改「安装目录」（默认程序目录下的 `napcat`）、填「QQ 程序路径」（一般留空自动检测），或点「重新安装」「停止 QQ 机器人」；最下方有安装/启动日志可复制求助。

> 已经在用 Lagrange.OneBot / go-cqhttp 的用户可以完全跳过本步：直接在「QQ 机器人账号绑定」里填好它们的 WebSocket 地址、Token 与群号即可（一行一个机器人）。

### 第 5 步：重启各游戏实例使插件加载

用管理器逐个重启服务器实例（或下次重启时自动生效）。启动后在 AsaApi 日志/管理器日志里应能看到：

```
[CrossChat] CrossChat v1.1.0 正在加载...
[CrossChat] 已连接中转 127.0.0.1:10101 (地图: Server2)
```

管理面板「运行状态」里对应地图的「插件」变成 **已连接** 即部署成功。
进游戏在公屏打字，QQ 群应收到 `[[龙域]] 角色名: 内容`；在群里发消息，游戏聊天栏应出现 `[[群]] 群昵称: 内容`。
在游戏公屏输入 `/bdqq 123456789`，聊天栏应只给你自己弹出一行「绑定成功！…」；在群里发「我的信息」应收到角色卡片。

---

## 4. 插件配置与行为说明（`ArkApi\Plugins\CrossChat\config.json`）

部署脚本会自动生成，一般无需手动改：

| 字段 | 说明 |
| --- | --- |
| `MapName` | 本地图标识，必须与机器人面板里的「地图标识」一致（部署脚本用实例文件夹名） |
| `HubHost` / `HubPort` | 机器人接入地址，同机默认 `127.0.0.1` / `10101` |
| `Token` | 与机器人 `hub.token` 一致；为空则不校验 |
| `ServerPort` | 可选，本地图游戏端口，仅用于日志标记 |
| `HeartbeatSeconds` | 心跳间隔，默认 15 秒 |
| `ForwardModes` | 转发哪些聊天频道，默认 `[0]`（公屏 Global；`1`=部落、`2`=本地，按需再加） |

**插件（v1.1.0）行为要点：**

- **只上报/接收 `ForwardModes` 里的频道**；以 `/` 开头的普通指令（如 `/help`、`/tpc`）只在本地图生效，不跨服、不进 QQ；
- **`/bdqq` 特殊处理**：公屏输入 `/bdqq 123456789`（或 `/bdqq 解绑`）时，插件**不把它广播到本地图公屏**、不跨服、也不进 QQ 群，只把它连同角色身份（EOS/SteamID）上报给机器人；机器人的回执带 `target_eos` 字段时，插件用 `SendChatMessage` **只发给这个玩家本人**（绑定成功/失败提示只有自己能看到）；没有 `target_eos` 的普通消息仍用 `SendChatMessageToAll` 广播到本地图全部玩家；
- **角色档案上报**：每条聊天额外带上 `level`（角色等级）、`player_id`（角色ID）、`tribe`（部落名称）、`tribe_id`（部落ID），机器人用它们更新角色档案，群里「我的信息」卡片里的等级/部落/角色ID/部落ID 就来自这里；某个字段读取失败留空不影响聊天本身；
- **颜色与花括号转义**：跨服颜色由机器人把 `<RichColor Color="r,g,b,a">…</>`（0~1 浮点 RGBA）嵌进发送人/消息文本里下发，插件原样显示；因为 `FString::Format` 会把 `{` `}` 当作格式占位符，插件在发送前会把文本里的 `{`/`}` 各写成两份（`{{`/`}}`），所以消息里带花括号也不会发不出去；
- **下行协议**：`{"type":"chat","sender":"…","text":"…","target_eos":"…"}`；`target_eos` 为空或找不到对应玩家时退化为全服广播。

修改后需重启该地图或让 AsaApi 热重载插件（把新的 `CrossChat.dll.arkapi` 放进插件目录即可自动重载）。

---

## 5. 机器人配置与管理面板

所有配置都存在 `config.json`（双击 `CrossChat.exe` 运行时在 `CrossChat\config.json`；用 `start_bot.bat` 运行时在 `bridge\config.json`），**面板里改了保存即写入并热生效**（插件端口变更会自动重新监听；OneBot 地址变更会自动重连；地图/日志变化会重启日志监听）。

关键项：

| 项 | 说明 |
| --- | --- |
| `hub.host` / `hub.port` / `hub.token` | 插件接入地址、端口、令牌 |
| `onebot.bindings[]` | **多个 QQ 机器人绑定**（见下文）：每项 `id`、`name`（备注名）、`enabled`、`ws_url`、`access_token`、`bot_qq`（预期登录的 QQ 号，`0`=自动识别）、`group_id`（这个机器人发消息的目标群，`0`=暂不发送）。旧版单机器人字段 `onebot.ws_url / access_token / group_id / bot_qq` 仍保留并与 `bindings[0]` 同步，老配置启动时会自动迁移成第一条绑定 |
| `web.host` / `port` / `password` | 管理面板监听地址、端口、访问密码（留空不需要登录） |
| `features.*` | 各转发开关（游戏聊天→群、群聊天→游戏、跨地图互通、上下线、驯服、玩家被击杀、己方恐龙被击杀、`dino_killed_by_tribe` 自己人杀自己龙是否也通知（**默认 `false` 不通知**）、`tame_show_tribe` 驯服通知是否显示部落名（**默认 `false`**，开启后形如 `[[龙国]] 星辰远征军部落的迪亚波罗 驯服了 熔焰龙 - Lvl 217`）、冰冻、只读启动后的新日志、`resource_map` 资源分布 / 龙刷新密度图查询（**默认开**，但只有填了「资源分布 / 龙刷新 专用群号」的群才会响应）、去重秒数、不转发的前缀、`dinosaur_language` 生物名称语言） |
| `features.dinosaur_language` | 龙名显示语言：`zh` 中文（默认）、`en` 英文、`both` 中英双语 |
| `features.server_started` / `features.server_started_max_age_sec` | **开服提醒**开关（默认开）与旧日志容忍秒数（默认 900，范围 30~86400）：日志行时间戳（UTC）距今超过该秒数时视为旧日志、不提醒，避免机器人重启后把历史上已开服的日志又发一遍 |
| `templates.*` | 各类消息模板，花括号占位符见面板提示 |
| `chat_colors.*` | **跨服聊天颜色**：`enabled`（总开关）、`map`、`player`、`tribe`、`message`，取值 `"R,G,B,A"`（R/G/B 0~255，A 透明度 0~1，如 `"255,255,0,1"`） |
| `maps[]` | `name`（地图标识）、`alias`（显示名）、`log`（日志路径）、`enabled`、`rcon_host` / `rcon_port` / `rcon_password`（留空或 0 表示自动读取该实例 `GameUserSettings.ini`，手填则优先） |
| `servers_root` | 服务器实例根目录（如 `D:\asmdata\Servers`，放 `Server1`、`Server2` 这些实例文件夹的上一级），供面板一键部署插件、自动查找各实例的 `GameUserSettings.ini` 用；留空或填错时点「自动寻找服务器路径」即可自动找出并保存。**v1.5.0 起**：地图的 `log` 留空时也会按 `servers_root\<地图标识>\ShooterGame\Saved\Logs\ShooterGame.log` 自动推导日志路径（开服提醒 / 事件播报同样生效） |
| `auto_start.*` | **自动开服监控（默认关闭）**：`enabled`、`mode`（检测方式，二选一互斥：`local`=**默认**，只按本机开服器进程 + 日志检测，不联网；`panel`=只查网页面板 API「小灰灰 web 管理」，**收费可选功能**，选了它就不再检测本机开服器；旧配置里的 `auto` 会自动迁移成 `local`）、`base_url`（网页面板地址，仅 `panel` 用，**默认空，由用户自己填**；旧版写死的示例面板地址/密码组合会在读取配置时自动清空）、`key`（网页面板的密钥/网页管理员密码，仅 `panel` 用，**默认空**）、`interval_sec`（检测间隔，2~3600，默认 10）、`start_cooldown_sec`（同一实例两次自动开启的最小间隔，默认 20）、`request_timeout_sec`（请求超时，1~60，默认 8）、`only_names`（只监控指定的服务器名：可填开服器 profile 名 / 地图标识 / 显示名 / 实例文件夹名，空=全部）、`notify_group`（检测到已停止时发 QQ 群停服提醒，默认开） |
| `save_backup.*` | **存档文件备份（可选）**（见下文）：`enabled`（存档成功后是否额外备份 .ark 到指定目录，默认关闭）、`dir`（备份目录，完整绝对路径，如 `D:\CrossChatBackups`；程序在里面建 `CrossChatAutoSaves\<地图标识>\`）、`auto_delete_enabled`（⚠️ 危险：是否自动删除超过保留天数的旧备份，**默认关闭**）、`keep_days`（保留天数，1~3650，默认 7）、`wait_seconds`（RCON SaveWorld 返回后等几秒再复制，0~60，默认 1） |
| `tasks.*` | **定时清野 / 存档**（见下文）：`wipe_enabled`（定时 `DestroyWildDinos`）、`save_enabled`（定时 `SaveWorld`）、`mode`（`daily` 每日时刻 / `interval` 间隔）、`daily_times`（`["04:00","16:00"]`）、`interval_minutes`（1~10080）、`announce`（倒计时公告开关）、`announce_minutes`（`[10,5,1]`）、`wipe_text` / `save_text`（公告文案，`{minutes}` 替换为剩余分钟）、`target`（`all` 或某张地图标识） |
| `napcat.install_dir` | QQ 机器人程序目录，留空默认程序目录下的 `napcat`（可在面板「高级选项」改） |
| `napcat.mode` | QQ 接入方式：`builtin`（默认）= 用自带 NapCat 一键部署 + 手机扫码；`existing` = 使用服务器上已经登录好的 QQ 机器人框架（OneBot v11 WS，不启动自带 NapCat、不用扫码） |
| `ark_update.*` | **ARK 官方更新公告订阅（可选，默认关闭）**：`enabled`、`interval_sec`（30~86400，默认 120）、`use_dinoindex` / `use_forum`（免费源，默认开）、`discord_token` / `discord_channel_id`（可选 Discord 最快源）、`steamcmd_path`（可选 SteamCMD 构建号）、`notify_group`（检测到更新发 QQ 群，默认开）、`group_ids`（**更新公告推送群号**，整数数组；面板里用中英文逗号分隔填多个群，**留空 = 不推送**，只推送到这里列出的群，不再发到机器人绑定群）；状态存 `ark_update_state.json`，首次只记基线不推送 |
| `hanhua_update.*` | **民间汉化补丁更新监控（v1.8.2）**：`enabled`（开关，默认关）、`interval_sec`（检测间隔秒数，30~86400，默认 300）、`log_url`（飞书更新日志 Wiki 链接）、`file_url`（推送末尾附带的更新文件下载链接）、`group_ids`（**汉化补丁推送群号**，与官方更新群/资源分布群互不影响）；状态存 `hanhua_update_state.json`，首次只记基线不推送，发群失败下轮重试 |
| `resource_map.*` | **资源分布 / 龙刷新密度图（v1.8.2）**：`group_ids`（**资源分布专用群号**，整数数组；中英文逗号分隔可填多个，**只有这里列出的群**里 `/分布`、`@机器人`、`/地图` 才会被响应，也是面板「发送到群」的目标群；留空 = 任何群都不响应） |
| `napcat.source` | 下载源：`auto`（默认，按内置社区仓库顺序探测）或 `作者/仓库名`（也接受 `https://github.com/作者/仓库`，填了只试这个仓库） |
| `napcat.mirrors` | GitHub 直连失败时依次尝试的加速前缀，默认 `["https://ghfast.top/", "https://ghproxy.net/"]` |
| `napcat.qq_path` | 电脑版 QQ 的 `QQ.exe` 完整路径；留空 = 自动检测（注册表 + 常见安装路径）。QQ 装在非默认位置时才需要填 |

**跨服聊天颜色（`chat_colors`）**

- 生效范围：**跨服聊天**在其它地图聊天栏里的显示——地图名（`map`）、部落名（`tribe`，形如 `[部落名]`，见 `cross_map_message` 模板的 `{tribe}`）、消息内容（`message`），以及 QQ→游戏消息的群昵称（`player`）；QQ 群里的转发始终是纯文本，不带颜色标记。
- 实现方式：机器人把颜色转成 ARK 富文本 `<RichColor Color="r,g,b,a">文字</>`（0~1 浮点）放进**消息正文**，插件用 `SendChatMessageToAll(发言人, 正文)` 发送。**ARK 只解析消息正文里的富文本，发言人名（SenderName）按纯文本原样显示**——所以发言人只传纯文本玩家名（跨服）/「QQ群」（QQ 消息）/「系统」，颜色标签全部在正文里；v1.5.3 及更早把标签放发言人导致聊天栏露出 `<RichColor ...>` 乱码，v1.5.4 已修复。
- 注意：发言人=玩家名（纯文本）由游戏客户端按默认颜色显示，`chat_colors.player` 只影响 QQ→游戏消息的群昵称，以及自定义 `cross_map_message` 模板里用到 `{player}` 时。
- 默认值：地图 `255,255,0,1`（黄）、玩家 `255,255,255,1`（白）、部落 `255,0,0,1`（红）、消息 `0,128,255,1`（天蓝）；`enabled=false` 时按原样纯文本显示（等同关闭颜色）。
- 面板「跨服聊天颜色」卡片：点色块选颜色（自动保留透明度部分）或直接改右边 RGBA 文本，非法格式会回退原值并在左下角提示；「恢复默认颜色」一键还原；下方有效果预览（近似示意，真实效果以游戏内为准）。
- VIP / 称号颜色不处理：插件只把颜色加在它发出的名字/消息文本上，不读取也不修改游戏自身的 VIP 或称号显示。
- `tribe` 只在插件上报了部落名时才会出现；没上报时模板里的 `{tribe}` 为空，不影响显示。

**多个 QQ 机器人绑定（`onebot.bindings[]`）**

- 每条绑定对应一个 OneBot v11 正向 WebSocket 地址（一个登录的 QQ 机器人号）；`enabled=false` 的行不连接。
- 连接成功后客户端会调用 `get_login_info` 取实际登录的 `user_id` 与昵称，显示在面板「实时连接状态」里；`bot_qq=0` 表示「自动采用识别到的 QQ 号」，无需填写。
- 若 `bot_qq` 填了非 0 的预期 QQ 号而实际登录的 QQ 不一致：该条连接进入 `mismatch` 暂停状态——**不发送任何群消息、不处理群消息**，并在面板与运行日志里告警；修正绑定或换回对应 QQ 重新登录即可恢复。
- 发送规则：事件/聊天/公告通过每个「已连接、未 mismatch、`group_id>0`」的绑定，各发各自绑定的群号；群消息只处理 `group_id` 与消息来源群一致的机器人连接（其它群的消息不转发、不响应指令）；机器人自己发的消息（`user_id == self_id`）忽略。
- 群里回复类消息（`/状态`、`/帮助`、`我的信息`、`下线`、`/bdqq` 结果卡、`下线成功` 等）会 `@` 提问的群成员，并优先从收到该消息的那个机器人发出。
- 面板「QQ 机器人账号绑定」卡片可增删行、启停、单独保存绑定 QQ 与群号；修改绑定后「保存并应用」会自动重连 OneBot。
- 每个机器人号需要各自独立的 OneBot 端口（例如 3001、3002…）；使用面板一键下载的 NapCat 时只自动配置第一条绑定。

**RCON 与 `servers_root`（清野 / 存档 / 群里下线）**

- RCON 使用游戏自带的 Source RCON 协议（TCP，认证 + 执行命令），用的命令是游戏控制台原生命令：
  - 清野：`DestroyWildDinos`（清理野生恐龙，不影响已驯服的龙）；
  - 存档：`SaveWorld`；
  - 群里「下线」：`KickPlayer <EOS/SteamID>`（踢出指定玩家）。
- 某张地图的 RCON 配置来源（按优先级）：
  1. 面板「地图与日志」里手填的 `rcon_host` / `rcon_port` / `rcon_password`（端口 > 0 且填了密码就用手填的）；
  2. 否则自动读取该实例的 `ShooterGame\Saved\Config\WindowsServer\GameUserSettings.ini`（兼容 UTF-8/UTF-16 编码），读取 `RCONEnabled`、`RCONPort`、`ServerAdminPassword`；
  3. 实例目录通过地图的日志路径（向上找 `ShooterGame` 的上一层）或 `servers_root\<地图标识>` 查找。
- 因此要在游戏 `GameUserSettings.ini` 的 `[ServerSettings]` 里开启：`RCONEnabled=True`、`RCONPort=<端口>`、`ServerAdminPassword=<密码>`（密码同时用于管理员登录）；或者干脆在面板里手填。
- 「运行状态」表新增 RCON 列：显示「就绪 :端口」或未就绪原因（鼠标悬停看详情）；未就绪时清野/存档/群内下线会失败并在结果或日志里写明原因（例如「RCONEnabled=False」「没有 ServerAdminPassword」「没找到 GameUserSettings.ini」）。
- 安全提示：RCON 密码等同管理员密码，请勿把面板或 RCON 端口直接暴露到公网；默认只在本机使用。

**定时清野 / 存档（`tasks`）**

- 作用：到点后对目标地图通过 RCON 执行 `DestroyWildDinos`（`wipe_enabled` 控制）和/或 `SaveWorld`（`save_enabled` 控制）；两项同时开启时到点先清野再存档。面板「立即清理野生恐龙 / 立即存档」按钮走同一套逻辑，手动执行一次（不影响定时计划）。
- 时间模式：
  - `daily`：每天在 `daily_times` 的每个时刻执行（24 小时制 `HH:MM`，多个用英文/中文逗号或空格分隔，如 `04:00, 16:00`；非法时刻会被忽略）；
  - `interval`：每隔 `interval_minutes` 分钟执行一次（1~10080，保存/重启后从启动时刻重新计时）。
- 倒计时公告：`announce=true` 时，按 `announce_minutes`（如 `[10, 5, 1]`）在到点前向**目标地图**在线玩家广播公告文案（`wipe_text` / `save_text`，`{minutes}` 替换为剩余分钟；也可以用 `{分钟}` 占位符）。每轮每个提前量只发一次；公告走插件通道，因此对应地图插件需要已连接。
- `target`：`all` = 所有已连接的地图，或填某张地图的标识（如 `Server2`）只对那张图执行和公告（RCON 也只对目标地图发）。
- 面板「定时清野 / 存档（RCON）」卡片会显示下次执行时间、距下次还有多久，以及上一次执行结果（每张地图成功/失败原因），修改设置需点「保存并应用」后生效（立即重算下次执行时间）。
- 日志里会记录每次公告、清野/存档结果与失败原因（`logs\crosschat.log`）。面板「实时动态」的 300 条容量不会被 QQ 机器人未连接时的重连报错刷满：同一机器人断线/重连失败每 10 分钟最多记一条，重连成功会记「已连接」，所以到点执行的清野/存档记录不会被挤掉。
- **清理野生龙完成 QQ 提醒（`tasks.notify_qq`，默认开）**：每次清理（定时或「立即清理野生恐龙」按钮）等所有目标地图的 RCON 结果都回来后合并成一条发到 QQ 群：
  - 目标多张地图全部成功 → `所有服务器清理野生龙成功`（模板 `wipe_done_all`）；
  - 只有单张地图且成功 → `{地图显示名}清理野生龙成功`（模板 `wipe_done_one`，如 `孤岛清理野生龙成功`）；
  - 部分成功 / 全部失败 → `清理野生龙完成：X 张成功，Y 张失败（失败地图）` / `清理野生龙失败：…`（模板 `wipe_done_partial` / `wipe_done_failed`），方便发现哪张图 RCON 或服务器掉线。
  - 文案可在面板「消息模板」里改；不想让群里收到提醒可关掉复选框。
- 面板会分别保留「清理野生龙」和「存档」各自最近一次结果（`tasks.last_results`）——同一时刻既清野又存档时，存档结果不会再把清野结果覆盖掉；定时任务执行期间面板显示「正在执行定时任务…」。
- 注意：`daily` 模式按本机系统时间；**程序关闭期间错过的那次不会补跑**。若到点时电脑在睡眠 / 休眠 / 程序没运行，唤醒后比计划时间晚了不超过 **错过宽限期**（`tasks.missed_grace_minutes`，默认 15 分钟）才会立即补执行一次；超过宽限期（例如设 04:00、中午 12:00 才唤醒）则**直接跳过本次、不补跑**，顺延到下一个计划时间，并在日志/面板记录、按 `tasks.notify_qq` 发 QQ 群提醒（模板 `task_missed`），避免玩家在线时突然清龙。要确认定时真的跑了，看面板「实时动态」的 `定时任务到点：开始执行…` / `清理野生龙[xx] 成功` 或 `logs\crosschat.log`。
- **到点自动唤醒电脑（`tasks.wake_computer`，默认开）**：启用定时清野/存档后，程序会注册一个 Windows 计划任务 `CrossChatWakeTimer`（任务计划程序里可见，当前用户、无需管理员权限；属性带「唤醒计算机运行此任务」）。到达每日设定时刻（或间隔模式每个周期）时，由 Windows 自动把**睡眠/休眠**中的电脑唤醒并启动 `CrossChat.exe --wake-hold 120`（把系统保持清醒约 2 分钟），常驻的 CrossChat 在唤醒后 1 秒内执行清野/存档并备份/发 QQ 提醒；随后小进程退出、系统照常回到睡眠。**不需要 24 小时不关机不睡眠**。关闭定时任务、关闭「到点自动唤醒电脑」或正常退出程序时，会自动删除该唤醒任务，不留孤儿唤醒（程序被强杀时可能残留，重新启动或保存配置即可自动覆盖/清理）。
  - 前提条件：① 电脑处于**睡眠（S3）/休眠**，而不是完全关机（关机没进程也唤不醒）；② 电源选项「睡眠 → 允许唤醒定时器」为**启用**（面板状态区会检测并提示，改法：控制面板 → 电源选项 → 更改计划设置 → 更改高级电源设置 → 睡眠 → 允许唤醒定时器 → 启用；或管理员命令行 `powercfg /setacvalueindex SCHEME_CURRENT 238c9fa8-0aad-41ed-83f4-97be242c8f20 bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d 1`）；③ 主板/BIOS 支持 RTC 定时唤醒（多数家用/服务器主板默认支持；极少数机型/Modern Standby 机型可能不支持）。
  - 若面板提示「注册 Windows 唤醒任务失败」，可按提示用**管理员命令行**手动导入：`schtasks /Create /TN CrossChatWakeTimer /XML "<程序目录>\...\_wake_task.xml" /F`（XML 由程序自动生成）。
  - 万一没被唤醒（例如不支持定时唤醒）：超过 `tasks.missed_grace_minutes`（默认 15 分钟）才手动开机的话，本次任务会**跳过不补跑**，并在日志/QQ 提醒，不会出现中午突然清龙。
- **（可选，默认关闭）阻止 Windows 自动空闲睡眠（`runtime.prevent_sleep`）**：调用系统 `SetThreadExecutionState(ES_SYSTEM_REQUIRED)` 让电脑不因无人操作自动睡眠。一般用上面的「到点自动唤醒电脑」就够了，长期不睡也不是必需的；只有机器不支持定时唤醒时才建议勾选。只阻止空闲自动睡眠，屏幕仍可关闭，不影响手动睡眠/合盖策略；非 Windows 平台为空操作。
- 注意：定时按**运行本程序的这台电脑的系统时间**计算；`daily` 跨天时自动找下一个时刻。
- **「生效地图」下拉**（`tasks.target`）：下拉里会列出「全部地图（所有已连接）」以及每张地图，标签形如 `XJ · 仙境 · Server2`（开服器名字 · 显示名 · 地图标识），不再会因为输入框里已有 `all` 把其它候选项过滤掉；选某张地图后，「立即清理野生恐龙」「立即存档」和定时任务都只对那张地图生效，方便单独测试某张地图的清龙 / 存档。

**存档文件备份（`save_backup`，可选）与自动删除旧备份（⚠️ 危险）**

- 作用：每次存档（定时存档或点「立即存档」）在 RCON `SaveWorld` 成功后，把该地图实例 `ShooterGame\Saved\SavedArks\` 里的**当前主存档（只 1 份，如 `Aberration_WP.ark` / `Astraeos_WP.ark`）** 复制到**用户自己指定的备份目录**（`save_backup.dir`，通过面板「**选择文件夹…**」按钮弹出系统文件夹选择框选择，不用手填路径；默认空，必须自己选）。程序只创建/使用 `<备份目录>\CrossChatAutoSaves\<地图标识>\` 这一子目录，文件名固定为 `CrossChat_<原存档名>_<YYYYMMDD-HHMMSS>.ark`。
- **每次存档每张地图只多 1 个文件**：游戏（ARK）自己会定时轮转出很多历史备份快照（`<存档名>_DD.MM.YYYY_HH.MM.SS.ark`、`<存档名>_YYYYMMDD-HHMMSS.ark`），旧版会把它们连同主存档一起复制，导致点一次「立即存档」一个地图目录就冒出几十个文件；v1.9.1 起自动跳过所有历史快照（结果里会显示「已跳过游戏自带的 N 个历史备份快照」），也不会复制同目录其它地图的主存档。
- 备份时机：`SaveWorld` 返回后等待 `save_backup.wait_seconds`（默认 1 秒，给游戏落盘时间）再复制；备份成功/失败、自动删除结果都会写进「运行日志」并在面板「定时清野 / 存档」的上次执行结果里显示（💾/⚠️ 行）。备份失败不会把已成功的存档标成失败，但会在日志/状态里标 ⚠️ 提示原因（未选目录、非绝对路径、找不到实例目录或 `SavedArks`、复制失败等）。
- 注意 `.ark` 很大（一张图通常 100MB 以上，实测 `Astraeos_WP.ark` 约 139MB），每存一次就多一份拷贝；开启前确认备份盘空间充足，并合理设置保留天数。
- **自动删除旧备份**（`save_backup.auto_delete_enabled`，**默认关闭**，面板上以红底红字 ⚠️ 危险提示标出）：
  - 只删除 `<备份目录>\CrossChatAutoSaves\<地图>\` 里、文件名完全匹配 `CrossChat_<...>_YYYYMMDD-HHMMSS.ark`（本程序自动备份生成）且文件名时间戳早于 `keep_days`（默认 7 天）的**文件**；
  - 不会删除游戏自身存档（`ShooterGame\Saved\SavedArks` 里的 `.ark`）、开服器 / ARK Server Manager 的 `*.arkrbf`、其它软件保存的备份，也不会动 `CrossChatAutoSaves` 里任何命名不符合本程序格式的文件（如手动放进去的、其它工具生成的）；不删目录、不动备份目录之外的任何东西；
  - 删除不可恢复，请先确认备份目录和保留天数再开启。

**服务器开服提醒（v1.5.0）**

- 参考本机开服器（ARK Server Manager）的日志：服务器启动时先出现 `Server: "333测试" has successfully started!`，随后才出现 `Server has completed startup and is now advertising for join.`（此时玩家才能真正进服）。本提醒以**第二条**为触发点，即「可以进服了」才发群。
- 日期时间解析：日志行首时间戳（如 `[2026.12.26-15.40.37:427]`）是 **UTC**，程序按 UTC 计算它距现在多少秒；大于 `features.server_started_max_age_sec`（默认 900 秒）的旧日志直接跳过（日志里写 `[开服提醒] 跳过旧日志…`），不会在机器人重启 / 新监听日志时误报。
- 去重：同一张地图 60 秒内只提醒一次。
- 文案在面板「消息模板」里改（`server_started`），占位符 `{map}`（地图显示名）与 `{server}`（从 `has successfully started!` 那行读到的服务器名；没读到则为空）。
- 日志监听在 v1.5.0 里做了三处增强，重启 / 死服后的事件（开服提醒、死亡、驯龙等）不再丢：
  1. **以共享模式打开日志文件**（Windows `CreateFileW` + `FILE_SHARE_READ|WRITE|DELETE`）：不再阻止 ARK 开服时把 `ShooterGame.log` 改名备份成 `ShooterGame-backup-….log`；
  2. **自动发现日志被替换**：通过文件 `(st_dev, st_ino)` 判断当前句柄指向的文件是否已被改名 / 重建，若是则关闭旧句柄、重新打开新文件并**从头读完**；
  3. **等待中的新文件不再被跳过**：实例日志在启动初期还没生成时，等它出现后从头读，而不是 `seek` 到末尾漏掉最早的启动行。
- 地图的 `log` 留空时按 `servers_root\<地图标识>\ShooterGame\Saved\Logs\ShooterGame.log` 自动推导。

**自动开服监控（`auto_start`，可选，默认关闭）与服务器状态检测（绿 / 黄 / 红）**

面板「自动开服监控」卡片只有两种**互斥**检测方式（`auto_start.mode`）：

| 方式 | 说明 |
| --- | --- |
| `local`（**默认**） | **只按本机检测**：开服器进程 + 实例日志判 🟢/🟡/🔴，不联网、不需要购买网页面板、也不访问任何面板接口；检测到 🔴 时只按 `notify_group` 发 QQ 群停服提醒（不会自动点开服器按钮）。 |
| `panel`（**可选 · 收费功能**） | **只查网页面板 API**：「小灰灰 web 管理」是别人的收费功能，用户自己购买并在开服器启用后，在此方式下**自行填写** `base_url` 与 `key`（网页管理员密码；出厂默认均为空，不预填）。接口 `GET {base_url}/api/servers?key=…` → `[{ProfileId, Name, Status, StatusText, …}]`；发现 `Status == "Stopped"` 时按冷却规则调用 `POST {base_url}/api/server/start?id={ProfileId}&key=…` 自动开服。面板状态值：`Running`（绿）/ `Initializing`、`Stopping`、`Updating`（黄，启动或关闭中）/ `Stopped`（红）/ `Uninstalled`、`Unknown`。**选了 `panel` 就不再检测本机开服器**（不会退回本机检测，出错直接显示错误）。 |

旧配置里 `mode: "auto"` 或其他值会自动迁移为 `local`；旧版本写死的出厂默认面板地址/密码组合在读取/保存配置时会自动清空，避免把别人的面板地址预填给用户。

**本机检测（`local`，默认）如何对应开服器的绿 / 黄 / 红图标**（不读界面、不依赖截图，用系统进程 + 实例日志）：

1. 找出本机实例：读取开服器数据目录下的 `Profiles\*.profile`（`servers_root` 的上一级 `Profiles`，如 `G:\asmdata\Profiles`，含 `ProfileID` / `ProfileName` / `InstallDirectory`）→ 再扫 `servers_root` 下带 `ShooterGame\Binaries\Win64` 或 `Saved\Logs` 的实例文件夹 → 再合并「地图与日志」里配置的日志路径反推的实例目录。显示名优先级：地图别名 > 开服器 profile 名（如「测试」）> 地图标识 > 文件夹名；`only_names` 填其中任意一个都能匹配。
2. 进程判断（Windows 用进程快照 `CreateToolhelp32Snapshot` + `QueryFullProcessImageNameW`，不依赖 `wmic` / PowerShell）：枚举所有 `ArkAscendedServer.exe` 的完整路径，与 `<实例>\ShooterGame\Binaries\Win64\ArkAscendedServer.exe` 比对。
   - **没有该实例的进程 → 🔴 已停止（`Stopped`，红图标）**。
3. 进程存在时读该实例 `ShooterGame\Saved\Logs\ShooterGame.log` 的末尾（共享只读，不挡游戏写日志），只取最后一个 `Log file open` 之后（本次运行）的内容：
   - 出现 `has completed startup and is now advertising for join` 且日志最后 40 行没有关闭标记 → **🟢 运行中（`Running`，绿图标）**；
   - 进程在、还没出现 `advertising for join`（或日志尚未生成）→ **🟡 启动中（`Initializing`，黄图标）**；
   - 日志最后 40 行出现 `Closing by request` / `Log file closed` / `LogExit` / `Executing StaticShutdown` / `shutting down` / `Server has been shutdown` / `Bringing World … down` 等关闭标记 → **🟡 关闭中（`Stopping`，黄图标）**（本机实测开服器关服时日志会先出现 `Closing by request`、最后 `Log file closed`）。
4. 发现 🔴 已停止时（本机检测方式）：
   - 只要 `auto_start.notify_group` 为开（默认开），在**刚变成已停止的那一轮**发一条 QQ 群停服提醒（模板 `server_stopped`，默认 `[[{map}]] 服务器已停止运行（可能炸服了），请尽快处理！`），同一次停服不会反复刷屏；服务器重新起来后由上面的「开服提醒」再通知一次；
   - 本机检测**不会**调用任何面板接口、也不会自动开服；想自动开服请改选 `panel` 方式（收费功能）并填好地址与密码。
- 面板状态区会列出每台服务器带颜色的徽章（🟢/🟡/🔴 + 状态文字，鼠标悬停看判定依据）。「立即检测一次」（`POST /api/auto_start/check`）会按**当前面板里填写但未保存的设置**检测一轮（可先测小灰灰网页面板网址/密码是否可用，不必先保存），这种测试**只检测、不自动开服、不发停服提醒**；请求体不带 `auto_start` 时按已保存设置正式检测（检测到已停止会按冷却规则自动开服）。
- 不勾选「启用」时不会枚举进程、不会读日志，也不会访问任何面板。

**运行日志**

- 文件：exe 方式在 `CrossChat\logs\crosschat.log`，源码方式在 `bridge\logs\crosschat.log`；单文件上限 4MB，超过后自动轮转保留最近 4 份（`crosschat.log.1` … `.4`），UTF-8。
- 记录内容：启动参数与版本、面板/插件接入端口、插件连接/断开、OneBot 连接/重连/识别到的 QQ 号/不一致告警、NapCat 启停、配置保存、清野/存档/踢人结果、群内绑定与解绑、倒计时公告、所有 `WARNING`/`ERROR` 以及 Python 未捕获异常（主线程、后台线程、asyncio 事件循环都会写入）。
- 面板底部「运行日志」卡片：选择显示最后 200/400/1000/2000 行（每 8 秒自动刷新，点「刷新日志」立即刷新），「⬇ 下载日志文件」下载带时间戳的 `.log` 文件（如 `crosschat-log-20261226-214500.log`）。
- 对应接口：`GET /api/logs?lines=400`（返回最后 N 行文本、文件路径、大小）、`GET /api/logs/download`（附件下载）。
- 在服务器上测试遇到报错时，把下载的日志文件发回来即可定位。

**模板占位符**

| 模板 | 占位符 |
| --- | --- |
| `game_chat_to_qq` | `{map}` `{player}` `{message}` `{eos}` |
| `cross_map_message`（跨服消息在其它地图聊天栏的正文；发言人固定为玩家名纯文本） | `{map}`（带方括号的地图名，如 `[龙域]`）`{tribe}`（`[部落名]`，无部落为空）`{message}` `{player}`（玩家名，默认模板不用）`{eos}`；默认 `{tribe}{map}: {message}`，游戏里显示为 `小明: [部落][地图]: 内容` |
| `qq_to_game_message`（QQ 消息进入游戏后的正文；发言人固定为「QQ群」） | `{name}` 群昵称`{message}` 内容；默认 `{name}: {message}`，游戏里显示为 `QQ群: 群昵称: 内容` |
| `join` / `leave` | `{map}` `{player}` |
| `tame` | `{map}` `{player}` `{dino}` `{level}` `{tribe_id}`（部落名，兼容旧名；`tribe` 同值，数字或中文均可） |
| `player_death` | `{map}` `{player}` `{level}` `{tribe}` `{killer}` `{killer_level}` |
| `dino_killed` | `{map}` `{owner}`（已是「部落名+部落」，如 `无敌测试部落`）`{dino}` `{species}` `{level}` `{killer}` `{killer_level}`；默认模板 `[[{map}]] {owner}的{dino} - Lvl {level} 被 {killer} - Lvl {killer_level} 击杀了` |
| `freeze` | `{map}` `{player}` `{dino}` `{species}` `{level}` |
| `server_started`（开服提醒） | `{map}` `{server}`（日志里的服务器名，如 `333测试`）；默认 `[[{map}]] 服务器已开服，可以进服啦` |
| `server_stopped`（停服提醒，仅本机检测） | `{map}` `{server}`（开服器 profile 名）`{reason}`（没能自动开启的原因）；默认 `[[{map}]] 服务器已停止运行（可能炸服了），请尽快处理！` |
| `tasks.wipe_text` / `tasks.save_text`（不是 `templates` 里的项，在「定时清野 / 存档」卡片里改） | `{minutes}` 或 `{分钟}`：距执行的剩余分钟数 |

**生物名称语言（`features.dinosaur_language`）**

只影响 `tame` 的 `{dino}`、`player_death` 的 `{killer}`、`dino_killed` 的 `{dino}` `{species}` `{killer}`、`freeze` 的 `{dino}` `{species}`；玩家名、部落名、地图名不受影响。同一组日志的实际输出：

| 日志 | `zh`（默认） | `en` | `both` |
| --- | --- | --- | --- |
| 玩家 Avocado 被 Cerberax 击杀 | `Avocado - Lvl 245 被 三相狱犬 - Lvl 45 击杀了` | `Avocado - Lvl 245 被 Cerberax - Lvl 45 击杀了` | `Avocado - Lvl 245 被 三相狱犬(Cerberax) - Lvl 45 击杀了` |
| 己方 Pteranodon 被 Raptor 击杀 | `摸鱼联盟部落的无齿翼龙 - Lvl 284 被 迅猛龙 - Lvl 95 击杀了` | `摸鱼联盟部落的Pteranodon - Lvl 284 被 Raptor - Lvl 95 击杀了` | `摸鱼联盟部落的无齿翼龙(Pteranodon) - Lvl 284 被 迅猛龙(Raptor) - Lvl 95 击杀了` |
| 驯服 Juvenile X-Woolly Rhino | `Bobette 驯服了 X-披毛犀 - Lvl 87` | `Bobette 驯服了 X-Woolly Rhino - Lvl 87` | `Bobette 驯服了 X-披毛犀(X-Woolly Rhino) - Lvl 87` |
| 慧慧被 Gacha Claus 击杀 | `慧慧 - Lvl 61 被 圣诞嘎查 - Lvl 145 击杀了` | `慧慧 - Lvl 61 被 Gacha Claus - Lvl 145 击杀了` | `慧慧 - Lvl 61 被 圣诞嘎查(Gacha Claus) - Lvl 145 击杀了` |

- 名字查找规则：精确查 `bridge/dinosaur_names.json` 的 `species`（333 种，来自 ark.run 导出）→ 去掉 `Juvenile` / `Baby` 再查 → 拆 `Aberrant` / `Tek` / `X-` / `R-` / `Skeletal` / `Polar` / `Party` / `Bunny` / `Diseased` / `Ice` / `Fire` / `Lightning` / `Poison` / `Enraged` / `Alpha` 等前缀再查并自动拼回对应中文前缀（如 `Alpha Raptor` → `精英迅猛龙`）→ `extras`（人工补充，如 `Gacha Claus` → `圣诞嘎查`、`Raptor Claus` → `圣诞迅猛龙`）。
- 查不到的名字（通常是玩家名、部落名或未收录生物）**原样显示**，不会误译。
- 想补充新生物：在 `bridge/dinosaur_names.json` 的 `extras` 里加一行 `"英文名": "中文名"`，重启机器人即可（也可直接改 `species`）。
- 日志里同一击杀的 `<RichColor>` 部落日志行与纯文本汇总行会合并去重，只发一条群消息；`Your ... was killed by ...`、`Your Tribe killed ...` 这类“自己的龙”描述不会重复触发。

### ARK 官方更新公告订阅（`ark_update`，v1.6.0）

面板「功能开关」下方新增 **「订阅 ARK 官方更新公告」** 勾选框与相关设置：

| 选项 | 说明 |
| --- | --- |
| 检测间隔 | 30~86400 秒，默认 120 秒 |
| dinoindex 补丁追踪（免费） | `https://www.dinoindex.com/patch`，聚合官方论坛 + 官方 Discord 社区镜像，能查到 `v104.12` 这种只发 Discord 的小版本；无需登录、无需配置 |
| 官方论坛 Server 帖（免费） | `survivetheark.com` 的 ASA Server Patch Notes 置顶帖，只随大版本更新 |
| Discord Bot Token + 接收频道 ID（可选，最快） | 在**你自己的电脑**上装 Discord（或网页版）配置一次即可：加入官方 ARK Discord（`discord.gg/playark`）→ 关注（Follow）官方公告频道到自己的服务器接收频道 → 建 Discord Bot（开启 Message Content Intent、拉进自己服务器、给 View Channel + Read Message History）→ 填 Bot Token 和接收频道 ID。**服务器不需要安装 Discord 客户端**，只要能出站 HTTPS 访问 `discord.com` 即可 |
| SteamCMD 路径（可选） | 本机 `steamcmd.exe` 完整路径；匿名查询 ASA 服务端（appid 2430930）的 public buildid，常比文字公告更早发现要更新服务器 |

- 检测到版本变化后自动发 QQ 群：通过当前在线的 QQ 机器人（个人 QQ 号即可），**只发到面板「功能开关 → 更新公告推送群号」里填写的群**（中英文逗号分隔可填多个群；留空 = 不推送，不会发到机器人绑定群）；多个源同时报同一版本会**合并成一条消息**，后续源再报同一版本会**去重不再发**。
- **首次检测只记录当前版本作为基线，不会推送**（避免刚启用就发旧公告）；之后版本变化才播报。
- 「立即检测更新」按钮可以手动检测：已保存状态下会真实检查（发现更新会发群）；面板有未保存修改时按当前草稿做临时检测（只显示结果，不推送、不写基线）。
- 状态/基线保存在程序目录的 `ark_update_state.json`；日志在 `logs\crosschat.log` 里以 `[ark]` 关键字记录。
- 如果电脑上还开着独立的「ARK更新监测.exe」，请关掉它，避免同一个更新推两次。

### 资源分布 / 龙刷新密度图（`resource_map`，v1.8.3）

面板「功能开关」里的 **「资源分布 / 龙刷新密度图查询」** 开关（默认开）控制是否启用，下方 **「资源分布 / 龙刷新密度图」** 卡片提供单独的群号窗口、预览与发送：

| 项目 | 说明 |
| --- | --- |
| 资源分布 / 龙刷新 专用群号（`resource_map.group_ids`） | **单独的一组群号**，中英文逗号（`,` / `，`）、顿号、分号、空格都能分隔，可一次填多个群并保存。**只有这里填写的群**里发 `/分布`、`@机器人`、`/地图` 才会响应；其它群（包括机器人自己的绑定群）发这些指令不会回复、也不会转发进游戏。留空 = 任何群都不响应。这个群号也决定面板「发送当前图到已设置的群」发到哪些群 |
| 更新公告推送群号（`ark_update.group_ids`） | 更新公告**单独的一组群号**，填法与上面相同；只推送到这里填写的群，留空 = 不推送（与资源分布群号互不影响，也与机器人绑定群无关） |

**群里能用的指令**（个人 QQ 号通过 NapCat / OneBot 登录即可，不需要官方机器人）：

| 指令 | 例子 | 返回 |
| --- | --- | --- |
| `/分布 地图 资源`（也认 `/资源`、`/分布图`、`/资源图`、`/资源分布`） | `/分布 畸变 聚合物`、`/分布 龙国 白珍珠`、`/分布 瓦儿 聚合物` | 资源分布图 + 一行摘要（`【龙之国度 · 黑珍珠】3191 处矿簇 · 约 4616 个节点`） |
| `/分布 地图 龙名` | `/分布 畸变 岩龙`、`/分布 龙国 麒麟`、`/分布 灭绝 南巨` | 龙刷新密度图 + 一行摘要（**红 = 刷新最多、橙 = 中等、绿 = 少量**的格数） |
| `/分布 龙国 瞭望台`（v1.8.3 新增） | `/分布 龙国 瞭望台`、`火山瞭望台`、`森林瞭望台`、`雪山瞭望台`（或 `冰川瞭望台`） | 龙国专属瞭望台分布图：不带前缀出全部 84 处分组彩图；火山只看右下角 20 点、森林只看左下角 20 点、雪山（即冰川）只看左上角 20 点；其它图查询提示龙国专属 |
| `/分布 地图 矿脉` / `/分布 地图 空投`（v1.8.3 新增） | `/分布 龙国 矿脉`、`/分布 灭绝 元素矿脉`、`/分布 灭绝 空投`、`/分布 星耀 矿脉`、`/分布 繁星 轨道空投` | 元素矿脉：龙国 12 处（简单 2 + 困难 10，已修正 Wikily 误标为轨道空投的 12 个点；龙国没有轨道空投，查龙国空投会说明并引导查矿脉）、灭绝 41 处、星耀 7 处；轨道空投：灭绝 38 处、星耀 7 处（按官方 Wiki/解包核对，剔除 Wikily 星耀左下角 5 个假点与海上错位点）。普通 `气矿脉`/`水矿脉` 仍指普通矿脉，且官方补齐了仙境油井/水矿脉、畸变气矿脉/充能节点、星耀油/气/水矿脉缺失的普通矿脉组 |
| `/分布 地图 神器`（v1.8.3 新增） | `/分布 孤岛 神器`、`/分布 畸变 神器`、`/分布 孤岛 免疫神器`（也可 `上古神器之免疫`） | 8 张有官方神器的地图（孤岛 10、焦土 3、畸变 3、灭绝 3、中心岛 11、仙境 10、瓦尔盖罗 10、星耀 12）出神器位置图并标中文短名，也可单查某个神器出精确 GPS；名单按官方 ARK Wiki 校准（如畸变剔除假神器「迷失」、失落之地/龙国无神器）；点名本图没有的神器时列出本图真实神器名单 |
| `@机器人 地图 资源/龙名` | `@机器人 龙国 水晶`、`@机器人 gd 聚合物` | 同上，**不用打「分布」两个字**；`@机器人` 不带内容则返回指令菜单 |
| `/分布 地图` | `/分布 畸变` | 这张地图有哪些资源、常见哪些龙 |
| `/分布 资源` 或 `/分布 龙名`（不写地图） | `/分布 聚合物`、`/分布 岩龙` | 哪些地图有该资源 / 该龙 |
| `/地图` | `/地图` | 全部 10 张支持的地图及其资源/龙数量 |

- 支持 **10 张飞升（ASA）地图**：孤岛、焦土、畸变、灭绝、中心岛、仙境、瓦尔盖罗、**失落之地（Lost Colony）**、龙之国度、**星耀（Astraeos）**。水晶岛、峡湾是《方舟：生存进化》的地图、飞升当前没出，已删除；之前误当作「失落之地」的绿地 Lost Island 已移除，**「失落之地 / 失落 / 失落岛 / 失落殖民地」现在统一指向 Wikily 的失落之地 `lost-colony`**。
- 地图名与简称：`瓦尔盖罗`（`瓦盖罗` / `瓦尔` / `瓦而` / `瓦儿` / `瓦盖` 都认）、`失落之地`（`失落` / `失落岛` / `失落殖民地` 都认）、`星耀`（`繁星` 也认）、`龙之国度`（`龙国`）；拼音缩写 `gd`=孤岛、`jt`=焦土、`jb`=畸变、`mj`=灭绝、`zxd`=中心岛、`xj`=仙境、`wgl`=瓦尔盖罗、`sld`=失落之地、`lzg`=龙之国度、`xy`/`fx`=星耀；英文全名（`valguero`、`lost colony`、`astraeos` 等）也认。
- 资源俗称：`白珍珠` / `含硅珍珠` / `珍珠` → **硅珍珠**（不会认成黑珍珠）；`黑珍珠` 只对应黑珍珠；`树脂` → **龙之国度 · 树脂**（`红树液` 作为别名仍可查同一张图）。龙名支持中文 / 英文 / 玩家简称与常用叫法（如 `鲨齿` → 鲨齿龙、`巨鹰` → 阿根廷巨鹰、`高棘` / `高棘龙` → 高棘龙（Acrocanthosaurus）、`脊背` / `脊背龙` → 脊背龙（Spino，数据里叫棘背龙，与高棘龙严格区分）、`麒麟`，以及 v1.8.3 新增：`迷龙` / `变色龙` / `迷影龙` → 迷影龙（Enigmasaur）、`三头犬` / `三头狗` → 三相狱犬（Cerberax）、`鸡蛋龙` → 棘弹龙（Zuffin））；**龙名和资源名不做拼音首字母判定**（如 `scl` 不会识别成鲨齿龙，`bp` 也不会识别成白珍珠），纯字母只有完整英文单词（如 `Rock Drake`、`rex`）才认；变体严格区分：`/分布 仙境 精英迅猛龙`（Alpha Raptor，v1.8.3 已按官方 Wiki 补入仙境普通精英迅猛龙刷新点）与 `/分布 畸变 精英迅猛龙`（畸变没有，直接回复没有，不会拿普通迅猛龙冒充）严格区分。
- 说明文字只发**一行摘要**（例如 `【畸变 · 聚合物】17898 处矿簇 · 约 134473 个节点`），不再附「换图 / 同图」命令——个人 QQ 号发不出可点击按钮，去掉这些无效提示；需要换图直接改地图名再发一次或用 `@机器人` 查询。
- 旧的 `/刷龙` 已去掉：统一用 `/分布 地图 龙名`；如果还有人发 `/刷龙`，机器人会回一句提示改用 `/分布`（不会出图）。
- 图片回复方式：一条 `send_group_msg` 消息里同时带说明文字和图片（`base64://` 内嵌，跨 NapCat / Lagrange / go-cqhttp 通用），不需要 QQ 客户端在线截图或额外上传接口。
- 面板「资源分布 / 龙刷新密度图」卡片：左边选地图 → 选资源或输入龙名 → 「生成资源分布图 / 生成龙刷新密度图」出预览图与说明文字 → 可填一句附加备注 → 「发送当前图到已设置的群」；下方列出**已生成的图（缓存，可直接发送）**和**最近发送记录**（时间、标题、发送到的群、成功/失败、来源是「群指令」还是「面板」、查询人/备注、失败原因）。发送前需要先点「保存并应用」，用的是已保存的群号与开关。
- 数据来源：**Wikily**（`https://wikily.gg/zh-cn/ark-survival-ascended`，底图瓦片与普通资源/刷怪主体数据）+ **官方 ARK Wiki**（`https://ark.wiki.gg` `Data:Maps/*` 与 `Data:Spawn Map/*`）及游戏解包对照校准（v1.8.3 审计：普通资源整体差异不大保留 Wikily 精确点，差异大的点位优先用官方 Wiki——补齐 7 组缺失普通矿脉、龙国刷怪按官方网格覆盖并新增 18 种、其余 9 图补全缺失的 Alpha Raptor 等官方物种；瞭望台/元素矿脉/轨道空投专用点位存于 `bridge/mapdata/pois.json`）。全部预生成打包进 `CrossChat.exe`，运行时不联网；生成过的图缓存在程序目录的 `map_cache\`（v1.8.3 缓存格式升级为 4，自动清理旧版缓存图）。
- 击杀/驯服播报新怪与 Boss 中文名（v1.8.3）：经核实官方 Wiki（`ark.wiki.gg`）没有中文页面（`/zh` 全部 404），因此中文名以**游戏官方简中本地化串**与**官方 Steam 简中文案**交叉核对后补入 `dinosaur_names.json`：星耀的蛇发女妖（Natrix）、独眼巨人（Thodes）、海德拉科斯（Hydraskos）、北海巨妖（Abyssalus）、米诺塔科斯（Minotarchos）、卡吕冬野猪/厄律曼托斯野猪、塔纳托斯、巨像（Colossus）、克罗拉托斯（Kroaratos）、苍穹之上·克拉肯（Shallocis）、骷髅守卫长/骷髅擒拿手/骷髅弩手等；龙国石军团单位的 `Stone Husk` 因游戏简中串公开数据截至 7 月未收录，暂译为 **石壳守卫**（非官方游戏原文译名），`Stone Juggernaut`/`Stone Sentinel` 为巨石魔像/石像哨兵；`Aimer` 在官方 Wiki、官方刷怪表与 2026-12-26 解包生物表中均不存在（大概率为玩家给龙起的自定义名或玩家名），保留英文不强行翻译。
- 龙刷新密度算法：把地图划成 56×56 网格，按「刷新区域覆盖比 × 区域权重 × 物种出现概率」叠加得分，按分位取红/橙/绿三档，属于**估算**（图上已标注「刷新权重估算」），用于判断大致方向。
- 群内「下线」指令兼容 @机器人：直接发 `下线` 或 `@机器人 下线` 都会执行踢自己下线的 RCON 逻辑（同时是资源分布群时也不会再被当成资源名回复「没有认出来」）。

![资源分布与龙刷新面板预览](docs/maps-panel-preview.png)

### 民间汉化补丁更新监控（`hanhua_update`，v1.8.2）

面板独立卡片「民间汉化补丁更新监控」提供：开关、检测间隔（秒，默认 300，范围 30~86400）、推送群号（独立窗口，支持中英文逗号分隔多个群）、更新日志链接与更新文件下载链接、「立即检测汉化补丁」与「发最新汉化日志到群（测试）」按钮。

![民间汉化补丁更新监控面板预览](docs/hanhua-panel-preview.png)

- 推送格式示例：
  ```
  汉化补丁文件更新日志：V10.3.1  2038年12月2日
  - 新增: 龙族部分技能名称的翻译。
  - 修正: 修正棘弹龙蛋翻译错误。
  更新文件：https://my.feishu.cn/wiki/ZipZwbSwZipThMkiFrHcibeCn6e
  ```
- 首次检测只记录版本基线不发群；之后版本或日期变化才推送，发群失败保留旧基线下轮自动重试；测试推送直接发送当前最新版本公告到指定群号，不修改基线。

### QQ 接入方式二选一（`napcat.mode`，v1.6.0）

「接入 QQ 群」卡片顶部新增 **「QQ 接入方式」** 下拉：

1. **用自带 NapCat 一键部署 + 手机扫码登录（`builtin`，默认）**：原流程不变；压缩包已内置 `frameworks\NapCat.Shell.zip` 时离线安装。手机扫码登录的是 NapCat 的 QQ 号，同一个 QQ 不能同时在桌面 QQ/另一个框架里登录。
2. **使用服务器上已登录好的 QQ 机器人框架（`existing`）**：复用服务器上已经登录着 QQ 的 OneBot v11 协议端（如其它 NapCat、Lagrange、go-cqhttp 等）。**不安装、不启动自带 NapCat，不需要手机扫码**，CrossChat 只作为 OneBot 客户端连接到那个框架的 WebSocket 服务端，发群消息用的就是那个框架里登录的 QQ 号。
   - 卡片里填该框架的 OneBot WebSocket 地址、Access Token（没有就留空）、目标群号；点「🔍 检测本机已登录的 QQ 机器人」会自动扫描本机常见 OneBot 端口（3000~3010、5700~5705、6700~6705 及当前绑定端口），调用 `get_login_info` 找到已登录的 QQ 号并能一键填入；
   - 切换为这个方式时，程序会自动停掉之前由本面板启动的自带 NapCat（避免两个 QQ 进程/端口冲突）；该方式下「安装/启动自带 NapCat」接口会被拒绝并提示，以免误操作；
   - 如果你用的是其它 OneBot 框架，需要先在它的控制台里开启 OneBot WebSocket 服务端并确认端口/Token，并让机器人 QQ 已在目标群里。

### QQ 群里的指令与游戏内绑定

**在 QQ 群里发（群消息要匹配该机器人绑定的目标群；资源分布指令 `/分布`、`@机器人`、`/地图` 例外，只在「资源分布 / 龙刷新 专用群号」里填写的群才响应，见上一节）：**

| 指令 | 作用 |
| --- | --- |
| `我的信息`（也认 `/我的信息`、`!我的信息`、`信息`、`/信息`） | 机器人 @ 你并返回你绑定的游戏角色卡片（见下）；没绑定时提示去游戏里绑定 |
| `下线`（也认 `/下线`、`!下线`） | 通过 RCON 把你当前在线的角色强制踢下线，成功后回「下线成功」并 @ 你；没绑定、当前不在线、RCON 未就绪/失败都会回对应原因 |
| `/状态`（也认 `!状态`、`/跨服状态`、`跨服状态`） | 查看各大地图插件连接情况、大致在线人数、QQ 机器人状态 |
| `/帮助`（也认 `!帮助`、`帮助`） | 查看使用说明（含绑定、我的信息、下线等指令） |

**在游戏公屏发（插件拦截，只有自己能看到回执，不广播本地图、不跨服、不进 QQ）：**

| 指令 | 作用 |
| --- | --- |
| `/bdqq 123456789`、`bdqq123456789`、`bd123456789`、`绑定123456789`、`/绑定 123456789`、`/bd 123456789` 等 | 把**当前角色**绑定到 QQ 号 `123456789`（5~12 位数字、首位非 0）。开头 `/` 可有可无、前缀 `bdqq` / `bd` / `绑定` 均可、中间空格与 `:`/`=`/`+` 可有可无，如 `bdqq123456789`、`/绑定+123456789`。成功/失败都会以只发给自己的系统消息提示。一个角色只保留一个 QQ 绑定，一个 QQ 也只绑定一个角色（重新绑定会覆盖旧的） |
| `/bdqq 解绑`、`bdqq解绑`、`绑定解绑` 等 | 解除当前角色的 QQ 绑定 |

> 说明：`/bdqq 123456789` 由插件 v1.1.0 直接拦截，完全不广播；不带 `/` 的写法（`bdqq123456789`、`绑定123456789`）机器人现在就能识别并绑定，但若插件还是 v1.1.0，这条消息会先在本地图公屏显示一次（不会跨服、不进 QQ、不触发其它事件）。`/绑定...`、`/bd...`、`/bdqq269...` 这类带 `/` 的新写法需要插件 v1.2.0（源码 `plugin/src/Main.cpp` 已支持，用 `.github/workflows/build-plugin.yml` 编译后一键部署；当前随包 DLL 仍是 v1.1.0）。

**「我的信息」卡片示例（群里机器人 @ 你发送，默认只显示这些基础字段）：**

```
[角色名字] 小明
[角色等级] 105
[部落名称] 摸鱼联盟
[所在地图] [龙域] (在线)
[角色ID] 1234567890
[累计在线] 125分钟
[最后上线] 2026-12-26 21:30:00
```

- 等级/部落名称/角色ID 来自插件随聊天上报的角色档案（需要插件 v1.1.0+ 且角色至少发过一次言）；在线状态根据服务器日志上下线判断；累计在线包含本次在线时长（角色下线时累加）；角色在线时地图显示为 `[显示名] (在线)`，离线显示 `(离线)`。
- **部落ID、SteamID、绑定方式、绑定时间、归属地**默认**不在群里显示**（数据仍保存在本地 `player_bindings.json`）；需要显示时在面板「功能开关 → 我的信息卡片显示内容」里逐个勾选后保存即可（`[归属地]` 目前固定占位 `—`）。
- 绑定关系与角色档案保存在程序目录下的 `player_bindings.json`（与 `config.json` 同目录；exe 方式在 `CrossChat\player_bindings.json`），删掉该文件即可清空全部绑定与在线时长记录。
- 群里「下线」实际执行的是 RCON 命令 `KickPlayer <SteamID(EOS)>`，因此需要该角色所在地图的 RCON 已就绪（看面板「运行状态」的 RCON 列，或运行日志里的失败原因）；被踢后游戏会正常执行下线流程，上下线通知也会照常发群。
- `/bdqq` 只在**游戏公屏**（`mode=0`，即插件 `ForwardModes` 包含 0）被识别；部落频道/私聊等其它频道（若开启了转发）里的 `/bdqq` 不会触发绑定。聊天消息里不以 `/` 开头的正常消息不受影响。

以 `/`、`!`、`！` 开头的群消息默认**不会**转发进游戏（可在面板「不转发进游戏的群消息前缀」修改），避免把其它机器人的指令刷进游戏；但上面列出的指令会先被识别并回复。

---

## 6. 插件 ↔ 机器人 协议（JSON 行协议，TCP）

便于以后用其它语言重写机器人，或写别的客户端：

插件 → 机器人（`hello` 里的版本号现为 `1.1.0`；角色档案字段为可选）：

```json
{"type":"hello","plugin":"CrossChat","version":"1.1.0","map":"Server2","port":16931,"token":"","ts":1730000000000}
{"type":"chat","map":"Server2","port":16931,"player":"小明","eos":"0002...","text":"你好","mode":0,"level":105,"player_id":1234567890,"tribe":"摸鱼联盟","tribe_id":987654}
{"type":"chat","map":"Server2","port":16931,"player":"小明","eos":"0002...","text":"/bdqq 123456789","mode":0}
{"type":"ping","ts":1730000000000}
```

> `/bdqq …` 也以 `chat` 类型上报，机器人识别后只做绑定/解绑并私聊回执，不会转发到 QQ 群或其它地图；`level` / `player_id` / `tribe` / `tribe_id` 由插件尽力读取（`GetCharacterLevel`、`PlayerIdField`、`MyTribeDataField`），读不到就不带该字段，不影响老版本插件兼容。

机器人 → 插件（`target_eos` 可选）：

```json
{"type":"chat","sender":"[[龙域]] [摸鱼联盟] <RichColor Color=\"1,1,0,1\">小明</RichColor>","text":"<RichColor Color=\"0,0.502,1,1\">你好</RichColor>"}
{"type":"chat","sender":"[[群]] <RichColor Color=\"1,1,1,1\">阿强</RichColor>","text":"<RichColor Color=\"0,0.502,1,1\">群里好</RichColor>"}
{"type":"chat","sender":"系统","text":"绑定成功！角色「小明」已绑定 QQ 123456789。…","target_eos":"0002..."}
```

- `target_eos` 为空：插件用 `SendChatMessageToAll` 广播给本地图所有玩家（跨服聊天、群消息转发、倒计时公告）；
- `target_eos` 非空：插件按 EOS 找玩家，找到后只用 `SendChatMessage` 发给该玩家本人（`/bdqq` 绑定/解绑回执），找不到或为空时退回全服广播；
- `<RichColor Color="r,g,b,a">文字</>` 是 ARK 富文本，颜色为 0~1 浮点（面板 `R,G,B,A` 的 R/G/B ÷ 255，A 保持 0~1，例如面板 `0,128,255,1` → `0,0.502,1,1`）；`chat_colors.enabled=false` 时不带任何 `<RichColor>`，按纯文本发送；
- 文本里的 `{`、`}` 由插件自动双写转义后才进入 `FString::Format`，所以聊天内容带花括号不会报错。

每条一个 JSON、以 `\n` 结尾，UTF-8 编码。通道是本机 TCP 明文长连接（`hub.token` 为空时不校验），不要暴露到公网。

**面板 API 一览**（本机 `http://127.0.0.1:<web.port>/`，设置了 `web.password` 时需带 `X-Password` 头/登录）：

| 接口 | 说明 |
| --- | --- |
| `GET /` | 管理面板页面 |
| `GET /api/state` | 状态汇总：配置、各图插件/RCON、OneBot 绑定与识别到的 QQ、NapCat 状态、定时任务下次时间与上次结果、插件部署状态、日志文件信息、玩家档案数量 |
| `POST /api/config` | 保存并应用配置（热更新插件端口/OneBot 重连/重建日志监听/重算定时任务） |
| `POST /api/test` | 向各已连接机器人绑定的群发送一条测试消息 |
| `POST /api/tasks/run` | 立即执行一次任务，body `{"kind":"wipe"}` 或 `{"kind":"save"}` |
| `POST /api/plugin/upload` | 上传 `CrossChat.dll` 原始字节（校验 MZ、2KB~64MB），保存到程序目录 `CrossChat.dll` |
| `POST /api/plugin/refresh` | 重新扫描 DLL 与实例状态 |
| `POST /api/plugin/deploy` | 把 DLL/PluginInfo/config.json 一键部署到 `servers_root` 下所有实例 |
| `GET /api/logs?lines=400` | 读取 `logs/crosschat.log` 最后 N 行 |
| `GET /api/logs/download` | 下载完整日志文件（附件） |
| `POST /api/napcat/install` / `launch` / `stop` / `check` | QQ 机器人（NapCat）一键下载安装、启动显示二维码、停止、状态检查 |
| `POST /api/shutdown` | 退出程序（面板右上角「退出程序」） |

---

## 7. 验证清单（首次上服务器请逐条确认）

1. 部署插件：面板「游戏插件 CrossChat.dll 一键部署」确认显示「DLL 已就绪（程序内置）」→ 点「🔍 自动寻找服务器路径」（或手动填放各实例的文件夹）→ 点「一键部署到各服务器实例」→ 结果里每个实例都成功（或 `deploy_plugin.ps1` 输出的实例列表与你的地图数量一致）；各实例 `ArkApi\Plugins\CrossChat\` 下出现 `CrossChat.dll`、`PluginInfo.json`、`config.json`。
2. 重启实例后，AsaApi 日志里出现 `CrossChat v1.1.0 正在加载` 与 `已连接中转 127.0.0.1:10101`。
3. 管理面板「运行状态」中每张地图显示 **已连接**，且「显示名」正确；RCON 列显示「就绪 :端口」（要清野/踢人/群里下线的话必须就绪）。
4. 公屏打字 → 其它地图聊天栏出现带颜色的 `[[显示名]] [部落] 角色名: 内容`，同时 QQ 群收到 `[[显示名]] 角色名: 内容`；在「跨服聊天颜色」里改四种颜色并保存，跨服聊天颜色随之变化；关闭「启用自定义颜色」后恢复纯文本。
5. 群里发一条普通消息 → 所有地图聊天栏出现 `[[群]] 昵称: 内容`；发 `/状态` 能得到状态回复。
6. 上下线、驯服、玩家死亡、恐龙死亡、冰冻 分别在群里收到对应提示（可用「测试消息」先验证 QQ 通路）。
7. 多机器人：在「QQ 机器人账号绑定」里每个机器人一行填好 WebSocket 地址与群号并保存，状态表里能看到每条连接识别到的登录 QQ 号与昵称；故意把「绑定 QQ」填成另一个号，保存后该行应显示「登录 QQ 不一致已暂停」且不发群；改回 0 或正确号码后恢复。
8. `/bdqq` 流程：游戏公屏发 `/bdqq <你的QQ号>` → 只有你自己聊天栏出现「绑定成功！…」；其它地图/本地图其他人看不到，QQ 群也没有这条消息；然后群里发「我的信息」→ 机器人 @ 你返回角色卡片（名字/等级/部落/地图/角色ID/部落ID/SteamID/在线时长等）；群里发「下线」→ 游戏里角色被踢下线，群里回「下线成功」；再发「我的信息」显示 `(离线)`；游戏里 `/bdqq 解绑` 后群里再发「我的信息」应提示未绑定。
9. 定时清野：在面板「定时清野 / 存档（RCON）」勾选「定时清理野生恐龙」，设间隔 2 分钟、提前公告「1」并保存，等 1 分钟后目标地图游戏里应看到倒计时公告，到点后日志/面板显示执行结果，进游戏确认野生龙被清掉（已驯服的龙还在）；「立即清理野生恐龙」「立即存档」按钮也能直接执行。
10. 运行日志：面板底部「运行日志」能看到启动、插件连接、OneBot 识别 QQ、上面的清野/绑定/下线记录；点「下载日志文件」能得到 `.log` 文件。
11. 若某类事件没出现：看日志路径是否填对、该地图「启用」是否勾选、对应开关是否打开、以及服务器是否连接过该日志（面板「实时动态」会显示 `正在监听日志: xxx`），再看「运行日志」里的 `WARNING` / `ERROR`。
12. 若用面板内置的 QQ 机器人：点「一键下载并安装」→「启动并显示二维码」→ 手机 QQ 扫码 → 卡片变绿「已连接」；把机器人小号拉进群、在「QQ 机器人账号绑定」第一行填好群号并保存后，点「发送测试消息到群」群里能收到。

---

## 8. 常见问题（FAQ）

**Q：管理面板里「日志文件」路径去哪找？**
A：在每个实例的 `ShooterGame\Saved\Logs\ShooterGame.log`（部署脚本会自动探测最新日志）；也可以在管理器里点「打开方舟日志」看窗口标题中的路径。若开服器使用了自定义日志目录，按实际路径填写即可。

**Q：为什么聊天里看不到部落名？**
A：跨服聊天（其它地图看到的显示）现在支持部落前缀：插件 v1.1.0 会随聊天上报角色的 `tribe`（部落名），默认模板 `{tribe}{map}: {message}` 会显示成 `小明: [摸鱼联盟][龙域]: 内容`（发言人 `小明` 为纯文本，部落/地图/消息上色），部落名还可以单独设颜色；如果看不到，确认插件已更新到 v1.1.0、角色已加入部落且 `cross_map_message` 模板里有 `{tribe}`。转发到 QQ 群的 `game_chat_to_qq` 模板目前可用占位符是 `{map}` `{player}` `{message}` `{eos}`（没有 `{tribe}`），QQ 群里不显示部落；驯服/击杀事件里的部落来自服务器日志。

**Q：为什么击杀事件没有坐标？**
A：日志里只有文字没有坐标。截图里那种带 `X= Y= Z=` 的通知需要在插件里 Hook 死亡事件并读取角色位置，这依赖游戏具体函数签名、不同 AsaApi 版本差异较大，本方案为保证稳定先不做；需要的话可在此基础上扩展。

**Q：会不会和现有的“小灰灰聊天插件 / 机器人插件”冲突？**
A：端口不冲突（它们用 `101`、`105` 等，本方案默认 `10101`、`8080`、`3001`），可以共存。但两套程序同时往同一个群转发会重复刷屏，建议二选一：要么停用旧机器人，要么停用本方案里对应的转发开关。

**Q：插件装上后日志提示找不到 `AsaApi.lib` / 编译失败？**
A：`build.bat` 默认下载 AsaApi `2.11` 的头文件与库。你的服务器如果不是该版本，修改 `build.bat` 与 `.github/workflows/build-plugin.yml` 里的 `ASA_TAG` / `ASAAPI_TAG` 为服务器实际的 AsaApi 版本再编译。如果官方发布包结构有变化，手动把发布包中的 `AsaApi.lib` 放到 `plugin/extern/AsaApi/out_lib/` 即可。

**Q：同一台机器上多开管理器 / 多机部署？**
A：插件默认连本机 `127.0.0.1:10101`。如果机器人装在其它的机器：把机器人 `hub.host` 改成 `0.0.0.0`（并在面板里允许外部连接）、各插件 `HubHost` 改为机器人所在机器的内网 IP，务必设置 `Token` 并放行防火墙端口 `10101`。

**Q：安全注意事项？**
A：管理面板默认只监听 `127.0.0.1:8080`，不需要对外网开放；如要远程访问，请设置面板密码，并通过内网穿透/反代加 HTTPS。`hub.token` 在跨机部署时务必设置（插件↔机器人通道含私聊回执与角色档案上报）。面板里的 RCON 密码与服务器 `ServerAdminPassword`/管理员密码相同，`player_bindings.json` 含 QQ↔角色绑定关系，都只保存在本机，不要把这些文件或 RCON 端口公开出去。插件本身只负责转发聊天和接收机器人下发的文本；清野/存档/踢人命令由机器人通过本机 RCON 执行（需管理员密码），请保管好服务器和管理面板。

**Q：怎么开机自启机器人？**
A：可在“任务计划程序”里添加任务：触发器“系统启动时”，操作指向 `bridge\start_bot.bat`，起始目录为 `bridge`；或用 NSSM 把 `venv\Scripts\python.exe bot.py --config config.json` 注册为服务。需要以运行游戏服务器的同一账户启动（保证 `127.0.0.1` 与日志文件读取权限一致）。

**Q：机器人日志在哪？服务器测试报错时怎么发给你？**
A：运行日志始终写文件：用 exe 时在 `CrossChat\logs\crosschat.log`，用 `start_bot.bat` 时在 `bridge\logs\crosschat.log`（4MB × 4 份自动轮转）；启动、插件连接、QQ 连接/识别到的 QQ 号、清野/存档/踢人、配置错误和未捕获异常都会记录。面板最下方 **「运行日志」** 卡片可以直接看最后 200~2000 行（每 8 秒自动刷新）并点 **「⬇ 下载日志文件」** 保存成 `crosschat-log-时间.log`，把它发给开发者即可定位；面板「实时动态」也能看到最近 300 条事件摘要。QQ 机器人（NapCat）自己的启动日志在 `<安装目录>\logs\napcat.log`（默认 `CrossChat\napcat\logs\`），面板「接入 QQ 群 → 高级选项」里也能看到。

**Q：跨服聊天颜色改了没变化 / 怎么调颜色？**
A：确认几点：① 面板「跨服聊天颜色」里的「启用自定义颜色」是勾上的，四行颜色右侧不是非法格式（保存时会校验，非法会提示并保留原值），改完点了「保存并应用」；② 颜色只作用于**跨服聊天**在其它地图聊天栏的显示——本地图自己说话仍是游戏原本的聊天颜色，QQ 群消息也是纯文本，这是 ARK 富文本机制决定的；③ 颜色是通过 `<RichColor>` 富文本实现的，地图名/部落/消息内容分别在正文里着色（发言人那一行是游戏自己按纯文本画的，`player` 颜色只作用于 QQ→游戏昵称及自定义模板里的 `{player}`）；如果某段在模板里被删掉了（例如 `cross_map_message` 里没有 `{message}`），对应颜色自然看不到；④ 关闭「启用自定义颜色」则全部按原样纯文本显示。若仍不生效，看「运行日志」里跨服转发是否成功、以及玩家客户端/模组是否屏蔽了富文本；可以把日志发回来排查。

**Q：定时清野/存档或群里「下线」提示 RCON 未就绪 / 执行失败？**
A：看「运行状态」表 RCON 列或鼠标悬停提示、以及运行日志里的原因，常见有：
- **没找到 `GameUserSettings.ini`**：地图的「日志文件」路径不对（需要指向该实例的 `ShooterGame\Saved\Logs\ShooterGame.log`，这样程序才能顺着找到实例目录），或在「地图与日志」里直接手填 RCON 主机/端口/密码；
- **`RCONEnabled=False` / 没有 `RCONPort` / 没有 `ServerAdminPassword`**：在服务器 `GameUserSettings.ini` 的 `[ServerSettings]` 里设置 `RCONEnabled=True`、`RCONPort=27020`（每张地图不同端口，不能重复）、`ServerAdminPassword=你的管理员密码`，重启该实例；服务器如果用命令行参数（`-RCONPort=` 等）指定的、ini 里没有，也可以直接在面板「地图与日志」里把端口/密码手填上（手填优先）；
- **连接超时/被拒绝**：端口填错、被防火墙拦截、或该地图没在运行；本机使用只需放行/使用 `127.0.0.1`；
- 清野/存档命令本身不需要玩家在线，但对应地图实例必须在运行且 RCON 可连；清野只清理**野生**恐龙，不会动已驯服的龙。

**Q：自动开服监控怎么判断服务器是绿 / 黄 / 红？本机没开「小灰灰 web 管理」还能用吗？**
A：能，而且**默认就是本机检测**（不用买网页面板、不用填任何地址）。检测方式保持「本机检测」即可：程序枚举 `ArkAscendedServer.exe` 进程 + 读各实例 `ShooterGame.log`——没有进程 = 🔴 已停止；有进程且日志已出现 `advertising for join` = 🟢 运行中；有进程但还没广播加入 = 🟡 正在开服；日志末尾出现 `LogExit` / `Closing by request` 等 = 🟡 正在关闭。前提是 `servers_root` 填对（如 `D:\asmdata\Servers`）或「地图与日志」里的日志路径能反推出实例目录（点「自动寻找服务器路径」可自动填好）。注意：本机检测只负责「看状态 + 发 QQ 停服提醒」，**不会自动开服**；需要自动开服时，自己购买并在开服器启用「小灰灰 web 管理」后，把检测方式改成「网页面板 API」并自行填写面板地址与网页管理员密码——选了它就只查网页面板、不再检测本机开服器。出厂默认的 `base_url` / `key` 都是空的（旧版预填的示例地址与密码会被自动清空）。

**Q：驯服成功没播报？自己人杀自己龙能不能只关这一种？Server6 对应开服器哪个 JB/WE？**
A：① 驯服日志里的部落名不一定是数字（也可能是 `无敌测试` 这类中文名），旧版只认数字部落 ID 会漏掉；v1.5.1 起 `Human of Tribe 无敌测试 Tamed a Karkinos - Lvl 7` 这类行也能解析并播报（RichColor 部落日志行仍只做去重，不重复发）。若仍无提示，看运行日志里是否有该图的 `[game]`/`[event]` 记录以及日志路径、监听状态。② 自己人杀自己龙（同部落玩家击杀己方恐龙，如 `… was killed by Human - Lvl 1-… (无敌测试)`）由 `features.dino_killed_by_tribe` 单独控制，**默认 `false` 不播报**；面板「功能开关」勾选「自己人杀自己龙也要通知」并保存即可开启（开启后文案为 `无敌测试部落的闪电飞龙 - Lvl 7 被 Human - Lvl 1 击杀了`）。自己骑着龙杀自己龙（击杀者是龙）保持不提示。③ 面板「地图与日志」新增「开服器名字」列：填好「服务器实例根目录」（如 `D:\asmdata\Servers`）后，程序读取同级 `D:\asmdata\Profiles\*.profile` 的 `ProfileName` / `InstallDirectory`，自动显示 `Server6 → WE`；点「按开服器名字填入显示名」可把「显示名」一键改成 JB / WE，保存并应用后 QQ 与跨服消息就用这些名字。状态表的 ServerN 旁边也会出现开服器名字徽章；`/api/state` 的 `maps[]` 里提供了 `asm_name`（开服器名字）、`asm_folder`（实例文件夹）、`asm_id`（ProfileID）。

**Q：多个 QQ 机器人号怎么配？会不会用错号发错群？**
A：在「QQ 机器人账号绑定」里每行对应一个机器人号：填它自己的 OneBot WebSocket 地址（每个机器人一个独立端口，如 3001、3002…）和它要发的群号；「绑定 QQ」填 0 会自动识别当前登录号并显示在「实时连接状态」里，也可以填上预期 QQ 号做校验。若填了预期 QQ 而实际登录的不是它，这条连接会自动暂停收发并告警（面板状态列显示「登录 QQ 不一致已暂停」、日志里有 `WARN`），不会用错号发错群；修正绑定或换回对应 QQ 重新登录即恢复。事件/聊天/公告会通过每个已连接且填了群号的机器人各发到各自的群；群里消息只处理该机器人绑定群的消息。注意面板一键下载的 NapCat 只管第一条绑定（默认 3001），第二个号需要另起一个 OneBot 端并改好端口。

**Q：游戏里发 `/bdqq 123456789` 没反应 / 群里「我的信息」显示未知或离线？**
A：① 需要服务器上装的是 **v1.1.0 版插件**（面板重新上传/部署最新的 `CrossChat.dll` 后重启实例）；旧版插件不会拦截 `/bdqq`（它会被当成普通聊天广播到本地图和其它地图，而且因为 `/` 前缀默认不进 QQ，机器人根本收不到）；② `/bdqq` 要在**游戏公屏**（`ForwardModes` 含 0）发送，格式是 `/bdqq 数字QQ号`（5~12 位、首位非 0）；只发 `/bdqq` 会私聊回你格式说明；③ 绑定成功/失败的回执只发给本人，是系统配色的一行字，如果本地图聊天栏有其他插件覆盖可能被顶掉，可看「运行日志」里有没有 `bind` 记录；④ 卡片里等级/部落/角色ID/部落ID 来自插件随聊天上报的角色档案——角色发出 `/bdqq 你的QQ号` 时就会带上，若之前从未发过言，先随便在公屏发一条或重新 `/bdqq` 一次即可补齐；⑤ 在线状态来自服务器日志监听，`所在地图` 显示 `(离线)` 说明日志判定角色已下线或日志路径没配对/该地图日志监听未连上，看面板「实时动态」的 `正在监听日志`；⑥ `[归属地]` 目前固定为 `—`，是预留字段。

**Q：面板一键部署插件提示找不到 DLL / 部署失败的实例怎么办？**
A：完整版 `CrossChat.exe` 已内置 `CrossChat.dll`，正常会显示「DLL 已就绪（程序内置）」；若真的显示「未找到」，说明 exe 不完整，请重新拿完整的 `CrossChat.exe`，或在卡片里点「选择文件 → 上传 CrossChat.dll」手工放一份（校验 MZ 头、≥2KB）。实例结果里提示「没有 ArkApi 目录」说明那个实例没装 AsaApi，先装 AsaApi 再部署；提示「还没有设置有效的服务器实例根目录 / 没有找到包含 ShooterGame\Binaries\Win64 的服务器实例」时，点卡片上的「🔍 自动寻找服务器路径」即可自动找到并保存（它会读开服器 `userconfig.json`、`*.profile`、地图日志路径，最后浅扫磁盘；填的是开服器程序目录或存档目录也没关系，部署时会自动纠正）。仍找不到说明本机还没下载过服务端文件（需要某个实例下有 `ShooterGame\Binaries\Win64` 且已有 `Saved\Config\WindowsServer` 或 `ArkAscendedServer.exe`）。部署后记得重启实例或等 AsaApi 热重载。

**Q：为什么 QQ 不自动下载了？电脑上还没有装 QQ 怎么办？**
A：为了省掉约 2GB 的下载、也避免 QQ 下载源失效，程序**只下载 QQ 机器人本体（约 36MB）**，电脑版 QQ 需要你自己安装（用官网或你已经有的 QQ 安装包都行，一路点「下一步」）。面板下载完机器人后会检查电脑上有没有 QQ：
- 没检测到：卡片会显示「还差一步：电脑上还没有安装 QQ」，点「① 去官网下载电脑版 QQ」装好后，回来点「② 我已装好 QQ，继续」即可（提示没检测到就等 5 秒再点一次）；
- QQ 装在非默认位置（比如绿色版/自定盘）：展开「高级选项」，把「QQ 程序路径」填成 `QQ.exe` 的完整路径并保存。
- 装的是旧版 QQ（QQNT 以外）或精简版可能不被 NapCat 支持，请装官网最新版电脑版 QQ。

**Q：面板里点「下载 QQ 机器人程序」失败了怎么办？**
A：每一类失败卡片上都会用红字说明原因和下一步，可对照处理：
- **下载失败 / 很慢 / 卡住**：GitHub 访问不稳定，脚本会自动换线路、换仓库重试；都失败时展开「高级选项」→ 点「刷新下载源」→ 下拉换一个可用仓库，再点「重新安装」。内置源是社区归档仓库（官方仓库已停更清空），以后若失效可在 `config.json` 的 `napcat.source` 填其它可用仓库 `作者/仓库名` 或完整 GitHub 链接。
- **一直转圈没进度**：确认安装磁盘（默认程序所在盘）有至少 200MB 空闲，且电脑能上外网；下载本身只有约 36MB。
- **想换盘/换目录**：高级选项里改「安装目录」后保存，再点「重新安装」。
- **实在装不上**：可改用 Lagrange.OneBot / go-cqhttp，在「QQ 机器人账号绑定」里填它们的地址、Token 和群号，游戏里的功能完全一样。

**Q：扫码后一直「等待扫码登录」或二维码不显示？**
A：二维码通常启动后 3～15 秒出现，稍等会自动刷新（过期也会自动换新）。若超过 1 分钟没有，展开高级选项看日志里的报错，点「停止 QQ 机器人」再「启动并显示二维码」重试。卡片上也会给一个「网页登录」链接，可以点开在浏览器里用它登录（v1.5.6 起已修正日志里 `http://[::]:6099` 这种 IPv6 通配地址打不开的问题，自动换成 `127.0.0.1:6099`）。另外确认服务器系统时间准确（时间偏差大会导致二维码/登录失败）。
**手机点了「确认登录」后没反应**：最常见是日志里出现 `当前账号(xxx)已登录,无法重复登录`——同一个 QQ 不能同时登录在两个 QQ 客户端/机器人框架里（例如你已经用桌面 QQ 或另一个机器人框架登着这个号）。v1.5.6 起卡片会直接把这段错误显示出来。处理：① 先退出/停掉服务器上登着这个 QQ 的客户端或框架，点「停止 QQ 机器人」→「启动」再扫一次；② 换一个 QQ 小号扫码；③ 如果那个已登录的框架本来就能用（其它 OneBot 框架），不用 NapCat，直接在「QQ 机器人账号绑定」里填它的 OneBot WebSocket 地址和 Token 即可。

**Q：用 QQ 机器人有风险吗？**
A：NapCat 属于第三方协议端（模拟 QQ 客户端），存在被腾讯风控（限制登录/冻结）的风险。请**务必使用小号**，不要用主号，也不要拿它频繁加群或群发。机器人掉线后重新扫码即可。

**Q：服务器重启后 QQ 机器人会自动上线吗？**
A：NapCat 进程在面板启动后会一直运行，直到电脑重启或手动停止。**v1.6.2 起退出/更新 CrossChat.exe 默认不再关闭 QQ 机器人**（`napcat.keep_alive_on_exit=true`）：机器人继续保持在线，下次打开几秒内自动连回，不用重新扫码/登录。**v1.6.1 起还支持免扫码快速登录**：登录成功过一次后，程序会记住登录过的 QQ 号（`config.json` 里 `napcat.quick_login_qq`，也会从 NapCat 的 `onebot11_<QQ号>.json` 自动推断），下次启动/更新 exe 时自动用该 QQ 号发起 NapCat 的快速登录，通常不用再扫码；只有登录态过期或该 QQ 正登在桌面 QQ 上（同号冲突）时才会回退到二维码。电脑/服务器重启后打开面板点「启动 QQ 机器人」，等十几秒看是否自动连上即可。注意：**桌面版 QQ 已登录不能直接给本程序当机器人**（桌面 QQ 不提供 OneBot 接口，NapCat 也不能附加到已运行的桌面 QQ 进程），需要在电脑上退出该号，让 NapCat 用这个号快速登录/扫码登录一次。

**Q：Linux 上能用吗？**
A：机器人是纯 Python，可跨平台运行；插件是 Windows DLL（AsaApi Windows 版）。本方案面向截图中的 Windows 开服器。

---

## 9. 测试

```bash
cd CrossChat
python tests/test_e2e.py
```

覆盖内容：

- 日志解析单测（上线/下线/驯服含中文部落名 `无敌测试`/玩家被击杀/己方恐龙被击杀/同部落玩家击杀标记/骑龙杀自己龙不解析/冰冻/无关行/重复行、模板渲染）；
- 自己人杀自己龙默认不播报（e2e 验证默认静默、`dino_killed_by_tribe=true` 后播报 `无敌测试部落的闪电飞龙 - Lvl 7 被 Human - Lvl 1 击杀了` 类文案）与开服器名字识别（`Profiles\*.profile` → `state.maps[].asm_name`，如 `Server2 → JB`；显示名留空时回落开服器名字）；
- 生物中英文对照单测（中/英/双语、Juvenile/Baby/X-/Tek/Skeletal/Alpha 等前缀、活动变体、未收录名字原样返回、配置规范化）；
- **跨服颜色与配置规范化单测**：`normalize_rgba`（0~255 截断、透明度 0~1 与 0~255、非法回退）、`rgba_to_rich`（转 0~1 浮点串）、`chat_colors` 归一化、旧版单机器人配置迁移为 `bindings[0]` 与多绑定 id 去重、`tasks` 字段（`daily_times` 字符串拆分、非法时刻）规范化；
- **RCON 配置解析单测**：面板手填优先、自动读 `GameUserSettings.ini`（含 UTF-8/UTF-16、`RCONEnabled=False`、缺 `ServerAdminPassword`、缺端口）、从日志路径/`servers_root` 推断实例目录、`rcon_public` 不泄露密码；
- **定时任务调度单测**：间隔模式倒计时公告（如「还剩 1 分钟」文案渲染）、到点执行 wipe/save、下次执行时间、关闭开关后停止调度、`daily` 模式跨天与非法时间跳过；
- 启动真实 `bot.py` 进程 + mock OneBot 服务（多机器人）+ 假 RCON 服务 + 假插件；
- 游戏聊天→QQ 群（纯文本）、跨地图转发且不回显给自己、QQ 群消息→全部地图且不回发 QQ；跨服文本带 `<RichColor>` 颜色（默认色/自定义四色/归一化数值/关闭颜色后纯文本）；QQ→游戏发言人带颜色；
- 日志事件转发与去重（RichColor 行不重复）；
- 非目标群消息、`/帮助` 前缀过滤，`/状态` 回复；
- **多 QQ 机器人绑定**：两个 mock 机器人各自自动识别登录 QQ 与昵称（`get_login_info`）、第三个绑定 QQ 与实际不符 → 进入 `mismatch` 暂停且不发群/不处理群消息、停用的第四个不连接；各自消息只发各自 `group_id`；第二个机器人群消息正常进游戏；恢复单绑定重连；
- **`/bdqq` 与群内命令**：格式错误只私聊回执（`target_eos` = 本人、不广播、不发群）、`/bdqq <QQ>` 绑定成功私聊回执、群里「我的信息」带 @ 的 13 行角色卡片（含在线状态）、群里「下线」→ 假 RCON 收到 `KickPlayer <EOS>` 并回「下线成功」、之后卡片显示 `(离线)`、未绑定 QQ 发「下线」的提示、`/bdqq 解绑`；
- **定时清野 / 存档接口**：`POST /api/tasks/run` 的 `wipe` → `DestroyWildDinos`、`save` → `SaveWorld`、非法 `kind` 返回 400、目标地图 RCON 未就绪时失败原因包含 `GameUserSettings.ini`；`daily_times = ["04:00","16:00"]` 时 `next_run_text` 正确；
- **插件上传与一键部署**：上传假 DLL（`MZ` 头）成功、过小/非 MZ 拒绝；实例无 ArkApi 时跳过并说明；部署后 `Server2`/`Server3` 出现 `CrossChat.dll`、`.arkapi`、`PluginInfo.json`、`config.json`（`MapName`、`HubPort`、`ServerPort=0`、`ForwardModes=[0]`、`HeartbeatSeconds=15`），已有 `config.json` 不被覆盖；`/api/plugin/refresh` 更新状态；
- **运行日志接口**：`/api/logs?lines=2000` 返回内容包含启动版本与插件部署记录，`/api/logs/download` 带附件头下载；
- 面板配置热更新（关闭某开关即时生效、已连接地图自动写入配置、配置持久化）、面板首页（包含「跨服聊天颜色 / QQ 机器人账号绑定 / 定时清野 / CrossChat.dll 一键部署 / 运行日志 / RCON」等卡片关键文案）、状态接口、测试消息接口；
- **自动寻找服务器路径**：开服器 `userconfig.json`、`*.profile` 里的 `InstallDirectory`、地图日志路径反推、非方舟虚幻游戏目录过滤、找不到时不报错；面板接口 `POST /api/plugin/discover` 与部署时自动纠正根目录；
- **QQ 机器人下载与启动（NapCat）**：
  - 辅助单测：只挑选 `NapCat.Shell.zip`（不选会下载 QQ 的 OneKey 等包）、下载源候选排序与指定源、`onebot11*.json` 保留其它机器人并追加/原地更新 `CrossChat` 条目（自动备份 `.crosschat.bak`）、QQ 路径检测（手动指定路径 / 找不到时返回空）、zip 解压与 zip-slip（路径穿越）拦截、二维码识别、从 ANSI 日志解析 WebUI 地址、未装 QQ 时状态为 `need_qq` 并给出提示；
  - 面板接口实测：未安装时启动被拒并给出提示 → 放入假 NapCat 后 `POST /api/napcat/launch` 自动写 OneBot 配置并启动 → 状态变为「等待扫码登录」并带出 WebUI 地址 → `POST /api/napcat/stop` 后回到「已安装」。
- **自动开服监控 / 开服提醒 / 本机状态检测**：日志标记与 UTC 时间戳年龄、旧日志不误报、`advertising for join` 改名重建后继续监听、共享只读打开不挡改名；网页面板检测到 `Stopped` 自动开启、冷却期不重复、`only_names` 过滤、401 提示；本机检测（用改名后的 `ping.exe` 模拟 `ArkAscendedServer.exe`）：进程在 + `advertising for join` → 绿、进程在但未广播 → 黄（启动中）、日志末尾 `LogExit` → 黄（关闭中）、进程退出 → 红并收到 QQ 群停服提醒且同一次停服不重复发；开服器 `Profiles\*.profile` 名称 / `ProfileID` 读取与地图别名合并、纯日志路径反推实例目录；
- **打包后的 `CrossChat.exe`**：在干净临时目录里实测启动（自动生成 `config.json`、`logs\`、`crosschat_runtime.json`）、面板接口可用（含 `/api/logs`、`/api/logs/download`、插件状态、定时任务状态）、面板端口被占用时自动换端口、重复启动直接复用已有实例、`POST /api/shutdown` 后面板优雅退出并清理 runtime 文件。

> 说明：以上测试全部在本机通过自动化的 mock 环境（假 OneBot / 假 RCON / 假插件 / 假 NapCat）完成，**没有连接真实的 QQ 或 ARK 服务器**；真实环境里的插件加载、游戏内富文本颜色显示、RCON 清野/踢人、多 QQ 号同时在线需要按第 7 节清单在服务器上确认。

---

## 10. 已知限制与后续可扩展

- `CrossChat.dll`（v1.1.0）**已实际编译通过**（GitHub Actions：MSVC 19.52 x64 + AsaApi 2.11，导出 `Plugin_Init` / `Plugin_Unload`，导入 `AsaApi.dll`），并已内置进 `CrossChat.exe`；**但还没有在真实 ARK 服务器里加载运行过**。若加载时 AsaApi 日志报接口/版本错误，把日志发回来即可按你的 AsaApi 版本调整重编。另外 DLL 依赖 VC++ 2015-2022 运行库（`MSVCP140.dll` / `VCRUNTIME140.dll`，一般服务器系统与 AsaApi 本身都已带）。
- **跨服聊天颜色是 ARK `<RichColor>` 富文本**：算法/输出格式（0~1 浮点 RGBA）已由测试断言，但实际显示效果取决于游戏客户端聊天栏对富文本的支持（通常是支持的）；若发现某段没上色、或服务器有聊天类插件改写了消息，把实际显示截图/日志发来再调整。`chat_colors.enabled=false` 时退回纯文本，QQ 群消息始终纯文本。
- **RCON 相关（清野 / 存档 / 群里下线）需要服务器实际开启 RCON**：`GameUserSettings.ini` 的 `[ServerSettings]` 中 `RCONEnabled=True`、`RCONPort`、`ServerAdminPassword`；只读 ini，不解析命令行 `-RCONPort=` 参数（如用命令行指定，请在面板手填端口/密码）。面板重启后 RCON 配置即时生效；「累计在线」从本版本开始统计，之前的历史不会补算。
- **多 QQ 机器人**：每个机器人号需要各自独立的 OneBot WebSocket 端口（面板一键下载的 NapCat 只自动配置第一条绑定，默认 3001）；自动识别 QQ 号依赖 OneBot 实现的 `get_login_info` 接口（NapCat / Lagrange / go-cqhttp 均支持）。同一个 QQ 号不要在两行里重复绑定同一端口。
- **`/bdqq` 绑定与角色卡片**：只识别游戏公屏（`ForwardModes` 含 0）的 `/bdqq ...` 文本，需要插件 v1.1.0；卡片里的等级/部落/角色 ID 依赖角色发言时插件上报的档案字段（玩家更新插件后至少发一次言/重新 `/bdqq` 才有完整数据）；`[归属地]` 目前是占位 `—`（预留，未接入 IP 归属地库）；`[累计在线]`/`[最后上线]` 依赖服务器日志监听和程序持续运行。
- **定时任务的计划时间**按运行本程序这台电脑的本地系统时间计算。`tasks.wake_computer=true`（默认）时通过 Windows 计划任务（`CrossChatWakeTimer`，WakeToRun）到点自动唤醒睡眠/休眠中的电脑执行任务，执行完可继续睡眠；完全关机时无法唤醒。若到点没被唤醒/程序没运行，唤醒或手动开机后比计划时间晚得不超过 `tasks.missed_grace_minutes`（默认 15 分钟）才会补执行一次，超过宽限期则跳过本次并记录/发 QQ 提醒（模板 `task_missed`）；间隔模式同理（晚得超过宽限期就跳过本轮，从下一个周期开始）。唤醒依赖电源计划「允许唤醒定时器」为启用、主板支持 RTC 唤醒，且除 S3/S4 外的 Modern Standby 机型有限制；`runtime.prevent_sleep=true` 是可选替代方案（默认关闭），只阻止 Windows「无人操作自动空闲睡眠」。公告只在目标地图插件已连接时能送达游戏内。
- **插件一键部署**会覆盖实例里已有的同名 `CrossChat.dll` / `.arkapi`，但**不会覆盖已存在的插件 `config.json`**；面板部署生成的插件 `config.json` 默认 `HubHost=127.0.0.1`，跨机器部署时请手动把各实例 `config.json` 的 `HubHost` 改成机器人所在机器 IP 并设置 `Token`（插件与机器人 `hub.token` 两边一致）。部署后需重启实例或等 AsaApi 重载。
- **自动开服监控 / 本机状态检测**：两种检测方式互斥。`panel` 方式依赖开服器（或「小灰灰 web 管理」）的 `GET /api/servers`、`POST /api/server/start?id=…&key=…` 接口，密钥即网页面板的网页管理员密码；401 会明确报错；出厂不预填任何地址密码（仅旧版 `mode=auto` / 无 `mode` 的遗留配置里那组出厂默认地址密码会自动清空；用户自己填写的地址密码保存后不会被清空）。`local`（默认）方式只看本机进程 + 日志：进程按可执行文件完整路径匹配，要求实例目录布局为 `<实例>\ShooterGame\Binaries\Win64\ArkAscendedServer.exe` 与 `Saved\Logs\ShooterGame.log`；「正在关闭（黄）」靠日志末尾 40 行的 `Closing by request` / `LogFileClosed` / `LogExit` 等标记推断，属于启发式判断；日志文件若长期不写入也不影响「运行中」判定（只按是否出现过 `advertising for join`）。本机检测**不调用任何面板接口、不能替你点击开服器的开启按钮**：检测到 🔴 只会发 QQ 群停服提醒；自动开启只能在 `panel` 方式实现（需 `base_url` + `key` 且匹配到 profile 的 `ProfileID`）。停服提醒只在「刚变成已停止」的那一轮发送，若机器人在服务器已停止后才启动，则首次检测到就会发一次。
- **存档备份 / 自动删除**：只复制 `SavedArks` 下的 `*.ark`（实测单图约 139MB，复制耗时与磁盘占用请自行评估；不复制 `*.arkrbf` 轮转备份与集群存档）；RCON `SaveWorld` 返回后等 `wait_seconds` 秒再复制，不校验文件落盘一致性，重要回档前建议自行确认/额外备份。自动删除只在 `<备份目录>\CrossChatAutoSaves` 两层内、文件名匹配 `CrossChat_*_YYYYMMDD-HHMMSS.ark` 且时间早于保留天数的文件上执行，按文件名里的本地时间判断，不依赖文件修改时间。
- **QQ 机器人下载与启动的实机验证**：本机已联网验证「探测下载源 → 下载 NapCat.Shell.zip → 校验 zip → 解压 → 自动写 OneBot 配置 → 启动 → 显示二维码 → 扫码连接」的面板流程（本机用假 NapCat 进程模拟启动）；新版 Shell 版通过 `NapCatWinBootMain.exe` 配合你自己安装的 QQ 启动（已按 NapCat 官方 `launcher-user.bat` 的方式实现），第一次在真实机器上使用请确认能弹出二维码，若有问题把 `CrossChat\napcat\logs\napcat.log` 发出来即可排查。
- **社区下载源可能变动**：官方 NapCat 仓库已停更清空，脚本默认用社区归档仓库；若之后都失效，请在 `napcat.source` 填新仓库，或手动下载 `NapCat.Shell.zip` 解压到 `<安装目录>\NapCat.Shell`（脚本会自动识别其中的 `NapCatWinBootMain.exe` / `napcat.bat` / `launcher.bat`）。
- 击杀通知不含坐标（见 FAQ）。
- 聊天仅转发公屏（`mode=0`）；如需把部落/本地频道也跨服，可在插件 `ForwardModes` 中加入对应值（注意跨服后部落频道也会被其它地图看到，慎用；`/bdqq` 绑定要求公屏模式 0 已开启）。
- 在线人数为日志上下线推算的近似值，重连后从 0 重新累计。
- 插件只处理公屏文本聊天；主机/部分平台玩家的聊天受平台限制，可能不走此通道。
