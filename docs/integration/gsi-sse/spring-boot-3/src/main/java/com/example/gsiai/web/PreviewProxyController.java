package com.example.gsiai.web;

import com.example.gsiai.client.AiChatClient;
import com.example.gsiai.config.AiContractProperties;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * 引用原文预览代理：浏览器请求 GSI 自己的路由，BFF 注入 user_id 并透传 Range。
 *
 * <p>AI 的 preview 接口是管理端路由、不走 HMAC；授权完全由 user_id 决定，
 * 所以 user_id 必须取登录态，不能来自前端参数。</p>
 */
@RestController
public class PreviewProxyController {

    private final AiChatClient ai;
    private final AiContractProperties props;

    public PreviewProxyController(AiChatClient ai, AiContractProperties props) {
        this.ai = ai;
        this.props = props;
    }

    @GetMapping("/api/kb/documents/{publicationId}/preview")
    public ResponseEntity<byte[]> preview(
            @PathVariable String publicationId,
            @RequestParam(defaultValue = "1") int page,
            @RequestHeader(value = HttpHeaders.RANGE, required = false) String range) {
        return ai.preview(publicationId, props.demoUserId(), page, range);
    }
}
