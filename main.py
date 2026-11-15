"""Chay pipeline: doc du lieu -> du bao -> tinh EOQ/ROP -> xuat ket qua."""
import importlib
import os
import sys
from pathlib import Path
import pandas as pd
 
BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
 
data_loader_mod = importlib.import_module('01_data_loader')
demand_forecasting_mod = importlib.import_module('02_demand_forecasting')
inventory_opt_mod = importlib.import_module('03_inventory_optimization')
llm_advisor_mod = importlib.import_module('04_llm_advisor')
plot_comparison_mod = importlib.import_module('05_plot_comparison')
export_excel_mod = importlib.import_module('06_export_excel')
 
 
def run_pipeline(excel_path='Du_lieu_demo.xlsx', output_dir='output', service_level_z=None):
    excel_path = Path(excel_path)
    if not excel_path.is_absolute():
        excel_path = BASE_DIR / excel_path
    output_path = Path(output_dir)
    if not output_path.is_absolute():
        output_path = BASE_DIR / output_path
    output_path.mkdir(parents=True, exist_ok=True)
 
    print('=' * 65)
    print('HE THONG AI DU BAO NHU CAU VA TINH TOAN EOQ')
    print('=' * 65)
 
    # BƯỚC 1: Đọc và kiểm tra dữ liệu doanh nghiệp từ Excel.
    print('\nĐang đọc dữ liệu đầu vào...')
    loader = data_loader_mod.DataLoader(excel_path)
    data = loader.get_all_data()
    print(f"- Lịch sử bán hàng: {len(data['sales'])} dòng")
    print(f"- Dữ liệu nhập hàng: {len(data['imports'])} dòng")
    print(f"- Dữ liệu tồn kho: {len(data['inventory'])} dòng")
    print(f"- Thông số kinh tế: {len(data['economic'])} SKU")
    print('Đọc và kiểm tra dữ liệu thành công.')
 
    # Lưu bản tóm tắt để người dùng kiểm tra dữ liệu đã nạp.
    summary = pd.DataFrame([
        {'Nhóm dữ liệu': name, 'Số dòng': len(df), 'Các cột': ', '.join(map(str, df.columns))}
        for name, df in data.items()
    ])
    summary.to_csv(output_path / 'input_data_summary.csv', index=False, encoding='utf-8-sig')
 
    # BƯỚC 2: Kiểm định (backtest) hai mô hình, chọn mô hình tốt hơn cho từng SKU, rồi dự báo tháng kế tiếp.
    # Kiểm định: đứng cuối tháng M-1, dự báo cả tháng M, rồi so với thực tế tháng M.
    forecaster = demand_forecasting_mod.DemandForecaster(data['sales'], data['economic'])
    print('\n[KIỂM ĐỊNH] Đang chạy backtest theo tháng (Moving Average vs Random Forest)...')
    backtest_df = forecaster.run_backtest()
    backtest_df.to_csv(output_path / 'backtest_monthly.csv', index=False, encoding='utf-8-sig')
    backtest_summary = forecaster.summarize_backtest(backtest_df)
    backtest_summary.to_csv(output_path / 'backtest_summary.csv', index=False, encoding='utf-8-sig')
    if backtest_df.empty or backtest_summary.empty:
        print('Chưa đủ dữ liệu để kiểm định (cần ít nhất 1 tháng đủ dữ liệu sau một mốc có >= 30 ngày lịch sử).')
    else:
        print(backtest_summary.to_string(index=False))
        skipped = int((~backtest_df['RF huấn luyện thật']).sum())
        if skipped:
            print(f'Lưu ý: {skipped} lượt bị loại khỏi bảng tóm tắt vì Random Forest chưa đủ mẫu để huấn luyện.')

    best_models = forecaster.select_best_models(backtest_df)
    print('\n[CHỌN MÔ HÌNH] Theo WAPE kiểm định (Random Forest chỉ được chọn khi tốt hơn Moving Average >= '
          f'{demand_forecasting_mod.MIN_GAIN:.0%}):')
    for sku, (name, reason) in best_models.items():
        print(f'- {sku}: {name} ({reason})')

    print('\n[BƯỚC 2] Đang dự báo tổng nhu cầu cả tháng kế tiếp bằng mô hình đã chọn...')
    forecast_results = forecaster.forecast_all(model_type=demand_forecasting_mod.MODEL_AUTO,
                                               best_models=best_models)
    forecast_table = forecaster.get_standard_forecast_table(results=forecast_results)
    forecast_table.to_csv(output_path / 'demand_forecast.csv', index=False, encoding='utf-8-sig')
    print(forecast_table.to_string(index=False))
    for info in forecast_results.values():
        if info['so_ngay_thieu_du_lieu'] > 0:
            print(f"CẢNH BÁO: SKU {info['sku']} thiếu {info['so_ngay_thieu_du_lieu']} ngày dữ liệu bán, đã điền 0.")

    # BƯỚC 3: Tính EOQ/chi phí/ROP bằng công thức, không dùng LLM.
    print('\nĐang tính EOQ, chi phí và điểm đặt lại...')
    optimizer = inventory_opt_mod.InventoryOptimizer(
        data['economic'], data['inventory'], service_level_z=service_level_z
    )
    result_df = optimizer.calculate_optimization(forecast_results)
    result_csv = output_path / 'eoq_results.csv'
    result_df.to_csv(result_csv, index=False, encoding='utf-8-sig')
    print(result_df.to_string(index=False))
    print(f'Đã lưu kết quả EOQ: {result_csv}')
 
    # BƯỚC 4: LLM chỉ giải thích kết quả đã tính, không tự tính EOQ.
    print('\nPhân tích báo cáo AI...')
    llm = llm_advisor_mod.LLMAdvisor(api_key=os.environ.get('GEMINI_API_KEY', ''))
    report = llm.generate_report(result_df)
    print(report)
    (output_path / 'llm_advisor_report.txt').write_text(report, encoding='utf-8')
 
    # BƯỚC 5: Biểu đồ so sánh mô hình, số liệu lấy từ backtest (không gõ cứng).
    print('\nXuất biểu đồ so sánh...')
    if not backtest_summary.empty:
        total = backtest_summary[backtest_summary['Mã SKU'] == 'Tất cả SKU'].iloc[0]
        plot_comparison_mod.plot_model_comparison(
            ma_mae=total['MAE MA'], ma_rmse=total['RMSE MA'],
            rf_mae=total['MAE RF'], rf_rmse=total['RMSE RF'],
            save_path=str(output_path / 'model_comparison.png'),
            n_months=int(total['Số tháng kiểm định']),
        )
    else:
        print('Bỏ qua biểu đồ vì chưa có kết quả kiểm định.')
 
    # BƯỚC 6: Gộp các CSV thành workbook Excel.
    print('\nXuất workbook Excel...')
    excel_out = export_excel_mod.export_output_to_excel(
        output_dir=str(output_path), excel_filename='Ket_qua_EOQ.xlsx'
    )
    if excel_out:
        print(f'Đã xuất: {excel_out}')
 
    print('\nHoàn tất pipeline. Kiểm tra thư mục output.')
    return result_df
 
 
if __name__ == '__main__':
    # Có thể truyền đường dẫn file: python main.py "D:\du_lieu\Du_lieu_demo.xlsx"
    input_file = sys.argv[1] if len(sys.argv) > 1 else 'Du_lieu_demo.xlsx'
    run_pipeline(excel_path=input_file)