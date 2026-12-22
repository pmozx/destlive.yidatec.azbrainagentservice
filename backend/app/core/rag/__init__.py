"""RAG 核心能力：解析 → 分片 → 向量化 → 向量入库。

分层约定：
- ``parsers`` / ``mineru``：文件解析与可插拔解析器；
- ``chunker``：Markdown 结构感知切片与向量化拼接口径（本系统分片口径的唯一实现，后续持续演进）；
- ``pipeline``：编排（同步解析与分片走线程池，向量化走共享客户端），并承担向量维度的落库前强校验
  （``validate_embedding``）。向量只落在业务分片表 ``sbp_ai_kb_chunk.embedding``，
  不另设通用向量层——两套并存会写同一份数据的两份副本；
- 页码定位仍在 ``app.utils``（``page_locator``）：它不承担切片策略，只把版面块换成页码。
"""

from .chunker import ChunkParams, TextChunk, chunk_params, count_tokens, embedding_text, split_text
from .pipeline import (
    ChunkedDocument,
    PipelineResult,
    STAGE_CHUNK,
    STAGE_EMBED,
    STAGE_PARSE,
    STAGE_WRITE,
    build_embedding_rows,
    embed_chunks,
    parse_and_chunk,
    process_document,
    validate_embedding,
)
from .parsers import (
    DocumentParser,
    HtmlTextParser,
    ParsedDocument,
    ParsedImage,
    ParsedPage,
    PlainTextParser,
    parse_document,
    register_parser,
    registered_parser_names,
    supported_suffixes,
)

__all__ = [
    "ChunkedDocument",
    "ChunkParams",
    "DocumentParser",
    "HtmlTextParser",
    "ParsedDocument",
    "ParsedImage",
    "ParsedPage",
    "PipelineResult",
    "PlainTextParser",
    "STAGE_CHUNK",
    "STAGE_EMBED",
    "STAGE_PARSE",
    "STAGE_WRITE",
    "TextChunk",
    "build_embedding_rows",
    "chunk_params",
    "count_tokens",
    "embed_chunks",
    "embedding_text",
    "parse_and_chunk",
    "parse_document",
    "process_document",
    "register_parser",
    "registered_parser_names",
    "split_text",
    "supported_suffixes",
    "validate_embedding",
]
