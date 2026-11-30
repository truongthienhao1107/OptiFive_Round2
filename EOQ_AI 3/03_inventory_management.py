"""Quản trị tồn kho: ROP, EOQ và ràng buộc thực tế."""

import math
import pandas as pd

ROP_VAR_DEMAND = "var_demand"  # R = d_bar * L + Z * sigma_d * sqrt(L)
ROP_VAR_LEAD = "var_lead"      # R = d_bar * L_bar + Z * d_bar * sigma_L
ROP_VAR_BOTH = "var_both"      # R = d_bar * L_bar + Z * sqrt(sigma_d^2 * L_bar + sigma_L^2 * d_bar^2)

ROP_BASIC = "basic"
ROP_PROVISIONAL = "provisional"
MAX_SS_RELATIVE_ERROR = 0.05
VARIANCE_SHARE_THRESHOLD = 1 - (1 - MAX_SS_RELATIVE_ERROR) ** 2
MIN_DEMAND_DAYS = 28
MIN_LEAD_ORDERS = 5

ROP_LABELS = {
    ROP_BASIC: "ROP cơ bản",
    ROP_PROVISIONAL: "ROP tạm tính — chưa đủ căn cứ phân loại",
    ROP_VAR_DEMAND: "Nhu cầu biến đổi (R = d̄·L + Z·σd·√L)",
    ROP_VAR_LEAD: "Lead time biến đổi (R = d̄·L̄ + Z·d̄·σL)",
    ROP_VAR_BOTH: "Nhu cầu & lead time biến đổi (R = d̄·L̄ + Z·√(σd²·L̄ + σL²·d̄²))",
}


def compute_lead_time_stats(imports_df, sku_code, fallback_L, supplier=None, as_of=None):
    """Một quan sát = một đơn hoàn tất, theo NCC chính và ngày chốt."""
    fallback = float(fallback_L)
    def result(values, note, reliable=False):
        n = len(values)
        mean = float(pd.Series(values, dtype=float).mean()) if n else fallback
        sd = float(pd.Series(values, dtype=float).std(ddof=1)) if n >= 2 else None
        return dict(L_bar=mean, sigma_L=sd, n_orders=n,
                    has_sigma_L=reliable and n >= MIN_LEAD_ORDERS and mean > 0,
                    note=f"{note} | {n} đơn hoàn tất; L̄={mean:.2f} ngày",
                    supplier=str(supplier or ''), as_of=str(as_of or ''))
    required = {'Mã sản phẩm', 'Mã đơn nhập', 'Nhà cung cấp', 'Ngày đặt hàng',
                'Ngày nhận thực tế', 'Còn chờ (SR)', 'Thực nhận', 'Lượng đặt phân theo đợt'}
    if imports_df is None or not required.issubset(imports_df.columns):
        return result([], 'Thiếu cột lịch sử đơn nhập; dùng lead time dự kiến')
    if not supplier or pd.isna(supplier) or as_of is None or pd.isna(as_of):
        return result([], 'Thiếu nhà cung cấp chính hoặc ngày chốt; dùng lead time dự kiến')
    cutoff = pd.Timestamp(as_of).normalize()
    sub = imports_df[imports_df['Mã sản phẩm'].astype(str).str.strip() == str(sku_code).strip()].copy()
    sub = sub[sub['Nhà cung cấp'].astype(str).str.strip().str.casefold() == str(supplier).strip().casefold()]
    sub['Ngày đặt hàng'] = pd.to_datetime(sub['Ngày đặt hàng'], errors='coerce').dt.normalize()
    sub['Ngày nhận thực tế'] = pd.to_datetime(sub['Ngày nhận thực tế'], errors='coerce').dt.normalize()
    values = []
    for order, g in sub.groupby('Mã đơn nhập'):
        if not str(order).strip() or str(order).lower() == 'nan':
            continue
        g = g.drop_duplicates()
        start, end = g['Ngày đặt hàng'], g['Ngày nhận thực tế']
        pending = pd.to_numeric(g['Còn chờ (SR)'], errors='coerce')
        received = pd.to_numeric(g['Thực nhận'], errors='coerce')
        ordered = pd.to_numeric(g['Lượng đặt phân theo đợt'], errors='coerce')
        if (start.isna().any() or end.isna().any() or start.nunique() != 1
            or (end > cutoff).any() or (end < start).any()
            or pending.isna().any() or (pending != 0).any()
            or received.isna().any() or ordered.isna().any()
            or (ordered <= 0).any() or (received < ordered).any()):
            continue
        values.append(float((end.max() - start.iloc[0]).days))
    note = 'Lead time từ ngày đặt đến ngày nhận đủ đơn, theo NCC chính và ngày chốt'
    if len(values) < MIN_LEAD_ORDERS:
        note += f'; cần tối thiểu {MIN_LEAD_ORDERS} đơn để phân loại'
    return result(values, note, True)


def lead_stats_for_sku(imports_df, sku, econ, fc_info, inv_df=None):
    cutoff = fc_info.get('last_data_date')
    if inv_df is not None and 'Ngày kiểm kê' in inv_df.columns:
        dates = pd.to_datetime(inv_df.loc[inv_df['Mã sản phẩm'] == sku, 'Ngày kiểm kê'], errors='coerce').dropna()
        if not dates.empty:
            cutoff = min(pd.Timestamp(cutoff), dates.max()) if cutoff is not None else dates.max()
    return compute_lead_time_stats(imports_df, sku, econ.get('Lead time dự kiến (ngày)', 1),
                                   econ.get('Nhà cung cấp chính'), cutoff)


def variance_policy(d, sd, L, sl, z):
    """Bỏ thành phần phương sai nhỏ chỉ khi SS giảm không quá 5%."""
    d, sd, L, sl, z = map(float, (d, sd, L, sl, z))
    if not all(math.isfinite(v) and v >= 0 for v in (d, sd, L, sl, z)) or L <= 0:
        raise ValueError('Thông số ROP không hợp lệ; lead time phải lớn hơn 0.')
    vd, vl = L * sd**2, d**2 * sl**2
    total = vd + vl
    pd_share, pl_share = (vd/total, vl/total) if total else (0., 0.)
    if total == 0 or z == 0:
        mode, kept = ROP_BASIC, 0.
    elif pl_share <= VARIANCE_SHARE_THRESHOLD:
        mode, kept = ROP_VAR_DEMAND, vd
    elif pd_share <= VARIANCE_SHARE_THRESHOLD:
        mode, kept = ROP_VAR_LEAD, vl
    else:
        mode, kept = ROP_VAR_BOTH, total
    ss = z * math.sqrt(kept)
    full = z * math.sqrt(total)
    return dict(mode=mode, variance_d=vd, variance_L=vl, share_d=pd_share,
                share_L=pl_share, safety_stock=ss, rop_R=d*L+ss,
                ss_full=full, ss_error=(full-ss)/full if full else 0.,
                threshold=VARIANCE_SHARE_THRESHOLD, max_ss_error=MAX_SS_RELATIVE_ERROR)


def select_rop_mode(fc_info, lt_stats, z_value, daily_demand=None):
    def cv(mean, sd):
        try:
            mean, sd = float(mean), float(sd)
            return sd / mean if math.isfinite(mean) and math.isfinite(sd) and mean > 0 and sd >= 0 else None
        except (TypeError, ValueError):
            return None
    cd = cv(fc_info.get('mean_daily'), fc_info.get('std_daily'))
    cl = cv(lt_stats.get('L_bar'), lt_stats.get('sigma_L'))
    n = fc_info.get('n_observed_days', 0)
    missing = fc_info.get('so_ngay_thieu_du_lieu', 0)
    reasons = []
    if n < MIN_DEMAND_DAYS or missing or cd is None:
        reasons.append('Thiếu dữ liệu nhu cầu hợp lệ hoặc có ngày thiếu dòng bán')
    if not lt_stats.get('has_sigma_L') or cl is None:
        reasons.append('Thiếu lịch sử lead time đủ tin cậy')
    d = daily_demand if daily_demand is not None else fc_info.get('forecast_daily_avg', fc_info.get('mean_daily'))
    policy = {}
    if z_value is None:
        mode, reason = ROP_BASIC, 'Safety Stock đã tắt theo cài đặt'
    elif reasons:
        mode, reason = ROP_PROVISIONAL, '; '.join(reasons) + '; chỉ tham chiếu nhu cầu trong lead time'
    else:
        try:
            policy = variance_policy(d, fc_info.get('std_daily'), lt_stats.get('L_bar'), lt_stats.get('sigma_L'), z_value)
            mode = policy['mode']
            reason = (f"Tỷ trọng phương sai: nhu cầu {policy['share_d']:.2%}, lead time {policy['share_L']:.2%}; "
                      f"sai lệch SS so với C {policy['ss_error']:.2%}; ngưỡng bỏ qua {VARIANCE_SHARE_THRESHOLD:.2%}.")
        except (TypeError, ValueError, OverflowError):
            mode, reason = ROP_PROVISIONAL, 'Thông số phương sai không hợp lệ; ROP chỉ tham chiếu'
            reasons.append(reason)
    return dict(mode=mode, reason=reason, cv_d=cd, cv_L=cl, n_demand_days=n,
                n_orders=lt_stats.get('n_orders', 0), warnings=reasons, policy=policy)


def get_available_rop_options(sigma_d, lt_stats, z_value):
    """Trả về 3 option ROP theo trang 159-160 kèm trạng thái có đủ căn cứ hay không."""
    has_z = z_value is not None and math.isfinite(float(z_value)) and float(z_value) > 0
    has_sigma_d = sigma_d is not None and math.isfinite(float(sigma_d)) and float(sigma_d) >= 0
    has_sigma_L = bool(lt_stats.get("has_sigma_L")) and lt_stats.get("sigma_L") is not None

    options = []
    for mode, label in ROP_LABELS.items():
        if mode in (ROP_BASIC, ROP_PROVISIONAL):
            continue
        missing = []
        if not has_z:
            missing.append("chưa có hệ số mức phục vụ Z")
        if mode in (ROP_VAR_DEMAND, ROP_VAR_BOTH) and not has_sigma_d:
            missing.append("thiếu σd")
        if mode in (ROP_VAR_LEAD, ROP_VAR_BOTH) and not has_sigma_L:
            missing.append("thiếu σL (cần >= 5 đơn nhập)")

        enabled = len(missing) == 0
        options.append({
            "mode": mode,
            "label": label,
            "enabled": enabled,
            "reason": "Đủ căn cứ" if enabled else "Chưa đủ căn cứ: " + ", ".join(missing),
        })
    return options

def evaluate_rop_and_signal(eoq_row, fc_info, lt_stats, rop_mode, z_value):
    """Lấy EOQ lý thuyết & IP đã có từ 03_inventory_management, tính R theo lựa chọn,
    rồi so sánh IP với R để trả tín hiệu.
    """
    if eoq_row.get("Trạng thái tính toán") != "Thành công":
        return {
            "sku": eoq_row.get("Mã SKU"),
            "status": "error",
            "message": eoq_row.get("Trạng thái tính toán", "Không tính được EOQ."),
        }

    selection = select_rop_mode(fc_info, lt_stats, z_value, eoq_row.get("Nhu cầu/ngày d"))
    if rop_mode in (None, '', 'auto'):
        rop_mode = selection['mode']
    if rop_mode not in (ROP_BASIC, ROP_PROVISIONAL) and (z_value is None or not math.isfinite(float(z_value)) or float(z_value) <= 0):
        return {
            "sku": eoq_row["Mã SKU"],
            "status": "invalid_option",
            "message": "Chưa chọn mức phục vụ Z hợp lệ.",
        }

    z = float(z_value) if z_value is not None else 0.0
    d_bar = float(eoq_row["Nhu cầu/ngày d"])
    eoq_ref = float(eoq_row["EOQ Q* (đơn vị)"])
    ip = eoq_row.get("Vị thế tồn kho IP")

    L_bar = float(lt_stats["L_bar"])
    sigma_d = fc_info.get("std_daily")
    sigma_L = lt_stats.get("sigma_L")

    if rop_mode in (ROP_BASIC, ROP_PROVISIONAL):
        ss = 0.0
        rop_r = d_bar * L_bar
    elif rop_mode == ROP_VAR_DEMAND:
        if sigma_d is None or not math.isfinite(float(sigma_d)) or float(sigma_d) < 0:
            return {"sku": eoq_row["Mã SKU"], "status": "invalid_option", "message": "Thiếu σd hợp lệ."}
        sd = float(sigma_d)
        ss = z * sd * math.sqrt(max(L_bar, 0.0))
        rop_r = d_bar * L_bar + ss

    elif rop_mode == ROP_VAR_LEAD:
        if sigma_L is None or not math.isfinite(float(sigma_L)) or float(sigma_L) < 0:
            return {"sku": eoq_row["Mã SKU"], "status": "invalid_option", "message": "Thiếu σL hợp lệ."}
        sl = float(sigma_L)
        ss = z * d_bar * sl
        rop_r = d_bar * L_bar + ss

    elif rop_mode == ROP_VAR_BOTH:
        if (
            sigma_d is None or not math.isfinite(float(sigma_d)) or float(sigma_d) < 0
            or sigma_L is None or not math.isfinite(float(sigma_L)) or float(sigma_L) < 0
        ):
            return {"sku": eoq_row["Mã SKU"], "status": "invalid_option", "message": "Thiếu σd hoặc σL hợp lệ."}
        sd = float(sigma_d)
        sl = float(sigma_L)
        ss = z * math.sqrt((sd ** 2) * max(L_bar, 0.0) + (sl ** 2) * (d_bar ** 2))
        rop_r = d_bar * L_bar + ss

    else:
        return {"sku": eoq_row["Mã SKU"], "status": "invalid_option", "message": f"Chế độ ROP không hợp lệ: {rop_mode}"}

    if rop_mode == ROP_PROVISIONAL:
        signal_code = "INSUFFICIENT_BASIS"
        signal_text = "Chưa đủ căn cứ quyết định đặt lại; ROP chỉ tham chiếu"
    elif ip is None or not math.isfinite(float(ip)):
        signal_code = "MISSING_IP"
        signal_text = "Chưa đủ dữ liệu IP"
    else:
        ip_val = float(ip)
        if ip_val <= rop_r:
            signal_code = "REORDER"
            signal_text = f"CẦN ĐẶT LẠI (IP {ip_val:,.1f} <= R {rop_r:,.1f})"
        else:
            signal_code = "HOLD"
            signal_text = f"CHƯA CẦN ĐẶT LẠI (IP {ip_val:,.1f} > R {rop_r:,.1f})"

    return {
        "sku": eoq_row["Mã SKU"],
        "name": eoq_row.get("Tên sản phẩm", ""),
        "unit": eoq_row.get("Đơn vị", ""),
        "status": "ok",
        "rop_mode": rop_mode,
        "rop_label": ROP_LABELS[rop_mode],
        "eoq_theoretical": eoq_ref,
        "safety_stock": ss,
        "rop_R": rop_r,
        "ip": ip,
        "signal_code": signal_code,
        "signal_text": signal_text,
        "lt_note": lt_stats.get("note", ""),
        "selection": selection,
        "selection_reason": selection["reason"],
        "inputs": {"d": d_bar, "sd": sigma_d, "L": L_bar, "sl": sigma_L, "z": z},
    }


def evaluate_all_skus_rop(result_df, forecast_results, imports_df, econ_df, rop_mode="auto", z_value=None, inv_df=None):
    """Chạy đồng bộ cho toàn bộ bảng result_df (đầu ra của 03_inventory_management.py)."""
    econ_map = {}
    if econ_df is not None and not econ_df.empty and "Mã sản phẩm" in econ_df.columns:
        econ_map = {r["Mã sản phẩm"]: r for _, r in econ_df.iterrows()}

    rows = []
    for _, ser in result_df.iterrows():
        row = ser.astype(object).where(pd.notna(ser), None).to_dict()
        sku = row.get("Mã SKU")
        if row.get("Trạng thái tính toán") != "Thành công":
            rows.append({
                "sku": sku,
                "status": "skipped",
                "message": row.get("Trạng thái tính toán", "Không tính được EOQ."),
            })
            continue

        econ = econ_map.get(sku, {})
        L_fallback = econ.get("Lead time dự kiến (ngày)")
        if L_fallback is None or pd.isna(L_fallback):
            L_fallback = 1.0
        fc_info = forecast_results.get(sku, {})
        lt_stats = lead_stats_for_sku(imports_df, sku, econ, fc_info, inv_df)
        res = evaluate_rop_and_signal(row, fc_info, lt_stats, rop_mode, z_value)
        res['options'] = get_available_rop_options(fc_info.get('std_daily'), lt_stats, z_value)
        rows.append(res)
    return rows


# ===== EOQ =====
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
    def __init__(self, econ_df, inv_df, service_level_z=None, imports_df=None):
        self.econ_df = econ_df.copy()
        self.inv_df = inv_df.copy()
        self.imports_df = imports_df.copy() if imports_df is not None else None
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

            lt_stats = lead_stats_for_sku(self.imports_df, sku, econ, fc, self.inv_df)
            selection = select_rop_mode(fc, lt_stats, self.z, daily_demand)
            base_row = {
                'Mã SKU': sku, 'Tên sản phẩm': econ.get('Tên sản phẩm', ''),
                'Đơn vị': fc.get('Đơn vị', ''), 'Nhu cầu/ngày d': daily_demand,
                'EOQ Q* (đơn vị)': eoq, 'Vị thế tồn kho IP': None,
                'Trạng thái tính toán': 'Thành công',
            }
            rop_eval = evaluate_rop_and_signal(base_row, fc, lt_stats, 'auto', self.z)
            safety_stock = rop_eval['safety_stock']
            reorder_point = rop_eval['rop_R']
            rop_mode_label = rop_eval['rop_label']

            inv_rows = self.inv_df[self.inv_df['Mã sản phẩm'] == sku]
            inventory_position = None
            reorder_now = 'Chưa đủ dữ liệu tồn kho (cần OH, SR, BO)'
            reorder_reason = ''
            if not inv_rows.empty:
                inv = inv_rows.iloc[0]
                bo_col = 'Hàng còn nợ chưa giao BO'
                OH = float(inv.get('Tồn khả dụng', inv.get('Tồn kho thực tế', 0)))
                SR = float(inv.get('Hàng đang về', 0))
                BO = float(inv.get(bo_col, 0))
                inventory_position = OH + SR - BO
                if selection['mode'] == ROP_PROVISIONAL:
                    reorder_now = 'Chưa đủ căn cứ ROP'
                    reorder_reason = selection['reason']
                elif inventory_position <= reorder_point:
                    reorder_now = 'CẦN ĐẶT LẠI'
                    reorder_reason = f'IP {inventory_position:,.1f} <= ROP {reorder_point:,.1f}'
                else:
                    reorder_now = 'CHƯA CẦN ĐẶT LẠI'
                    reorder_reason = f'IP {inventory_position:,.1f} > ROP {reorder_point:,.1f}'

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
                'Chế độ ROP áp dụng': rop_mode_label,
                'Lý do chọn ROP': selection['reason'],
                'Mã chế độ ROP': selection['mode'],
                'CV nhu cầu': selection['cv_d'],
                'CV lead time': selection['cv_L'],
                'Số đơn lead time': selection['n_orders'],
                'Lead time ROP': lt_stats['L_bar'],
                'Sigma lead time ROP': lt_stats['sigma_L'],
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

# ===== Ràng buộc thực tế =====
"""Đánh giá 4 ràng buộc thực tế và tìm lượng đặt khả thi có chi phí phù hợp (Round 2)."""
import math
import pandas as pd


def _safe_float(val):
    if val is None or pd.isna(val):
        return None
    v = float(val)
    return v if math.isfinite(v) else None


def _estimate_fefo_inventory(sku, inv_row, lots_df, daily_demand, stop_sell_days):
    """Ước tính lượng hàng hiện có & đang về còn đủ hạn bán trước ngưỡng ngừng bán (FEFO)."""
    sr = _safe_float(inv_row.get('Hàng đang về')) or 0.0
    oh_avail = _safe_float(inv_row.get('Tồn khả dụng'))
    if oh_avail is None:
        oh_tot = _safe_float(inv_row.get('Tồn kho thực tế')) or 0.0
        bad = _safe_float(inv_row.get('Hàng hư hỏng/cận hạn không thể bán')) or 0.0
        oh_avail = max(0.0, oh_tot - bad)

    if lots_df is None or lots_df.empty or 'Mã sản phẩm' not in lots_df.columns:
        return oh_avail + sr, f"Ước tính từ tồn khả dụng ({oh_avail:,.0f}) + hàng đang về ({sr:,.0f}) [chưa có chi tiết từng lô]"

    sub = lots_df[lots_df['Mã sản phẩm'] == sku]
    if sub.empty or 'Ngày còn hạn' not in sub.columns:
        return oh_avail + sr, f"Ước tính từ tồn khả dụng ({oh_avail:,.0f}) + hàng đang về ({sr:,.0f})"

    usable_from_lots = 0.0
    for _, lr in sub.iterrows():
        qty = _safe_float(lr.get('Khả dụng')) or 0.0
        rem_days = _safe_float(lr.get('Ngày còn hạn')) or 0.0
        sellable_days = max(0.0, rem_days - stop_sell_days)
        if sellable_days > 0 and qty > 0:
            max_consumable = daily_demand * sellable_days if daily_demand > 0 else qty
            usable_from_lots += min(qty, max_consumable)

    total_fefo = usable_from_lots + sr
    note = (
        f"FEFO theo {len(sub)} lô hiện có: {usable_from_lots:,.0f} đv bán kịp trước hạn + "
        f"{sr:,.0f} đv đang về = {total_fefo:,.0f} đv"
    )
    return total_fefo, note


def evaluate_sku_feasibility(eoq_row, econ_row, inv_row, lots_df=None):
    """Đánh giá 4 tiêu chí trên EOQ lý thuyết và tìm Q khả thi tối ưu chi phí."""
    sku = eoq_row.get('Mã SKU')
    if eoq_row.get('Trạng thái tính toán') != 'Thành công':
        return {
            'sku': sku,
            'status': 'skipped',
            'message': eoq_row.get('Trạng thái tính toán', 'Không đủ dữ liệu tính EOQ.'),
        }

    unit = eoq_row.get('Đơn vị', 'đơn vị')
    eoq = float(eoq_row['EOQ Q* (đơn vị)'])
    D = float(eoq_row['Nhu cầu năm D'])
    S = float(econ_row['Chi phí đặt hàng S (đồng/lần)'])
    H = float(eoq_row['Chi phí lưu kho H'])
    d_bar = float(eoq_row['Nhu cầu/ngày d'])
    L = float(econ_row.get('Lead time dự kiến (ngày)') or 0.0)
    rop = float(eoq_row['Điểm đặt lại ROP'])
    ip = _safe_float(eoq_row.get('Vị thế tồn kho IP'))

    price = _safe_float(econ_row.get('Chi phí mua C (đồng/đơn vị)'))
    budget_sku = _safe_float(econ_row.get('Ngân sách SKU (đ)'))
    weight_pct = (_safe_float(econ_row.get('Tỷ trọng bán')) or 0.0) * 100.0

    moq = _safe_float(econ_row.get('MOQ (đv bán)')) or 0.0
    pack = _safe_float(econ_row.get('Bội đặt (đv bán)')) or 1.0
    if pack <= 0:
        pack = 1.0

    oh_total = _safe_float(inv_row.get('Tồn kho thực tế')) or 0.0
    sr = _safe_float(inv_row.get('Hàng đang về')) or 0.0
    total_cap = _safe_float(inv_row.get('Tổng sức chứa'))

    hsd_days = _safe_float(econ_row.get('HSD còn lại khi nhận hàng (ngày)'))
    stop_sell_days = _safe_float(econ_row.get('Ngừng bán trước HSD (ngày)')) or 0.0

    # --- Tính 4 giới hạn biên ---
    # 1. Ngân sách (Cứng)
    q_budget = None
    if budget_sku is not None and price is not None and price > 0:
        q_budget = math.floor(budget_sku / price)

    # 2. Sức chứa kho (Cứng - công thức bảo thủ: OH + SR + Q <= Tổng sức chứa)
    q_capacity = None
    if total_cap is not None:
        q_capacity = max(0, math.floor(total_cap - oh_total - sr))

    # 3. Hạn sử dụng (Ước tính - FEFO)
    q_shelf = None
    shelf_basis = "Chưa khai báo HSD còn lại khi nhận"
    if hsd_days is not None and hsd_days > 0:
        safe_sell_days = max(0.0, hsd_days - stop_sell_days)
        demand_before_expiry = d_bar * safe_sell_days
        fefo_existing, fefo_note = _estimate_fefo_inventory(sku, inv_row, lots_df, d_bar, stop_sell_days)
        q_shelf = max(0, math.floor(demand_before_expiry - fefo_existing))
        shelf_basis = (
            f"Ước tính: HSD {hsd_days:.0f} ngày - ngừng bán trước {stop_sell_days:.0f} ngày = "
            f"{safe_sell_days:.0f} ngày bán × {d_bar:.1f} {unit}/ngày = {demand_before_expiry:,.0f} {unit}; "
            f"trừ tồn FEFO ({fefo_existing:,.0f} {unit}) -> trần {q_shelf:,} {unit}. ({fefo_note})"
        )

    # --- Đánh giá 4 tiêu chí đối với EOQ lý thuyết Q* ---
    criteria = []

    # Tiêu chí 1: Ngân sách
    if q_budget is None:
        criteria.append({
            'key': 'budget', 'name': 'Ngân sách', 'type': 'Ràng buộc cứng',
            'passed': True, 'has_limit': False, 'limit_q': None,
            'detail': 'Chưa giới hạn ngân sách (hoặc thiếu đơn giá mua).',
        })
    else:
        ok_b = (eoq * price) <= budget_sku + 1e-6
        criteria.append({
            'key': 'budget', 'name': 'Ngân sách', 'type': 'Ràng buộc cứng',
            'passed': ok_b, 'has_limit': True, 'limit_q': q_budget,
            'detail': (
                f"Đạt (chi phí đơn EOQ {eoq * price:,.0f}đ <= {budget_sku:,.0f}đ, tỷ trọng {weight_pct:.1f}%; trần {q_budget:,} {unit})"
                if ok_b else
                f"EOQ vượt giới hạn ngân sách ({eoq * price:,.0f}đ > {budget_sku:,.0f}đ; tối đa {q_budget:,} {unit})"
            ),
        })

    # Tiêu chí 2: Sức chứa kho
    if q_capacity is None:
        criteria.append({
            'key': 'capacity', 'name': 'Sức chứa kho', 'type': 'Ràng buộc cứng',
            'passed': True, 'has_limit': False, 'limit_q': None,
            'detail': 'Chưa khai báo tổng sức chứa kho.',
        })
    else:
        ok_c = (oh_total + sr + eoq) <= total_cap + 1e-6
        criteria.append({
            'key': 'capacity', 'name': 'Sức chứa kho', 'type': 'Ràng buộc cứng',
            'passed': ok_c, 'has_limit': True, 'limit_q': q_capacity,
            'detail': (
                f"Đạt (OH {oh_total:,.0f} + SR {sr:,.0f} + EOQ {eoq:,.0f} <= {total_cap:,.0f} {unit}; trần {q_capacity:,} {unit})"
                if ok_c else
                f"EOQ vượt giới hạn sức chứa (cần {oh_total + sr + eoq:,.0f} > {total_cap:,.0f} {unit}; trần {q_capacity:,} {unit})"
            ),
        })

    # Tiêu chí 3: MOQ & Bội đặt
    is_multiple = abs((eoq / pack) - round(eoq / pack)) < 1e-6 if pack > 1 else True
    ok_m = (eoq >= moq - 1e-6) and is_multiple
    criteria.append({
        'key': 'moq', 'name': 'MOQ & Bội đặt', 'type': 'Ràng buộc cứng',
        'passed': ok_m, 'has_limit': moq > 0 or pack > 1, 'limit_q': moq,
        'detail': (
            f"Đạt (EOQ {eoq:,.0f} >= MOQ {moq:,.0f}, bội đặt {pack:,.0f} {unit})"
            if ok_m else
            f"Chưa đạt quy cách đặt (EOQ {eoq:,.1f} so với MOQ {moq:,.0f}, bội đặt {pack:,.0f} {unit})"
        ),
    })

    # Tiêu chí 4: Hạn sử dụng (Giới hạn ước tính)
    if q_shelf is None:
        criteria.append({
            'key': 'shelf_life', 'name': 'Hạn sử dụng', 'type': 'Giới hạn ước tính',
            'passed': True, 'has_limit': False, 'limit_q': None,
            'detail': 'Chưa khai báo hạn sử dụng.',
        })
    else:
        ok_s = eoq <= q_shelf + 1e-6
        criteria.append({
            'key': 'shelf_life', 'name': 'Hạn sử dụng', 'type': 'Giới hạn ước tính',
            'passed': ok_s, 'has_limit': True, 'limit_q': q_shelf,
            'detail': (
                f"Đạt (EOQ {eoq:,.0f} <= mức trần ước tính {q_shelf:,} {unit})"
                if ok_s else
                f"EOQ vượt mức khuyến nghị hạn dùng ({eoq:,.0f} > trần ước tính {q_shelf:,} {unit})"
            ),
        })

    # --- Tìm Q khả thi tối ưu chi phí (min DS/Q + HQ/2) ---
    upper_bounds = []
    if q_budget is not None:
        upper_bounds.append(('Ngân sách', q_budget))
    if q_capacity is not None:
        upper_bounds.append(('Sức chứa kho', q_capacity))
    if q_shelf is not None:
        upper_bounds.append(('Hạn sử dụng (ước tính)', q_shelf))

    q_min_req = max(moq, pack) if moq > 0 else pack
    q_max_allow = min((b[1] for b in upper_bounds), default=math.ceil(max(eoq, q_min_req) / pack) * pack)

    # Convex annual cost: it suffices to test the two pack multiples around EOQ
    # clamped to the feasible interval, even for a very large warehouse.
    low = max(1, math.ceil((q_min_req - 1e-9) / pack))
    high = math.floor((q_max_allow + 1e-9) / pack)
    indices = (math.floor(eoq / pack), math.ceil(eoq / pack))
    candidates = [min(high, max(low, k)) * pack for k in indices] if low <= high else []
    if budget_sku is not None and (price is None or price <= 0):
        candidates = []

    conflicts = []
    if budget_sku is not None and (price is None or price <= 0):
        conflicts.append('Thiếu giá mua hợp lệ để kiểm tra ngân sách.')
    for bound_name, bound_val in upper_bounds:
        if q_min_req > bound_val + 1e-6:
            conflicts.append(
                f"Mức đặt tối thiểu ({q_min_req:,.0f} {unit} theo MOQ/bội đặt) vượt trần {bound_name} ({bound_val:,.0f} {unit})."
            )
    if not conflicts and not candidates:
        conflicts.append(
            f"Không tồn tại bội số của {pack:,.0f} {unit} nằm trong khoảng khả thi [{q_min_req:,.0f}, {q_max_allow:,.0f}]."
        )

    eoq_inv_cost = (D / eoq) * S + (eoq / 2.0) * H

    if not candidates:
        return {
            'sku': sku,
            'name': eoq_row.get('Tên sản phẩm', ''),
            'unit': unit,
            'status': 'ok',
            'feasible': False,
            'eoq_theoretical': eoq,
            'eoq_inv_cost': eoq_inv_cost,
            'recommended_Q': None,
            'recommended_inv_cost': None,
            'cost_diff_pct': None,
            'criteria': criteria,
            'shelf_basis': shelf_basis,
            'bounds': {
                'q_min_moq_pack': q_min_req,
                'q_budget': q_budget,
                'q_capacity': q_capacity,
                'q_shelf': q_shelf,
                'q_max_effective': q_max_allow if upper_bounds else None,
                'pack': pack,
            },
            'conflicts': conflicts,
            'stockout_warning': (
                "Không có phương án đặt hàng khả thi do xung đột ràng buộc. "
                "Quản lý cần cân nhắc nới ngân sách, giải phóng sức chứa kho, hoặc đàm phán giảm MOQ/bội đặt."
            ),
        }

    best_q = min(candidates, key=lambda q: (D / q) * S + (q / 2.0) * H)
    best_cost = (D / best_q) * S + (best_q / 2.0) * H
    cost_diff_pct = ((best_cost - eoq_inv_cost) / eoq_inv_cost * 100.0) if eoq_inv_cost > 0 else 0.0

    # --- Kiểm tra hậu nghiệm: Q khả thi có đủ duy trì đến kỳ bổ sung tiếp theo không? ---
    stockout_warning = None
    if d_bar > 0:
        days_covered_by_q = best_q / d_bar
        ip_after_order = (ip if ip is not None else (oh_total + sr)) + best_q
        total_days_covered = ip_after_order / d_bar
        if best_q < eoq * 0.85 and days_covered_by_q < max(L + 2.0, 5.0):
            stockout_warning = (
                f"Cảnh báo thiếu hàng dự kiến: Q khả thi ({best_q:,.0f} {unit}) thấp hơn EOQ ({eoq:,.0f} {unit}), "
                f"chỉ đáp ứng khoảng {days_covered_by_q:.1f} ngày bán (tổng tồn sau đặt đáp ứng {total_days_covered:.1f} ngày). "
                "Cần rút ngắn chu kỳ đặt hàng, chia nhiều đợt giao hoặc bổ sung nguồn lực."
            )
        elif eoq_row.get('Mã chế độ ROP') != 'provisional' and ip is not None and ip <= rop and ip_after_order <= rop:
            stockout_warning = (
                f"Cảnh báo thiếu hàng nghiêm trọng: Ngay cả khi đặt thêm {best_q:,.0f} {unit}, "
                f"vị thế tồn kho ({ip_after_order:,.0f} {unit}) vẫn chưa vượt điểm đặt lại ROP ({rop:,.1f} {unit})."
            )

    return {
        'sku': sku,
        'name': eoq_row.get('Tên sản phẩm', ''),
        'unit': unit,
        'status': 'ok',
        'feasible': True,
        'eoq_theoretical': eoq,
        'eoq_inv_cost': eoq_inv_cost,
        'recommended_Q': best_q,
        'recommended_inv_cost': best_cost,
        'cost_diff_pct': cost_diff_pct,
        'criteria': criteria,
        'shelf_basis': shelf_basis,
        'bounds': {
            'q_min_moq_pack': q_min_req,
            'q_budget': q_budget,
            'q_capacity': q_capacity,
            'q_shelf': q_shelf,
            'q_max_effective': q_max_allow if upper_bounds else None,
            'pack': pack,
        },
        'conflicts': [],
        'stockout_warning': stockout_warning,
    }


def evaluate_all_feasibility(data, result_df):
    """Chạy đánh giá khả thi 4 ràng buộc cho toàn bộ SKU trong result_df."""
    econ_map = {r['Mã sản phẩm']: r for _, r in data['economic'].iterrows()}
    inv_map = {r['Mã sản phẩm']: r for _, r in data['inventory'].iterrows()}
    lots_df = data.get('inventory_lots')

    out = []
    for _, ser in result_df.iterrows():
        row = ser.astype(object).where(pd.notna(ser), None).to_dict()
        sku = row.get('Mã SKU')
        econ_r = econ_map.get(sku, {})
        inv_r = inv_map.get(sku, {})
        out.append(evaluate_sku_feasibility(row, econ_r, inv_r, lots_df=lots_df))
    return out
