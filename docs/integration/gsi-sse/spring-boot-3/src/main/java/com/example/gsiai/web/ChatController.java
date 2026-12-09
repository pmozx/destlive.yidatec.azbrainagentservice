package com.example.gsiai.web;

import com.example.gsiai.client.AiChatClient;
import com.example.gsiai.config.AiContractProperties;
import com.example.gsiai.model.AiStreamRequest;
import com.example.gsiai.support.AiFrame;
import com.example.gsiai.support.AiUpstreamException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import reactor.core.Disposable;

import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 浏览器侧接口：流式问答（转发 #14/本侧 #16）、断线恢复（#13 回查并合成 SSE）、建会话。
 *
 * <p>浏览器不持签名密钥：request_id 与签名都留在 BFF；前端只拿到 {@code X-Chat-Operation-Id}，
 * 断线后凭它调 /recover。</p>
 */
@RestController
@RequestMapping("/api/kb/chat")
public class ChatController {

    /** 示例保留最近操作的内存表；生产换成带 TTL 的存储。 */
    private final Map<String, ChatOperation> operations = new ConcurrentHashMap<>();

    private final AiChatClient ai;
    private final AiContractProperties props;
    private final StreamRecoveryService recovery;
    private final ObjectMapper objectMapper;

    public ChatController(AiChatClient ai, AiContractProperties props,
                          StreamRecoveryService recovery, ObjectMapper objectMapper) {
        this.ai = ai;
        this.props = props;
        this.recovery = recovery;
        this.objectMapper = objectMapper;
    }

    public record StreamRequest(String sessionId, String question, String language) {
    }

    public record RecoverRequest(String operationId) {
    }

    public record SessionResponse(String sessionId) {
    }

    @PostMapping("/sessions")
    public SessionResponse createSession() {
        return new SessionResponse(ai.createSession());
    }

    @PostMapping(value = "/stream", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
    public ResponseEntity<SseEmitter> stream(@RequestBody StreamRequest request) {
        if (request.question() == null || request.question().isBlank()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "question 不能为空");
        }
        String sessionId = (request.sessionId() == null || request.sessionId().isBlank())
                ? ai.createSession()
                : request.sessionId();
        String requestId = "req-" + UUID.randomUUID();
        String operationId = UUID.randomUUID().toString();
        operations.put(operationId, new ChatOperation(operationId, requestId, sessionId, props.demoUserId()));

        AiStreamRequest aiRequest = buildAiRequest(requestId, sessionId, request.question(), request.language());
        SseEmitter emitter = new SseEmitter(0L);
        Disposable subscription = ai.stream(aiRequest).subscribe(
                frame -> onFrame(emitter, aiRequest, frame),
                error -> onError(emitter, aiRequest, error),
                emitter::complete);
        emitter.onCompletion(subscription::dispose);
        emitter.onTimeout(subscription::dispose);
        emitter.onError(error -> subscription.dispose());
        return sseResponse(operationId, emitter);
    }

    @PostMapping(value = "/recover", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
    public ResponseEntity<SseEmitter> recover(@RequestBody RecoverRequest request) {
        SseEmitter emitter = new SseEmitter(0L);
        ChatOperation operation = request.operationId() == null ? null : operations.get(request.operationId());
        if (operation == null) {
            try {
                sendErrorFrame(emitter, "NOT_FOUND", "找不到该操作，请重新提问。", false, null);
            } catch (IOException ignored) {
                // 客户端已断开
            }
            emitter.complete();
            return sseResponse(null, emitter);
        }
        try {
            JsonNode result = ai.queryResult(operation.requestId(), operation.userId());
            recovery.synthesizeFromResult(emitter, operation, result);
        } catch (AiUpstreamException upstream) {
            try {
                sendUpstreamError(emitter, upstream, operation.sessionId());
            } catch (IOException ignored) {
                // 客户端已断开
            }
        } catch (IOException | RuntimeException error) {
            try {
                sendErrorFrame(emitter, "INTERNAL_ERROR", "回查失败，请稍后重试。", true, operation.sessionId());
            } catch (IOException ignored) {
                // 客户端已断开
            }
        }
        return sseResponse(operation.operationId(), emitter);
    }

    private void onFrame(SseEmitter emitter, AiStreamRequest aiRequest, AiFrame frame) {
        try {
            if (frame.isReplay()) {
                recovery.synthesizeFromReceipt(
                        emitter, aiRequest.requestId(), aiRequest.sessionId(), frame.replayJson());
                return;
            }
            SseEmitter.SseEventBuilder event = SseEmitter.event();
            if (frame.id() != null) {
                event.id(frame.id());
            }
            event.name(frame.event()).data(frame.data());
            emitter.send(event);
        } catch (IOException error) {
            emitter.completeWithError(error);
        }
    }

    private void onError(SseEmitter emitter, AiStreamRequest aiRequest, Throwable error) {
        try {
            if (error instanceof AiUpstreamException upstream) {
                sendUpstreamError(emitter, upstream, aiRequest.sessionId());
            } else {
                sendErrorFrame(emitter, "INTERNAL_ERROR", "服务内部错误，请稍后重试。", true, aiRequest.sessionId());
            }
        } catch (IOException ignored) {
            // 客户端已断开
        }
        emitter.complete();
    }

    /** 上游首帧前 4xx JSON → SSE error 帧：前端只维护一条错误路径。 */
    private void sendUpstreamError(SseEmitter emitter, AiUpstreamException upstream, String sessionId)
            throws IOException {
        String code = "INTERNAL_ERROR";
        String message = "上游服务错误，请稍后重试。";
        boolean retryable = upstream.status() >= 500;
        try {
            JsonNode error = objectMapper.readTree(upstream.body()).path("error");
            if (error.hasNonNull("code")) {
                code = error.get("code").asText();
            }
            if (error.hasNonNull("message")) {
                message = error.get("message").asText();
            }
            if (error.hasNonNull("retryable")) {
                retryable = error.get("retryable").asBoolean();
            }
        } catch (IOException ignored) {
            // 错误体不是 JSON 时用默认值
        }
        sendErrorFrame(emitter, code, message, retryable, sessionId);
    }

    private void sendErrorFrame(SseEmitter emitter, String code, String message,
                                boolean retryable, String sessionId) throws IOException {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("code", code);
        data.put("message", message);
        data.put("retryable", retryable);
        data.put("session_id", sessionId);
        emitter.send(SseEmitter.event().name("error").data(objectMapper.writeValueAsString(data)));
    }

    private AiStreamRequest buildAiRequest(String requestId, String sessionId,
                                           String question, String language) {
        long now = System.currentTimeMillis();
        return new AiStreamRequest(
                requestId,
                props.tenantId(),
                props.demoUserId(),
                sessionId,
                question,
                props.promptText(),
                "default",
                new AiStreamRequest.Authorization(
                        "scope-" + UUID.randomUUID(), now, now + 120_000),
                new AiStreamRequest.Options(
                        language == null || language.isBlank() ? "zh-CN" : language, 1024));
    }

    private ResponseEntity<SseEmitter> sseResponse(String operationId, SseEmitter emitter) {
        ResponseEntity.BodyBuilder builder = ResponseEntity.ok()
                .header(HttpHeaders.CACHE_CONTROL, "no-cache, no-transform")
                .header("X-Accel-Buffering", "no")
                .contentType(MediaType.TEXT_EVENT_STREAM);
        if (operationId != null) {
            builder.header("X-Chat-Operation-Id", operationId);
        }
        return builder.body(emitter);
    }
}
