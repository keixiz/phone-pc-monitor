# 手机网页 UI 重构说明（v4.12）

对标：`Peteroooooooo/remote-control`（AGPL-3.0，只读参考 `/tmp/remote-control-study`）
自家：`phone-pc-monitor`（MIT），改动文件 `lan/static/index.html`（基线 2857 行 → 4604 行，单文件内联 CSS/JS 未拆）
参考依据：`spec/mobile/tokens.json`、`spec/mobile/UNIFY_PLAN.md`、`spec/mobile/strings.json`、`docs/images/{android-hub,android-kbm,lobby-devices-dark}.png`、`apps/rc-android/.../ui/*.kt`
截图：`docs/ui-shots/before-*.png` / `after-*.png`（430×932 @2x，画面/控制/声音/系统/更新/全屏/⋯ 菜单）

> 说明：**只借思路与设计语言，未复制任何 AGPL 代码**；结构、类名、消息协议全部沿用自家实现。

## 0. 总体设计语言

对照 `tokens.json` 与三张参考图，把原来的「黑金 + 金描边 + 大圆角渐变块」统一成：

| 维度 | 改造前 | 改造后 |
|---|---|---|
| 背景/卡片 | 近似纯黑 + 金色描边 | `#05060A` 底 + `#15161B` 卡片 + 1px `rgba(255,255,255,.07)` 描边 |
| 强调色 | 金色（唯一色） | 主色靛蓝 + 成功绿/警告琥珀/危险红 三色语义 |
| 控件形态 | `button.base` 实心块、`.section` 分段 | `.card` 卡片 / `.pill` 胶囊 chip / 新 `.seg` 分段器 / `.row-item` 两行式条目 |
| 状态信息 | 顶部地址条 + 独立指标行 | **就地内联**：一段式状态胶囊 `● 已连接 · 1ms · 直连` |
| 层次 | 卡片上都一样重 | 卡片/次级卡片/浮层（工具条、chip 行）三级 |

圆角：卡片 16、浮层/大卡 24、小控件 12、胶囊 999。深浅两套 token 由 `body.light` 覆盖。

## 1. 顶栏与状态胶囊（参考 `android-hub.png` 顶部「‹ 设备 · 直连 · 6ms」）

- 新结构：`#brand`（logo + 版本 `v4.12`）+ 一段式状态胶囊 `#conn`（`#dot` `#status` `#rtt` 新增 `#link-mode`）+ 原 6 个图标按钮 + `#more-wrap/#more-menu`。
- `#stats` 7 个指标改为第二行小字（CPU/内存/…），≤560px 只留 CPU/内存（原有折叠规则保留）。
- ≤480px 只留 logo + 版本 + 状态胶囊 + 全屏 + ⋯，避免半截省略号。
- `#rtt` 语义色保留：>180ms 琥珀、>300ms 红，可点击重连。
- 风险：`#link-mode`（直连/中转）按 `location.hostname` 私有网段粗判，公网部署文案可能与实际不符。

## 2. 画面页（参考 `android-hub.png`：屏 chip + 大预览卡 + 右下进入全屏）

- 设备 chip 行：`#devices` 换成 `#disp-chips`（横滚、省略号、选中态改描边淡底）+ 右侧 `+`（`#disp-add` 代理 `#monitor-refresh`），option 由 JS 从 `#monitor-select` 用 MutationObserver 同步，无真实显示器时补一个「默认」chip。
- 预览卡：`#stage` 内含 `#screen/#mode-seg/#zoom-badge/#touch-toggle/#fps/#placeholder`（层级未拆，手势引擎零改动）+ 右下悬浮 `#btn-stage-fs`（代理 `#btn-full`）+ 左下 `#stage-meta`（`1280×720 · 3 fps`，纯展示）。
- 卡片定 `flex:1`、`min-height:200px`、`max-height:62vh`，`#screen` 宽适配；全屏时 `#screen` 恢复整屏手势面（`object-fit:contain`），保证下半屏可点。
- 快捷行：`屏幕/摄像头/存图/字幕` 胶囊化并改用图标 + 文字；画质 `.seg`（`#qm-now` 文案保留「当前 3 fps · 70% · 长边 1600」）；`#thumbbar` 5 个拇指按钮下移贴底。
- 设备名过长仍 ellipsis（原有规则保留）。

## 3. 全屏工具条与虚拟键鼠（参考 `android-kbm.png`）

- `#fs-dock` 从底部整条改为**顶部居中悬浮胶囊**：返回 / 鼠标 / 键盘 / 手柄（新 `#fs-kbm`）/ ⋯（`#fs-more` → `#fs-more-pop` 内放 `#fs-quality`、`#fs-snap`）。3s 无操作淡出 + 三指轻点唤回、`#fs-exit` 图标不被 `textContent` 冲掉（已用包装函数恢复 SVG）。
- `#kbm-layer`：WASD 菱形簇（点按发 w/a/s/d，后端无 keydown/keyup 只能点按）+ Space/Enter/Esc/Tab 一行 + 粘滞 Ctrl/Alt/Shift/Win + 左/右圆钮 + 上下滚，浮层内 `preventDefault + stopPropagation`，不抢手势。
- `#touch-fx`：长按 380ms 收缩环、双击 400ms/44px 涟漪（纯视觉，`pointer-events:none`）。
- 全屏 LIVE 胶囊下移到工具条之下，避免压住。

## 4. 控制 / 声音 / 系统 / 更新页（参考 `lobby-devices-dark.png` 分组小标题 + 两行式条目）

- 统一 `.card`（`card-hd` 标题 + `card-sub` 说明）；`.row-item` 两行式：`.ri-name` / `.ri-meta`（`● 在线 · 9ms · 直连` 式状态）+ 右侧 `.ri-act`。
- 控制页：触控板/直触说明卡、远程键盘、快捷键/PPT/涂鸦胶囊行、画面卡住条目。
- 声音页：推流开关、音量三连 pill、亮度滑杆、放音/说话、朗读、弹窗、提醒。
- 系统页：`#sys-subnav` 吸顶锚点 + `#sys-collapse` + 16 个 `#sec-*` 分组；电源常规卡与**危险卡**（`.card.danger` 红描边 + 淡红底 + 「危险操作 · 不可撤销」，覆盖关机/重启/黑屏/隐私屏/结束进程，不靠颜色单独表意）。
- 更新页：版本对比卡、上传更新包卡（原生 file input 用 `::file-selector-button` 胶囊化）、页面缓存卡。
- 空态：8 个容器（进程/文件/凭证/音频/录制/同步/快捷应用/输出）JS 注入 `.state-empty`，有内容自动移除。

## 5. 兼容与不可回退资产

- 基线 47 + 20 + 32 + 82 + 15 个 id **全部保留、零丢失零重复**（合并脚本自动校验）。
- 别名：`.base`≡`.btn`、`.section`≡`.card`，旧类名/旧 id/断点/状态类（`fs`/`landscape`/`compact`/`capacitor`）全保留。
- 后端只读，消息名零新增；单文件、离线可用、无 CDN、无构建工具。
- 上一轮已验证能力零回退：`#mode-seg` 记忆、pointer 统一手势引擎（触控板/直触全参数）、`#zoom-badge`、全屏 3s 淡出 + 三指唤回、`#rtt` 阈值色、`#qm-now`、`haptic()`、`#more-menu` 窄屏收纳。

## 6. 验证方式

```bash
# 后端
python3 -m pytest tests -q          # 12 passed
# 手势/全屏/涂鸦（headless chromium + CDP，Input.dispatchTouchEvent 抓 WS 帧）
node test.mjs                        # 8 项手势全绿
node test2.mjs                       # 全屏 dock 3s 淡出、三指唤回、涂鸦、拇指栏
```
本轮实测：pytest 12 passed；手势 8 项全绿；全屏 `dock idle` 3.5s 后 true、三指后 false；涂鸦 **draw 5 条**（取点用 `#screen` 自身 rect，不能用 `#stage` 中心——stage 比 img 大，中心点会落到 letterbox 区被 `screenPoint()` 判空）。

## 7. 已知取舍与遗留

1. 画面卡定为 **34vh（min 250 / max 36vh）+ 图居中 contain**：卡高 317、图 223，上下余量 35/45px 分别承载 LIVE 徽标与「1280×720 · 3 fps + 进入全屏」，即「播放器」版式；`img` 元素尺寸仍等于图像本身，直触绝坐标换算不失真。
2. `#link-mode` 直连/中转为本地粗判。
3. 尚未上真机验证安全区与真实触感，只在 430×932 headless 下逐页截图核对。
4. 改动在**工作树**，未提交 git（等确认）。

## 8. 第二轮修订（按验收意见）

| 项 | 问题 | 处理 |
|---|---|---|
| P0 | 全屏画面塌在上半屏，下 60% 纯黑 | 根因是 `#view-screen #stage{max-height:62vh}` / `#view-screen #screen{height:auto}` 的 id 选择器（2,0,0）压过了 `body.fs #stage`（1,1,1）。改为 `body.fs #view-screen #stage{position:fixed;inset:0;height:100dvh;max-height:none}` + `#screen{width/height:100%;object-fit:contain}`，横屏/紧凑同样处理。CDP 实测：全屏 `#screen` 高 932（=100dvh），`elementFromPoint(215, 932*0.15/0.8)` 均命中 `screen` |
| P1 | 预览卡上下各一条 55–60px 黑带 | 采用方案 (b) 并收窄：卡 34vh、图 contain 居中，上下余量分给 LIVE 徽标与分辨率信息条（功能化，不再是死黑）；图像占比 70% |
| P1 | 状态胶囊右端溢出 | `#conn{padding-inline:10px;max-width:min(56vw,230px);overflow:hidden}` + 三档降级：>560 全显示；≤560 藏「直连/中转」；≤390 只留「● 1ms」。连接方式改挂 `#conn.title` |
| P1 | 横向滚动行硬切半个字 | 新增 `.scroll-fade`（`padding-right:16px` + 右端 24px `mask-image` 渐隐），`#disp-chips / #devices / #thumbbar / #sys-subnav` 生效；`scroll` 到末端加 `.at-end` 取消遮罩 |
| P2 | 二维码在 demo 不显示 | 不是 UI bug：`/qr.png` 返回 500，因为运行环境没装 `qrcode`（`ModuleNotFoundError: No module named 'qrcode'`）。UI 侧已把 `naturalWidth===0` 的图加 `.broken` 隐藏。装机时 `pip install "qrcode[pil]"` 即可 |
| 追加 | 两个 chip 都是金描边 | 非选中 chip 统一中性描边（`rgba(255,255,255,.13)`）；只有当前显示器 chip 用金色左竖条 `inset 2px 0 0` + 金色淡底 + 金色文字 |

## 9. 输入协议接入（`docs/输入协议.md`）

后端新协议已在 UI 侧接通，旧的 `click:'left'|'right'|'double'` 仍兼容：

1. **直触改真拖拽**：`pointerdown` → `{type:'mouse',x,y,btn:'left',action:'down'}`；`pointermove` → 只发 `{type:'mouse',x,y}`（不带 click/action）；`pointerup` → `action:'up'`。轻点 = down + up（不再有 200ms 双击延迟，双击由系统按两次真实 down/up 判定，仍落在 400ms/44px 内）。
2. **触控板同理**：按下发 `action:'down'`，移动只发育 `dx/dy`（`click:'none'` 已去掉），抬起发 `action:'up'`。
3. **长按右键**：先 `left up` 收尾，再 `right down`，抬手 `right up`。
4. **整段发送**：键盘卡新增 textarea + 「整段发送」，走 `{type:'key',text:...}`（截断 8000 字），不再逐字 `char`。
5. **功能键面板**：F1–F12 + Home/End/PgUp/PgDn/Del 共 17 键，走 `{type:'key',key:...}`。
6. **兜底释放**：`visibilitychange(hidden)`、`pagehide`、退出全屏（监听 `body.fs` 变化）各发一次 `{type:'input_release'}`。

验收（headless Chromium + CDP `Input.dispatchTouchEvent`，抓 WS 出帧）：

```
触控板拖拽 → ["down","move(dx,dy)"×5,"up"]        下按 1 / 抬起 1 / 中间 click false
直触拖拽   → ["left:down","pos"×5,"left:up"]      下按 1 / 抬起 1 / 中间 click false
触控板轻点 → ["down","up"]      直触轻点 → ["left:down","left:up"]
直触长按   → ["left:down","left:up","right:down","right:up"]
捏合 → scale(3.75)   涂鸦 → draw 5 条   全屏 3.5s idle true → 三指后 false   退全屏 input_release 1
pytest → 29 passed
```
