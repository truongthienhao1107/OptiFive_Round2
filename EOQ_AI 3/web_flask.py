"""
EOQ AI - Trang web dự báo nhu cầu & tối ưu EOQ (AI In Economics 2026 - HCMUTE)

CÁCH DÙNG
    1. Đặt file này cùng thư mục với các module 01–05
       và thư mục templates/, static/ từ static_templates.zip.
    2. pip install flask pandas numpy scikit-learn openpyxl   (thêm: google-genai nếu muốn dùng Gemini)
    3. python web_flask.py

Toàn bộ phép tính lấy từ các module trong dự án, web_flask.py không viết lại công thức EOQ cho phần chính.
"""
import importlib
import io
import math
import os
import sys
import tempfile
import threading
import webbrowser
import hashlib
import joblib
import sklearn
from pathlib import Path

import numpy as np
import pandas as pd
from flask import Flask, Response, jsonify, request, send_file, render_template

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

# Các module đặt tên bắt đầu bằng số nên phải import bằng importlib
data_loader_mod = importlib.import_module('01_data_loader')
demand_forecasting_mod = importlib.import_module('02_demand_forecasting')
inventory_opt_mod = importlib.import_module('03_inventory_management')
rop_scenarios_mod = importlib.import_module('03_inventory_management')
feasibility_mod = importlib.import_module('03_inventory_management')

policy_simulation = importlib.import_module('04_policy_simulation')

class LLMAdvisor:
    def __init__(self, api_key=None):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self.client = None
        if self.api_key:
            try:
                import google.genai as genai
                self.client = genai.Client(api_key=self.api_key)
            except ImportError:
                print("⚠️ Thư viện 'google-genai' chưa cài đặt. LLMAdvisor sẽ bỏ qua bước gọi API.")

    def generate_report(self, summary_dataframe):
        """Tạo báo cáo thông minh từ bảng kết quả tính toán"""
        if not self.client:
            return "💡 [Hệ thống đã hoàn thành tính toán định lượng chính xác ở Bước 3. Hãy bổ sung GEMINI_API_KEY để kích hoạt LLM phân tích]."

        data_summary_str = summary_dataframe.to_string(index=False)
        
        prompt = f"""
Bạn là một chuyên gia quản trị chuỗi cung ứng và kho hàng cho SMEs.
Hãy phân tích bảng kết quả tính toán EOQ và ROP dưới đây của doanh nghiệp:

{data_summary_str}

Yêu cầu báo cáo:
1. Tổng quan tình hình tồn kho các mặt hàng (Mặt hàng nào đang báo động cần đặt gấp?).
2. Giải thích ý nghĩa của chỉ số EOQ và ROP đối với nhà quản lý.
3. Phân tích kịch bản rủi ro (Ví dụ: Nếu thời gian giao hàng bị trễ thêm 2 ngày hoặc nhu cầu tăng 20% thì tác động thế nào?).
4. Đưa ra 3 hành động cụ thể doanh nghiệp cần thực hiện ngay.
"""
        response = self.client.models.generate_content(
            model='gemini-3.5-flash-lite',
            contents=prompt,
        )
        return response.text

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50 MB

Z_TABLE = {'90': 1.28, '95': 1.64, '99': 2.33}  # mức phục vụ -> z

# Trạng thái lưu trong bộ nhớ
STATE = {
    'loaded': False,
    'filename': None,
    'settings': {'model': 'Tự động (chọn theo kiểm định)', 'use_ss': True, 'service_level': '95'},
    'api_key': os.environ.get('GEMINI_API_KEY', ''),
    'data': None,
    'forecast_results': None,
    'forecast_table': None,
    'result_df': None,
    'econ_by_sku': {},
    'payload': None,
    'backtest': {'status': 'idle'},
    'bt_cache': None,
    'run_id': 0,
    'raw_data': None, 'feasibility': [], 'revision': 0, 'simulation': None
}
LOCK = threading.Lock()


# ----------------------------------------------------------------------------- tiện ích
def clean(obj):
    """Đổi numpy/pandas/NaN sang kiểu JSON an toàn."""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        return None if (math.isnan(obj) or math.isinf(obj)) else float(obj)
    if isinstance(obj, (pd.Timestamp,)):
        return obj.strftime('%Y-%m-%d')
    if isinstance(obj, np.bool_):
        return bool(obj)
    if obj is pd.NaT:
        return None
    return obj


def df_records(df):
    if df is None or df.empty:
        return []
    return clean(df.astype(object).where(pd.notna(df), None).to_dict(orient='records'))


def eoq_calc(D, S, H, d, L, N, z_sigma_term=0.0, Q0=None):
    """Chỉ dùng cho kịch bản what-if & đường cong chi phí (cùng công thức với bước 3)."""
    eoq = math.sqrt(2 * D * S / H)
    return {
        'eoq': eoq,
        'cost': (D / eoq) * S + (eoq / 2) * H,
        'orders': D / eoq,
        'tbo': N / (D / eoq),
        'rop': d * L + z_sigma_term,
    }


def _resolve_z(raw_z, use_ss, service_level):
    if raw_z is not None and str(raw_z).strip() != '':
        try:
            val = float(raw_z)
            if math.isfinite(val) and val > 0:
                return val
        except (TypeError, ValueError):
            pass
    if use_ss:
        return Z_TABLE.get(str(service_level), 1.64)
    return None


# ----------------------------------------------------------------------------- pipeline

CACHE_DIR = BASE_DIR / '.cache'
CACHE_DIR.mkdir(parents=True, exist_ok=True)

BACKTEST_LOCK = threading.Lock()


def _bt_key(path):
    h = hashlib.sha256()

    # Nhận diện nội dung file Excel
    h.update(Path(path).read_bytes())

    # Nhận diện phiên bản code dự báo và đọc dữ liệu
    for filename in (
        '01_data_loader.py',
        '02_demand_forecasting.py'
    ):
        h.update((BASE_DIR / filename).read_bytes())

    h.update(sklearn.__version__.encode())
    h.update(pd.__version__.encode())
    h.update(np.__version__.encode())

    return h.hexdigest()


def get_backtest(forecaster, path):
    key = _bt_key(path)
    cache_file = CACHE_DIR / f'backtest_{key}.joblib'

    with BACKTEST_LOCK:
        # Kiểm tra Cache trong RAM
        with LOCK:
            c = STATE.get('bt_cache')

            if c and c['key'] == key:
                return c['bt'], c['summ']

        # Kiểm tra Cache trên ổ cứng
        if cache_file.exists():
            try:
                bt, summ = joblib.load(cache_file)

                with LOCK:
                    STATE['bt_cache'] = {
                        'key': key,
                        'bt': bt,
                        'summ': summ
                    }

                print('[CACHE] Su dung ket qua backtest cu')
                return bt, summ

            except Exception:
                cache_file.unlink(missing_ok=True)

        # Chỉ chạy lại khi chưa có Cache
        print('[BACKTEST] Dang huan luyen mo hinh...')

        bt = forecaster.run_backtest()
        summ = forecaster.summarize_backtest(bt)

        # Lưu kết quả trên ổ cứng
        joblib.dump((bt, summ), cache_file)

        with LOCK:
            STATE['bt_cache'] = {
                'key': key,
                'bt': bt,
                'summ': summ
            }

        return bt, summ



def run_optimization_stage(data, forecaster, forecast_results, forecast_table, settings):
    z = Z_TABLE.get(settings['service_level'], 1.64) if settings['use_ss'] else None
    optimizer = inventory_opt_mod.InventoryOptimizer(
        data['economic'], data['inventory'], service_level_z=z, imports_df=data['imports']
    )
    result_df = optimizer.calculate_optimization(forecast_results)
    feasibility = feasibility_mod.evaluate_all_feasibility(data, result_df)
    payload = build_payload(data, forecaster, forecast_results, forecast_table, result_df, feasibility)
    return result_df, feasibility, payload


def run_pipeline_from_file(path, filename, settings, data=None, use_file_settings=True):
    """Bước 1-3 + đánh giá 4 ràng buộc thực tế."""
    if data is None:
        data = data_loader_mod.DataLoader(path).get_all_data()

    g_sl = data.get('global_params', {}).get('service_level')
    if use_file_settings and g_sl is not None:
        pct_key = str(int(round(float(g_sl) * 100)))
        if pct_key in Z_TABLE:
            settings['service_level'] = pct_key

    forecaster = demand_forecasting_mod.DemandForecaster(data['sales'], data['economic'])
    if settings['model'] == demand_forecasting_mod.MODEL_AUTO:
        bt, _summ = get_backtest(forecaster, path)
        best_models = forecaster.select_best_models(bt)
        forecast_results = forecaster.forecast_all(model_type=settings['model'], best_models=best_models)
    else:
        forecast_results = forecaster.forecast_all(model_type=settings['model'])
    forecast_table = forecaster.get_standard_forecast_table(results=forecast_results)

    result_df, feasibility, payload = run_optimization_stage(
        data, forecaster, forecast_results, forecast_table, settings
    )
    return data, forecaster, forecast_results, forecast_table, result_df, feasibility, payload
def build_import_stats(imports_df):
    """Thời gian giao hàng thực tế từ sheet nhập hàng (để cảnh báo lead time bất ổn)."""
    stats = {}
    if imports_df is None or imports_df.empty:
        return stats
    d = imports_df.dropna(subset=['Ngày đặt hàng', 'Ngày nhận thực tế']).copy()
    d['lt'] = (d['Ngày nhận thực tế'] - d['Ngày đặt hàng']).dt.days
    for sku, g in d.groupby('Mã sản phẩm'):
        stats[sku] = {
            'mean': float(g['lt'].mean()),
            'std': float(g['lt'].std()) if len(g) > 1 else 0.0,
            'max': float(g['lt'].max()),
            'n': int(len(g)),
        }
    return stats


def build_warnings(sku, row, econ, fc, imp):
    w = []
    if row.get('Trạng thái tính toán') != 'Thành công':
        w.append({'level': 'danger', 'text': row.get('Trạng thái tính toán', 'Không tính được')})
        return w
    if row.get('Mã chế độ ROP') == 'provisional':
        w.append({'level': 'warn', 'text': row.get('Lý do chọn ROP', 'ROP chỉ tham chiếu')})
    if fc['so_ngay_thieu_du_lieu'] > 0:
        w.append({'level': 'warn', 'text': f"Thiếu {fc['so_ngay_thieu_du_lieu']} ngày dữ liệu bán, hệ thống đã điền 0."})
    if fc.get('RF_khong_huan_luyen'):
        w.append({'level': 'warn', 'text': 'Random Forest chưa đủ mẫu để huấn luyện, đang dùng trung bình.'})
    if row.get('Chi phí mua hàng CD') is None:
        w.append({'level': 'info', 'text': 'Chưa có giá mua C: chưa tính được tiền hàng CD và tổng chi phí TC.'})
    if row.get('Vị thế tồn kho IP') is None:
        w.append({'level': 'info', 'text': 'Thiếu OH/SR/BO (cột "Hàng còn nợ chưa giao BO"): chưa kết luận đặt ngay.'})
    try:
        moq = float(econ.get('MOQ (đơn vị nhập)'))
        conv = float(econ.get('Quy đổi đơn vị', 1))
        if moq * conv > row['EOQ Q* (đơn vị)']:
            w.append({'level': 'warn', 'text': f"MOQ ({moq * conv:,.0f} {row.get('Đơn vị', '')}) lớn hơn EOQ "
                                               f"({row['EOQ Q* (đơn vị)']:,.0f}): phải đặt tối thiểu theo MOQ."})
    except (TypeError, ValueError):
        pass
    if imp:
        try:
            L = float(econ.get('Lead time dự kiến (ngày)'))
            if imp['mean'] > L + 0.5 or imp['std'] > 1.0:
                w.append({'level': 'warn', 'text': f"Giao hàng thực tế TB {imp['mean']:.1f} ngày (độ lệch {imp['std']:.1f}, "
                                                   f"tối đa {imp['max']:.0f}) so với lead time dự kiến {L:.0f} ngày."})
        except (TypeError, ValueError):
            pass
    return w


def cost_curve(D, S, H, eoq):
    q_min = max(int(round(eoq * 0.2)), 1)
    q_max = max(int(round(eoq * 3)), q_min + 1)
    qs = np.arange(q_min, q_max + 1, 1, dtype=float)
    return {
        'q': [int(q) for q in qs],
        'order': [float((D / q) * S) for q in qs],
        'hold': [float((q / 2) * H) for q in qs],
        'total': [float((D / q) * S + (q / 2) * H) for q in qs],
    }


def compare_options(D, S, H, eoq, Q0=None):
    rows = []
    opts = [
        ('Đặt ít hơn EOQ (50%)', eoq * 0.5),
        ('Đặt ít hơn EOQ (75%)', eoq * 0.75),
        ('Đặt đúng EOQ', eoq),
        ('Đặt nhiều hơn EOQ (125%)', eoq * 1.25),
        ('Đặt nhiều hơn EOQ (150%)', eoq * 1.5),
    ]
    if Q0:
        opts.append(('Lượng đặt hiện tại Q0', Q0))
    base = (D / eoq) * S + (eoq / 2) * H
    for name, q in opts:
        oc, hc = (D / q) * S, (q / 2) * H
        rows.append({
            'name': name, 'q': q, 'orders': D / q, 'ordering': oc, 'holding': hc,
            'total': oc + hc, 'avg_inv': q / 2, 'extra_pct': (oc + hc - base) / base * 100,
        })
    return rows


def build_payload(data, forecaster, forecast_results, forecast_table, result_df, feasibility=None):
    econ_by_sku = {r['Mã sản phẩm']: r for _, r in data['economic'].iterrows()}
    imp_stats = build_import_stats(data['imports'])
    skus = []
    feas_by_sku = {f['sku']: f for f in (feasibility or [])}
    inv_by_sku = {r['Mã sản phẩm']: r for _, r in data['inventory'].iterrows()}
    
    for _, row in result_df.iterrows():
        row = row.astype(object).where(pd.notna(row), None).to_dict()
        sku = row['Mã SKU']
        fc = forecast_results[sku]
        econ = econ_by_sku.get(sku, {})
        item = {'sku': sku, 'row': row, 'warnings': build_warnings(sku, row, econ, fc, imp_stats.get(sku))}

        series, _ = forecaster._daily_series(data['sales'][data['sales']['Mã sản phẩm'] == sku])
        hist = series.tail(60)
        dfc = fc['daily_forecast']
        item['chart'] = {
            'hist_dates': [d.strftime('%d/%m') for d in hist.index],
            'hist_values': [float(v) for v in hist.values],
            'fc_dates': [d.strftime('%d/%m') for d in dfc.index],
            'fc_values': [round(float(v), 2) for v in dfc.values],
            'last_data': fc['last_data_date'].strftime('%d/%m/%Y'),
            'forecast_start': fc['forecast_start'].strftime('%d/%m/%Y'),
            'forecast_end': fc['forecast_end'].strftime('%d/%m/%Y'),
            'model': fc['Mô hình'],
            'monthly_total': fc['D_thang'],
            'missing_days': fc['so_ngay_thieu_du_lieu'],
            'std_daily': fc['std_daily'],
            'mean_daily': fc['mean_daily'],
        }
        if row.get('Trạng thái tính toán') == 'Thành công':
            H, S, D = row['Chi phí lưu kho H'], float(econ['Chi phí đặt hàng S (đồng/lần)']), row['Nhu cầu năm D']
            item['curve'] = cost_curve(D, S, H, row['EOQ Q* (đơn vị)'])
            item['options'] = compare_options(D, S, H, row['EOQ Q* (đơn vị)'], row.get('Lượng đặt hiện tại Q0'))
            item['params'] = {
                'S': S, 'H': H, 'D': D, 'd': row['Nhu cầu/ngày d'],
                'L': row['Lead time ROP'],
                'sigma_L': row.get('Sigma lead time ROP'),
                'N': float(econ.get('Số ngày hoạt động trong năm N') or 250),
                'sigma_d': fc['std_daily'],
            }
        inv_r = inv_by_sku.get(sku, {})
        item['feasibility'] = feas_by_sku.get(sku)
        item['info'] = {
            'name': row.get('Tên sản phẩm') or econ.get('Tên sản phẩm', ''), 'category': econ.get('Danh mục', ''),
            'unit': fc.get('Đơn vị', ''), 'import_unit': econ.get('Đơn vị nhập', ''),
            'conv': econ.get('Quy đổi đơn vị'),
            'moq': econ.get('MOQ (đv bán)'),
            'order_multiple': econ.get('Bội đặt (đv bán)'),
            'unit_price': econ.get('Chi phí mua C (đồng/đơn vị)'),
            'sales_weight': econ.get('Tỷ trọng bán'),
            'budget_sku': econ.get('Ngân sách SKU (đ)'),
            'total_capacity': inv_r.get('Tổng sức chứa'),
            'remaining_capacity': inv_r.get('Sức chứa còn lại'),
            'on_hand_avail': inv_r.get('Tồn khả dụng'),
            'on_order': inv_r.get('Hàng đang về'),
            'backorder': inv_r.get('Hàng còn nợ chưa giao BO'),
            'shelf_days': econ.get('HSD còn lại khi nhận hàng (ngày)'), 
            'stop_sell_days': econ.get('Ngừng bán trước HSD (ngày)'),
            'lead_time': econ.get('Lead time dự kiến (ngày)'),
            'S': econ.get('Chi phí đặt hàng S (đồng/lần)'),
        }
        skus.append(item)

    remaining = data.get('global_params', {}).get('total_budget')
    for it in sorted(skus, key=lambda x: x['sku']):
        signal = it['row'].get('Khuyến nghị đặt ngay')
        due = signal == 'CẦN ĐẶT LẠI'
        status, qty, cash = 'Cần xem xét', None, None
        if due:
            sku, f = it['sku'], it['feasibility']
            price = policy_simulation.number(it['info']['unit_price'])
            if remaining is not None and f and f.get('feasible') and price is not None and f['recommended_Q'] * price > remaining:
                e = econ_by_sku[sku].to_dict()
                e['Ngân sách SKU (đ)'] = min(remaining, policy_simulation.number(e.get('Ngân sách SKU (đ)'), remaining))
                f = feasibility_mod.evaluate_sku_feasibility(it['row'], e, inv_by_sku[sku], data.get('inventory_lots'))
                it['feasibility'] = f
            if f and f.get('feasible') and price is not None and price > 0:
                qty = f['recommended_Q']
                cash = qty * price
                status = 'Cần đặt'
                if remaining is not None:
                    remaining -= cash
        elif signal == 'CHƯA CẦN ĐẶT LẠI':
            status, qty, cash = 'Chưa cần đặt', 0, 0
        it['decision'] = dict(status=status, due=due, qty=qty, cash=cash)
    return {
        'skus': skus,
        'forecast_table': df_records(forecast_table),
        'summary': {
            'n_sales_rows': len(data['sales']), 'n_import_rows': len(data['imports']),
            'n_inventory_rows': len(data['inventory']), 'n_sku': len(data['economic']),
            'sales_from': data['sales']['Ngày bán'].min().strftime('%d/%m/%Y'),
            'sales_to': data['sales']['Ngày bán'].max().strftime('%d/%m/%Y'),
        },
        'global_params': data.get('global_params', {}), 'validation': data.get('validation', {'status': 'Valid', 'errors': [], 'warnings': []}),
    }


def start_backtest(run_id, forecaster, path):
    def worker():
        try:
            bt, summ = get_backtest(forecaster, path)
            with LOCK:
                if STATE['run_id'] != run_id:
                    return
                STATE['bt_df'], STATE['bt_summary'] = bt, summ
                STATE['backtest'] = {'status': 'done', 'summary': df_records(summ), 'detail': df_records(bt)}
        except Exception as e:  # noqa
            with LOCK:
                if STATE['run_id'] == run_id:
                    STATE['backtest'] = {'status': 'error', 'message': str(e)}

    with LOCK:
        STATE['backtest'] = {'status': 'running'}
    threading.Thread(target=worker, daemon=True).start()


def process_file(path, filename, data=None, raw_data=None, settings_override=None, expected_revision=None):
    with LOCK:
        settings = dict(STATE['settings'] if settings_override is None else settings_override)
    data, forecaster, fres, ftable, rdf, feas, payload = run_pipeline_from_file(
        path, filename, settings, data, use_file_settings=settings_override is None)
    with LOCK:
        if expected_revision is not None and STATE['revision'] != expected_revision:
            raise ValueError('Dữ liệu vừa thay đổi. Vui lòng áp dụng cài đặt lại.')
        STATE['revision'] += 1
        STATE['simulation'] = None
        STATE['run_id'] += 1
        run_id = STATE['run_id']
        STATE.update(
            settings=settings, loaded=True, filename=filename, raw_data=raw_data if raw_data is not None else data, data=data, forecaster=forecaster,
            forecast_results=fres, forecast_table=ftable, result_df=rdf,
            feasibility=feas, payload=payload,
            bt_df=None, bt_summary=None, source_path=str(path),
        )
    start_backtest(run_id, forecaster, path)

def state_response():
    with LOCK:
        if not STATE['loaded']:
            return {'loaded': False}
        return clean({
            'loaded': True, 'revision': STATE['revision'], 'filename': STATE['filename'], 'settings': STATE['settings'],
            'has_key': bool(STATE['api_key']),
            'comparison': STATE.get('simulation'), **STATE['payload'],
        })


# ----------------------------------------------------------------------------- Routes & API
@app.route('/')
def index():
    return render_template('login.html')


@app.route('/dashboard')
def dashboard():
    return Response(HTML, mimetype='text/html; charset=utf-8')


@app.route('/register')
def register():
    return render_template('register.html')


@app.route('/api/state')
def api_state():
    return jsonify(state_response())


def constraint_preview(data, filename):
    inv = data['inventory'].set_index('Mã sản phẩm').to_dict('index')
    rows = []
    for _, e in data['economic'].iterrows():
        sku = e['Mã sản phẩm']
        i = inv.get(sku, {})
        cap = i.get('Tổng sức chứa')
        remaining = max(0, cap - i.get('Tồn kho thực tế', 0)) if pd.notna(cap) else None
        hsd = e.get('HSD còn lại khi nhận hàng (ngày)')
        
        stop = e.get('Ngừng bán trước HSD (ngày)')
        stop = float(stop) if pd.notna(stop) else 0.0
        safe_days = max(0.0, float(hsd) - stop) if pd.notna(hsd) else None
        rows.append({'sku': sku, 'name': e.get('Tên sản phẩm', ''),
                     'budget_sku': e.get('Ngân sách SKU (đ)'), 'remaining_capacity': remaining,
                     'moq': e.get('MOQ (đv bán)'),
                     'shelf_life_days': hsd, 'safe_sell_days': safe_days})
    return clean({'filename': filename, 'validation': data['validation'], 'rows': rows})

@app.route('/api/upload', methods=['POST'])
def api_upload():
    try:
        f = request.files.get('file')
        if not f or not f.filename:
            raise ValueError('Chưa chọn file.')
        suffix = Path(f.filename).suffix.lower()
        if suffix not in ('.xlsx', '.xlsm', '.xls'):
            raise ValueError('Chỉ hỗ trợ file Excel.')
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            path = Path(tmp.name)
        f.save(path)
        name = f.filename
        data = data_loader_mod.DataLoader(path).get_all_data()
        with LOCK:
            STATE['pending'] = (path, name, data)
        return jsonify(constraint_preview(data, name))
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/constraints/current')
def api_constraints_current():
    with LOCK:
        if not STATE['loaded']:
            return jsonify({'error': 'Chưa có dữ liệu'}), 400
        return jsonify(constraint_preview(STATE['data'], STATE['filename']))

@app.route('/api/settings', methods=['POST'])
def api_settings():
    body = request.get_json(force=True)
    with LOCK:
        s = dict(STATE['settings'])
        if body.get('model') in ('Random Forest', 'Moving Average', demand_forecasting_mod.MODEL_AUTO):
            s['model'] = body['model']
        s['use_ss'] = bool(body.get('use_ss', s['use_ss']))
        if str(body.get('service_level')) in Z_TABLE:
            s['service_level'] = str(body['service_level'])
        if 'api_key' in body and body['api_key'] is not None:
            STATE['api_key'] = body['api_key'].strip()
        src, name, loaded = STATE.get('source_path'), STATE['filename'], STATE['loaded']
        revision, data, raw = STATE['revision'], STATE['data'], STATE.get('raw_data')
        if not loaded:
            STATE['settings'] = s
    if loaded and (body.get('rerun') or any(key in body for key in ('model', 'use_ss', 'service_level'))):
        try:
            process_file(src, name, data, raw, s, revision)
        except Exception as e:  # noqa
            return jsonify({'error': str(e)}), 400
    return jsonify(state_response())

@app.route('/api/constraints', methods=['POST'])
def api_constraints():
    b = request.get_json(force=True) or {}
    with LOCK:
        pending = STATE.get('pending') if b.get('pending') else None
        if b.get('pending') and pending is None:
            return jsonify({'error': 'Vui lòng tải lại Excel.'}), 400
        if pending:
            path, name, base = pending
        elif STATE['loaded']:
            path, name, base = STATE['source_path'], STATE['filename'], STATE['data']
        else:
            return jsonify({'error': 'Chưa có dữ liệu'}), 400
    try:
        patches = b.get('skus') or {}
        allowed = {'budget_sku', 'remaining_capacity', 'moq', 'shelf_life_days'}
        if not isinstance(patches, dict) or any(not isinstance(v, dict) or set(v)-allowed for v in patches.values()):
            raise ValueError('Chỉ được cập nhật 4 ràng buộc.')
        updated = base if b.get('use_default') else data_loader_mod.validate_and_apply_overrides(base, {'skus': patches})
        if b.get('preview'):
            return jsonify(constraint_preview(updated, name))
        if pending:
            process_file(path, name, updated, base)
            with LOCK:
                STATE.pop('pending', None)
        else:
            with LOCK:
                forecaster, fres, ftable, settings = STATE['forecaster'], STATE['forecast_results'], STATE['forecast_table'], dict(STATE['settings'])
            rdf, feas, payload = run_optimization_stage(updated, forecaster, fres, ftable, settings)
            with LOCK:
                if STATE['data'] is not base:
                    return jsonify({'error':'Dữ liệu đã đổi, vui lòng mở lại điều kiện.'}), 409
                STATE['revision'] += 1
                STATE['simulation'] = None
                STATE.update(data=updated, result_df=rdf, feasibility=feas, payload=payload)
        return jsonify(state_response())
    except Exception as e:
        return jsonify({'error': str(e)}), 400

@app.route('/api/backtest')
def api_backtest():
    with LOCK:
        return jsonify(clean(STATE['backtest']))


@app.route('/api/export')
def api_export():
    build_comparison_report = importlib.import_module('05_report_export').build_comparison_report
    with LOCK:
        if not STATE['loaded']:
            return jsonify({'error': 'Chưa có dữ liệu'}), 400
        sim = STATE.get('simulation')
        if not sim or sim.get('revision') != STATE['revision']:
            return jsonify({'error': 'Vui lòng chạy Mô phỏng & so sánh trên dữ liệu hiện tại trước khi xuất báo cáo.'}), 400
    try:
        buf = build_comparison_report(sim)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return send_file(buf, as_attachment=True, download_name='Ket_qua_EOQ.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route('/api/scenario', methods=['POST'])
def api_scenario():
    """Tính kịch bản riêng cho từng SKU được người dùng lựa chọn."""
    b = request.get_json(force=True)
    products = b.get('products') or []
    if not isinstance(products, list) or not products:
        return jsonify({'error': 'Vui lòng chọn ít nhất một sản phẩm.'}), 400

    with LOCK:
        if not STATE['loaded']:
            return jsonify({'error': 'Chưa có dữ liệu'}), 400
        payload = STATE['payload']
        z = Z_TABLE[STATE['settings']['service_level']] if STATE['settings']['use_ss'] else None

    selected = {it['sku']: it for it in payload['skus']}
    seen, rows, scenario_params = set(), [], []

    for item in products:
        sku = str(item.get('sku', '')).strip()
        if not sku or sku not in selected:
            return jsonify({'error': f'Mã sản phẩm không hợp lệ: {sku or "(trống)"}'}), 400
        if sku in seen:
            return jsonify({'error': f'Sản phẩm {sku} đang được chọn nhiều lần.'}), 400
        seen.add(sku)

        try:
            demand_pct = float(item.get('demand_pct', 20))
            lead_add = float(item.get('lead_add', 3))
            holding_pct = float(item.get('holding_pct', 0))
        except (TypeError, ValueError):
            return jsonify({'error': f'Thông số kịch bản của {sku} không hợp lệ.'}), 400

        dm, hm = 1 + demand_pct / 100, 1 + holding_pct / 100
        if dm <= 0 or hm <= 0 or lead_add < 0:
            return jsonify({'error': f'{sku}: nhu cầu và chi phí lưu kho phải lớn hơn -100%; số ngày giao trễ không được âm.'}), 400

        it = selected[sku]
        params = it.get('params')
        if not params:
            return jsonify({'error': f'{sku} không có đủ dữ liệu để tính EOQ/ROP.'}), 400

        r = it['row']
        base = eoq_calc(params['D'], params['S'], params['H'], params['d'], params['L'], params['N'])
        sc = eoq_calc(params['D'] * dm, params['S'], params['H'] * hm,
                      params['d'] * dm, params['L'] + lead_add, params['N'])
        # Kịch bản giữ nguyên chế độ phân loại gốc; thay đổi mức nhu cầu và L.
        # Giả định độ lệch chuẩn nhu cầu tăng cùng tỷ lệ nhu cầu, σL giữ nguyên.
        scenario_row = dict(r)
        scenario_row['Nhu cầu/ngày d'] = params['d'] * dm
        scenario_fc = {'std_daily': params['sigma_d'] * dm}
        scenario_lt = {'L_bar': params['L'] + lead_add, 'sigma_L': params['sigma_L']}
        mode = r['Mã chế độ ROP']
        evaluated = rop_scenarios_mod.evaluate_rop_and_signal(scenario_row, scenario_fc, scenario_lt, mode, z)
        rop0, rop1 = r['Điểm đặt lại ROP'], evaluated['rop_R']
        ip = r.get('Vị thế tồn kho IP')

        rows.append({
            'sku': sku, 'name': r.get('Tên sản phẩm'),
            'demand_pct': demand_pct, 'lead_add': lead_add, 'holding_pct': holding_pct,
            'eoq_base': base['eoq'], 'eoq_new': sc['eoq'],
            'rop_base': rop0, 'rop_new': rop1,
            'cost_base': base['cost'], 'cost_new': sc['cost'],
            'cost_change_pct': (sc['cost'] - base['cost']) / base['cost'] * 100,
            'ip': ip,
            'status_new': 'Chưa đủ căn cứ ROP; chỉ tham chiếu' if mode == 'provisional' else None if ip is None else (
                f'CẦN ĐẶT LẠI (Do IP: {ip:,.0f} <= ROP: {rop1:,.0f})' if ip <= rop1
                else f'CHƯA CẦN ĐẶT LẠI (Do IP: {ip:,.0f} > ROP: {rop1:,.0f})'
            ),
            'note': 'Giữ chế độ ROP gốc; thay đổi ROP ' + f"{rop1 - rop0:+,.0f}" + ' đơn vị',
        })
        scenario_params.append({
            'sku': sku, 'demand_pct': demand_pct,
            'lead_add': lead_add, 'holding_pct': holding_pct,
        })

    return jsonify(clean({'rows': rows, 'params': {'products': scenario_params}}))


@app.post('/api/policy_comparison')
def policy_comparison():
    body = request.get_json(silent=True) or {}
    with LOCK:
        if not STATE['loaded']:
            return jsonify(error='Chưa tải dữ liệu.'), 400
        revision, data = STATE['revision'], STATE['data']
        settings = dict(STATE['settings'])
        bt = STATE.get('bt_df')
        if settings['model'] == demand_forecasting_mod.MODEL_AUTO and bt is None:
            return jsonify(error='Đang tải kiểm định theo thời gian. Vui lòng chạy lại khi hoàn tất.'), 409
    try:
        settings['z'] = Z_TABLE[settings['service_level']] if settings['use_ss'] else None
        start, end = (pd.to_datetime(body[key], format='%Y-%m-%d', errors='raise') for key in ('start','end'))
        if start < data['sales']['Ngày bán'].min() or end > data['sales']['Ngày bán'].max():
            raise ValueError('Kỳ đánh giá phải nằm trong lịch sử bán hàng.')
        result = policy_simulation.simulate(data, settings, bt if bt is not None else pd.DataFrame(),
            start, end, body.get('sku') or None, float(body.get('target',95)))
    except (KeyError, TypeError, ValueError) as exc:
        return jsonify(error=str(exc)), 400
    with LOCK:
        if revision != STATE['revision']:
            return jsonify(error='Dữ liệu đã thay đổi. Hãy chạy lại mô phỏng.'), 409
        result['sku_filter'] = body.get('sku') or ''
        result['filename'] = STATE['filename']
        result['revision'] = revision
        STATE['simulation'] = result
    return jsonify(clean(result))


def decision_context():
    with LOCK:
        items, sim = STATE['payload']['skus'], STATE.get('simulation')
        name = STATE['filename']
    lines = [f'Tệp {name}. Đề xuất tại ngày chốt:']
    for it in items:
        d, f = it['decision'], it['feasibility'] or {}
        limits = [c['name'] for c in f.get('criteria', []) if c['has_limit'] and not c['passed']]
        lines.append(f"{it['sku']} {it['info']['name']} · {d['status']} · đặt {fmt(d['qty'])} {it['info']['unit']} · tiền hàng {fmt(d['cash'])} đ · điều chỉnh EOQ theo {', '.join(limits) or 'kết quả kiểm tra'}."
                     + ' '.join(f.get('conflicts', [])))
    if sim:
        lines.append(f"Mô phỏng {sim['start']} đến {sim['end']}, SKU {', '.join(sim['details'])}, mục tiêu đáp ứng {sim['target']}%.")
        for key, r in sim['summary'].items():
            lines.append(f"{key}: chi phí trong kỳ {fmt(r['cost'])} đ, đáp ứng {fmt(r['fill'],2)}%, {r['orders']} đơn, {r['rejected']} đề xuất bị từ chối, tiết kiệm so với A {fmt(r['saving'])} đ.")
        if sim['missing']:
            lines.append('Chưa có mốc A cho toàn phạm vi. ' + ', '.join(f'{sku} {why}' for sku, why in sim['missing'].items()))
        lines.append('Phương án đạt tiêu chí có chi phí thấp nhất: ' + (sim['winner'] or 'chưa có'))
    else:
        lines.append('Chưa có lần mô phỏng A/B/C trên dữ liệu hiện tại.')
    return '\n'.join(lines)


@app.route('/api/rop_options/<sku>')
def api_rop_options(sku):
    with LOCK:
        if not STATE['loaded']:
            return jsonify({'error': 'Chưa có dữ liệu'}), 400
        data = STATE['data']
        fres = STATE['forecast_results']
        use_ss = STATE['settings']['use_ss']
        svc = STATE['settings']['service_level']

    if sku not in fres:
        return jsonify({'error': f'Không tìm thấy SKU {sku}'}), 404

    z_val = Z_TABLE.get(svc, 1.64) if use_ss else None
    econ_rows = data['economic'][data['economic']['Mã sản phẩm'] == sku]
    L_exp = float(econ_rows.iloc[0]['Lead time dự kiến (ngày)']) if not econ_rows.empty else 1.0
    lt_stats = rop_scenarios_mod.lead_stats_for_sku(data['imports'], sku, econ_rows.iloc[0], fres[sku], data['inventory'])
    opts = rop_scenarios_mod.get_available_rop_options(fres[sku].get('std_daily'), lt_stats, z_val)
    return jsonify(clean({'sku': sku, 'z_value': z_val, 'lt_stats': lt_stats, 'options': opts, 'selection': rop_scenarios_mod.select_rop_mode(fres[sku], lt_stats, z_val)}))


@app.route('/api/rop_simulate', methods=['POST'])
def api_rop_simulate():
    b = request.get_json(silent=True) or {}
    try:
        d, sd, L, sl = (float(b[k]) for k in ('d', 'sd', 'L', 'sl'))
        z = Z_TABLE[str(b['service_level'])]
        out = rop_scenarios_mod.variance_policy(d, sd, L, sl, z)
        out['cv_d'] = sd/d if d > 0 else None
        out['cv_L'] = sl/L
        out['z'] = z
        return jsonify(clean(out))
    except (KeyError, TypeError, ValueError, OverflowError):
        return jsonify({'error': 'Thông số mô phỏng không hợp lệ.'}), 400


@app.route('/api/rop_evaluate', methods=['POST'])
def api_rop_evaluate():
    b = request.get_json(force=True) or {}
    sku = str(b.get('sku', '')).strip()
    rop_mode = str(b.get('rop_mode', '')).strip()

    with LOCK:
        if not STATE['loaded']:
            return jsonify({'error': 'Chưa có dữ liệu'}), 400
        data = STATE['data']
        fres = STATE['forecast_results']
        rdf = STATE['result_df']
        use_ss = STATE['settings']['use_ss']
        svc = STATE['settings']['service_level']

    matched = rdf[rdf['Mã SKU'] == sku]
    if matched.empty or sku not in fres:
        return jsonify({'error': f'Không đủ dữ liệu cho SKU {sku}'}), 404

    eoq_row = matched.iloc[0].astype(object).where(pd.notna(matched.iloc[0]), None).to_dict()
    econ_rows = data['economic'][data['economic']['Mã sản phẩm'] == sku]
    L_exp = float(econ_rows.iloc[0]['Lead time dự kiến (ngày)']) if not econ_rows.empty else 1.0
    lt_stats = rop_scenarios_mod.lead_stats_for_sku(data['imports'], sku, econ_rows.iloc[0], fres[sku], data['inventory'])
    effective_z = Z_TABLE.get(svc, 1.64) if use_ss else None

    out = rop_scenarios_mod.evaluate_rop_and_signal(eoq_row, fres[sku], lt_stats, 'auto', effective_z)
    if out.get('status') != 'ok':
        return jsonify(clean(out)), 400
    return jsonify(clean(out))


# ----------------------------------------------------------------------------- AI Advisor (Bước 4)
PROMPT_TEMPLATE = """
Bạn là chuyên gia quản trị tồn kho, tư vấn cho chủ cửa hàng bán lẻ thực phẩm và nước uống đóng gói/chai.

NHIỆM VỤ:
Dựa trên dữ liệu dự báo nhu cầu từ Machine Learning và kết quả EOQ/ROP, hãy hỗ trợ chủ cửa hàng quyết định nhập hàng sao cho đáp ứng nhu cầu, hạn chế thiếu hàng và giảm tổng chi phí tồn kho.

DỮ LIỆU HỆ THỐNG:
{data_summary_str}

DỮ LIỆU SO SÁNH PHƯƠNG ÁN (NẾU CÓ):
{scenario_summary_str}

QUY TẮC:
- Chỉ sử dụng số liệu đã cung cấp, không tự tính toán hoặc tạo số liệu mới.
- Không nhầm EOQ (lượng đặt mỗi lần) với nhu cầu cả tháng.
- Ưu tiên thực trạng tồn kho, chi phí và khả năng đáp ứng nhu cầu.
- Chỉ đánh giá sức chứa kho, hạn sử dụng, giao trễ hoặc nhu cầu tăng khi có dữ liệu tương ứng.
- Nếu thiếu dữ liệu, ghi ngắn gọn "Chưa đủ dữ liệu", không suy đoán.
- Không đề xuất phương án vi phạm ràng buộc kho hoặc hạn sử dụng.

HÃY BÁO CÁO THEO 4 PHẦN:

1. TÌNH TRẠNG TỒN KHO
- SKU nào cần đặt lại dựa trên IP và ROP?
- SKU nào có nguy cơ thiếu hàng hoặc tồn kho cao?

2. LƯỢNG ĐẶT HÀNG VÀ CHI PHÍ
- Nêu lượng đặt khả thi của các SKU cần ưu tiên. Phân biệt lô EOQ, lô khả thi, tín hiệu IP và tiền mua hàng.
- Phân biệt ước tính EOQ theo năm và kết quả mô phỏng trong kỳ. Chính sách A sử dụng ngày đặt và lượng đặt ghi nhận từ sheet Lịch đặt Q0. Nếu thiếu lịch đặt hoặc lượng đặt ghi nhận, không suy ra chính sách A hay mức tiết kiệm mô phỏng.
- Nhận xét mức tiết kiệm và sự phù hợp với cửa hàng.

3. SO SÁNH CHÍNH SÁCH TRONG KỲ
- Dùng kết quả lần mô phỏng đúng kỳ và phạm vi SKU. Ghi rõ phí đặt cộng lưu kho, tỷ lệ đáp ứng, số đơn và lý do từ chối nếu có.
- Nếu thiếu ngày đặt hoặc lượng đặt ghi nhận trong sheet Lịch đặt Q0, nêu phần thiếu và chỉ so sánh các chính sách đủ dữ liệu. Chỉ nêu mức tiết kiệm so với A nếu kết quả mô phỏng đã tính.

4. KHUYẾN NGHỊ HÀNH ĐỘNG
- Đề xuất 3 hành động ưu tiên cho chủ cửa hàng.
- Nêu rõ SKU, lượng nên đặt và thời điểm đặt nếu có đủ dữ liệu.
- Giải thích ngắn gọn lý do lựa chọn.

TRÌNH BÀY:
- Tiếng Việt, Markdown, dễ hiểu với chủ cửa hàng.
- Ngắn gọn, không lặp lại toàn bộ bảng số liệu.
- Khoảng 300 - 400 từ.
- Ưu tiên kết luận cụ thể, tránh giải thích lý thuyết dài.
"""


def fmt(v, d=0):
    return 'chưa có' if v is None else f"{v:,.{d}f}".replace(',', 'X').replace('.', ',').replace('X', '.')


def build_context(scenario=None):
    with LOCK:
        p = STATE['payload']
        bt = STATE['backtest']
        z = Z_TABLE[STATE['settings']['service_level']] if STATE['settings']['use_ss'] else None
        model = STATE['settings']['model']
        if model == demand_forecasting_mod.MODEL_AUTO:
            model = 'tự động chọn theo kiểm định WAPE (' + ', '.join(
                f"{it['sku']}={it['chart']['model']}" for it in p['skus']) + ')'
    lines = [
        f"Mô hình dự báo: {model}. Safety stock: {'bật (z=' + str(z) + ')' if z else 'tắt (EOQ/ROP cơ bản)'}.",
        "Giả định của nhóm: nhu cầu năm D = (dự báo tháng tới / số ngày tháng) x N; N lấy từ dữ liệu.",
        "",
        "KẾT QUẢ TỪNG SKU:",
    ]
    for it in p['skus']:
        r = it['row']
        if r.get('Trạng thái tính toán') != 'Thành công':
            lines.append(f"- {it['sku']}: {r.get('Trạng thái tính toán')}")
            continue
        lines.append(
            f"- {it['sku']} {r.get('Tên sản phẩm')}: D tháng dự báo={fmt(r['D tháng dự báo'], 1)} {r.get('Đơn vị')}, "
            f"EOQ={fmt(r['EOQ Q* (đơn vị)'], 1)}, ROP={fmt(r['Điểm đặt lại ROP'], 1)}, SS={fmt(r['Safety Stock SS'], 1)}, "
            f"chi phí đặt+lưu/năm={fmt(r['Chi phí đặt hàng + lưu kho'])}đ, TC đầy đủ={fmt(r['Tổng chi phí năm TC'])}, "
            f"Q0={fmt(r['Lượng đặt hiện tại Q0'])}, IP={fmt(r['Vị thế tồn kho IP'], 1)}, khuyến nghị='{r['Khuyến nghị đặt ngay']}', "
            f"số lần đặt/năm={fmt(r['Số lần đặt hàng/năm'], 1)}, chu kỳ={fmt(r['Chu kỳ đặt hàng (ngày hoạt động)'], 1)} ngày. "
            f"Chế độ ROP: {r.get('Chế độ ROP áp dụng')}; lý do: {r.get('Lý do chọn ROP')}. Cảnh báo: {'; '.join(w['text'] for w in it['warnings']) or 'không'}"
        )
    if bt.get('status') == 'done':
        for s in bt['summary']:
            if s['Mã SKU'] == 'Tất cả SKU':
                lines.append(
                    f"\nKiểm định ({s['Số tháng kiểm định']} lượt SKU-tháng): MAE MA={s['MAE MA']}, MAE RF={s['MAE RF']}, "
                    f"WAPE MA={s['WAPE MA (%)']}%, WAPE RF={s['WAPE RF (%)']}%, "
                    f"MAPE MA={s['MAPE MA (%)']}%, MAPE RF={s['MAPE RF (%)']}%."
                )
    if scenario:
        lines.append("\nKỊCH BẢN RỦI RO RIÊNG THEO SẢN PHẨM (tính bằng công thức):")
        for r in scenario['rows']:
            lines.append(
                f"- {r['sku']} ({r.get('name') or ''}): nhu cầu {r['demand_pct']:+.0f}%, "
                f"giao chậm {r['lead_add']:.0f} ngày, chi phí lưu kho {r['holding_pct']:+.0f}%; "
                f"EOQ {fmt(r['eoq_base'], 1)} -> {fmt(r['eoq_new'], 1)}; "
                f"ROP {fmt(r['rop_base'], 1)} -> {fmt(r['rop_new'], 1)}; "
                f"chi phí đặt+lưu {fmt(r['cost_base'])} -> {fmt(r['cost_new'])} "
                f"({r['cost_change_pct']:+.1f}%)."
            )
    return '\n'.join(lines)


def local_report(scenario=None):
    with LOCK:
        p = STATE['payload']
    ok = [it for it in p['skus'] if it['row'].get('Trạng thái tính toán') == 'Thành công']
    out = ["**Báo cáo tự động (chưa kết nối Gemini - chỉ tóm tắt số liệu đã tính)**", ""]
    out.append("**1. Tổng quan**")
    top = sorted(ok, key=lambda x: -x['row']['Chi phí đặt hàng + lưu kho'])[:3]
    out.append(f"- Đã tính EOQ cho {len(ok)}/{len(p['skus'])} mặt hàng.")
    out.append("- Nhóm chi phí đặt + lưu kho cao nhất: " + ', '.join(
        f"{t['sku']} ({fmt(t['row']['Chi phí đặt hàng + lưu kho'])}đ/năm)" for t in top) + '.')
    urgent = [it['sku'] for it in ok if it['row']['Khuyến nghị đặt ngay'] == 'CẦN ĐẶT LẠI']
    nodata = [it['sku'] for it in ok if it['row']['Vị thế tồn kho IP'] is None]
    out.append("- SKU đã đến điểm đặt lại: " + (', '.join(urgent) if urgent else 'không có SKU nào được xác định') + '.')
    if nodata:
        out.append(f"- Chưa đủ dữ liệu OH/SR/BO để kết luận đặt ngay: {len(nodata)} SKU. Hãy bổ sung cột \"Hàng còn nợ chưa giao BO\".")
    out += [
        "", "**2. Ý nghĩa**",
        "- EOQ trả lời câu hỏi *đặt bao nhiêu mỗi lần* để cân bằng chi phí đặt hàng và chi phí lưu kho.",
        "- ROP trả lời câu hỏi *khi nào đặt*: khi vị thế tồn kho IP chạm hoặc thấp hơn ROP.", "",
    ]
    if scenario:
        out.append("**3. Kịch bản rủi ro theo sản phẩm đã chọn**")
        for r in scenario['rows']:
            out.append(
                f"- {r['sku']}: nhu cầu {r['demand_pct']:+.0f}%, giao chậm {r['lead_add']:.0f} ngày, "
                f"chi phí lưu kho {r['holding_pct']:+.0f}%; EOQ {fmt(r['eoq_base'])} -> {fmt(r['eoq_new'])}, "
                f"ROP {fmt(r['rop_base'])} -> {fmt(r['rop_new'])}, chi phí {r['cost_change_pct']:+.1f}%."
            )
        out.append("")
    out.append("**4. Cảnh báo dữ liệu**")
    seen = set()
    for it in ok:
        for w in it['warnings']:
            if w['level'] in ('warn', 'danger'):
                out.append(f"- {it['sku']}: {w['text']}")
                seen.add(it['sku'])
    if not seen:
        out.append("- Không có cảnh báo nghiêm trọng.")
    return '\n'.join(out)



def llm_generate(prompt):
    with LOCK:
        key = STATE['api_key']

    if not key:
        return None, 'no_key'

    adv = LLMAdvisor(api_key=key)

    if not adv.client:
        return None, 'Chưa cài thư viện google-genai.'

    models = [
        'gemini-3.5-flash-lite',
        'gemini-3.8-flash',
        'gemini-3.5-flash'
    ]

    errors = []

    for model in models:
        try:
            resp = adv.client.models.generate_content(
                model=model,
                contents=prompt
            )

            if resp.text:
                print(f'[AI Advisor] Model: {model}')
                return resp.text, None

            errors.append(f'{model}: Phản hồi rỗng')

        except Exception as e:
            code = getattr(e, 'code', None)
            errors.append(f'{model}: {e}')

            if code not in (404, 429, 500, 502, 503, 504):
                break

            print(f'[AI Advisor] {model} không khả dụng, thử model tiếp theo.')

    return None, 'Lỗi gọi Gemini API: ' + ' | '.join(errors)


@app.route('/api/advisor', methods=['POST'])
def api_advisor():
    b = request.get_json(force=True)
    with LOCK:
        if not STATE['loaded']:
            return jsonify({'error': 'Chưa có dữ liệu'}), 400
    scenario = None
    if b.get('scenario'):
        with app.test_request_context('/api/scenario', method='POST', json=b['scenario']):
            scenario = api_scenario().get_json()

    if scenario and 'error' in scenario:
        return jsonify(scenario), 400
    ctx = build_context(scenario) + '\n' + decision_context()
    question = (b.get('question') or '').strip()
    scenario_str = str(scenario) if scenario else "Không có kịch bản rủi ro nào được chạy"

    full_prompt = PROMPT_TEMPLATE.format(
        data_summary_str=ctx,
        scenario_summary_str=scenario_str,
    )
    if question:
        full_prompt += f"\n\nCÂU HỎI CỦA CHỦ CỬA HÀNG:\n{question}\nChỉ trả lời trực tiếp câu hỏi này, ngắn gọn; không cần trình bày báo cáo 4 phần. Không tự tính hoặc tạo số liệu."

    text, err = llm_generate(full_prompt)
    if text:
        return jsonify({'text': text, 'source': 'gemini'})
    if question:
        msg = ('Chưa có Gemini API key nên chưa trả lời câu hỏi tự do được. Hãy nhập key.'
               if err == 'no_key' else err)
        return jsonify({'text': msg, 'source': 'none'})
    note = '' if err == 'no_key' else f"\n\n> {err}"
    return jsonify({'text': decision_context() + '\n\n' + local_report(scenario) + note, 'source': 'local'})


HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EOQ AI - Dự báo nhu cầu & EOQ</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js" defer onload="if(S)render()"></script>
<style>
:root{--g:#0f766e;--g2:#0d9488;--gd:#115e59;--g-soft:#ecfdf5;--ink:#0f172a;--mut:#64748b;--line:#e2e8f0;--bg:#f8fafc;--card:#fff;--cyan:#06b6d4;--warn:#d97706;--danger:#dc2626}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink);font-size:14px}
button{font-family:inherit;cursor:pointer}
header{height:68px;background:#fff;border-bottom:1px solid var(--line);display:flex;align-items:center;padding:0 26px;gap:14px;position:sticky;top:0;z-index:20}
.logo{display:flex;align-items:center;gap:10px;font-weight:800;font-size:19px;color:var(--g)}
.logo i{width:38px;height:38px;border-radius:11px;background:var(--g-soft);display:grid;place-items:center;border:1px solid #a7f3d0}
.logo-sub{color:#334155;font-weight:500;font-size:15px;padding-left:14px;border-left:1px solid var(--line)}
.sp{flex:1}
.pill{border:1px solid var(--line);background:#f1f5f9;border-radius:12px;padding:9px 16px;font-weight:600;font-size:13px;color:#334155;display:flex;gap:8px;align-items:center}
.pill.green{background:var(--g-soft);border-color:#a7f3d0;color:var(--g)}
.pill.dark{background:var(--gd);color:#fff;border-color:var(--gd)}
.wrap{display:flex;min-height:calc(100vh - 68px)}
aside{width:288px;background:#fff;border-right:1px solid var(--line);padding:22px 14px;display:flex;flex-direction:column;position:sticky;top:68px;height:calc(100vh - 68px)}
.nav-t{font-size:12px;letter-spacing:.08em;color:#94a3b8;font-weight:600;margin:0 14px 12px}
.nav{display:flex;align-items:center;gap:13px;width:100%;padding:13px 16px;border:0;background:none;border-radius:14px;font-size:15px;font-weight:500;color:#334155;margin-bottom:6px;text-align:left}
.nav:hover{background:#f1f5f9}
.nav.on{background:var(--g);color:#fff;font-weight:600}
.nav svg{width:19px;height:19px;flex:none}
.badge{margin-left:auto;font-size:10px;font-weight:700;background:#fef3c7;color:#92400e;padding:3px 8px;border-radius:6px;border:1px solid #fde68a}
.sidecard{margin-top:auto;border:1px solid var(--line);border-radius:14px;padding:14px;font-size:12px;color:var(--mut);line-height:1.5}
.sidecard b{display:flex;gap:8px;align-items:center;color:#334155;font-size:13px;margin-bottom:4px}
main{flex:1;padding:28px 26px 50px;min-width:0}
.ph{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:22px;flex-wrap:wrap}
h1{font-size:28px;font-weight:700;letter-spacing:-.01em}
.sub{color:var(--mut);margin-top:6px}
select,input[type=number],input[type=password],input[type=text]{font-family:inherit;border:1px solid var(--line);border-radius:12px;padding:10px 14px;font-size:14px;background:#fff;color:var(--ink)}
.page{display:none}.page.on{display:block}
.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:22px;margin-bottom:22px}
.grid2{display:grid;grid-template-columns:1.9fr 1fr;gap:22px;margin-bottom:22px}
.eq{display:grid;grid-template-columns:1fr 1fr;gap:22px;margin-bottom:22px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px;box-shadow:0 1px 2px rgba(15,23,42,.03)}
.kpi{display:flex;gap:18px;align-items:center}
.ico{width:62px;height:62px;border-radius:16px;background:var(--g-soft);display:grid;place-items:center;flex:none;border:1px solid #d1fae5}
.ico svg{width:30px;height:30px;stroke:var(--g)}
.kl{font-size:12px;letter-spacing:.06em;color:#475569;font-weight:600;text-transform:uppercase}
.kv{font-size:38px;font-weight:800;color:var(--gd);line-height:1.15}
.kv small{font-size:15px;font-weight:500;color:var(--mut);margin-left:4px}
.ct{display:flex;align-items:center;gap:10px;font-weight:700;font-size:17px;margin-bottom:16px}
.ct .tag{margin-left:auto;font-size:12px;background:#f1f5f9;border-radius:8px;padding:5px 10px;color:#475569;font-weight:600}
.rl{display:flex;justify-content:space-between;padding:13px 0;border-bottom:1px solid #f1f5f9;color:#334155}
.rl b{color:var(--ink);font-weight:700}.rl b small{color:var(--mut);font-weight:500;margin-left:4px}
.q0{background:var(--g-soft);border:1px solid #bbf7d0;border-radius:12px;padding:15px 16px;margin-top:14px;display:flex;justify-content:space-between;align-items:center}
.q0 b{color:var(--gd);font-size:20px}
.save{border:1px solid var(--line);background:#f8fafc;border-radius:12px;padding:12px 14px;margin-top:14px;display:flex;justify-content:space-between;font-size:13px;color:#334155}
.save b{color:var(--ink)}
.banner{background:var(--gd);color:#fff;border-radius:18px;display:grid;grid-template-columns:1fr 1fr;overflow:hidden}
.banner>div{padding:24px 30px;display:flex;gap:18px;align-items:center}
.banner>div+div{border-left:1px solid rgba(255,255,255,.12)}
.banner .ico{background:rgba(255,255,255,.1);border:0}.banner .ico svg{stroke:#fff}
.banner .l{font-size:12px;letter-spacing:.07em;color:#99f6e4;font-weight:700}
.banner .v{font-size:40px;font-weight:800}.banner .v small{font-size:15px;font-weight:600;color:#99f6e4}
.chartbox{position:relative;height:300px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:#475569;font-weight:600;font-size:12px;padding:11px 12px;background:#f8fafc;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:11px 12px;border-bottom:1px solid #f1f5f9;white-space:nowrap}
tr.click:hover{background:#f8fafc;cursor:pointer}
td.n,th.n{text-align:right}
.scroll{overflow-x:auto}
.st{display:inline-block;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600}
.st.red{background:#fee2e2;color:#991b1b}.st.grn{background:#dcfce7;color:#166534}.st.gry{background:#f1f5f9;color:#475569}
.warn{display:flex;gap:10px;padding:11px 14px;border-radius:12px;font-size:13px;margin-top:8px;line-height:1.45}
.warn.warn{background:#fffbeb;border:1px solid #fde68a;color:#92400e}
.warn.info{background:#f0f9ff;border:1px solid #bae6fd;color:#075985}
.warn.danger{background:#fef2f2;border:1px solid #fecaca;color:#991b1b}
.drop{border:2px dashed #cbd5e1;border-radius:20px;padding:44px 20px;background:#f8fafc;cursor:pointer;transition:.15s}
.drop:hover,.drop.over{border-color:var(--g2);background:#f0fdfa}
.drop b{display:block;font-size:16px;margin:10px 0 6px;color:#1e293b}
.drop span{color:#94a3b8;font-size:13px}
.err{background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:12px;padding:12px 14px;margin-top:16px;text-align:left;font-size:13px;display:none;white-space:pre-wrap}
.btn{border:0;border-radius:12px;padding:11px 18px;font-weight:600;font-size:14px;background:var(--g);color:#fff}
.btn:hover{background:var(--gd)}.btn.ghost{background:#fff;color:#334155;border:1px solid var(--line)}.btn.ghost:hover{background:#f1f5f9}
.btn:disabled{opacity:.5;cursor:wait}
.mrow{display:flex;gap:10px;justify-content:center;margin-top:18px;flex-wrap:wrap}
.spin{width:26px;height:26px;border:3px solid #cbd5e1;border-top-color:var(--g);border-radius:50%;animation:s 1s linear infinite;display:inline-block}
@keyframes s{to{transform:rotate(360deg)}}
.loading{display:none;margin-top:22px;color:#334155;font-weight:500}
.loading.on{display:block}
.adv{white-space:pre-wrap;line-height:1.65;font-size:14px;color:#1e293b}
.adv b{color:var(--gd)}
.form{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:16px;margin-bottom:14px}
.form label{display:block;font-size:12px;font-weight:600;color:#475569;margin-bottom:6px}
.form input,.form select{width:100%}
.scenario-row{display:grid;grid-template-columns:1.15fr 1fr 1fr 1fr;gap:12px;padding:14px;border:1px solid var(--line);border-radius:13px;background:#fcfdfd}
.scenario-row label{display:block;font-size:12px;font-weight:600;color:#475569;margin-bottom:6px}
.scenario-row select,.scenario-row input{width:100%;min-width:0}
.rop-section{border-top:1px solid var(--line);padding-top:18px;margin-top:18px}.rop-section h3{font-size:20px;margin:8px 0 12px}.rop-slider{margin:18px 0}.rop-slider>label{display:flex;justify-content:space-between;gap:12px;color:#475569;margin-bottom:8px}.rop-slider input[type=range]{width:100%;accent-color:#0d766e;cursor:pointer}.rop-service{display:flex;gap:12px}.rop-service label{cursor:pointer}.rop-service input{position:absolute;opacity:0}.rop-service span{display:block;padding:8px 16px;border-radius:22px;color:#64748b}.rop-service input:checked+span{background:#e7efed;color:#164e46;font-weight:700}.rop-service input:focus-visible+span{outline:2px solid #0d766e}.rop-share{display:flex;overflow:hidden;background:#e5e7eb;border-radius:10px;height:24px;margin:14px 0 8px}.rop-share-label{display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;margin:10px 0;color:#475569;font-size:13px}
.rop-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px;margin-bottom:14px}
.rop-grid label{display:block;font-size:12px;font-weight:600;color:#475569;margin-bottom:6px}
.rop-grid select{width:100%}
.rop-opt-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;margin-bottom:14px}
.rop-opt{border:1px solid var(--line);border-radius:12px;padding:11px 13px;background:#f8fafc;font-size:12.5px}
.rop-opt.ok{border-color:#a7f3d0;background:#f0fdfa}
.rop-opt.off{opacity:.72;background:#f8fafc}
.rop-res{border:1px solid var(--line);border-radius:14px;padding:16px;background:#fcfdfd;margin-top:12px}
.rop-metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-top:12px}
.rop-box{border:1px solid var(--line);border-radius:12px;padding:12px 14px;background:#fff}
.rop-box .k{font-size:11px;font-weight:700;text-transform:uppercase;color:#64748b;letter-spacing:.04em}
.rop-box .v{font-size:20px;font-weight:800;color:var(--gd);margin-top:4px}
@media(max-width:1100px){.scenario-row{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:620px){.scenario-row{grid-template-columns:1fr}}
.note{color:var(--mut);font-size:12.5px;line-height:1.55}
.empty{padding:50px;text-align:center;color:var(--mut)}
@media(max-width:1000px){aside{display:none}.grid3,.grid2,.eq,.banner{grid-template-columns:1fr}.banner>div+div{border-left:0;border-top:1px solid rgba(255,255,255,.12)}.logo-sub{display:none}}
:root{--ink:#172f43;--mut:#506679;--bg:#f3f6f8;--line:#d4dfe5;--gd:#124e55;--g:#096963;--g-soft:#e4f4ee;--nav:#172f43;--accent:#aee5bd}
body{line-height:1.5;font-variant-numeric:tabular-nums}
:focus-visible{outline:3px solid #cf7700;outline-offset:3px}
.skip{position:fixed;left:12px;top:-70px;z-index:30;background:white;padding:12px}.skip:focus{top:8px}
header{height:66px;padding:0 clamp(16px,3vw,48px);gap:16px}
.logo{color:var(--nav);letter-spacing:-.05em}.logo i{background:var(--nav);border:0}.logo svg{stroke:var(--accent)}
.logo-sub{font-size:13px}.pill{min-height:42px;border-radius:8px;background:white}.pill:hover:is(button){background:var(--g-soft)}
#source-name{display:block;max-width:26vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;background:#edf4f1;border:0}
aside{background:var(--nav);width:224px;top:66px;height:calc(100dvh - 66px);padding:28px 12px;color:white;flex-shrink:0;overflow:auto}
.nav-t{color:#b4c8d1;font-size:11px;letter-spacing:.12em}.nav{color:#e4ecf1;border-radius:8px;font-size:14px;min-height:44px}.nav:hover{background:#28475a}.nav.on{background:var(--accent);color:#15382d}.badge{display:none}
.sidecard{color:#c2d1d9;border-color:#426073}.sidecard b{color:white}.sidecard svg{stroke:var(--accent)}
main{padding:clamp(20px,3vw,44px);max-width:1700px;margin-inline:auto}
h1{font-size:clamp(28px,3vw,42px);line-height:1.16;letter-spacing:-.045em}.sub{max-width:70ch;line-height:1.6}
.ph{border-bottom:1px solid var(--line);padding-bottom:20px;align-items:center}
.sku-field{display:grid;gap:4px;font-size:12px;font-weight:650;color:var(--mut);min-width:0;max-width:100%}
select,.skusel,input{max-width:100%;min-width:0}.skusel{width:clamp(200px,22vw,340px)}
.grid2{grid-template-columns:minmax(0,1.5fr) minmax(290px,1fr)}.eq{grid-template-columns:repeat(2,minmax(0,1fr))}
.grid3{grid-template-columns:repeat(3,minmax(0,1fr))}.grid2,.grid3,.eq{gap:16px}
.card{min-width:0;padding:clamp(16px,1.7vw,26px);border-radius:14px;box-shadow:0 2px 5px #172f4308}
.kpi{flex-direction:row-reverse;justify-content:space-between;align-items:flex-start;gap:8px}.kpi .ico{width:38px;height:38px;border:0;border-radius:10px}.kpi svg{width:20px;height:20px}
.kv{margin-top:10px;color:var(--ink);font-size:clamp(27px,2.6vw,40px);letter-spacing:-.045em}.kv small,.banner small{letter-spacing:normal}
.kl{font-size:12px;letter-spacing:.045em}.ct{flex-wrap:wrap;line-height:1.4}.ct .tag{margin-left:0}
.banner{background:var(--nav);border-radius:14px}.banner>div{min-width:0;padding:20px;gap:12px}.banner .ico{width:38px;height:38px}.banner .ico svg{width:22px}.banner .l,.banner .v small{color:var(--accent)}.banner .v{font-size:clamp(23px,2vw,32px);overflow-wrap:anywhere}
.rl,.q0,.save{gap:12px}.rl b,.save b{text-align:right}
.sku-link{border:0;background:none;color:var(--g);font:inherit;font-weight:700;text-decoration:underline;text-underline-offset:3px;padding:5px 0}
.btn{min-height:44px;border-radius:8px}.btn:active,.pill:active{filter:brightness(.92)}.note{font-size:13px}.form{grid-template-columns:repeat(2,minmax(0,1fr))}
dialog{padding:0;border:0;border-radius:20px;margin:auto;width:min(920px,calc(100% - 32px));max-height:calc(100dvh - 32px);color:var(--ink);box-shadow:0 24px 100px #132e4140}
dialog::backdrop{background:#1b3448aa;backdrop-filter:blur(4px)}body:has(dialog[open]){overflow:hidden}
.import-layout{display:grid;grid-template-columns:.78fr 1fr}.import-intro{background:var(--nav);color:white;padding:36px;display:flex;flex-direction:column;align-items:flex-start;gap:28px;position:relative;overflow:hidden}
.brandmark{font-weight:800;letter-spacing:-.04em;color:var(--accent);font-size:23px}.intro-title{font-size:clamp(29px,3.2vw,44px);font-weight:650;line-height:1.18;letter-spacing:-.05em}.signature{font-size:12px;color:#bcd0da;margin-top:auto;letter-spacing:.06em}
.shelf{width:100%;display:grid;grid-template-columns:repeat(3,1fr);gap:7px;padding:15px 8px 8px;border-bottom:4px solid #aee5bd;transform:skewY(-7deg);margin:10px 0}.shelf i{height:38px;background:#86c8ae;border:1px solid #c4edd2;border-radius:2px;position:relative}.shelf i:before{content:'';position:absolute;left:42%;width:16%;height:40%;background:#d7f4db}.shelf i:first-child{visibility:hidden}.shelf i:nth-child(3n){background:#4f9f99}
.import-form{padding:clamp(22px,4vw,46px);align-self:center}.import-form h2{font-size:clamp(24px,2.6vw,34px);line-height:1.22;letter-spacing:-.04em}.import-form .sub{font-size:15px;margin:10px 0 20px}
.drop{width:100%;border:1.5px dashed #628b80;border-radius:12px;background:#f1f8f4;color:var(--g);padding:24px 12px}.drop span{color:var(--mut)}.drop b{margin:4px 0;font-size:16px}
details{margin:10px 0;color:var(--mut);font-size:13px}summary{cursor:pointer;padding:9px 0}details ul{padding-left:22px}.import-form .mrow{justify-content:flex-start}.loading.on{display:flex;align-items:center;gap:12px}.loading .spin{flex:none}
@media(max-width:1100px){.grid2,.eq{grid-template-columns:minmax(0,1fr)}}
@media(max-width:1000px){.wrap{display:block}aside{position:static;display:block;width:auto;height:auto;padding:8px 16px}.nav-t,.sidecard{display:none}nav{display:flex;flex-wrap:wrap;gap:4px}.nav{width:auto;margin:0;padding:8px 12px}header{position:static}.banner{grid-template-columns:repeat(2,minmax(0,1fr))}.banner>div+div{border-top:0}.grid3{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:640px){header{height:auto;min-height:60px;gap:8px}#source-name{display:none}.wrap aside{padding:8px}nav{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))}.nav{width:100%;flex-direction:column;justify-content:center;gap:3px;font-size:12px;padding:6px 2px}.nav svg{width:16px;height:16px}main{padding:20px 12px}.grid3,.banner,.form{grid-template-columns:minmax(0,1fr)}.grid3{gap:8px}.kpi{flex-direction:row;justify-content:flex-start;align-items:center;gap:14px}.kpi .kv{margin:2px 0}.sku-field,.skusel{width:100%}.chartbox{height:245px}.import-layout{grid-template-columns:1fr}.import-intro{padding:14px 22px}.intro-title,.shelf,.signature{display:none}.import-form{padding:22px}.form input,.form select,input[type=text],input[type=number],select{font-size:16px}.banner>div+div{border-top:1px solid #426073}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms!important;animation-iteration-count:1!important;transition:none!important}}
.collapsible-card > summary {
    display: flex;
    align-items: center;
    justify-content: space-between;
    cursor: pointer;
    list-style: none;
    gap: 12px;
}

.collapsible-card > summary::-webkit-details-marker {
    display: none;
}

.collapsible-card > summary::after {
    content: "Xem chi tiết ▾";
    color: #096963;
    font-size: 13px;
    font-weight: 600;
    white-space: nowrap;
}

.collapsible-card[open] > summary::after {
    content: "Ẩn chi tiết ▴";
}

.collapsible-card[open] > summary {
    margin-bottom: 20px;
}

/* EOQ: always-visible cost comparison and compact calculation disclosure. */
#eoq-body .eoq-cost-card>.ct{font-size:22px;color:var(--ink);margin-bottom:16px}
#eoq-body .eoq-cost-grid{margin-bottom:0;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
#eoq-body .eoq-cost-panel{min-width:0;padding:18px;box-shadow:none}
#eoq-body .eoq-cost-panel>.ct{font-size:17px;line-height:1.4;min-height:48px;align-items:flex-start}
#eoq-body .eoq-options-panel{display:flex;flex-direction:column}
#eoq-body .eoq-options-panel th,#eoq-body .eoq-options-panel td{padding:10px 8px}
#eoq-body .eoq-calculation{margin:auto 0 0;padding-top:14px;color:var(--ink)}
#eoq-body .eoq-calculation>summary{display:flex;justify-content:flex-end;align-items:center;gap:8px;list-style:none;color:#096963;font-size:13px;font-weight:700;padding:8px 0}
#eoq-body .eoq-calculation>summary::-webkit-details-marker{display:none}
#eoq-body .eoq-calculation>summary::after{content:'▾'}
#eoq-body .eoq-calculation[open]>summary::after{content:'▴'}
#eoq-body .eoq-calculation>summary:hover{text-decoration:underline}
#eoq-body .eoq-calculation>summary:focus-visible{outline:2px solid #096963;outline-offset:3px}
#eoq-body .eoq-calculation>.scroll{max-height:320px;overflow:auto;border-top:1px solid var(--line)}
#eoq-body .decision-callout{margin:0 0 22px;padding:24px 26px;border-radius:15px;background:linear-gradient(110deg,#124a44,#096963);box-shadow:0 5px 16px rgba(9,105,99,.16);border:1px solid #287b70;color:#fff}
#eoq-body .decision-callout>div{display:flex;align-items:center;gap:12px;flex-wrap:wrap;font-size:22px;line-height:1.4}
#eoq-body .decision-callout .decision-tag{font-size:15px;padding:6px 12px}
#eoq-body .decision-callout p{font-size:16px;line-height:1.6;margin:9px 0;color:#e2f2ed}
#eoq-body .decision-callout>strong{display:block;font-size:24px;line-height:1.35;margin-top:8px;color:#fff}
@media(max-width:1100px){#eoq-body .eoq-cost-grid{grid-template-columns:minmax(0,1fr)}}
@media(max-width:640px){#eoq-body .decision-callout{padding:18px}#eoq-body .decision-callout>div{font-size:19px}#eoq-body .decision-callout>strong{font-size:20px}}

/* AI Advisor: báo cáo và hỏi đáp độc lập */
#p-advisor .ph{margin-bottom:16px;padding-bottom:12px}
#p-advisor .ai-card{padding:18px 20px;margin-bottom:14px}
#p-advisor .ct{font-size:19px;margin-bottom:8px}
.ai-description{color:var(--mut);line-height:1.5;margin-bottom:12px}
.ai-report-btn{width:100%;background:#246b65}
#p-advisor .ai-output{margin-top:12px;background:#f3f5f7;border-radius:10px;padding:16px;max-height:340px;overflow:auto;overflow-wrap:anywhere}
#p-advisor .ai-output[hidden],#adv-src[hidden]{display:none}
#adv-out.ai-placeholder{min-height:86px;display:grid;place-items:center;color:var(--mut);text-align:center}
.ai-suggestions{display:grid;gap:8px;margin-bottom:12px}
.ai-suggestion{width:100%;text-align:left;border:1px solid var(--line);background:#fff;border-radius:10px;padding:11px 13px;color:#245a56;font-size:14px;line-height:1.4}
.ai-suggestion:hover{background:#edf7f2;border-color:#83b9a9}
.ai-compose{display:flex;gap:8px;align-items:stretch}
#adv-q{flex:1;min-width:0;border-radius:10px}
#adv-q:focus{outline:2px solid #8ac6b5;outline-offset:1px}
.ai-send{display:grid;place-items:center;width:46px;padding:0;flex:none;background:#246b65}
#p-advisor button:disabled{opacity:.6;cursor:wait}
.ai-disclaimer{padding:0 2px;line-height:1.5}
</style>
<link rel="stylesheet" href="/static/css/decisions.css"></head>
<body>
<a class="skip" href="#workspace">Đến nội dung chính</a>
<header>
  <div class="logo"><i><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#0f766e" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 8l-9-5-9 5v8l9 5 9-5V8z"/><path d="M3 8l9 5 9-5M12 13v8"/></svg></i>EOQ AI</div>
  <div class="logo-sub">Dự báo nhu cầu &amp; EOQ cho cửa hàng bán lẻ thực phẩm, đồ uống</div>
  <div class="sp"></div>
  <button class="pill" onclick="openModal()"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#0f766e" stroke-width="2.2"><path d="M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8z"/><path d="M12 17v-6m-3 3l3-3 3 3"/></svg>Đổi tệp Excel</button>
  <button class="pill" id="btn-constraints" onclick="openConstraintModal()" style="display:none">Điều kiện thực tế &amp; Ràng buộc</button>
  <div class="pill green" id="source-name">Chưa chọn tệp</div>
  <button class="pill" onclick="logout()">Đăng xuất</button>
</header>
<div class="wrap">
<aside><nav aria-label="Các mục phân tích">
  <div class="nav-t">KHÔNG GIAN PHÂN TÍCH</div>
  <button class="nav on" aria-current="page" data-p="overview"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 3l9 8h-3v9h-5v-6h-2v6H6v-9H3z"/></svg>Tổng quan</button>
  <button class="nav" data-p="forecast"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M4 20V10h4v10zm6 0V4h4v16zm6 0v-7h4v7z"/></svg>Dự báo nhu cầu</button>
  <button class="nav" data-p="eoq"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M2 20v-6h6v6zm7 0v-6h6v6zm7 0v-6h6v6zM5 12V6h6v6zm8 0V6h6v6z"/></svg>EOQ &amp; Tồn kho</button>
  <button class="nav" data-p="comparison"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M9 6h11M9 12h11M9 18h11"/><path d="M3.5 6l1 1 2-2M3.5 12l1 1 2-2M3.5 18l1 1 2-2"/></svg>Đánh giá &amp; đối chiếu</button>
  <button class="nav" data-p="advisor"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2a2 2 0 011 3.7V7h4a3 3 0 013 3v7a3 3 0 01-3 3H7a3 3 0 01-3-3v-7a3 3 0 013-3h4V5.7A2 2 0 0112 2zM8.5 12a1.5 1.5 0 100 3 1.5 1.5 0 000-3zm7 0a1.5 1.5 0 100 3 1.5 1.5 0 000-3z"/></svg>AI Advisor</button>
  </nav><nav class="secondary-nav" aria-label="Thiết lập"><button class="nav" data-p="settings"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M19.4 13a7.5 7.5 0 000-2l2-1.6-2-3.4-2.4 1a7.6 7.6 0 00-1.7-1L15 3.4h-4L10.7 6a7.6 7.6 0 00-1.7 1l-2.4-1-2 3.4 2 1.6a7.5 7.5 0 000 2l-2 1.6 2 3.4 2.4-1c.5.4 1.1.7 1.7 1l.3 2.6h4l.3-2.6c.6-.3 1.2-.6 1.7-1l2.4 1 2-3.4zM13 15.5a3.5 3.5 0 110-7 3.5 3.5 0 010 7z"/></svg>Cài đặt</button>
  </nav><div class="sidecard"><b><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#0f766e" stroke-width="2"><path d="M22 10L12 5 2 10l10 5z"/><path d="M6 12v5c3 2 9 2 12 0v-5"/></svg>HCMUTE 2026</b>Ứng dụng AI dự báo nhu cầu &amp; Tối ưu hóa EOQ cho cửa hàng bán lẻ (Đơn vị VNĐ).</div>
</aside>
<main id="workspace" tabindex="-1">

<!-- TỔNG QUAN -->
<section class="page on" id="p-overview">
  <div class="ph"><div><h1 tabindex="-1">Tổng quan</h1><p class="sub">Mặt hàng cần nhập, lượng đặt khả thi và tiền hàng theo ngày chốt dữ liệu.</p></div></div>
  <div id="ov-body"></div>
</section>

<!-- DỰ BÁO -->
<section class="page" id="p-forecast">
  <div class="ph"><div><h1 tabindex="-1">Dự báo nhu cầu</h1><p class="sub">Nhu cầu tháng tới và sai số kiểm định theo từng sản phẩm.</p></div>
    <label class="sku-field">Sản phẩm<select class="skusel" onchange="selectSku(this.value)"></select></label></div>
  <div id="fc-body"></div>
</section>

<!-- EOQ -->
<section class="page" id="p-eoq">
  <div class="ph"><div><h1 tabindex="-1">EOQ, tồn kho &amp; ràng buộc</h1><p class="sub">EOQ, chi phí, điểm đặt lại và đánh giá kịch bản ROP / tín hiệu IP vs R</p></div>
    <label class="sku-field">Sản phẩm<select class="skusel" onchange="selectSku(this.value)"></select></label></div>
  <div id="eoq-body"></div>
</section>

<!-- SẢN PHẨM -->
<section class="page" id="p-comparison">
  <div class="ph"><div><h1 tabindex="-1">Đánh giá hiệu quả đặt hàng tối ưu</h1><p class="sub">Đối chiếu chi phí, nhu cầu đáp ứng và tính khả thi của ba chính sách trên cùng kỳ lịch sử.</p></div></div>
  <div class="sim-layout">
    <form id="comparison-form" class="card sim-setup">
      <h2>Thiết lập phạm vi đối chiếu</h2>
      <div class="sim-fields"><label>Từ ngày<input type="date" id="sim-start" required></label><label>Đến ngày<input type="date" id="sim-end" required></label></div>
      <label>Phạm vi<select id="sim-sku"></select></label>
      <div class="sim-policy-list"><h3>Các phương án đối chiếu</h3><p><b>A</b> Cách đặt hàng thực tế (Hiện tại)</p><p><b>B</b> Công thức EOQ tiêu chuẩn</p><p><b>C</b> Đề xuất tối ưu từ EOQ AI</p></div>
      <label>Mục tiêu đáp ứng (%)<input type="number" id="sim-target" value="95" required min="0.01" max="100" step="0.01"></label>
      <small class="note">Chi phí và ràng buộc lấy từ dữ liệu đã xác nhận, áp dụng chung cho cả ba chính sách.</small>
      <button class="btn" id="sim-run">▶ Kết quả đối chiếu</button>
    </form>
    <div class="sim-main"><div id="sim-status" role="status"></div><div id="sim-results"></div></div>
    <div id="sim-details" class="sim-details"></div>
  </div>
</section>

<!-- ADVISOR -->
<section class="page" id="p-advisor">
  <div class="ph"><div><h1 tabindex="-1">AI Advisor</h1><p class="sub">Diễn giải kết quả và hỗ trợ ra quyết định</p></div></div>
  <div class="card ai-card">
    <div class="ct">Báo cáo phân tích <span class="tag" id="adv-src" hidden></span></div>
    <p class="ai-description">Tổng hợp các kết quả dự báo, tồn kho, chi phí và những vấn đề cần lưu ý.</p>
    <button class="btn ai-report-btn" id="adv-btn" onclick="askAdvisor('')">Tạo báo cáo phân tích</button>
    <div class="adv ai-output" id="adv-out" aria-live="polite">Khu vực hiển thị báo cáo</div>
  </div>
  <div class="card ai-card">
    <div class="ct">Hỏi đáp với AI</div>
    <p class="ai-description">Câu hỏi gợi ý</p>
    <div class="ai-suggestions" id="adv-suggestions"></div>
    <form class="ai-compose" onsubmit="event.preventDefault();sendAdvisorQuestion()">
      <input aria-label="Câu hỏi về kết quả phân tích" type="text" id="adv-q" placeholder="Nhập câu hỏi về kết quả phân tích..." autocomplete="off" required>
      <button class="btn ai-send" id="adv-send" type="submit" aria-label="Gửi câu hỏi" title="Gửi câu hỏi"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="m22 2-7 20-4-9-9-4 20-7ZM22 2 11 13"/></svg></button>
    </form>
    <div id="adv-answer" class="adv ai-output" aria-live="polite" hidden></div>
  </div>
  <p class="note ai-disclaimer">ⓘ AI chỉ diễn giải kết quả đã tính. Người quản lý chịu trách nhiệm về quyết định cuối cùng.</p>
</section>

<!-- CÀI ĐẶT -->
<section class="page" id="p-settings">
  <div class="ph"><div><h1 tabindex="-1">Cài đặt</h1><p class="sub">Thay đổi tham số rồi bấm "Áp dụng &amp; chạy lại"</p></div></div>
  <div class="card">
    <div class="form">
      <div><label for="s-model">Mô hình dự báo</label><select id="s-model"><option>Tự động (chọn theo kiểm định)</option><option>Random Forest</option><option>Moving Average</option></select></div>
      <div><label for="s-ss">Dự trữ an toàn (Safety Stock)</label><select id="s-ss"><option value="0">Tắt - EOQ/ROP cơ bản</option><option value="1">Bật - ROP tự động theo phương sai</option></select></div>
      <div><label for="s-sl">Mức phục vụ (z)</label><select id="s-sl"><option value="90">90% (z = 1,28)</option><option value="95">95% (z = 1,64)</option><option value="99">99% (z = 2,33)</option></select></div>
      <div><label for="s-key">Gemini API key (chỉ lưu trong bộ nhớ khi chạy)</label><input type="password" id="s-key" placeholder="AIza..."></div>
    </div>
    <p class="note" style="margin-bottom:16px">Chọn Tắt ở mục Dự trữ an toàn nếu chỉ cần EOQ và ROP cơ bản. Chế độ tự động chọn mô hình cho từng SKU theo WAPE kiểm định: Random Forest chỉ được chọn khi tốt hơn Moving Average ít nhất 5%, nếu không dùng Moving Average. Kết quả kiểm định xem ở tab Dự báo nhu cầu.</p>
    <div class="mrow" style="justify-content:flex-start;margin:0">
      <button class="btn" id="s-apply" onclick="applySettings()">Áp dụng &amp; chạy lại</button>
      <button class="btn ghost" onclick="location.href='/api/export'">Xuất kết quả Excel</button>
    </div>
  </div>
</section>

</main></div>

<script type="module">
import { auth } from "/static/js/firebase-config.js";
import { onAuthStateChanged, signOut } from "https://www.gstatic.com/firebasejs/13.4.0/firebase-auth.js";

document.body.style.visibility = "hidden";

onAuthStateChanged(auth, (user) => {
    if (!user) {
        window.location.href = "/";
    } else {
        document.body.style.visibility = "visible";
    }
});

window.logout = async () => {
    await signOut(auth);
    window.location.href = "/";
};
</script>

<!-- MODAL TẢI FILE -->
<dialog id="modal" aria-labelledby="upload-title">
  <div class="import-layout">
    <div class="import-intro">
      <div class="brandmark">EOQ AI</div>
      <div class="intro-title">Dự báo nhu cầu<br>và tối ưu tồn kho</div>
      <div class="shelf" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i><i></i></div>
      <div class="signature">AI in Economics · 2026</div>
    </div>
    <div class="import-form">
      <h2 id="upload-title">Chọn dữ liệu phân tích</h2>
      <p class="sub">Tải bảng tính của doanh nghiệp để bắt đầu dự báo nhu cầu và tối ưu tồn kho.</p>
      <button type="button" class="drop" id="drop" onclick="document.getElementById('file').click()" autofocus>
        <svg aria-hidden="true" width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5"/></svg>
        <b>Chọn tệp Excel</b><span>Hoặc kéo thả tệp vào đây · Tối đa 50 MB</span>
      </button>
      <input type="file" id="file" accept=".xlsx,.xlsm,.xls" hidden>
      <details><summary>Yêu cầu cấu trúc bảng tính</summary><ul><li>Dữ liệu bán hàng hằng ngày</li><li>Dữ liệu nhập hàng</li><li>Dữ liệu tồn kho hiện tại</li><li>Thông số kinh tế và đặt hàng</li></ul></details>
      <div class="loading" id="loading" role="status"><span class="spin"></span> Đang đọc và kiểm tra dữ liệu Excel…</div>
      <div class="err" id="err" role="alert"></div>
      <div class="mrow">
      <button class="btn ghost" id="closeBtn" onclick="closeModal()" style="display:none">Quay lại</button></div>
    </div>
  </div>
</dialog>

<dialog id="constraintModal" aria-labelledby="cm-title" style="width:min(820px,calc(100% - 28px))">
 <div style="padding:24px 26px">
  <h2 id="cm-title" style="font-size:22px"></h2>
  <p class="sub" id="cm-sub" style="margin:8px 0 18px"></p>
  <div id="cm-warnings"></div>
  <div id="cm-check">
   <div style="border-top:1px solid var(--line);border-bottom:1px solid var(--line);padding:16px 0;margin-bottom:16px">
    <h3 style="margin-bottom:12px">Điều kiện đặt hàng</h3>
    <div id="cm-check-list"></div>
   </div>
   <p style="margin-bottom:12px">Các điều kiện trên có thay đổi so với dữ liệu đã tải không?</p>
   <button class="btn" style="width:100%;margin-bottom:10px" onclick="submitConstraints(true)">Không thay đổi - Tiếp tục phân tích</button>
   <button class="btn ghost" style="width:100%" onclick="showConstraintStep('edit')">Cập nhật điều kiện</button>
  </div>
  <div id="cm-edit" hidden>
   <form id="cm-form" onsubmit="event.preventDefault(); previewConstraints()">
    <div class="form" style="grid-template-columns:1fr;gap:14px">
     <div><label for="cm-sku">Chọn sản phẩm</label><select id="cm-sku" onchange="selectConstraintSku()"></select></div>
     <div><label for="cm-budget_sku">Ngân sách khả dụng (đồng)</label><input id="cm-budget_sku" type="number" min="0" step="1"></div>
     <div><label for="cm-remaining_capacity">Sức chứa còn lại (đơn vị bán)</label><input id="cm-remaining_capacity" type="number" min="0" step="1"></div>
     <div><label for="cm-moq">MOQ (đơn vị bán)</label><input id="cm-moq" type="number" min="0" step="1"></div>
     <div><label for="cm-shelf_life_days">HSD còn lại khi nhận hàng (ngày)</label><input id="cm-shelf_life_days" type="number" min="1" step="1"></div>
    </div>
    <p class="sub" style="margin:12px 0">Ô trống giữ nguyên dữ liệu gốc. Thay đổi được lưu khi chuyển SKU. Sức chứa còn lại chưa trừ hàng đang về. HSD còn lại khi nhận hàng được lấy trực tiếp từ dữ liệu Excel.</p>
    <button class="btn" style="width:100%" type="submit">Xác nhận cập nhật</button>
   </form>
   <button class="btn ghost" style="width:100%;margin-top:8px" onclick="showConstraintStep('check')">Quay lại</button>
  </div>
  <div id="cm-review" hidden>
   <div class="scroll" style="max-height:50vh"><table><thead><tr><th>SKU</th><th>Ngân sách (đ)</th><th>Kho còn lại</th><th>MOQ</th><th>Thời gian bán an toàn (ngày)</th><th>Trạng thái</th></tr></thead><tbody id="cm-tbody"></tbody></table></div>
   <button class="btn" style="width:100%;margin-top:16px" onclick="submitConstraints(false)">Done</button>
   <button class="btn ghost" style="width:100%;margin-top:8px" onclick="showConstraintStep('edit')">Chỉnh sửa lại</button>
  </div>
  <div class="err" id="cm-err" role="alert" style="white-space:pre-line"></div>
  <p id="cm-busy" class="sub" hidden style="margin-top:12px">Đang xử lý dữ liệu…</p>
 </div>
</dialog>

<dialog id="warningModal" aria-labelledby="warning-title" style="width:min(600px,calc(100% - 32px))">
  <div style="padding:26px">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:12px">
      <h2 id="warning-title" style="font-size:21px">Chi tiết cảnh báo</h2>
      <button type="button" class="btn ghost" aria-label="Đóng cửa sổ" onclick="this.closest('dialog').close()">×</button>
    </div>
    <p id="warning-product" class="sub" style="margin:12px 0 18px;font-weight:600"></p>
    <div id="warning-list" aria-live="polite"></div>
    <button type="button" class="btn" style="width:100%;margin-top:20px" onclick="this.closest('dialog').close()">Đóng</button>
  </div>
</dialog>

<script src="/static/js/decisions.js"></script>
<script>
if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) window.addEventListener('load',()=>{if(window.Chart) Chart.defaults.animation=false});
let S=null, cur=null, charts={}, btTimer=null, scen=null;
let ropState={ z:'1.64' };
const $=id=>document.getElementById(id);
const nf=(v,d=0)=>v==null?'—':Number(v).toLocaleString('vi-VN',{minimumFractionDigits:d,maximumFractionDigits:d});
const esc=s=>String(s??'').replace(/["&<>]/g,c=>({'"':'&quot;','&':'&amp;','<':'&lt;','>':'&gt;'}[c]));

document.querySelectorAll('.nav').forEach(b=>b.onclick=()=>go(b.dataset.p));
function go(p){
  document.querySelectorAll('.nav').forEach(b=>{b.classList.toggle('on',b.dataset.p===p); b.setAttribute('aria-current',b.dataset.p===p?'page':'false')});
  document.querySelectorAll('.page').forEach(x=>x.classList.toggle('on',x.id==='p-'+p));
  document.querySelector('#p-'+p+' h1').focus({preventScroll:true}); window.scrollTo(0,0);
  if(S) render();
}
$('workspace').addEventListener('click', event=>{
  const warningBtn=event.target.closest('[data-warning-sku]');
  if(warningBtn){
    event.preventDefault();
    event.stopPropagation();
    openWarningModal(warningBtn.dataset.warningSku);
    return;
  }
  const row=event.target.closest('tr[data-sku]');
  if (!row) return;
  selectSku(row.dataset.sku);
  if (curPage()==='overview') go('eoq');
  else document.querySelector('.page.on h1').focus();
});
function curPage(){return document.querySelector('.page.on').id.slice(2)}
function openModal(){
  $('err').style.display='none';
  $('closeBtn').style.display=S?'':'none';
  if (!$('modal').open) $('modal').showModal();
}
function closeModal(){ $('modal').close(); }

const cmKeys=['budget_sku','remaining_capacity','moq','shelf_life_days'];
let cmData=null, cmPending=false, cmPatches={}, cmSku=null, cmBusy=false;
function cmError(e){$('cm-err').textContent=e.message||e;$('cm-err').style.display='block';}
function cmSetBusy(v){cmBusy=v;$('cm-busy').hidden=!v; $('constraintModal').querySelectorAll('button,input,select').forEach(x=>x.disabled=v);}
async function openConstraintModal(data=null){
  try{
    cmPending=!!data;
    if(!data){const r=await fetch('/api/constraints/current');data=await r.json();if(!r.ok)throw Error(data.error);}
    cmData=data;cmPatches={};cmSku=null;
    $('cm-warnings').innerHTML=(data.validation.warnings||[]).map(w=>`<div class="warn">${esc(w)}</div>`).join('');
    $('cm-check-list').innerHTML=['Ngân sách','Sức chứa kho','MOQ và quy cách','Chính sách hạn sử dụng'].map((label,i)=>{
      const missing=data.rows.filter(r=>r[cmKeys[i]]==null).length;
      return `<div style="display:flex;justify-content:space-between;gap:12px;padding:7px 0"><span>${label}</span><span class="sub">${missing?`Thiếu ${missing} SKU`:'✓ Đã tải từ Excel'}</span></div>`;
    }).join('');
    $('cm-sku').innerHTML=data.rows.map(r=>`<option value="${esc(r.sku)}">${esc(r.sku)} — ${esc(r.name)}</option>`).join('');
    selectConstraintSku();showConstraintStep('check');
    if(!$('constraintModal').open)$('constraintModal').showModal();
  }catch(e){alert(e.message);}
}
function showConstraintStep(step){
  ['check','edit','review'].forEach(k=>{$('cm-'+k).hidden=k!==step;});
  $('cm-err').style.display='none';
  $('cm-title').textContent={check:'Kiểm tra dữ liệu hoàn tất',edit:'Điều chỉnh thông số',review:'Bảng quản lý ràng buộc'}[step];
  $('cm-sub').textContent=step==='check'?`${cmData.filename} · ${cmData.rows.length} SKU · ${cmData.validation.status}`:step==='edit'?'Chỉ cập nhật sản phẩm có thay đổi.':'Kiểm tra dữ liệu trước khi tiếp tục phân tích.';
  $('cm-warnings').hidden=step!=='check';
}
function saveConstraintSku(){
  if(!cmSku)return;
  const row=cmData.rows.find(r=>r.sku===cmSku), patch={};
  for(const k of cmKeys){const input=$('cm-'+k);if(!input.checkValidity()){input.reportValidity();return false;} const v=input.value.trim();if(v!=='' && Number(v)!==row[k])patch[k]=v;}
  if(Object.keys(patch).length)cmPatches[cmSku]=patch;else delete cmPatches[cmSku];
  return true;
}
function selectConstraintSku(){
  if(saveConstraintSku()===false){$('cm-sku').value=cmSku;return;}
  cmSku=$('cm-sku').value;const row=cmData.rows.find(r=>r.sku===cmSku);if(!row)return;
  for(const k of cmKeys)$('cm-'+k).value=cmPatches[cmSku]?.[k]??row[k]??'';
}
async function constraintRequest(body){const r=await fetch('/api/constraints',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...body,pending:cmPending})});const j=await r.json();if(!r.ok)throw Error(j.error||'Lỗi cập nhật');return j;}
async function previewConstraints(){
  if(cmBusy||saveConstraintSku()===false)return;cmSetBusy(true);
  try{const j=await constraintRequest({preview:true,skus:cmPatches});
    $('cm-tbody').innerHTML=j.rows.map(r=>`<tr><td>${esc(r.sku)}</td>${['budget_sku','remaining_capacity','moq','safe_sell_days'].map(k=>`<td>${nf(r[k])}</td>`).join('')}<td>${cmPatches[r.sku]?'Đã cập nhật':'Theo dữ liệu gốc'}</td></tr>`).join('');showConstraintStep('review');
  }catch(e){cmError(e);}finally{cmSetBusy(false);}
}
async function submitConstraints(useDefault){
  if(cmBusy)return;cmSetBusy(true);$('cm-err').style.display='none';
  try{const j=await constraintRequest({use_default:useDefault,skus:useDefault?{}:cmPatches});$('constraintModal').close();loadState(j);go('overview');pollBacktest();}
  catch(e){cmError(e);}finally{cmSetBusy(false);}
}
$('constraintModal').addEventListener('cancel',event=>{if(cmPending||cmBusy)event.preventDefault();});

$('modal').addEventListener('cancel',event=>{
  if (!S || $('loading').classList.contains('on')) event.preventDefault();
});

const drop=$('drop'), fileIn=$('file');
fileIn.onchange=()=>fileIn.files[0]&&upload(fileIn.files[0]);
['dragover','dragenter'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add('over')}));
['dragleave','drop'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove('over')}));
drop.addEventListener('drop',ev=>ev.dataTransfer.files[0]&&upload(ev.dataTransfer.files[0]));
async function upload(f){const fd=new FormData();fd.append('file',f);await send(fd)}
async function send(fd){
  $('err').style.display='none'; $('loading').classList.add('on'); drop.style.display='none'; $('closeBtn').style.display='none';
  try{
    const r=await fetch('/api/upload',{method:'POST',body:fd}); const j=await r.json();
    if(!r.ok) throw new Error(j.error||'Lỗi không xác định');
    closeModal(); await openConstraintModal(j);
  }catch(e){ $('err').textContent=e.message; $('err').style.display='block'; $('closeBtn').style.display=S?'':'none'; }
  $('loading').classList.remove('on'); drop.style.display=''; fileIn.value='';

}
function loadState(j){
  $('btn-constraints').style.display='';
  resetDecisionViews(j); S=j; $('source-name').textContent=j.filename; if(!cur||!S.skus.find(x=>x.sku===cur)) cur=S.skus[0].sku;
  document.querySelectorAll('.skusel').forEach(s=>{s.innerHTML=S.skus.map(x=>`<option value="${esc(x.sku)}">${esc(x.sku)}: ${esc(x.info.name)}</option>`).join('');s.value=cur});
  $('s-model').value=S.settings.model; $('s-ss').value=S.settings.use_ss?'1':'0'; $('s-sl').value=S.settings.service_level;
  const zMap={'90':'1.28','95':'1.64','99':'2.33'};
  if(zMap[S.settings.service_level]) ropState.z=zMap[S.settings.service_level];
  render();
  resetAdvisorUI();
}
function selectSku(v){cur=v;document.querySelectorAll('.skusel').forEach(s=>s.value=v);render()}
const item=()=>S.skus.find(x=>x.sku===cur);

function render(){const p=curPage(); ({overview:rOverview,forecast:rForecast,eoq:rEoq,comparison:()=>{if(activeComparison && !$('sim-detail-sku'))showComparison(activeComparison)},advisor:()=>{},settings:()=>{}})[p]()}
function mk(id,cfg){ try{ if(charts[id])charts[id].destroy(); const c=$(id); if(!c)return; if(typeof Chart==='undefined'){c.parentNode.innerHTML='<div class="empty">Không tải được thư viện biểu đồ (cần Internet để tải Chart.js).</div>';return} charts[id]=new Chart(c,cfg);}catch(e){console.error(e)} }
function warnsHtml(it){return it.warnings.map(w=>`<div class="warn ${w.level}"><span>${w.level==='info'?'ⓘ':'!'}</span><span>${esc(w.text)}</span></div>`).join('')}
const icoSvg={
 box:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 8l-9-5-9 5v8l9 5 9-5V8z"/><path d="M3 8l9 5 9-5M12 13v8"/></svg>',
 ref:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 01-15.5 6.2M3 12a9 9 0 0115.5-6.2"/><path d="M18 2v4h-4M6 22v-4h4"/></svg>',
 cal:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round"><rect x="3" y="5" width="18" height="16" rx="2.5"/><path d="M3 10h18M8 3v4M16 3v4"/></svg>',
 coin:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round"><ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/></svg>',
 cart:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/><path d="M2 3h3l2.7 12.4a2 2 0 002 1.6h8a2 2 0 002-1.5L21.5 8H6"/></svg>'};

function drawForecast(it,u){
  const c=it.chart, labels=[...c.hist_dates,...c.fc_dates];
  const act=[...c.hist_values,...c.fc_dates.map(()=>null)];
  const fc=[...c.hist_dates.map((_,i)=>i===c.hist_dates.length-1?c.hist_values[i]:null),...c.fc_values];
  mk('c-trend',{type:'line',data:{labels,datasets:[
    {label:'Nhu cầu thực tế',data:act,borderColor:'#10b981',backgroundColor:'rgba(16,185,129,.1)',fill:true,pointRadius:0,borderWidth:2,tension:.25},
    {label:'Nhu cầu dự báo',data:fc,borderColor:'#06b6d4',borderDash:[6,5],pointRadius:0,borderWidth:2,tension:.25}]},
    options:{responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{legend:{position:'top',align:'end',labels:{usePointStyle:true,boxWidth:8}}},scales:{x:{grid:{display:false},ticks:{maxTicksLimit:10}},y:{beginAtZero:true,title:{display:true,text:u+'/ngày'}}}}});
}

function rForecast(){
  const it=item(), c=it.chart, u=it.info.unit;
  let h=`<div class="grid3">
    <div class="card"><div class="kl">Dự báo cả tháng tới</div><div class="kv">${nf(c.monthly_total,1)}<small>${esc(u)}</small></div><p class="note" style="margin-top:6px">${c.forecast_start} → ${c.forecast_end}</p></div>
    <div class="card"><div class="kl">Trung bình/ngày (dự báo)</div><div class="kv">${nf(it.params?.d ?? c.monthly_total/c.fc_dates.length,2)}<small>${esc(u)}</small></div><p class="note" style="margin-top:6px">Mô hình: ${c.model}</p></div>
    <div class="card"><div class="kl">Độ lệch chuẩn nhu cầu ngày σd</div><div class="kv">${nf(c.std_daily,2)}<small>${esc(u)}</small></div><p class="note" style="margin-top:6px">Dữ liệu dùng đến ${c.last_data}</p></div></div>
  <details class="card collapsible-card" style="margin-bottom:22px"><summary class="ct" style="margin:0">Dự báo tổng nhu cầu tháng kế tiếp - tất cả SKU</summary><div class="scroll"><table><thead><tr><th>Mã hàng</th><th>Dữ liệu dùng đến</th><th>Kỳ dự báo</th><th class="n">Số ngày</th><th class="n">Tổng nhu cầu dự báo</th><th>Đơn vị</th><th>Mô hình</th><th>Căn cứ chọn</th></tr></thead><tbody>
  ${S.forecast_table.map(r=>`<tr class="click" data-sku="${esc(r['Mã hàng'])}"><td><button type="button" class="sku-link">${esc(r['Mã hàng'])}</button></td><td>${r['Dữ liệu dùng đến']}</td><td>${r['Bắt đầu dự báo']} – ${r['Kết thúc dự báo']}</td><td class="n">${r['Số ngày dự báo']}</td><td class="n"><b>${nf(r['Tổng nhu cầu dự báo'],1)}</b></td><td>${esc(r['Đơn vị'])}</td><td><b>${r['Mô hình']}</b></td><td class="note">${esc(r['Căn cứ chọn mô hình']||'Chọn thủ công trong Cài đặt')}</td></tr>`).join('')}</tbody></table></div></details>
  <div class="card"><details class="collapsible-card" ontoggle="if(this.open && typeof Chart !== 'undefined')requestAnimationFrame(()=>this.querySelectorAll('canvas').forEach(c=>Chart.getChart(c)?.resize()))"><summary class="ct" style="margin:0">Kiểm định: Moving Average vs Random Forest <span class="tag" id="bt-tag">đang chạy...</span></summary><div id="bt-body"><div class="empty"><span class="spin"></span><p style="margin-top:12px">Đang chạy backtest theo tháng (khoảng 1 phút). Bạn có thể xem các tab khác trong lúc chờ.</p></div></div></details></div>`;
  h=h.replace('<div class="card" style="margin-bottom:22px">', '<div class="card" style="margin-bottom:16px"><div class="ct">Lượng bán và dự báo theo ngày</div><div class="chartbox"><canvas id="c-trend"></canvas></div><p class="note">Ngày thiếu dòng bán: '+nf(it.chart.missing_days)+'. Dùng nhu cầu dự báo/ngày × số ngày hoạt động để quy đổi nhu cầu năm.</p></div><div class="card" style="margin-bottom:22px">');
  $('fc-body').innerHTML=h; drawForecast(it,u); renderBacktest();
}
let BT=null;
function renderBacktest(){
  if(!$('bt-body')) return;
  if(!BT||BT.status==='running'){return}
  if(BT.status==='error'){$('bt-tag').textContent='lỗi';$('bt-body').innerHTML=`<div class="warn danger">${esc(BT.message)}</div>`;return}
  if(!BT.summary.length){$('bt-tag').textContent='chưa đủ dữ liệu';$('bt-body').innerHTML='<div class="empty">Chưa đủ dữ liệu để kiểm định (cần ít nhất 1 tháng đủ dữ liệu sau một mốc có ≥ 30 ngày lịch sử).</div>';return}
  const all=BT.summary.find(x=>x['Mã SKU']==='Tất cả SKU'); $('bt-tag').textContent=`${all['Số tháng kiểm định']} lượt SKU-tháng`;
  $('bt-body').innerHTML=`<div class="eq" style="margin-bottom:0"><div class="chartbox" style="height:260px"><canvas id="c-bt"></canvas></div>
    <div class="scroll"><table><thead><tr><th>SKU</th><th class="n">Số tháng</th><th class="n">MAE MA</th><th class="n">MAE RF</th><th class="n">RMSE MA</th><th class="n">RMSE RF</th><th class="n">MAPE MA</th><th class="n">MAPE RF</th><th class="n">WAPE MA</th><th class="n">WAPE RF</th><th>Tốt hơn (MAE)</th><th>Mô hình được chọn</th></tr></thead><tbody>
   ${BT.summary.map(r=>`<tr${r['Mã SKU']==='Tất cả SKU'?' style="font-weight:700;background:#f0fdfa"':''}><td>${r['Mã SKU']}</td><td class="n">${r['Số tháng kiểm định']}</td><td class="n">${nf(r['MAE MA'],1)}</td><td class="n">${nf(r['MAE RF'],1)}</td><td class="n">${nf(r['RMSE MA'],1)}</td><td class="n">${nf(r['RMSE RF'],1)}</td><td class="n">${nf(r['MAPE MA (%)'],2)}%</td><td class="n">${nf(r['MAPE RF (%)'],2)}%</td><td class="n">${nf(r['WAPE MA (%)'],2)}%</td><td class="n">${nf(r['WAPE RF (%)'],2)}%</td><td>${r['Mô hình có MAE thấp hơn']}</td><td><b>${esc(r['Mô hình được chọn']||'—')}</b></td></tr>`).join('')}</tbody></table></div></div>
   <p class="note" style="margin-top:12px">Cách kiểm định: đứng cuối tháng M-1, chỉ dùng dữ liệu đến ngày đó, dự báo cả tháng M rồi so với thực tế. Sai số tính theo tổng nhu cầu cả tháng.</p>`;
  mk('c-bt',{type:'bar',data:{labels:['Moving Average','Random Forest'],datasets:[{label:'MAE',data:[all['MAE MA'],all['MAE RF']],backgroundColor:'#0d9488'},{label:'RMSE',data:[all['RMSE MA'],all['RMSE RF']],backgroundColor:'#06b6d4'}]},
   options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{position:'top'}},scales:{y:{beginAtZero:true,title:{display:true,text:'Sai số tổng nhu cầu cả tháng'}}}}});
}
function pollBacktest(){
  clearInterval(btTimer); BT=null;
  const tick=async()=>{const j=await (await fetch('/api/backtest')).json(); BT=j; if(curPage()==='forecast')renderBacktest(); if(j.status!=='running'&&j.status!=='idle')clearInterval(btTimer)};
  tick(); btTimer=setInterval(tick,3000);
}

function rEoq(){
  const it=item(), r=it.row; if(!it.curve){$('eoq-body').innerHTML=`<div class="card empty">${esc(r['Trạng thái tính toán'])}</div>`;return}
  const u=it.info.unit;
  const f=it.feasibility;
  const feasHtml=(!f || f.status!=='ok')?'':`
  
<div class="card" style="margin-bottom:22px">
    <div class="ct" style="font-size:22px">Đánh giá khả thi (4 ràng buộc thực tế) <span class="tag">${esc(it.sku)} · EOQ lý thuyết: ${nf(f.eoq_theoretical,1)} ${esc(u)}</span></div>
    <div style="display:grid;gap:10px;margin-bottom:16px">


      ${(f.criteria||[]).map(c=>`
        <div onclick="const d=this.querySelector('.constraint-detail');d.hidden=!d.hidden" style="display:flex;align-items:flex-start;gap:10px;padding:11px 14px;border:1px solid ${c.passed?'#bbf7d0':'#fecaca'};background:${c.passed?'#f0fdf4':'#fef2f2'};border-radius:12px;cursor:pointer">
          <span class="st ${c.passed?'grn':'red'}" style="flex:none">${!c.has_limit?'Chưa áp dụng':c.passed?'Đạt':'Cần điều chỉnh'}</span>
          <div style="flex:1">
            <div><b style="font-size:17px;font-weight:700">${esc(c.name)}</b> <span class="tag" style="margin-left:6px">${esc(c.type)}</span></div>
            <div class="note constraint-detail" hidden style="margin-top:3px;color:#1e293b">${esc(c.detail)}</div>
          </div>
        </div>
      `).join('')}

    </div>
    ${f.feasible ? `
      <div class="q0" style="align-items:center;flex-wrap:wrap;gap:14px">
        <div>
          <div class="kl" style="color:#115e59">LƯỢNG ĐẶT HÀNG KHẢ THI ĐỀ XUẤT (TỐI ƯU CHI PHÍ TRONG MIỀN RÀNG BUỘC)</div>
          <div style="font-size:32px;font-weight:800;color:var(--gd);margin-top:4px">${nf(f.recommended_Q,0)} <small style="font-size:15px;font-weight:600;color:#475569">${esc(u)}</small></div>
          <div class="note" style="margin-top:4px">Chi phí đặt + lưu kho/năm: <b>${nf(f.recommended_inv_cost)} đ</b> (${f.cost_diff_pct>0.05?'+':''}${nf(f.cost_diff_pct,2)}% so với EOQ không ràng buộc) · Người quản lý xác nhận trước khi lập đơn.</div>
        </div>
        <span class="st grn">KHẢ THI</span>
      </div>
    ` : `
      <div class="warn danger" style="flex-direction:column;gap:6px">
        <div><b>KHÔNG CÓ PHƯƠNG ÁN KHẢ THI DO XUNG ĐỘT RÀNG BUỘC</b></div>
        ${(f.conflicts||[]).map(cf=>`<div>• ${esc(cf)}</div>`).join('')}
      </div>
    `}
    ${f.stockout_warning ? `<div class="warn warn" style="margin-top:12px"><span>!</span><span>${esc(f.stockout_warning)}</span></div>` : ''}
  </div>`;
  const sumRows=[
    ['D tháng dự báo',r['D tháng dự báo'],1,u],
    ['Nhu cầu năm D',r['Nhu cầu năm D'],0,u+'/năm'],
    ['Chi phí lưu kho H',r['Chi phí lưu kho H'],0,'đ/đơn vị/năm'],
    ['EOQ Q*',r['EOQ Q* (đơn vị)'],2,u],
    ['Tồn kho bình quân Q*/2',r['Tồn kho bình quân Q*/2'],2,u],
    ['Chi phí đặt hàng năm',r['Chi phí đặt hàng năm'],0,'đ'],
    ['Chi phí lưu kho năm',r['Chi phí lưu kho năm'],0,'đ'],
    ['Chi phí đặt hàng + lưu kho',r['Chi phí đặt hàng + lưu kho'],0,'đ'],
    ['Chi phí mua hàng CD',r['Chi phí mua hàng CD'],0,'đ'],
    ['Tổng chi phí năm TC',r['Tổng chi phí năm TC'],0,'đ'],
    ['Nhu cầu/ngày d',r['Nhu cầu/ngày d'],2,u],
    ['Safety Stock SS',r['Safety Stock SS'],2,u],
    ['Điểm đặt lại ROP',r['Điểm đặt lại ROP'],2,u],
    ['Vị thế tồn kho IP',r['Vị thế tồn kho IP'],1,u],
  ];
  $('eoq-body').innerHTML=decisionHeader(it)+`<section class="card eoq-cost-card" style="margin-bottom:22px"><h2 class="ct">Lượng đặt hàng tối ưu (EOQ)</h2><div class="eq eoq-cost-grid">
   <div class="card eoq-cost-panel"><div class="ct">Biểu đồ xác định điểm đặt hàng tối ưu (Q)*</div><div class="chartbox"><canvas id="c-curve"></canvas></div><p class="note" style="margin-top:10px">Tại Q* chi phí đặt hàng = chi phí lưu kho, tổng chi phí thấp nhất.</p></div>
   <div class="card eoq-cost-panel eoq-options-panel"><div class="ct">Chi tiết các mức đặt hàng &amp; So sánh chi phí</div><div class="scroll"><table><thead><tr><th>Phương án</th><th class="n">Q</th><th class="n">Số lần/năm</th><th class="n">Đặt + lưu/năm</th><th class="n">So với EOQ</th></tr></thead><tbody>
   ${it.options.map(o=>`<tr${o.name==='Đặt đúng EOQ'?' style="font-weight:700;background:#f0fdfa"':''}><td>${o.name}</td><td class="n">${nf(o.q)}</td><td class="n">${nf(o.orders,1)}</td><td class="n">${nf(o.total)}</td><td class="n">${o.extra_pct>0.005?'+':''}${nf(o.extra_pct,2)}%</td></tr>`).join('')}</tbody></table></div>
   <p class="note" style="margin-top:10px">Trạng thái: <span class="st ${r['Khuyến nghị đặt ngay']==='CẦN ĐẶT LẠI'?'red':r['Khuyến nghị đặt ngay']==='CHƯA CẦN ĐẶT LẠI'?'grn':'gry'}">${esc(r['Khuyến nghị đặt ngay'])}</span></p>
   <details class="eoq-calculation"><summary>Chi tiết tính toán ${esc(it.sku)}</summary><div class="scroll"><table><tbody>${sumRows.map(x=>`<tr><td>${x[0]}</td><td class="n"><b>${nf(x[1],x[2])}</b></td><td style="color:#64748b">${esc(x[3])}</td></tr>`).join('')}</tbody></table></div></details></div></div></section>
   <div class="card" style="margin-bottom:22px"><div id="rop-eval-box" class="rop-res"><span class="note">Đang tải dữ liệu ${esc(it.sku)}…</span></div></div>`+feasHtml+`<div style="margin-top:6px">${warnsHtml(it)}</div>`;

  loadAndEvaluateRop(it.sku);

  const cv=it.curve;
  mk('c-curve',{type:'line',data:{labels:cv.q.map(q=>nf(q)),datasets:[{label:'Chi phí đặt hàng',data:cv.order,borderColor:'#f59e0b',pointRadius:0,borderWidth:2},{label:'Chi phí lưu kho',data:cv.hold,borderColor:'#06b6d4',pointRadius:0,borderWidth:2},{label:'Tổng',data:cv.total,borderColor:'#0f766e',pointRadius:0,borderWidth:3}]},
   options:{responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{legend:{position:'top',align:'end',labels:{usePointStyle:true,boxWidth:8}}},scales:{x:{grid:{display:false},ticks:{maxTicksLimit:8},title:{display:true,text:'Lượng đặt Q ('+u+')'}},y:{beginAtZero:true,title:{display:true,text:'đồng/năm'}}}}});
}

const ropModeNames={var_demand:'A — Nhu cầu biến động đáng kể',var_lead:'B — Lead time biến động đáng kể',var_both:'C — Cả hai biến động đáng kể',basic:'ROP cơ bản',provisional:'ROP tạm tính — chưa đủ căn cứ'};
function ropShares(p){
  if(!p || p.share_d==null) return '<p class="note">Chưa có đủ dữ liệu để xác định tỷ trọng phương sai.</p>';
  if(p.variance_d===0&&p.variance_L===0)return '<p class="note">Cả hai thành phần phương sai bằng 0; không có tỷ trọng tương đối.</p>';
  return `<div class="rop-share" role="img" aria-label="Nhu cầu ${nf(p.share_d*100,2)}%; lead time ${nf(p.share_L*100,2)}%"><div style="width:${p.share_d*100}%;background:#5999c8"></div><div style="width:${p.share_L*100}%;background:#c89352"></div></div><div class="rop-share-label"><span style="color:#367bab">● Nhu cầu: ${nf(p.share_d*100,2)}%</span><span style="color:#946221">● Lead time: ${nf(p.share_L*100,2)}%</span></div>`;
}
function ropMetric(label,value,unit=''){return `<div class="rop-box"><div class="k">${label}</div><div class="v">${value} <small style="font-size:12px;font-weight:600;color:#64748b">${esc(unit)}</small></div></div>`;}
async function loadAndEvaluateRop(sku){
  const evalBox=$('rop-eval-box');
  if(!evalBox)return;
  try{
    const response=await fetch('/api/rop_evaluate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({sku})});
    const j=await response.json();
    if(cur!==sku||$('rop-eval-box')!==evalBox)return;
    if(!response.ok)throw new Error(j.message||j.error||'Không đánh giá được ROP.');
    const u=j.unit||'đơn vị', a=j.inputs||{}, sel=j.selection||{}, p=sel.policy||{};
    const sig=j.signal_code==='REORDER'?'red':j.signal_code==='HOLD'?'grn':'gry';
    evalBox.innerHTML=`<div class="ct" style="font-size:22px">Kết quả áp dụng phương pháp thực tế</div><div class="rop-metrics">${ropMetric('Nhu cầu bình quân dự báo/ngày',nf(a.d,2),u)}${ropMetric('Độ lệch chuẩn nhu cầu',nf(a.sd,2),u)}${ropMetric('Lead time trung bình',nf(a.L,2),'ngày')}${ropMetric('Độ lệch chuẩn lead time',nf(a.sl,2),'ngày')}</div><p class="note" style="margin:12px 0">Mức phục vụ: ${a.z?esc(S.settings.service_level)+'% (Z = '+nf(a.z,2)+')':'Tắt Safety Stock'}</p><b>Tỷ trọng đóng góp phương sai</b>${ropShares(p)}<div class="rop-section"><p class="note">Phương pháp hệ thống tự động chọn</p><h3>${esc(ropModeNames[j.rop_mode]||j.rop_label)}</h3><p class="note">${esc(j.rop_label)}</p><div class="rop-metrics">${ropMetric('Safety Stock',nf(j.safety_stock,2),u)}${ropMetric('Điểm đặt hàng lại',nf(j.rop_R,2),u)}${ropMetric('CV nhu cầu (lịch sử)',sel.cv_d==null?'—':nf(sel.cv_d*100,2)+'%')}${ropMetric('CV lead time',sel.cv_L==null?'—':nf(sel.cv_L*100,2)+'%')}${ropMetric('EOQ tham chiếu',nf(j.eoq_theoretical,1),u)}${ropMetric('Vị thế tồn kho IP',nf(j.ip,1),u)}</div><p style="margin-top:12px">Sai lệch SS so với C đầy đủ (trước làm tròn): <b>${p.ss_error==null?'—':nf(p.ss_error*100,2)+'%'}</b></p><span class="st ${sig}">${esc(j.signal_text)}</span></div>`;
  }catch(e){
  if($('rop-eval-box')===evalBox){evalBox.innerHTML=`<div class="warn danger">${esc(e.message)}</div>`;}}
}
function renderRopSimulation(box,inputs,u){
  const example={d:40,sd:8,L:5,sl:1};
  const initial=inputs&&['d','sd','L','sl'].every(k=>inputs[k]!=null&&Number.isFinite(Number(inputs[k])))&&inputs.L>0?Object.fromEntries(['d','sd','L','sl'].map(k=>[k,Number(inputs[k])])):example;
  const initialSvc=['90','95','99'].includes(String(S.settings.service_level))?String(S.settings.service_level):'95';
  const fields=[['d','Nhu cầu bình quân/ngày',u,0,150,.01],['sd','Độ lệch chuẩn nhu cầu',u,0,50,.01],['L','Lead time trung bình','ngày',.01,20,.01],['sl','Độ lệch chuẩn lead time','ngày',0,10,.01]];
  box.innerHTML=`<div class="rop-section"><p class="note">Giả định dữ liệu lịch sử đã đạt yêu cầu về số lượng và chất lượng. Giá trị khởi tạo từ SKU nếu có đủ tham số.</p>${fields.map(([k,label,unit,min,max,step])=>`<div class="rop-slider"><label for="rop-sim-${k}">${label}<b id="rop-val-${k}"></b></label><input id="rop-sim-${k}" type="range" min="${min}" max="${Math.max(max,Math.ceil(initial[k]*1.2))}" step="${step}" value="${initial[k]}"></div>`).join('')}<div class="rop-slider"><label>Mức phục vụ</label><div class="rop-service">${['90','95','99'].map(v=>`<label><input type="radio" name="rop-sim-svc" value="${v}" ${v===initialSvc?'checked':''}><span>${v}%</span></label>`).join('')}</div></div><div id="rop-sim-result" aria-live="polite"></div><button type="button" class="btn" id="rop-sim-reset" style="width:100%;margin-top:14px">Khôi phục ví dụ ban đầu</button><button type="button" class="btn" id="rop-sim-sku" style="width:100%;margin-top:8px">Dùng lại thông số SKU</button></div>`;
  let timer, serial=0;
  const read=()=>Object.fromEntries(fields.map(([k])=>[k,Number(box.querySelector('#rop-sim-'+k).value)]));
  async function update(){
    const v=read(), target=box.querySelector('#rop-sim-result'), token=++serial;
    for(const [k,label,unit] of fields)box.querySelector('#rop-val-'+k).textContent=nf(v[k],2)+' '+unit;
    const svc=box.querySelector('input[name="rop-sim-svc"]:checked').value;
    try{
      const res=await fetch('/api/rop_simulate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...v,service_level:svc})});
      const p=await res.json();if(token!==serial||!box.isConnected)return;
      if(!res.ok)throw new Error(p.error||'Không tính được mô phỏng.');
      target.innerHTML=`<div class="rop-section"><b>Tỷ trọng đóng góp phương sai</b>${ropShares(p)}</div><div class="rop-section"><p class="note">Phương pháp hệ thống tự động chọn</p><h3>${esc(ropModeNames[p.mode])}</h3><div class="rop-metrics">${ropMetric('Safety Stock',nf(Math.ceil(p.safety_stock),0),u)}${ropMetric('Điểm đặt hàng lại',nf(Math.ceil(p.rop_R),0),u)}${ropMetric('CV nhu cầu',p.cv_d==null?'—':nf(p.cv_d*100,2)+'%')}${ropMetric('CV lead time',nf(p.cv_L*100,2)+'%')}</div><div class="rop-share-label"><span>Sai lệch SS so với mô hình C đầy đủ (trước làm tròn)</span><b>${nf(p.ss_error*100,2)}%</b></div><p class="note">Ngưỡng sai lệch SS: ${nf(p.max_ss_error*100,0)}%. Ngưỡng tỷ trọng phương sai: ${nf(p.threshold*100,2)}%. CV chỉ mô tả biến động. SS và ROP mô phỏng làm tròn lên; kết quả thực tế giữ độ chính xác gốc.</p></div>`;
    }catch(e){if(token===serial&&box.isConnected)target.textContent=e.message;}
  }
  box.querySelectorAll('input').forEach(el=>el.addEventListener('input',()=>{serial++;clearTimeout(timer);timer=setTimeout(update,80);}));
  function reset(v,svc){clearTimeout(timer);for(const [k] of fields)box.querySelector('#rop-sim-'+k).value=v[k];box.querySelector(`input[name="rop-sim-svc"][value="${svc}"]`).checked=true;update();}
  box.querySelector('#rop-sim-reset').onclick=()=>reset(example,'95');
  box.querySelector('#rop-sim-sku').onclick=()=>reset(initial,initialSvc);
  update();
}

function openWarningModal(sku){
  const x=S?.skus.find(v=>v.sku===sku);
  if(!x)return;
  const modal=$('warningModal');
  $('warning-product').textContent=`${x.sku} — ${x.info.name||''}`;
  const warnings=x.warnings.filter(w=>w.level!=='info');
  $('warning-list').innerHTML=warnings.map(w=>`<div class="warn ${w.level==='danger'?'danger':'warn'}"><span aria-hidden="true">!</span><span>${esc(w.text)}</span></div>`).join('')||'<p>Không có cảnh báo.</p>';
  if(!modal.open)modal.showModal();
}

function md(t){return esc(t).replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/^#{1,4}\s*(.+)$/gm,'<b>$1</b>').replace(/^\s*[\*\-]\s+/gm,'• ')}
let advisorRequest=0, advisorBusy=false;
function resetAdvisorUI(){
  advisorRequest++; advisorBusy=false;
  $('adv-btn').disabled=false; $('adv-send').disabled=false; $('adv-q').disabled=false;
  $('adv-btn').textContent='Tạo báo cáo phân tích';
  $('adv-out').textContent='Khu vực hiển thị báo cáo'; $('adv-out').classList.add('ai-placeholder');
  $('adv-answer').hidden=true; $('adv-answer').textContent=''; $('adv-src').hidden=true; $('adv-q').value='';
  const sku=(S.skus.find(x=>x.sku==='SKU005')||S.skus.find(x=>x.decision?.due)||S.skus[0])?.sku;
  const questions=sku?[`Tại sao ${sku} cần hoặc chưa cần đặt hàng?`,`Ràng buộc nào ảnh hưởng đến lượng đặt ${sku}?`,'Kết quả mô phỏng phản ánh điều gì?']:['Kết quả mô phỏng phản ánh điều gì?'];
  const box=$('adv-suggestions'); box.replaceChildren();
  for(const q of questions){const b=document.createElement('button');b.type='button';b.className='ai-suggestion';b.textContent=q;b.onclick=()=>{$('adv-q').value=q; $('adv-q').focus()};box.appendChild(b)}
}
function sendAdvisorQuestion(){const q=$('adv-q').value.trim();if(q)askAdvisor(q)}
async function askAdvisor(q){
  if(advisorBusy)return;
  if(!S){alert('Vui lòng tải dữ liệu Excel trước.');return}
  q=String(q||'').trim(); const isQuestion=Boolean(q), token=++advisorRequest;
  const out=$(isQuestion?'adv-answer':'adv-out');
  advisorBusy=true; $('adv-btn').disabled=true; $('adv-send').disabled=true; $('adv-q').disabled=true;
  $('adv-suggestions').querySelectorAll('button').forEach(b=>b.disabled=true);
  if(!isQuestion){$('adv-btn').textContent='Đang phân tích...';$('adv-src').hidden=true}
  out.hidden=false;out.classList.remove('ai-placeholder');out.innerHTML='<span class="spin"></span> Đang phân tích...';
  try{
    const response=await fetch('/api/advisor',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q})});
    const j=await response.json(); if(token!==advisorRequest)return;
    if(!response.ok||j.error)throw new Error(j.error||'Không thể kết nối AI.');
    const source=j.source==='gemini'?'Gemini':j.source==='local'?'Báo cáo nội bộ':'Chưa kết nối';
    out.innerHTML=(isQuestion?'<b>Câu hỏi:</b> '+esc(q)+'<br><b>'+source+'</b><br><br>':'')+md(j.text||'Không có nội dung phản hồi.');
    if(!isQuestion){$('adv-src').textContent=source;$('adv-src').hidden=false}
    else $('adv-q').value='';
  }catch(e){if(token===advisorRequest)out.textContent='Lỗi: '+e.message}
  finally{if(token===advisorRequest){advisorBusy=false;$('adv-btn').disabled=false;$('adv-send').disabled=false;$('adv-q').disabled=false;$('adv-btn').textContent='Tạo báo cáo phân tích';$('adv-suggestions').querySelectorAll('button').forEach(b=>b.disabled=false)}}
}

async function applySettings(){
  const b=$('s-apply'); b.disabled=true; b.textContent='Đang chạy lại...';
  const body={model:$('s-model').value,use_ss:$('s-ss').value==='1',service_level:$('s-sl').value,rerun:true};
  if($('s-key').value) body.api_key=$('s-key').value;
  try{const r=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const j=await r.json();
    if(!r.ok)throw new Error(j.error); scen=null; loadState(j); pollBacktest(); go('overview');}
  catch(e){alert(e.message)}
  b.disabled=false; b.textContent='Áp dụng & chạy lại';
}

(async()=>{
  openModal();
  const j=await (await fetch('/api/state')).json();
  if(j.loaded){closeModal();loadState(j);pollBacktest()}
})();
</script>
</body>
</html>
"""


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    threading.Timer(1.0, lambda: webbrowser.open(f'http://127.0.0.1:{port}')).start()
    app.run(host='127.0.0.1', port=port, debug=True, use_reloader=True, threaded=True)