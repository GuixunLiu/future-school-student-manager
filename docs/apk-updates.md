# 签到平板在线更新

首次需要用现有正式签名手动覆盖安装带更新功能的 APK。平板联网后会在 App 启动时和运行期间定期检查版本。「设备设置 → 应用更新 → 检查更新」可以主动检查，管理员确认下载后由 Android 显示安装界面。启用签到专用锁定模式的平板需要先解锁再安装。

## 发布目录

| 构建 | HTTPS 清单 |
| --- | --- |
| 标准版 | `https://futuredu.work/apk/standard/update.json` |
| Android 7 兼容版 | `https://futuredu.work/apk/standard/update.json` |
| ClassBoard 兼容版 | `https://futuredu.work/apk/classboard/update.json` |

APK 与各自清单放在同一目录。使用唯一、不可变的 APK 文件名。上传 APK 并验证可以下载，再发布对应清单。清单和 APK 均需直接返回 HTTP 200。各版本继续使用生产设备上已安装应用的包名和签名，且新版本的 `versionCode` 必须递增。

生成清单前用 Android SDK 的 `apksigner verify --print-certs` 验证安装包签名与当前正式版一致。用同一 SDK 的 `aapt` 读取版本并生成更新清单。

```powershell
python scripts/apk-update-manifest.py future-school-94.apk --aapt <aapt.exe路径> --notes "新版签到界面" --output update.json
```

先在一台测试平板完成覆盖安装，验证联网检查、取消和权限提示。更新后验证签到专用模式、设备绑定、离线签到及原有待上传队列，再开放给其他设备。需要撤回时暂停发布清单。已经安装新版本的平板需要使用更高版本号发布修复版。

## 构建 Android 7 兼容版

使用 JDK 17、Gradle 8.10.2、Android SDK 35、Build Tools 35.0.0，以及 Python 3 和 esbuild。设置 `JAVA_HOME` 和 `ANDROID_HOME`，并将 Gradle 加入 `PATH`。在项目根目录运行以下命令。`FUTURE_SCHOOL_RUNTIME_PIN` 取部署配置中用于平板激活的服务公钥 SHA-256 摘要。

```powershell
python app/compat/classboard/prepare.py (Get-Command esbuild).Source
gradle :app:assembleRelease -Pandroid7Compat '-PcanonicalRuntimeEndpoint=https://futuredu.work' "-PcanonicalRuntimePin=$env:FUTURE_SCHOOL_RUNTIME_PIN"
```

构建使用 Android API 24（Android 7.0）作为最低版本，包含两种 ARM 架构和旧版 WebView 资源。安装包生成在 `app/build/outputs/apk/release/`，正式发布前用现有应用签名签署。
