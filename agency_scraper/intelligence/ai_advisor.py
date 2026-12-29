"""AI smart advisor (PriceEye, 2026-11-26).

Uses the connected Google AI Studio key via the registered helper
~/workspace/custom-connectors/custom.google-ai-studio/bin/gemini.py
(model gemini-3-flash-preview). The key is NEVER in this file, in code,
in logs or in chat — the helper resolves the credential itself.

What the AI does here (and what it does NOT do):
- Explains WHY a matched / near-matched product is a smart add, in 1-2
  plain sentences, grounded ONLY in the real data passed to it (title,
  brand, price, category, competitor, similarity). The prompt forbids
  inventing sales, demand, revenue or stock figures.
- Predicts / suggests smart products for the client from the real
  Products To Add list, with a reason each.
- Helps search specialised products (via the deterministic
  cluster_scan.search_specialised; the AI only explains a result).

Failure contract:
- If a Gemini call fails (quota, network, model error), the caller gets a
  rule-based reason and the source label "rule-based, AI unavailable".
  An AI answer is NEVER invented.
- Answers are cached per product (keyed by title+brand+price+category)
  in a JSON file so a re-run does not re-call Gemini for the same product.
"""
import hashlib
import json
import logging
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

GEMINI_HELPER = Path.home() / "workspace" / "custom-connectors" / "custom.google-ai-studio" / "bin" / "gemini.py"
DEFAULT_MODEL = "gemini-3-flash-preview"
AI_SOURCE = "AI (Gemini gemini-3-flash-preview)"
FALLBACK_SOURCE = "rule-based, AI unavailable"

_SYSTEM_RULES = (
    "You are PriceEye, a product-intelligence assistant for a Shopify store owner. "
    "Answer in 1-2 plain sentences, in simple English. "
    "Use ONLY the product facts given in the prompt (title, brand, price, category, "
    "competitor, similarity). NEVER invent sales numbers, demand, revenue, stock levels, "
    "reviews, or ratings — public Shopify catalogue data has none of these. If you do "
    "not know something, say so. Do not claim a product is proven to sell well."
)


def _default_generate(prompt: str, model: str = DEFAULT_MODEL, timeout: int = 60) -> Optional[str]:
    """One Gemini call through the registered helper. Returns text or None."""
    try:
        proc = subprocess.run(
            [sys.executable, str(GEMINI_HELPER), "generate", "--model", model, "--prompt", prompt],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text:
        return None
    # The helper prints raw JSON when it cannot extract text.
    if text.startswith("{"):
        try:
            data = json.loads(text)
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception:
            return None
    return text or None


def _cache_key(payload: Dict[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class GeminiAdvisor:
    """AI advisor with a disk cache. `generate_fn` is injectable for tests."""

    def __init__(
        self,
        cache_path=None,
        generate_fn: Optional[Callable[[str], Optional[str]]] = None,
        model: str = DEFAULT_MODEL,
        retry_delays=(10, 30),
    ):
        self.cache_path = Path(cache_path) if cache_path else None
        self.generate_fn = generate_fn or (lambda prompt: _default_generate(prompt, model=model))
        self.model = model
        # Retry delays between Gemini attempts. The free tier rate-limits
        # bursts (HTTP 429) — the demo hit it after ~20 rapid calls — so a
        # failed call is retried after a pause instead of giving up at once.
        # Tests pass retry_delays=(0, 0) to keep the suite fast.
        self.retry_delays = tuple(retry_delays)
        self._cache: Dict[str, str] = {}
        if self.cache_path and self.cache_path.exists():
            try:
                self._cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except Exception:
                self._cache = {}

    def _save_cache(self) -> None:
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(
                json.dumps(self._cache, ensure_ascii=False, indent=1), encoding="utf-8"
            )
        except Exception:
            pass

    def ask(self, cache_payload: Dict[str, Any], prompt: str) -> Tuple[Optional[str], str]:
        """Return (answer, source). Cached answers return source AI (cached).
        A failed call (including HTTP 429 rate-limiting) is retried after
        the configured delays before falling back."""
        key = _cache_key(cache_payload)
        if key in self._cache:
            return self._cache[key], f"{AI_SOURCE} (cached)"
        answer = None
        for attempt in range(len(self.retry_delays) + 1):
            try:
                answer = self.generate_fn(prompt)
            except Exception:
                answer = None
            if answer:
                break
            if attempt < len(self.retry_delays):
                delay = self.retry_delays[attempt]
                logger.warning(
                    "Gemini call failed (attempt %d/%d); retrying in %ss.",
                    attempt + 1, len(self.retry_delays) + 1, delay,
                )
                if delay:
                    time.sleep(delay)
        if not answer:
            return None, FALLBACK_SOURCE
        answer = answer.strip()[:2000]
        self._cache[key] = answer
        self._save_cache()
        return answer, AI_SOURCE

    # -- per-product advice -------------------------------------------------
    def advise_row(self, row: Dict[str, Any]) -> Tuple[str, str]:
        """1-2 sentence AI explanation for one cluster-scan row. Falls back
        to the row's own rule-based reason when Gemini is unavailable."""
        payload = {
            "kind": "cluster_row",
            "type": row.get("row_type"),
            "classification": row.get("classification"),
            "client_title": row.get("client_title"),
            "competitor_title": row.get("competitor_title"),
            "brand": row.get("brand"),
            "category": row.get("canonical_category"),
            "client_price": row.get("client_price"),
            "competitor_price": row.get("competitor_price"),
            "similarity": row.get("similarity"),
            "recommendation": row.get("recommendation"),
        }
        prompt = (
            _SYSTEM_RULES + "\n\nProduct facts:\n"
            f"- Type: {row.get('row_type')} ({row.get('classification')})\n"
            f"- Client product: {row.get('client_title')}\n"
            f"- Competitor product: {row.get('competitor_title')} "
            f"from {row.get('competitor_store')}\n"
            f"- Brand: {row.get('brand')} | Category: {row.get('canonical_category')}\n"
            f"- Client price: {row.get('client_price')} USD | "
            f"Competitor price: {row.get('competitor_price')} USD\n"
            f"- Similarity: {row.get('similarity')} | Rule-based recommendation: "
            f"{row.get('recommendation')} — {row.get('recommendation_reason')}\n"
            "Question: in 1-2 sentences, why is this a smart (or not smart) product "
            "decision for the client? Do not invent sales or demand numbers."
        )
        answer, source = self.ask(payload, prompt)
        if answer:
            return " ".join(str(answer).split())[:600], source
        return row.get("recommendation_reason") or "See the rule-based recommendation.", FALLBACK_SOURCE

    def advise_product(self, advice_row: Dict[str, Any]) -> Tuple[str, str]:
        """AI advice for one Products To Add row (same contract as advise_row)."""
        payload = {
            "kind": "products_to_add",
            "title": advice_row.get("product_title"),
            "brand": advice_row.get("brand"),
            "category": advice_row.get("canonical_category"),
            "price": advice_row.get("price_usd"),
            "tier": advice_row.get("tier_label"),
            "competitors": advice_row.get("competitor_stores"),
        }
        prompt = (
            _SYSTEM_RULES + "\n\nProduct facts:\n"
            f"- Product: {advice_row.get('product_title')} by {advice_row.get('brand')}\n"
            f"- Category: {advice_row.get('canonical_category')} | "
            f"Price: {advice_row.get('price_usd')} USD\n"
            f"- Sold by competitor(s): {advice_row.get('competitor_stores')} | "
            f"Ranking: {advice_row.get('tier_label')}\n"
            f"- Why ranked so: {advice_row.get('why_recommended')}\n"
            "Question: in 1-2 sentences, why should (or should not) the client add "
            "this product? Do not invent sales or demand numbers."
        )
        answer, source = self.ask(payload, prompt)
        if answer:
            return " ".join(str(answer).split())[:600], source
        return advice_row.get("why_recommended") or "", FALLBACK_SOURCE

    # -- smart-product prediction -------------------------------------------
    def predict_smart_products(self, advice_rows, top_n: int = 5) -> List[Dict[str, Any]]:
        """Pick the smartest products to add from the real Products To Add
        list. One Gemini call over the top candidates; falls back to the
        rule-based tier order when Gemini is unavailable."""
        candidates = list(advice_rows or [])[:20]
        if not candidates:
            return []
        listing = "\n".join(
            f"{i + 1}. {r.get('product_title')} — {r.get('brand')} — "
            f"{r.get('price_usd')} USD — {r.get('canonical_category')} — "
            f"{r.get('tier_label')} — sold by {r.get('competitor_stores')}"
            for i, r in enumerate(candidates)
        )
        payload = {"kind": "predict_smart", "titles": [r.get("product_title") for r in candidates]}
        prompt = (
            _SYSTEM_RULES + "\n\nCandidate products the client's competitors sell "
            "but the client does not (ranked by cross-competitor evidence, NOT by sales):\n"
            f"{listing}\n\n"
            f"Question: pick the {top_n} smartest products for the client to add next, "
            "and give ONE short reason each, using only the facts above. Reply as "
            "numbered lines 'N. <exact product title> — <reason>'. Do not invent "
            "sales, demand or revenue numbers, and do not add products not in the list."
        )
        answer, source = self.ask(payload, prompt)
        if answer:
            picks = _parse_picks(answer, candidates)
            if picks:
                return picks
        # Fallback: rule-based tier order, labelled honestly.
        return [
            {
                "product_title": r.get("product_title"),
                "brand": r.get("brand"),
                "price_usd": r.get("price_usd"),
                "canonical_category": r.get("canonical_category"),
                "reason": r.get("why_recommended") or "",
                "source": FALLBACK_SOURCE,
            }
            for r in candidates[:top_n]
        ]


def _parse_picks(answer: str, candidates) -> List[Dict[str, Any]]:
    """Match Gemini's numbered picks back to the real candidate rows by title."""
    by_title = {
        (r.get("product_title") or "").strip().lower(): r for r in candidates
    }
    picks: List[Dict[str, Any]] = []
    for line in answer.splitlines():
        line = line.strip()
        if not line or line[0] not in "123456789":
            continue
        body = line.split(".", 1)[-1].strip()
        title_part, _, reason = body.partition("—")
        title_part = title_part.strip()
        if not title_part:
            continue
        row = by_title.get(title_part.lower())
        if row is None:
            # Try a "title is contained in the line" match.
            for key, cand in by_title.items():
                if key and key in body.lower():
                    row = cand
                    break
        if row is None:
            continue
        picks.append(
            {
                "product_title": row.get("product_title"),
                "brand": row.get("brand"),
                "price_usd": row.get("price_usd"),
                "canonical_category": row.get("canonical_category"),
                "reason": (reason or "").strip() or (row.get("why_recommended") or ""),
                "source": AI_SOURCE,
            }
        )
    # De-duplicate, keep order.
    seen = set()
    out = []
    for p in picks:
        key = (p["product_title"] or "").lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out
