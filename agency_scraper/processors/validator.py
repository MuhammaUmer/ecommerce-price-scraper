import logging

logger = logging.getLogger(__name__)


class DataValidator:
    """Validates required fields while preserving useful partial records."""

    @staticmethod
    def _is_present(value):
        if value is None:
            return False
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, (list, dict, set, tuple)):
            return len(value) > 0
        return True

    def validate_record(self, record, required_fields=None):
        if not isinstance(record, dict):
            return None

        validated = dict(record)
        missing = []

        if required_fields:
            for field in required_fields:
                if not self._is_present(validated.get(field)):
                    missing.append(field)

            if not missing:
                validated["validation_status"] = "valid"
                validated["validation_errors"] = []
                return validated

            # Preserve partial records if at least one required or identifying field exists
            identifying_fields = list(required_fields) + [
                "product_id",
                "title",
                "sku",
                "name",
                "website",
                "email",
                "phone",
            ]
            has_any_identity = any(
                self._is_present(validated.get(f)) for f in identifying_fields
            )
            if has_any_identity:
                validated["validation_status"] = "partial"
                validated["validation_errors"] = [
                    f"Missing required field: {f}" for f in missing
                ]
                return validated

            return None

        # Default validation (e.g. business listings)
        identity_candidates = [
            "name",
            "business_url",
            "website",
            "email",
            "phone",
            "product_name",
            "product_url",
        ]
        present_count = sum(
            1 for f in identity_candidates if self._is_present(validated.get(f))
        )
        if present_count == 0:
            # Check if any custom field has data
            meaningful_any = any(
                self._is_present(v)
                for k, v in validated.items()
                if k not in ("source_url", "scraped_at", "validation_status", "validation_errors")
            )
            if not meaningful_any:
                return None

        if self._is_present(validated.get("name")) or self._is_present(
            validated.get("product_name")
        ):
            validated["validation_status"] = "valid"
            validated["validation_errors"] = []
        else:
            validated["validation_status"] = "partial"
            validated["validation_errors"] = ["Missing primary name field"]
        return validated

    def validate_records(self, records, required_fields=None):
        if not records:
            return []

        valid_records = []
        for record in records:
            result = self.validate_record(record, required_fields=required_fields)
            if result is not None:
                valid_records.append(result)
            else:
                logger.debug("Dropped completely empty/unidentifiable record.")

        return valid_records
