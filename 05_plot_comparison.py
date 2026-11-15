import matplotlib
 
# Chạy ở chế độ ẩn (Agg backend), không mở cửa sổ popup gây treo
matplotlib.use('Agg')
 
import matplotlib.pyplot as plt
import numpy as np
 
 
def plot_model_comparison(ma_mae, ma_rmse, rf_mae, rf_rmse, save_path, n_months=None):
    """Vẽ MAE/RMSE của hai mô hình. Các số PHẢI lấy từ kết quả backtest, không gõ tay."""
    models = ['Moving Average', 'Random Forest']
    mae_values = [ma_mae, rf_mae]
    rmse_values = [ma_rmse, rf_rmse]
 
    x = np.arange(len(models))
    width = 0.35
 
    fig, ax = plt.subplots(figsize=(9, 5))
    rects1 = ax.bar(x - width / 2, mae_values, width, label='MAE (đơn vị/tháng)', color='#1f77b4')
    rects2 = ax.bar(x + width / 2, rmse_values, width, label='RMSE (đơn vị/tháng)', color='#ff7f0e')
    ax.bar_label(rects1, fmt='%.1f', padding=2)
    ax.bar_label(rects2, fmt='%.1f', padding=2)
 
    suffix = f' ({n_months} lượt kiểm định SKU-tháng)' if n_months else ''
    ax.set_ylabel('Sai số tổng nhu cầu cả tháng', fontsize=11)
    ax.set_title('Moving Average vs Random Forest - kiểm định theo tháng' + suffix, fontsize=12, pad=12)
    ax.set_xticks(x)
    ax.set_xticklabels(models, fontsize=11)
    ax.legend(fontsize=11)
    ax.set_ylim(0, max(mae_values + rmse_values) * 1.15)
 
    plt.tight_layout()
    plt.savefig(save_path, dpi=300)
    print(f'Đã xuất biểu đồ: {save_path}')
    plt.close('all')