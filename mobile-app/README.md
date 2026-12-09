# Phone PC Monitor — Android App（Capacitor 套壳）

把 `lan/` 的手机端控制台包成 Android App。电脑端不用改，服务端协议、WebSocket、token 登录、推流、录制、声音、同步、快捷指令全部原样复用。

## 做法：为什么是“设置页 + 跳转”，而不是把页面打包进 App

控制台页面是由电脑端程序实时提供的（画面、设备列表、文件都走这台电脑），打包进 App 的静态页面连不上电脑。
所以 App 里只放一个很小的设置页（`www/index.html`）：

1. 第一次打开，填电脑端地址（电脑程序窗口里印的地址，形如 `http://192.168.137.1:8000`），可顺带填访问令牌；
2. 点“进入控制台”，App 内直接打开电脑端的控制台页面，带上令牌自动登录；
3. 地址保存在这台手机上，下次打开自动进上次的地址，不用重填。

`capacitor.config.json` 里已经放行了局域网明文 HTTP（`cleartext: true`，`allowNavigation` 覆盖了 `192.168.*` / `10.*` / `172.16-31.*`），并在 `AndroidManifest.xml` 里开了 `usesCleartextTraffic`。

## 在 Windows 上生成 APK（本机 Linux 没有 Android SDK，打不出 APK）

前提：Windows 电脑 + Node.js 18+ + JDK 21 + Android Studio（自带 Android SDK，API 35）。

```bat
cd mobile-app
npm install
npx cap sync android
npx cap open android
```

在 Android Studio 里打开 `mobile-app/android`，等 Gradle 同步完成，点
`Build > Build App Bundle(s) / APK(s) > Build APK(s)`，生成的 APK 在
`mobile-app\android\app\build\outputs\apk\debug\app-debug.apk`。

装到手机上后：先启动电脑端 lan 程序，手机连上同一热点 / 局域网，再打开 App 填地址。

> 注意：本机 Linux 环境没有 Android SDK，也没有装 Node 依赖，所以这里**没有跑过 `npm install` / `npx cap sync`，也没有打出 APK**，只做了文件层面的骨架。`package.json` / `capacitor.config.json` / `AndroidManifest.xml` / `MainActivity.java` 都是按 Capacitor 7 的常规结构写的，在 Windows 上按上面步骤走一遍才能验证。

## 目录

| 文件 | 说明 |
|---|---|
| `package.json` | Capacitor 7 依赖与 `sync` / `open` 脚本 |
| `capacitor.config.json` | 包名 `com.keixiz.phonemonitor`，放行局域网明文 HTTP 与内网导航 |
| `www/index.html` | 首次打开的设置页：填电脑端地址 + 令牌，自动跳转 |
| `android/app/src/main/AndroidManifest.xml` | 联网、录音（按住说话用）、明文流量 |
| `android/app/src/main/java/com/keixiz/phonemonitor/MainActivity.java` | Capacitor 入口 |
| `android/app/src/main/res/xml/network_security_config.xml` | 放行明文流量 |
| `android/build.gradle` / `android/app/build.gradle` / `android/settings.gradle` | Gradle 工程骨架 |

## 已知限制

- App 本质是套壳，控制台仍由电脑端提供；电脑端没启动、手机没连同一热点时打不开，是正常的。
- 首次打开要手动填一次电脑端地址（热点地址会变，变了要重新填；也可以在 `capacitor.config.json` 里把常用地址写进 `server.url` 再打包，但那样换了热点又要重打包）。
- 没有做推送、后台保活、原生文件同步，这些是浏览器方案做不到、要原生重写手机端才能做的事。
- 图标还是默认的 Capacitor 图标，换图标把自己的 png 放到 `android/app/src/main/res/mipmap-*` 再改 `AndroidManifest.xml` 里的引用即可。
