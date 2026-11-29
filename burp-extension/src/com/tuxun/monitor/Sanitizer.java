package com.tuxun.monitor;

import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 脱敏工具。
 *
 * 硬性规则：
 * 1. 绝不采集/发送任何请求/响应头（Cookie、Authorization、Set-Cookie、X-Token 等）。
 *    扩展仅白名单式读取 method/url/path/host/status/Content-Type/body/时间戳。
 * 2. URL query 与 form body 中名字含 token/auth/session/key/sign/pass/secret/cookie
 *    （不区分大小写，子串匹配）的参数值替换为 "[REDACTED]"。
 * 3. JSON body 中同规则的键，其值（含嵌套，递归处理）替换为 "[REDACTED]"。
 *    JSON 解析失败时退化为正则浅层替换。
 */
final class Sanitizer {

    static final String REDACTED = "[REDACTED]";

    private static final String[] SENSITIVE_SUBSTRINGS = {
            "token", "auth", "session", "key", "sign", "pass", "secret", "cookie"
    };

    /** 浅层 JSON "key": value 正则（退化路径用）。 */
    private static final Pattern JSON_KV = Pattern.compile(
            "(\"(?:[^\"\\\\]|\\\\.)*\"\\s*:\\s*)(\"(?:[^\"\\\\]|\\\\.)*\"|-?[0-9]+(?:\\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false|null)");

    private Sanitizer() {
    }

    /** 名字是否命中敏感子串（token/auth/session/key/sign/pass/secret/cookie）。 */
    static boolean isSensitiveName(String name) {
        if (name == null || name.isEmpty()) {
            return false;
        }
        String n = name.toLowerCase(Locale.ROOT);
        for (String s : SENSITIVE_SUBSTRINGS) {
            if (n.contains(s)) {
                return true;
            }
        }
        return false;
    }

    /**
     * 处理 URL query（不含 '?'）或 x-www-form-urlencoded body：
     * "a=1&b=2" -> 敏感参数值替换为 [REDACTED]，名字与结构保持不变。
     */
    static String redactParams(String params) {
        if (params == null || params.isEmpty()) {
            return params;
        }
        String src = params;
        if (src.startsWith("?")) {
            src = src.substring(1);
        }
        String[] parts = src.split("&", -1);
        StringBuilder sb = new StringBuilder(src.length() + 16);
        for (String part : parts) {
            if (sb.length() > 0) {
                sb.append('&');
            }
            int eq = part.indexOf('=');
            if (eq >= 0) {
                String name = part.substring(0, eq);
                if (isSensitiveName(urlDecode(name))) {
                    sb.append(name).append('=').append(REDACTED);
                } else {
                    sb.append(part);
                }
            } else {
                sb.append(part);
            }
        }
        return sb.toString();
    }

    /** JSON body 脱敏：递归替换敏感键的值为 [REDACTED]；解析失败走正则浅层替换。 */
    static String redactJson(String body) {
        if (body == null || body.isEmpty()) {
            return body;
        }
        try {
            Object v = MiniJson.parse(body);
            return MiniJson.write(redactValue(v));
        } catch (Exception e) {
            return redactJsonRegex(body);
        }
    }

    private static Object redactValue(Object v) {
        if (v instanceof Map<?, ?> m) {
            Map<String, Object> out = new LinkedHashMap<>();
            for (Map.Entry<?, ?> e : m.entrySet()) {
                String k = String.valueOf(e.getKey());
                out.put(k, isSensitiveName(k) ? REDACTED : redactValue(e.getValue()));
            }
            return out;
        }
        if (v instanceof List<?> l) {
            List<Object> out = new ArrayList<>(l.size());
            for (Object o : l) {
                out.add(redactValue(o));
            }
            return out;
        }
        return v;
    }

    /** 退化路径：文本级 "key": value 替换（body 被截断导致 JSON 不完整时仍尽量脱敏）。 */
    private static String redactJsonRegex(String body) {
        Matcher m = JSON_KV.matcher(body);
        StringBuilder sb = new StringBuilder(body.length() + 16);
        while (m.find()) {
            String keyPart = m.group(1); // 形如 "key" :
            int close = keyPart.indexOf('"', 1);
            String key = keyPart.substring(1, close);
            if (isSensitiveName(key)) {
                m.appendReplacement(sb, Matcher.quoteReplacement(keyPart + '"' + REDACTED + '"'));
            } else {
                m.appendReplacement(sb, Matcher.quoteReplacement(m.group(0)));
            }
        }
        m.appendTail(sb);
        return sb.toString();
    }

    private static String urlDecode(String s) {
        try {
            return URLDecoder.decode(s, StandardCharsets.UTF_8);
        } catch (Exception e) {
            return s;
        }
    }
}
