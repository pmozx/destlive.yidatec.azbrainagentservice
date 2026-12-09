package com.example.gsiai.support;

/**
 * 上游一帧：正常帧带 event/id/data；幂等回放用 replayJson 承载 200 JSON 回执。
 */
public record AiFrame(String event, String id, String data, String replayJson) {

    public static AiFrame of(String event, String id, String data) {
        return new AiFrame(event, id, data, null);
    }

    public static AiFrame replay(String json) {
        return new AiFrame("replay", null, null, json);
    }

    public boolean isReplay() {
        return replayJson != null;
    }
}
