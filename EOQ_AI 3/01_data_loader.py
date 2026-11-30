"""Đọc, chuẩn hóa và kiểm định dữ liệu đầu vào"""
from pathlib import Path
import difflib
import math
import re
import unicodedata
import numpy as np
import pandas as pd

SALES_SHEET = 'Dữ liệu bán hàng hằng ngày'
IMPORT_SHEET = 'Dữ liệu nhập hàng'
INVENTORY_SHEET = 'Dữ liệu tồn kho hiện tại'
ECON_SHEET = 'Thông số kinh tế và đặt hàng'


class DataLoader:
    GLOBAL_PARAM_PATTERNS = (
        'ngan sach tong', 'tong ngan sach',
        'ngay hoat dong', 'so ngay hoat dong',
        'muc phuc vu',
    )

    def __init__(self, file_path):
        self.file_path = file_path
        if isinstance(file_path, (str, Path)):
            self.file_path = Path(file_path)
            if not self.file_path.is_file():
                raise FileNotFoundError(
                    f"Không tìm thấy file dữ liệu: {self.file_path.resolve()}\n"
                    "Hãy chọn file Excel hợp lệ hoặc truyền đúng đường dẫn."
                )

        self.excel_file = pd.ExcelFile(self.file_path)
        self.sheet_map = {name.strip(): name for name in self.excel_file.sheet_names}
        self.sheet_norm_map = {self._norm_full(name): name for name in self.excel_file.sheet_names}
        self.errors = []
        self.warnings = []
        self.global_params = {}

    @staticmethod
    def _strip_accents(text):
        """Bỏ dấu tiếng Việt (kể cả đ/Đ) để so sánh không phụ thuộc gõ dấu."""
        s = str(text).replace('đ', 'd').replace('Đ', 'D')
        nfkd = unicodedata.normalize('NFKD', s)
        return ''.join(ch for ch in nfkd if not unicodedata.combining(ch))

    @classmethod
    def _norm_full(cls, text):
        """Chuẩn hóa chữ thường, bỏ dấu, gộp khoảng trắng/xuống dòng."""
        return ' '.join(cls._strip_accents(text).lower().split())

    @classmethod
    def _norm_base(cls, text):
        """Chuẩn hóa như _norm_full nhưng bóc bỏ nội dung đơn vị trong (...) và [...]."""
        s = cls._strip_accents(text).lower()
        s = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', s)
        return ' '.join(s.split())

    def _resolve_sheet_name(self, expected_name):
        """Tìm tên sheet linh hoạt: khớp chính xác -> bỏ dấu/khoảng trắng -> fuzzy."""
        exact = self.sheet_map.get(expected_name.strip())
        if exact is not None:
            return exact

        norm_target = self._norm_full(expected_name)
        if norm_target in self.sheet_norm_map:
            return self.sheet_norm_map[norm_target]

        close = difflib.get_close_matches(norm_target, list(self.sheet_norm_map.keys()), n=1, cutoff=0.75)
        if close:
            return self.sheet_norm_map[close[0]]

        raise ValueError(
            f"Thiếu sheet '{expected_name}'. Các sheet hiện có: "
            + ', '.join(self.excel_file.sheet_names)
        )

    @classmethod
    def _detect_header_row(cls, raw_df, expected_keywords, max_scan_rows=10):
        """Tự động dò dòng tiêu đề trong 10 dòng đầu tiên của sheet."""
        kw_norm = {cls._norm_base(k) for k in expected_keywords if len(cls._norm_base(k)) >= 2}
        kw_list = list(kw_norm)
        best_row, best_score = 0, -1
        limit = min(max_scan_rows, len(raw_df))

        for i in range(limit):
            row_vals = raw_df.iloc[i].dropna().tolist()
            score = 0
            for val in row_vals:
                vb = cls._norm_base(val)
                if vb in kw_norm:
                    score += 2
                elif len(vb) >= 4 and difflib.get_close_matches(vb, kw_list, n=1, cutoff=0.82):
                    score += 1
            if score > best_score:
                best_score = score
                best_row = i
        return best_row

    def _read_sheet_auto_header(self, expected_name, expected_keywords, max_scan_rows=10):
        """Đọc sheet với dòng tiêu đề tự dò trong 10 dòng đầu."""
        actual_name = self._resolve_sheet_name(expected_name)
        raw = pd.read_excel(self.excel_file, sheet_name=actual_name, header=None)
        if raw.empty:
            return pd.DataFrame(), raw, 0

        header_row = self._detect_header_row(raw, expected_keywords, max_scan_rows=max_scan_rows)
        cols = raw.iloc[header_row].tolist()
        valid_idx = [j for j, c in enumerate(cols) if pd.notna(c) and str(c).strip() != '']
        df = raw.iloc[header_row + 1:, valid_idx].copy().reset_index(drop=True)
        df.columns = [' '.join(str(cols[j]).split()) for j in valid_idx]
        return df, raw, header_row

    @staticmethod
    def _require_columns(df, required, sheet_name):
        missing = [col for col in required if col not in df.columns]
        if missing:
            raise ValueError(f"Sheet '{sheet_name}' thiếu cột: {', '.join(missing)}")

    @classmethod
    def _apply_aliases(cls, df, alias_dict, fuzzy_cutoff=0.82):
        """
        Chuẩn hóa tên cột thông minh 3 tầng:
        1) Khớp chính xác sau khi bỏ dấu + gộp khoảng trắng (giữ ngoặc).
        2) Khớp chính xác sau khi bóc bỏ đơn vị trong ngoặc (...), [...].
        3) Khớp tương đồng (difflib) với ngưỡng fuzzy_cutoff cho tên cột dài >= 4 ký tự.
        """
        df = df.copy()
        df.columns = [' '.join(str(c).split()) for c in df.columns]
        used_cols = set()

        for standard_col, aliases in alias_dict.items():
            if standard_col in df.columns:
                used_cols.add(standard_col)
                continue

            candidates = [c for c in df.columns if c not in used_cols]
            if not candidates:
                break

            matched_col = None

            # Tầng 1: Khớp bỏ dấu + khoảng trắng (giữ ngoặc)
            for alias in aliases:
                a_full = cls._norm_full(alias)
                for c in candidates:
                    if cls._norm_full(c) == a_full:
                        matched_col = c
                        break
                if matched_col:
                    break

            if standard_col == 'Lượng đặt hiện tại Q0 (đơn vị)' and matched_col is None:
                continue  # Q0 must come from an explicitly labelled input.

            # Tầng 2: Khớp sau khi bóc bỏ nội dung trong ngoặc (...) / [...]
            if not matched_col:
                for alias in aliases:
                    a_base = cls._norm_base(alias)
                    if len(a_base) < 2:
                        continue
                    for c in candidates:
                        if cls._norm_base(c) == a_base:
                            matched_col = c
                            break
                    if matched_col:
                        break

            # Tầng 3: Fuzzy match bằng difflib.get_close_matches
            if not matched_col:
                cand_base_map = {}
                for c in candidates:
                    cb = cls._norm_base(c)
                    if len(cb) >= 4 and cb not in cand_base_map:
                        cand_base_map[cb] = c
                cand_bases = list(cand_base_map.keys())
                for alias in aliases:
                    a_base = cls._norm_base(alias)
                    if len(a_base) < 4:
                        continue
                    close = difflib.get_close_matches(a_base, cand_bases, n=1, cutoff=fuzzy_cutoff)
                    if close:
                        matched_col = cand_base_map[close[0]]
                        break

            if matched_col:
                df = df.rename(columns={matched_col: standard_col})
                used_cols.add(standard_col)

        return df

    @classmethod
    def _extract_global_params(cls, raw_df):
        """Quét toàn bộ sheet (dưới bảng lẫn bên phải bảng) để lấy Ngân sách tổng, N, Mức phục vụ."""
        params = {}
        key_patterns = {
            'total_budget': ['ngan sach tong', 'tong ngan sach'],
            'N': ['ngay hoat dong', 'so ngay hoat dong'],
            'service_level': ['muc phuc vu'],
        }
        n_rows, n_cols = raw_df.shape
        for r in range(n_rows):
            for c in range(n_cols - 1):
                val = raw_df.iat[r, c]
                if pd.isna(val):
                    continue
                vn = cls._norm_full(val)
                for p_key, pats in key_patterns.items():
                    if p_key in params:
                        continue
                    if any(p in vn for p in pats):
                        num = pd.to_numeric(raw_df.iat[r, c + 1], errors='coerce')
                        if pd.notna(num):
                            params[p_key] = float(num)
        return params

    @classmethod
    def _parse_stacked_tables_by_sku(cls, raw_df, header_row, alias_dict):
        """
        Đọc bảng chính và tự động gộp các bảng con xếp chồng theo Mã sản phẩm
        (ví dụ: bảng HSD tách xuống dưới ở sheet Thông số kinh tế và đặt hàng).
        """
        sku_kws = {'ma san pham', 'ma sku', 'ma hang', 'sku'}
        header_indices = [header_row]
        for i in range(header_row + 1, len(raw_df)):
            row_norms = [cls._norm_base(v) for v in raw_df.iloc[i].dropna().tolist()]
            if any(v in sku_kws for v in row_norms) and len(row_norms) >= 3:
                header_indices.append(i)

        tables = []
        for idx_pos, h_idx in enumerate(header_indices):
            end_idx = header_indices[idx_pos + 1] if idx_pos + 1 < len(header_indices) else len(raw_df)
            cols = raw_df.iloc[h_idx].tolist()
            valid_idx = [j for j, c in enumerate(cols) if pd.notna(c) and str(c).strip() != '']
            sub = raw_df.iloc[h_idx + 1:end_idx, valid_idx].copy()
            sub.columns = [' '.join(str(cols[j]).split()) for j in valid_idx]
            sub = cls._apply_aliases(sub, alias_dict)

            if 'Mã sản phẩm' in sub.columns:
                sub['Mã sản phẩm'] = sub['Mã sản phẩm'].astype(str).str.strip()
                other_cols = [c for c in sub.columns if c != 'Mã sản phẩm']
                is_global_lbl = sub['Mã sản phẩm'].map(
                    lambda v: any(p in cls._norm_full(v) for p in cls.GLOBAL_PARAM_PATTERNS)
                )
                sub = sub[
                    sub['Mã sản phẩm'].notna()
                    & (~sub['Mã sản phẩm'].isin(['', 'nan', 'None']))
                    & (~is_global_lbl)
                    & (sub[other_cols].notna().sum(axis=1) >= 2)
                ]
                if not sub.empty:
                    tables.append(sub)

        if not tables:
            return pd.DataFrame()

        main_df = tables[0].reset_index(drop=True)
        for extra in tables[1:]:
            if extra['Mã sản phẩm'].is_unique:
                new_cols = [c for c in extra.columns if c not in main_df.columns]
                if new_cols:
                    main_df = main_df.merge(extra[['Mã sản phẩm'] + new_cols], on='Mã sản phẩm', how='left')
        return main_df

    def load_sales_data(self):
        df, _, _ = self._read_sheet_auto_header(
            SALES_SHEET,
            expected_keywords=['Mã sản phẩm', 'Ngày bán', 'Số lượng bán', 'Đơn vị bán', 'SKU', 'Date', 'Qty'],
        )
        df = df.dropna(how='all').copy()
        aliases = {
            'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
            'Ngày bán': ['Ngày bán', 'Ngày', 'Date'],
            'Số lượng bán': ['Số lượng bán', 'Số lượng', 'Bán', 'Quantity', 'Qty'],
            'Đơn vị bán': ['Đơn vị bán', 'Đơn vị tính', 'ĐVT', 'Đơn vị', 'Unit'],
        }
        df = self._apply_aliases(df, aliases)

        required = ['Mã sản phẩm', 'Ngày bán', 'Số lượng bán']
        self._require_columns(df, required, SALES_SHEET)
        df['Mã sản phẩm'] = df['Mã sản phẩm'].astype(str).str.strip()
        df['Ngày bán'] = pd.to_datetime(df['Ngày bán'], errors='coerce')
        df['Số lượng bán'] = pd.to_numeric(df['Số lượng bán'], errors='coerce')

        if df[required].isna().any().any():
            self.errors.append("Sheet bán hàng có dòng bị trống hoặc sai kiểu ở cột Mã sản phẩm / Ngày bán / Số lượng bán.")
        if (df['Số lượng bán'] < 0).any():
            self.errors.append("Sheet bán hàng có số lượng bán âm (< 0).")

        dup_cnt = int(df.duplicated(subset=['Mã sản phẩm', 'Ngày bán']).sum())
        if dup_cnt > 0:
            self.warnings.append(f"Sheet bán hàng có {dup_cnt} dòng trùng cặp (Mã sản phẩm, Ngày bán); hệ thống sẽ cộng gộp theo ngày.")

        return df.sort_values(['Mã sản phẩm', 'Ngày bán']).reset_index(drop=True)

    def load_import_data(self):
        df, _, _ = self._read_sheet_auto_header(
            IMPORT_SHEET,
            expected_keywords=['Mã sản phẩm', 'Ngày đặt hàng', 'Ngày nhận thực tế', 'Ngày nhận dự kiến', 'Mã đơn nhập'],
        )
        df = df.dropna(how='all').copy()
        aliases = {
            'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
            'Ngày đặt hàng': ['Ngày đặt hàng', 'Ngày đặt', 'Order Date'],
            'Ngày nhận dự kiến ban đầu': ['Ngày nhận dự kiến ban đầu', 'Ngày nhận dự kiến', 'Expected Date'],
            'Ngày nhận thực tế': ['Ngày nhận thực tế', 'Ngày nhận', 'Received Date'],
            'Hạn sử dụng lô': ['Hạn sử dụng lô', 'Hạn sử dụng', 'Expiry Date'],
            'Còn chờ (SR)': ['Còn chờ (SR)', 'Còn chờ', 'Hàng đang về'],
            'Thực nhận': ['Thực nhận', 'Số lượng nhận'],
            'Lượng đặt phân theo đợt': ['Lượng đặt phân theo đợt', 'Số lượng đặt'],
        }
        df = self._apply_aliases(df, aliases)
        required = ['Mã sản phẩm', 'Ngày đặt hàng', 'Ngày nhận thực tế']
        self._require_columns(df, required, IMPORT_SHEET)

        df['Mã sản phẩm'] = df['Mã sản phẩm'].astype(str).str.strip()
        for col in ['Ngày đặt hàng', 'Ngày nhận dự kiến ban đầu', 'Ngày nhận thực tế', 'Hạn sử dụng lô']:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors='coerce')

        for col in ['Còn chờ (SR)', 'Thực nhận', 'Lượng đặt phân theo đợt']:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        if df['Ngày đặt hàng'].isna().any():
            self.errors.append("Sheet nhập hàng có dòng thiếu hoặc sai định dạng 'Ngày đặt hàng'.")

        valid_rec = df.dropna(subset=['Ngày đặt hàng', 'Ngày nhận thực tế'])
        if (valid_rec['Ngày nhận thực tế'] < valid_rec['Ngày đặt hàng']).any():
            self.errors.append("Sheet nhập hàng có đơn 'Ngày nhận thực tế' sớm hơn 'Ngày đặt hàng'.")

        if 'Hạn sử dụng lô' in df.columns:
            valid_exp = df.dropna(subset=['Ngày nhận thực tế', 'Hạn sử dụng lô'])
            if (valid_exp['Hạn sử dụng lô'] < valid_exp['Ngày nhận thực tế']).any():
                self.warnings.append("Sheet nhập hàng có lô có 'Hạn sử dụng lô' trước ngày nhận thực tế.")

        return df.reset_index(drop=True)

    def load_inventory_data(self):
        raw, _, _ = self._read_sheet_auto_header(
            INVENTORY_SHEET,
            expected_keywords=['Mã sản phẩm', 'Ngày kiểm kê', 'Tồn kho thực tế', 'Hàng đang về', 'Tồn khả dụng'],
        )
        raw = raw.dropna(how='all').reset_index(drop=True)

        # Tách bảng chi tiết theo lô nếu nằm chung sheet ở phía dưới (nhận diện qua tiêu đề 'Mã lô')
        lot_df = pd.DataFrame()
        split_idx = None
        for idx, r in raw.iterrows():
            vals_norm = {self._norm_base(v) for v in r.values if pd.notna(v)}
            if 'ma lo' in vals_norm and ('han su dung' in vals_norm or 'ngay con han' in vals_norm):
                split_idx = idx
                break

        if split_idx is not None:
            inv_part = raw.iloc[:split_idx].dropna(how='all').copy()
            lot_header = [' '.join(str(v).split()) if pd.notna(v) else f'col_{i}' for i, v in enumerate(raw.iloc[split_idx].values)]
            lot_part = raw.iloc[split_idx + 1:].copy()
            lot_part.columns = lot_header
            lot_part = lot_part.loc[:, ~lot_part.columns.str.startswith('col_')].dropna(how='all').reset_index(drop=True)
            lot_aliases = {
                'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
                'Mã lô': ['Mã lô', 'Số lô', 'Lot'],
                'Ngày nhận lô': ['Ngày nhận lô', 'Ngày nhận'],
                'Hạn sử dụng': ['Hạn sử dụng', 'HSD', 'Expiry Date'],
                'OH theo lô': ['OH theo lô', 'Tồn theo lô', 'Số lượng tồn'],
                'Không thể bán': ['Không thể bán', 'Hàng hỏng'],
                'Khả dụng': ['Khả dụng', 'Tồn khả dụng'],
                'Ngày còn hạn': ['Ngày còn hạn', 'Số ngày còn hạn'],
            }
            lot_part = self._apply_aliases(lot_part, lot_aliases)
            if 'Mã sản phẩm' in lot_part.columns:
                lot_part['Mã sản phẩm'] = lot_part['Mã sản phẩm'].astype(str).str.strip()
                for c in ['Ngày nhận lô', 'Hạn sử dụng']:
                    if c in lot_part.columns:
                        lot_part[c] = pd.to_datetime(lot_part[c], errors='coerce')
                for c in ['OH theo lô', 'Không thể bán', 'Khả dụng', 'Ngày còn hạn']:
                    if c in lot_part.columns:
                        lot_part[c] = pd.to_numeric(lot_part[c], errors='coerce').fillna(0)
                if {'Ngày nhận lô', 'Hạn sử dụng'}.issubset(lot_part.columns):
                    bad_lot = lot_part.dropna(subset=['Ngày nhận lô', 'Hạn sử dụng'])
                    if (bad_lot['Hạn sử dụng'] < bad_lot['Ngày nhận lô']).any():
                        self.errors.append("Bảng tồn kho theo lô có dòng 'Hạn sử dụng' trước 'Ngày nhận lô'.")
            lot_df = lot_part
        else:
            inv_part = raw.copy()

        aliases = {
            'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
            'Ngày kiểm kê': ['Ngày kiểm kê', 'Ngày kiểm hàng', 'Date'],
            'Tồn kho thực tế': ['Tồn kho thực tế', 'Tồn kho thực tế OH', 'Tồn kho', 'OH'],
            'Hàng đang về': ['Hàng đang về', 'Hàng đang về SR', 'Đang về', 'SR'],
            'Hàng còn nợ chưa giao BO': ['Hàng còn nợ chưa giao BO', 'Hàng còn nợ chưa giao', 'Hàng còn nợ, chưa giao', 'Còn nợ BO', 'Nợ chưa giao', 'BO', 'Hàng nợ'],
            'Hàng hư hỏng/cận hạn không thể bán': ['Hàng hư hỏng/cận hạn không thể bán', 'Không thể bán', 'Hàng hỏng'],
            'Tồn khả dụng': ['Tồn khả dụng', 'Tồn bán được'],
            'Tổng sức chứa': ['Tổng sức chứa', 'Sức chứa tối đa', 'Sức chứa kho'],
            'Sức chứa còn lại': ['Sức chứa còn lại', 'Sức chứa khả dụng'],
            'Vị thế tồn IP': ['Vị thế tồn IP', 'Vị thế tồn kho IP', 'IP'],
        }
        inv_part = self._apply_aliases(inv_part, aliases)

        if 'Hàng còn nợ chưa giao BO' not in inv_part.columns:
            inv_part['Hàng còn nợ chưa giao BO'] = 0
            self.warnings.append("Sheet tồn kho thiếu cột BO ('Còn nợ BO'); tạm tính BO = 0.")

        required = ['Mã sản phẩm', 'Ngày kiểm kê', 'Tồn kho thực tế', 'Hàng đang về']
        self._require_columns(inv_part, required, INVENTORY_SHEET)

        inv_part['Mã sản phẩm'] = inv_part['Mã sản phẩm'].astype(str).str.strip()
        inv_part['Ngày kiểm kê'] = pd.to_datetime(inv_part['Ngày kiểm kê'], errors='coerce')

        num_cols = [
            'Tồn kho thực tế', 'Hàng đang về', 'Hàng còn nợ chưa giao BO',
            'Hàng hư hỏng/cận hạn không thể bán', 'Tồn khả dụng',
            'Tổng sức chứa', 'Sức chứa còn lại', 'Vị thế tồn IP'
        ]
        for col in num_cols:
            if col in inv_part.columns:
                if col == 'Hàng hư hỏng/cận hạn không thể bán':
                    inv_part[col] = pd.to_numeric(inv_part[col], errors='coerce').fillna(0)
                else:
                    inv_part[col] = pd.to_numeric(inv_part[col], errors='coerce')

        balances = ['Tồn kho thực tế', 'Hàng đang về', 'Hàng còn nợ chưa giao BO']
        if inv_part[balances].isna().any().any():
            self.errors.append("Tồn kho thực tế, hàng đang về và BO phải có số hợp lệ ở mỗi SKU. Điền 0 nếu đã xác nhận bằng 0.")

        if 'Hàng hư hỏng/cận hạn không thể bán' not in inv_part.columns:
            inv_part['Hàng hư hỏng/cận hạn không thể bán'] = 0.0

        if 'Tồn khả dụng' not in inv_part.columns:
            inv_part['Tồn khả dụng'] = (inv_part['Tồn kho thực tế'] - inv_part['Hàng hư hỏng/cận hạn không thể bán']).clip(lower=0)
        else:
            inv_part['Tồn khả dụng'] = inv_part['Tồn khả dụng'].fillna(
                (inv_part['Tồn kho thực tế'] - inv_part['Hàng hư hỏng/cận hạn không thể bán']).clip(lower=0)
            )

        if (inv_part['Tồn kho thực tế'] < 0).any() or (inv_part['Hàng đang về'] < 0).any() or (inv_part['Hàng còn nợ chưa giao BO'] < 0).any():
            self.errors.append("Sheet tồn kho có giá trị tồn kho, hàng đang về hoặc BO bị âm (< 0).")

        if inv_part['Mã sản phẩm'].duplicated().any():
            self.errors.append("Sheet tồn kho có mã sản phẩm bị trùng lặp.")

        return inv_part.reset_index(drop=True), lot_df

    def load_economic_params(self):
        actual_name = self._resolve_sheet_name(ECON_SHEET)
        raw = pd.read_excel(self.excel_file, sheet_name=actual_name, header=None)
        header_row = self._detect_header_row(
            raw,
            expected_keywords=['Mã sản phẩm', 'Tên sản phẩm', 'Giá mua', 'Chi phí đặt hàng S', 'Lead time dự kiến'],
        )

        # Quét toàn bộ sheet (cả dưới bảng lẫn cột bên phải) để lấy Ngân sách tổng, N, Mức phục vụ
        self.global_params.update(self._extract_global_params(raw))

        aliases = {
            'Mã sản phẩm': ['Mã sản phẩm', 'Mã SKU', 'SKU', 'Mã hàng'],
            'Tên sản phẩm': ['Tên sản phẩm', 'Tên hàng', 'Sản phẩm'],
            'Danh mục': ['Danh mục', 'Nhóm hàng', 'Loại hàng'],
            'Đơn vị bán': ['Đơn vị bán', 'Đơn vị tính', 'ĐVT', 'Đơn vị', 'Unit'],
            'Nhà cung cấp chính': ['Nhà cung cấp chính', 'Nhà cung cấp', 'NCC'],
            'Chi phí đặt hàng S (đồng/lần)': ['Chi phí đặt hàng S (đồng/lần)', 'Chi phí đặt hàng S', 'Chi phí đặt hàng', 'S'],
            'Lead time dự kiến (ngày)': ['Lead time dự kiến (ngày)', 'Lead time dự kiến', 'Lead time', 'Thời gian giao hàng dự kiến', 'L'],
            'Số ngày hoạt động trong năm N': ['Số ngày hoạt động trong năm N', 'Số ngày hoạt động trong năm', 'Số ngày hoạt động', 'Số ngày làm việc', 'N'],
            'Chi phí lưu kho H (đồng/đơn vị/năm)': ['Chi phí lưu kho H (đồng/đơn vị/năm)', 'Chi phí lưu kho H', 'Chi phí lưu kho', 'H'],
            'Chi phí mua C (đồng/đơn vị)': [
                'Giá mua (đồng/đv)', 'Giá mua (đ/đv)', 'Chi phí mua C (đồng/đơn vị)',
                'Chi phí mua C', 'Chi phí mua (C)', 'Chi phí mua', 'Giá mua', 'Đơn giá mua', 'C'
            ],
            'Tỷ lệ lưu kho I (dạng thập phân)': ['I (%/năm)', 'Tỷ lệ lưu kho I (dạng thập phân)', 'Tỷ lệ lưu kho I', 'Tỷ lệ lưu kho', 'I'],
            'Lượng đặt hiện tại Q0 (đơn vị)': ['Lượng đặt hiện tại Q0 (đơn vị)', 'Lượng đặt hiện tại Q0', 'Lượng đặt hiện tại', 'Lượng đặt Q0', 'Q0'],
            'MOQ (đv bán)': ['MOQ (đv bán)', 'MOQ', 'Lượng đặt tối thiểu'],
            'Bội đặt (đv bán)': ['Bội đặt (đv bán)', 'Bội đặt', 'Bội số đặt hàng', 'Pack'],
            'Đv bán/thùng': ['Đơn vị bán/thùng', 'Đv bán/thùng', 'Quy đổi đơn vị'],
            'HSD danh nghĩa (ngày)': ['HSD danh nghĩa (ngày)', 'HSD danh nghĩa', 'Hạn sử dụng danh nghĩa', 'Hạn sử dụng (ngày)', 'HSD (ngày)'],
            #'HSD còn lại khi nhận (ngày)': ['HSD còn lại khi nhận hàng (ngày)', 'HSD còn lại khi nhận (ngày)', 'HSD còn lại khi nhận hàng', 'HSD còn lại khi nhận'],
            'HSD còn lại khi nhận hàng (ngày)': ['HSD còn lại khi nhận hàng (ngày)','HSD còn lại khi nhận (ngày)','HSD còn lại khi nhận hàng','HSD còn lại khi nhận'],
            'Ngừng bán trước HSD (ngày)': ['Ngừng bán trước HSD (ngày)', 'Ngừng bán trước HSD', 'Ngừng bán trước'],
            'Thời gian bán an toàn (ngày)': ['Thời gian bán an toàn (ngày)', 'Thời gian bán an toàn'],
            'Tỷ trọng bán': ['Tỷ trọng bán', 'Tỷ trọng doanh số', 'Tỷ trọng'],
            'Ngân sách SKU (đ)': ['Ngân sách SKU (đ)', 'Ngân sách SKU', 'Ngân sách theo SKU', 'Ngân sách'],
        }

        # Đọc bảng chính + tự động gộp bảng con xếp chồng theo Mã sản phẩm (ví dụ bảng HSD tách riêng ở dưới)
        df = self._parse_stacked_tables_by_sku(raw, header_row, aliases)
        if df.empty:
            raise ValueError(f"Sheet '{ECON_SHEET}' không có dữ liệu SKU hợp lệ.")

        df['Mã sản phẩm'] = df['Mã sản phẩm'].astype(str).str.strip()

        if 'Số ngày hoạt động trong năm N' not in df.columns:
            df['Số ngày hoạt động trong năm N'] = self.global_params.get('N', 250)
        else:
            df['Số ngày hoạt động trong năm N'] = pd.to_numeric(df['Số ngày hoạt động trong năm N'], errors='coerce').fillna(
                self.global_params.get('N', 250)
            )

        required = ['Mã sản phẩm', 'Chi phí đặt hàng S (đồng/lần)', 'Lead time dự kiến (ngày)']
        self._require_columns(df, required, ECON_SHEET)

        numeric_cols = [
            'Chi phí đặt hàng S (đồng/lần)', 'Lead time dự kiến (ngày)',
            'Số ngày hoạt động trong năm N', 'Chi phí lưu kho H (đồng/đơn vị/năm)',
            'Chi phí mua C (đồng/đơn vị)', 'Tỷ lệ lưu kho I (dạng thập phân)',
            'Lượng đặt hiện tại Q0 (đơn vị)', 'MOQ (đv bán)', 'Bội đặt (đv bán)',
            'Đv bán/thùng', 'HSD danh nghĩa (ngày)', 'HSD còn lại khi nhận hàng (ngày)',
            'Ngừng bán trước HSD (ngày)', 'Thời gian bán an toàn (ngày)',
            'Tỷ trọng bán', 'Ngân sách SKU (đ)'
        ]
        for col in numeric_cols:
            if col in df.columns:
                values = pd.to_numeric(df[col], errors='coerce')
                if col == 'Lượng đặt hiện tại Q0 (đơn vị)' and (df[col].notna() & values.isna()).any():
                    raise ValueError("Q0 đã khai báo phải là một số. Hãy để trống nếu chưa có dữ liệu.")
                df[col] = values

        # KIỂM TRA HSD CÒN LẠI KHI NHẬN HÀNG
        hsd_col = 'HSD còn lại khi nhận hàng (ngày)'

        if hsd_col not in df:
            df[hsd_col] = np.nan
        if df[hsd_col].isna().any():
            self.warnings.append("Thiếu HSD còn lại khi nhận. Trần hạn dùng chưa được đánh giá cho các SKU thiếu dữ liệu.")
        if (df[hsd_col].dropna() <= 0).any():
            raise ValueError("HSD còn lại khi nhận phải lớn hơn 0.")
        q0 = df.get('Lượng đặt hiện tại Q0 (đơn vị)', pd.Series(dtype=float)).dropna()
        if ((q0 <= 0) | ~np.isfinite(q0)).any():
            raise ValueError("Q0 đã khai báo phải là số hữu hạn lớn hơn 0.")

        # Quy đổi MOQ từ đơn vị nhập sang đơn vị bán nếu file dùng cột MOQ (đơn vị nhập)
        if 'MOQ (đv bán)' not in df.columns and 'MOQ (đơn vị nhập)' in df.columns:
            conv = pd.to_numeric(df.get('Đv bán/thùng', 1), errors='coerce').fillna(1)
            df['MOQ (đv bán)'] = pd.to_numeric(df['MOQ (đơn vị nhập)'], errors='coerce') * conv

        if df['Mã sản phẩm'].duplicated().any():
            self.errors.append("Sheet thông số kinh tế có mã sản phẩm bị trùng lặp.")

        has_h = 'Chi phí lưu kho H (đồng/đơn vị/năm)' in df.columns and df['Chi phí lưu kho H (đồng/đơn vị/năm)'].notna().any()
        has_ci = (
            'Chi phí mua C (đồng/đơn vị)' in df.columns and df['Chi phí mua C (đồng/đơn vị)'].notna().any()
            and 'Tỷ lệ lưu kho I (dạng thập phân)' in df.columns and df['Tỷ lệ lưu kho I (dạng thập phân)'].notna().any()
        )
        if not has_h and not has_ci:
            self.errors.append("Sheet thông số kinh tế cần cột H hoặc đủ cả Giá mua (C) và Tỷ lệ lưu kho (I).")

        if 'Ngân sách SKU (đ)' in df.columns and (df['Ngân sách SKU (đ)'].dropna() < 0).any():
            self.errors.append("Ngân sách SKU trong file không được âm (< 0).")

        return df

    
    def load_order_schedule(self, skus):
        """Đọc lịch đặt hàng và lượng đặt ghi nhận của chính sách A."""

        sheet = self.sheet_norm_map.get(
            self._norm_full('Lịch đặt Q0')
        )

        if sheet is None:
            return {}

        frame = pd.read_excel(
            self.excel_file, sheet_name=sheet
        ).dropna(how='all')

        frame.columns = [
            ' '.join(str(c).split())
            for c in frame.columns
        ]

        qty_col = 'Lượng đặt ghi nhận (đv bán)'

        required = [
            'Mã sản phẩm',
            'Mã đơn nhập',
            'Ngày đặt hàng',
            qty_col
        ]

        self._require_columns(frame, required, sheet)

        schedule = {}
        seen_orders = set()

        for sku, order_id, raw, raw_qty in frame[
            required
        ].itertuples(index=False, name=None):

            sku = str(sku).strip()

            if isinstance(raw, str):
                raw = raw.strip()
                date_format = (
                    '%Y-%m-%d' if '-' in raw
                    else '%d/%m/%Y'
                )
                day = pd.to_datetime(
                    raw, format=date_format,
                    errors='coerce'
                )
            else:
                day = pd.to_datetime(
                    raw, errors='coerce'
                )

            qty = pd.to_numeric(
                raw_qty, errors='coerce'
            )

            if (
                sku not in skus
                or pd.isna(day)
                or isinstance(raw, (float, int))
            ):
                raise ValueError(
                    f"Lịch đặt Q0: SKU hoặc ngày đặt "
                    f"không hợp lệ ({sku}, {raw})."
                )

            if (
                pd.isna(qty)
                or not math.isfinite(float(qty))
                or qty <= 0
                or not float(qty).is_integer()
            ):
                raise ValueError(
                    f"Lịch đặt Q0: lượng đặt không "
                    f"hợp lệ của {sku} ngày {day:%d/%m/%Y}."
                )

            if pd.isna(order_id) or not str(order_id).strip():
                raise ValueError(
                    f"Lịch đặt Q0: {sku} thiếu mã đơn nhập."
                )

            order_key = (sku, str(order_id).strip())

            if order_key in seen_orders:
                raise ValueError(
                    f"Lịch đặt Q0: trùng mã đơn {order_key}."
                )

            seen_orders.add(order_key)

            day = day.normalize()
            orders = schedule.setdefault(sku, {})

            if day in orders:
                raise ValueError(
                    f"Lịch đặt Q0: {sku} có nhiều đơn "
                    f"trong ngày {day:%d/%m/%Y}; "
                    "cần xử lý riêng số lần đặt hàng."
                )

            orders[day] = int(qty)

        return schedule


    def get_all_data(self):
        self.errors = []
        self.warnings = []
        self.global_params = {}

        sales = self.load_sales_data()
        imports = self.load_import_data()
        inventory, inventory_lots = self.load_inventory_data()
        economic = self.load_economic_params()

        # Kiểm tra khớp mã SKU giữa các sheet (Bước 2.1)
        econ_skus = set(economic['Mã sản phẩm'].dropna())
        sales_skus = set(sales['Mã sản phẩm'].dropna())
        inv_skus = set(inventory['Mã sản phẩm'].dropna())

        missing_in_sales = sorted(econ_skus - sales_skus)
        if missing_in_sales:
            self.errors.append(f"Các SKU có trong thông số kinh tế nhưng thiếu dữ liệu bán hàng: {', '.join(missing_in_sales)}.")

        missing_in_econ = sorted(sales_skus - econ_skus)
        if missing_in_econ:
            self.warnings.append(f"Các SKU có trong bán hàng nhưng chưa khai báo ở sheet thông số kinh tế: {', '.join(missing_in_econ)}.")

        missing_in_inv = sorted(econ_skus - inv_skus)
        if missing_in_inv:
            self.warnings.append(f"Các SKU thiếu dòng kiểm kê tồn kho hiện tại: {', '.join(missing_in_inv)}.")

        # Tính/chuẩn hóa tỷ trọng bán và phân bổ ngân sách tổng nếu có
        if 'Tỷ trọng bán' not in economic.columns or economic['Tỷ trọng bán'].isna().all():
            vol_map = sales.groupby('Mã sản phẩm')['Số lượng bán'].sum().to_dict()
            vols = economic['Mã sản phẩm'].map(vol_map).fillna(0.0)
            tot_vol = float(vols.sum())
            economic['Tỷ trọng bán'] = (vols / tot_vol) if tot_vol > 0 else (1.0 / max(len(economic), 1))
        else:
            w = economic['Tỷ trọng bán'].fillna(0.0)
            s_w = float(w.sum())
            if s_w > 0:
                economic['Tỷ trọng bán'] = w / s_w

        if 'total_budget' in self.global_params:
            tb = self.global_params['total_budget']
            if 'Ngân sách SKU (đ)' not in economic.columns or economic['Ngân sách SKU (đ)'].isna().all():
                economic['Ngân sách SKU (đ)'] = tb * economic['Tỷ trọng bán']
        elif 'Ngân sách SKU (đ)' in economic.columns and economic['Ngân sách SKU (đ)'].notna().any():
            self.global_params['total_budget'] = float(economic['Ngân sách SKU (đ)'].fillna(0).sum())

        if self.errors:
            raise ValueError("Dữ liệu không hợp lệ (Invalid):\n- " + "\n- ".join(self.errors))

        status = 'Warning' if self.warnings else 'Valid'
        return {
            'sales': sales,
            'imports': imports,
            'inventory': inventory,
            'inventory_lots': inventory_lots,
            'order_schedule': self.load_order_schedule(econ_skus),
            'economic': economic,
            'global_params': self.global_params,
            'validation': {
                'status': status,
                'errors': list(self.errors),
                'warnings': list(self.warnings),
            }
        }


def validate_and_apply_overrides(data, overrides):
    """Bước 2.3 & 2.4: Kiểm tra dữ liệu sau khi người dùng cập nhật trên hộp thoại."""
    if not overrides:
        return data

    econ = data['economic'].copy()
    inv = data['inventory'].copy()
    gparams = dict(data.get('global_params', {}))
    errors = []

    # 1. Ngân sách tổng -> phân bổ theo tỷ trọng bán hàng %
    raw_tb = overrides.get('total_budget')
    if raw_tb is not None and str(raw_tb).strip() != '':
        try:
            tb = float(raw_tb)
            if not math.isfinite(tb) or tb < 0:
                errors.append("Ngân sách tổng không được âm (< 0).")
            else:
                gparams['total_budget'] = tb
                weights = econ['Tỷ trọng bán'].fillna(0.0)
                w_sum = float(weights.sum())
                if w_sum > 0:
                    econ['Ngân sách SKU (đ)'] = tb * (weights / w_sum)
                else:
                    econ['Ngân sách SKU (đ)'] = tb / max(len(econ), 1)
        except (TypeError, ValueError):
            errors.append("Ngân sách tổng phải là số hợp lệ.")

    # 2. Cập nhật từng SKU nếu người dùng chỉnh tay
    sku_overrides = overrides.get('skus') or {}
    for sku, patch in sku_overrides.items():
        if not isinstance(patch, dict):
            continue
        e_mask = econ['Mã sản phẩm'] == sku
        i_mask = inv['Mã sản phẩm'] == sku

        def _num(key):
            v = patch.get(key)
            if v is None or str(v).strip() == '':
                return None
            val = float(v)
            if not math.isfinite(val):
                raise ValueError
            return val

        try:
            b_sku = _num('budget_sku')
            if b_sku is not None:
                if b_sku < 0:
                    errors.append(f"{sku}: Ngân sách SKU không được âm.")
                elif e_mask.any():
                    econ.loc[e_mask, 'Ngân sách SKU (đ)'] = b_sku

            price = _num('unit_price')
            if price is not None:
                if price <= 0:
                    errors.append(f"{sku}: Giá mua phải lớn hơn 0.")
                elif e_mask.any():
                    econ.loc[e_mask, 'Chi phí mua C (đồng/đơn vị)'] = price

            moq = _num('moq')
            if moq is not None:
                if moq < 0:
                    errors.append(f"{sku}: MOQ không được âm.")
                elif e_mask.any():
                    econ.loc[e_mask, 'MOQ (đv bán)'] = moq

            pack = _num('order_multiple')
            if pack is not None:
                if pack <= 0:
                    errors.append(f"{sku}: Bội đặt phải lớn hơn 0.")
                elif e_mask.any():
                    econ.loc[e_mask, 'Bội đặt (đv bán)'] = pack

            hsd = _num('shelf_life_days')
            stop_sell = _num('stop_sell_days')
            if hsd is not None and hsd <= 0:
                errors.append(f"{sku}: HSD còn lại khi nhận hàng phải lớn hơn 0 ngày.")
            if stop_sell is not None and stop_sell < 0:
                errors.append(f"{sku}: Thời gian ngừng bán trước HSD không được âm.")

            if e_mask.any():
                hsd_col = 'HSD còn lại khi nhận hàng (ngày)'
                stop_col = 'Ngừng bán trước HSD (ngày)'

                cur_hsd = (
                    hsd if hsd is not None
                    else econ.loc[e_mask, hsd_col].iloc[0]
                )

                cur_stop = (
                    stop_sell if stop_sell is not None
                    else econ.loc[e_mask, stop_col].iloc[0]
                )

                if pd.notna(cur_hsd) and pd.notna(cur_stop):
                    if float(cur_stop) >= float(cur_hsd):
                        errors.append(
                            f"{sku}: Thời gian ngừng bán phải "
                            f"nhỏ hơn HSD còn lại khi nhận hàng."
                        )

                if hsd is not None:
                    econ.loc[e_mask, hsd_col] = hsd

                if stop_sell is not None:
                    econ.loc[e_mask, stop_col] = stop_sell
            cap = _num('total_capacity')
            if cap is not None:
                if cap < 0:
                    errors.append(f"{sku}: Tổng sức chứa kho không được âm.")
                elif i_mask.any():
                    inv.loc[i_mask, 'Tổng sức chứa'] = cap
                    oh_tot = float(inv.loc[i_mask, 'Tồn kho thực tế'].iloc[0])
                    inv.loc[i_mask, 'Sức chứa còn lại'] = cap - oh_tot

            remaining = _num('remaining_capacity')
            if remaining is not None:
                if remaining < 0:
                    errors.append(f"{sku}: Sức chứa còn lại không được âm.")
                elif i_mask.any():
                    oh = float(inv.loc[i_mask, 'Tồn kho thực tế'].iloc[0])
                    inv.loc[i_mask, 'Tổng sức chứa'] = oh + remaining
                    inv.loc[i_mask, 'Sức chứa còn lại'] = remaining

            oh_avail = _num('on_hand_avail')
            if oh_avail is not None:
                if oh_avail < 0:
                    errors.append(f"{sku}: Tồn khả dụng không được âm.")
                elif i_mask.any():
                    bad_qty = float(inv.loc[i_mask, 'Hàng hư hỏng/cận hạn không thể bán'].iloc[0])
                    inv.loc[i_mask, 'Tồn khả dụng'] = oh_avail
                    inv.loc[i_mask, 'Tồn kho thực tế'] = oh_avail + bad_qty

            sr = _num('on_order')
            if sr is not None:
                if sr < 0:
                    errors.append(f"{sku}: Hàng đang về (SR) không được âm.")
                elif i_mask.any():
                    inv.loc[i_mask, 'Hàng đang về'] = sr

            bo = _num('backorder')
            if bo is not None:
                if bo < 0:
                    errors.append(f"{sku}: Hàng nợ chưa giao (BO) không được âm.")
                elif i_mask.any():
                    inv.loc[i_mask, 'Hàng còn nợ chưa giao BO'] = bo

        except ValueError:
            errors.append(f"{sku}: Giá trị cập nhật phải là số hợp lệ.")

    if errors:
        raise ValueError("Lỗi dữ liệu cập nhật:\n- " + "\n- ".join(errors))

    new_data = dict(data)
    new_data['economic'] = econ
    new_data['inventory'] = inv
    new_data['global_params'] = gparams
    return new_data
