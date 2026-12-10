"""Intelligence engines for AI Research analysis.

The papers travel as plain dictionaries, the shape the dashboard's ArXiv tab
loads from ``data/``: no model of ``src/models`` sits between the engines and
their readers.
"""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from src.exceptions.base import error_text
from src.intelligence.llm_client import LLMClient, get_llm_client
from src.utils.logging import get_logger

logger = get_logger(__name__)


class ImplementationComplexity(StrEnum):
    """Implementation complexity levels, as the trend analysis reports them."""

    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"
    VERY_HIGH = "Very High"


# Pydantic models for structured LLM extraction
class PaperAnalysis(BaseModel):
    trend_score: float = Field(description="Relevance score 0.0 to 1.0 based on latest AI trends")
    complexity: ImplementationComplexity = Field(description="Estimated implementation complexity")
    key_innovations: list[str] = Field(description="List of 3-5 key technical innovations")
    summary: str = Field(description="Concise technical summary for a developer")
    reasoning: str = Field(description="Brief reasoning for the trend score")


class AITrendDetector:
    """Detects trends in AI research papers using Hybrid (Heuristic + LLM) approach."""

    def __init__(self):
        self.llm_client: LLMClient = get_llm_client()

    def analyze_trend(self, paper: dict[str, Any]) -> float:
        """Calculate the trend score of one paper (0.0-1.0 scale).

        Hybrid Logic:
        1. Base heuristic score (keyword match).
        2. If the heuristic score is worth it, use the LLM for deep analysis.
        3. Else, return the heuristic score (save cost).
        """
        return self._analyze_one(paper)["score"]

    def analyze_papers(self, papers: list[dict[str, Any]], limit: int = 10) -> list[dict[str, Any]]:
        """Score up to ``limit`` papers, best first.

        Each result carries the score, the paper's title and link, and the LLM
        analysis fields when the LLM answered (``llm_analyzed`` says which):
        a paper below the cost gate, or one whose analysis the client could not
        give, keeps its heuristic score alone.

        Args:
            papers: Paper dictionaries as the dashboard loads them (``title``,
                ``summary``, ``link``/``id`` and optionally ``primary_domain``).
            limit: At most this many papers are analyzed.

        Returns:
            One dictionary per analyzed paper, sorted by score, highest first.
        """
        results = [self._analyze_one(paper) for paper in papers[:limit]]
        return sorted(results, key=lambda result: result["score"], reverse=True)

    def _analyze_one(self, paper: dict[str, Any]) -> dict[str, Any]:
        """One paper's result row: its score and its LLM analysis, when there was one."""
        heuristic_score = self._heuristic_score(paper)

        analysis: PaperAnalysis | None = None
        # Cost gate: only potentially relevant papers go to the LLM
        if heuristic_score >= 0.3:
            try:
                analysis = self._get_llm_analysis(paper)
            except Exception as e:
                logger.warning(f"LLM analysis failed: {error_text(e)}")

        score = (analysis.trend_score * 0.7) + (heuristic_score * 0.3) if analysis else heuristic_score
        return {
            "title": str(paper.get("title") or "").strip() or "Sin título",
            "url": paper.get("link") or paper.get("id"),
            "score": round(score, 3),
            "summary": analysis.summary if analysis else None,
            "key_innovations": list(analysis.key_innovations) if analysis else [],
            "complexity": analysis.complexity.value if analysis else None,
            "reasoning": analysis.reasoning if analysis else None,
            "llm_analyzed": analysis is not None,
        }

    def _heuristic_score(self, paper: dict[str, Any]) -> float:
        """Original heuristic logic."""
        score = 0.5
        title_lower = str(paper.get("title") or "").lower()
        hot_keywords = ["transformer", "diffusion", "llm", "generative", "foundation model", "agent", "rag", "reasoning"]

        for kw in hot_keywords:
            if kw in title_lower:
                score += 0.1
        return min(1.0, score)

    def _get_llm_analysis(self, paper: dict[str, Any]) -> PaperAnalysis | None:
        """Call LLM to analyze paper."""
        prompt = (
            "Analyze this AI research paper. "
            "Determine its relevance to current bleeding-edge AI trends (Agents, multimodal, reasoning, efficiency). "
            "Score 0.0 (irrelevant/dated) to 1.0 (breakthrough/must-read). "
            "Estimate implementation complexity for a single engineer."
        )
        content = f"Title: {paper.get('title') or ''}\nAbstract: {paper.get('summary') or ''}\nDomain: {paper.get('primary_domain') or ''}"

        return self.llm_client.extract_structured_data(content, PaperAnalysis, prompt)


class ImplementationComplexityScorer:
    """Scores implementation complexity."""

    def score_complexity(self, paper: dict[str, Any]) -> ImplementationComplexity:
        """Calculate complexity level."""
        # Check if code is available (Strongest signal)
        if paper.get("code_url"):
            return ImplementationComplexity.LOW

        # Fallback to simple heuristic if LLM analysis wasn't cached/done
        # (In a real scenario, we'd reuse the LLM result from TrendDetector if available)

        # Simple heuristic
        domain = str(paper.get("primary_domain") or "").lower()
        if "theory" in domain or "math" in domain:
            return ImplementationComplexity.VERY_HIGH

        return ImplementationComplexity.HIGH


class ResearchOpportunityAnalyzer:
    """Identifies implementation opportunities."""

    def identify_opportunities(self, paper: dict[str, Any]) -> list[str]:
        """Identify potential opportunities."""
        opportunities = []
        trend_score = float(paper.get("trend_score") or 0.0)

        if paper.get("complexity") == ImplementationComplexity.LOW.value and trend_score > 0.7:
            opportunities.append("Quick Implementation Candidate")

        if not paper.get("code_url") and trend_score > 0.8:
            opportunities.append("High-Value Open Source Implementation Gap")

        return opportunities
