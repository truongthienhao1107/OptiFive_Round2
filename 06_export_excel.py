import glob
import os
import pandas as pd


def export_output_to_excel(
    output_dir='output', excel_filename='Ket_qua_danh_gia_EOQ.xlsx'
):
    """Hàm xử lý đọc các file CSV và gộp vào file Excel đa tab.

    Không thực hiện in ấn (print) ra màn hình.
    """
    if not os.path.exists(output_dir):
        if os.path.exists('output_file'):
            output_dir = 'output_file'
        else:
            return None

    csv_files = glob.glob(os.path.join(output_dir, '*.csv'))
    if not csv_files:
        return None

    excel_path = os.path.join(output_dir, excel_filename)

    with pd.ExcelWriter(excel_path, engine='openpyxl') as writer:
        for csv_file in csv_files:
            base_name = os.path.basename(csv_file)
            sheet_name = os.path.splitext(base_name)[0][:31]

            try:
                df = pd.read_csv(csv_file)
                df.to_excel(writer, sheet_name=sheet_name, index=False)
            except Exception:
                continue

    return excel_path