from difflib import SequenceMatcher
import re
from typing import Any, Dict, List, Optional, Tuple


STOP_WORDS = {"the", "a", "an", "and", "or", "for", "with", "of", "in", "on", "by"}

COLOR_TERMS = {
    "black",
    "white",
    "red",
    "blue",
    "green",
    "navy",
    "grey",
    "gray",
    "brown",
    "pink",
    "purple",
    "orange",
    "yellow",
    "olive",
    "beige",
    "tan",
    "cream",
    "silver",
    "gold",
    "charcoal",
    "ivory",
    "teal",
    "coral",
    "maroon",
    "khaki",
}

SIZE_TERMS = {
    "xxs",
    "xs",
    "small",
    "medium",
    "large",
    "xl",
    "xxl",
    "xxxl",
    "2xl",
    "3xl",
    "mini",
    "tall",
    "petite",
}

GARMENT_TYPE_TERMS = {
    "hat",
    "cap",
    "beanie",
    "shirt",
    "tshirt",
    "tee",
    "hoodie",
    "sweatshirt",
    "sweater",
    "jacket",
    "puffer",
    "coat",
    "vest",
    "pants",
    "shorts",
    "leggings",
    "dress",
    "skirt",
    "jumpsuit",
    "shoe",
    "shoes",
    "sneaker",
    "sneakers",
    "boot",
    "boots",
    "sandal",
    "sandals",
    "sock",
    "socks",
    "bag",
    "backpack",
    "tote",
    "bottle",
    "mug",
    "tumbler",
    "thong",
    "brief",
    "underwear",
    "serum",
    "cream",
    "lotion",
    "cleanser",
    "moisturizer",
    "toner",
    "lipstick",
    "mascara",
    "foundation",
    "perfume",
    "candle",
    "shampoo",
    "conditioner",
    "charger",
    "cable",
    "keyboard",
    "mouse",
    "headphones",
    "earbuds",
    "tent",
    "sleeping",
    "toolkit",
    "wallet",
    "belt",
    "scarf",
    "gloves",
}

CATEGORY_DOMAIN_KEYWORDS = {
    "cosmetics_beauty": {
        "cosmetic", "cosmetics", "beauty", "skincare", "skin care", "makeup",
        "serum", "lotion", "cleanser", "moisturizer", "fragrance", "perfume",
        "haircare", "hair care", "lip", "lipstick", "mascara", "body care",
    },
    "apparel": {
        "apparel", "clothing", "shirt", "shirts", "tees", "t-shirts", "tops",
        "bottoms", "outerwear", "jacket", "jackets", "fleece", "hoodie",
        "sweaters", "sweatshirts", "dresses", "skirts", "pants", "shorts",
        "denim", "loungewear", "activewear", "sportswear", "swim", "trunks",
        "mens", "womens", "henleys", "jumpsuits", "underwear", "socks",
        "knitwear",
    },
    "footwear": {
        "footwear", "shoe", "shoes", "sneaker", "sneakers", "boot", "boots",
        "sandal", "sandals", "slippers", "trail running",
    },
    "accessories_bags": {
        "accessories", "bag", "bags", "backpack", "backpacks", "packs",
        "tote", "duffel", "luggage", "travel", "headwear", "hats", "caps",
        "beanies", "wallet", "belt", "belts", "scarf", "scarves",
    },
    "electronics": {
        "electronics", "audio", "headphones", "earbuds", "speaker", "charger",
        "cable", "tech", "laptop", "phone case", "camera", "gadget",
    },
    "home_kitchen": {
        "home", "kitchen", "bedding", "cookware", "drinkware", "furniture",
        "decor", "candle", "candles", "towel", "blanket",
    },
    "food_beverage": {
        "food", "beverage", "beverages", "coffee", "tea", "snacks",
        "chocolate", "supplement", "supplements", "nutrition", "protein",
    },
    "pets": {
        "pet", "pets", "dog", "cat", "collar", "leash", "treats",
    },
    "equipment_gear": {
        "equipment", "gear", "camping", "tent", "tents", "climbing",
        "bicycle", "bike", "replacement", "toolkit", "sleeve",
    },
}

# Pairs of domains that are related enough to compare when titles/SKUs agree closely
COMPATIBLE_DOMAIN_GROUPS = (
    {"apparel", "accessories_bags", "footwear"},
    {"accessories_bags", "equipment_gear"},
)


class ProductMatchingEngine:
    """
    Conservative, evidence-based cross-store product matching engine.
    Avoids false exact matches when models, brands, sizes, or product types conflict.
    """

    EXACT = "Exact Match"
    PROBABLE = "Probable Match"
    POSSIBLE = "Possible Match"
    UNMATCHED = "Unmatched"

    def __init__(
        self,
        probable_threshold: float = 0.80,
        possible_threshold: float = 0.64,
    ):
        self.probable_threshold = probable_threshold
        self.possible_threshold = possible_threshold

    @staticmethod
    def normalize_text(value: Optional[str]) -> str:
        if not value:
            return ""
        text = str(value).lower().strip()
        text = text.replace("&", " and ")
        text = text.replace("t-shirt", "tshirt").replace("t shirt", "tshirt")
        # Normalize common separators while preserving alphanumeric & decimals
        text = re.sub(r"[-/|_,:;+]+", " ", text)
        text = re.sub(r"[^\w\s.]", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text

    @classmethod
    def normalize_brand(cls, vendor: Optional[str]) -> str:
        norm = cls.normalize_text(vendor)
        if not norm:
            return ""
        for suffix in (" inc", " llc", " ltd", " co", " official", " store"):
            if norm.endswith(suffix):
                norm = norm[: -len(suffix)].strip()
        return norm

    @classmethod
    def normalize_sku(cls, sku: Optional[str]) -> str:
        if not sku:
            return ""
        raw = re.sub(r"[\s\-_]+", "", str(sku).strip().upper())
        if len(raw) < 3 or raw in {"NA", "NONE", "NULL", "SKU", "000"}:
            return ""
        return raw

    @classmethod
    def normalize_gtin(cls, gtin: Optional[str]) -> str:
        if not gtin:
            return ""
        raw = re.sub(r"[\s\-]+", "", str(gtin).strip())
        if len(raw) >= 8 and raw.isalnum():
            return raw.upper()
        return ""

    @classmethod
    def normalize_category_domain(cls, category: Optional[str]) -> str:
        norm = cls.normalize_text(category)
        if not norm:
            return ""
        tokens = set(norm.split())
        best_domain = ""
        best_hits = 0
        for domain, keywords in CATEGORY_DOMAIN_KEYWORDS.items():
            hits = 0
            for kw in keywords:
                if " " in kw:
                    if kw in norm:
                        hits += 2
                elif kw in tokens:
                    hits += 1
            if hits > best_hits:
                best_hits = hits
                best_domain = domain
        return best_domain

    @classmethod
    def check_category_compatibility(
        cls,
        cat_c: Optional[str],
        cat_m: Optional[str],
        dom_c: Optional[str] = None,
        dom_m: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Determine whether two categories are compatible.
        Returns (has_conflict, relation_label).
        """
        norm_c = cls.normalize_text(cat_c)
        norm_m = cls.normalize_text(cat_m)
        if not norm_c or not norm_m:
            return False, "Unknown (missing category)"
        if norm_c == norm_m:
            return False, "Exact Category Match"

        d_c = dom_c if dom_c is not None else cls.normalize_category_domain(cat_c)
        d_m = dom_m if dom_m is not None else cls.normalize_category_domain(cat_m)

        if d_c and d_m:
            if d_c == d_m:
                return False, f"Compatible Domain ({d_c})"
            for grp in COMPATIBLE_DOMAIN_GROUPS:
                if d_c in grp and d_m in grp:
                    return False, f"Adjacent Domains ({d_c} / {d_m})"
            return True, f"Incompatible Categories ({cat_c} [{d_c}] vs {cat_m} [{d_m}])"

        return False, "Unclassified Categories (Review)"

    @classmethod
    def extract_matching_features(cls, prod: Dict[str, Any]) -> Dict[str, Any]:
        norm_title = cls.normalize_text(prod.get("title") or prod.get("product_name"))
        raw_tokens = [t for t in norm_title.split() if t and t not in STOP_WORDS]
        token_set = set(raw_tokens)

        numeric_model_tokens = set(
            re.findall(r"\b(?:v?\d+(?:\.\d+)?(?:oz|ml|l|g|kg|lb|lbs|pack|pk|in|cm|mm)?)\b", norm_title)
        )
        color_tokens = token_set & COLOR_TERMS
        size_tokens = token_set & SIZE_TERMS
        type_tokens = token_set & GARMENT_TYPE_TERMS

        gtins = set()
        top_gtin = cls.normalize_gtin(prod.get("gtin"))
        if top_gtin:
            gtins.add(top_gtin)
        skus = set()
        top_sku = cls.normalize_sku(prod.get("sku"))
        if top_sku:
            skus.add(top_sku)

        for var in prod.get("variants") or []:
            if isinstance(var, dict):
                vg = cls.normalize_gtin(var.get("barcode") or var.get("gtin"))
                if vg:
                    gtins.add(vg)
                vs = cls.normalize_sku(var.get("sku"))
                if vs:
                    skus.add(vs)

        # Meaningful base tokens excluding pure color/size suffixes for secondary comparison
        core_tokens = [t for t in raw_tokens if t not in COLOR_TERMS and t not in SIZE_TERMS]
        raw_cat = prod.get("product_type") or prod.get("category") or ""
        cat_domain = cls.normalize_category_domain(raw_cat)

        return {
            "norm_title": norm_title,
            "core_title": " ".join(core_tokens),
            "tokens": token_set,
            "core_tokens": set(core_tokens),
            "norm_brand": cls.normalize_brand(prod.get("vendor") or prod.get("brand")),
            "raw_category": str(raw_cat).strip(),
            "norm_category": cls.normalize_text(raw_cat),
            "category_domain": cat_domain,
            "gtins": gtins,
            "skus": skus,
            "numeric_tokens": numeric_model_tokens,
            "color_tokens": color_tokens,
            "size_tokens": size_tokens,
            "type_tokens": type_tokens,
        }

    @staticmethod
    def _token_similarity(tokens_a: set, tokens_b: set, str_a: str, str_b: str) -> float:
        if not str_a or not str_b:
            return 0.0
        if str_a == str_b:
            return 1.0
        jaccard = (
            len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
            if (tokens_a or tokens_b)
            else 0.0
        )
        seq = SequenceMatcher(None, str_a, str_b).ratio()
        # Sorted-token sequence ratio handles word order flips like "Men's Trail Shoe" vs "Trail Shoe - Men's"
        sorted_a = " ".join(sorted(tokens_a))
        sorted_b = " ".join(sorted(tokens_b))
        sorted_seq = SequenceMatcher(None, sorted_a, sorted_b).ratio()
        return round(max(0.55 * jaccard + 0.45 * seq, 0.5 * jaccard + 0.5 * sorted_seq), 4)

    def score_pair(
        self,
        client_prod: Dict[str, Any],
        comp_prod: Dict[str, Any],
        feat_c: Optional[Dict[str, Any]] = None,
        feat_m: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        fc = feat_c or self.extract_matching_features(client_prod)
        fm = feat_m or self.extract_matching_features(comp_prod)

        # Hard check: brand conflict when both explicitly specify non-matching vendors
        brand_conflict = bool(
            fc["norm_brand"]
            and fm["norm_brand"]
            and fc["norm_brand"] != fm["norm_brand"]
            and fc["norm_brand"] not in fm["norm_brand"]
            and fm["norm_brand"] not in fc["norm_brand"]
        )
        same_brand = bool(
            fc["norm_brand"]
            and fm["norm_brand"]
            and (
                fc["norm_brand"] == fm["norm_brand"]
                or fc["norm_brand"] in fm["norm_brand"]
                or fm["norm_brand"] in fc["norm_brand"]
            )
        )

        # Numeric model/version/pack conflicts (e.g. "Runner 100" vs "Runner 200", "250ml" vs "500ml")
        num_conflict = bool(
            fc["numeric_tokens"]
            and fm["numeric_tokens"]
            and fc["numeric_tokens"] != fm["numeric_tokens"]
        )

        # Core product noun conflicts (e.g. "Cotton T-Shirt" vs "Cotton Hoodie")
        type_conflict = bool(
            fc["type_tokens"]
            and fm["type_tokens"]
            and not (fc["type_tokens"] & fm["type_tokens"])
        )

        color_conflict = bool(
            fc["color_tokens"]
            and fm["color_tokens"]
            and not (fc["color_tokens"] & fm["color_tokens"])
        )
        size_conflict = bool(
            fc["size_tokens"]
            and fm["size_tokens"]
            and not (fc["size_tokens"] & fm["size_tokens"])
        )

        full_sim = self._token_similarity(
            fc["tokens"], fm["tokens"], fc["norm_title"], fm["norm_title"]
        )
        core_sim = self._token_similarity(
            fc["core_tokens"], fm["core_tokens"], fc["core_title"], fm["core_title"]
        )

        cat_conflict, cat_relation = self.check_category_compatibility(
            fc.get("raw_category"),
            fm.get("raw_category"),
            dom_c=fc.get("category_domain"),
            dom_m=fm.get("category_domain"),
        )

        # Priority 1: Genuine GTIN/Barcode match
        shared_gtins = fc["gtins"] & fm["gtins"]
        if shared_gtins:
            if brand_conflict or num_conflict or type_conflict or cat_conflict:
                return {
                    "classification": self.PROBABLE,
                    "method": "gtin_barcode_with_attribute_warning",
                    "confidence": 0.82,
                    "category_compatibility": cat_relation,
                    "evidence": (
                        f"Matching GTIN/barcode ({sorted(shared_gtins)[0]}), "
                        f"but title/brand/category attributes differ ({cat_relation}); verify before merging."
                    ),
                    "needs_human_review": True,
                }
            return {
                "classification": self.EXACT,
                "method": "gtin_barcode",
                "confidence": 1.0,
                "category_compatibility": cat_relation,
                "evidence": f"Matching GTIN/barcode: {sorted(shared_gtins)[0]}",
                "needs_human_review": False,
            }

        # Priority 2: SKU match (never assume SKUs alone are globally unique across unrelated stores)
        shared_skus = fc["skus"] & fm["skus"]
        if shared_skus:
            sku_val = sorted(shared_skus)[0]
            if not brand_conflict and not num_conflict and not type_conflict and not cat_conflict:
                if same_brand and full_sim >= 0.72:
                    return {
                        "classification": self.EXACT,
                        "method": "sku_brand_and_title",
                        "confidence": 0.96,
                        "category_compatibility": cat_relation,
                        "evidence": (
                            f"Matching SKU ({sku_val}), same brand ({fc['norm_brand']}), "
                            f"and high title agreement ({full_sim:.2f})."
                        ),
                        "needs_human_review": False,
                    }
                if full_sim >= 0.55 or same_brand:
                    return {
                        "classification": self.PROBABLE,
                        "method": "sku_and_context",
                        "confidence": 0.84,
                        "category_compatibility": cat_relation,
                        "evidence": (
                            f"Matching SKU ({sku_val}) with supporting "
                            f"{'brand' if same_brand else 'title'} context ({full_sim:.2f})."
                        ),
                        "needs_human_review": True,
                    }
            if cat_conflict:
                return {
                    "classification": self.UNMATCHED,
                    "method": "sku_category_conflict",
                    "confidence": 0.35,
                    "category_compatibility": cat_relation,
                    "evidence": (
                        f"SKU ({sku_val}) collided, but categories conflict ({cat_relation}); rejected false match."
                    ),
                    "needs_human_review": False,
                }
            return {
                "classification": self.POSSIBLE,
                "method": "sku_only_conflict_warning",
                "confidence": 0.60,
                "category_compatibility": cat_relation,
                "evidence": (
                    f"SKU ({sku_val}) matches, but brand/title/model differs "
                    f"(title similarity={full_sim:.2f}); manual review required."
                ),
                "needs_human_review": True,
            }

        # Reject/downgrade when conflicting brands, categories, model numbers, or product types exist
        if brand_conflict:
            return {
                "classification": self.UNMATCHED,
                "method": "brand_mismatch",
                "confidence": round(min(full_sim * 0.5, 0.45), 4),
                "category_compatibility": cat_relation,
                "evidence": (
                    f"Brand/vendor mismatch ('{fc['norm_brand']}' vs '{fm['norm_brand']}')."
                ),
                "needs_human_review": False,
            }

        if cat_conflict:
            return {
                "classification": self.UNMATCHED,
                "method": "category_mismatch",
                "confidence": round(min(full_sim * 0.45, 0.40), 4),
                "category_compatibility": cat_relation,
                "evidence": f"{cat_relation}; incompatible product categories prevented match.",
                "needs_human_review": False,
            }

        if num_conflict:
            return {
                "classification": self.UNMATCHED,
                "method": "model_or_size_number_mismatch",
                "confidence": round(min(full_sim * 0.55, 0.50), 4),
                "category_compatibility": cat_relation,
                "evidence": (
                    f"Model/numeric qualifier conflict ({sorted(fc['numeric_tokens'])} "
                    f"vs {sorted(fm['numeric_tokens'])})."
                ),
                "needs_human_review": False,
            }

        if type_conflict:
            return {
                "classification": self.UNMATCHED,
                "method": "product_type_mismatch",
                "confidence": round(min(full_sim * 0.55, 0.50), 4),
                "category_compatibility": cat_relation,
                "evidence": (
                    f"Product type tokens conflict ({sorted(fc['type_tokens'])} "
                    f"vs {sorted(fm['type_tokens'])})."
                ),
                "needs_human_review": False,
            }

        # Priority 3: Brand + identical normalized title (and compatible color/size qualifiers)
        if same_brand and fc["norm_title"] == fm["norm_title"] and fc["norm_title"]:
            return {
                "classification": self.EXACT,
                "method": "brand_and_normalized_title",
                "confidence": 0.95,
                "category_compatibility": cat_relation,
                "evidence": (
                    f"Matching brand ('{fc['norm_brand']}') and identical normalized title."
                ),
                "needs_human_review": False,
            }

        # Identical normalized title when brand is missing on one/both sides
        if fc["norm_title"] and fc["norm_title"] == fm["norm_title"]:
            return {
                "classification": self.PROBABLE,
                "method": "normalized_title_without_brand_confirmation",
                "confidence": 0.86,
                "category_compatibility": cat_relation,
                "evidence": (
                    "Identical normalized title, but brand confirmation unavailable on at least one store."
                ),
                "needs_human_review": True,
            }

        # Color/Size in product title differs even though base core title matches closely
        if (color_conflict or size_conflict) and core_sim >= 0.85:
            diff_parts = []
            if color_conflict:
                diff_parts.append(f"color {sorted(fc['color_tokens'])} vs {sorted(fm['color_tokens'])}")
            if size_conflict:
                diff_parts.append(f"size {sorted(fc['size_tokens'])} vs {sorted(fm['size_tokens'])}")
            score = round(0.76 if same_brand else 0.70, 4)
            return {
                "classification": self.POSSIBLE,
                "method": "core_title_variant_difference",
                "confidence": score,
                "category_compatibility": cat_relation,
                "evidence": (
                    f"Base title matches ({core_sim:.2f}) but variant qualifier in title differs "
                    f"({'; '.join(diff_parts)}); review if different variants."
                ),
                "needs_human_review": True,
            }

        # Priority 4 & 5: Normalized title + attribute similarity
        # Require at least 2 meaningful shared tokens for title similarity to prevent single-word false matches
        shared_tokens = fc["tokens"] & fm["tokens"]
        if len(shared_tokens) < 2 and len(fc["tokens"]) > 1 and len(fm["tokens"]) > 1:
            return {
                "classification": self.UNMATCHED,
                "method": "insufficient_token_overlap",
                "confidence": round(min(full_sim * 0.6, 0.52), 4),
                "category_compatibility": cat_relation,
                "evidence": f"Fewer than 2 shared meaningful title tokens (similarity={full_sim:.2f}).",
                "needs_human_review": False,
            }

        weighted_score = full_sim
        if same_brand:
            weighted_score = min(0.94, round(full_sim + 0.07, 4))

        if weighted_score >= self.probable_threshold and (same_brand or full_sim >= 0.84):
            return {
                "classification": self.PROBABLE,
                "method": "brand_and_title_similarity" if same_brand else "title_similarity",
                "confidence": round(weighted_score, 4),
                "category_compatibility": cat_relation,
                "evidence": (
                    f"High normalized title similarity ({full_sim:.2f})"
                    + (f" with matching brand '{fc['norm_brand']}'" if same_brand else "")
                    + "."
                ),
                "needs_human_review": True,
            }

        if weighted_score >= self.possible_threshold:
            return {
                "classification": self.POSSIBLE,
                "method": "partial_title_similarity",
                "confidence": round(weighted_score, 4),
                "category_compatibility": cat_relation,
                "evidence": (
                    f"Moderate title similarity ({full_sim:.2f}); insufficient evidence for reliable match."
                ),
                "needs_human_review": True,
            }

        return {
            "classification": self.UNMATCHED,
            "method": "below_threshold",
            "confidence": round(weighted_score, 4),
            "category_compatibility": cat_relation,
            "evidence": f"Best title similarity ({full_sim:.2f}) below matching threshold ({self.possible_threshold}).",
            "needs_human_review": False,
        }

    def match_catalogs(
        self,
        client_products: List[Dict[str, Any]],
        competitor_products: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Compare every client product against each competitor store independently,
        returning:
          - matched_rows: Exact, Probable, and Possible matches (retaining original records)
          - unmatched_client: Client products with no Exact/Probable match in ANY competitor
          - unmatched_competitor: Competitor products with no Exact/Probable match in client store
        """
        client_feats = [self.extract_matching_features(p) for p in client_products]
        comp_by_store: Dict[str, List[Tuple[int, Dict[str, Any], Dict[str, Any]]]] = {}
        for idx, cp in enumerate(competitor_products):
            sid = cp.get("store_id") or cp.get("store_domain") or "competitor"
            comp_by_store.setdefault(sid, []).append(
                (idx, cp, self.extract_matching_features(cp))
            )

        rank_order = {
            self.EXACT: 3,
            self.PROBABLE: 2,
            self.POSSIBLE: 1,
            self.UNMATCHED: 0,
        }

        matched_rows: List[Dict[str, Any]] = []
        client_has_reliable_match = set()
        comp_has_reliable_match = set()
        best_comp_reason: Dict[int, Dict[str, Any]] = {}
        best_client_reason: Dict[int, Dict[str, Any]] = {}

        match_seq = 1
        for sid, comp_items in comp_by_store.items():
            # Build inverted index over GTINs, SKUs, and meaningful tokens to avoid O(N*M) SequenceMatcher calls
            gtin_index: Dict[str, set] = {}
            sku_index: Dict[str, set] = {}
            tok_index: Dict[str, set] = {}
            comp_lookup: Dict[int, Tuple[Dict[str, Any], Dict[str, Any]]] = {}

            for m_idx, m_prod, fm in comp_items:
                comp_lookup[m_idx] = (m_prod, fm)
                for g in fm["gtins"]:
                    gtin_index.setdefault(g, set()).add(m_idx)
                for s in fm["skus"]:
                    sku_index.setdefault(s, set()).add(m_idx)
                for t in fm["tokens"]:
                    tok_index.setdefault(t, set()).add(m_idx)

            for c_idx, c_prod in enumerate(client_products):
                fc = client_feats[c_idx]
                candidate_ids = set()
                for g in fc["gtins"]:
                    candidate_ids.update(gtin_index.get(g, ()))
                for s in fc["skus"]:
                    candidate_ids.update(sku_index.get(s, ()))
                for t in fc["tokens"]:
                    candidate_ids.update(tok_index.get(t, ()))

                # Include single-token short titles in fallback if needed
                if not candidate_ids and len(fc["tokens"]) <= 1 and len(comp_items) <= 50:
                    candidate_ids.update(comp_lookup.keys())

                best_pair = None
                best_comp_idx = None
                best_comp_prod = None

                for m_idx in sorted(candidate_ids):
                    m_prod, fm = comp_lookup[m_idx]
                    scored = self.score_pair(c_prod, m_prod, feat_c=fc, feat_m=fm)

                    # Track best diagnostic reason for unmatched competitor items
                    prev_m = best_comp_reason.get(m_idx)
                    if (
                        prev_m is None
                        or (rank_order[scored["classification"]], scored["confidence"])
                        > (rank_order[prev_m["classification"]], prev_m["confidence"])
                    ):
                        best_comp_reason[m_idx] = {
                            "classification": scored["classification"],
                            "confidence": scored["confidence"],
                            "reason": scored["evidence"],
                            "closest_client_title": c_prod.get("title"),
                        }

                    prev_c = best_client_reason.get(c_idx)
                    if (
                        prev_c is None
                        or (rank_order[scored["classification"]], scored["confidence"])
                        > (rank_order[prev_c["classification"]], prev_c["confidence"])
                    ):
                        best_client_reason[c_idx] = {
                            "classification": scored["classification"],
                            "confidence": scored["confidence"],
                            "reason": scored["evidence"],
                            "closest_competitor_title": m_prod.get("title"),
                        }

                    if best_pair is None or (
                        rank_order[scored["classification"]],
                        scored["confidence"],
                    ) > (
                        rank_order[best_pair["classification"]],
                        best_pair["confidence"],
                    ):
                        best_pair = scored
                        best_comp_idx = m_idx
                        best_comp_prod = m_prod

                if best_pair and best_pair["classification"] != self.UNMATCHED:
                    cls_label = best_pair["classification"]
                    if cls_label in (self.EXACT, self.PROBABLE):
                        client_has_reliable_match.add(c_idx)
                        comp_has_reliable_match.add(best_comp_idx)

                    matched_rows.append(
                        {
                            "match_id": f"M-{match_seq:04d}",
                            "client_store_id": c_prod.get("store_id"),
                            "client_store_domain": c_prod.get("store_domain"),
                            "client_store_name": c_prod.get("store_name"),
                            "competitor_store_id": best_comp_prod.get("store_id"),
                            "competitor_store_domain": best_comp_prod.get("store_domain"),
                            "competitor_store_name": best_comp_prod.get("store_name"),
                            "client_product_id": c_prod.get("product_id"),
                            "competitor_product_id": best_comp_prod.get("product_id"),
                            "client_title": c_prod.get("title"),
                            "competitor_title": best_comp_prod.get("title"),
                            "client_url": c_prod.get("product_url"),
                            "competitor_url": best_comp_prod.get("product_url"),
                            "client_vendor": c_prod.get("vendor"),
                            "competitor_vendor": best_comp_prod.get("vendor"),
                            "client_sku": c_prod.get("sku"),
                            "competitor_sku": best_comp_prod.get("sku"),
                            "client_gtin": c_prod.get("gtin"),
                            "competitor_gtin": best_comp_prod.get("gtin"),
                            "client_price": c_prod.get("price"),
                            "competitor_price": best_comp_prod.get("price"),
                            "client_price_min": c_prod.get("price_min"),
                            "client_price_max": c_prod.get("price_max"),
                            "competitor_price_min": best_comp_prod.get("price_min"),
                            "competitor_price_max": best_comp_prod.get("price_max"),
                            "client_currency": c_prod.get("currency"),
                            "competitor_currency": best_comp_prod.get("currency"),
                            "client_compare_at_price": c_prod.get("compare_at_price"),
                            "competitor_compare_at_price": best_comp_prod.get("compare_at_price"),
                            "classification": cls_label,
                            "method": best_pair["method"],
                            "confidence": best_pair["confidence"],
                            "category_compatibility": best_pair.get("category_compatibility", ""),
                            "evidence": best_pair["evidence"],
                            "needs_human_review": best_pair["needs_human_review"],
                            "client_product": c_prod,
                            "competitor_product": best_comp_prod,
                        }
                    )
                    match_seq += 1

        unmatched_client: List[Dict[str, Any]] = []
        for c_idx, c_prod in enumerate(client_products):
            if c_idx not in client_has_reliable_match:
                diag = best_client_reason.get(c_idx, {})
                row = dict(c_prod)
                row["matching_status"] = diag.get("classification") or self.UNMATCHED
                row["unmatched_reason"] = (
                    diag.get("reason")
                    or "No sufficiently reliable match found in selected competitor catalogs."
                )
                row["closest_candidate_title"] = diag.get("closest_competitor_title")
                row["closest_confidence"] = diag.get("confidence", 0.0)
                unmatched_client.append(row)

        unmatched_competitor: List[Dict[str, Any]] = []
        for m_idx, m_prod in enumerate(competitor_products):
            if m_idx not in comp_has_reliable_match:
                diag = best_comp_reason.get(m_idx, {})
                row = dict(m_prod)
                row["matching_status"] = diag.get("classification") or self.UNMATCHED
                row["unmatched_reason"] = (
                    diag.get("reason")
                    or "No sufficiently reliable match found in client catalog."
                )
                row["closest_candidate_title"] = diag.get("closest_client_title")
                row["closest_confidence"] = diag.get("confidence", 0.0)
                unmatched_competitor.append(row)

        return matched_rows, unmatched_client, unmatched_competitor
