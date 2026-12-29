import logging
import os
from pathlib import Path
import tempfile

import config
from exporters.formatter import prepare_export_dataframe, sanitize_filename

logger = logging.getLogger(__name__)


class CSVExporter:
    """Exports structured records to UTF-8-sig CSV files."""

    def __init__(self, output_dir=None):
        self.output_dir = Path(
            config.OUTPUT_DIR if output_dir is None else output_dir
        )

    def export(self, records, filename):
        dataframe = prepare_export_dataframe(records)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        safe_name = sanitize_filename(filename, "csv")
        output_path = self.output_dir / safe_name

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{output_path.stem}_",
            suffix=".csv.tmp",
            dir=str(self.output_dir),
        )
        try:
            os.close(fd)
            dataframe.to_csv(tmp_name, index=False, encoding="utf-8-sig")
            os.replace(tmp_name, output_path)
        except Exception:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass
            raise

        logger.info("Exported %s records to CSV: %s", len(dataframe), output_path)
        return str(output_path)
