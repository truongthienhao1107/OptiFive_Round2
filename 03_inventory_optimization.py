import math
import pandas as pd

S_COL = 'Chi phí đặt hàng S (đồng/lần)'
H_COL = 'Chi phí lưu kho H (đồng/đơn vị/năm)'
C_COL = 'Chi phí mua C (đồng/đơn vị)'
I_COL = 'Tỷ lệ lưu kho I (dạng thập phân)'
N_COL = 'Số ngày hoạt động trong năm N'
L_COL = 'Lead time dự kiến (ngày)'
Q0_COL = 'Lượng đặt hiện tại Q0 (đơn vị)'

class InventoryOptimizer:
    def __init__(self, econ_df, inv_df, service_level_z=None):
        self.econ_df = econ_df.copy()
        self.inv_df = inv_df.copy()
        self.z = service_level_z

    @staticmethod
    def _positive(value, label, sku):
        if pd.isna(value) or float(value) <= 0:
            raise ValueError(f"SKU {sku}: {label} phải lớn hơn 0 và không được để trống.")
        return float(value)
    
    def calculate_optimization(self, forecast_results):
        records = []
        for sku, fc in forecast_results.items():
            econ_rows = self.econ_df[self.econ_df['Mã sản phẩm'] == sku]
            if econ_rows.empty:
                raise ValueError(f"Không có thông số kinh tế cho SKU {sku}.")
            econ = econ_rows.iloc[0]

            S = self._positive(econ[S_COL], 'Chi phí đặt hàng S', sku)
            
            N_val = econ.get(N_COL, 250)
            if pd.isna(N_val) or float(N_val) <= 0:
                N_val = 250
            N = float(N_val)

            L = float(econ[L_COL])
            if pd.isna(L) or L < 0:
                raise ValueError(f"SKU {sku}: Lead time L phải lớn hơn hoặc bằng 0.")

            H = econ.get(H_COL, float('nan'))
            if pd.isna(H):
                C_for_H = self._positive(econ.get(C_COL, float('nan')), 'Chi phí mua C', sku)
                I = self._positive(econ.get(I_COL, float('nan')), 'Tỷ lệ lưu kho I', sku)
                H = I * C_for_H
            H = self._positive(H, 'Chi phí lưu kho H', sku)

            D_month = float(fc.get('D_thang', fc['Tổng nhu cầu dự báo']))
            days_in_month = int(fc['Số ngày dự báo'])
            if days_in_month <= 0 or D_month < 0 or not math.isfinite(D_month):
                raise ValueError(f"SKU {sku}: nhu cầu dự báo tháng hoặc số ngày dự báo không hợp lệ.")
            daily_demand = D_month / days_in_month
            D = daily_demand * N
            if D <= 0:
                records.append({'Mã SKU': sku, 'Trạng thái tính toán': 'Chưa có nhu cầu dự báo (D = 0)'})
                continue

            eoq = math.sqrt((2 * D * S) / H)
            average_inventory = eoq / 2
            annual_ordering_cost = (D / eoq) * S
            annual_holding_cost = average_inventory * H
            annual_inventory_cost = annual_ordering_cost + annual_holding_cost
            orders_per_year = D / eoq
            days_between_orders = N / orders_per_year
            reorder_point_basic = daily_demand * L

            C = econ.get(C_COL, float('nan'))
            annual_purchase_cost = float(C) * D if pd.notna(C) and float(C) >= 0 else None
            annual_total_cost = (annual_inventory_cost + annual_purchase_cost
                                 if annual_purchase_cost is not None else None)

            Q0 = econ.get(Q0_COL, float('nan'))
            current_inventory_cost = None
            savings_amount = None
            savings_pct = None
            if pd.notna(Q0) and float(Q0) > 0:
                Q0 = float(Q0)
                current_inventory_cost = (D / Q0) * S + (Q0 / 2) * H
                savings_amount = current_inventory_cost - annual_inventory_cost
                savings_pct = (savings_amount / current_inventory_cost * 100
                               if current_inventory_cost else None)

            safety_stock = None
            reorder_point = reorder_point_basic
            if self.z is not None:
                sigma_d = float(fc.get('std_daily', 0) or 0)
                if sigma_d < 0:
                    raise ValueError(f"SKU {sku}: độ lệch chuẩn nhu cầu ngày không hợp lệ.")
                safety_stock = self.z * sigma_d * math.sqrt(L)
                reorder_point = reorder_point_basic + safety_stock

            inv_rows = self.inv_df[self.inv_df['Mã sản phẩm'] == sku]
            inventory_position = None
            reorder_now = 'Chưa đủ dữ liệu tồn kho (cần OH, SR, BO)'
            if not inv_rows.empty:
                inv = inv_rows.iloc[0]
                bo_col = 'Hàng còn nợ chưa giao BO'
                OH = float(inv.get('Tồn kho thực tế', 0))
                SR = float(inv.get('Hàng đang về', 0))
                BO = float(inv.get(bo_col, 0))
                inventory_position = OH + SR - BO
                reorder_reason = ''
                if inventory_position <= reorder_point:
                    reorder_now = 'CẦN ĐẶT LẠI'
                    reorder_reason = f'IP {inventory_position:,.0f} <= ROP {reorder_point:,.0f}'
                else:
                    reorder_now = 'CHƯA CẦN ĐẶT LẠI'
                    reorder_reason = f'IP {inventory_position:,.0f} > ROP {reorder_point:,.0f}'

            records.append({
                'Mã SKU': sku,
                'Tên sản phẩm': econ.get('Tên sản phẩm', ''),
                'Đơn vị': fc.get('Đơn vị', ''),
                'D tháng dự báo': D_month,
                'Số ngày dự báo': days_in_month,
                'Nhu cầu dự báo/ngày': daily_demand,
                'Nhu cầu năm D': D,
                'Chi phí lưu kho H': H,
                'EOQ Q* (đơn vị)': eoq,
                'Tồn kho bình quân Q*/2': average_inventory,
                'Chi phí đặt hàng năm': annual_ordering_cost,
                'Chi phí lưu kho năm': annual_holding_cost,
                'Chi phí đặt hàng + lưu kho': annual_inventory_cost,
                'Chi phí mua hàng CD': annual_purchase_cost,
                'Tổng chi phí năm TC': annual_total_cost,
                'Số lần đặt hàng/năm': orders_per_year,
                'Chu kỳ đặt hàng (ngày hoạt động)': days_between_orders,
                'Nhu cầu/ngày d': daily_demand,
                'Điểm đặt lại ROP': reorder_point,
                'Safety Stock SS': safety_stock,
                'Lượng đặt hiện tại Q0': Q0 if pd.notna(econ.get(Q0_COL, float('nan'))) else None,
                'Chi phí tồn kho tại Q0': current_inventory_cost,
                'Tiết kiệm so với Q0': savings_amount,
                'Tỷ lệ tiết kiệm (%)': savings_pct,
                'Vị thế tồn kho IP': inventory_position,
                'Khuyến nghị đặt ngay': reorder_now,
                'Lý do khuyến nghị': reorder_reason,
                'Trạng thái tính toán': 'Thành công'
            })
        return pd.DataFrame(records)