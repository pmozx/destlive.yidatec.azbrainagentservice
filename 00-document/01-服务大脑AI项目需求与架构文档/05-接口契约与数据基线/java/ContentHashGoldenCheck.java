import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;

/**
 * content_hash 黄金样本自测程序。
 *
 * <p>对应《04-content_hash计算规则对齐确认单》第二节 R1–R7 与第四节 A–F 向量。
 * 只依赖 JDK（Java 8+），不需要 Jackson/Gson，避免序列化库默认行为带来的差异。
 *
 * <p>编译（源文件是 UTF-8，务必带 -encoding）：
 * <pre>
 *   javac -encoding UTF-8 ContentHashGoldenCheck.java
 * </pre>
 * 运行：
 * <pre>
 *   java ContentHashGoldenCheck
 * </pre>
 * 输出 ALL PASS 表示与 AI 侧口径字节级一致；任一组 FAILED 时按第四节比对中间串定位。
 */
public final class ContentHashGoldenCheck {

    /**
     * 参与摘要的切片投影：只有 R1 规定的 5 个字段。
     *
     * <p>调用方实体里的 chunk_id / source_type / 任何信封字段都不要传进来 —— 它们不参与摘要。
     * 字段为 null 表示「缺省」，序列化为 JSON null（R3/R4）。
     */
    public static final class Chunk {
        public final Integer seq;
        public final String heading;
        public final String content;
        public final Integer pageFrom;
        public final Integer pageTo;

        public Chunk(Integer seq, String heading, String content, Integer pageFrom, Integer pageTo) {
            this.seq = seq;
            this.heading = heading;
            this.content = content;
            this.pageFrom = pageFrom;
            this.pageTo = pageTo;
        }
    }

    /**
     * 按 R1–R7 计算整包摘要。
     *
     * @param chunks 本次完整切片集合；顺序无所谓，内部按 seq 升序
     * @return 形如 {@code sha256:<64位小写十六进制>}，定长 71 字符
     */
    public static String canonicalContentHash(List<Chunk> chunks) {
        List<Chunk> ordered = new ArrayList<Chunk>(chunks);
        ordered.sort(Comparator.comparingInt(c -> c.seq));

        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < ordered.size(); i++) {
            if (i > 0) {
                sb.append(',');
            }
            Chunk c = ordered.get(i);
            // 键必须按字典序：content, heading, page_from, page_to, seq（等价 Python sort_keys=True）
            sb.append("{\"content\":").append(jsonString(c.content))
              .append(",\"heading\":").append(jsonString(c.heading))
              .append(",\"page_from\":").append(jsonNumber(c.pageFrom))
              .append(",\"page_to\":").append(jsonNumber(c.pageTo))
              .append(",\"seq\":").append(jsonNumber(c.seq))
              .append('}');
        }
        sb.append(']');
        return "sha256:" + sha256Hex(sb.toString());
    }

    /** 整数或 null；不要用 double/BigDecimal，否则会输出 1.0。 */
    private static String jsonNumber(Integer value) {
        return value == null ? "null" : value.toString();
    }

    /**
     * 字符串序列化：转义规则对齐 Python json.dumps(ensure_ascii=False)。
     *
     * <p>只转义 {@code "}、{@code \} 与 0x20 以下的控制字符；中文、emoji、{@code <>&/} 一律原样。
     */
    private static String jsonString(String value) {
        if (value == null) {
            return "null";
        }
        StringBuilder sb = new StringBuilder(value.length() + 2);
        sb.append('"');
        for (int i = 0; i < value.length(); i++) {
            char ch = value.charAt(i);
            switch (ch) {
                case '"':
                    sb.append("\\\"");
                    break;
                case '\\':
                    sb.append("\\\\");
                    break;
                case '\b':
                    sb.append("\\b");
                    break;
                case '\f':
                    sb.append("\\f");
                    break;
                case '\n':
                    sb.append("\\n");
                    break;
                case '\r':
                    sb.append("\\r");
                    break;
                case '\t':
                    sb.append("\\t");
                    break;
                default:
                    if (ch < 0x20) {
                        sb.append(String.format(Locale.ROOT, "\\u%04x", (int) ch));
                    } else {
                        sb.append(ch);
                    }
            }
        }
        return sb.append('"').toString();
    }

    private static String sha256Hex(String text) {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest(text.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(bytes.length * 2);
            for (byte b : bytes) {
                hex.append(String.format(Locale.ROOT, "%02x", b & 0xff));
            }
            return hex.toString();
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("JVM 不支持 SHA-256", e);
        }
    }

    private static boolean check(String name, List<Chunk> chunks, String expected) {
        String actual = canonicalContentHash(chunks);
        boolean pass = expected.equals(actual);
        System.out.println((pass ? "[PASS] " : "[FAIL] ") + name);
        System.out.println("       expected = " + expected);
        System.out.println("       actual   = " + actual);
        return pass;
    }

    public static void main(String[] args) {
        boolean ok = true;

        // A 契约示例最小集
        ok &= check(
                "A 契约示例最小集",
                Arrays.asList(new Chunk(1, "VPN 申请流程", "在服务台提交 VPN 申请，由负责人审核后开通账号。", 1, 1)),
                "sha256:eb974d9b9de62497d78e898054174a52ae6bb75e269d60aa851c216b328284a7");

        // B 只传必填字段：heading / page_from / page_to 为 null
        ok &= check(
                "B 只传必填字段（null 填充，不省略键）",
                Arrays.asList(new Chunk(1, null, "重置密码：在自助门户提交工单，5 分钟内生效。", null, null)),
                "sha256:005f0e403239f714c1fb922acdda1e213035c786fb7329ea6f51bf2077bce621");

        // C 输入顺序颠倒：seq=2 在前，结果必须与升序一致
        ok &= check(
                "C 输入顺序颠倒（按 seq 排序）",
                Arrays.asList(
                        new Chunk(2, "二", "第二段。", 2, 2),
                        new Chunk(1, "一", "第一段。", 1, 1)),
                "sha256:cb2924599b01161989d789329d8fc18df9fe7bfc4a5679cc9ed0a0357df88b57");

        // D 显式 null 与缺省等价（本实现里两者都是 null 入参）
        ok &= check(
                "D 显式 null 与缺省等价",
                Arrays.asList(new Chunk(1, null, "无小标题正文。", null, null)),
                "sha256:05d4ef3491dfa2b1ed471a964dcd26ef3869cefd1e286c7860171b23af3d3546");

        // E chunk_id 不参与摘要：Chunk 不含 id 字段，带 id 的实体只投影 5 个字段（结果应等于 A）
        ok &= check(
                "E chunk_id 不参与摘要（与 A 同值）",
                Arrays.asList(new Chunk(1, "VPN 申请流程", "在服务台提交 VPN 申请，由负责人审核后开通账号。", 1, 1)),
                "sha256:eb974d9b9de62497d78e898054174a52ae6bb75e269d60aa851c216b328284a7");

        // F 空集合：03.1/03.3 请求本身不接受空 chunks（400），此值仅供规则完备性自测
        ok &= check(
                "F 空集合（仅规则自测）",
                Collections.<Chunk>emptyList(),
                "sha256:4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945");

        System.out.println(ok ? "ALL PASS" : "FAILED");
        if (!ok) {
            System.exit(1);
        }
    }

    private ContentHashGoldenCheck() {
    }
}
