package com.example.gsiai.model;

import com.fasterxml.jackson.annotation.JsonProperty;

/**
 * 契约 #14（流式，本侧 #16）请求体：与 #12 同口径、没有 stream 字段。
 * {@code model_key} 必填但取值被忽略（已废弃）。
 */
public record AiStreamRequest(
        @JsonProperty("request_id") String requestId,
        @JsonProperty("tenant_id") String tenantId,
        @JsonProperty("user_id") String userId,
        @JsonProperty("session_id") String sessionId,
        String question,
        @JsonProperty("prompt_text") String promptText,
        @JsonProperty("model_key") String modelKey,
        Authorization authorization,
        Options options
) {

    public record Authorization(
            @JsonProperty("scope_id") String scopeId,
            @JsonProperty("issued_at") long issuedAt,
            @JsonProperty("expires_at") long expiresAt
    ) {
    }

    public record Options(
            String language,
            @JsonProperty("max_output_tokens") int maxOutputTokens
    ) {
    }
}
