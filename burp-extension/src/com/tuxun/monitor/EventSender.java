package com.tuxun.monitor;

import burp.api.montoya.logging.Logging;

import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

/**
 * 事件发送器：有界队列（512）+ 单独发送线程，绝不阻塞 Burp UI 线程。
 *
 * - 队列满 -> 丢弃事件并计数（dropped）；
 * - dropped 计数由后续成功出队的事件携带，字段名 dropped_count；
 * - 发送失败静默重试一次，再失败丢弃并计数；
 * - 卸载时优雅停止发送线程（stop()）。
 */
final class EventSender {

    private static final int QUEUE_CAPACITY = 512;
    private static final int CONNECT_TIMEOUT_MS = 5000;
    private static final int READ_TIMEOUT_MS = 10000;

    private final String backendUrl;
    private final String token;
    private final Logging logging;
    private final BlockingQueue<Map<String, Object>> queue = new ArrayBlockingQueue<>(QUEUE_CAPACITY);
    private final AtomicLong dropped = new AtomicLong();
    private final Thread worker;
    private volatile boolean running = true;

    EventSender(String backendUrl, String token, Logging logging) {
        this.backendUrl = backendUrl;
        this.token = token;
        this.logging = logging;
        this.worker = new Thread(this::runLoop, "tuxun-monitor-sender");
        this.worker.setDaemon(true);
        this.worker.start();
    }

    /** 非阻塞入队；队列满则丢弃并计数。 */
    void enqueue(Map<String, Object> event) {
        if (!running || event == null) {
            return;
        }
        if (!queue.offer(event)) {
            dropped.incrementAndGet();
        }
    }

    private void runLoop() {
        while (running || !queue.isEmpty()) {
            Map<String, Object> event = null;
            try {
                event = queue.poll(200, TimeUnit.MILLISECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                break;
            }
            if (event == null) {
                continue;
            }
            try {
                event.put("dropped_count", dropped.getAndSet(0));
                String payload = MiniJson.write(event);
                if (!post(payload) && !post(payload)) {
                    // 重试一次仍失败：静默丢弃并计数
                    dropped.incrementAndGet();
                }
            } catch (Exception e) {
                dropped.incrementAndGet();
            }
        }
    }

    /** 单次 HTTP POST JSON；任何失败均静默返回 false。 */
    private boolean post(String json) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) URI.create(backendUrl).toURL().openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
            conn.setReadTimeout(READ_TIMEOUT_MS);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            conn.setRequestProperty("X-Token", token);
            byte[] body = json.getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(body.length);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(body);
            }
            int code = conn.getResponseCode();
            // 读掉响应流以便连接复用
            try {
                if (code >= 400 && conn.getErrorStream() != null) {
                    conn.getErrorStream().readAllBytes();
                } else if (conn.getInputStream() != null) {
                    conn.getInputStream().readAllBytes();
                }
            } catch (Exception ignored) {
                // 静默
            }
            return code >= 200 && code < 300;
        } catch (Exception e) {
            return false;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /** 优雅停止：置停止标志、打断等待、限时等待线程退出。 */
    void stop() {
        running = false;
        worker.interrupt();
        try {
            worker.join(3000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        logging.logToOutput("[tuxun-monitor] 发送线程已停止，累计丢弃事件数: " + dropped.get());
    }

    long droppedCount() {
        return dropped.get();
    }
}
