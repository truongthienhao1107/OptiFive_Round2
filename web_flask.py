"""
EOQ AI - Trang web dự báo nhu cầu & tối ưu EOQ (AI In Economics 2026 - HCMUTE)

CÁCH DÙNG
    1. Đặt file này CẠNH main.py (cùng thư mục với 01_data_loader.py ... 06_export_excel.py).
    2. pip install flask pandas numpy scikit-learn openpyxl   (thêm: google-genai nếu muốn dùng Gemini)
    3. python web.py        ->  mở http://127.0.0.1:5000
    4. Tải file Excel lên -> hệ thống chạy pipeline Bước 1-3 (đọc dữ liệu -> dự báo -> EOQ/ROP)
       và hiển thị dashboard. Bước 4 (LLM) chỉ GIẢI THÍCH kết quả đã tính, không tự tạo số liệu.

Toàn bộ phép tính lấy từ các module trong zip của bạn, web.py không viết lại công thức EOQ cho phần chính.
"""
import importlib
import io
import math
import os
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

import numpy as np
import pandas as pd
from flask import Flask, Response, jsonify, request, send_file

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

# Các module đặt tên bắt đầu bằng số nên phải import bằng importlib (giống main.py)
data_loader_mod = importlib.import_module('01_data_loader')
demand_forecasting_mod = importlib.import_module('02_demand_forecasting')
inventory_opt_mod = importlib.import_module('03_inventory_optimization')
llm_advisor_mod = importlib.import_module('04_llm_advisor')

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50 MB

DEMO_FILE = BASE_DIR / 'Du_lieu_demo.xlsx'
Z_TABLE = {'90': 1.28, '95': 1.64, '99': 2.33}  # mức phục vụ -> z (z=1,64 theo slide 105)

# Trạng thái lưu trong bộ nhớ (ứng dụng 1 người dùng, chạy local)
STATE = {
    'loaded': False,
    'filename': None,
    'settings': {'model': 'Tự động (chọn theo kiểm định)', 'use_ss': False, 'service_level': '95'},
    'api_key': os.environ.get('GEMINI_API_KEY', ''),
    'data': None,
    'forecast_results': None,
    'forecast_table': None,
    'result_df': None,
    'econ_by_sku': {},
    'payload': None,
    'backtest': {'status': 'idle'},
    'bt_cache': None,   # kết quả backtest đã chạy cho file hiện tại (tránh chạy lại khi đổi cài đặt)
    'run_id': 0,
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


# ----------------------------------------------------------------------------- pipeline
def _bt_key(path):
    try:
        return (str(path), os.path.getmtime(path))
    except OSError:
        return (str(path), None)


def get_backtest(forecaster, path):
    """Chạy backtest (~1 phút) hoặc lấy lại kết quả đã có cho cùng file dữ liệu."""
    key = _bt_key(path)
    with LOCK:
        c = STATE.get('bt_cache')
        if c and c['key'] == key:
            return c['bt'], c['summ']
    bt = forecaster.run_backtest()
    summ = forecaster.summarize_backtest(bt)
    with LOCK:
        STATE['bt_cache'] = {'key': key, 'bt': bt, 'summ': summ}
    return bt, summ


def run_pipeline_from_file(path, filename, settings):
    """Bước 1-3 giống main.py, nhưng giữ kết quả trong bộ nhớ thay vì ghi CSV."""
    loader = data_loader_mod.DataLoader(path)
    data = loader.get_all_data()

    forecaster = demand_forecasting_mod.DemandForecaster(data['sales'], data['economic'])
    if settings['model'] == demand_forecasting_mod.MODEL_AUTO:
        # Chế độ tự động: kiểm định trước, mỗi SKU dùng mô hình có WAPE tốt hơn (RF cần hơn MA >= 5%).
        bt, _summ = get_backtest(forecaster, path)
        best_models = forecaster.select_best_models(bt)
        forecast_results = forecaster.forecast_all(model_type=settings['model'], best_models=best_models)
    else:
        forecast_results = forecaster.forecast_all(model_type=settings['model'])
    forecast_table = forecaster.get_standard_forecast_table(results=forecast_results)

    z = Z_TABLE.get(settings['service_level'], 1.64) if settings['use_ss'] else None
    optimizer = inventory_opt_mod.InventoryOptimizer(data['economic'], data['inventory'], service_level_z=z)
    result_df = optimizer.calculate_optimization(forecast_results)

    return data, forecaster, forecast_results, forecast_table, result_df


def build_import_stats(imports_df):
    """Thời gian giao hàng thực tế từ sheet nhập hàng (để cảnh báo lead time bất ổn)."""
    stats = {}
    if imports_df is None or imports_df.empty:
        return stats
    d = imports_df.dropna(subset=['Ngày đặt hàng', 'Ngày nhận thực tế']).copy()
    d['lt'] = (d['Ngày nhận thực tế'] - d['Ngày đặt hàng']).dt.days
    for sku, g in d.groupby('Mã sản phẩm'):
        stats[sku] = {'mean': float(g['lt'].mean()), 'std': float(g['lt'].std()) if len(g) > 1 else 0.0,
                      'max': float(g['lt'].max()), 'n': int(len(g))}
    return stats


def build_warnings(sku, row, econ, fc, imp):
    w = []
    if row.get('Trạng thái tính toán') != 'Thành công':
        w.append({'level': 'danger', 'text': row.get('Trạng thái tính toán', 'Không tính được')})
        return w
    if fc['so_ngay_thieu_du_lieu'] > 0:
        w.append({'level': 'warn', 'text': f"Thiếu {fc['so_ngay_thieu_du_lieu']} ngày dữ liệu bán, hệ thống đã điền 0."})
    if fc.get('RF_khong_huan_luyen'):
        w.append({'level': 'warn', 'text': 'Random Forest chưa đủ mẫu để huấn luyện, đang dùng trung bình.'})
    if row.get('Chi phí mua hàng CD') is None:
        w.append({'level': 'info', 'text': 'Chưa có giá mua C: chưa tính được tiền hàng CD và tổng chi phí TC.'})
    if row.get('Vị thế tồn kho IP') is None:
        w.append({'level': 'info', 'text': 'Thiếu OH/SR/BO (cột "Hàng còn nợ chưa giao BO"): chưa kết luận đặt ngay.'})
    # MOQ so với EOQ (quy đổi MOQ từ đơn vị nhập sang đơn vị bán)
    try:
        moq = float(econ.get('MOQ (đơn vị nhập)'))
        conv = float(econ.get('Quy đổi đơn vị', 1))
        if moq * conv > row['EOQ Q* (đơn vị)']:
            w.append({'level': 'warn', 'text': f"MOQ ({moq * conv:,.0f} {row.get('Đơn vị', '')}) lớn hơn EOQ "
                                               f"({row['EOQ Q* (đơn vị)']:,.0f}): phải đặt tối thiểu theo MOQ."})
    except (TypeError, ValueError):
        pass
    # Lead time thực tế so với dự kiến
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
    opts = [('Đặt ít hơn EOQ (50%)', eoq * 0.5), ('Đặt ít hơn EOQ (75%)', eoq * 0.75),
            ('Đặt đúng EOQ', eoq), ('Đặt nhiều hơn EOQ (125%)', eoq * 1.25), ('Đặt nhiều hơn EOQ (150%)', eoq * 1.5)]
    if Q0:
        opts.append(('Lượng đặt hiện tại Q0', Q0))
    base = (D / eoq) * S + (eoq / 2) * H
    for name, q in opts:
        oc, hc = (D / q) * S, (q / 2) * H
        rows.append({'name': name, 'q': q, 'orders': D / q, 'ordering': oc, 'holding': hc, 'total': oc + hc,
                     'avg_inv': q / 2, 'extra_pct': (oc + hc - base) / base * 100})
    return rows


def build_payload(data, forecaster, forecast_results, forecast_table, result_df):
    econ_by_sku = {r['Mã sản phẩm']: r for _, r in data['economic'].iterrows()}
    imp_stats = build_import_stats(data['imports'])
    skus = []
    for _, row in result_df.iterrows():
        row = row.astype(object).where(pd.notna(row), None).to_dict()
        sku = row['Mã SKU']
        fc = forecast_results[sku]
        econ = econ_by_sku.get(sku, {})
        item = {'sku': sku, 'row': row, 'warnings': build_warnings(sku, row, econ, fc, imp_stats.get(sku))}

        # Lịch sử + dự báo theo ngày để vẽ biểu đồ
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
            'std_daily': fc['std_daily'],
            'mean_daily': fc['mean_daily'],
        }
        if row.get('Trạng thái tính toán') == 'Thành công':
            H, S, D = row['Chi phí lưu kho H'], float(econ['Chi phí đặt hàng S (đồng/lần)']), row['Nhu cầu năm D']
            item['curve'] = cost_curve(D, S, H, row['EOQ Q* (đơn vị)'])
            item['options'] = compare_options(D, S, H, row['EOQ Q* (đơn vị)'], row.get('Lượng đặt hiện tại Q0'))
            item['params'] = {
                'S': S, 'H': H, 'D': D, 'd': row['Nhu cầu/ngày d'],
                'L': float(econ['Lead time dự kiến (ngày)']),
                'N': float(econ.get('Số ngày hoạt động trong năm N') or 250),
                'sigma_d': fc['std_daily'],
            }
        item['info'] = {
            'name': row.get('Tên sản phẩm', ''), 'category': econ.get('Danh mục', ''),
            'unit': fc.get('Đơn vị', ''), 'import_unit': econ.get('Đơn vị nhập', ''),
            'conv': econ.get('Quy đổi đơn vị'), 'moq': econ.get('MOQ (đơn vị nhập)'),
            'shelf_days': econ.get('Hạn sử dụng (ngày)'),
            'lead_time': econ.get('Lead time dự kiến (ngày)'),
            'S': econ.get('Chi phí đặt hàng S (đồng/lần)'),
        }
        skus.append(item)

    return {
        'skus': skus,
        'forecast_table': df_records(forecast_table),
        'summary': {
            'n_sales_rows': len(data['sales']), 'n_import_rows': len(data['imports']),
            'n_inventory_rows': len(data['inventory']), 'n_sku': len(data['economic']),
            'sales_from': data['sales']['Ngày bán'].min().strftime('%d/%m/%Y'),
            'sales_to': data['sales']['Ngày bán'].max().strftime('%d/%m/%Y'),
        },
    }


def start_backtest(run_id, forecaster, path):
    """Kiểm định chạy nền (mất ~1 phút) để không làm treo trang; dùng lại kết quả nếu đã có."""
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


def process_file(path, filename):
    with LOCK:
        settings = dict(STATE['settings'])
    data, forecaster, fres, ftable, rdf = run_pipeline_from_file(path, filename, settings)
    payload = build_payload(data, forecaster, fres, ftable, rdf)
    with LOCK:
        STATE['run_id'] += 1
        run_id = STATE['run_id']
        STATE.update(loaded=True, filename=filename, data=data, forecaster=forecaster,
                     forecast_results=fres, forecast_table=ftable, result_df=rdf, payload=payload,
                     bt_df=None, bt_summary=None, source_path=str(path))
    start_backtest(run_id, forecaster, path)


def state_response():
    with LOCK:
        if not STATE['loaded']:
            return {'loaded': False, 'has_demo': DEMO_FILE.exists()}
        return clean({'loaded': True, 'filename': STATE['filename'], 'settings': STATE['settings'],
                      'has_key': bool(STATE['api_key']), 'has_demo': DEMO_FILE.exists(), **STATE['payload']})


# ----------------------------------------------------------------------------- API
@app.route('/')
def index():
    return Response(HTML, mimetype='text/html; charset=utf-8')


@app.route('/api/state')
def api_state():
    return jsonify(state_response())


@app.route('/api/upload', methods=['POST'])
def api_upload():
    try:
        if request.form.get('use_demo') == '1':
            if not DEMO_FILE.exists():
                return jsonify({'error': 'Không tìm thấy Du_lieu_demo.xlsx cạnh web.py.'}), 400
            process_file(DEMO_FILE, DEMO_FILE.name)
        else:
            f = request.files.get('file')
            if not f or not f.filename:
                return jsonify({'error': 'Chưa chọn file.'}), 400
            if not f.filename.lower().endswith(('.xlsx', '.xlsm', '.xls')):
                return jsonify({'error': 'Chỉ hỗ trợ file Excel (.xlsx) có đủ các sheet dữ liệu.'}), 400
            suffix = Path(f.filename).suffix
            tmp = Path(tempfile.gettempdir()) / f'eoq_upload{suffix}'
            f.save(tmp)
            process_file(tmp, f.filename)
        return jsonify(state_response())
    except (ValueError, FileNotFoundError, RuntimeError, KeyError) as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:  # noqa
        return jsonify({'error': f'Lỗi không mong muốn: {e}'}), 500


@app.route('/api/settings', methods=['POST'])
def api_settings():
    body = request.get_json(force=True)
    with LOCK:
        s = STATE['settings']
        if body.get('model') in ('Random Forest', 'Moving Average', demand_forecasting_mod.MODEL_AUTO):
            s['model'] = body['model']
        s['use_ss'] = bool(body.get('use_ss', s['use_ss']))
        if str(body.get('service_level')) in Z_TABLE:
            s['service_level'] = str(body['service_level'])
        if 'api_key' in body and body['api_key'] is not None:
            STATE['api_key'] = body['api_key'].strip()
        src, name, loaded = STATE.get('source_path'), STATE['filename'], STATE['loaded']
    if loaded and body.get('rerun'):
        try:
            process_file(src, name)
        except Exception as e:  # noqa
            return jsonify({'error': str(e)}), 400
    return jsonify(state_response())


@app.route('/api/backtest')
def api_backtest():
    with LOCK:
        return jsonify(clean(STATE['backtest']))


@app.route('/api/export')
def api_export():
    with LOCK:
        if not STATE['loaded']:
            return jsonify({'error': 'Chưa có dữ liệu'}), 400
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine='openpyxl') as w:
            STATE['result_df'].to_excel(w, sheet_name='eoq_results', index=False)
            STATE['forecast_table'].to_excel(w, sheet_name='demand_forecast', index=False)
            if STATE.get('bt_summary') is not None and not STATE['bt_summary'].empty:
                STATE['bt_summary'].to_excel(w, sheet_name='backtest_summary', index=False)
                STATE['bt_df'].to_excel(w, sheet_name='backtest_monthly', index=False)
        buf.seek(0)
    return send_file(buf, as_attachment=True, download_name='Ket_qua_EOQ.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route('/api/demo_file')
def api_demo_file():
    if not DEMO_FILE.exists():
        return jsonify({'error': 'Không có file demo'}), 404
    return send_file(DEMO_FILE, as_attachment=True, download_name='Du_lieu_demo.xlsx')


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
        ss0 = z * params['sigma_d'] * math.sqrt(params['L']) if z else 0
        sc = eoq_calc(params['D'] * dm, params['S'], params['H'] * hm,
                      params['d'] * dm, params['L'] + lead_add, params['N'])
        ss1 = z * params['sigma_d'] * dm * math.sqrt(params['L'] + lead_add) if z else 0
        rop0, rop1 = base['rop'] + ss0, sc['rop'] + ss1
        ip = r.get('Vị thế tồn kho IP')

        rows.append({
            'sku': sku, 'name': r.get('Tên sản phẩm'),
            'demand_pct': demand_pct, 'lead_add': lead_add, 'holding_pct': holding_pct,
            'eoq_base': base['eoq'], 'eoq_new': sc['eoq'],
            'rop_base': rop0, 'rop_new': rop1,
            'cost_base': base['cost'], 'cost_new': sc['cost'],
            'cost_change_pct': (sc['cost'] - base['cost']) / base['cost'] * 100,
            'ip': ip,
            'status_new': None if ip is None else (
                f'CẦN ĐẶT LẠI (Do IP: {ip:,.0f} <= ROP: {rop1:,.0f})' if ip <= rop1 
                else f'CHƯA CẦN ĐẶT LẠI (Do IP: {ip:,.0f} > ROP: {rop1:,.0f})'
            ),
            'note': 'Điểm đặt lại tăng ' + f"{rop1 - rop0:,.0f}" + ' đơn vị',
        })
        scenario_params.append({
            'sku': sku, 'demand_pct': demand_pct,
            'lead_add': lead_add, 'holding_pct': holding_pct
        })

    return jsonify(clean({'rows': rows, 'params': {'products': scenario_params}}))


# ----------------------------------------------------------------------------- AI Advisor (Bước 4)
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
- Nêu lượng EOQ đề xuất cho các SKU cần ưu tiên.
- So sánh EOQ với cách đặt cũ Q0 về tổng chi phí.
- Nhận xét mức tiết kiệm và sự phù hợp với cửa hàng.

3. SO SÁNH THỜI ĐIỂM ĐẶT HÀNG
- Nếu có dữ liệu ngày A/B, so sánh rủi ro thiếu hàng, sức chứa kho, hạn sử dụng và tổng chi phí.
- Nếu có kịch bản giao trễ, nêu phương án ít rủi ro hơn.
- Chỉ rõ ngày đặt hàng phù hợp hơn nếu đủ căn cứ.
- Nếu không có dữ liệu A/B, không tự đề xuất ngày cụ thể (ghi ngắn gọn: Chưa có dữ liệu kịch bản A/B).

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
    lines = [f"Mô hình dự báo: {model}. Safety stock: {'bật (z=' + str(z) + ')' if z else 'tắt (EOQ/ROP cơ bản)'}.",
             "Giả định của nhóm: nhu cầu năm D = (dự báo tháng tới / số ngày tháng) x N; N lấy từ dữ liệu.", "", "KẾT QUẢ TỪNG SKU:"]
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
            f"Cảnh báo: {'; '.join(w['text'] for w in it['warnings']) or 'không'}")
        if bt.get('status') == 'done':
            for s in bt['summary']:
                if s['Mã SKU'] == 'Tất cả SKU':
                    lines.append(f"\nKiểm định ({s['Số tháng kiểm định']} lượt SKU-tháng): MAE MA={s['MAE MA']}, MAE RF={s['MAE RF']}, "
                                f"WAPE MA={s['WAPE MA (%)']}%, WAPE RF={s['WAPE RF (%)']}%, "
                                f"MAPE MA={s['MAPE MA (%)']}%, MAPE RF={s['MAPE RF (%)']}%.")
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
    """Báo cáo dự phòng khi chưa có API key: chỉ trình bày lại số liệu đã tính."""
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
    out.append("- Cần đặt lại ngay: " + (', '.join(urgent) if urgent else 'không có SKU nào được xác định') + '.')
    if nodata:
        out.append(f"- Chưa đủ dữ liệu OH/SR/BO để kết luận đặt ngay: {len(nodata)} SKU. Hãy bổ sung cột \"Hàng còn nợ chưa giao BO\".")
    out += ["", "**2. Ý nghĩa**",
            "- EOQ trả lời câu hỏi *đặt bao nhiêu mỗi lần* để cân bằng chi phí đặt hàng và chi phí lưu kho.",
            "- ROP trả lời câu hỏi *khi nào đặt*: khi vị thế tồn kho IP chạm hoặc thấp hơn ROP.", ""]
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
    """Gọi Gemini qua LLMAdvisor (04_llm_advisor.py). Trả (text, error)."""
    with LOCK:
        key = STATE['api_key']
    if not key:
        return None, 'no_key'
    adv = llm_advisor_mod.LLMAdvisor(api_key=key)
    if not adv.client:
        return None, 'Chưa cài thư viện google-genai (pip install google-genai).'
    try:
        resp = adv.client.models.generate_content(model='gemini-3.8-flash', contents=prompt)
        return resp.text, None
    except Exception as e:  # noqa
        return None, f'Lỗi gọi Gemini API: {e}'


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
            
    ctx = build_context(scenario)
    question = (b.get('question') or '').strip()

    # 1. Chuyển kết quả kịch bản rủi ro thành dạng văn bản cho AI đọc
    scenario_str = str(scenario) if scenario else "Không có kịch bản rủi ro nào được chạy"

    # 2. Định dạng prompt bằng PROMPT_TEMPLATE mới
    full_prompt = PROMPT_TEMPLATE.format(
        data_summary_str=ctx,
        scenario_summary_str=scenario_str
    )

    # 3. Nối thêm câu hỏi tự do của người dùng nếu có
    if question:
        full_prompt += f"\n\nCÂU HỎI BỔ SUNG CỦA CHỦ CỬA HÀNG:\n{question}"

    text, err = llm_generate(full_prompt)
    if text:
        return jsonify({'text': text, 'source': 'gemini'})
    if question:
        msg = ('Chưa có Gemini API key nên chưa trả lời câu hỏi tự do được. Hãy nhập key.'
               if err == 'no_key' else err)
        return jsonify({'text': msg, 'source': 'none'})
    note = '' if err == 'no_key' else f"\n\n> {err}"
    return jsonify({'text': local_report(scenario) + note, 'source': 'local'})


HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EOQ AI - Dự báo nhu cầu & EOQ</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
:root{--g:#0f766e;--g2:#0d9488;--gd:#115e59;--g-soft:#ecfdf5;--ink:#0f172a;--mut:#64748b;--line:#e2e8f0;--bg:#f8fafc;--card:#fff;--cyan:#06b6d4;--warn:#d97706;--danger:#dc2626}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink);font-size:14px}
button{font-family:inherit;cursor:pointer}
/* header */
header{height:68px;background:#fff;border-bottom:1px solid var(--line);display:flex;align-items:center;padding:0 26px;gap:14px;position:sticky;top:0;z-index:20}
.logo{display:flex;align-items:center;gap:10px;font-weight:800;font-size:19px;color:var(--g)}
.logo i{width:38px;height:38px;border-radius:11px;background:var(--g-soft);display:grid;place-items:center;border:1px solid #a7f3d0}
.logo-sub{color:#334155;font-weight:500;font-size:15px;padding-left:14px;border-left:1px solid var(--line)}
.sp{flex:1}
.pill{border:1px solid var(--line);background:#f1f5f9;border-radius:12px;padding:9px 16px;font-weight:600;font-size:13px;color:#334155;display:flex;gap:8px;align-items:center}
.pill.green{background:var(--g-soft);border-color:#a7f3d0;color:var(--g)}
.pill.dark{background:var(--gd);color:#fff;border-color:var(--gd)}
.dot{width:7px;height:7px;border-radius:50%;background:#10b981}
/* layout */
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
/* modal */
.ov{position:fixed;inset:0;background:rgba(51,65,85,.65);backdrop-filter:blur(3px);z-index:50;display:none;align-items:center;justify-content:center;padding:20px}
.ov.on{display:flex}
.modal{background:#fff;border-radius:28px;width:100%;max-width:720px;padding:40px 40px 32px;text-align:center;max-height:94vh;overflow:auto}
.modal .ico{margin:0 auto 22px;width:84px;height:84px;border-radius:22px;background:#ecfeff}
.modal .ico svg{width:38px;height:38px}
.modal h2{font-size:27px;font-weight:800;margin-bottom:10px}
.modal p.d{color:var(--mut);line-height:1.55;max-width:520px;margin:0 auto 24px}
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
@media(max-width:1100px){.scenario-row{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:620px){.scenario-row{grid-template-columns:1fr}}
.note{color:var(--mut);font-size:12.5px;line-height:1.55}
.empty{padding:50px;text-align:center;color:var(--mut)}
@media(max-width:1000px){aside{display:none}.grid3,.grid2,.eq,.banner{grid-template-columns:1fr}.banner>div+div{border-left:0;border-top:1px solid rgba(255,255,255,.12)}.logo-sub{display:none}}
</style>
</head>
<body>
<header>
  <div class="logo"><i><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#0f766e" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 8l-9-5-9 5v8l9 5 9-5V8z"/><path d="M3 8l9 5 9-5M12 13v8"/></svg></i>EOQ AI</div>
  <div class="logo-sub">Dự báo nhu cầu &amp; EOQ cho bán lẻ thực phẩm, đồ uống</div>
  <div class="sp"></div>
  <button class="pill" onclick="openModal()"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#0f766e" stroke-width="2.2"><path d="M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8z"/><path d="M12 17v-6m-3 3l3-3 3 3"/></svg>Đổi File Dữ Liệu</button>
  <div class="pill green"><span class="dot"></span>AI In Economics 2026</div>
  <div class="pill dark" id="pageTag">01 · Tổng quan</div>
</header>
<div class="wrap">
<aside>
  <div class="nav-t">MENU ĐIỀU HƯỚNG</div>
  <button class="nav on" data-p="overview"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 3l9 8h-3v9h-5v-6h-2v6H6v-9H3z"/></svg>Tổng quan</button>
  <button class="nav" data-p="forecast"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M4 20V10h4v10zm6 0V4h4v16zm6 0v-7h4v7z"/></svg>Dự báo nhu cầu</button>
  <button class="nav" data-p="eoq"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M2 20v-6h6v6zm7 0v-6h6v6zm7 0v-6h6v6zM5 12V6h6v6zm8 0V6h6v6z"/></svg>EOQ &amp; Tồn kho</button>
  <button class="nav" data-p="products"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M9 6h11M9 12h11M9 18h11"/><path d="M3.5 6l1 1 2-2M3.5 12l1 1 2-2M3.5 18l1 1 2-2"/></svg>Sản phẩm</button>
  <button class="nav" data-p="advisor"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2a2 2 0 011 3.7V7h4a3 3 0 013 3v7a3 3 0 01-3 3H7a3 3 0 01-3-3v-7a3 3 0 013-3h4V5.7A2 2 0 0112 2zM8.5 12a1.5 1.5 0 100 3 1.5 1.5 0 000-3zm7 0a1.5 1.5 0 100 3 1.5 1.5 0 000-3z"/></svg>AI Advisor<span class="badge">GEMINI</span></button>
  <button class="nav" data-p="settings"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M19.4 13a7.5 7.5 0 000-2l2-1.6-2-3.4-2.4 1a7.6 7.6 0 00-1.7-1L15 3.4h-4L10.7 6a7.6 7.6 0 00-1.7 1l-2.4-1-2 3.4 2 1.6a7.5 7.5 0 000 2l-2 1.6 2 3.4 2.4-1c.5.4 1.1.7 1.7 1l.3 2.6h4l.3-2.6c.6-.3 1.2-.6 1.7-1l2.4 1 2-3.4zM13 15.5a3.5 3.5 0 110-7 3.5 3.5 0 010 7z"/></svg>Cài đặt</button>
  <div class="sidecard"><b><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#0f766e" stroke-width="2"><path d="M22 10L12 5 2 10l10 5z"/><path d="M6 12v5c3 2 9 2 12 0v-5"/></svg>HCMUTE 2026</b>Ứng dụng AI dự báo nhu cầu &amp; Tối ưu hóa EOQ cho SMEs (Đơn vị VNĐ).</div>
</aside>
<main>

<!-- TỔNG QUAN -->
<section class="page on" id="p-overview">
  <div class="ph"><div><h1>Tổng quan tồn kho</h1><p class="sub">Dữ liệu phân tích và khuyến nghị định lượng thời gian thực (Tính theo VNĐ)</p></div>
    <select class="skusel" onchange="selectSku(this.value)"></select></div>
  <div id="ov-body"></div>
</section>

<!-- DỰ BÁO -->
<section class="page" id="p-forecast">
  <div class="ph"><div><h1>Dự báo nhu cầu</h1><p class="sub">Dự báo tổng nhu cầu cả tháng kế tiếp bằng Machine Learning, kiểm định bằng backtest theo tháng</p></div>
    <select class="skusel" onchange="selectSku(this.value)"></select></div>
  <div id="fc-body"></div>
</section>

<!-- EOQ -->
<section class="page" id="p-eoq">
  <div class="ph"><div><h1>EOQ &amp; Tồn kho</h1><p class="sub">EOQ, chi phí, điểm đặt lại tính bằng công thức</p></div>
    <select class="skusel" onchange="selectSku(this.value)"></select></div>
  <div id="eoq-body"></div>
</section>

<!-- SẢN PHẨM -->
<section class="page" id="p-products">
  <div class="ph"><div><h1>Sản phẩm</h1><p class="sub">Toàn bộ mặt hàng trong file dữ liệu. Bấm vào một dòng để xem chi tiết.</p></div></div>
  <div class="card scroll" id="pr-body"></div>
</section>

<!-- ADVISOR -->
<section class="page" id="p-advisor">
  <div class="ph"><div><h1>AI Advisor</h1><p class="sub">LLM chỉ giải thích số liệu đã tính, không tự tạo số liệu</p></div></div>
  <div class="card" style="margin-bottom:22px">
    <div class="ct">Kịch bản rủi ro (tính bằng công thức)</div>
    <div style="max-width:260px;margin-bottom:16px">
      <label for="sc-count" style="display:block;font-size:12px;font-weight:600;color:#475569;margin-bottom:6px">Chọn số sản phẩm</label>
      <select id="sc-count" style="width:100%" onchange="renderScenarioRows()">
        <option value="1">1 sản phẩm</option>
      </select>
    </div>
    <div id="sc-products" style="display:grid;gap:12px;margin-bottom:16px"></div>
    <button class="btn" onclick="runScenario()">Tính kịch bản</button>
    <div class="scroll" id="sc-out" style="margin-top:16px"></div>
  </div>
  <div class="card">
    <div class="ct">Báo cáo &amp; hỏi đáp <span class="tag" id="adv-src">Gemini</span></div>
    <div class="mrow" style="justify-content:flex-start;margin:0 0 14px">
      <button class="btn" id="adv-btn" onclick="askAdvisor('')">Tạo báo cáo phân tích</button>
    </div>
    <div style="display:flex;gap:10px;margin-bottom:16px">
      <input type="text" id="adv-q" style="flex:1" placeholder="Hỏi về kết quả, ví dụ: Vì sao EOQ của SKU001 là như vậy?" onkeydown="if(event.key==='Enter')askAdvisor(this.value)">
      <button class="btn ghost" onclick="askAdvisor(document.getElementById('adv-q').value)">Gửi</button>
    </div>
    <div class="adv" id="adv-out"><span class="note">Bấm "Tạo báo cáo phân tích". Nếu đã tính kịch bản ở trên, báo cáo sẽ kèm kịch bản đó.</span></div>
  </div>
</section>

<!-- CÀI ĐẶT -->
<section class="page" id="p-settings">
  <div class="ph"><div><h1>Cài đặt</h1><p class="sub">Thay đổi tham số rồi bấm "Áp dụng &amp; chạy lại"</p></div></div>
  <div class="card">
    <div class="form">
      <div><label>Mô hình dự báo</label><select id="s-model"><option>Tự động (chọn theo kiểm định)</option><option>Random Forest</option><option>Moving Average</option></select></div>
      <div><label>Dự trữ an toàn (Safety Stock)</label><select id="s-ss"><option value="0">Tắt - EOQ/ROP cơ bản</option><option value="1">Bật - ROP = dL + zσ√L</option></select></div>
      <div><label>Mức phục vụ (z)</label><select id="s-sl"><option value="90">90% (z = 1,28)</option><option value="95">95% (z = 1,64)</option><option value="99">99% (z = 2,33)</option></select></div>
      <div><label>Gemini API key (chỉ lưu trong bộ nhớ khi chạy)</label><input type="password" id="s-key" placeholder="AIza..."></div>
    </div>
    <p class="note" style="margin-bottom:16px">Để trống mục Safety Stock nếu chỉ cần EOQ và ROP cơ bản. Chế độ tự động chọn mô hình cho từng SKU theo WAPE kiểm định: Random Forest chỉ được chọn khi tốt hơn Moving Average ít nhất 5%, nếu không dùng Moving Average. Kết quả kiểm định xem ở tab Dự báo nhu cầu.</p>
    <div class="mrow" style="justify-content:flex-start;margin:0">
      <button class="btn" id="s-apply" onclick="applySettings()">Áp dụng &amp; chạy lại</button>
      <button class="btn ghost" onclick="location.href='/api/export'">Xuất kết quả Excel</button>
    </div>
  </div>
</section>

</main></div>

<!-- MODAL TẢI FILE -->
<div class="ov on" id="modal">
  <div class="modal">
    <div class="ico"><svg viewBox="0 0 24 24" fill="none" stroke="#0d9488" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8z"/><path d="M12 17v-6m-3 3l3-3 3 3"/></svg></div>
    <h2>Tải Lên Dữ Liệu Doanh Nghiệp</h2>
    <p class="d">Chọn file Excel (<code>.xlsx</code>) chứa dữ liệu bán hàng &amp; thông số kinh tế để AI tiến hành dự báo và tối ưu hoá EOQ</p>
    <div class="drop" id="drop" onclick="document.getElementById('file').click()">
      <svg width="46" height="46" viewBox="0 0 24 24" fill="#94a3b8"><path d="M19.4 10a7.5 7.5 0 00-14.3-1.5A5.5 5.5 0 006 19.5h12.5a4.5 4.5 0 00.9-9.5zM12 8l4 4h-3v4h-2v-4H8z"/></svg>
      <b>Bấm vào đây để chọn file Excel</b>
      <span>Cần đủ các sheet: Dữ liệu bán hàng hằng ngày, Dữ liệu nhập hàng, Dữ liệu tồn kho hiện tại, Thông số kinh tế và đặt hàng</span>
    </div>
    <input type="file" id="file" accept=".xlsx,.xlsm,.xls" hidden>
    <div class="loading" id="loading"><span class="spin"></span><div style="margin-top:10px">Đang đọc dữ liệu, dự báo nhu cầu và tính EOQ... (vài giây)</div></div>
    <div class="err" id="err"></div>
    <div class="mrow" id="mbtns">
      <button class="btn ghost" id="demoBtn" onclick="useDemo()" style="display:none">Dùng file demo</button>
      <button class="btn ghost" id="closeBtn" onclick="closeModal()" style="display:none">Đóng</button>
    </div>
  </div>
</div>

<script>
let S=null, cur=null, charts={}, btTimer=null;
const $=id=>document.getElementById(id);
const nf=(v,d=0)=>v==null?'—':Number(v).toLocaleString('vi-VN',{minimumFractionDigits:d,maximumFractionDigits:d});
const PAGES={overview:'01 · Tổng quan',forecast:'02 · Dự báo nhu cầu',eoq:'03 · EOQ & Tồn kho',products:'04 · Sản phẩm',advisor:'05 · AI Advisor',settings:'06 · Cài đặt'};
const esc=s=>String(s??'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
let scen=null;

document.querySelectorAll('.nav').forEach(b=>b.onclick=()=>go(b.dataset.p));
function go(p){
  document.querySelectorAll('.nav').forEach(b=>b.classList.toggle('on',b.dataset.p===p));
  document.querySelectorAll('.page').forEach(x=>x.classList.toggle('on',x.id==='p-'+p));
  $('pageTag').textContent=PAGES[p]; window.scrollTo(0,0);
  if(S) render();
}
function curPage(){return document.querySelector('.page.on').id.slice(2)}
function openModal(){ $('err').style.display='none'; $('loading').classList.remove('on'); $('closeBtn').style.display=S?'':'none'; $('modal').classList.add('on'); }
function closeModal(){ $('modal').classList.remove('on'); }

/* upload */
const drop=$('drop'), fileIn=$('file');
fileIn.onchange=()=>fileIn.files[0]&&upload(fileIn.files[0]);
['dragover','dragenter'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add('over')}));
['dragleave','drop'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove('over')}));
drop.addEventListener('drop',ev=>ev.dataTransfer.files[0]&&upload(ev.dataTransfer.files[0]));
async function upload(f){const fd=new FormData();fd.append('file',f);await send(fd)}
async function useDemo(){const fd=new FormData();fd.append('use_demo','1');await send(fd)}
async function send(fd){
  $('err').style.display='none'; $('loading').classList.add('on'); drop.style.display='none'; $('demoBtn').style.display='none';
  try{
    const r=await fetch('/api/upload',{method:'POST',body:fd}); const j=await r.json();
    if(!r.ok) throw new Error(j.error||'Lỗi không xác định');
    closeModal(); loadState(j); go('overview'); pollBacktest();
  }catch(e){ $('err').textContent=e.message; $('err').style.display='block'; $('closeBtn').style.display=S?'':'none'; $('demoBtn').style.display=S&&S.has_demo?'':'none'; }
  $('loading').classList.remove('on'); drop.style.display=''; fileIn.value='';
  if(!S){$('demoBtn').style.display=window._hasDemo?'':'none'}
}
function loadState(j){
  S=j; if(!cur||!S.skus.find(x=>x.sku===cur)) cur=S.skus[0].sku;
  document.querySelectorAll('.skusel').forEach(s=>{s.innerHTML=S.skus.map(x=>`<option value="${x.sku}">${x.sku}: ${esc(x.info.name)}</option>`).join('');s.value=cur});
  $('s-model').value=S.settings.model; $('s-ss').value=S.settings.use_ss?'1':'0'; $('s-sl').value=S.settings.service_level;
  render();
  if($('sc-count')){
    const total=S.skus.filter(x=>x.params).length;
    $('sc-count').innerHTML=Array.from({length:total},(_,i)=>`<option value="${i+1}">${i+1} sản phẩm</option>`).join('');
    renderScenarioRows();
  }
}
function selectSku(v){cur=v;document.querySelectorAll('.skusel').forEach(s=>s.value=v);render()}
const item=()=>S.skus.find(x=>x.sku===cur);

/* render */
function render(){const p=curPage(); ({overview:rOverview,forecast:rForecast,eoq:rEoq,products:rProducts,advisor:()=>{},settings:()=>{}})[p]()}
function mk(id,cfg){ try{ if(charts[id])charts[id].destroy(); const c=$(id); if(!c)return; if(typeof Chart==='undefined'){c.parentNode.innerHTML='<div class="empty">Không tải được thư viện biểu đồ (cần Internet để tải Chart.js).</div>';return} charts[id]=new Chart(c,cfg);}catch(e){console.error(e)} }
function warnsHtml(it){return it.warnings.map(w=>`<div class="warn ${w.level}"><span>${w.level==='info'?'ℹ️':'⚠️'}</span><span>${esc(w.text)}</span></div>`).join('')}
const icoSvg={
 box:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 8l-9-5-9 5v8l9 5 9-5V8z"/><path d="M3 8l9 5 9-5M12 13v8"/></svg>',
 ref:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 01-15.5 6.2M3 12a9 9 0 0115.5-6.2"/><path d="M18 2v4h-4M6 22v-4h4"/></svg>',
 cal:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round"><rect x="3" y="5" width="18" height="16" rx="2.5"/><path d="M3 10h18M8 3v4M16 3v4"/></svg>',
 coin:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round"><ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/></svg>',
 cart:'<svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/><path d="M2 3h3l2.7 12.4a2 2 0 002 1.6h8a2 2 0 002-1.5L21.5 8H6"/></svg>'};

function rOverview(){
  const it=item(), r=it.row, ok=r['Trạng thái tính toán']==='Thành công';
  if(!ok){ $('ov-body').innerHTML=`<div class="card empty">${esc(r['Trạng thái tính toán'])}</div>`; return; }
  const u=r['Đơn vị']||'đơn vị', q0=r['Lượng đặt hiện tại Q0'];
  let save='<span style="color:#64748b">Chưa có Q0 nên không tự tạo tỷ lệ tiết kiệm</span>';
  if(r['Tiết kiệm so với Q0']!=null) save=`<b>${nf(r['Tiết kiệm so với Q0'])} VNĐ/năm (${nf(r['Tỷ lệ tiết kiệm (%)'],2)}%)</b>`;
  const rec=r['Khuyến nghị đặt ngay'];
  const recCls=rec==='CẦN ĐẶT LẠI'?'red':rec==='CHƯA CẦN ĐẶT LẠI'?'grn':'gry';
  $('ov-body').innerHTML=`
  <div class="grid3">
    <div class="card kpi"><div class="ico">${icoSvg.box}</div><div><div class="kl">Lượng đặt tối ưu</div><div class="kv">${nf(r['EOQ Q* (đơn vị)'])}<small>${esc(u)}/lần</small></div></div></div>
    <div class="card kpi"><div class="ico">${icoSvg.ref}</div><div><div class="kl">Điểm đặt lại</div><div class="kv">${nf(r['Điểm đặt lại ROP'])}<small>${esc(u)}</small></div></div></div>
    <div class="card kpi"><div class="ico">${icoSvg.cal}</div><div><div class="kl">Chu kỳ đặt</div><div class="kv">${nf(r['Chu kỳ đặt hàng (ngày hoạt động)'],2)}<small>ngày</small></div></div></div>
  </div>
  <div class="grid2">
    <div class="card"><div class="ct">📈 Xu hướng nhu cầu <span class="tag" style="background:none;font-weight:500">${it.chart.model} · ${it.chart.forecast_start} → ${it.chart.forecast_end}</span></div><div class="chartbox"><canvas id="c-trend"></canvas></div></div>
    <div class="card">
      <div class="ct">🎯 Khuyến nghị đặt hàng <span class="tag">${it.sku}</span></div>
      <div class="rl"><span>Lượng đặt tối ưu (EOQ)</span><b>${nf(r['EOQ Q* (đơn vị)'])}<small>${esc(u)}/lần</small></b></div>
      <div class="rl"><span>Điểm đặt lại (ROP)</span><b>${nf(r['Điểm đặt lại ROP'])}<small>${esc(u)}</small></b></div>
      <div class="rl"><span>Chu kỳ đặt</span><b>${nf(r['Chu kỳ đặt hàng (ngày hoạt động)'],2)}<small>ngày</small></b></div>
      <div class="rl"><span>Số lần đặt/năm</span><b>${nf(r['Số lần đặt hàng/năm'],2)}<small>lần</small></b></div>
      ${q0 != null ? `
      <div class="q0"><span>Đơn hàng hiện tại (Q0)</span><b>${nf(q0)} <small style="font-size:12px;color:#64748b">${esc(u)}/lần</small></b></div>
      <div class="save"><span>🐷 Tiết kiệm khi dùng EOQ:</span><b>${nf(r['Tiết kiệm so với Q0'])} VNĐ/năm (${nf(r['Tỷ lệ tiết kiệm (%)'],2)}%)</b></div>` : ''}
      <div style="margin-top:14px"><span class="st ${recCls}">${esc(rec)}</span></div>
    </div>
  </div>
  <div class="banner">
    <div><div class="ico">${icoSvg.coin}</div><div><div class="l">TỔNG CHI PHÍ TỒN KHO</div><div class="v">${nf(r['Chi phí đặt hàng + lưu kho'])} <small>VNĐ/năm</small></div></div></div>
    <div><div class="ico">${icoSvg.cart}</div><div><div class="l">TỔNG CHI PHÍ HÀNG HÓA TỒN KHO</div>${r['Tổng chi phí năm TC']!=null?`<div class="v">${nf(r['Tổng chi phí năm TC'])} <small>VNĐ/năm</small></div>`:'<div class="v" style="font-size:22px;margin-top:6px">Chưa có giá mua C</div>'}</div></div>
  </div>
  ${it.warnings.length?`<div style="margin-top:18px">${warnsHtml(it)}</div>`:''}`;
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
    <div class="card"><div class="kl">Trung bình/ngày (dự báo)</div><div class="kv">${nf(it.row['Nhu cầu dự báo/ngày'],2)}<small>${esc(u)}</small></div><p class="note" style="margin-top:6px">Mô hình: ${c.model}</p></div>
    <div class="card"><div class="kl">Độ lệch chuẩn nhu cầu ngày σd</div><div class="kv">${nf(c.std_daily,2)}<small>${esc(u)}</small></div><p class="note" style="margin-top:6px">Dữ liệu dùng đến ${c.last_data}</p></div></div>
  <div class="card" style="margin-bottom:22px"><div class="ct">Dự báo tổng nhu cầu tháng kế tiếp - tất cả SKU</div><div class="scroll"><table><thead><tr><th>Mã hàng</th><th>Dữ liệu dùng đến</th><th>Kỳ dự báo</th><th class="n">Số ngày</th><th class="n">Tổng nhu cầu dự báo</th><th>Đơn vị</th><th>Mô hình</th><th>Căn cứ chọn</th></tr></thead><tbody>
  ${S.forecast_table.map(r=>`<tr class="click" onclick="selectSku('${r['Mã hàng']}')"><td><b>${r['Mã hàng']}</b></td><td>${r['Dữ liệu dùng đến']}</td><td>${r['Bắt đầu dự báo']} – ${r['Kết thúc dự báo']}</td><td class="n">${r['Số ngày dự báo']}</td><td class="n"><b>${nf(r['Tổng nhu cầu dự báo'],1)}</b></td><td>${esc(r['Đơn vị'])}</td><td><b>${r['Mô hình']}</b></td><td class="note">${esc(r['Căn cứ chọn mô hình']||'Chọn thủ công trong Cài đặt')}</td></tr>`).join('')}</tbody></table></div></div>
  <div class="card"><div class="ct">Kiểm định: Moving Average vs Random Forest <span class="tag" id="bt-tag">đang chạy...</span></div><div id="bt-body"><div class="empty"><span class="spin"></span><p style="margin-top:12px">Đang chạy backtest theo tháng (khoảng 1 phút). Bạn có thể xem các tab khác trong lúc chờ.</p></div></div></div>`;
  $('fc-body').innerHTML=h; renderBacktest();
}
let BT=null;
function renderBacktest(){
  if(!$('bt-body')) return;
  if(!BT||BT.status==='running'){return}
  if(BT.status==='error'){$('bt-tag').textContent='lỗi';$('bt-body').innerHTML=`<div class="warn danger">${esc(BT.message)}</div>`;return}
  if(!BT.summary.length){$('bt-tag').textContent='chưa đủ dữ liệu';$('bt-body').innerHTML='<div class="empty">Chưa đủ dữ liệu để kiểm định (cần ít nhất 1 tháng đủ dữ liệu sau một mốc có ≥ 30 ngày lịch sử).</div>';return}
  const all=BT.summary.find(x=>x['Mã SKU']==='Tất cả SKU'); $('bt-tag').textContent=`${all['Số tháng kiểm định']} lượt SKU-tháng`;
  $('bt-body').innerHTML=`<div class="eq" style="margin-bottom:0"><div class="chartbox" style="height:260px"><canvas id="c-bt"></canvas></div>
   <div class="scroll"><table><thead><tr><th>SKU</th><th class="n">Số tháng</th><th class="n">MAE MA</th><th class="n">MAE RF</th><th class="n">MAPE MA</th><th class="n">MAPE RF</th><th class="n">WAPE MA</th><th class="n">WAPE RF</th><th>Tốt hơn (MAE)</th><th>Mô hình được chọn</th></tr></thead><tbody>
   ${BT.summary.map(r=>`<tr${r['Mã SKU']==='Tất cả SKU'?' style="font-weight:700;background:#f0fdfa"':''}><td>${r['Mã SKU']}</td><td class="n">${r['Số tháng kiểm định']}</td><td class="n">${nf(r['MAE MA'],1)}</td><td class="n">${nf(r['MAE RF'],1)}</td><td class="n">${nf(r['MAPE MA (%)'],2)}%</td><td class="n">${nf(r['MAPE RF (%)'],2)}%</td><td class="n">${nf(r['WAPE MA (%)'],2)}%</td><td class="n">${nf(r['WAPE RF (%)'],2)}%</td><td>${r['Mô hình có MAE thấp hơn']}</td><td><b>${esc(r['Mô hình được chọn']||'—')}</b></td></tr>`).join('')}</tbody></table></div></div>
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
  const sumRows=[['D tháng dự báo',r['D tháng dự báo'],1,u],['Nhu cầu năm D',r['Nhu cầu năm D'],0,u+'/năm'],['Chi phí lưu kho H',r['Chi phí lưu kho H'],0,'đ/đơn vị/năm'],['EOQ Q*',r['EOQ Q* (đơn vị)'],2,u],['Tồn kho bình quân Q*/2',r['Tồn kho bình quân Q*/2'],2,u],['Chi phí đặt hàng năm',r['Chi phí đặt hàng năm'],0,'đ'],['Chi phí lưu kho năm',r['Chi phí lưu kho năm'],0,'đ'],['Chi phí đặt hàng + lưu kho',r['Chi phí đặt hàng + lưu kho'],0,'đ'],['Chi phí mua hàng CD',r['Chi phí mua hàng CD'],0,'đ'],['Tổng chi phí năm TC',r['Tổng chi phí năm TC'],0,'đ'],['Nhu cầu/ngày d',r['Nhu cầu/ngày d'],2,u],['Safety Stock SS',r['Safety Stock SS'],2,u],['Điểm đặt lại ROP',r['Điểm đặt lại ROP'],2,u],['Vị thế tồn kho IP',r['Vị thế tồn kho IP'],1,u]];
  $('eoq-body').innerHTML=`<div class="eq">
   <div class="card"><div class="ct">Đường cong chi phí theo lượng đặt Q</div><div class="chartbox"><canvas id="c-curve"></canvas></div><p class="note" style="margin-top:10px">Tại Q* chi phí đặt hàng = chi phí lưu kho, tổng chi phí thấp nhất.</p></div>
   <div class="card"><div class="ct">So sánh phương án đặt hàng</div><div class="scroll"><table><thead><tr><th>Phương án</th><th class="n">Q</th><th class="n">Số lần/năm</th><th class="n">Đặt + lưu/năm</th><th class="n">So với EOQ</th></tr></thead><tbody>
   ${it.options.map(o=>`<tr${o.name==='Đặt đúng EOQ'?' style="font-weight:700;background:#f0fdfa"':''}><td>${o.name}</td><td class="n">${nf(o.q)}</td><td class="n">${nf(o.orders,1)}</td><td class="n">${nf(o.total)}</td><td class="n">${o.extra_pct>0.005?'+':''}${nf(o.extra_pct,2)}%</td></tr>`).join('')}</tbody></table></div>
   <p class="note" style="margin-top:10px">Trạng thái: <span class="st ${r['Khuyến nghị đặt ngay']==='CẦN ĐẶT LẠI'?'red':r['Khuyến nghị đặt ngay']==='CHƯA CẦN ĐẶT LẠI'?'grn':'gry'}">${esc(r['Khuyến nghị đặt ngay'])}</span></p></div></div>
   <div class="card" style="margin-bottom:22px"><div class="ct">Chi tiết tính toán ${it.sku}</div><div class="scroll"><table><tbody>${sumRows.map(x=>`<tr><td>${x[0]}</td><td class="n"><b>${nf(x[1],x[2])}</b></td><td style="color:#64748b">${esc(x[3])}</td></tr>`).join('')}</tbody></table></div></div>
   <div class="card"><div class="ct">Tất cả SKU</div><div class="scroll"><table><thead><tr><th>SKU</th><th>Tên</th><th class="n">EOQ</th><th class="n">ROP</th><th class="n">IP</th><th class="n">Chu kỳ (ngày)</th><th>Khuyến nghị</th></tr></thead><tbody>
   ${S.skus.map(x=>{const q=x.row,okk=q['Trạng thái tính toán']==='Thành công';return `<tr class="click" onclick="selectSku('${x.sku}')"><td><b>${x.sku}</b></td><td>${esc(x.info.name)}</td><td class="n">${okk?nf(q['EOQ Q* (đơn vị)']):'—'}</td><td class="n">${okk?nf(q['Điểm đặt lại ROP'],1):'—'}</td><td class="n">${okk?nf(q['Vị thế tồn kho IP'],1):'—'}</td><td class="n">${okk?nf(q['Chu kỳ đặt hàng (ngày hoạt động)'],1):'—'}</td><td><span class="st ${q['Khuyến nghị đặt ngay']==='CẦN ĐẶT LẠI'?'red':q['Khuyến nghị đặt ngay']==='CHƯA CẦN ĐẶT LẠI'?'grn':'gry'}">${esc(q['Khuyến nghị đặt ngay']||q['Trạng thái tính toán'])}</span></td></tr>`}).join('')}</tbody></table></div></div>
   <div style="margin-top:6px">${warnsHtml(it)}</div>`;
  const cv=it.curve;
  mk('c-curve',{type:'line',data:{labels:cv.q.map(q=>nf(q)),datasets:[{label:'Chi phí đặt hàng',data:cv.order,borderColor:'#f59e0b',pointRadius:0,borderWidth:2},{label:'Chi phí lưu kho',data:cv.hold,borderColor:'#06b6d4',pointRadius:0,borderWidth:2},{label:'Tổng',data:cv.total,borderColor:'#0f766e',pointRadius:0,borderWidth:3}]},
   options:{responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{legend:{position:'top',align:'end',labels:{usePointStyle:true,boxWidth:8}}},scales:{x:{grid:{display:false},ticks:{maxTicksLimit:8},title:{display:true,text:'Lượng đặt Q ('+u+')'}},y:{beginAtZero:true,title:{display:true,text:'đồng/năm'}}}}});
}

function rProducts(){
  $('pr-body').innerHTML=`<table><thead><tr><th>SKU</th><th>Tên sản phẩm</th><th>Danh mục</th><th>Đơn vị</th><th class="n">S (đ/lần)</th><th class="n">H (đ/đv/năm)</th><th class="n">Lead time</th><th class="n">MOQ (đv bán)</th><th class="n">Dự báo/tháng</th><th class="n">EOQ</th><th class="n">ROP</th><th>Cảnh báo</th></tr></thead><tbody>
  ${S.skus.map(x=>{const q=x.row,i=x.info,okk=q['Trạng thái tính toán']==='Thành công',nw=x.warnings.filter(w=>w.level!=='info').length;
   return `<tr class="click" onclick="selectSku('${x.sku}');go('overview')"><td><b>${x.sku}</b></td><td>${esc(i.name)}</td><td>${esc(i.category)}</td><td>${esc(i.unit)}</td><td class="n">${nf(i.S)}</td><td class="n">${okk?nf(q['Chi phí lưu kho H']):'—'}</td><td class="n">${nf(i.lead_time)} ngày</td><td class="n">${i.moq!=null&&i.conv!=null?nf(i.moq*i.conv):'—'}</td><td class="n">${nf(q['D tháng dự báo'],1)}</td><td class="n">${okk?nf(q['EOQ Q* (đơn vị)']):'—'}</td><td class="n">${okk?nf(q['Điểm đặt lại ROP'],1):'—'}</td><td>${nw?`<span class="st red">${nw} cảnh báo</span>`:'<span class="st grn">Ổn</span>'}</td></tr>`}).join('')}</tbody></table>`;
}

/* advisor */
function scenarioSkuOptions(selectedSku){
  return S.skus.filter(x=>x.params).map(x=>
    `<option value="${esc(x.sku)}" ${x.sku===selectedSku?'selected':''}>${esc(x.sku)} - ${esc(x.info.name||'')}</option>`
  ).join('');
}

function renderScenarioRows(){
  if(!S) return;
  const available=S.skus.filter(x=>x.params);
  if(!available.length){
    $('sc-products').innerHTML='<p class="note">Không có sản phẩm đủ dữ liệu để tính EOQ/ROP.</p>';
    return;
  }

  const count=Math.max(1,Math.min(Number($('sc-count').value)||1,available.length));
  const previous={};
  document.querySelectorAll('.scenario-row').forEach(row=>{
    const sku=row.querySelector('.sc-sku')?.value;
    if(sku) previous[sku]={
      demand:row.querySelector('.sc-demand').value,
      lead:row.querySelector('.sc-lead').value,
      holding:row.querySelector('.sc-holding').value
    };
  });

  const chosen=[...document.querySelectorAll('.sc-sku')].map(x=>x.value);
  const defaults=available.map(x=>x.sku);
  const selected=[];
  for(const sku of chosen){
    if(sku && defaults.includes(sku) && !selected.includes(sku)) selected.push(sku);
  }
  for(const sku of defaults){
    if(selected.length>=count) break;
    if(!selected.includes(sku)) selected.push(sku);
  }
  selected.length=count;

  $('sc-products').innerHTML=selected.map((sku,i)=>{
    const values=previous[sku]||{demand:'20',lead:'3',holding:'0'};
    return `<div class="scenario-row">
      <div><label>Mã sản phẩm</label><select class="sc-sku" aria-label="Mã sản phẩm dòng ${i+1}">${scenarioSkuOptions(sku)}</select></div>
      <div><label>Nhu cầu thay đổi (%)</label><input class="sc-demand" type="number" value="${esc(values.demand)}" step="any"></div>
      <div><label>Giao hàng chậm thêm (ngày)</label><input class="sc-lead" type="number" min="0" value="${esc(values.lead)}" step="any"></div>
      <div><label>Chi phí lưu kho thay đổi (%)</label><input class="sc-holding" type="number" value="${esc(values.holding)}" step="any"></div>
    </div>`;
  }).join('');
}

async function runScenario(){
  const products=[...document.querySelectorAll('.scenario-row')].map(row=>({
    sku:row.querySelector('.sc-sku').value,
    demand_pct:Number(row.querySelector('.sc-demand').value),
    lead_add:Number(row.querySelector('.sc-lead').value),
    holding_pct:Number(row.querySelector('.sc-holding').value)
  }));
  if(products.some(x=>!x.sku || !Number.isFinite(x.demand_pct) ||
      !Number.isFinite(x.lead_add) || !Number.isFinite(x.holding_pct))){
    alert('Vui lòng nhập đầy đủ và đúng định dạng thông số cho từng sản phẩm.');
    return;
  }
  if(new Set(products.map(x=>x.sku)).size!==products.length){
    alert('Mỗi dòng cần chọn một sản phẩm khác nhau.');
    return;
  }

  const button=document.querySelector('#p-advisor button[onclick="runScenario()"]');
  button.disabled=true;
  try{
    const response=await fetch('/api/scenario',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({products})
    });
    const j=await response.json();
    if(!response.ok) throw new Error(j.error||'Không thể tính kịch bản.');
    scen={products};
    $('sc-out').innerHTML=`<table><thead><tr><th>SKU</th><th>Tên</th><th class="n">Nhu cầu đổi</th><th class="n">Giao trễ</th><th class="n">Lưu kho đổi</th><th class="n">EOQ gốc</th><th class="n">EOQ kịch bản</th><th class="n">ROP gốc</th><th class="n">ROP kịch bản</th><th class="n">Chi phí đặt + lưu</th><th class="n">Thay đổi</th></tr></thead><tbody>
    ${j.rows.map(r=>`<tr><td><b>${esc(r.sku)}</b></td><td>${esc(r.name)}</td><td class="n">${nf(r.demand_pct,1)}%</td><td class="n">${nf(r.lead_add,1)} ngày</td><td class="n">${nf(r.holding_pct,1)}%</td><td class="n">${nf(r.eoq_base)}</td><td class="n">${nf(r.eoq_new)}</td><td class="n">${nf(r.rop_base,1)}</td><td class="n">${nf(r.rop_new,1)}</td><td class="n">${nf(r.cost_new)}</td><td class="n"><span class="st ${r.cost_change_pct>0.05?'red':'grn'}">${r.cost_change_pct>0?'+':''}${nf(r.cost_change_pct,1)}%</span></td></tr>`).join('')}</tbody></table>
    <p class="note" style="margin-top:10px">Mỗi sản phẩm được tính theo bộ thông số riêng. Kết quả chỉ bao gồm ${j.rows.length} sản phẩm đã chọn.</p>`;
  }catch(e){
    $('sc-out').innerHTML=`<div class="warn danger">${esc(e.message)}</div>`;
  }finally{
    button.disabled=false;
  }
}

function md(t){return esc(t).replace(/\*\*(.+?)\*\*/g,'<b>$1</b>').replace(/^#{1,4}\s*(.+)$/gm,'<b>$1</b>').replace(/^\s*[\*\-]\s+/gm,'• ')}
async function askAdvisor(q){
  const btn=$('adv-btn'); btn.disabled=true; $('adv-out').innerHTML='<span class="spin"></span> Đang phân tích...';
  try{
    const j=await (await fetch('/api/advisor',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q||'',scenario:scen})})).json();
    if(j.error)throw new Error(j.error);
    $('adv-out').innerHTML=md(j.text); $('adv-src').textContent=j.source==='gemini'?'Gemini':j.source==='local'?'Báo cáo tự động (chưa có API key)':'Chưa kết nối';
  }catch(e){$('adv-out').textContent='Lỗi: '+e.message}
  btn.disabled=false;
}

/* settings */
async function applySettings(){
  const b=$('s-apply'); b.disabled=true; b.textContent='Đang chạy lại...';
  const body={model:$('s-model').value,use_ss:$('s-ss').value==='1',service_level:$('s-sl').value,rerun:true};
  if($('s-key').value) body.api_key=$('s-key').value;
  try{const r=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const j=await r.json();
    if(!r.ok)throw new Error(j.error); scen=null; loadState(j); pollBacktest(); go('overview');}
  catch(e){alert(e.message)}
  b.disabled=false; b.textContent='Áp dụng & chạy lại';
}

/* khởi động */
(async()=>{
  const j=await (await fetch('/api/state')).json(); window._hasDemo=j.has_demo;
  $('demoBtn').style.display=j.has_demo?'':'none';
  if(j.loaded){closeModal();loadState(j);pollBacktest()}
})();
</script>
</body>
</html>
"""


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    threading.Timer(1.0, lambda: webbrowser.open(f'http://127.0.0.1:{port}')).start()
    app.run(host='127.0.0.1', port=port, debug=False, threaded=True)