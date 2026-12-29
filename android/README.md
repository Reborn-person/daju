# 大橘进销存 安卓 App（原生 APK）

Kotlin + Jetpack Compose 原生安卓应用，通过 HTTPS 调用同一台服务器上的 `/api/m/*` 接口，与电脑网页端共用账本。

## 角色与界面
- **顾客**：库存列表（只有名称、规格、条码、库存数量，不显示售价）；「扫码」可扫商品条码/商品二维码查看该商品售价。
- **经理**：库存列表显示标准售价；「开单」新建/编辑销售出库、采购入库并「保存并提交审核」；「单据」查看待审核/已过账/已作废。
- **管理员**：经理全部功能 + 「审核」里审核通过（过账）；打印仍在电脑端「审核」页进行。
- **普通成员**：电脑端全部功能 + 与经理相同的 App 功能（不能审核）。

## 服务器地址
登录页可填写服务器地址（如 `https://你的域名`），默认值来自 `gradle.properties` 的 `DAJU_SERVER_URL`。
**正式版只允许 HTTPS**（release 构建 `usesCleartextTraffic=false`）；debug 构建为方便本地联调允许 http。

## 构建 APK

环境要求：JDK 17+、Android SDK（platform 35、build-tools 35.0.0）。

```bash
cd android
# 指定 SDK：在 android/local.properties 写 sdk.dir=...（Windows 用 sdk.dir=C\:\\Users\\你\\Android\\Sdk）
# 或设置环境变量 ANDROID_HOME

./gradlew assembleDebug      # 调试包：app/build/outputs/apk/debug/app-debug.apk
./gradlew assembleRelease    # 正式包：app/build/outputs/apk/release/app-release.apk
```

### 生成正式签名（release）
先创建一个签名 keystore（只做一次，妥善保管，后续升级必须用同一 keystore）：

```bash
keytool -genkeypair -v -keystore android/keystore/daju-release.jks -alias daju \
  -keyalg RSA -keysize 2048 -validity 10000 -storepass 你的密码 -keypass 你的密码 \
  -dname "CN=Daju, OU=Store, O=Daju, L=Jieyang, ST=Guangdong, C=CN"
```

把密码写到 `android/keystore/keystore.properties`（已在 `.gitignore` 中，不要提交到公开仓库）：
```
storePassword=你的密码
keyAlias=daju
keyPassword=你的密码
```
（也支持在 `android/gradle.properties` 或环境变量 `DAJU_KEYSTORE_PASSWORD` / `DAJU_KEY_ALIAS` / `DAJU_KEY_PASSWORD` 中提供。）
再执行 `./gradlew assembleRelease`。未配置 keystore 时只打 debug 包即可真机安装测试。
当前仓库构建时已生成 `android/keystore/daju-release.jks`（别名 daju），请妥善备份该文件和密码，后续升级 APK 必须使用同一个签名。

### 安装到手机
- 把 APK 拷到安卓手机（微信/文件传输/U 盘），点击安装，允许「安装未知来源应用」；
- 或上传到服务器 `web/download/daju.apk`，手机浏览器打开 `https://你的域名/download/daju.apk` 下载安装（部署指南见 `deploy/README.md`）。

## 扫码说明
App 使用 CameraX + ZXing 离线识别（不依赖 Google Play 服务），支持二维码和一维条码：
- 扫商品包装上的条码（EAN-13 / Code128 等）→ 按条码匹配商品并显示售价；
- 扫电脑端「商品详情 › 二维码标签」打印的二维码（内容为商品 SKU）→ 按 SKU 匹配商品并显示售价；
- 没有相机权限或不支持时，可在扫码页手动输入条码/编码查询。
