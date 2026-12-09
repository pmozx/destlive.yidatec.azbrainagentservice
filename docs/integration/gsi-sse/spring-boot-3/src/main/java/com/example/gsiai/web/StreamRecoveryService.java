package com.example.gsiai.web;

import com.example.gsiai.client.AiChatClient;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.stereotype.Service;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 把两种 JSON 形态（幂等回执 / #13 回查结果）合成为一段 SSE 突发，
 * 让前端只维护一种消费路径：
 * meta → delta(整段 answer) → citations → done。
 *
 * <p>降级点：回执与 #13 的 citations 只有契约引用对象（无 title/summary/page），
 * 这里标题留空、页码按 1、预览地址由 BFF 自己拼；精确页码需在生成完成前保持连接。</p>
 */
@Service
public class StreamRecoveryService {

    private static final Pattern CITATION_MARK = Pattern.compile("\\[(\\d+)]");

    private final ObjectMapper objectMapper;

    public StreamRecoveryService(ObjectMapper objectMapper) {
        this.objectMapper = objectMapper;
    }

    /** 幂等回放：200 JSON 回执（#14 响应形状）。 */
    public void synthesizeFromReceipt(SseEmitter emitter, String requestId, String sessionId, String receiptJson)
            throws IOException {
        synthesize(emitter, requestId, sessionId, objectMapper.readTree(receiptJson));
    }

    /** #13 回查：按 status / result_visible / result / error 分支。 */
    public void synthesizeFromResult(SseEmitter emitter, ChatOperation op, JsonNode response) throws IOException {
        String status = response.path("status").asText();
        boolean visible = response.path("result_visible").asBoolean(false);

        if ("completed".equals(status) && visible && response.hasNonNull("result")) {
            synthesize(emitter, op.requestId(), op.sessionId(), response.get("result"));
            return;
        }
        if ("completed".equals(status)) {
            sendError(emitter, "SOURCE_UNAVAILABLE", "结果因权限变化或清理不可展示。", false, op.sessionId());
            return;
        }
        if ("pending".equals(status)) {
            sendError(emitter, "INTERNAL_ERROR", "结果仍在生成，请稍后重试。", true, op.sessionId());
            return;
        }
        JsonNode error = response.path("error");
        sendError(emitter,
                error.path("code").asText("INTERNAL_ERROR"),
                error.path("message").asText("生成失败，请稍后重试。"),
                error.path("retryable").asBoolean(true),
                op.sessionId());
    }

    private void synthesize(SseEmitter emitter, String requestId, String sessionId, JsonNode body) throws IOException {
        String answer = body.path("answer").asText("");

        send(emitter, "meta", Map.of(
                "protocol_version", 2,
                "request_id", requestId,
                "session_id", sessionId), null);
        send(emitter, "delta", Map.of("seq", 1, "text", answer), "1");
        send(emitter, "citations", Map.of("citations", displayCitations(body.path("citations"))), null);

        ObjectNode done = body.deepCopy();
        done.put("protocol_version", 2);
        ArrayNode used = done.putArray("used_citation_indexes");
        collectUsedIndexes(answer).forEach(used::add);
        sendRaw(emitter, "done", objectMapper.writeValueAsString(done), null);
        emitter.complete();
    }

    private List<Map<String, Object>> displayCitations(JsonNode citations) {
        List<Map<String, Object>> display = new ArrayList<>();
        for (JsonNode citation : citations) {
            display.add(Map.of(
                    "index", citation.path("index").asInt(),
                    "title", "",
                    "summary", "",
                    "page", 1,
                    "preview_url", "/kb/documents/" + citation.path("publication_id").asText() + "/preview?page=1"));
        }
        return display;
    }

    private static List<Integer> collectUsedIndexes(String answer) {
        TreeSet<Integer> indexes = new TreeSet<>();
        Matcher matcher = CITATION_MARK.matcher(answer);
        while (matcher.find()) {
            indexes.add(Integer.parseInt(matcher.group(1)));
        }
        return new ArrayList<>(indexes);
    }

    private void sendError(SseEmitter emitter, String code, String message, boolean retryable, String sessionId)
            throws IOException {
        Map<String, Object> data = new java.util.LinkedHashMap<>();
        data.put("code", code);
        data.put("message", message);
        data.put("retryable", retryable);
        data.put("session_id", sessionId);
        sendRaw(emitter, "error", objectMapper.writeValueAsString(data), null);
        emitter.complete();
    }

    private void send(SseEmitter emitter, String event, Object data, String id) throws IOException {
        sendRaw(emitter, event, objectMapper.writeValueAsString(data), id);
    }

    private void sendRaw(SseEmitter emitter, String event, String json, String id) throws IOException {
        SseEmitter.SseEventBuilder frame = SseEmitter.event();
        if (id != null) {
            frame.id(id);
        }
        frame.name(event).data(json);
        emitter.send(frame);
    }
}
