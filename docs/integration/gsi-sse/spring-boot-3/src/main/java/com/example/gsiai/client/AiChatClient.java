package com.example.gsiai.client;

import com.example.gsiai.config.AiContractProperties;
import com.example.gsiai.model.AiStreamRequest;
import com.example.gsiai.support.AiFrame;
import com.example.gsiai.support.AiUpstreamException;
import com.example.gsiai.support.GsiAiSigner;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.core.ParameterizedTypeReference;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.http.codec.ServerSentEvent;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;

/**
 * 调用 AI 契约接口：流式生成（#14/本侧 #16）、建会话（#05）、超时回查（#13）、预览代理。
 *
 * <p>所有写请求先序列化成字节，再对<b>同一份字节</b>签名并发送。</p>
 */
@Component
public class AiChatClient {

    private static final String STREAM_PATH = "/v1/chat/completions/stream";
    private static final String SESSION_PATH = "/v1/chat/sessions";
    private static final Duration SESSION_TIMEOUT = Duration.ofSeconds(15);
    private static final Duration QUERY_TIMEOUT = Duration.ofSeconds(15);
    private static final Duration PREVIEW_TIMEOUT = Duration.ofSeconds(60);

    private final WebClient webClient;
    private final ObjectMapper objectMapper;
    private final AiContractProperties props;

    public AiChatClient(WebClient aiWebClient, ObjectMapper objectMapper, AiContractProperties props) {
        this.webClient = aiWebClient;
        this.objectMapper = objectMapper;
        this.props = props;
    }

    /** 流式生成：200+SSE 返回帧流；200+JSON 回放返回单元素 replay；非 200 以异常收尾。 */
    public Flux<AiFrame> stream(AiStreamRequest request) {
        byte[] body = toBytes(request);
        GsiAiSigner.SignedHeaders signed =
                GsiAiSigner.sign(props.sharedSecret(), props.clientId(), "POST", STREAM_PATH, body);

        return webClient.post()
                .uri(STREAM_PATH)
                .contentType(MediaType.APPLICATION_JSON)
                .accept(MediaType.TEXT_EVENT_STREAM)
                .headers(headers -> signed.asMap().forEach(headers::set))
                .bodyValue(body)
                .exchangeToFlux(response -> {
                    int status = response.statusCode().value();
                    MediaType contentType = response.headers().contentType().orElse(null);
                    boolean isSse = contentType != null && MediaType.TEXT_EVENT_STREAM.isCompatibleWith(contentType);
                    if (status == 200 && isSse) {
                        if ("true".equalsIgnoreCase(response.headers().asHttpHeaders().getFirst("X-Idempotent-Replay"))) {
                            return response.bodyToMono(String.class).map(AiFrame::replay).flux();
                        }
                        return response.bodyToFlux(new ParameterizedTypeReference<ServerSentEvent<String>>() {
                                })
                                .map(event -> AiFrame.of(event.event(), event.id(), event.data()));
                    }
                    return response.bodyToMono(String.class)
                            .defaultIfEmpty("")
                            .flatMapMany(json -> Flux.error(new AiUpstreamException(status, json)));
                });
    }

    /** #05 创建会话，返回 AI 分配的 session_id（样例固定演示用户）。 */
    public String createSession() {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("request_id", "req-" + UUID.randomUUID());
        body.put("tenant_id", props.tenantId());
        body.put("user_id", props.demoUserId());
        body.put("title", "SSE 样例会话");
        byte[] bytes = toBytes(body);
        GsiAiSigner.SignedHeaders signed =
                GsiAiSigner.sign(props.sharedSecret(), props.clientId(), "POST", SESSION_PATH, bytes);

        String response = webClient.post()
                .uri(SESSION_PATH)
                .contentType(MediaType.APPLICATION_JSON)
                .headers(headers -> signed.asMap().forEach(headers::set))
                .bodyValue(bytes)
                .retrieve()
                .bodyToMono(String.class)
                .block(SESSION_TIMEOUT);
        return readTree(response).path("session_id").asText();
    }

    /** #13 查询超时操作的结果：正文 request_id 是本次查询的新 ID。 */
    public JsonNode queryResult(String targetRequestId, String userId) {
        long now = System.currentTimeMillis();
        Map<String, Object> authorization = new LinkedHashMap<>();
        authorization.put("scope_id", "scope-" + UUID.randomUUID());
        authorization.put("issued_at", now);
        authorization.put("expires_at", now + 120_000);

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("request_id", "query-" + UUID.randomUUID());
        body.put("tenant_id", props.tenantId());
        body.put("user_id", userId);
        body.put("authorization", authorization);

        String path = "/v1/chat/requests/" + targetRequestId + "/query";
        byte[] bytes = toBytes(body);
        GsiAiSigner.SignedHeaders signed =
                GsiAiSigner.sign(props.sharedSecret(), props.clientId(), "POST", path, bytes);

        String response = webClient.post()
                .uri(path)
                .contentType(MediaType.APPLICATION_JSON)
                .headers(headers -> signed.asMap().forEach(headers::set))
                .bodyValue(bytes)
                .retrieve()
                .bodyToMono(String.class)
                .block(QUERY_TIMEOUT);
        return readTree(response);
    }

    /**
     * 预览代理：管理端接口不走 HMAC，授权靠 user_id 实时计算；透传 Range，返回 200/206/307/404。
     */
    public ResponseEntity<byte[]> preview(String publicationId, String userId, int page, String range) {
        WebClient.RequestHeadersSpec<?> spec = webClient.get()
                .uri(uriBuilder -> uriBuilder
                        .path("/api/v1/kb/documents/{publicationId}/preview")
                        .queryParam("user_id", userId)
                        .queryParam("page", page)
                        .build(publicationId));
        if (range != null && !range.isBlank()) {
            spec = spec.header(HttpHeaders.RANGE, range);
        }

        return spec.exchangeToMono(response -> {
            int status = response.statusCode().value();
            if (status == 301 || status == 302 || status == 307 || status == 308) {
                String location = response.headers().asHttpHeaders().getFirst(HttpHeaders.LOCATION);
                return Mono.just(ResponseEntity.status(status)
                        .location(java.net.URI.create(location))
                        .<byte[]>build());
            }
            return response.bodyToMono(byte[].class).map(bytes -> {
                ResponseEntity.BodyBuilder builder = ResponseEntity.status(response.statusCode());
                MediaType contentType = response.headers().contentType().orElse(null);
                if (contentType != null) {
                    builder.contentType(contentType);
                }
                copyHeader(response, builder, HttpHeaders.CONTENT_RANGE);
                copyHeader(response, builder, HttpHeaders.CONTENT_LENGTH);
                String acceptRanges = response.headers().asHttpHeaders().getFirst(HttpHeaders.ACCEPT_RANGES);
                builder.header(HttpHeaders.ACCEPT_RANGES, acceptRanges != null ? acceptRanges : "bytes");
                return builder.body(bytes);
            });
        }).block(PREVIEW_TIMEOUT);
    }

    private static void copyHeader(org.springframework.web.reactive.function.client.ClientResponse response,
                                   ResponseEntity.BodyBuilder builder, String name) {
        String value = response.headers().asHttpHeaders().getFirst(name);
        if (value != null) {
            builder.header(name, value);
        }
    }

    private byte[] toBytes(Object value) {
        try {
            return objectMapper.writeValueAsBytes(value);
        } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
            throw new IllegalStateException("请求体序列化失败", e);
        }
    }

    private JsonNode readTree(String json) {
        try {
            return objectMapper.readTree(json == null ? "{}" : json);
        } catch (com.fasterxml.jackson.core.JsonProcessingException e) {
            throw new IllegalStateException("AI 响应不是合法 JSON", e);
        }
    }
}
