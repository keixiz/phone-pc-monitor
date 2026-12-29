<div align="center">

<a href="https://github.com/keixiz/phone-pc-monitor/releases/tag/v4.19">
  <img src="docs/readme/banner.png" alt="Phone PC Monitor - 手机浏览器就是你的随身电脑控制台" width="100%" />
</a>

<h1>Phone PC Monitor</h1>

<p>
  <strong>一台电脑运行一个程序，手机浏览器打开即控。</strong><br/>
  实时画面、全功能键鼠、电脑声音、有声录屏、文件传输、窗口置前与虚拟屏 —— <strong>手机端零安装 App</strong>，内网直连与公网中转<strong>同一套程序、同一套页面、同一套功能</strong>。
</p>

<p>
  <a href="https://github.com/keixiz/phone-pc-monitor/releases/tag/v4.19"><img src="https://img.shields.io/github/v/release/keixiz/phone-pc-monitor?style=flat-square&color=d8b878&label=Release" alt="Release"></a>
  <a href="https://github.com/keixiz/phone-pc-monitor/releases"><img src="https://img.shields.io/github/downloads/keixiz/phone-pc-monitor/total?style=flat-square&color=6ec3ff&label=Downloads" alt="Downloads"></a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-6ec3ff?style=flat-square&logo=windows&logoColor=white" alt="Platform">
  <img src="https://img.shields.io/badge/Python-3.8%2B%20(CI%203.12)-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
  <a href="#tests"><img src="https://img.shields.io/badge/pytest-336%20passed-52d273?style=flat-square" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-d8b878?style=flat-square" alt="License"></a>
  <a href="https://github.com/keixiz/phone-pc-monitor/stargazers"><img src="https://img.shields.io/github/stars/keixiz/phone-pc-monitor?style=flat-square&color=f1d59b&label=Stars" alt="Stars"></a>
</p>

<p>
  <a href="https://github.com/keixiz/phone-pc-monitor/releases/download/v4.19/phone-pc-monitor-win.zip"><img src="https://img.shields.io/badge/%E2%AC%87%EF%B8%8F%20%E7%AB%8B%E5%8D%B3%E4%B8%8B%E8%BD%BD-Windows%20v4.19%20%E6%AD%A3%E5%BC%8F%E7%89%88%20(zip)-d8b878?style=for-the-badge&labelColor=1a1b20" alt="立即下载 Windows v4.19" height="38"></a>
  &nbsp;
  <a href="#quickstart"><img src="https://img.shields.io/badge/%F0%9F%9A%80%20%E5%BF%AB%E9%80%9F%E5%BC%80%E5%A7%8B-%E4%BD%BF%E7%94%A8%E6%95%99%E7%A8%8B-f5f2ea?style=for-the-badge&labelColor=1a1b20" alt="快速开始" height="38"></a>
</p>

<p>
  <a href="#highlights"><b>✨ 核心亮点</b></a> ·
  <a href="#gallery"><b>📸 界面实拍</b></a> ·
  <a href="#architecture"><b>🏗️ 系统架构</b></a> ·
  <a href="#quickstart"><b>🚀 快速开始</b></a> ·
  <a href="#public-network"><b>🌍 公网访问</b></a> ·
  <a href="#features"><b>🛠️ 功能全览</b></a> ·
  <a href="#cli"><b>⌨️ 命令行参数</b></a> ·
  <a href="#tests"><b>✅ 测试与性能</b></a> ·
  <a href="#faq"><b>❓ 常见问题</b></a>
</p>

</div>

---

<a id="highlights"></a>
## ✨ 核心亮点

| 亮点 | 说明 |
|---|---|
| 🗂️ **菜单五分类整合 · 卡片折叠一键收纳（v4.19）** | 系统页从一长串卡片收进 **常用 / 互动 / 文件 / 录制 / 管理** 5 个顶部分类胶囊（吸顶常驻、选中自动记忆），右上角「收起 / 展开」一键折叠或展开当前分类全部卡片，点卡片标题也可单独折叠。**常用**只放电源、连接二维码、聊天三张高频卡；**管理**把虚拟屏、推流统计、设备台账、壁纸、摄像头、进程、诊断、命令等 9 项高级工具整齐折叠成标题列表，状态胶囊折叠时依然可见。控制页同步整合为 **键鼠键盘 / 演示与窗口 / 涂鸦与工具** 3 个分类；声音页只留声音推流、音量亮度与音频播放（喊话 TTS、屏幕横幅气泡、定时提醒统一迁入「系统 → 互动」，不再散在两页找不到）。 |
| ⚡ **电源操作大修 · 内联确认真实回执（v4.19）** | 修通旧版电源区 5 个按钮里 4 个完全没绑事件、以及全站 **9 处原生 `confirm()` 被手机浏览器/WebView 静默拦截返回 false**（关机、重启、息屏、结束进程、热更新应用、删除文件、退出登录等点了没反应的头号元凶）！新增**睡眠**按钮；锁屏/息屏/睡眠/取消关机即点即执行，关机/重启/注销在卡片内弹出**内联确认框**（支持 10/15/30/60 秒倒计时档位），点击结果直接写在按钮下方状态行——来自电脑端真实返回码。后端先自动 `shutdown /a` 清理旧计划避免 **1190「另一个关机正在进行」冲突**，检查真实返回码，权限不足自动启用 `SeShutdownPrivilege` **提权重试**，无任务时取消关机不误报红错；改用 `LockWorkStation()` 原生锁屏。 |
| 🎨 **屏幕横幅 & 角落气泡全参数 DIY（v4.19）** | 补齐了此前「界面没有入口打不开」的横幅功能并彻底重做：支持 **滚动横幅 / 固定横幅（静态多行居中）/ 角落气泡** 三种形态；内置 **8 套质感模板**（黑金质感、科技蓝光、极简白玻、霓虹甜酷、警示红、薄荷清新、落日暖橙、赛博紫），选中后还能自由改文字色、背景色、边框色/宽度、透明度、字号、加粗、滚动速度、图标（10 种常用 Emoji 或自定义）、显示位置（横幅 3 位置、气泡 **7 位置**）与显示时长（**支持 0 秒常驻**）。手机端内置**模拟桌面实时预览舞台**，所见即所得；支持点击浮窗关闭、一键「清空屏幕浮窗」、气泡多条自动堆叠补位与可选提示音。 |
| 💬 **双向对话聊天 · 气泡 / Emoji / 历史 / 未读角标（v4.19）** | 聊天不再是单调文本框：全屏聊天窗与系统页「常用」内嵌聊天卡同步显示，**手机右侧金色圆角气泡、电脑左侧蓝灰气泡 + 昵称与时间戳**；内置 **49 个 Emoji 表情面板**、**6 条快捷短语胶囊**一键直发、**昵称/对方备注/我的气泡颜色（金蓝绿粉四色）/震动与提示音开关**个性化设置。收到电脑回复时**绝不弹中央 toast 遮挡画面**，改为**卡片右上角数字未读角标 + 底部「系统」Tab 小红点**，打开聊天面板自动清零；自动同步电脑端聊天记录（本地持久化最多 120 条 + 服务端历史合并去重）。电脑端同步换新为黑金气泡聊天窗（输入框、快捷短语、置顶开关、历史保留），可勾选「收到消息电脑弹气泡」预览 6 秒提醒。 |
| 🚫 **全局零遮挡弹窗 · 零原生弹窗（v4.19）** | 不仅在关闭触控时不弹气泡，v4.19 把**全局后端 `toast` 推送在入口统一拦截**：后端兼容协议保持不变，手机端把剪贴板、电源、横幅、TTS、提醒等反馈**全部写入对应卡片底部的内联状态文字**，任何后端消息都不会再在手机画面正中央弹大黑框挡画面。全站 `confirm()` / `prompt()` **彻底清零**，统一替换为底部内联确认浮条或卡片内确认框；热更新应用按钮改用内联确认后，即使在拦截原生弹窗的浏览器里也能正常热更新。顺带修通剪贴板读取/发送回执内联显示与**打包下载目录改用直接下载（不再开新窗口被手机浏览器拦截）**。 |
| ✍️ **书写痕迹记录与一笔一画回放（v4.18）** | 只截电脑屏幕**发生变化的小块区域**（不录全屏视频）：屏幕静止时零增长，落墨后用无损 PNG 补丁 + 定期关键帧精确重建画面，**末帧与原图逐像素差为 0**。系统页「书写痕迹」一键开始/停止保存，网页内可**拖动进度回看任意一笔、0.5×~8× 倍速、保存当前帧 PNG**，还能**导出单文件离线 HTML** 发给别人——无需联网无需播放器，双击就能看笔迹出现全过程。全程卡片内文字反馈，**零中央气泡**。 |
| 🎬 **H.264 视频流引擎，告别逐帧 JPEG 卡顿（v4.15）** | 用 **PyAV `libx264` 帧间预测编码**（内嵌 FFmpeg DLL，电脑无需装 `ffmpeg`）替代旧版每秒 3~5 张 JPEG 大图：编码端 `veryfast + zerolatency` 低延迟软编，封装 **fMP4** 经 WebSocket 推送，手机浏览器 **MSE（MediaSource Extensions）原生解码播放**。同画面 1080p 基准实测流量比 JPEG q80 **节省 92.6%（约 1/13.5）**，省出的带宽让帧率可直冲 30fps 且画质更高清。面板「视频编码」支持 **H.264 视频流 / JPEG 兼容模式** 一键切换，**最后一帧定格无缝过渡零白屏**；浏览器不支持 MSE 或运行异常时**自动回退 JPEG** 并提示。 |
| 🎛️ **画质四维独立，不再三档绑死** | **分辨率 / 帧率 / 码率上限 / 色度** 四个维度互不绑定，改一项其余不动。**`4:4:4 文字清晰`** 关闭色度抽样（`subsampling=0`），代码与彩色小字边缘不发虚、无彩边，且**纯软件编码无需显卡**；看视频切 `4:2:0 省流` 更省带宽。 |
| ⚙️ **双环码控，带宽真压得下来** | 内环 `BitrateLimiter` 按原始编码字节动态调 JPEG 质量（4:4:4 保底质量 40 护住文字），外环 `TokenBucketShaper` 令牌桶硬限发送码率。原生 2K 4:4:4 设 3M 上限，实测从 **35.45 Mbps 压到 3.06 Mbps**（缩小 11.6 倍）且尺寸不缩水。 |
| 🧠 **弱网自动阶梯 + 按设备记忆** | 「弱网自动降档」**只动设为「自动」的维度**——你手动锁死的 `720p` 或 `4:4:4` 绝不会被偷偷改掉。设置原子落盘 `quality_prefs.json` 绑定设备，刷新、断线重连甚至**重启服务端进程**都自动恢复。 |
| 🔊 **电脑声音与有声录屏全链路** | `soundcard` WASAPI 系统回环抓电脑正在放的声音；IMA **ADPCM 4:1 压缩**（384 / 256 / 96 kbps 三档音质，带宽降到 PCM 的 1/4）+ **静音门控**（无声不发包、恢复首包自动重同步）。录屏可经 `ffmpeg` 混入 **AAC 128k** 音轨，产出**有声 MP4**。 |
| ⌨️ **专业级远控输入体验** | 输入协议 v2 按下/抬起分离、**粘滞修饰键**（点一下金亮按住、再点松开）、中文 Unicode 整段直输；**键盘三模式**（草稿 / 直输 / 全键盘）、全屏悬浮键盘、镂空滚轮、**自定义快捷键**增删排序、**Pointer Lock 相对鼠标**（游戏转视角）、**IME 输入框焦点探测**。 |
| 🌐 **一套程序打通内网与公网** | 同一 Wi-Fi / 手机热点 / 电脑热点直连零外网依赖；**UDP 45678 + HMAC-SHA256** 局域网安全搜电脑（广播不含 token 明文）；无公网 IP 时内置 `--tunnel-server` / `--tunnel-client` 纯 TCP 中转，也兼容 frp、Cloudflare Tunnel、Tailscale。 |
| 🗂️ **文件、剪贴板与窗口运维** | **2MB 分块断点续传**（单文件最大 2GB）、上传整个文件夹保留目录、拖拽/粘贴上传、任务队列重试、zip 打包下载、HTTP Range 断点续传；剪贴板双向自动同步带防回环；远端窗口一键**切换置前**。 |
| 🪟 **虚拟屏与隐私守护** | 虚拟显示器多插槽独立串流（不占物理显示器），断线宽限自动回收、物理屏真黑；一键隐私黑屏 + 本机输入锁（手机仍可控，定时自动解除防锁死）。**v4.16 驱动安装大修**：内嵌官方签名驱动包离线兜底、独立 UAC worker 子进程直装、非 API 网页资产解析防 403 限流。 |
| 🛡️ **工程级稳定与省心升级** | **守护进程看门狗**（卡死 180 秒自动拉起、连续崩溃回退旧版）+ 单实例防冲突；**热更新**直接上传 Release zip，sha256 校验 + 替换 + 30 秒未起监听**自动回滚**；无人观看时零截屏节能；一键诊断报告**不显示 token 明文**。 |

---

<a id="gallery"></a>
## 📸 界面实拍

> 以下均为 **真实界面实拍图**，统一黑金深色视觉，底部 5 大标签（画面 / 控制 / 声音 / 系统 / 更新）+ 顶部实时状态胶囊。

### 🗂️ 菜单分类收纳 · 电源内联确认 · 横幅气泡 DIY · 双向聊天（v4.19 实拍）

> 以下均为 **v4.19 真机 Chromium 浏览器实拍**（412×915 手机视口、2× 分辨率），全部交互经 Playwright 真点击验证：**0 次中央遮挡气泡、0 次原生 `confirm` 弹窗、0 个 JS 报错**，所有电源/横幅/气泡/语音/闹钟结果均为后端真实回传。

**① 系统五分类吸顶切换 + 电源宫格与内联确认（不弹系统窗口）**

<table>
  <tr>
    <td align="center" width="50%"><img src="docs/ui-shots/sys-v419-categories-common.png" alt="系统页五分类与电源宫格" height="540" /><br><sub><b>常用分类一屏搞定</b> · 锁屏 / 息屏 / 睡眠 / 重启 / 关机五宫格 + 取消关机与 10~60 秒延时档 · 连接与内嵌聊天收纳其下（演示令牌已脱敏）</sub></td>
    <td align="center" width="50%"><img src="docs/ui-shots/sys-v419-power-inline-confirm.png" alt="关机内联确认框" height="540" /><br><sub><b>内联确认框替代原生 confirm</b> · 点关机在卡片内直接问「确定 15 秒后关机吗」，确认后显示电脑真实回执，不再被浏览器拦截</sub></td>
  </tr>
</table>

**② 屏幕横幅 & 角落气泡：8 套模板 + 实时桌面预览 + 全参数 DIY**

<table>
  <tr>
    <td align="center" width="50%"><img src="docs/ui-shots/sys-v419-broadcast-gold.png" alt="屏幕横幅黑金模板实时预览" height="540" /><br><sub><b>滚动 / 固定横幅 · 黑金质感</b> · 模拟桌面舞台实时预览文字与配色 · 图标 / 模板 / 位置 / 色板点选即改</sub></td>
    <td align="center" width="50%"><img src="docs/ui-shots/sys-v419-broadcast-popup.png" alt="角落气泡霓虹甜酷模板预览" height="540" /><br><sub><b>角落气泡 · 霓虹甜酷</b> · 7 个屏幕位置任选 · 背景透明度与边框独立可调，多条自动堆叠不重叠</sub></td>
  </tr>
</table>

**③ 双向对话聊天：全屏气泡 + Emoji 面板 + 系统页内嵌与未读角标**

<table>
  <tr>
    <td align="center" width="33.3%"><img src="docs/ui-shots/sys-v419-chat-full.png" alt="全屏双向聊天气泡界面" height="380" /><br><sub><b>全屏聊天</b> · 手机金气泡 / 电脑蓝灰气泡 · 快捷短语一键发</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/sys-v419-chat-emoji.png" alt="聊天Emoji表情面板" height="380" /><br><sub><b>Emoji 与个性化</b> · 49 个常用表情一键插入 · 昵称/颜色/提醒可配</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/sys-v419-chat-inline.png" alt="系统页内嵌聊天与未读角标" height="380" /><br><sub><b>内嵌聊天 + 未读角标</b> · 不离开页面直接聊 · 收消息亮数字角标和 Tab 红点</sub></td>
  </tr>
</table>

**④ 语音喊话与定时提醒 · 管理页折叠收纳 · 控制页三分类**

<table>
  <tr>
    <td align="center" width="33.3%"><img src="docs/ui-shots/sys-v419-tts-alarm.png" alt="语音喊话与定时提醒卡片" height="380" /><br><sub><b>系统 → 互动</b> · 语音朗读快捷短语 + 定时提醒自定义分钟/一键取消</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/sys-v419-manage-folded.png" alt="管理分类折叠收纳" height="380" /><br><sub><b>系统 → 管理</b> · 高级工具整齐折叠成标题列表，关键状态胶囊保留</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/sys-v419-control-kb.png" alt="控制页三分类整合" height="380" /><br><sub><b>控制页三分段</b> · 键鼠键盘 / 演示与窗口 / 涂鸦与工具互不干扰</sub></td>
  </tr>
</table>

### ✍️ 书写痕迹：一笔一画真实回放（v4.18 实拍）

> 以下为真实差分引擎录制 1280×720 手写「永」字（五笔顺序）后，在浏览器回放器拖动进度条抓取的**真实回放画面**，末帧与录制原图逐像素对比差值为 **0**：

<img src="docs/ui-shots/ink-v418-stroke-replay-4stages.png" alt="书写痕迹四阶段一笔一画回放实拍" width="100%" />

<table>
  <tr>
    <td align="center" width="33.3%"><img src="docs/ui-shots/ink-v418-system-card.png" alt="系统页书写痕迹卡片" height="380" /><br><sub><b>系统 → 书写痕迹</b> · 简洁卡片一键录停，列表显示时长与体积</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/ink-v418-replay-modal-mobile.png" alt="手机全屏回放器" height="380" /><br><sub><b>全屏回放器</b> · 拖动进度 / 倍速 / 存图 / 一键导出 HTML</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/ink-v418-exported-html-offline.png" alt="导出离线HTML双击播放" height="380" /><br><sub><b>导出离线 HTML</b> · 断网 <code>file://</code> 双击直接回放，可直接发给他人</sub></td>
  </tr>
</table>

### ✨ 首页极简紧凑 · 存图真下载 · 关闭触控零提示（v4.18 实拍）

<table>
  <tr>
    <td align="center" width="50%"><img src="docs/ui-shots/home-v418-clean-mobile.png" alt="v4.18 首页极简布局" height="540" /><br><sub><b>首页更干净</b> · 设备与显示器同一行 · 画质薄条仅一行摘要 · 去掉重复底栏和啰嗦文案 · 存图按钮一键真下载 PNG</sub></td>
    <td align="center" width="50%"><img src="docs/ui-shots/touch-v418-off-zero-tip-mobile.png" alt="关闭触控零提示零胶囊" height="540" /><br><sub><b>关闭触控彻底零提示</b> · 无居中气泡、无左下角胶囊、无震动，画面亮度不变暗（状态看「关闭」高亮与底部「触控关」即可）</sub></td>
  </tr>
</table>

### 🎬 视频编码双引擎 · H.264 生效态 / JPEG 兼容态（v4.15 实拍）

<table>
  <tr>
    <td align="center" width="50%"><img src="docs/ui-shots/h264-v415-mobile.png" alt="H.264 视频流生效面板" height="520" /><br><sub><b>H.264 视频流模式</b> · 绿色「H.264 生效中」徽标 · 显示实时分辨率与编码帧率</sub></td>
    <td align="center" width="50%"><img src="docs/ui-shots/h264-v415-jpeg-mode.png" alt="JPEG 兼容模式面板" height="520" /><br><sub><b>JPEG 兼容模式</b> · 「兼容模式」徽标 · 一键切回逐帧独立编码</sub></td>
  </tr>
</table>

### 🪟 虚拟屏驱动一键安装 · 提权修复与清晰指引（v4.16 实拍）

<table>
  <tr>
    <td align="center" width="50%"><img src="docs/ui-shots/vd-v416-not-installed.png" alt="虚拟屏驱动初始安装面板" /><br><sub><b>双通道安装入口</b> · 一键安装（winget 优先）或跳过 winget 直接用内置官方驱动包直装</sub></td>
    <td align="center" width="50%"><img src="docs/ui-shots/vd-v416-uac-wait.png" alt="UAC 提权等待与进度提示" /><br><sub><b>UAC 等待与实时进度</b> · 明确指引到电脑蓝框点「是」 · 展示详细日志文件路径</sub></td>
  </tr>
  <tr>
    <td align="center" width="50%"><img src="docs/ui-shots/vd-v416-uac-cancelled.png" alt="UAC 取消原因说明与重试" /><br><sub><b>拒绝再猜「为什么失败」</b> · 明确区分用户取消（1223）与安装错误，附驱动包直装备选</sub></td>
    <td align="center" width="50%"><img src="docs/ui-shots/vd-v416-failed.png" alt="失败原因解释与一键复制错误详情" /><br><sub><b>问题码翻译与一键反馈</b> · 把 PnP 错误码翻成中文原因，一键复制错误详情与日志路径</sub></td>
  </tr>
</table>

### 1️⃣ 画质四维独立 · 全屏毛玻璃弹窗 · 电脑声音推流

<table>
  <tr>
    <td align="center" width="33.3%"><img src="docs/ui-shots/q2-quality-panel.png" alt="画质四维独立面板" height="500" /><br><sub><b>画质四维面板</b> · 720p / 30fps / 20M / 4:4:4</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/q2-quality-fs.png" alt="全屏毛玻璃画质弹窗" height="500" /><br><sub><b>全屏毛玻璃弹窗</b> · 1080p / 60fps / 40M / 4:4:4</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/q2-audio.png" alt="电脑声音推流面板" height="500" /><br><sub><b>电脑声音推流</b> · ADPCM 三档音质与静音门控</sub></td>
  </tr>
</table>

- **改画质不用退出全屏**：全屏画面上点画质按钮直接弹出与主面板同款的毛玻璃弹窗，实时显示「当前流」真实参数与链路状态。
- **画面角标 HUD**：开启后在画面角落叠加实时帧率 / 分辨率 / 色度信息条，全屏办公或演示也能一眼核对当前流规格。
- **声音干净省心**：电脑正在放的歌、视频声直接推到手机（不会误改用麦克风）；静音时自动不发包，支持音量独立调节与手机端静音。

### 2️⃣ 远程控制主页 · 虚拟屏多插槽 · 全屏悬浮键盘

<table>
  <tr>
    <td align="center" width="33.3%"><img src="docs/ui-shots/after-control.png" alt="远程控制主页" height="500" /><br><sub><b>远程控制主页</b> · 触控板 / 整段中文发送 / 功能键</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/vd-ready.png" alt="虚拟屏多插槽" height="500" /><br><sub><b>虚拟屏多插槽</b> · 独立串流不占物理显示器</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/p1-floatkb.png" alt="全屏悬浮键盘" height="500" /><br><sub><b>全屏悬浮键盘</b> · 可拖动半透明面板，边玩边输入</sub></td>
  </tr>
</table>

### 3️⃣ 键盘三模式 · 窗口切换置前 · 自定义快捷键

<table>
  <tr>
    <td align="center" width="33.3%"><img src="docs/ui-shots/p1-keyboard3.png" alt="全键盘与粘滞修饰键" height="300" /><br><sub><b>全键盘模式</b> · Ctrl/Alt/Win 粘滞两态金亮</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/p1-windows.png" alt="窗口切换置前" height="300" /><br><sub><b>窗口切换置前</b> · 列出远端窗口一键激活</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/q2-tools.png" alt="自定义快捷键" height="300" /><br><sub><b>自定义快捷键</b> · 增删、排序、实时预览</sub></td>
  </tr>
</table>

### 4️⃣ 剪贴板双向同步 · 设备台账 · 推流统计诊断

<table>
  <tr>
    <td align="center" width="33.3%"><img src="docs/ui-shots/p1-clipboard.png" alt="剪贴板自动同步" height="300" /><br><sub><b>剪贴板自动同步</b> · 指纹去重防 A→B→A 回环</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/p1-ledger.png" alt="设备台账" height="300" /><br><sub><b>设备台账</b> · 在线绿点 / 离线灰点 / 备注同步</sub></td>
    <td align="center" width="33.3%"><img src="docs/ui-shots/p1-stats.png" alt="推流统计与卡顿诊断" height="300" /><br><sub><b>推流统计与诊断</b> · fps / 码率 / RTT / 降档深度</sub></td>
  </tr>
</table>

---

<a id="architecture"></a>
## 🏗️ 系统架构

<div align="center">
  <img src="docs/readme/architecture.png" alt="Phone PC Monitor 系统架构图" width="100%" />
</div>

项目经历过「`server/` 远程版」与「`lan/` 局域网版」两套代码后，从 **v4.8 起彻底收敛为唯一一套一体程序**（`lan/monitor-lan.py` / `phone-pc-monitor.exe`）：

- **被控电脑 = 服务端 + 采集控制端**：手机请求的 HTML、CSS、JS、HTTP 接口、WebSocket 推流、文件上传下载、声音与录屏全部由这一台电脑直接提供。前端资源全部内嵌本地、无任何外部 CDN，**断外网也能完整使用**。
- **公网中转机只转发字节，不做逻辑**：开启 `--tunnel-server` 的公网 VPS 只做 TCP 转发，不解析业务内容、不保存画面/文件/存证；被控电脑用 `--tunnel-client` 主动出站连接 VPS（端口 `7001` 控制、`8000` 对外），NAT 后也能被手机访问。
- **观看端相互隔离**：每个观看者独立发送队列（控制消息优先、画面只留最新帧），慢网络手机不会卡住其他人的画面；单条控制指令异常不会搞挂整条控制通道。

---

<a id="quickstart"></a>
## 🚀 快速开始（5 分钟跑通）

### 方式一：下载编译好的 exe（推荐，被控电脑不用装 Python）

1. **下载**：点上方 [立即下载 v4.19 正式版 zip](https://github.com/keixiz/phone-pc-monitor/releases/download/v4.19/phone-pc-monitor-win.zip)，解压到一个**可写的文件夹**（如桌面或 `D:\phone-pc-monitor`，避免直接放 `C:\Program Files` 导致热更新无写权限）。
   - 包内包含 `phone-pc-monitor.exe`（单文件自带 Python 运行时，**无黑窗口静默运行**）、`static/index.html`、`update-manifest.json`、`开放防火墙.bat`、`预设配置.bat`、`开机自启.bat`、`后台启动.vbs`、热点与摄像头检测脚本等。
2. **放行防火墙（仅首次）**：右键 **`开放防火墙.bat`** → **以管理员身份运行**（放行默认 TCP `8000` 端口）。
3. **启动程序**：双击 **`phone-pc-monitor.exe`**（或先双击 `预设配置.bat` 生成带强随机 token 的 `config.json`）。首次运行会在 exe 旁自动生成：
   - `config.json`：配置文件（含随机 `token`）；
   - `访问地址.txt`：列出当前电脑所有可访问地址，形如 `http://192.168.137.1:8000/?token=xxxxxxxx`（**已带 token，打开自动登录**）；
   - `monitor-lan.log`：静默运行日志（排查问题时看它）。
4. **手机连接**：确保手机与电脑网络互通（见下方三种组网方式），用浏览器打开 `访问地址.txt` 里的任意一个地址即可。也可以点页面「连接与二维码」用另一台手机扫码直连，或在 Safari / Chrome 菜单选「**添加到主屏幕**」，以后像 App 一样点开。

> 💡 **首次运行小贴士**
> - exe 首次启动会先自解压到临时目录，慢 1~2 秒属正常现象；任务管理器里看到**两个 `phone-pc-monitor.exe` 是正常的**（一个是守护进程、一个是主程序）。想彻底退出请结束守护进程或全部结束。
> - 程序未购买商业代码签名证书，Windows SmartScreen 若提示「未知发布者」，点「**更多信息 → 仍要运行**」；个别杀毒软件对 PyInstaller 单文件程序有启发式误报，加入白名单即可。
> - 远程控制全屏游戏或管理员权限窗口时，建议右键 exe **「以管理员身份运行」**，否则系统界面（UIPI）会拦截注入的鼠标键盘。

### 方式二：从源码运行（适合二次开发）

```bash
git clone https://github.com/keixiz/phone-pc-monitor.git
cd phone-pc-monitor/lan

# 安装依赖（Windows 推荐 Python 3.12；仅跑公网中转 VPS 可只装 requirements-tunnel.txt）
pip install -r requirements.txt

# 启动一体服务（首次自动生成 config.json 与随机 token）
python monitor-lan.py
```

Windows 下也可以直接双击 `lan/启动.bat`（自动检查并安装依赖）。无显示器的 Linux 服务器想先验证链路与页面，可加 `--demo` 使用合成画面启动。

### 局域网 / 热点三种组网方式（都不需要公网）

| 方式 | 操作步骤 | 适合场景 |
|---|---|---|
| **A. 手机开热点，电脑连手机** | 1. 手机开「个人热点」并设密码；<br>2. 电脑 Wi-Fi 连上手机热点；<br>3. 启动程序，手机打开 `访问地址.txt` 中 `192.168.x.x` 的地址。 | **最推荐的无外网方案**，两边都不用有宽带/外网，即开即连。 |
| **B. 电脑开移动热点，手机连电脑** | 1. Windows 设置 → 网络和 Internet → 移动热点 → 打开；<br>2. 手机连上电脑发出的 Wi-Fi（如 `192.168.137.1`）；<br>3. 也可右键运行 `启动热点并运行.bat` 自动开热点并启动。 | 电脑接着网线/Wi-Fi 上网，同时发热点给手机直连控制。 |
| **C. 同一 Wi-Fi / 路由器局域网** | 手机和电脑接同一个路由器即可，启动后看 `访问地址.txt`。还可以点「系统 → 搜索局域网电脑」（UDP 45678）自动找到同网段其它电脑。 | 办公室、家庭固定网络。若搜不到，检查路由器是否开启了 **AP 隔离 / 访客网络隔离**。 |

### 老版本一键升级（热更新，不用手动拷 exe）

1. 被控电脑已运行 **v3.3 及以上**版本；
2. 手机打开控制台 → **底部「更新」标签页**（或「更多 → 系统更新」）；
3. 选择刚下载的 **`phone-pc-monitor-win.zip`**（**不用解压**）点「上传更新包」；
4. 程序自动校验版本与 `update-manifest.json` 里的 exe `sha256`，显示「待应用」后点「**应用并重启**」；
5. 电脑端自动备份旧 exe（`phone-pc-monitor.old.exe`）、替换并重启，手机断线几秒后自动重连；**30 秒内新程序没起来监听端口会自动回滚旧版本**，只改页面的包还可免重启直接生效。

---

<a id="public-network"></a>
## 🌍 公网访问（没有公网 IP 也能连）

内网和公网用的是**同一个 exe、同一套页面和接口**。不在同一局域网时三选一：

### 方式 1：内置公网隧道（无公网 IP 推荐，自带中转）

准备一台有公网 IP 的 VPS（Linux 或 Windows 均可，不需要在被控电脑上装任何额外内网穿透软件）：

- **第 1 步：公网 VPS 启动中转服务端**（防火墙/安全组放行 **TCP 7001** 和 **TCP 8000**）

  Linux 一键脚本（只装 `aiohttp` 最小依赖，不装截屏依赖）：
  ```bash
  ./run_tunnel_server.sh <强随机隧道token> 7001 8000
  ```
  或者直接用 Python / exe 启动：
  ```bash
  python3 lan/monitor-lan.py --tunnel-server --tunnel-token <强随机隧道token> \
    --tunnel-control-port 7001 --tunnel-public-port 8000

  # 可选：给中转控制通道加 TLS（wss）
  # 追加 --tunnel-cert cert.pem --tunnel-key key.pem
  ```

- **第 2 步：被控电脑作为隧道客户端连接 VPS**（本地照常监听，局域网地址依然可用）

  ```bash
  # 电脑端连到 VPS（若 VPS 配了自签 TLS 证书，可加 --tunnel-insecure 或配置正式证书）
  python monitor-lan.py --tunnel-client wss://公网IP:7001 --tunnel-token <与VPS一致的token>
  # 用官方 exe 同理：phone-pc-monitor.exe --tunnel-client ws://公网IP:7001 --tunnel-token <token>
  ```
  也可以写进被控电脑 `config.json` 持久生效（公网机同理可写 `"tunnel_server": true`）：
  ```json
  {
    "tunnel_client": "wss://公网IP:7001",
    "tunnel_token": "与VPS一致的强token"
  }
  ```
  > 注意：`--tunnel-client` 连接非加密 `ws://` 时按实际地址填写（上例 `wss://` 对应开启了 TLS 的场景）；未配 TLS 证书时公网机与被控端请用 `ws://公网IP:7001`。

- **第 3 步：手机在外网直接访问 VPS 地址**
  浏览器打开 `http://公网IP:8000/?token=<被控电脑的token>`（若被控电脑开了 HTTPS 则用 `https://` 并在手机端信任一次自签证书）。
  **多台电脑**：一台 VPS 的不同公网端口对应不同电脑（各起一组中转实例），或用 `config.json` 的 `name` 与端口区分。

### 方式 2：有公网 IP / IPv6 —— 路由器端口映射

在路由器把外网端口（如 `8000`）映射到被控电脑的 `8000` 端口并放行防火墙，手机直接打开 `http://公网IP:端口/?token=...`。有 IPv6 时也可直接走 IPv6 地址访问（建议开启 HTTPS）。

### 方式 3：第三方隧道 / 组网工具

因为转发的就是同一个一体程序，直接用 **frp**、**Cloudflare Tunnel**、**Tailscale / ZeroTier** 把被控电脑的 `8000` 端口暴露或组网出去即可，所有功能原样可用。详细打包说明见 [docs/build-windows-exe.md](docs/build-windows-exe.md)。

---

<a id="features"></a>
## 🛠️ 功能全览（详细手册）

### 🎨 画质与推流引擎

| 维度 / 功能 | 可选值与行为 |
|---|---|
| **视频编码 `video_codec`** | `h264`（默认，H.264 视频流：WebSocket 推送 fMP4，前端 MSE 解码，码率受上方「码率上限」实时原地调节，编码器按真实采集间隔写入时间戳不卡死不慢放）/ `jpeg`（兼容模式：逐帧独立 JPEG 编码，所有设备可用） |
| **编码引擎自适应保护** | H.264 生效期间若网络 RTT 升高，只原地平滑下调编码码率（`set_bitrate`，不重建编码器、不闪屏），**不误判为画质档位问题去降清晰度**；解码器写入积压时前端主动丢弃过期 P 帧并请求下一关键帧追帧，恢复后保持实时不越落越后 |
| **分辨率 `res`** | `自动` / `原生`（被控当前桌面分辨率，支持 2K+）/ `1440p` / `1080p` / `720p` |
| **帧率 `fps`** | `自动` / `30` / `60` / `90` / `120` / `144` fps |
| **码率上限 `mbps`** | `自动` / `2M` / `5M` / `10M` / `20M` / `40M` / `80M`（Mbps，真实出流上限） |
| **色度模式 `yuv444`** | `4:2:0 省流`（体积小约 28%，适合视频娱乐）/ `4:4:4 文字清晰`（纯 CPU JPEG `subsampling=0`，文字锐利无彩边，码率更高） |
| **弱网自动降档 `adaptive`** | 开启后综合前端回传的 `recv_fps` / RTT / 抖动 / 缓冲深度自动阶梯调整，**只调「自动」项**；「重置为自动」一键恢复四项自动 |
| **按设备记忆** | `save:true` 原子写入服务端 `quality_prefs.json`，不同手机/电脑各自独立记忆；旧三档按钮（流畅/均衡/省流）保留兼容 |
| **其它画面能力** | 屏幕 / **摄像头**切换（严格锁定实体摄像头编号防止误连虚拟设备、MJPG 优先、画面页下拉直选编号自动保存、一键重连、打不开自动回滚屏幕、全画面静止占位提示）；**多物理显示器切换**（`monitor_index`）；鼠标指针叠画（`show_cursor`）；一键存图；画中画（PiP）悬浮小窗；静止跳帧（默认关闭保证持续流畅，可在配置开启） |

### 🖱️ 鼠标与触控手势

| 手势 / 模式 | 效果 |
|---|---|
| **触控板模式** | 单指滑动移动光标（按下不触发左键、不误拖拽图标）；轻点 = 左键单击；长按或双指轻点 = 右键；双指滑动 = 滚轮滚动；双指捏合 = 缩放画面 |
| **直触模式** | 点哪控哪：轻点 = 触点左键单击（快速连点即系统双击）；按住拖动 = 左键拖拽框选；长按 = 触点右键；双指滚动 / 捏合缩放 |
| **关闭触控（仅观看）** | 画面右上角分段按钮「**关闭**」档，或底部「**触控**」按钮一键开关；全屏工具条第一个模式图标在「触控板 → 直触 → 已关闭」间循环。关闭后单指点击、滑动、长按、双指滚动均**不发送任何鼠标指令**（双指捏合缩放画面仍可本地使用），切到 `off` 会自动释放残留按键 |
| **摄像头画面触控保护** | 切到「摄像头」源时，画面显示「仅观看（触控已暂停）」徽标并**自动暂停鼠标触控**（前端手势不发 + 后端 `mouse` 指令硬拦截双重保护）；切回「屏幕」自动恢复触控 |
| **画面直触开关与坐标精度** | DPI 感知使用真实物理像素坐标，Windows 125%/150% 缩放不会点偏 |
| **镂空滚动轮盘** | 画面右下展开惯性滚轮，单指拨动滚页面，不占视野 |
| **Pointer Lock 鼠标锁定** | 全屏菜单开启后锁定光标持续发送相对位移 `dx/dy`，适合游戏第一人称视角（按 Esc 或再点按钮解锁） |
| **PPT 翻页遥控** | 一键上一页 / 下一页 / F5 放映 / Esc 退出放映 |

### ⌨️ 键盘与输入系统

- **键盘三模式**：
  - **草稿模式**：在手机输入框里打好（支持系统拼音输入法联想中文），整段一次性发过去；
  - **直输模式**：敲一个字立刻发一个到电脑，回车发送、退格删除，配 F1~F12 / Home / End / PgUp / PgDn / Del 功能键区；
  - **全键盘模式**：完整 QWERTY 键位布局，修饰键（Ctrl / Shift / Alt / Win）**点一次金亮按住（粘滞）、再点松开**，可与鼠标点击组合做 `Ctrl+点选`。
- **中文 Unicode 注入**：整段中文直接注入到远端文本框，不依赖远端输入法逐字敲拼音。
- **IME 焦点探测**：自动节流探测电脑当前焦点是否为文本输入框（徽标提示），避免在不该打字时误发字符。
- **自定义快捷键**：默认内置「任务管理器 `Ctrl+Shift+Esc`」「锁屏 `Win+L`」「显示桌面 `Win+D`」「切换窗口 `Alt+Tab`」；支持「+ 添加快捷键」自定义名称与组合键（带中文实时预览与非法提示）、左右移调整顺序、删除，列表自动保存在浏览器本地。
- **基础快捷键面板**：`Ctrl+C/V/X/Z`、`Alt+Tab` 等常用组合一键直达。

### 🔊 声音、录屏与互动通知

| 模块 | 功能详情 |
|---|---|
| **电脑声音推流** | 三档音质：**高音质**（48kHz 立体声 ADPCM ≈ **384 kbps**）、**标准**（32kHz 立体声 ADPCM ≈ **256 kbps**）、**省流**（24kHz 单声道 ADPCM ≈ **96 kbps**）；独立开关 **ADPCM 4:1 压缩**（关掉走原始 PCM）与**静音门控**（保留 300ms 尾音、恢复有声首包立即重同步）；运行中随时切换无需重启声卡；手机端音量滑条与静音。 |
| **有声 MP4 录屏** | 录制卡开启「录制时混入电脑声音」后，调用本机 `ffmpeg` 把视频与电脑声音混成 **AAC 128k 音轨 MP4**（优先 H.264 编码，iOS Safari 可直接播放，拿不到 H.264 回退 `mp4v`）；无 ffmpeg 或声卡不可用时自动退回无声录制并写明原因。界面实时显示录制时长、帧数、文件大小。 |
| **音量与亮度** | 调节电脑系统音量（加 / 减 / 静音）、屏幕亮度。 |
| **喊话与语音互动** | 手机上传 `mp3/wav/wma/m4a`（最大 30MB）到电脑播放（暂停/继续/停止/音量/循环）；TTS 文字转语音在电脑朗读；**按住说话**（按住麦克风录音，松手转 WAV 立即在电脑外放，浏览器要求 **HTTPS**，开启方法见 FAQ）；「强制停止」一键杀掉音乐播放与残留朗读进程。 |
| **桌面互动与提醒（v4.19 移至「系统 → 互动」）** | **屏幕横幅**（滚动 / 固定多行静态两种模式，8 套模板 + 文字/背景/边框颜色、透明度、字号、加粗、速度、图标、上中下位置、0 秒常驻时长全参数 DIY）；**角落气泡弹窗**（7 位置、8 模板、点击关闭、自动堆叠、提示音开关）；**双向聊天**（手机内嵌卡或全屏窗 ↔ 电脑黑金聊天窗，Emoji、快捷短语、历史记录、未读角标，电脑可设弹气泡预览）；**语音喊话 TTS**（快捷短语一键朗读 + 电脑端内联回执）；**定时提醒**（1/5/10/30 分钟 + 自定义分钟 + 一键取消全部未触发提醒）；**屏幕涂鸦**（一键从「互动」跳转控制页涂鸦分类直接画）。声音页本身只保留声音推流、音量亮度、音频播放与录音上传。 |
| **定时截图存证** | 按 5 / 15 / 30 分钟自动截图保存到电脑，手机端按「今天 / 昨天」查看（更早历史在电脑 `proof\设备名\日期\` 目录）。 |

### 📁 文件传输与剪贴板

- **上传（手机 → 电脑）**：支持多文件、**整个文件夹上传**（保留子目录结构）、把文件/文件夹**直接拖进卡片**或**复制后在文件页粘贴上传**；**2MB 分块断点续传**（单文件最大 **2GB**，中断/换网后重选同名文件接着传）；1/2/3 并发数可调；重名自动加 `-1` 后缀；可指定桌面/下载/文档/图片/程序目录或手输路径。
- **文件任务队列**：每个任务显示实时进度条、已传/总量、传输速度、完成/失败状态；失败任务支持**「重试（不重选文件）」**（断点续传特性）与「取消并清理」；「已完成」明确提示服务端已确认落盘。
- **下载（电脑 → 手机）**：浏览电脑目录、勾选多文件 **zip 打包下载**、HTTP 流式下载支持 **Range 206 断点续传**，由浏览器下载管理器显示进度，大文件不受内存限制。
- **剪贴板同步**：文本剪贴板双向自动同步（带内容指纹去重防循环推送），也可手动「发送到电脑剪贴板 / 读取电脑剪贴板并复制到手机」。
- **同步目录**：支持按 `(size, mtime)` 缓存 sha256 的文件夹增量同步，几 GB 目录扫描也能秒回。

### 🪟 窗口、虚拟屏、电源与隐私

- **窗口切换与置前**：列出远端当前可见窗口及进程名，一键「置前」切到前台。
- **虚拟显示器（虚拟屏）**：开启独立虚拟屏幕插槽（如 `vd1 · 1920×1080 @ 60Hz`）单独推流到手机，**不占物理显示器**；支持断线宽限时间（0/15/30/60/120 秒）与**断线自动回收**；「物理屏真黑」让物理显示器断开拓扑、鼠标移过也不点亮（回收虚拟屏后恢复）。需先安装虚拟屏驱动，页面支持**一键自动安装**：内置官方原版 SignPath 签名驱动包（仅约 0.18MB）离线兜底，独立 UAC 提权子进程运行、实时回传进度与日志路径，无需开启 Windows 测试模式（详见 [docs/虚拟屏.md](docs/虚拟屏.md) 及下文 v4.16 更新说明）。
- **电源与隐私（v4.19 大修）**：**锁屏 / 息屏 / 睡眠**即点即执行，**取消关机**随时一键撤回；**关机 / 重启 / 注销**在卡片内弹内联确认框（10/15/30/60 秒延时可选），结果实时回执到按钮下方状态行（后端清理旧计划防 1190、自动提权重试、取消无任务不误报）；**电脑黑屏**（显示器全屏蒙黑防窥，电脑按 Esc 或手机再点恢复，文案不再误写「关闭画面输出」）；**隐私屏**（黑屏 + 屏蔽本机物理鼠标键盘，手机远控不受影响，输入锁 10 分钟自动解除防锁死）。
- **系统运维工具**：进程列表查看与结束、打开网址或本地路径、自定义常用软件快捷打开、**更换壁纸**（自动转 JPG，首次换前记录原图，可一键恢复原壁纸）、**命令执行**（实验功能，`config.json` 设 `"allow_commands": true` 才开启，默认关闭）。
- **设备台账与局域网发现**：自动记录连过的电脑（在线/离线状态点、系统、最近连接时间、自定义备注，备注同步显示到顶部设备列表）；「搜索局域网电脑」1.5 秒内发现同网段同 token 的本程序实例，多网卡自动去重优先内网 IP。

### 🗂️ 页面分类与折叠导航速查（v4.19 新增）

| 页面 | 顶部分类 | 各分类收纳内容 |
|---|---|---|
| **系统** | **常用**（默认） | 电源与屏幕（电源宫格、延时、黑屏、隐私屏）、连接与二维码、与电脑对话（内嵌聊天卡） |
| **系统** | **互动** | 屏幕横幅 & 气泡（模板/颜色/位置/字号/透明度全自定义 + 实时预览）、语音喊话 TTS、定时提醒（含取消全部）、屏幕涂鸦跳转 |
| **系统** | **文件** | 文件管理浏览与传输、上传文件/文件夹（默认折叠）、目录同步（默认折叠）、打开与剪贴板、常用软件快捷打开 |
| **系统** | **录制** | 有声屏幕录制与回放下载、书写痕迹记录与回放、定时截图存证（存证频率设置默认折叠） |
| **系统** | **管理** | 输入锁与连接联动（默认展开）；虚拟屏、推流统计/卡顿诊断、设备台账、壁纸、摄像头检测、进程管理、诊断与设置、命令执行（9 项默认折叠收纳） |
| **控制** | **键鼠键盘 / 演示与窗口 / 涂鸦与工具** | 键鼠键盘放触控板、键盘、快捷键与热键；演示与窗口放 PPT 翻页与窗口切换置前；涂鸦与工具放屏幕涂鸦、画面重同步及「去横幅气泡 / 去聊天」快捷跳转 |
| **声音** | 专注声音本身 | 电脑声音推流（音质/压缩/门控）、音量与亮度、音频上传播放与录音喊话；TTS/横幅气泡/闹钟已全部移到「系统 → 互动」 |

---

<a id="cli"></a>
## ⌨️ 命令行参数

主程序 `lan/monitor-lan.py`（或 `phone-pc-monitor.exe`）支持完整的本地运行、公网中转、远程运维与服务化命令行参数（`--help` 查看完整帮助）：

### 基础运行

| 参数 | 说明 |
|---|---|
| `--host` / `--port` | 覆盖监听地址（默认 `0.0.0.0`）与端口（默认 `8000`，取自 `config.json`） |
| `--https` | 启用自签 HTTPS（自动生成 `cert.pem`/`key.pem`，手机麦克风「按住说话」必需） |
| `--demo` / `--no-agent` | `--demo` 用合成画面自测；`--no-agent` 只启动服务器不采集本机画面 |
| `--probe` | 只做摄像头检测并写出 `摄像头检测.txt` 后退出（也可双击 `检测摄像头.bat`） |
| `--self-test-codec [结果.json]` | 编码器自检：用内置 PyAV `libx264` 试编并回读 30 帧测试画面（不启动网络服务，结束即退出），输出 JSON 报告；CI 打包后自动执行此自检 |
| `--no-guardian` | 不启动守护进程（仅调试用；正常模式默认带守护进程看门狗） |

### 公网隧道

| 参数 | 说明 |
|---|---|
| `--tunnel-server` | 以公网中转服务端模式运行（纯 TCP 转发） |
| `--tunnel-client WS_URL` | 作为隧道客户端连到公网机，如 `ws://1.2.3.4:7001` 或 `wss://1.2.3.4:7001` |
| `--tunnel-token` | 隧道鉴权令牌（默认取 `config.json` 的 token，公网建议单独设强 token） |
| `--tunnel-control-port` / `--tunnel-public-port` | 公网机隧道控制端口（默认 `7001`）与对外访问端口（默认 `8000`） |
| `--tunnel-bind` | 公网机隧道监听地址（默认 `0.0.0.0`） |
| `--tunnel-cert` / `--tunnel-key` | 公网机控制通道 TLS 证书与私钥路径（可选，开启 wss） |
| `--tunnel-insecure` | 电脑端连接自签证书的 `wss` 时跳过证书校验（仅限测试） |

### 远程运维 CLI（在另一台电脑/脚本里调用远端）

```bash
# 通用连接参数：--url http://IP:8000 --token <远端token> [--json 以 JSON 输出] [--timeout 秒]
python lan/monitor-lan.py --url http://192.168.1.10:8000 --token <token> --devices              # 列出在线被控设备
python lan/monitor-lan.py --url http://192.168.1.10:8000 --token <token> --shot screen.jpg      # 远程截屏保存到本地
python lan/monitor-lan.py --url http://192.168.1.10:8000 --token <token> --exec "ipconfig"      # 远程执行命令并回显结果
python lan/monitor-lan.py --url http://192.168.1.10:8000 --token <token> --download "C:/a.zip" --out ./a.zip
python lan/monitor-lan.py --url http://192.168.1.10:8000 --token <token> --diag --out diag.md  # 拉取远端诊断报告
python lan/monitor-lan.py --doctor                                                             # 本机环境与网络自检后退出
```

| 参数 | 说明 |
|---|---|
| `--devices` / `--exec CMD` | 列出在线设备 / 远程执行命令（`--exec` 同样受远端 `allow_commands` 策略约束） |
| `--shot [PATH]` / `--download REMOTE` | 远程截图（不传路径默认存 `screenshot.jpg`）/ 下载远端文件到本地 |
| `--out PATH` / `--json` / `--timeout N` | 指定输出保存路径 / JSON 格式输出 / 等待回包超时秒数 |
| `--diag` | 拉取远端被控电脑诊断报告（与 `--doctor` 本机自检区分） |
| `--url` / `--token` | 远端服务地址与访问令牌（缺省自动读取本机 `config.json`） |

### 虚拟屏 CLI 与开机自启服务

| 参数 | 说明 |
|---|---|
| `--vdisplay ACTION` | 虚拟屏动作控制，配合 `--vd-id`、`--vd-width`、`--vd-height`、`--vd-refresh` 设置插槽与分辨率刷新率 |
| `--install-service` | 安装开机自启后台服务（Windows 使用计划任务，Linux 使用 systemd 用户服务），执行完即退出 |
| `--service-status` / `--uninstall-service` | 查询自启服务状态 / 卸载开机自启服务并退出 |

此外，源码与压缩包还附带双击即用的 Windows 批处理脚本：`开机自启.bat` / `开机自启-取消.bat`（写入用户启动目录）、`后台启动.vbs`（无窗口静默）、`开启热点.ps1` / `关闭热点.ps1`、`启动热点并运行.bat`。

---

## ⚙️ 配置说明（`config.json`）

`config.json` 与程序（或源码 `lan/`）同目录，首次运行自动生成；修改后**重启程序**生效。常用配置项：

| 键名 | 默认值 | 说明 |
|---|---|---|
| `host` / `port` | `"0.0.0.0"` / `8000` | 监听地址与 HTTP/WebSocket 端口（改端口后需同步放行防火墙） |
| `token` | 随机生成强 token | 访问令牌；修改后重启，手机需用带新 `?token=` 的地址打开 |
| `name` / `source` | 主机名 / `"screen"` | 设备显示名称与默认画面源 |
| `https` | `false` | 设为 `true` 开启自签 HTTPS（需要手机麦克风权限时必开） |
| `jpeg_quality` / `fps` | 配置基准值 | 传统静态画质基准与目标帧率；切过新画质面板后优先使用按设备记忆的 `quality_prefs.json` |
| `video_codec` | `"h264"` | 默认视频编码：`"h264"`（视频流引擎）或 `"jpeg"`（兼容模式）；页面「视频编码」按钮切换即时生效 |
| `adaptive_stream` | `true` | 弱网自适应流控总开关（与画质面板「弱网自动降档」联动） |
| `show_cursor` | `true` | Windows 截屏是否叠画鼠标指针（mss 原生不抓光标） |
| `skip_still_frames` / `frame_keepalive_seconds` | `false` / 心跳间隔秒 | 是否跳过完全静止帧及静止补帧间隔；默认持续推流保证手感 |
| `audio_loopback` / `audio_loopback_volume` | `false` / 音量值 | 电脑声音回环默认开关与推流音量 |
| `record_with_audio` | `true` | 录屏默认尝试混入电脑声音（需本机可用 `ffmpeg` 与声卡） |
| `clipboard_auto_sync` | 配置默认 | 文本剪贴板自动同步开关默认状态 |
| `discovery_port` | `45678` | 局域网 UDP 发现端口（广播带 HMAC-SHA256 鉴权，不含 token 明文） |
| `vdisplay_grace_seconds` / `vdisplay_auto_reclaim` | `30` / `true` | 虚拟屏断线宽限秒数与到期自动回收 |
| `allow_commands` | `false` | 是否允许远程 PowerShell/Shell 命令执行（安全起见默认关闭） |
| `upload_dir` / `recordings_dir` | 默认目录 | 上传文件默认保存目录与录屏文件保存目录 |
| `tunnel_client` / `tunnel_server` | `""` / `false` | 持久化配置公网隧道客户端地址或服务端开关 |

---

## 📦 打包 exe 与 CI 自动构建

- **本地 Windows 打包**：在 `lan/` 下双击 **`打包exe.bat`**（需本机已装 Python 与 PyInstaller），输出单文件无窗口程序到 `dist/phone-pc-monitor.exe`。
- **GitHub Actions 云端打包（本地零 Python 环境）**：
  - 工作流：[`.github/workflows/build-windows-exe.yml`](.github/workflows/build-windows-exe.yml)（`windows-latest` + Python `3.12` + PyInstaller）。
  - 推 `main` 分支或在 Actions 页手动 **Run workflow**：构建完成后在该次运行页面底部下载 `phone-pc-monitor-windows` Artifact。
  - 推 **`v*` 标签**（如 `v4.17`）或发布 Release：自动执行 `tools/check_version.py` **校验 tag 与代码 `APP_VERSION` 一致**，再打包并**真实运行 `phone-pc-monitor.exe --self-test-codec` 验证 PyAV/libx264 已正确内嵌可编码，内置虚拟屏离线签名驱动包完整可用，且书写痕迹模块 `ink_module_ok` 自检通过**，最后用 `tools/make_dist_zip.py` 生成包含 `phone-pc-monitor.exe`、`static/index.html`、`update-manifest.json` 等完整文件的 `phone-pc-monitor-win.zip` 并发布到 **GitHub Releases**（免登录直接下载）。
  - 打包依赖 `lan/requirements.txt` 已锁定 `av==19.1.0`，PyInstaller 通过 `lan/pyinst_hooks/hook-av.py` + `--collect-all av` 连同 FFmpeg DLL（`av.libs`）一起内嵌进单文件 exe，**被控电脑无需另行安装 FFmpeg**。因内置视频编码库，安装包体积会比纯 JPEG 旧版有所增大（属正常现象）。
- 保姆级图文教程（Fork、手动触发、下载、首次运行）：[docs/build-windows-exe.md](docs/build-windows-exe.md)。

---

<a id="tests"></a>
## ✅ 测试与真实性能数据

仓库重视「真跑验证」而不是只写界面。当前全量测试 **`python3 -m pytest -q` → `336 passed`**（同时验证屏蔽 `cv2`/`numpy`/`av`/`mss` 的纯标准库 CI 环境：**`335 passed, 1 skipped`**），覆盖画质引擎、音频编解码、输入协议、局域网发现、虚拟屏、服务化、IME 探测、书写痕迹记录回放、接线回归与 demo 冒烟：

| 测试文件 | 覆盖范围 |
|---|---|
| `test_quality.py` / `test_wiring_q3.py` | 画质四维独立、只调自动项、双环码控、静态哈希提交、设备记忆持久化、第三批全链路接线 |
| `test_audio_codec.py` | IMA ADPCM Python 编解码、静音门控重同步、与参考实现逐字节一致性 |
| `test_input.py` | 输入协议 v2 按下/抬起分离、修饰键粘滞、整段中文 Unicode 注入 |
| `test_lan_discovery.py` / `test_ime_probe.py` | UDP HMAC 发现（错误 token 拒绝）、多网卡去重、输入框焦点探测节流与降级 |
| `test_vdisplay.py` / `test_vdisplay_setup.py` | 虚拟屏插槽状态机、宽限回收、驱动安装流程、UTF-16 INF 编码解析、非 API 资产发现、内置离线包兜底、UAC worker 子进程状态回传与真实 CLI 子进程冒烟 |
| `test_service_install.py` / `test_ext_modules.py` | 服务自启安装/状态/卸载参数生成、外部扩展模块行为 |
| `test_core.py` / `test_wiring_ext.py` / `test_smoke_demo.py` | 版本比较、路径防穿越、sha256 缓存、P0/P1 接线、`--demo` 真进程冒烟与画面收帧 |
| `test_ink_trace.py` | 书写痕迹 RGB 差分、慢写微弱色差累积不漏笔、末帧像素级收敛、全屏自适应、关键帧乱序跳转零像素差、路径防穿越与录制中禁删、离线 HTML 自包含导出、PyInstaller hidden-import 与自检契约，以及真 `--demo` 子进程 WS 录停 + HTTP 全接口与 401 鉴权 E2E |
| `test_h264_stream.py` / `test_touch_modes.py` | H.264 Annex-B/AVCC 解析、fMP4 init/moof/mdat 盒封装与解码回读、码率原地调节、WebSocket 路由双引擎切换、`ViewerOut` 保序队列丢帧等 IDR、版本一致性；触控三档前后端防误触 |

### 真进程零 mock E2E + 真浏览器 CDP 联调实测

以下数据来自真后端进程与真 Chromium 浏览器（WebSocket 抓包 + 浏览器真实解码采样），非静态 mock：

| 测试场景 | 设定 | 实测结果 |
|---|---|---|
| 高清高帧 4:4:4 满帧 | `1080p / 60fps / 80M / 4:4:4` | **60.0 fps 满帧**（推流链路优化前仅 18.0 fps，提升 3.3 倍），采样因子真 `4:4:4` |
| 码率上限硬约束 | `1080p / 4:4:4` 上限 `20 Mbps` | 实测 **19.69 Mbps**（不超上限），浏览器解码尺寸 100% 为 `1920×1080` |
| 2K 高清强压省流 | 原生 `2560×1440` `4:4:4` 上限 `3 Mbps` | 从自动基线 35.45 Mbps 压至 **3.06 Mbps**（缩小 **11.6 倍**），画面尺寸不缩水 |
| 色度切换省流收益 | `1080p` 从 `4:4:4` 切 `4:2:0`（同 20M 上限） | 单帧体积缩小约 **28%**，同上限下帧率 **20.0 → 28.5 fps** |
| 四维独立与档位兼容 | 真点击面板按钮改单项维度 + 旧三档切换 | 改一项其余三项保持不变；旧「流畅/均衡/省流」正常映射；浏览器解码帧 100% 为目标分辨率 |
| 持久化记忆恢复 | 设 `1080p/60/40M/4:4:4` 后刷新 + 杀掉服务端重启 | 重新打开页面按钮与画面全部恢复为 `1080p / 60fps / 40M / 4:4:4` |
| 音频与有声录屏 | ADPCM 压缩、AAC 混音录制 | Python/JS 编解码逐字节一致；`ffprobe` 实测 MP4 同时含视频轨与 **`aac` 音轨** |

### 菜单收纳、电源与互动系统真机联调实测（v4.19 新增）

新增 `tests/test_v419_studio.py` **18 项自动化测试**（纯标准库 + WS，CI 最小依赖直接跑），并全部在真实 Chromium 浏览器（Playwright，手机触屏仿真）逐按钮实测：

| 验证项 | 方法 | 实测结果 |
|---|---|---|
| 关机/重启内联确认与回执 | 点「关机」→ 卡片内确认框弹出 → 点「确认关机」/「取消」 | 确认框正常开合，收到真实回执 `演示模式：已模拟「关机」（未实际操作电脑）` |
| 取消关机 / 息屏 / 锁屏 / 黑屏 / 隐私屏 | 浏览器逐个点击，监听 WS 回执与 `#power-status` | 全部返回对应真实回执；隐私屏按钮在「开启隐私屏 ↔ 解除隐私屏」正确切换 |
| 电源 1190 冲突与提权重试 | mock `_run_shutdown_proc` 模拟返回码 1190/5/1116 | 关机前先执行 `/a` 清旧计划、传入所选延秒（不再硬编码 `/t 5`）；返回码非 0 自动调用提权重试；取消无任务（1116）返回成功 |
| 横幅三种模式与 7 位置几何 | `screen_notice` 纯函数全位置遍历 + WS 发送 `static`/`marquee` | 修复了早期 `pos='top'/'bottom'` 漏给 `w/h` 赋值导致 `UnboundLocalError` 的问题；所有位置均收到「横幅已显示在电脑屏幕上」 |
| 角落气泡自定义与清屏 | 选霓虹甜酷模板 + 图标 + 透明度 + 底部左侧位置发送 → 点清空 | 收到 `气泡已弹出到电脑屏幕`、`已清空电脑屏幕上的横幅与气泡` |
| **弹气泡后进程存活（重大根因回归）** | `--demo` 进程连续发送 `exec`/`overlay`/`popup`/`notice_clear`/`tts`/`alarm`/`chat` | 早期 Linux 下弹 Tk 窗口与抓屏线程并发访问 X11 会触发 `xcb` SIGABRT **把整个后端进程杀死（返回码 -6），后续按钮全没反应**；本版在启动最早期调用 `XInitThreads()` 且 `--demo` 模式隔离真实窗口，实测**全程进程存活、HTTP `/health` 持续正常** |
| TTS 与定时提醒（含自定义与取消） | 发送文字朗读、5 分钟与自定义 2 分钟提醒、取消全部 | 分别收到 `电脑正在朗读：…`、`已订好闹钟，2 分钟后…`、`已取消 1 个未触发的闹钟` |
| 聊天气泡与防压扁 | 连发 3 条手机消息 + 模拟 2 条电脑回复，读取 DOM 高度与角标 | 每行消息高度 `54.8~56.8px`（`flex-shrink:0` 修复了 flex 纵向压扁裁切 bug）；未读徽标显示 `2`、底部系统 Tab 亮红点、打开面板自动清零 |
| **全局后端 toast 免疫** | 触发后端原生 `type:'toast'` 协议消息并监听 `#toast` DOM class | 中央 `#toast` **弹出 0 次**，提示文字直接写进对应卡片 `#open-status` / `#bc-status` 等内联状态行 |
| 原生弹窗与 JS 异常 | 全程挂 `page.on('dialog')` 与 `page.on('pageerror')` + 点击全部分类与 17 个原死键 | **`dialog` 0 次、`pageerror` 0 次、原生 `confirm(`/`prompt(` 源码正则 0 匹配** |

### 书写痕迹与首页体验真浏览器实测（v4.18 新增）

所有数字来自本地真实录制引擎 + Chromium（Playwright）真机操作，非 mock：

| 验证项 | 方法 | 实测结果 |
|---|---|---|
| 笔迹像素还原精度 | 录制 1280×720 手写「永」字五笔，回放跳至末帧与原始画面逐像素比较 | **最大像素差 `0`**（完全无损一致） |
| 示例文件与离线导出体积 | 5.74 秒书写「永」字（103 次画面变化，1280×720） | `.ink` 文件 **316 KB**，导出的自包含离线 HTML 为 **417 KB** |
| 离线 HTML 独立可用性 | 浏览器上下文设 `offline=True`（完全断网）用 `file://` 打开导出 HTML | **0 JS 报错**，底图与笔迹完整载入，进度条可正常拖动回放 |
| 慢写微弱笔迹不漏字 | 单步亮度仅降 6（阈值设为 20）缓慢加深，考验参考差累积 | 完整捕捉并精确收敛；后端采用「只回贴已发送补丁」的重建参考帧，杜绝参考漂移 |
| 连续密集书写存储开销 | 1600×900 画面模拟高速不停写字并翻页 15.27 秒 | 仅 **445.9 KB**（折算完全不歇气连续写约 **1.75 MB/分钟**），**画面静止时零增长** |
| 首页存图按钮 | 点击首页「存图」捕获浏览器真实下载事件 | 下载到真实 PNG `screen-YYYYMMDD-HHMMSS.png`（**1920×1080**），按钮文字短暂显示「已存图 ✓」，无气泡 |
| 破图与「实时画面」根除 | 直接 `removeAttribute('src')` 做极端破坏性测试 | `<img>` `alt=""`、占位为透明图、CSS 兜底 `opacity: 0`，**无破图图标也无文字** |
| 关闭触控零打扰 | 点击触控「关闭」档并持续监听 MutationObserver 与震动接口 | **0 toast 气泡、0 左下胶囊、0 震动**（`badgeDisplay: none`、`hapticDelta: 0`） |
| 全流程气泡统计 | 从开首页 → 关触控 → 存图 → 切系统页 → 打开回放 → 存帧 → 导出全程监听 | 全程 **`toasts_total: []`**，**0 JS 报错** |

> **关于体积的实话**：在纯白底这种极简场景下，H.264 视频编码器把帧间残差压到极限后体积可以很小；「书写痕迹」的核心优势是**像素级无损（小字与彩笔不发虚）、任意拖进度秒跳任意一笔无需视频流解码、单文件离线 HTML 即点即看**，并且长时间书写占用很轻（正常边讲边写一小时约几十 MB）。

### H.264 视频流引擎真编码基准与浏览器 E2E 实测（v4.15 新增）

**① 同画面压缩比实测**（合成 1920×1080 文字+移动窗口桌面，连续 90 帧 = 30fps 跑 3 秒，真 `PyAV 19.1.0 libx264 veryfast tune=zerolatency` 编码 vs Pillow JPEG q80 `subsampling=2`）：

| 编码方案 | 3 秒总字节（含封装 init） | 等效码率 | 平均每帧字节 | 平均编码耗时 | 流量对比 |
|---|---:|---:|---:|---:|---|
| 旧方案：逐帧 JPEG q80（4:2:0） | **12,799.8 KB**（约 12.5 MB） | 34.95 Mbps | 142.2 KB | 5.2 ms/帧 | 基准（100%） |
| 新方案：H.264 fMP4（ABR 上限 16M） | **947.1 KB**（约 0.92 MB） | **2.59 Mbps** | **10.5 KB** | 12.15 ms/帧 | **省流 92.6%（约为 1/13.5）** |

> 说明：2.59 Mbps 是 `max_kbps=16M` 上限下的自然码率（桌面大部分区域静止，帧间残差极小）；当你调高「码率上限」时，编码器可分配更多比特保留高速运动细节。编码平均 12.15 ms/帧远低于 30fps 所需的 33.3 ms 帧预算，在普通多核桌面 CPU 上具备跑满 30fps 的算力余量；前端解码则由浏览器 MSE 调用设备原生解码能力。

**② 真 Chromium 浏览器端到端联调**（真实子进程 `--demo` 服务端 + 手机尺寸 Chromium 页面，MSE 实收实播，零 mock）：

| 场景 | 实测结果 |
|---|---|
| H.264 起播与画面 | `MediaSource` 就绪、codec `avc1.640032`（High@L5.0），`<video>` 实测 `1920×1080`、`paused=false`、canvas 采样非黑，`currentTime` 按真实采集时间轴 1:1 线性推进 |
| H.264 下直触坐标精度 | 切「直触」点击归一化 `(0.25,0.30)`、`(0.50,0.50)`、`(0.75,0.70)`，服务端 `do_mouse` 实收像素坐标 `(480,324)` / `(960,540)` / `(1440,756)`，分毫不差 |
| H.264 → JPEG 切换 | `<video>` 定格最后一帧直至 `<img>` 首张新 JPEG 加载完成再切换，**全程不白屏**；状态徽标切为「兼容模式」，`activeCodec` 同步为 `jpeg` |
| JPEG → H.264 切换 | 后端原地重建编码器并下发新 `init`，前端复用同 `mime` 的 `SourceBuffer` 追加新 init 段，无需刷新页面 2.8 秒内恢复播放 |
| 连续 10 秒稳定性 | 画质引擎 `level` 集合恒为 `[0]`（零误降档），MSE 队列最大积压 `0`，播放时钟持续平滑推进 |
| 写入阻塞追帧恢复 | 模拟解码写入暂停 1.6 秒后恢复，前端自动丢弃过期帧追平到实时，`queued` 回落到 `0` 并继续正常播放；全程 **JS 错误 `0`** |
| 局域网发现安全 | 正确 token / 错误 token 广播探测 | 正确 token 正常搜到；**错误 token 发现数为 0** |
| 前端联调与移动端适配 | 真按钮点击、全屏弹窗、弱网模拟、多尺寸视口 | 联调 11 组全部通过，375px / 430px 手机竖屏**零横向溢出**，控制台 `pageErrors = 0` |

---

## 🗂️ 项目结构与文档索引

```text
phone-pc-monitor/
├── lan/                          # 被控端一体服务（源码运行目录）
│   ├── monitor-lan.py            # 主程序：aiohttp 服务 + 采集推流 + 输入注入 + 热更新 + CLI
│   ├── quality_presets.py        # 第三批画质四维参数引擎、双环码控与按设备记忆
│   ├── audio_codec.py            # IMA ADPCM 4:1 编解码与静音门控
│   ├── lan_discovery.py          # UDP 45678 + HMAC-SHA256 局域网安全发现
│   ├── ime_probe.py              # 远端文本输入框焦点（IME）探测
│   ├── service_install.py        # 开机自启服务（计划任务 / systemd）安装与管理
│   ├── adaptive.py               # 自适应码流策略
│   ├── ledger.py / sys_tools.py  # 设备台账 / 诊断与系统运维工具
│   ├── vdisplay.py / vdisplay_setup.py  # 虚拟显示器插槽控制与驱动引导
│   ├── cli_remote.py             # 远程 CLI 运维客户端（--exec/--shot/--download 等）
│   ├── static/index.html         # 手机端控制台完整前端（单文件内嵌，无外部 CDN）
│   ├── requirements.txt          # 被控端完整依赖（锁定版本）
│   ├── requirements-tunnel.txt   # 公网中转机最小依赖（仅 aiohttp）
│   ├── run_tunnel_server.sh      # Linux 公网中转一键启动脚本
│   └── *.bat / *.ps1 / *.vbs     # 启动、热点、防火墙、自启、预设、摄像头检测与打包脚本
├── tests/                        # pytest 测试套件（278 项测试）
├── tools/                        # make_dist_zip.py（发布 zip 组装校验）、check_version.py（tag 版本校验）
├── mobile-app/                   # 可选 Android 桌面壳工程（Capacitor 7，版本 4.12.0）
├── docs/                         # 设计文档、接口契约与实拍截图
└── .github/workflows/            # GitHub Actions 自动测试与 Windows exe 打包发布流水线
```

### 深入阅读（仓库内文档）

| 文档 | 内容 |
|---|---|
| [docs/新功能速查.md](docs/新功能速查.md) | 第二批 + 第三批全部新功能的「入口位置、行为逻辑、实测结果」速查表 |
| [docs/输入协议.md](docs/输入协议.md) | 输入协议 v2：按下/抬起分离、粘滞修饰键、整段文字与坐标约定 |
| [docs/虚拟屏.md](docs/虚拟屏.md) | 虚拟显示器原理、驱动安装、插槽与宽限回收、物理屏真黑说明 |
| [docs/接口契约-P0P1批次.md](docs/接口契约-P0P1批次.md) | 第二批 P0 清零 + P1 功能的前后端接口契约 |
| [docs/接口契约-第三批-画质音频.md](docs/接口契约-第三批-画质音频.md) | 第三批画质四维、双环码控、音频压缩与录屏的 WS 消息契约 |
| [docs/UI-重构说明.md](docs/UI-重构说明.md) | 四域卡片化 UI 重构设计说明 |
| [docs/能力差距清单.md](docs/能力差距清单.md) | 对标主流远控的能力矩阵、已完成项与后续路线规划 |
| [docs/build-windows-exe.md](docs/build-windows-exe.md) | 使用 GitHub Actions 免本地环境打包 exe 的图文步骤 |

### 技术栈

| 端 | 技术选型 |
|---|---|
| 被控端一体服务 | Python 3.8+（CI 使用 3.12）、`aiohttp`、`mss`、`Pillow`、`pynput`、`psutil`、`opencv-python-headless`、`numpy`、`soundcard`、`cryptography`、`qrcode`；可选 `ffmpeg`（有声录屏混音 AAC） |
| 手机 / 网页端 | 原生 HTML / CSS / JavaScript（无重型前端框架、无外部 CDN，gzip 压缩传输） |
| Android 壳（可选） | Capacitor 7（复用被控端网页控制台） |
| 构建与发布 | PyInstaller `--onefile --noconsole`、GitHub Actions（`windows-latest`） |

---

## 📝 更新记录

### v4.19（2026-12-29 · 当前正式版）

- **🗂️ 系统页五分类整合与折叠收纳**：系统页按「常用 / 互动 / 文件 / 录制 / 管理」五个顶部分类胶囊切换（吸顶、不透明底、记忆上次选中），右上角「收起/展开」一键折叠当前分类卡片，点卡片标题可单独折叠。常用只留电源、连接、聊天；高级低频卡（虚拟屏、诊断、进程、命令、壁纸、摄像头等）默认收进「管理」折叠卡并保留关键状态徽标。控制页整合为「键鼠键盘 / 演示与窗口 / 涂鸦与工具」三个分类；声音页精简为声音推流、音量亮度与音频播放，TTS、横幅气泡与提醒统一迁入「系统 → 互动」。
- **⚡ 关机/重启/电源与「死按钮」大修**：
  - 修通电源区 `lock/cancel/reboot/shutdown/blackout` 等 **17 个在 HTML 里有按钮但 JS 完全没绑事件的死键**（含打开路径、剪贴板、输入锁、摄像头检测、重新拉画面、音频上传/暂停/停止/循环/强停、按住说话、TTS 发送等）。
  - **9 处原生 `confirm()` 全部替换为内联确认**（关机/重启/注销用卡片内确认框，其他用底部内联确认浮条，12 秒无操作自动取消）——根治手机浏览器/WebView 静默拦截原生 `confirm` 导致息屏、快捷软件、热更新应用、结束进程、退出登录等「点了没反应」。
  - 后端 `run_action` 重写：检查真实返回码并回传 `action_ack`；关机/重启前先 `shutdown /a` 清理旧计划防 **1190** 冲突、使用所选延秒（不再写死 `/t 5`）、权限不足自动 `AdjustTokenPrivileges` 启用关机特权重试；取消关机在无任务（1116/1117/2）时不报假错；锁屏改用 `LockWorkStation()`；新增睡眠（`SetSuspendState`）；「黑屏」文案修正为「电脑黑屏（按 Esc 恢复）」不再误导为关闭画面输出。
- **🎨 屏幕横幅 & 气泡样式全自定义**：新增纯标准库模块 `lan/screen_notice.py`（8 套模板、颜色/中文色名规范化、`wrap_text` 像素折行、`popup_geometry` 7 位置自动堆叠与 `overlay_geometry` 位置计算）；支持滚动横幅、固定多行横幅与角落气泡三种模式，自定义文字/背景/边框色、边框宽度、透明度、字号、加粗、滚动速度、图标、7 位置、时长（含 0 常驻）、点击关闭、提示音；手机端带模拟桌面实时预览与一键清空屏幕浮窗。所有改动同步加入 PyInstaller `--hidden-import` 与 exe 启动自检 `notice_module_ok`。
- **💬 双向对话聊天焕新**：电脑端换成黑金气泡聊天窗（左右气泡、快捷短语、置顶切换、关闭保留历史）；手机端新增全屏气泡聊天 + 系统页内嵌聊天卡、Emoji 面板（49 个）、6 条快捷短语、自定义昵称/对方备注/4 色气泡/震动与提示音开关、本地持久化 + 服务端 `chat_history` 合并去重、未读数字角标与底部 Tab 红点（**收到消息不再弹中央 toast**），电脑端可选「收到消息弹气泡」6 秒预览。
- **🚫 全局零遮挡气泡与兼容性**：前端统一接管 `m.type === 'toast'` 入口交由 `__pcmOnServerToast` 分流到各卡片内联状态行（后端 `toast` 协议保持 100% 向后兼容）；剪贴板成功写入追加 `action_ack` 内联提示「已写入电脑剪贴板（N 字）」；目录打包下载去掉 `target=_blank` 防手机浏览器拦截新窗口；开关行文字防挤压重叠、聊天行 `flex-shrink:0` 防压扁。
- **🛡️ 修掉「弹一次气泡后进程崩溃导致后续按钮全部失灵」隐患**：Linux 下 Tk 弹窗线程与抓屏线程并发访问 X11 会因未调 `XInitThreads()` 触发 `xcb` 断言直接杀死整个后端进程（实测返回码 -6）；现已在进程启动最早期初始化 `XInitThreads()`，`--demo` 模式隔离真实 Tk 弹窗只走参数规范化与状态记录，并新增真子进程 WS 回归测试锁死。
- **✅ 测试**：新增 `tests/test_v419_studio.py`（18 项），全量 pytest **`336 passed`**，模拟 CI 最小依赖（屏蔽 `cv2/numpy/av/mss`）**`335 passed, 1 skipped`**。

### v4.18（2026-12-28）
- **✍️ 新增「书写痕迹」记录与回放（系统 → 书写痕迹）**：不从 App 往屏幕画线，而是直接记录电脑屏幕上发生变化的小块区域（支持 8 / 12 / 20 帧每秒采样与 1280 / 1600 / 1920 清晰度选择）。采用「参考差累积 + 重建参考帧回贴 + 定期关键帧」机制，慢写淡笔不漏字、末帧像素级精确还原（实测像素差为 0）。支持网页内全屏回放（拖动进度、0.5×/1×/2×/4×/8× 倍速、重头播放、保存当前帧 PNG）、**一键导出单文件离线 HTML**（内嵌全部笔迹数据，无需联网，双击即可播放与保存画面），列表支持二次点击确认删除；录制与回放全程不弹中央气泡。 exe 自检同步加入 `ink_module_ok` 确保模块内嵌完整。
- **📸 修复首页「存图」点了没反应**：根因是首页 `#act-snap` 按钮在源码里**从未绑定过点击事件**（全屏页的「存图」按钮也是转发点击给它，导致两个都无效）。现已实现从 `<video>`（H.264 流）或 `<img>`（JPEG）直接抓取当前帧导出高清 PNG 下载到本机，按钮文字短暂变为「已存图 ✓」并给予细绿框反馈，不弹气泡；未出画面时明确显示「未出画面」。
- **🖼️ 彻底根除画面上的「空图片小图标」与「实时画面」文字**：将 `<img id="screen">` 的 `alt` 改为空并初始内置 1×1 透明占位图，配合 CSS `font-size:0 / opacity:0` 兜底——即使极端情况下 `src` 被清空也绝不渲染破图图标与文字。
- **🤫 关闭触控彻底零提示**：在 v4.17 去掉居中气泡的基础上，进一步移除左下角「触控已关 · 仅观看」小胶囊、关闭触控时的震动提示（`haptic` 仅在非关闭模式触发），画面也不会变暗。同时顺手修复了**刚打开页面就莫名弹出「输入锁已解除」气泡**的问题（初次同步 `input_lock_state` 不再误报，仅在真正从锁定状态变为解锁时提示）。
- **🧹 首页布局与文案精简**：设备名称胶囊与默认显示器合并为同一行（超长省略号，刷新图标缩小精简）；画质折叠卡标题由「画质与清晰度」精简为「画质」，右侧按钮改为「展开 / 收起」，摘要精简为一行 `fps · 宽×高`（H.264 徽标不再被挤到下一行），卡片内边距收紧更薄；去掉画面底部重复的参数信息条（左上 LIVE 标与画质摘要已足够）、画面页多余副标题和右下角「进入全屏」大文字（保留小巧全屏图标，功能不变）。
- **测试与真浏览器验证**：新增 `test_ink_trace.py` 12 个测试（含重建参考帧回归、真 `--demo` 子进程 WS+HTTP 端到端与 401 鉴权）。全量 pytest 达 **`318 passed`**，模拟 CI 最小依赖环境 **`317 passed, 1 skipped`**。Chromium 真机 E2E 验证笔迹回放像素差为 0、存图真下载、离线 `file://` 脱网播放零报错、关闭触控与全流程 0 气泡。

### v4.17（2026-12-28）

**首页清爽折叠 + 关闭触控彻底零气泡免打扰**：针对「关闭触控不要气泡提醒遮挡画面」「折叠画质选择，首页尽量整洁」反馈专项优化：

- **关闭触控不再弹任何遮挡画面的气泡**：旧版点「关闭」档或底部拇指栏「触控」关闭时，会弹一条 30 多字的居中 toast「触控已关闭：画面仅观看不控鼠标…」；且在关闭触控状态下手指再碰一下屏幕，还会反复弹「触控已关闭（仅观看），不会操控电脑鼠标」。v4.17 彻底移除模式切换与触控关闭后误触画面的居中气泡（保留轻微震动与按钮高亮反馈），画面左下角仅保留一枚精简的小胶囊「触控已关 · 仅观看」提示状态。
- **顺手修掉「什么都没点也隔一会儿弹『操作完成』」的隐藏元凶**：排查中发现 `vdisplay_status`（前端自动发起的虚拟屏状态只读查询）和「启用/禁用」等写操作混在同一个后端分支，末尾统一回发 `{"type":"toast","text":"操作完成"}`——导致页面加载 1.2 秒后屏幕中央就会自动弹出一条莫名其妙的蓝色「操作完成」气泡停留 2.6 秒。v4.17 将 `vdisplay_status` 拆为**纯静默查询分支**（照常回传 `vdisplay_state` 刷新插槽与倒计时，绝不发 toast），只有用户主动点击启用/禁用等写操作才回结果提示。
- **修掉 H.264 画面左上角破图小图标与「实时画面」残字**：纯 H.264 模式起播时尚未收到 JPEG 帧，底层接收手势的 `<img>` 元素为「破图」状态，其原生破图图标和 `alt` 文字会从 `<video>` 透明黑边透出并和 LIVE 角标重叠。v4.17 在无有效 JPEG 源衬底层时通过 `opacity: 0` 与 `font-size: 0` 彻底隐藏破图占位（保留 `<img>` 的 pointer 手势接收能力，有真实 JPEG 底图时不受影响）。
- **画质选择默认折叠，首屏立省约 583px 高度**：首页「画质与清晰度」卡片支持一键折叠，**首次访问默认收起**；收起后卡片仅保留「当前参数实时摘要（分辨率/帧率/码率/色彩）+ 当前编码小徽标（H.264 / JPEG）+ 黑金「画质设置 ▾」按钮」（实测高度从约 675px 压缩到约 92px），一屏即可完整放下画面、快捷按钮与拇指栏。点击标题栏或按钮即可展开全部画质与编码设置，手动展开/收起的状态通过 `localStorage`（`pcm_q2_panel_open`）记忆；所有原控件 DOM 完整保留，`quality2.js` 与 H.264 编码切换逻辑零改动。
- **测试与真机浏览器验证**：新增 4 个自动化测试（源码级无 toast 断言 + **真起 `--demo` 子进程连 WebSocket 连续发送 `vdisplay_status` 与 `mouse release:all` 验证零 `toast` 推送且正常收到 `vdisplay_state`**）。全量 pytest 达 **`306 passed`**。真 Chromium 390×844 手机视口 E2E 验证：加载后 6 秒内零自动气泡、右上角关闭/关闭后点画面中央/拇指栏开关四种操作零气泡、折叠默认收起、展开后点击分辨率档位正常下发 WS 画质参数、刷新后记忆状态正确。

### v4.16（2026-12-28）

**虚拟屏驱动安装链路彻底重构：修掉「UAC 点了「是」也装不上」的四大根因，新增 0.18MB 官方签名驱动离线兜底**：

- **根因 1 修复：exe 下 UAC 提权误用 `sys.executable` 跑 `.py` 脚本必挂**：旧版提权子进程写 `_elevated_runner.py` 后令 `sys.executable` 去执行它——打包后 `sys.executable` 是 `phone-pc-monitor.exe`（不是 Python 解释器），收到 `.py` 位置参数直接被 `argparse` 以退出码 2 拒绝，而且发布 zip 根本没有那两个源文件，导致 `install_status.json` 永远不生成，最后误报「可能在电脑屏幕上取消了 UAC 弹窗」。v4.16 改为让 `phone-pc-monitor.exe` 携带 **`--vdisplay-install-worker <job.json>`** 参数作为 UAC 子进程运行，在 `__main__` 最开头（单实例锁、守护进程与端口绑定之前）拦截执行，子进程通过独立任务文件与**原子写入**的状态 JSON 汇报进度与最终结果，提权方式升级为 `ShellExecuteExW`（可精准区分「用户点了否/关闭（错误码 1223）」并立即给出可操作提示）。
- **根因 2 修复：官方 INF 为 UTF-16LE BOM 却被按 UTF-8 读取**：实测官方 `26.12.3` 包的 `MttVDD.inf` 前 4 字节为 `FF FE 3B 00`（UTF-16LE），按 UTF-8 读会出现 ` ` 分隔符导致正则 `Root\` 永远匹配不到，报「未能从 INF 文件解析出 Root\ 硬件 ID」。新增多编码自适应 `read_inf_text`（支持 UTF-8 BOM、UTF-16LE/BE 带 BOM 与无 BOM NUL 比例识别、GBK 中文系统编码兜底），`parse_inf_hardware_id` 同时过滤残留 NUL 并支持 `Root\MttVDD` 等写法。
- **根因 3 修复：匿名 `api.github.com` 易遭 403 限流 & 资产挑选误中 audio/x86**：官方资产查询改为**优先走 `github.com/releases/latest` 重定向获取 tag + `releases/expanded_assets/<tag>` 网页解析资产链接**（不经 API 配额限制），网页通道不可用时才回退 `fetch_json` API；下载阶段支持 `ghfast.top` / `gh-proxy.com` 加速镜像依次兜底（仅网络异常时切换，已下载成功不重复下载）。`choose_driver_asset` 严格排除 `arm64`、`x86`、`audio`、控制面板 exe 与 GUI 包，按 release 顺序自动跳过没有合格 x64 驱动包的版本（如只发 ARM64/x86/声卡的 `25.7.23`）。
- **内置官方原版签名驱动包离线兜底（仅 0.18MB）**：将上游 `VirtualDrivers/Virtual-Display-Driver` 发布的官方原版 `VirtualDisplayDriver-x64.Driver.Only.zip`（189,381 字节，含 `MttVDD.cat` SignPath 签名文件、`MttVDD.dll`、`MttVDD.inf` 与 `vdd_settings.xml`，未改一字节）连同上游 MIT LICENSE 一起内嵌进 exe（PyInstaller `--add-data "drivers_vdd;drivers_vdd"`，Workflow 与本地 `打包exe.bat` 同步配置）。在线下载或 winget 全部失败时自动回退到该内置包离线解压安装；即使断外网也能直接选择「驱动包直装」。`--self-test-codec` 同步新增 `vdd_bundled_ok` 检查，CI 打包后会实测验证内置包内含 `.inf` 与 `.cat`。
- **安装顺序与验收逻辑符合 Windows PnP 规范，不再误报失败**：改为先 `pnputil /add-driver <inf>`（仅入库、带 `/install` 交给后步）→ 用 `SetupAPI` 检查是否已存在同硬件 ID 的 Root 枚举设备（**存在则复用，不重复 `CreateRootDeviceNode` 造幽灵节点**）→ 不存在才创建设备节点 → `SetupDiCallClassInstaller` / `newdev.dll` 绑定驱动 + `pnputil /scan-devices` 触发 PnP 重枚举 → 轮询 `has_virtual_output()` 或 PnP 设备状态健康（`problem == 0`）持续稳定后判定成功；对「驱动健康但屏幕未激活」情况自动尝试把虚拟屏 attach 到桌面右侧。**不再把「未激活屏幕」误判为安装失败**；失败时读取设备管理器问题码（如 `28` 驱动未安装、`52` 签名验证未通过、`10/31` 设备启动失败）翻译成具体中文解决方案，并在界面提供日志路径展示与「**复制错误详情与日志路径**」按钮。
- **前端交互与视觉升级**：初始态新增「跳过 winget · 用官方驱动包直装（更快）」按钮；提权态区分普通「弹窗提权安装」与「弹窗提权 · 驱动包直装（跳过 winget）」；`uac_cancelled` 场景给出明确的场景化说明与琥珀色原因提示；安装进度区显示详细日志文件路径；次级按钮统一为黑金描边胶囊风格，移动端 390px 窄屏实测无横向溢出。命令行另支持手动诊断用法（若自动安装仍异常，可管理员终端运行 `pnputil /add-driver <解压目录>\MttVDD.inf /install`）。
- **质量验证**：新增 19 个虚拟屏安装专项测试（含 **5 种编码 INF 读取**、真实内置签名包解压解析 `Root\MttVDD`、PyInstaller `_MEIPASS` 内嵌路径查找、排除 audio/x86 资产跨版本挑选、非 API 网页解析不触 API 与回退逻辑、下载全挂回退内置包离线安装、已有节点不重复创建、PnP 错误码 52 提示、frozen/source 提权命令行构造、UAC 1223 取消与原子状态文件消费，以及**真子进程执行 `monitor-lan.py --vdisplay-install-worker` 验证参数被接受且状态/日志文件真实生成**）。全量测试提升至 **306 passed**（模拟 CI 最小依赖环境 **305 passed, 1 skipped**），并通过 Chromium 真机渲染截图验收全部安装状态。

### v4.15（2026-12-28）

**视频编码引擎升级：H.264 视频流（PyAV `libx264` → fMP4 → WebSocket → 浏览器 MSE）+ JPEG 兼容双引擎**：针对「视频又卡又糊」专项重构：

- **从逐帧 JPEG 升级为真视频编码**：旧版画面默认均衡档仅 3fps、流畅档 5fps，每秒只传 3~5 张约 142KB 的 1080p JPEG，既卡又占带宽。v4.15 内嵌 PyAV `libx264`（`veryfast` 预设 + `zerolatency` 零延迟调优 + 帧间预测）编码为 H.264 码流，后端自研纯 Python fMP4 封装器切成 `moof+mdat` 分片经 WebSocket 二进制帧下发，手机浏览器通过 `MediaSource` / `SourceBuffer` 原生解码播放，帧头带 SPS/PPS 关键参数集与单调递增序列号。
- **新增「视频编码」切换面板与自动兜底**：「画面 → 画质与清晰度」卡片新增「H.264 视频流 / JPEG 兼容模式」按钮、状态徽标（`H.264 生效中` / `兼容模式` / 自动回退提示）与实时编码信息文案。默认开启 `h264`；不支持 MSE H.264 的浏览器自动回退 JPEG，运行中若解码异常连续失败也自动切回 JPEG 不黑屏。配置项 `video_codec`（默认 `"h264"`）持久化记忆。
- **编码器稳定不抖动、时间轴按真实采集间隔精准推进**：编码上下文按 `(宽, 高, 帧率档)` 缓存复用，改「码率上限」走 `cc.bit_rate` 原地调整不重建编码器、不重发 `init`；即使参数微调导致 `init` 更新，也只在字节真正变化时才递增 `gen` 下发新 init。封装时间戳 `tfdt`/时长按相邻帧真实采集间隔 `dt_sec` 累加，软编帧率波动时播放时钟依然 1:1 走秒，绝不慢放卡死。`init` 段生成不重置时间轴与序列号。
- **前端同 mime 原地续播与零白屏切换**：分辨率档位调整触发新 init 时，若 codec mime 不变则复用当前 `SourceBuffer` 队列续接新 init 与关键帧（`currentTime` 不归零、不重建 `MediaSource`）。从 H.264 切回 JPEG 时先暂停 `<video>` 定格最后一帧，等 `<img>` 首张 JPEG `load` 后再隐藏 `<video>` 释放解码器，双向切换无白屏；1 秒播放守护检测 `paused && readyState >= 2` 自动续播。
- **有界保序发送队列与追帧机制**：后端 `ViewerOut` 为 H.264 增加有界保序队列 `vqueue`（正常帧按序一帧不丢，仅当积压 ≥5 帧判定真拥塞才清空并置 `needs_keyframe` 等待每秒一次的自然 GOP 关键帧，不频繁强插 IDR 防码率尖峰）；JPEG 独立帧仍走单槽覆盖。前端 `SourceBuffer` 写入积压超阈值时主动丢弃过期非关键段追赶实时。
- **H.264 专属码控策略与触控坐标适配**：`_active_codec == "h264"` 时弱网反馈只原地平滑调节码率上限，不触发 JPEG 画质 `stepper` 降清晰度档位（实测连续 10 秒 `level` 恒为 0）。直触/触控板坐标计算兼容 `<video>` 元素尺寸与比例，实测 H.264 画面下直触点按像素坐标分毫不差。`video_control` 的 `keyframe` 动作只置 `keyframe_req` 请求标志，不连带重发 `video_init`。
- **CLI 定向截图兼容与 PyInstaller / CI 内嵌自检**：`lan/cli_remote.py` 的 `--shot` 定向快照协议同时兼容 H.264 与 JPEG 客户端；新增 `--self-test-codec` 命令行自检入口（免服务启动编解 30 帧输出 JSON），PyInstaller 新增 `pyinst_hooks/hook-av.py` 与 `--collect-all av` 内嵌 FFmpeg DLL（`av.libs` 目录自举加载），GitHub Actions 打包后强制执行 exe 自检通过才发布 zip。

### v4.14（2026-12-28）

**触控交互逻辑重构与摄像头误触修复**：针对「触控关不掉 / 选触控板也像直触 / 切到摄像头还能触控电脑」三个反馈专项修复：

- **新增「关闭」触控档位，彻底关闭画面触控**：原界面只有「触控板 / 直触」两档互相切换，拇指栏「触控」按钮也只是切换模式而非关闭，导致用户以为关掉了其实仍在触控。现 `#mode-seg` 升级为**「触控板 / 直触 / 关闭」三档**；拇指栏「触控」改为**真开关**（亮金 = 触控开启，变灰显示「触控关」= 触控关闭），全屏工具条 `#fs-touch` 支持三态循环并直接显示「触控板 / 直触 / 已关闭」文字标签。关闭触控后任何单指/双指鼠标手势均不发送鼠标消息（保留双指捏合本地放大画面），并自动发送 `release: all` 释放残留按键。
- **修复触控板「一碰屏幕就按住左键」**：旧输入协议补丁在触控板模式的 `pointerdown` 里无条件发送 `btn:left action:down`，导致手指刚碰上画面电脑光标处就按下左键，随后一滑就变成「框选桌面 / 拖走图标 / 拖动窗口」；长按还会先触发左键再发右键。现触控板按下阶段**零鼠标消息**，单指滑动只发相对位移 `dx/dy`，轻点只发 `btn:left action:click`，长按/双指轻点只发 `btn:right action:click`。
- **直触手势同步提纯**：直触 `pointerdown` 仅移动光标到触点（不按左键），轻点抬起精准发触点 `click:left`（零延迟，快速连点即系统双击），拖动超过 10px 才进入 `down → move → up` 拖拽，长按直接发触点右键单击不触发左键。
- **摄像头画面禁止触控（前后端双重保险）**：切到摄像头源后，画面左上角提示「摄像头画面 · 仅观看（触控已暂停）」，前端 `canSendMouse()` 拦截全部画面鼠标手势；后端 `dispatch` 在 `state["source"] == "camera"` 时硬拦截一切 `mouse` 指令（仅放行 `release: all` 防卡键），即使旧版前端或手动发 WS 鼠标指令也不会动电脑光标；切回屏幕自动恢复触控。
- **清理合并脚本内联补丁**：将手势最终协议直接写回 `_ui/baseline/index.html` 源头并移除 `merge.py` 中 7 条旧字符串拼接规则，保证源码可读、后续修改不再被合并补丁覆盖。
- **质量验证**：新增 `tests/test_touch_modes.py`（后端摄像头源硬拦截 + `release` 放行、前端无残留按下协议断言），全量 **278 项 pytest 全通过**；真 `start_engine` + Hub + WebSocket + 真 Chromium 指针事件端到端覆盖触控板拖动/轻点/长按、直触点击/拖拽、关闭态 0 鼠标消息、拇指开关、摄像头模式前端 0 发送与后端 0 执行、独立 WS 强发被拦、切回屏幕恢复，浏览器零 JS 报错。

<p align="center">
  <img src="docs/ui-shots/touch-v414-off.png" width="360" alt="触控已关闭仅观看模式" />
  &nbsp;&nbsp;
  <img src="docs/ui-shots/touch-v414-cam.png" width="360" alt="摄像头画面仅观看自动暂停触控" />
</p>
<p align="center">
  <b>左：触控已关闭</b>（右上角「关闭」高亮 + 仅观看徽标，画面触控完全关闭）　｜　<b>右：摄像头画面</b>（自动暂停触控，切回屏幕即恢复）
</p>

> 说明：上图用于演示 v4.14 的触控关闭档与摄像头仅观看保护，画面框内的桌面 / 色块为测试环境合成画面（模拟摄像头与 DEMO 屏幕）。

### v4.13（2026-12-28）

**摄像头间歇性故障专项修复版**：彻底解决「第一次打开指示灯亮但没画面 / 再点变成『请切换至实体摄像头使用该应用』灰底提示图 / 时好时坏」以及伴随的堆损坏崩溃重启：

- **根因 1 · 跨线程无锁读写 `cv2.VideoCapture`（引发 `0xC0000374` 堆损坏崩溃与句柄竞争）**：原来切源时一个线程池在 `read()` 预热、另一个线程直接 `release()`、采集线程同时 `grab()`。现所有 `open/read/release` 统一加 `RLock` 并收敛到采集单线程队列串行执行，切回屏幕也投递到采集线程释放，事件循环零阻塞。
- **根因 2 · 失败后盲目自动跳号误连虚拟摄像头**：原逻辑默认编号 0 打不开就自动扫 `0~4` 号，一旦撞上电脑里虚拟摄像头输出的「请切换至实体摄像头使用该应用」固定提示图（非黑屏，会被误判为正常画面），就会一直推这张提示图。现默认严格锁定 `camera_index`（同一编号可换 DSHOW/MSMF 后端），绝不擅自换号；仅当手动选择「自动寻找」或配置 `camera_index=-1` 时才扫描其它编号，且自动跳过持续输出完全静止画面的疑似占位设备。
- **根因 3 · 预热仅 1 秒 + 5 秒失败冷却拦截手动点击 + 失败不回滚源**：USB 摄像头冷启动出流常需 1.5~2.5 秒，原 1 秒预热超时就放弃并进入 5 秒冷却，手动再点直接撞冷却拒绝，且 `state["source"]` 已切为 camera 导致屏幕也停推、画面定格。现预热放宽至约 3 秒、DSHOW 优先请求 `MJPG` 与 1280×720 预览分辨率（缓解 USB 带宽不足灯亮不出图）；手动切源/重连 `force=True` 立即绕过冷却；连续多轮读失败才释放句柄（容忍瞬时抖动）；**切摄像头失败自动回滚屏幕继续推流**。
- **前端状态可视与摄像头编号直选**：屏幕 / 摄像头按钮新增选中高亮并与后端实际源实时同步；摄像头模式（或打开失败）下展示状态条（运行编号、后端、状态灯、静止提示提醒）、**编号下拉框**（选择即切即存 `config.json`，重启记住）与**「重连」按钮**；新增 `camera_state` 双向协议与 `camera_query` 查询；导出诊断报告新增「摄像头运行状态」段落，方便一键反馈定位。
- **质量验证**：新增 `tests/test_camera_fix.py` 12 项测试（含 6 线程并发 `grab/release/_ensure` 同实例零竞争断言、虚拟设备不跳号、静态占位跳过、失败回滚与持久化），全量 **275 项 pytest 全通过**；并通过真 `start_engine` + Hub + WebSocket + 真浏览器点击端到端验收（切换摄像头约 138ms、失败回滚约 50ms 且回滚后持续满帧推屏幕、浏览器零 JS 报错）。

<p align="center">
  <img src="docs/ui-shots/cam-v413-running.png" width="360" alt="摄像头运行状态与编号选择" />
  &nbsp;&nbsp;
  <img src="docs/ui-shots/cam-v413-fallback.png" width="360" alt="打不开时自动回滚屏幕" />
</p>
<p align="center">
  <b>左：摄像头运行态</b>（按钮高亮、编号与重连直选）　｜　<b>右：打不开自动回滚</b>（屏幕持续推流，状态明确提示）
</p>

> 说明：上图用于演示 v4.13 新增的按钮高亮与摄像头控制条交互，画面框内的色块/桌面为测试环境合成画面。

### v4.12（2026-12 · 画质与架构大版本）

v4.12 是一次大规模体验与架构升级，包含画质四维重做、音频与录屏升级、键鼠输入协议 v2、P1 实用功能与稳定性修复：

- **画质四维独立体系**：分辨率 / 帧率 / 码率上限 / 色度（4:2:0 与纯软件 4:4:4）互不强绑；弱网自动阶梯只调「自动」项；按设备记忆 `quality_prefs.json` 重启恢复；全屏毛玻璃画质弹窗、画面角标 HUD、推流统计 9 宫格；兼容旧三档按钮与 `#qm-now` 以 fps 开头格式。
- **推流双环码控与性能**：内环 `BitrateLimiter` 按原始编码字节调质量 + 外环 `TokenBucketShaper` 令牌桶硬限码率；周期补偿消除双睡误差；静态帧哈希仅在发送成功后提交；demo 底图按目标尺寸缓存；1080p/60fps/4:4:4 实测跑满 60 fps。
- **音频与录屏**：WASAPI 电脑声音回环支持 ADPCM 4:1 三档音质与静音门控（重同步防杂音）；ffmpeg 混 AAC 音轨有声 MP4 录屏；电脑声音开关与音量控制完善。
- **网络与发现**：UDP 45678 + HMAC-SHA256 局域网安全发现（不含 token 明文、多网卡去重、连接地址一键复制）。
- **键鼠输入大升级**：输入协议 v2（按下/抬起分离、粘滞修饰键、整段中文 Unicode 注入、防卡推流线程池）；键盘三模式（草稿/直输/全键盘）、全屏可拖动悬浮键盘、镂空滚轮、自定义快捷键增删排序、Pointer Lock 相对鼠标、IME 输入框焦点探测。
- **窗口、文件与设备管理**：窗口列表与一键置前；文件任务队列（2MB 分块断点续传、文件夹上传、失败不重选重试、拖拽与粘贴上传、zip 打包下载、Range 206）；剪贴板双向自动同步防回环；设备台账（在线状态、备注同步）与 UDP 发现入口。
- **运维与服务化**：一键诊断报告（隐藏 token 明文）、`--doctor` 自检、远程运维 CLI（`--exec`/`--shot`/`--download`/`--devices`/`--diag`/`--json`）、`--install-service` 服务自启管理（Windows 计划任务 / Linux systemd）。
- **虚拟屏扩展**：多插槽虚拟显示器独立串流、驱动安装引导、断线宽限与自动回收、物理屏真黑、隐私黑屏与输入锁联动。
- **一致性、黑屏与稳定性修复**：修复帧头缺 `agent` 导致手机整帧丢弃黑屏（服务端补齐 `agent`/`source`，前端放宽兼容）；修复自适应降档回写 `config.json` 导致越切越糊；键盘 `pynput` 控制器复用并挪入线程池；文件 sha256 按 `(size, mtime)` 缓存；首页 gzip、`TCP_NODELAY`、指数退避重连；补齐 MIT `LICENSE` 与 CI 版本号一致性校验。
- **CI 加固**：修复版本校验脚本在 Windows runner `cp1252` 编码下打印中文抛 `UnicodeEncodeError` 的问题（强制 UTF-8 输出）。

<details>
<summary><b>📜 展开查看历史版本记录（v4.11 ~ v2.1）</b></summary>

**v4.11（2026-12）**
- 修复「画面不自动更新，点一下画质才出一帧」：默认不再对静止画面跳帧，按当前帧率持续推流；需省带宽可在 `config.json` 设 `"skip_still_frames": true`（另配 `frame_keepalive_seconds` 控制静止补帧间隔）。
- Windows 截屏默认叠画鼠标指针（`"show_cursor": true`）：mss 本身不抓光标，鼠标移动现在也会让画面更新并看得见指针。

**v4.10（2026-12）**
- 修复交付 zip 缺少 `static/index.html`：新增 `tools/make_dist_zip.py` 递归打包并校验；CI 增加发布 zip 完整性检查。
- 修复 exe-only 更新后旧页面覆盖问题。
- 补回画面直触（直触开关，点/拖/长按右键/双击右键）与涂鸦手写。
- 全屏新增浮动工具栏（直触、画质切换、远程键盘、存图）与全屏键盘输入面板。

**v4.9（2026-12）**
- 无公网 IP 场景增强：新增公网服务器最小依赖 `requirements-tunnel.txt` 与 `run_tunnel_server.sh` 一键脚本。
- 公网中转监听地址支持 `tunnel_bind` 配置；明确公网机只需放行 7001/TCP 和 8000/TCP。

**v4.8（2026-12）**
- 公网/内网统一：移除旧的 `server/` + `agent/` 远程版，只保留一套一体程序。
- 新增内置公网隧道（`--tunnel-server` / `--tunnel-client`），纯 TCP 转发支持 TLS，中转机不存储数据。

**v4.7（2026-12）**
- 文件上传改为分块断点续传（2MB/块，单文件最大 2GB）；新增上传文件夹保留子目录。
- 文件下载改为 HTTP 流式下载（支持 Range 断点续传）；触控板新增长按右键与双指滚动。

**v4.6（2026-12）**
- UI 新增浅色/深色主题切换、系统页分组折叠与一键收起/展开。
- 新增隐私屏一键联动（黑屏 + 屏蔽本机键鼠）；新增可选命令执行（默认关闭）。

**v4.5（2026-12）**
- 观看端每人独立发送队列；多显示器切换（`monitor_index`）；首页 gzip 压缩、WebSocket `TCP_NODELAY`、重连指数退避。
- 新增电脑剪贴板读取、连接二维码扫码直连；`/health` 输出实时 fps / 码率。

**v4.4（2026-12）**
- 改用 `soundcard` WASAPI loopback 修复系统声音推流；全屏逻辑重写、横屏锁定与画中画（PiP）支持。

**v4.2 ~ v4.0（2026-11/12）**
- 修复 PyInstaller 更新后环境变量污染导致的 `python312.dll` 加载失败；热更新增加守护进程兜底、失败回滚、清理 `_MEIPASS` 临时环境；新增上传进度与目录刷新、换壁纸与原壁纸恢复、单实例命名互斥。

**v3.x（2026-11）**
- 局域网一体版成型：服务器与采集合一、随机 token 自动登录、生成 `访问地址.txt`、无人观看零截屏节能。
- 守护进程与热更新（`phone-pc-monitor.old.exe` 备份、sha256 校验、30 秒端口检测自动回滚）。
- 自签 HTTPS 与「按住说话」语音对讲、喊话/放音与强制停止、TTS 朗读、涂鸦与气泡弹窗、文件上传、输入锁、全屏横屏与深色 UI 重做、系统托盘与窗口逻辑加固、摄像头多后端自动扫描与排障报告。

**v2.x（2026-10）**
- 事件驱动静默节能（无人观看停止截屏、状态上报降频，有人观看立即恢复）；音量键虚拟键码兼容、进程列表 `tasklist` 兜底。

</details>

---

<a id="faq"></a>
## ❓ 常见问题 FAQ

| 现象 / 疑问 | 排查与解答 |
|---|---|
| **手机打不开页面** | 1. 检查是否运行过 `开放防火墙.bat`（需管理员）；<br>2. 手机和电脑是否真的在同一热点/局域网；<br>3. 看 `访问地址.txt` 里的 IP 是不是电脑当前网段（电脑刚切换 Wi-Fi 时旧 IP 会失效）；<br>4. 电脑安全软件是否拦截了监听端口。 |
| **连上了 Wi-Fi 但访问不到电脑** | 路由器开启了「**AP 隔离 / 访客网络隔离 / 客户端隔离**」会禁止同 Wi-Fi 设备互访。改用「电脑开热点」或「手机开热点」直连，或在路由器后台关闭 AP 隔离。 |
| **局域网搜索搜不到另一台电脑** | UDP 45678 依赖局域网广播，部分公司/校园网交换机会过滤广播包；确保两台电脑**token 相同**、防火墙放行 UDP 45678，或直接手动输入对方 IP 地址连接。 |
| **一直「断开重连」或反复弹 token 框** | 检查电脑端程序是否还在运行；重新打开 `访问地址.txt` 里带完整 `?token=...` 的地址（不要只复制裸 IP）；若改过 `config.json` 的 token 需重启程序。 |
| **只有画面，鼠标键盘没反应** | 1. 源码运行确认 `pynput` 已安装；<br>2. 被控端如果正在显示**任务管理器、UAC 弹窗或全屏游戏**，普通权限的程序无法注入按键——请右键「以管理员身份运行」本程序。 |
| **4:4:4 文字清晰需要独立显卡吗？** | **不需要！** 4:4:4 走的是 Pillow CPU 软件 JPEG 编码（`subsampling=0`），没有显卡也能用。代价是单帧体积更大，建议局域网或 20M 以上码率上限使用；弱网下它会自动调节设为「自动」的维度，也可手动切回 4:2:0。 |
| **录屏没有声音 / 音画不同步** | 有声录屏混音依赖本机安装 **`ffmpeg`**（加入 PATH 或放在程序可找到的位置）且声卡支持 WASAPI 回环。不满足时程序会自动降级为无声 MP4 并在界面注明原因。声卡驱动较旧的机器可在「声音」页先确认系统声音推流能正常听到。 |
| **「按住说话」没反应 / 浏览器不弹麦克风权限** | 手机浏览器要求**安全上下文（HTTPS 或 localhost）**才允许调用麦克风。编辑 `config.json` 把 `"https": false` 改为 `"https": true`（或启动加 `--https`）重启程序；手机重新打开 `https://...` 地址，首次提示「不安全」时点「高级 → 继续前往」（自签证书正常现象），并允许麦克风权限。 |
| **画面黑屏 / 没有推流** | 先加 `--demo` 启动排除链路问题；确认依赖 `mss` 正常；Windows **锁屏界面或部分独占全屏游戏**截屏会是黑屏（可改用虚拟屏）；若单台手机连接卡死，服务端看门狗与前端 8 秒无帧重同步会自动恢复。 |
| **摄像头打不开 / 画面出现「请切换至实体摄像头使用该应用」** | 这句提示**不是本软件绘制的**，而是电脑里某个虚拟摄像头设备输出的占位画面。v4.13 起程序默认锁定编号、不再擅自跳号：① 在画面页「摄像头」下方「**编号**」下拉框依次切换（通常是 0 或 2）直到出现真实镜头画面，选中会自动保存到 `config.json`；② 若灯亮无画面或提示打不开，直接点「**重连**」立即重新打开（不受冷却限制），打不开时会自动保持电脑屏幕画面；③ 若所有编号都不行，检查 Windows 设置 → 隐私和安全性 → 相机 → 打开「相机访问」与「**允许桌面应用访问相机**」，并关掉占用摄像头的微信/QQ/会议软件；④ 双击 `检测摄像头.bat` 可生成 `摄像头检测.txt`，「系统」页导出的诊断报告也会附带当前摄像头编号与运行状态。 |
| **「书写痕迹」怎么用？导出的文件能直接发给别人吗？** | 打开底部「系统」标签 → 找到「书写痕迹」卡片 → 点「开始记录书写」，然后在电脑上正常写字、板书或批注（任何软件里的书写都能记，因为它只记屏幕画面变化）；写完点「停止并保存」。列表里点「▶ 回放」即可拖动进度看字一笔一笔写出来，点「存图」保存当前帧，点「导出」得到一个独立的 `.html` 文件——**微信或邮件发给别人，对方双击用浏览器打开就能离线回放**，不需要装本软件也不需要联网。 |
| **触控怎么关闭？为什么选了触控板还是像直触？切到摄像头时碰画面会动鼠标？** | v4.14 已重构触控：① 想彻底不控鼠标，点画面右上角「**关闭**」档，或点底部拇指栏「**触控**」按钮（按钮变灰并显示「触控关」即关闭成功），关闭后摸画面不再发出鼠标点击/滑动；② 触控板模式现在手指按下**不会提前按左键**，只有滑动移光标、轻点单击、长按右键；③ 摄像头画面属于纯观看，前端和后端都会拦截鼠标手势，切回「屏幕」后自动恢复。 |
| **任务管理器里有两个 exe / 想彻底关闭** | 正常：守护进程 + 主程序（双进程是崩溃自愈与热更新回滚机制的一部分）。要停止服务，请把两个 `phone-pc-monitor.exe` 都结束，或在任务管理器右键结束进程树。 |
| **后台运行出问题去哪看日志** | 无窗口静默模式下所有运行日志写在程序同目录的 **`monitor-lan.log`**；热更新日志在 `updates/apply-update.log`。也可以运行 `phone-pc-monitor.exe --doctor` 或手机端「生成诊断报告」一键导出环境自检（报告自动隐藏 token 明文）。 |
| **端口被占用** | 修改 `config.json` 的 `port` 或启动加 `--port 8080`，并重新以管理员运行 `开放防火墙.bat` 放行新端口。 |
| **exe 升级或自启后启动报错、找不到 DLL** | 不要手动从旧进程环境变量里拉起 exe；直接双击新目录里的 `phone-pc-monitor.exe`。程序的热更新脚本与守护进程已内置清理 PyInstaller `_MEIPASS` 临时环境变量的逻辑。 |
| **虚拟屏驱动安装：UAC 点了「是」却提示安装未完成 / 装不上？** | 这是 v4.15 及更早版本在**打包成 exe 后**的程序缺陷（旧版 UAC 提权后会拿 `phone-pc-monitor.exe` 去运行一个不存在的临时 `.py` 脚本，Windows 直接以非法参数退出；同时官方新版 `MttVDD.inf` 是 UTF-16 编码，旧代码按 UTF-8 读取会乱码解析不到硬件 ID，且下载接口走匿名 GitHub API 容易被 403 限流），**你点「是」完全没点错**。请通过「更新」页上传 v4.16 的 `phone-pc-monitor-win.zip` 热更新后重试：① 推荐在「系统 → 虚拟屏」点「**跳过 winget · 用官方驱动包直装**」（exe 内置官方原版签名驱动包仅 0.18MB，即使 GitHub 完全连不上也能离线安装）；② 弹 UAC 蓝色窗口时到**电脑前**点击「是」（手机上点不到安全桌面）；③ 若驱动装完提示代码 52（签名/内存完整性拦截），按提示关闭 Windows 安全中心「内存完整性」后重试，或点「复制错误详情与日志路径」反馈（日志位于 `C:\ProgramData\PhonePCMonitor\drivers\install.log`）。 |
| **H.264 视频流和 JPEG 兼容模式怎么选？为什么安装包变大了？** | 日常远控优先保持默认「**H.264 视频流**」：帧间压缩只传画面变化部分，同画面流量比逐帧 JPEG 省约 92%，帧率更高更流畅，画质上限也更高。若遇到极个别老浏览器无法播放 H.264，程序会自动回退 JPEG，也可手动点「JPEG 兼容模式」。安装包因内嵌 PyAV / FFmpeg 编码动态库（无需电脑另装 FFmpeg）体积有所增大，解压后仍是一个独立 exe，热更新上传 zip 即可原位升级。 |

---

## 🔒 安全提醒与使用边界

1. **公网暴露务必加 HTTPS**：公网 IP 直连或隧道对外端口建议在 `config.json` 开启 `"https": true`（或置于 Nginx/Caddy TLS 反代后），否则画面、输入与 token 会以明文经过公网链路。公网中转控制端口建议配 `--tunnel-cert/--tunnel-key` 开启 TLS。
2. **token 就是你的密码**：`config.json`、`访问地址.txt` 里带有明文 token。**不要把带 token 的完整链接截图发到公开群或公网仓库**，泄露后对方可直接控制你的电脑；如怀疑泄露，立即修改 `config.json` 的 `token` 并重启。
3. **无线热点密码**：开启手机/电脑热点时请使用 WPA2 及以上强密码，避免陌生人接入同一局域网。
4. **命令执行默认关闭**：`allow_commands` 默认 `false`，远程执行系统命令需显式开启，请仅在可信网络开启。
5. **合法合规使用**：本工具仅用于远程管理**你本人的设备**或**已获得设备所有者明确授权**的电脑，请勿用于未经授权的监控或访问，使用后果由使用者自行承担。

> **客观技术边界（坦诚说明）**：本项目 v4.15 起默认采用 **H.264 视频流（PyAV `libx264` CPU 软编 + 浏览器 MSE 解码）**，保留逐帧 JPEG 兼容回退（尚未内置 HEVC/显卡硬件编码与 UDP/FEC 传输通道），公网远距离跨运营商访问仍依赖中转服务器带宽与网络质量；音频压缩采用 IMA ADPCM 4:1（尚未切换 Opus/RED）。在**局域网、热点直连或带宽充足的中转线路**下体验最佳；对极致低延迟电竞级广域网串流有硬需求的场景，可持续关注后续版本的编码与传输演进。

---

## 📄 License 与致谢

- 开源协议：**[MIT License](LICENSE)** —— 可自由使用、修改、分发与二次开发。
- 对标参考与原创声明：功能设计参考了同类优秀远控项目的参数维度与交互思路，**全部代码由本仓库独立原创编写（MIT）**，不包含第三方 AGPL 代码。
- 本项目在开发过程中使用了 AI 编程助手辅助编写，由作者主导架构设计与调试。
- 感谢每一位试用、提 Issue 和点 Star 的朋友！如果它帮你解决了问题，欢迎点亮右上角 **⭐ Star** 支持一下。

<div align="center">
  <sub>Phone PC Monitor · 手机里的随身电脑控制台 · Made with ❤️ and Python</sub>
</div>
