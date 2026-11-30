import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
 
SKU_COL = 'Mã sản phẩm'
DATE_COL = 'Ngày bán'
QTY_COL = 'Số lượng bán'
 
MODEL_MA = 'Moving Average'
MODEL_RF = 'Random Forest'
MODEL_AUTO = 'Tự động (chọn theo kiểm định)'
# RF chỉ được chọn thay cho Moving Average khi WAPE thấp hơn ít nhất MIN_GAIN (5%) so với MA.
MIN_GAIN = 0.05
DATE_FMT = '%d/%m/%Y'
 
FEATURE_COLS = ['DayOfWeek', 'Month', 'DayOfMonth', 'Lag_1', 'Lag_7', 'Lag_14',
                'Rolling_Mean_7', 'Rolling_Mean_30']
 
 
def _error_stats(pred, actual):
    """Sai lệch = dự báo - thực tế (dương = dự báo cao, âm = dự báo thấp)."""
    diff = pred - actual
    pct = abs(diff) / actual * 100 if actual > 0 else np.nan  # thực tế = 0 -> không tính %
    if round(diff, 1) == 0:
        label = 'Chính xác'
    else:
        label = 'Dự báo cao' if diff > 0 else 'Dự báo thấp'
    return round(diff, 1), (round(pct, 2) if pd.notna(pct) else np.nan), label
 
 
def choose_model(wape_ma, wape_rf, min_gain=MIN_GAIN):
    """Chọn mô hình theo WAPE. Moving Average là mô hình cơ sở; Random Forest chỉ được chọn
    khi tốt hơn rõ ràng (WAPE thấp hơn ít nhất min_gain, tính theo tỷ lệ)."""
    if pd.isna(wape_ma) or pd.isna(wape_rf):
        return MODEL_MA, 'Chưa đủ dữ liệu kiểm định, dùng mô hình cơ sở Moving Average'
    if wape_rf <= wape_ma * (1 - min_gain):
        return MODEL_RF, f'WAPE RF {wape_rf:.2f}% thấp hơn MA {wape_ma:.2f}% (cải thiện >= {min_gain:.0%})'
    return MODEL_MA, f'WAPE RF {wape_rf:.2f}% chưa tốt hơn MA {wape_ma:.2f}% đủ rõ (cần cải thiện >= {min_gain:.0%})'


class DemandForecaster:
    MA_WINDOW = 30        # Moving Average = trung bình 30 ngày gần nhất
    MIN_RF_SAMPLES = 7    # ít hơn số mẫu này thì Random Forest không huấn luyện, dùng trung bình
 
    def __init__(self, sales_df, econ_df=None):
        self.sales_df = sales_df.copy()
        self.sales_df[DATE_COL] = pd.to_datetime(self.sales_df[DATE_COL])
        self.econ_df = econ_df.copy() if econ_df is not None else None
 
        # Đơn vị bán của từng SKU lấy từ sheet thông số kinh tế.
        self.unit_map = {}
        if self.econ_df is not None and SKU_COL in self.econ_df.columns \
                and 'Đơn vị bán' in self.econ_df.columns:
            for _, row in self.econ_df.iterrows():
                self.unit_map[row[SKU_COL]] = row['Đơn vị bán']
 
    #tiện ích
    @staticmethod
    def target_month_bounds(last_date):
        """Ngày đầu và ngày cuối của THÁNG KẾ TIẾP so với ngày chốt dữ liệu."""
        start = (last_date.replace(day=1) + pd.DateOffset(months=1)).normalize()
        end = start + pd.offsets.MonthEnd(0)
        return start, end
 
    @staticmethod
    def _daily_series(df_sku):
        """Chuỗi nhu cầu theo ngày, đủ mọi ngày liên tục. Ngày không có dòng bán = 0.
 
        Trả về (series, số ngày bị thiếu dòng dữ liệu) để người dùng biết có điền 0 hay không.
        """
        s = df_sku.groupby(df_sku[DATE_COL].dt.normalize())[QTY_COL].sum().sort_index().astype(float)
        full = pd.date_range(s.index.min(), s.index.max(), freq='D')
        return s.reindex(full, fill_value=0.0), len(full) - len(s)
 
    @staticmethod
    def _create_features(series):
        df = series.rename(QTY_COL).rename_axis(DATE_COL).reset_index()
        df['DayOfWeek'] = df[DATE_COL].dt.day_of_week
        df['Month'] = df[DATE_COL].dt.month
        df['DayOfMonth'] = df[DATE_COL].dt.day
        df['Lag_1'] = df[QTY_COL].shift(1)
        df['Lag_7'] = df[QTY_COL].shift(7)
        df['Lag_14'] = df[QTY_COL].shift(14)
        df['Rolling_Mean_7'] = df[QTY_COL].shift(1).rolling(7).mean()
        df['Rolling_Mean_30'] = df[QTY_COL].shift(1).rolling(30).mean()
        return df
 
    def _predict_rf(self, series, horizon):
        """Dự báo từng ngày trong `horizon` bằng Random Forest (đệ quy, chỉ dùng dữ liệu đến ngày chốt)."""
        df_feat = self._create_features(series).dropna().reset_index(drop=True)
        n_samples = len(df_feat)
        if n_samples < self.MIN_RF_SAMPLES:
            return [float(series.mean())] * len(horizon), n_samples, True
 
        model = RandomForestRegressor(n_estimators=100, random_state=42, n_jobs=1)
        model.fit(df_feat[FEATURE_COLS], df_feat[QTY_COL])
 
        history = list(series.values)
        preds = []
        for day in horizon:
            feat = pd.DataFrame([{
                'DayOfWeek': day.day_of_week,
                'Month': day.month,
                'DayOfMonth': day.day,
                'Lag_1': history[-1],
                'Lag_7': history[-7] if len(history) >= 7 else history[-1],
                'Lag_14': history[-14] if len(history) >= 14 else history[-1],
                'Rolling_Mean_7': np.mean(history[-7:]),
                'Rolling_Mean_30': np.mean(history[-30:]),
            }])
            pred = max(0.0, float(model.predict(feat)[0]))
            preds.append(pred)
            history.append(pred)
        return preds, n_samples, False
 
    #dự báo
    def forecast_next_month_sku(self, sku_code, model_type=MODEL_RF, **kwargs):
        """Dự báo TỔNG nhu cầu đủ số ngày của tháng kế tiếp (sau ngày chốt dữ liệu).
 
        Nếu ngày chốt không phải cuối tháng, các ngày còn lại của tháng hiện tại vẫn được dự báo
        (để đệ quy đúng ngày) nhưng KHÔNG cộng vào tổng; tổng chỉ gồm các ngày trong tháng kế tiếp.
        """
        df_sku = self.sales_df[self.sales_df[SKU_COL] == sku_code]
        if df_sku.empty:
            raise ValueError(f"Không có dữ liệu bán hàng cho SKU {sku_code}")
 
        series, n_missing = self._daily_series(df_sku)
        last_date = series.index.max()
        start_date, end_date = self.target_month_bounds(last_date)
        days_in_target = (end_date - start_date).days + 1
 
        horizon = pd.date_range(last_date + pd.Timedelta(days=1), end_date, freq='D')
        mean_daily = float(series.mean())
        std_daily = float(series.std()) if len(series) > 1 else 0.0
 
        rf_samples, rf_fallback = None, False
        if model_type == MODEL_MA:
            avg_daily = float(series.tail(self.MA_WINDOW).mean())

            # Sử dụng tối đa 12 tuần dữ liệu gần nhất
            recent = series.tail(84)

            # Nhu cầu trung bình theo thứ trong tuần
            weekday_avg = recent.groupby(
                recent.index.day_of_week
            ).mean()

            overall_avg = weekday_avg.mean()

            if overall_avg > 0 and len(recent) >= 28:
                seasonal_index = weekday_avg / overall_avg
            else:
                seasonal_index = pd.Series(1.0, index=range(7))

            preds = []

            for day in horizon:
                factor = seasonal_index.get(day.day_of_week, 1.0)
                pred = max(0.0, avg_daily * factor)
                preds.append(pred)
        elif model_type == MODEL_RF:
            preds, rf_samples, rf_fallback = self._predict_rf(series, horizon)
        else:
            raise ValueError(f"Mô hình không hợp lệ: {model_type}")
 
        daily_forecast = pd.Series(preds, index=horizon)
        daily_forecast = daily_forecast[daily_forecast.index >= start_date]  # chỉ giữ tháng kế tiếp
        if len(daily_forecast) != days_in_target:
            raise RuntimeError(f"SKU {sku_code}: số ngày dự báo ({len(daily_forecast)}) "
                               f"khác số ngày của tháng ({days_in_target}).")
        total_month_demand = float(daily_forecast.sum())
 
        return {
            'sku': sku_code,
            'Mã hàng': sku_code,
            'Dữ liệu dùng đến': last_date.strftime(DATE_FMT),
            'Bắt đầu dự báo': start_date.strftime(DATE_FMT),
            'Kết thúc dự báo': end_date.strftime(DATE_FMT),
            'Đơn vị': self.unit_map.get(sku_code, 'đơn vị'),
            'Tổng nhu cầu dự báo': round(total_month_demand, 1),
            'Mô hình': model_type,
            'Số ngày dự báo': days_in_target,
            # Giá trị chưa làm tròn để bước 3 tính EOQ:
            'D_thang': total_month_demand,
            'forecast_daily_avg': total_month_demand / days_in_target,
            'mean_daily': mean_daily,
            'std_daily': std_daily,
            'n_observed_days': len(series) - n_missing,
            # Dùng để vẽ biểu đồ:
            'daily_forecast': daily_forecast,
            'last_data_date': last_date,
            'forecast_start': start_date,
            'forecast_end': end_date,
            # Cảnh báo chất lượng:
            'RF_so_mau_huan_luyen': rf_samples,
            'RF_khong_huan_luyen': rf_fallback,
            'so_ngay_thieu_du_lieu': n_missing,
        }
 
    def select_best_models(self, bt_df, min_gain=MIN_GAIN):
        """Từ kết quả backtest, chọn mô hình cho TỪNG SKU theo WAPE (chỉ tính các lượt RF huấn luyện thật).

        Trả về {sku: (tên mô hình, căn cứ)}. SKU không có lượt kiểm định nào dùng Moving Average."""
        best = {}
        d = bt_df[bt_df['RF huấn luyện thật']] if not bt_df.empty else bt_df
        for sku in self.sales_df[SKU_COL].unique():
            g = d[d['Mã SKU'] == sku] if not d.empty else d
            if g is None or g.empty or g['Tổng thực tế'].sum() <= 0:
                best[sku] = choose_model(np.nan, np.nan, min_gain)
                continue
            total = g['Tổng thực tế'].sum()
            wape_ma = g['Sai lệch MA'].abs().sum() / total * 100
            wape_rf = g['Sai lệch RF'].abs().sum() / total * 100
            best[sku] = choose_model(wape_ma, wape_rf, min_gain)
        return best

    def forecast_all(self, model_type=MODEL_RF, forecast_days=None, best_models=None, **kwargs):
        """model_type=MODEL_AUTO: mỗi SKU dùng mô hình được chọn theo backtest (best_models);
        nếu chưa có best_models thì tự chạy backtest để chọn."""
        skus = self.sales_df[SKU_COL].unique()
        if model_type != MODEL_AUTO:
            return {sku: self.forecast_next_month_sku(sku, model_type=model_type) for sku in skus}
        if best_models is None:
            best_models = self.select_best_models(self.run_backtest())
        results = {}
        for sku in skus:
            name, reason = best_models.get(sku, (MODEL_MA, 'Chưa có kết quả kiểm định'))
            res = self.forecast_next_month_sku(sku, model_type=name)
            res['Căn cứ chọn mô hình'] = reason
            results[sku] = res
        return results

    def get_standard_forecast_table(self, model_type=MODEL_RF, results=None):
        """Bảng chuẩn: mỗi SKU một dòng, tổng nhu cầu cả tháng kế tiếp."""
        res_dict = results if results is not None else self.forecast_all(model_type=model_type)
        cols = ['Mã hàng', 'Dữ liệu dùng đến', 'Bắt đầu dự báo', 'Kết thúc dự báo',
                'Số ngày dự báo', 'Đơn vị', 'Tổng nhu cầu dự báo', 'Mô hình']
        if any('Căn cứ chọn mô hình' in info for info in res_dict.values()):
            cols.append('Căn cứ chọn mô hình')
        return pd.DataFrame([{c: info.get(c, '') for c in cols} for info in res_dict.values()])

    #kiểm định
    def run_backtest(self, min_train_days=None):
        """Kiểm định đúng tình huống thực tế.
 
        Với mỗi tháng M (từ tháng thứ hai trở đi) mà dữ liệu thực tế đã đủ cả tháng:
          1. Đứng ở ngày cuối tháng M-1, CHỈ giữ dữ liệu đến hết ngày đó.
          2. Dự báo tổng nhu cầu cả tháng M bằng Moving Average và Random Forest,
             cùng một tập dữ liệu huấn luyện, cùng ngày chốt, cùng độ dài kỳ dự báo.
          3. Sau đó mới so với tổng thực tế của tháng M.
        Sai lệch = dự báo - thực tế (dương = dự báo cao).
        """
        min_train_days = self.MA_WINDOW if min_train_days is None else min_train_days
        records = []
 
        for sku in self.sales_df[SKU_COL].unique():
            sku_df = self.sales_df[self.sales_df[SKU_COL] == sku]
            series, _ = self._daily_series(sku_df)
            first_day, last_day = series.index.min(), series.index.max()
            month_starts = pd.date_range(first_day.replace(day=1), last_day, freq='MS')
 
            for start_target in month_starts[1:]:
                end_target = start_target + pd.offsets.MonthEnd(0)
                if end_target > last_day:
                    continue  # tháng cuối chưa đủ dữ liệu thực tế -> không so sánh được
                cutoff = start_target - pd.Timedelta(days=1)
                train_df = sku_df[sku_df[DATE_COL] <= cutoff]
                n_train_days = (cutoff - first_day).days + 1
                if n_train_days < min_train_days:
                    continue
 
                actual = float(series.loc[start_target:end_target].sum())
                fc = DemandForecaster(train_df, self.econ_df)
                res_ma = fc.forecast_next_month_sku(sku, model_type=MODEL_MA)
                res_rf = fc.forecast_next_month_sku(sku, model_type=MODEL_RF)
                pred_ma, pred_rf = res_ma['D_thang'], res_rf['D_thang']
                diff_ma, pct_ma, eval_ma = _error_stats(pred_ma, actual)
                diff_rf, pct_rf, eval_rf = _error_stats(pred_rf, actual)
 
                records.append({
                    'Mã SKU': sku,
                    'Tháng dự báo': f"{start_target.month:02d}/{start_target.year}",
                    'Dữ liệu dùng đến': cutoff.strftime(DATE_FMT),
                    'Bắt đầu dự báo': start_target.strftime(DATE_FMT),
                    'Kết thúc dự báo': end_target.strftime(DATE_FMT),
                    'Số ngày dự báo': res_ma['Số ngày dự báo'],
                    'Đơn vị': self.unit_map.get(sku, 'đơn vị'),
                    'Tổng thực tế': round(actual, 1),
                    'Dự báo Moving Average': round(pred_ma, 1),
                    'Sai lệch MA': diff_ma,
                    'Tỷ lệ sai lệch MA (%)': pct_ma,
                    'Đánh giá MA': eval_ma,
                    'Dự báo Random Forest': round(pred_rf, 1),
                    'Sai lệch RF': diff_rf,
                    'Tỷ lệ sai lệch RF (%)': pct_rf,
                    'Đánh giá RF': eval_rf,
                    'Số ngày dữ liệu huấn luyện': n_train_days,
                    'Số mẫu huấn luyện RF': res_rf['RF_so_mau_huan_luyen'],
                    'RF huấn luyện thật': not res_rf['RF_khong_huan_luyen'],
                })
        return pd.DataFrame(records)
 
    @staticmethod
    def summarize_backtest(bt_df, only_rf_trained=True):
        """Tóm tắt MAE / RMSE / MAPE / WAPE cho hai mô hình, trên CÙNG tập tháng kiểm định.
 
        only_rf_trained=True: bỏ các mốc mà Random Forest không đủ dữ liệu để huấn luyện
        (khi đó RF chỉ là trung bình, so với Moving Average không còn công bằng).
        """
        if bt_df.empty:
            return pd.DataFrame()
        d = bt_df[bt_df['RF huấn luyện thật']] if only_rf_trained else bt_df
        if d.empty:
            return pd.DataFrame()

        def stats(g, per_sku=True):
            out = {'Số tháng kiểm định': len(g)}
            total_actual = g['Tổng thực tế'].sum()
            for tag, col in (('MA', 'Sai lệch MA'), ('RF', 'Sai lệch RF')):
                e = g[col]
                pct = g[f'Tỷ lệ sai lệch {tag} (%)']
                out[f'MAE {tag}'] = round(e.abs().mean(), 1)
                out[f'RMSE {tag}'] = round(float(np.sqrt((e ** 2).mean())), 1)
                out[f'MAPE {tag} (%)'] = round(pct.mean(), 2) if pct.notna().any() else np.nan
                # WAPE = tổng |sai lệch| / tổng thực tế
                out[f'WAPE {tag} (%)'] = (round(e.abs().sum() / total_actual * 100, 2)
                                          if total_actual > 0 else np.nan)
            out['Mô hình có MAE thấp hơn'] = (
                'Random Forest' if out['MAE RF'] < out['MAE MA']
                else 'Moving Average' if out['MAE MA'] < out['MAE RF'] else 'Bằng nhau')
            # Mô hình được chọn để dự báo (theo WAPE, RF cần tốt hơn MA ít nhất MIN_GAIN)
            out['Mô hình được chọn'] = (choose_model(out['WAPE MA (%)'], out['WAPE RF (%)'])[0]
                                        if per_sku else '—')
            return out

        rows = [{'Mã SKU': sku, **stats(g)} for sku, g in d.groupby('Mã SKU')]
        rows.append({'Mã SKU': 'Tất cả SKU', **stats(d, per_sku=False)})
        return pd.DataFrame(rows)