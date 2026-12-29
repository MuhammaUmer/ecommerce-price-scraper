import os

from exporters.csv_exporter import CSVExporter
from exporters.excel_exporter import ExcelExporter


def _run_export_test(output_dir=None):
    data = [
        {
            "name": "ABC Marketing",
            "email": "contact@abc.com",
            "validation_status": "valid",
        },
        {
            "name": "XYZ Solutions",
            "email": "info@xyz.com",
            "validation_status": "valid",
        },
    ]

    csv_exporter = CSVExporter(output_dir=output_dir) if output_dir else CSVExporter()
    excel_exporter = ExcelExporter(output_dir=output_dir) if output_dir else ExcelExporter()

    csv_file = csv_exporter.export(data, "test_business_data")
    excel_file = excel_exporter.export(data, "test_business_data")

    assert os.path.exists(csv_file)
    assert os.path.exists(excel_file)
    return csv_file, excel_file


def test_export_csv_and_excel(tmp_path):
    _run_export_test(output_dir=tmp_path)


if __name__ == "__main__":
    csv_path, excel_path = _run_export_test()
    print("CSV created:", csv_path)
    print("Excel created:", excel_path)
