package com.example.gsiai.web;

/**
 * 一次前端提问在 BFF 侧的标识：operationId 给前端（recover 用），
 * requestId 是 AI 契约的幂等键（不暴露给浏览器）。
 */
public record ChatOperation(String operationId, String requestId, String sessionId, String userId) {
}
