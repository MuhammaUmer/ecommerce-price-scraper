import logging
import os
from pathlib import Path
import tempfile

import pandas as pd

import config
from exporters.formatter import prepare_export_dataframe, sanitize_filename

logger = logging.getLogger(__name__)


class ExcelExporter:
    """Exports structured records to clean, client-ready XLSX files."""

    def __init__(self, output_dir=None):
        self.output_dir = Path(
            config.OUTPUT_DIR if output_dir is None else output_dir
        )

    def export(self, records, filename):
        dataframe = prepare_export_dataframe(records)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        safe_name = sanitize_filename(filename, "xlsx")
        output_path = self.output_dir / safe_name

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{output_path.stem}_",
            suffix=".tmp.xlsx",
            dir=str(self.output_dir),
        )
        try:
            os.close(fd)
            with pd.ExcelWriter(tmp_name, engine="openpyxl") as writer:
                dataframe.to_excel(
                    writer, index=False, sheet_name="Extracted Data"
                )
                worksheet = writer.sheets["Extracted Data"]
                worksheet.freeze_panes = "A2"

                for col_idx, col_name in enumerate(dataframe.columns, start=1):
                    max_len = len(str(col_name))
                    for val in dataframe[col_name].head(200):
                        val_len = len(str(val)) if val is not None else 0
                        if val_len > max_len:
                            max_len = val_len
                    col_letter = worksheet.cell(row=1, column=col_idx).column_letter
                    worksheet.column_dimensions[col_letter].width = min(
                        max(max_len + 3, 12), 55
                    )

            os.replace(tmp_name, output_path)
        except Exception:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass
            raise

        logger.info(
            "Exported %s records to Excel: %s", len(dataframe), output_path
        )
        return str(output_path)
