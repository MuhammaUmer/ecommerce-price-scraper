from typing import Any, Dict, List, Tuple


class PriceComparisonEngine:
    """
    Compares matched product prices strictly when both prices are positive
    and denominated in identical explicit currencies. Never assumes exchange rates.
    """

    COMPETITOR_CHEAPER = "Competitor cheaper"
    CLIENT_CHEAPER = "Client cheaper"
    SAME_PRICE = "Same price"
    NOT_COMPARABLE = "Not comparable"
    PRICE_UNAVAILABLE = "Price unavailable"

    @staticmethod
    def _is_valid_positive_price(val: Any) -> bool:
        if val is None or isinstance(val, bool):
            return False
        try:
            num = float(val)
            return num > 0 and num == num
        except (TypeError, ValueError):
            return False

    @classmethod
    def compare_match(cls, match: Dict[str, Any]) -> Dict[str, Any]:
        c_price = match.get("client_price")
        m_price = match.get("competitor_price")
        c_curr = match.get("client_currency")
        m_curr = match.get("competitor_currency")

        c_curr_norm = str(c_curr).strip().upper() if c_curr else None
        m_curr_norm = str(m_curr).strip().upper() if m_curr else None

        abs_diff = None
        pct_diff = None
        currency = None
        note = ""

        if c_price is None or m_price is None:
            position = cls.PRICE_UNAVAILABLE
            note = "Missing displayed price on one or both stores."
        elif not cls._is_valid_positive_price(c_price) or not cls._is_valid_positive_price(m_price):
            position = cls.NOT_COMPARABLE
            note = "Zero or negative displayed price cannot be meaningfully compared."
        elif c_curr_norm and m_curr_norm and c_curr_norm != m_curr_norm:
            position = cls.NOT_COMPARABLE
            currency = f"{c_curr_norm} vs {m_curr_norm}"
            note = (
                f"Currency mismatch ({c_curr_norm} vs {m_curr_norm}); "
                "not converted without an explicit exchange rate."
            )
        elif (c_curr_norm and not m_curr_norm) or (m_curr_norm and not c_curr_norm):
            position = cls.NOT_COMPARABLE
            currency = c_curr_norm or m_curr_norm
            note = "Currency missing on one store; nominal comparison skipped to prevent error."
        elif c_curr_norm is None and m_curr_norm is None:
            position = cls.NOT_COMPARABLE
            note = "Currency unavailable on both stores; nominal comparison skipped."
        else:
            currency = c_curr_norm
            c_val = float(c_price)
            m_val = float(m_price)
            abs_diff = round(m_val - c_val, 2)
            pct_diff = round(((m_val - c_val) / c_val) * 100.0, 2)
            if abs(abs_diff) < 0.005:
                abs_diff = 0.0
                pct_diff = 0.0
                position = cls.SAME_PRICE
            elif abs_diff < 0:
                position = cls.COMPETITOR_CHEAPER
            else:
                position = cls.CLIENT_CHEAPER

        if position in (cls.COMPETITOR_CHEAPER, cls.CLIENT_CHEAPER, cls.SAME_PRICE):
            c_min = match.get("client_price_min")
            c_max = match.get("client_price_max")
            m_min = match.get("competitor_price_min")
            m_max = match.get("competitor_price_max")
            range_parts = []
            if c_min is not None and c_max is not None and c_min != c_max:
                range_parts.append(f"Client variants range {c_min:.2f}-{c_max:.2f}")
            if m_min is not None and m_max is not None and m_min != m_max:
                range_parts.append(f"Competitor variants range {m_min:.2f}-{m_max:.2f}")
            if range_parts:
                note = "Compared base/min variant prices (" + "; ".join(range_parts) + ")."

        return {
            "match_id": match.get("match_id"),
            "client_product_title": match.get("client_title"),
            "competitor_product_title": match.get("competitor_title"),
            "client_store": match.get("client_store_domain"),
            "competitor_store": match.get("competitor_store_domain"),
            "client_product_url": match.get("client_url"),
            "competitor_product_url": match.get("competitor_url"),
            "client_price": c_price,
            "competitor_price": m_price,
            "currency": currency,
            "client_compare_at_price": match.get("client_compare_at_price"),
            "competitor_compare_at_price": match.get("competitor_compare_at_price"),
            "client_price_min": match.get("client_price_min"),
            "client_price_max": match.get("client_price_max"),
            "competitor_price_min": match.get("competitor_price_min"),
            "competitor_price_max": match.get("competitor_price_max"),
            "absolute_price_diff": abs_diff,
            "percentage_price_diff": pct_diff,
            "price_position": position,
            "matching_classification": match.get("classification"),
            "matching_method": match.get("method"),
            "confidence": match.get("confidence"),
            "needs_human_review": match.get("needs_human_review", False),
            "note": note,
        }

    @classmethod
    def compare_all(
        cls, matches: List[Dict[str, Any]], include_possible: bool = False
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        counts = {
            "total_compared_matches": 0,
            "comparable_count": 0,
            "competitor_cheaper_count": 0,
            "client_cheaper_count": 0,
            "same_price_count": 0,
            "not_comparable_count": 0,
            "price_unavailable_count": 0,
            "avg_percentage_diff": None,
        }
        pct_diffs: List[float] = []

        for m in matches:
            cls_label = m.get("classification")
            if not include_possible and cls_label not in ("Exact Match", "Probable Match"):
                continue
            row = cls.compare_match(m)
            rows.append(row)
            counts["total_compared_matches"] += 1

            pos = row["price_position"]
            if pos == cls.COMPETITOR_CHEAPER:
                counts["comparable_count"] += 1
                counts["competitor_cheaper_count"] += 1
                if row["percentage_price_diff"] is not None:
                    pct_diffs.append(row["percentage_price_diff"])
            elif pos == cls.CLIENT_CHEAPER:
                counts["comparable_count"] += 1
                counts["client_cheaper_count"] += 1
                if row["percentage_price_diff"] is not None:
                    pct_diffs.append(row["percentage_price_diff"])
            elif pos == cls.SAME_PRICE:
                counts["comparable_count"] += 1
                counts["same_price_count"] += 1
                pct_diffs.append(0.0)
            elif pos == cls.NOT_COMPARABLE:
                counts["not_comparable_count"] += 1
            elif pos == cls.PRICE_UNAVAILABLE:
                counts["price_unavailable_count"] += 1

        if pct_diffs:
            counts["avg_percentage_diff"] = round(sum(pct_diffs) / len(pct_diffs), 2)

        return rows, counts
