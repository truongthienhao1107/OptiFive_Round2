"""Doc va kiem tra du lieu dau vao cho he thong EOQ AI."""
from pathlib import Path
import pandas as pd

SALES_SHEET = 'Dữ liệu bán hàng hằng ngày'
IMPORT_SHEET = 'Dữ liệu nhập hàng'
INVENTORY_SHEET = 'Dữ liệu tồn kho hiện tại'
ECON_SHEET = 'Thông số kinh tế và đặt hàng'

class DataLoader:
    def __init__(self, file_path='Du_lieu_demo.xlsx'):
        self.file_path = file_path
        if isinstance(file_path, (str, Path)):
            self.file_path = Path(file_path)
            if not self.file_path.is_file():
                raise FileNotFoundError(
                    f"Không tìm thấy file dữ liệu: {self.file_path.resolve()}\n"
                    "Hãy đặt file Excel cạnh main.py hoặc truyền đúng đường dẫn."
                )
        
        self.excel_file = pd.ExcelFile(self.file_path)
        self.sheet_map = {name.strip(): name for name in self.excel_file.sheet_names}

    def _read_sheet(self, expected_name):
        actual_name = self.sheet_map.get(expected_name.strip())
        if actual_name is None:
            raise ValueError(
                f"Thiếu sheet '{expected_name}'. Các sheet hiện có: "
                + ', '.join(self.excel_file.sheet_names)
            )
        df = pd.read_excel(self.excel_file, sheet_name=actual_name)
        df.columns = df.columns.astype(str).str.strip()
        return df

    @staticmethod
    def _require_columns(df, required, sheet_name):
        missing = [col for col in required if col not in df.columns]
        if missing:
            raise ValueError(f"Sheet '{sheet_name}' thiếu cột: {', '.join(missing)}")

    @staticmethod
    def _apply_aliases(df, alias_dict):
        """Tự động chuẩn hóa tên cột nếu khớp với một trong các tên thay thế."""
        for standard_col, aliases in alias_dict.items():
            for col in df.columns:
                if col.lower().strip() in [a.lower().strip() for a in aliases]:
                    df = df.rename(columns={col: standard_col})
                    break
        return df

    def load_sales_data(self):
        df = self._read_sheet(SALES_SHEET)
        
        aliases = {
            'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
            'Ngày bán': ['Ngày bán', 'Ngày', 'Date'],
            'Số lượng bán': ['Số lượng bán', 'Số lượng', 'Bán', 'Quantity', 'Qty']
        }
        df = self._apply_aliases(df, aliases)

        required = ['Mã sản phẩm', 'Ngày bán', 'Số lượng bán']
        self._require_columns(df, required, SALES_SHEET)
        df['Ngày bán'] = pd.to_datetime(df['Ngày bán'], errors='coerce')
        df['Số lượng bán'] = pd.to_numeric(df['Số lượng bán'], errors='coerce')
        if df[required].isna().any().any():
            raise ValueError("Dữ liệu bán hàng có mã/ngày/số lượng trống hoặc không hợp lệ.")
        if (df['Số lượng bán'] < 0).any():
            raise ValueError("Số lượng bán không được âm.")
        return df.sort_values(['Mã sản phẩm', 'Ngày bán']).reset_index(drop=True)

    def load_import_data(self):
        df = self._read_sheet(IMPORT_SHEET)
        aliases = {
            'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
            'Ngày đặt hàng': ['Ngày đặt hàng', 'Ngày đặt', 'Order Date'],
            'Ngày nhận thực tế': ['Ngày nhận thực tế', 'Ngày nhận', 'Received Date']
        }
        df = self._apply_aliases(df, aliases)
        required = ['Mã sản phẩm', 'Ngày đặt hàng', 'Ngày nhận thực tế']
        self._require_columns(df, required, IMPORT_SHEET)
        for col in ['Ngày đặt hàng', 'Ngày nhận thực tế']:
            df[col] = pd.to_datetime(df[col], errors='coerce')
        return df

    def load_inventory_data(self):
        df = self._read_sheet(INVENTORY_SHEET)
        aliases = {
            'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
            'Ngày kiểm kê': ['Ngày kiểm kê', 'Ngày kiểm hàng', 'Date'],
            'Tồn kho thực tế': ['Tồn kho thực tế', 'Tồn kho thực tế OH', 'Tồn kho', 'OH'],
            'Hàng đang về': ['Hàng đang về', 'Hàng đang về SR', 'Đang về', 'SR'],
            'Hàng còn nợ chưa giao BO': ['Hàng còn nợ chưa giao BO', 'Hàng còn nợ chưa giao','Hàng còn nợ, chưa giao', 'Nợ chưa giao', 'BO', 'Hàng nợ']
        }
        df = self._apply_aliases(df, aliases)

        # Nếu không có cột BO trong Excel, mặc định BO = 0
        if 'Hàng còn nợ chưa giao BO' not in df.columns:
            df['Hàng còn nợ chưa giao BO'] = 0

        required = ['Mã sản phẩm', 'Ngày kiểm kê', 'Tồn kho thực tế', 'Hàng đang về']
        self._require_columns(df, required, INVENTORY_SHEET)
        df['Ngày kiểm kê'] = pd.to_datetime(df['Ngày kiểm kê'], errors='coerce')
        
        for col in ['Tồn kho thực tế', 'Hàng đang về', 'Hàng còn nợ chưa giao BO']:
            df[col] = pd.to_numeric(df[col], errors='coerce').fillna(0)
            
        if 'Hàng hư hỏng/cận hạn không thể bán' in df.columns:
            df['Hàng hư hỏng/cận hạn không thể bán'] = pd.to_numeric(
                df['Hàng hư hỏng/cận hạn không thể bán'], errors='coerce'
            ).fillna(0)
        return df

    def load_economic_params(self):
        df = self._read_sheet(ECON_SHEET)
        
        aliases = {
            'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
            'Chi phí đặt hàng S (đồng/lần)': ['Chi phí đặt hàng S (đồng/lần)', 'Chi phí đặt hàng S', 'Chi phí đặt hàng', 'S'],
            'Lead time dự kiến (ngày)': ['Lead time dự kiến (ngày)', 'Lead time dự kiến', 'Lead time', 'L'],
            'Số ngày hoạt động trong năm N': ['Số ngày hoạt động trong năm N', 'Số ngày hoạt động trong năm', 'Số ngày hoạt động', 'Số ngày làm việc', 'N'],
            'Chi phí lưu kho H (đồng/đơn vị/năm)': ['Chi phí lưu kho H (đồng/đơn vị/năm)', 'Chi phí lưu kho H', 'Chi phí lưu kho', 'H'],
            'Chi phí mua C (đồng/đơn vị)': ['Chi phí mua C (đồng/đơn vị)', 'Chi phí mua C', 'Chi phí mua (C)', 'Chi phí mua', 'Giá mua', 'Đơn giá mua', 'C', 'Chi phí vốn một đơn hàng C'],
            'Tỷ lệ lưu kho I (dạng thập phân)': ['Tỷ lệ lưu kho I (dạng thập phân)', 'Tỷ lệ lưu kho I', 'Tỷ lệ lưu kho', 'I'],
            'Lượng đặt hiện tại Q0 (đơn vị)': ['Lượng đặt hiện tại Q0 (đơn vị)', 'Lượng đặt hiện tại Q0', 'Lượng đặt hiện tại', 'Lượng đặt Q0', 'Q0']
        }
        df = self._apply_aliases(df, aliases)

        if 'Số ngày hoạt động trong năm N' not in df.columns:
            df['Số ngày hoạt động trong năm N'] = 250

        required = ['Mã sản phẩm', 'Chi phí đặt hàng S (đồng/lần)', 'Lead time dự kiến (ngày)']
        self._require_columns(df, required, ECON_SHEET)
        
        numeric_cols = [
            'Chi phí đặt hàng S (đồng/lần)', 'Lead time dự kiến (ngày)',
            'Số ngày hoạt động trong năm N',
            'Chi phí lưu kho H (đồng/đơn vị/năm)',
            'Chi phí mua C (đồng/đơn vị)', 'Tỷ lệ lưu kho I (dạng thập phân)',
            'Lượng đặt hiện tại Q0 (đơn vị)'
        ]
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')
        
        has_h = 'Chi phí lưu kho H (đồng/đơn vị/năm)' in df.columns and df['Chi phí lưu kho H (đồng/đơn vị/năm)'].notna().any()
        has_ci = ('Chi phí mua C (đồng/đơn vị)' in df.columns and
                  'Tỷ lệ lưu kho I (dạng thập phân)' in df.columns)
        if not has_h and not has_ci:
            raise ValueError("Sheet thông số kinh tế cần cột H hoặc đủ cả C và I để tính H = I × C.")
        return df

    def get_all_data(self):
        return {
            'sales': self.load_sales_data(),
            'imports': self.load_import_data(),
            'inventory': self.load_inventory_data(),
            'economic': self.load_economic_params()
        }