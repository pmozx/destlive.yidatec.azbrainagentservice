package com.example.gsiai.support;

/**
 * 首帧前失败：上游返回非 200 JSON（400/401/404/409/503）。由控制器转成 error 帧。
 */
public class AiUpstreamException extends RuntimeException {

    private final int status;
    private final String body;

    public AiUpstreamException(int status, String body) {
        super("AI upstream error " + status + ": " + body);
        this.status = status;
        this.body = body;
    }

    public int status() {
        return status;
    }

    public String body() {
        return body;
    }
}
