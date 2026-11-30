"""Daily historical replay. All policies see the same calendar and opening stock."""
import calendar
import importlib
import math
from collections import defaultdict
from dataclasses import dataclass, field

import pandas as pd

forecast = importlib.import_module('02_demand_forecasting')
rop = importlib.import_module('03_inventory_management')
constraints = importlib.import_module('03_inventory_management')
opt = importlib.import_module('03_inventory_management')
SKU = 'Mã sản phẩm'
DAY = 'Ngày bán'
SHELF = 'HSD còn lại khi nhận hàng (ngày)'
NAMES = {'A': 'Hiện tại · Q₀', 'B': 'EOQ–ROP truyền thống', 'C': 'Dự báo + tối ưu thực tế'}


def number(value, default=None):
    return float(value) if pd.notna(value) and math.isfinite(float(value)) else default


def hard_limits(q, cash, price, room, minimum, pack):
    reasons = []
    if cash is not None and (price is None or price <= 0 or q * price > cash + 1e-7):
        reasons.append('Ngân sách hoặc đơn giá')
    if room is not None and q > room + 1e-7:
        reasons.append('Sức chứa')
    if q < minimum or abs(q / pack - round(q / pack)) > 1e-6:
        reasons.append('MOQ hoặc bội đặt')
    return reasons


@dataclass
class Ledger:
    stock: float
    pending: dict
    orders: int = 0
    rejected: int = 0
    served: float = 0
    demand: float = 0
    holding: float = 0
    ordering: float = 0
    spent: float = 0  # Monthly cash committed
    purchase: float = 0  # Cash committed across the full evaluation period
    unknown_price: bool = False
    blocked: int = 0
    provisional_days: int = 0
    shelf_alerts: int = 0
    series: list = field(default_factory=list)
    safety: list = field(default_factory=list)
    events: list = field(default_factory=list)
    lots: list = field(default_factory=list)

    def metrics(self):
        return dict(orders=self.orders, rejected=self.rejected, demand=self.demand,
                    served=self.served, holding=self.holding, ordering=self.ordering,
                    cost=self.ordering + self.holding, shelf_alerts=self.shelf_alerts,
                    purchase=None if self.unknown_price else self.purchase, blocked=self.blocked,
                    provisional_days=self.provisional_days)


def opening_orders(imports, start):
    # Historical pre-period orders are common to all arms; posted receipts of
    # later historical orders must never enter the simulated stock.
    pending = defaultdict(float)
    for _, row in imports[imports['Ngày đặt hàng'] < start].iterrows():
        received = row['Ngày nhận thực tế']
        if pd.notna(received) and received >= start:
            pending[received.normalize()] += number(row.get('Thực nhận'), 0)
        outstanding = number(row.get('Còn chờ (SR)'), 0)
        if outstanding > 0:
            expected = row.get('Ngày nhận dự kiến ban đầu')
            due = max(start, expected.normalize()) if pd.notna(expected) else pd.Timestamp.max.normalize()
            pending[due] += outstanding
    return dict(pending)


def parameters(sku, sales, econ, imports, first, settings, bt):
    history = sales[sales[DAY] < first]
    if history.empty or history[DAY].max().to_period('M') != (first - pd.Timedelta(days=1)).to_period('M'):
        raise ValueError(f'{sku}: cần dữ liệu tháng trước {first:%m/%Y} để dự báo ngoài mẫu.')
    engine = forecast.DemandForecaster(history, pd.DataFrame([econ]))
    model = settings['model']
    if model == forecast.MODEL_AUTO:
        previous = bt
        if not bt.empty:
            previous = bt[pd.to_datetime(bt['Kết thúc dự báo'], format='%d/%m/%Y') < first]
        model = engine.select_best_models(previous)[sku][0]
    fc = engine.forecast_next_month_sku(sku, model_type=model)
    lt = rop.compute_lead_time_stats(imports, sku, econ[opt.L_COL], econ.get('Nhà cung cấp chính'), first-pd.Timedelta(days=1))
    z = settings.get('z')
    d = fc['forecast_daily_avg']
    selection = rop.select_rop_mode(fc, lt, z, d)
    row = {'Mã SKU': sku, 'Trạng thái tính toán': 'Thành công', 'Nhu cầu/ngày d': d,
           'EOQ Q* (đơn vị)': 0}
    evaluation = rop.evaluate_rop_and_signal(row, fc, lt, 'auto', z)
    historical = fc['mean_daily']
    L = number(lt['L_bar'], econ[opt.L_COL])
    return dict(B=(historical, historical * L + (z or 0) * fc['std_daily'] * math.sqrt(L)),
                ss={'B': (z or 0) * fc['std_daily'] * math.sqrt(L), 'C': evaluation.get('safety_stock') if selection['mode'] != rop.ROP_PROVISIONAL else None},
                C=(d, evaluation['rop_R']), allow_c=selection['mode'] != rop.ROP_PROVISIONAL,
                model=fc['Mô hình'], lead=max(1, math.ceil(L)))


def simulate(data, settings, bt, start, end, selected=None, target=95):
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    if pd.isna(start) or pd.isna(end) or end < start or not 0 < target <= 100:
        raise ValueError('Kỳ mô phỏng hoặc mục tiêu đáp ứng không hợp lệ.')
    econ_rows = data['economic'].set_index(SKU, drop=False)
    codes = sorted(econ_rows.index) if selected is None else [selected]
    if any(code not in econ_rows.index for code in codes):
        raise ValueError('SKU không có trong dữ liệu.')
    dates = pd.date_range(start, end)
    inv = data['inventory'].set_index(SKU)
    calendar_a = data.get('order_schedule', {})
    details, ledgers, missing, configs = {}, {}, {}, {}
    sales_all = data['sales']
    demand_key = 'Nhu cầu mô phỏng' if 'Nhu cầu mô phỏng' in sales_all else 'Số lượng bán'
    for sku in codes:
        sales = sales_all[sales_all[SKU] == sku]
        if 'Tồn đầu ngày' not in sales or sku not in inv.index:
            raise ValueError(f'{sku}: cần tồn đầu ngày lịch sử và thông số kho để chạy mô phỏng.')
        initial = sales.loc[sales[DAY] == start, 'Tồn đầu ngày'].dropna().unique()
        daily = sales.groupby(DAY)[demand_key].apply(lambda v: pd.to_numeric(v, errors='coerce').sum(skipna=False)).reindex(dates)
        if len(initial) != 1 or number(initial[0], -1) < 0 or daily.isna().any() or (daily < 0).any():
            raise ValueError(f'{sku}: kỳ chọn cần đủ nhu cầu mỗi ngày và tồn đầu kỳ hợp lệ.')
        economic = econ_rows.loc[sku].to_dict()
        price = number(economic.get(opt.C_COL))
        H = number(economic.get(opt.H_COL))
        if H is None:
            H = (price or 0) * number(economic.get(opt.I_COL), 0)
        if H <= 0 or number(economic.get(opt.S_COL), 0) <= 0:
            raise ValueError(f'{sku}: thiếu chi phí đặt hàng hoặc lưu kho hợp lệ.')
        imports = data['imports'][data['imports'][SKU] == sku]
        pending = opening_orders(imports, start)
        absent = []

        if not calendar_a.get(sku):
            absent.append('lịch đặt và lượng đặt Q0')

        if absent:
            missing[sku] = 'Thiếu ' + ' và '.join(absent)

        configs[sku] = dict(econ=economic, daily=daily, sales=sales, imports=imports, price=price,
            H=H, capacity=number(inv.loc[sku].get('Tổng sức chứa')),
            budget=number(economic.get('Ngân sách SKU (đ)')), N=number(economic.get(opt.N_COL),250),
            pack=number(economic.get('Bội đặt (đv bán)'),1) or 1, moq=number(economic.get('MOQ (đv bán)'),0))
        if configs[sku]['pack'] <= 0:
            raise ValueError(f'{sku}: bội đặt phải lớn hơn 0.')
        ledgers[sku] = {p: Ledger(float(initial[0]), pending.copy()) for p in NAMES if p != 'A' or not absent}
        details[sku] = {'name':economic.get('Tên sản phẩm',sku), 'unit':economic.get('Đơn vị bán',''),
                        'models':{}, 'limits_missing':[name for name, val in
                        [('sức chứa',configs[sku]['capacity']),('HSD còn lại khi nhận',number(economic.get(SHELF))),
                         ('ngân sách SKU',configs[sku]['budget'])] if val is None]}
    # Sorted SKU priority is identical between arms when the shared budget binds.
    store_budget = number(data['global_params'].get('total_budget'))
    for date in dates:
        if date == start or date.day == 1:
            shared_spend = dict.fromkeys(NAMES, 0.)
            first = date.replace(day=1)
            for sku,c in configs.items():
                c['params'] = parameters(sku,c['sales'],c['econ'],c['imports'],first,settings,bt)
                details[sku]['models'][first.strftime('%m/%Y')] = c['params']['model']
                for ledger in ledgers[sku].values():
                    ledger.spent = 0
        for sku,c in configs.items():
            e, pars, price = c['econ'], c['params'], c['price']
            demand = float(c['daily'][date])
            for policy, ledger in ledgers[sku].items():
                receipts = ledger.pending.pop(date, 0.)
                ledger.stock += receipts
                shelf = number(e.get(SHELF))
                if shelf is not None and receipts:
                    safe_days = max(0, math.floor(shelf - number(e.get('Ngừng bán trước HSD (ngày)'),0)))
                    ledger.lots.append([date + pd.Timedelta(days=safe_days), receipts])
                # Known shelf windows are consumed FEFO, opening stock first
                # (its historical expiry is unknown and is assumed saleable).
                expired = sum(q for expiry,q in ledger.lots if expiry <= date)
                ledger.lots = [lot for lot in ledger.lots if lot[0] > date]
                ledger.stock = max(0, ledger.stock - expired)
                served = min(ledger.stock, demand)
                sold_from_lots = max(0, served - max(0,ledger.stock-sum(q for _,q in ledger.lots)))
                for lot in ledger.lots:
                    used = min(sold_from_lots,lot[1])
                    lot[1] -= used
                    sold_from_lots -= used
                ledger.lots = [lot for lot in ledger.lots if lot[1] > 0]
                ledger.stock -= served
                ledger.served += served
                ledger.demand += demand
                ledger.holding += ledger.stock * c['H'] / (366 if calendar.isleap(date.year) else 365)
                ledger.series.append(ledger.stock)
                ledger.safety.append(number(pars['ss'].get(policy)))
                sr = sum(ledger.pending.values())
                ip = ledger.stock + sr
                daily_rate, threshold = pars['C' if policy=='C' else 'B']
                if policy == 'A':
                    if date not in calendar_a[sku]:
                        continue
                elif policy == 'C' and not pars['allow_c']:
                    ledger.provisional_days += 1
                    continue
                elif ip > threshold or daily_rate <= 0:
                    continue
                budgets = [v for v in (None if c['budget'] is None else c['budget'] - ledger.spent,
                                      None if store_budget is None else store_budget - shared_spend[policy]) if v is not None]
                cash = max(0,min(budgets)) if budgets else None
                room = None if c['capacity'] is None else max(0,c['capacity']-ip)
                D = daily_rate * c['N']
                eoq = math.sqrt(2 * D * e[opt.S_COL] / c['H'])
                if policy == 'C':
                    row = {'Mã SKU':sku,'Đơn vị':details[sku]['unit'],'Trạng thái tính toán':'Thành công',
                           'EOQ Q* (đơn vị)':eoq,'Nhu cầu năm D':D,'Chi phí lưu kho H':c['H'],
                           'Nhu cầu/ngày d':daily_rate,'Điểm đặt lại ROP':threshold,'Vị thế tồn kho IP':ip}
                    feasible = constraints.evaluate_sku_feasibility(row, {**e,'Ngân sách SKU (đ)':cash},
                         {'Tồn kho thực tế':ledger.stock,'Hàng đang về':sr,'Tổng sức chứa':c['capacity']})
                    q = feasible['recommended_Q']
                    if q is None:
                        # No feasible proposal was issued; record the blocked opportunity.
                        ledger.blocked += 1
                        ledger.events.append([str(date.date()),'Chờ phương án',0,' '.join(feasible['conflicts'])])
                        continue
                else:
                    q = calendar_a[sku][date] if policy == 'A' else max(1, math.floor(eoq + .5))
                reasons = hard_limits(q,cash,price,room,c['moq'],c['pack'])
                if reasons:
                    ledger.rejected += 1
                    ledger.events.append([str(date.date()),'Từ chối',q,', '.join(reasons)])
                    continue
                if shelf is not None and q + ip > daily_rate * max(0,shelf-number(e.get('Ngừng bán trước HSD (ngày)'),0)):
                    ledger.shelf_alerts += 1
                arrival = date + pd.Timedelta(days=pars['lead'])
                ledger.pending[arrival] = ledger.pending.get(arrival,0) + q
                ledger.orders += 1
                ledger.ordering += e[opt.S_COL]
                ledger.unknown_price |= price is None
                ledger.purchase += q * (price or 0)
                ledger.spent += q * (price or 0)
                shared_spend[policy] += q * (price or 0)
                ledger.events.append([str(date.date()),'Phát đơn',q,f'Nhận {arrival:%d/%m/%Y}'])
    summary = {}
    for sku,arms in ledgers.items():
        details[sku]['policies'] = {p:{**v.metrics(),'safety':v.safety,'series':v.series,'events':v.events} for p,v in arms.items()}
    for p in NAMES:
        if p == 'A' and missing:
            continue
        metrics = [v[p].metrics() for v in ledgers.values()]
        res = {k: sum(row[k] for row in metrics) if all(row[k] is not None for row in metrics) else None
               for k in metrics[0]}
        res['fill'] = 100*res['served']/res['demand'] if res['demand'] else None
        res['saving'] = summary['A']['cost'] - res['cost'] if 'A' in summary else None
        summary[p] = res
    eligible = [p for p,r in summary.items() if r['fill'] is not None and r['fill'] >= target and not r['rejected'] and not r['blocked'] and not r['provisional_days']]
    winner = min(eligible,key=lambda p:summary[p]['cost']) if eligible else None
    return dict(start=str(start.date()),end=str(end.date()),target=target,summary=summary,missing=missing,
                details=details,winner=winner,source=demand_key,dates=[d.strftime('%d/%m/%Y') for d in dates])
