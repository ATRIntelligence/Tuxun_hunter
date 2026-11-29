# BUILD-NOTES —— tuxun-monitor-extension（Burp Suite Montoya API 轻量扩展）

## 一、产物与目录

```
burp-extension\
├─ build.ps1                      一键编译打包脚本（含 montoya-api 自动下载）
├─ BUILD-NOTES.md                 本文档
├─ src\com\tuxun\monitor\         Java 源码（5 个类）
│  ├─ TuxunMonitorExtension.java  入口类：BurpExtension + HttpHandler（被动监听/配对/抽取）
│  ├─ EventSender.java            有界队列(512) + 单发送线程 + 丢弃计数 + 失败重试一次
│  ├─ Config.java                 tuxun-monitor.json 加载/默认生成（SecureRandom 48 hex token）
│  ├─ Sanitizer.java              脱敏（query/form/JSON body，递归 + 正则退化）
│  └─ MiniJson.java               零依赖极简 JSON 解析/序列化
├─ lib\montoya-api-2026.7.jar     编译期依赖（不打进最终 jar）
└─ dist\tuxun-monitor-extension.jar   最终可安装产物
```

## 二、构建步骤（本机已实际执行通过）

```powershell
cd tuxun-geo-monitor\burp-extension
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

脚本流程：
1. 定位 JDK（默认 `C:\Program Files\Java\jdk-25`，可用 `$env:JAVA_HOME` 覆盖）；
2. 若 `lib\montoya-api-2026.7.jar` 不存在，依次从 Maven Central、阿里云镜像、华为云镜像下载；
3. `javac --release 21 -encoding UTF-8 -cp lib\montoya-api-2026.7.jar -d build\classes src\...`
   （`--release 21` 与 PortSwigger 官方模板一致，兼容 Burp 内置 JRE）；
4. 生成 MANIFEST.MF 后 `jar --create --file dist\tuxun-monitor-extension.jar --manifest ... -C build\classes .`；
5. 打印 javac / jar 退出码，任一非 0 则报错终止。

实测结果（2026-11-27，JDK 25.0.1）：
- javac 退出码：**0**
- jar 退出码：**0**

## 三、依赖版本

- **montoya-api 2026.7**（当前 Maven Central 最新版，`maven-metadata.xml` 的 `latest=2026.7`）
  - 坐标：`net.portswigger.burp.extensions:montoya-api:2026.7`
  - URL：https://repo1.maven.org/maven2/net/portswigger/burp/extensions/montoya-api/2026.7/montoya-api-2026.7.jar
  - SHA256：`CB852B7B883290FCC1D21B13D80FA10F5B13A0F57335D710D2B1E5956ECB2A94`
  - 仅作编译依赖（compileOnly），**未打进**最终 jar；Burp 运行时自带该 API。
  - 官方 README 亦声明最新版为 2026.7（[PortSwigger/burp-extensions-montoya-api](https://github.com/PortSwigger/burp-extensions-montoya-api)）。

## 四、MANIFEST 入口声明——依据来源与结论

MANIFEST.MF 内容：

```
Manifest-Version: 1.0
Burp-Extension-Class: com.tuxun.monitor.TuxunMonitorExtension
Implementation-Title: tuxun-monitor-extension
Implementation-Version: 1.0.0
Created-By: build.ps1 (javac/jar from JDK 25)
```

依据核查（2026-11-27 联网核实）：
1. 官方文档 [Loading your extension in Burp](https://portswigger.net/burp/documentation/desktop/extend-burp/extensions/creating/loading-in-burp)
   只要求把普通 JAR 通过 Extensions > Installed > Add（Java 类型）加载，**未要求任何 manifest 属性**；
2. 官方示例 [burp-extensions-montoya-api-examples](https://github.com/PortSwigger/burp-extensions-montoya-api-examples)
   各示例的 build.gradle 均无 manifest 配置，示例注释明确写道：
   *"Burp will auto-detect and load any class that extends BurpExtension."*（Burp 自动扫描实现 `BurpExtension` 的类并加载）；
3. 官方模板 [ExtensionTemplateProject](https://github.com/PortSwigger/ExtensionTemplateProject) 的 build.gradle.kts 同样无 manifest 属性。

结论：官方机制为 **类自动检测**（扫描实现 `burp.api.montoya.BurpExtension` 的类）。
本扩展按任务约定额外写入 `Burp-Extension-Class: com.tuxun.monitor.TuxunMonitorExtension`
作为显式入口声明（该属性名官方文档未记载，**需实机验证 manifest 声明是否被新版 Burp 识别**）；
即便该属性不被识别，Burp 也会通过类扫描自动找到唯一的入口类，不影响安装加载。

## 五、在 Burp 中加载

1. Burp → **Extensions → Installed → Add**（旧版菜单为 Extender → Add）；
2. **Extension type** 选 **Java**；
3. **Select file** 选择 `dist\tuxun-monitor-extension.jar` → Next；
4. 在 Output 标签应看到 `[tuxun-monitor] 已生成默认配置文件: ...\tuxun-monitor.json` 与
   `[tuxun-monitor] 请把以下 token 同步填入后端配置: <48位hex>`；
5. 建议勾选 "Reload extension automatically when file changes" 便于开发调试。

## 六、运行时配置

配置文件为 **JAR 同目录** 下的 `tuxun-monitor.json`（扩展启动时自动定位并读取）：

```json
{
  "backend_url": "http://127.0.0.1:8765/ingest/burp",
  "token": "<32+字符随机串>",
  "domain_filters": ["tuxun"],
  "capture_response_max_bytes": 262144,
  "capture_request_max_bytes": 65536
}
```

- 文件不存在：自动生成默认配置，token 为 SecureRandom 生成的 **48 hex**，并在 Burp 输出打印提示（请把同一 token 填入后端配置）；
- 读取/解析失败：Burp 输出错误日志并**停用发送**（扩展不崩溃）；
- `domain_filters`：子串匹配 host（不区分大小写），默认 `["tuxun"]`，不假定具体域名。

## 七、事件协议（与 Python 后端对接，字段严格一致）

发送方式：`POST <backend_url>`，头 `Content-Type: application/json; charset=utf-8`、`X-Token: <token>`。

```json
{
  "kind": "http",
  "event_id": "<随机UUID>",
  "method": "GET",
  "url": "https://host/path?a=1&b=[REDACTED]",
  "host": "host",
  "path": "/path",
  "query": "a=1&b=[REDACTED]",
  "status": 200,
  "content_type": "application/json",
  "request_content_type": "application/json",
  "request_body": "<string or null>",
  "response_body": "<string or null>",
  "request_time": "2026-11-27T12:00:00.000Z",
  "response_time": "2026-11-27T12:00:00.100Z",
  "dropped_count": 0
}
```

- `request_body`：仅当请求 Content-Type 含 `json` 或 `x-www-form-urlencoded` 时捕获，截断 65536 字节（UTF-8），并脱敏；
- `response_body`：仅当响应 Content-Type 含 `json` 时捕获，截断 262144 字节（UTF-8），并脱敏；
- `dropped_count`：发送时补入的累计丢弃事件数（队列满丢弃 + 发送两次失败丢弃），由后续事件携带；
- 不采集任何请求/响应头（仅读取请求、响应的 Content-Type 与响应状态码作为白名单字段）。

## 八、脱敏规则（硬性）

1. **绝不采集/发送** Cookie、Authorization、Set-Cookie、X-Token 等任何认证头（根本不读取）；
2. URL query 与 form body：参数**名**含 `token / auth / session / key / sign / pass / secret / cookie`
   （不区分大小写、子串匹配）→ 值替换为 `[REDACTED]`；
3. JSON body：同名规则的键，其值递归替换为 `[REDACTED]`（任意层级、含数组嵌套）；
   body 被截断导致 JSON 不完整时退化为正则浅层替换，仍尽力脱敏。

## 九、请求/响应配对与时间戳

- 配对使用 Montoya `HttpResponseReceived.initiatingRequest()`（同一事务的 requestResponse 配对），不修改原始报文，不做扫描/重放；
- `response_time`：收到响应时刻（ISO-8601 UTC，毫秒精度）；
- `request_time`：在 `handleHttpRequestToBeSent` 记录的请求时刻，按 `messageId()` 关联
  （LRU 缓存上限 1024）；关联不到时回退为 `response_time`；
- 发送为有界队列（容量 512）+ 单独守护线程，**不阻塞 Burp UI 线程**；失败静默重试一次，再失败丢弃并计数；
- `extensionUnloading` 时优雅停止发送线程（置停止位 → interrupt → 限时 join）。

## 十、验收记录

| 检查项 | 结果 |
|---|---|
| build.ps1 实跑 | javac 退出码 0；jar 退出码 0 |
| jar 内容 | 仅 `com/tuxun/monitor/*.class` + MANIFEST.MF（montoya-api 未打包） |
| MANIFEST.MF | 含 `Burp-Extension-Class: com.tuxun.monitor.TuxunMonitorExtension` |
| javap 入口类 | `public class com.tuxun.monitor.TuxunMonitorExtension implements burp.api.montoya.BurpExtension, burp.api.montoya.http.handler.HttpHandler`，含公共无参构造 |
| 脱敏冒烟测试 | query/form/JSON 递归/截断退化/事件 JSON 字段顺序/配置解析/token 生成 全部 PASS |
| 传输冒烟测试 | 本地 TCP 监听器实收 `POST /ingest/burp`，`X-Token` 正确，body 为协议 JSON（含 `dropped_count`） |

## 十一、需实机验证点

1. manifest 中 `Burp-Extension-Class` 是否被 Burp 识别（官方文档以自动检测为准；不识别也不影响加载）；
2. `request_time` 的 `messageId()` 关联在真实 Burp 流量下命中率（未命中回退 `response_time`）；
3. 极端高流量下 512 队列的丢弃行为符合预期（`dropped_count` 上报）。
