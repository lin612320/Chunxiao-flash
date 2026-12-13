"""离线 RAG：纯 Python BM25 检索知识库，零外部依赖，断网可用。

知识库文档为 Markdown，按 --- 分段，每段作为独立检索单元。
检索结果作为「工具用法与处置 SOP」注入模型提示词，或直接展示给规则引擎。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

from .config import ROOT, get_config
from .logger import get_logger

log = get_logger()


def _tokenize(text: str) -> List[str]:
    """中英文混合分词：中文按字+二元词组，英文/数字按词。"""
    text = text.lower()
    tokens = re.findall(r"[a-z0-9_.-]+", text)
    zh = re.findall(r"[\u4e00-\u9fff]", text)
    tokens.extend(zh)
    tokens.extend("".join(pair) for pair in zip(zh, zh[1:]))
    return tokens


@dataclass
class Chunk:
    doc: str
    heading: str
    text: str
    tokens: List[str]


class BM25Index:
    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.chunks: List[Chunk] = []
        self.df: Dict[str, int] = {}
        self.avg_len = 0.0

    def build(self, kb_dir: Path) -> int:
        self.chunks = []
        if not kb_dir.exists():
            return 0
        for path in sorted(kb_dir.glob("*.md")):
            content = path.read_text(encoding="utf-8", errors="replace")
            sections = re.split(r"\n(?=#{1,3} )", content)
            for sec in sections:
                if not sec.strip():
                    continue
                lines = sec.splitlines()
                heading = lines[0].lstrip("# ").strip() if lines else path.stem
                text = sec.strip()
                toks = _tokenize(text)
                if len(toks) < 4:
                    continue
                self.chunks.append(Chunk(path.stem, heading, text, toks))
        self._compute_stats()
        log.info("rag.index_built", chunks=len(self.chunks))
        return len(self.chunks)

    def _compute_stats(self) -> None:
        self.df = {}
        total = 0
        for chunk in self.chunks:
            total += len(chunk.tokens)
            for term in set(chunk.tokens):
                self.df[term] = self.df.get(term, 0) + 1
        self.avg_len = total / len(self.chunks) if self.chunks else 0.0

    def search(self, query: str, top_k: int = 4, min_score: float = 0.12) -> List[Tuple[Chunk, float]]:
        if not self.chunks:
            return []
        qtokens = _tokenize(query)
        if not qtokens:
            return []
        n = len(self.chunks)
        scores: List[Tuple[Chunk, float]] = []
        for chunk in self.chunks:
            tf: Dict[str, int] = {}
            for t in chunk.tokens:
                tf[t] = tf.get(t, 0) + 1
            dl = len(chunk.tokens)
            score = 0.0
            for term in qtokens:
                if term not in tf:
                    continue
                df = self.df.get(term, 0)
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                freq = tf[term]
                denom = freq + self.k1 * (1 - self.b + self.b * dl / (self.avg_len or 1))
                score += idf * (freq * (self.k1 + 1)) / denom
            if score > 0:
                scores.append((chunk, score))
        scores.sort(key=lambda x: x[1], reverse=True)
        return [(c, s) for c, s in scores[:top_k] if s >= min_score]


_index: BM25Index | None = None


def get_index() -> BM25Index:
    global _index
    if _index is None:
        cfg = get_config()
        _index = BM25Index(cfg.get("rag.bm25_k1", 1.5), cfg.get("rag.bm25_b", 0.75))
        _index.build(ROOT / cfg.get("rag.kb_dir", "kb"))
    return _index


def retrieve(query: str) -> List[Dict[str, str]]:
    """返回检索到的知识片段，供提示词注入或界面展示。"""
    cfg = get_config()
    if not cfg.get("rag.enabled", True):
        return []
    results = get_index().search(
        query,
        top_k=cfg.get("rag.top_k", 4),
        min_score=cfg.get("rag.min_score", 0.12),
    )
    return [{"source": f"{c.doc}#{c.heading}", "text": c.text, "score": round(s, 3)} for c, s in results]
