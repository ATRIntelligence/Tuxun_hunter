package com.tuxun.monitor;

import burp.api.montoya.logging.Logging;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 配置文件 tuxun-monitor.json 的加载与默认生成。
 *
 * 结构：
 * {
 *   "backend_url": "http://127.0.0.1:8765/ingest/burp",
 *   "token": "&lt;32+字符随机串&gt;",
 *   "domain_filters": ["tuxun"],
 *   "capture_response_max_bytes": 262144,
 *   "capture_request_max_bytes": 65536
 * }
 *
 * 行为：
 * - 文件不存在 -> 生成默认配置（token = SecureRandom 48 hex）并在 Burp 输出提示；
 * - 文件存在但读取/解析失败 -> 输出错误日志并返回 null（停用发送，不崩溃）。
 */
final class Config {

    final String backendUrl;
    final String token;
    final List<String> domainFilters;
    final int captureResponseMaxBytes;
    final int captureRequestMaxBytes;

    private Config(String backendUrl, String token, List<String> domainFilters,
                   int captureResponseMaxBytes, int captureRequestMaxBytes) {
        this.backendUrl = backendUrl;
        this.token = token;
        this.domainFilters = domainFilters;
        this.captureResponseMaxBytes = captureResponseMaxBytes;
        this.captureRequestMaxBytes = captureRequestMaxBytes;
    }

    /**
     * 加载配置；文件不存在则生成默认配置。
     *
     * @return 配置对象；返回 null 表示读取失败、发送功能应停用。
     */
    static Config loadOrGenerate(Path configPath, Logging logging) {
        if (Files.exists(configPath)) {
            try {
                String text = new String(Files.readAllBytes(configPath), StandardCharsets.UTF_8);
                Config cfg = fromJson(text, logging);
                logging.logToOutput("[tuxun-monitor] 配置已加载: " + configPath);
                return cfg;
            } catch (Exception e) {
                logging.logToError("[tuxun-monitor] 配置读取失败，事件发送已停用: " + configPath, e);
                return null;
            }
        }

        try {
            Config def = defaultConfig();
            Files.write(configPath, MiniJson.write(toMap(def)).getBytes(StandardCharsets.UTF_8));
            logging.logToOutput("[tuxun-monitor] 已生成默认配置文件: " + configPath);
            logging.logToOutput("[tuxun-monitor] 请把以下 token 同步填入后端配置（X-Token / 后端校验）: " + def.token);
            logging.logToOutput("[tuxun-monitor] backend_url = " + def.backendUrl
                    + " , domain_filters = " + def.domainFilters);
            return def;
        } catch (Exception e) {
            logging.logToError("[tuxun-monitor] 默认配置写入失败，事件发送已停用: " + configPath, e);
            return null;
        }
    }

    static Config defaultConfig() {
        return new Config(
                "http://127.0.0.1:8765/ingest/burp",
                randomToken(),
                List.of("tuxun"),
                262144,
                65536);
    }

    /** SecureRandom 生成 48 个 hex 字符（24 字节）。 */
    static String randomToken() {
        byte[] buf = new byte[24];
        new SecureRandom().nextBytes(buf);
        StringBuilder sb = new StringBuilder(48);
        for (byte b : buf) {
            sb.append(String.format("%02x", b));
        }
        return sb.toString();
    }

    @SuppressWarnings("unchecked")
    static Config fromJson(String text, Logging logging) {
        Object parsed = MiniJson.parse(text);
        if (!(parsed instanceof Map)) {
            throw new IllegalArgumentException("配置根节点必须是 JSON object");
        }
        Map<String, Object> m = (Map<String, Object>) parsed;

        String backendUrl = str(m.get("backend_url"), "http://127.0.0.1:8765/ingest/burp");
        String token = str(m.get("token"), "");
        if (token.isEmpty()) {
            logging.logToOutput("[tuxun-monitor] 警告：配置中 token 为空，后端可能拒收事件。");
        }

        List<String> filters = new ArrayList<>();
        Object f = m.get("domain_filters");
        if (f instanceof List) {
            for (Object o : (List<?>) f) {
                String s = str(o, "");
                if (!s.isEmpty()) {
                    filters.add(s);
                }
            }
        }
        if (filters.isEmpty()) {
            filters.add("tuxun");
        }

        int respMax = num(m.get("capture_response_max_bytes"), 262144);
        int reqMax = num(m.get("capture_request_max_bytes"), 65536);

        return new Config(backendUrl, token, filters, respMax, reqMax);
    }

    static Map<String, Object> toMap(Config c) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("backend_url", c.backendUrl);
        m.put("token", c.token);
        m.put("domain_filters", new ArrayList<>(c.domainFilters));
        m.put("capture_response_max_bytes", (long) c.captureResponseMaxBytes);
        m.put("capture_request_max_bytes", (long) c.captureRequestMaxBytes);
        return m;
    }

    private static String str(Object o, String def) {
        return o instanceof String s && !s.isEmpty() ? s : def;
    }

    private static int num(Object o, int def) {
        if (o instanceof Number n) {
            int v = n.intValue();
            return v > 0 ? v : def;
        }
        return def;
    }
}
