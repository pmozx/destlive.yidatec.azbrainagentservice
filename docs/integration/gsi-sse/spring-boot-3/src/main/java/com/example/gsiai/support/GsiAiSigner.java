package com.example.gsiai.support;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;

/**
 * 契约五头签名（HMAC-SHA256）。
 *
 * <p>签名原文 7 行、LF 连接、末尾无换行；正文摘要必须对<b>实际发送的原始字节</b>求，
 * 不能在签名后再让 Jackson 重序列化。</p>
 */
public final class GsiAiSigner {

    private GsiAiSigner() {
    }

    public record SignedHeaders(String version, String clientId, String timestamp,
                                String nonce, String signature) {
        public Map<String, String> asMap() {
            return Map.of(
                    "X-AI-Signature-Version", version,
                    "X-AI-Client-Id", clientId,
                    "X-AI-Timestamp", timestamp,
                    "X-AI-Nonce", nonce,
                    "X-AI-Signature", signature
            );
        }
    }

    /** 每个请求重新生成时间戳与 nonce；body 必须是实际发送的原始字节。 */
    public static SignedHeaders sign(String secret, String clientId,
                                     String method, String pathAndQuery, byte[] body) {
        if (secret == null || secret.isBlank()) {
            throw new IllegalStateException("AI_CONTRACT_SHARED_SECRET 未配置，无法签名调用 AI 服务。");
        }
        String timestamp = Long.toString(System.currentTimeMillis());
        String nonce = UUID.randomUUID().toString();
        String canonical = String.join("\n",
                "v1",
                clientId,
                timestamp,
                nonce,
                method.toUpperCase(Locale.ROOT),
                pathAndQuery,
                sha256Hex(body));
        return new SignedHeaders("v1", clientId, timestamp, nonce, hmacSha256Hex(secret, canonical));
    }

    private static String sha256Hex(byte[] data) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(data));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String hmacSha256Hex(String secret, String canonical) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            return HexFormat.of().formatHex(mac.doFinal(canonical.getBytes(StandardCharsets.UTF_8)));
        } catch (GeneralSecurityException e) {
            throw new IllegalStateException(e);
        }
    }
}
