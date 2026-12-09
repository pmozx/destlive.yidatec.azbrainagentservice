package com.example.gsiai.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * AI 契约接入配置。全部来自环境变量/配置文件，样例不硬编码任何密钥。
 */
@ConfigurationProperties(prefix = "ai.contract")
public record AiContractProperties(
        String baseUrl,
        String clientId,
        String sharedSecret,
        String tenantId,
        String demoUserId,
        String promptText
) {
}
