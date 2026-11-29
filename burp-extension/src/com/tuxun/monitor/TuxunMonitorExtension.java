package com.tuxun.monitor;

import burp.api.montoya.BurpExtension;
import burp.api.montoya.MontoyaApi;
import burp.api.montoya.core.ByteArray;
import burp.api.montoya.http.handler.HttpHandler;
import burp.api.montoya.http.handler.HttpRequestToBeSent;
import burp.api.montoya.http.handler.HttpResponseReceived;
import burp.api.montoya.http.handler.RequestToBeSentAction;
import burp.api.montoya.http.handler.ResponseReceivedAction;
import burp.api.montoya.http.message.requests.HttpRequest;
import burp.api.montoya.logging.Logging;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;

/**
 * Tuxun Geo Monitor —— Burp Suite Montoya API 轻量扩展。
 *
 * 职责：
 * 1. 注册 HttpHandler 被动监听经过 Burp 的 HTTP 流量（不修改请求/响应，不扫描/重放）；
 * 2. 按可配置 domain_filters（子串匹配 host，默认 ["tuxun"]）过滤；
 * 3. 用 Montoya 的 requestResponse 配对（HttpResponseReceived.initiatingRequest()）
 *    关联同一事务的请求与响应；
 * 4. 抽取白名单字段、按规则脱敏后，经 EventSender 异步 POST 到 backend_url。
 *
 * 隐私约束：不采集任何请求/响应头（仅读取请求/响应的 Content-Type 用于 body 捕获判定，
 * 以及响应状态码），绝不触碰 Cookie / Authorization / Set-Cookie / X-Token 等认证头。
 *
 * 入口声明：MANIFEST.MF 中 Burp-Extension-Class: com.tuxun.monitor.TuxunMonitorExtension。
 */
public class TuxunMonitorExtension implements BurpExtension, HttpHandler {

    private static final DateTimeFormatter TS_FORMAT =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'").withZone(ZoneOffset.UTC);

    /** 请求发出时刻缓存（messageId -> epoch millis），带 LRU 上限。 */
    private final Map<Integer, Long> requestTimes = new LinkedHashMap<>(64, 0.75f, true) {
        @Override
        protected boolean removeEldestEntry(Map.Entry<Integer, Long> eldest) {
            return size() > 1024;
        }
    };

    private Logging logging;
    private Config config;
    private EventSender sender;

    @Override
    public void initialize(MontoyaApi api) {
        api.extension().setName("Tuxun Geo Monitor");
        this.logging = api.logging();

        this.config = Config.loadOrGenerate(configPath(api), logging);
        if (this.config == null) {
            logging.logToOutput("[tuxun-monitor] 配置不可用：扩展已加载但事件发送停用。");
            return;
        }

        this.sender = new EventSender(config.backendUrl, config.token, logging);
        api.http().registerHttpHandler(this);
        api.extension().registerUnloadingHandler(() -> {
            if (sender != null) {
                sender.stop();
            }
        });

        logging.logToOutput("[tuxun-monitor] 已启动。backend_url=" + config.backendUrl
                + " , domain_filters=" + config.domainFilters
                + " , response_max=" + config.captureResponseMaxBytes
                + " , request_max=" + config.captureRequestMaxBytes);
    }

    @Override
    public RequestToBeSentAction handleHttpRequestToBeSent(HttpRequestToBeSent requestToBeSent) {
        try {
            synchronized (requestTimes) {
                requestTimes.put(requestToBeSent.messageId(), System.currentTimeMillis());
            }
        } catch (Exception ignored) {
            // 记录时间失败不影响流量
        }
        // 不修改请求，原样放行
        return RequestToBeSentAction.continueWith(requestToBeSent);
    }

    @Override
    public ResponseReceivedAction handleHttpResponseReceived(HttpResponseReceived responseReceived) {
        try {
            capture(responseReceived);
        } catch (Exception e) {
            logging.logToError("[tuxun-monitor] 事件构建异常，已跳过该事务", e);
        }
        // 不修改响应，原样放行
        return ResponseReceivedAction.continueWith(responseReceived);
    }

    // ------------------------------------------------------------ capture

    private void capture(HttpResponseReceived rr) {
        HttpRequest req = rr.initiatingRequest();
        if (req == null) {
            return;
        }

        String host = req.httpService() != null ? req.httpService().host() : "";
        if (!matchesFilter(host)) {
            return;
        }

        long responseMillis = System.currentTimeMillis();
        Long requestMillis;
        synchronized (requestTimes) {
            requestMillis = requestTimes.remove(rr.messageId());
        }
        if (requestMillis == null) {
            requestMillis = responseMillis;
        }

        // ---- URL / path / query（query 按规则脱敏，url 同步重建）----
        String rawQuery = req.query();
        if (rawQuery != null && rawQuery.startsWith("?")) {
            rawQuery = rawQuery.substring(1);
        }
        String query = rawQuery == null ? "" : Sanitizer.redactParams(rawQuery);
        String path = req.pathWithoutQuery();
        String url = buildUrl(req.url(), query);

        // ---- 仅白名单：读取请求/响应的 Content-Type（用于 body 捕获判定与上报字段）----
        String requestContentType = req.headerValue("Content-Type");
        String responseContentType = rr.headerValue("Content-Type");

        // ---- 请求体：仅 json / x-www-form-urlencoded 捕获，65536 字节截断 + 脱敏 ----
        String requestBody = null;
        if (requestContentType != null) {
            String lc = requestContentType.toLowerCase(Locale.ROOT);
            if (lc.contains("json")) {
                requestBody = Sanitizer.redactJson(truncateUtf8(req.body(), config.captureRequestMaxBytes));
            } else if (lc.contains("x-www-form-urlencoded")) {
                requestBody = Sanitizer.redactParams(truncateUtf8(req.body(), config.captureRequestMaxBytes));
            }
        }

        // ---- 响应体：仅 json 捕获，262144 字节截断 + 脱敏 ----
        String responseBody = null;
        if (responseContentType != null && responseContentType.toLowerCase(Locale.ROOT).contains("json")) {
            responseBody = Sanitizer.redactJson(truncateUtf8(rr.body(), config.captureResponseMaxBytes));
        }

        Map<String, Object> event = new LinkedHashMap<>();
        event.put("kind", "http");
        event.put("event_id", UUID.randomUUID().toString());
        event.put("method", req.method());
        event.put("url", url);
        event.put("host", host);
        event.put("path", path);
        event.put("query", query);
        event.put("status", (int) rr.statusCode());
        event.put("content_type", responseContentType);
        event.put("request_content_type", requestContentType);
        event.put("request_body", requestBody);
        event.put("response_body", responseBody);
        event.put("request_time", formatTs(requestMillis));
        event.put("response_time", formatTs(responseMillis));
        // dropped_count 由 EventSender 在出队发送时补上（累计丢弃数）

        sender.enqueue(event);
    }

    private boolean matchesFilter(String host) {
        if (host == null || host.isEmpty()) {
            return false;
        }
        String h = host.toLowerCase(Locale.ROOT);
        for (String f : config.domainFilters) {
            if (f != null && !f.isEmpty() && h.contains(f.toLowerCase(Locale.ROOT))) {
                return true;
            }
        }
        return false;
    }

    /** 由完整 url 与已脱敏 query 重建 url（保留 scheme://host/path）。 */
    private static String buildUrl(String fullUrl, String redactedQuery) {
        if (fullUrl == null) {
            return "";
        }
        int q = fullUrl.indexOf('?');
        String base = q >= 0 ? fullUrl.substring(0, q) : fullUrl;
        return redactedQuery == null || redactedQuery.isEmpty() ? base : base + "?" + redactedQuery;
    }

    /** 按 UTF-8 字节上限截断后解码（多字节边界由解码器替换为 U+FFFD）。 */
    private static String truncateUtf8(ByteArray body, int maxBytes) {
        if (body == null) {
            return null;
        }
        byte[] bytes = body.getBytes();
        if (bytes == null) {
            return null;
        }
        int len = Math.min(bytes.length, maxBytes);
        return new String(bytes, 0, len, StandardCharsets.UTF_8);
    }

    private static String formatTs(long epochMillis) {
        return TS_FORMAT.format(Instant.ofEpochMilli(epochMillis));
    }

    /** 配置文件定位：JAR 同目录（优先 api.extension().filename()，退回 code source / 工作目录）。 */
    private static Path configPath(MontoyaApi api) {
        String name = "tuxun-monitor.json";
        try {
            String fn = api.extension().filename();
            if (fn != null && !fn.isEmpty()) {
                File f = new File(fn).getAbsoluteFile();
                if (f.getParentFile() != null) {
                    return f.getParentFile().toPath().resolve(name);
                }
            }
        } catch (Exception ignored) {
            // 继续尝试下一种定位方式
        }
        try {
            File f = new File(TuxunMonitorExtension.class.getProtectionDomain()
                    .getCodeSource().getLocation().toURI());
            if (f.getParentFile() != null) {
                return f.getParentFile().toPath().resolve(name);
            }
        } catch (Exception ignored) {
            // 继续尝试下一种定位方式
        }
        return new File(name).getAbsoluteFile().toPath();
    }
}
