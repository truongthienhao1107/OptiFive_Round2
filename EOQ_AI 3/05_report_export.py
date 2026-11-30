"""Báo cáo quản trị 2 sheet từ kết quả 04_policy_simulation.simulate()."""
from io import BytesIO
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import math
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.formatting.rule import CellIsRule
from openpyxl.comments import Comment
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties
from copy import copy

INT = '#,##0'
MONEY = '#,##0 "đ"'
PCT = '0.00%'
BLUE = '1F4E78'
THIN = Side(style='thin', color='B7C9D9')
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
LABELS = {'A':'A - Thực tế hiện tại', 'B':'B - EOQ truyền thống', 'C':'C - Đề xuất tối ưu EOQ AI'}


def number(v):
    v = float(v)
    if not math.isfinite(v):
        raise ValueError('Báo cáo chứa số liệu không hợp lệ.')
    return v


def rounded(v):
    return int(Decimal(str(number(v))).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def vn(v, decimals=0):
    return f'{v:,.{decimals}f}'.replace(',', '@').replace('.', ',').replace('@', '.')


def safe_text(cell, value):
    cell.value = str(value)
    cell.data_type = 's'  # Không diễn giải tên sản phẩm thành công thức Excel.


def fill_rate(m):
    demand, served = number(m['demand']), number(m['served'])
    if demand < 0 or served < 0 or served > demand + 1e-7:
        raise ValueError('Nhu cầu/ lượng đáp ứng không hợp lệ.')
    return served / demand if demand else None


def shortage(m):
    fill_rate(m)
    return rounded(max(0, number(m['demand']) - number(m['served'])))


def delta_text(cost, base):
    delta = cost - base
    sign = '+' if delta > 0 else '-' if delta < 0 else ''
    amount = f'{sign}{vn(abs(delta))} đ'
    if base == 0:
        return amount + (' (0,0%)' if delta == 0 else ' (không xác định %)')
    return f'{amount} ({sign}{vn(abs(delta/base*100),1)}%)'


def header(ws, row, first, last):
    for cells in ws.iter_rows(min_row=row,max_row=row,min_col=first,max_col=last):
        for c in cells:
            c.fill = PatternFill('solid', fgColor=BLUE)
            c.font = Font(name='Calibri', color='FFFFFF', bold=True, size=11)
            c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
            c.border = BORDER


def title(ws, last, text):
    ws.merge_cells(start_row=1,start_column=1,end_row=1,end_column=last)
    ws['A1'] = text
    ws['A1'].font = Font(name='Calibri', size=14,bold=True,color=BLUE)
    ws['A1'].alignment = Alignment(vertical='center',wrap_text=True)
    ws.row_dimensions[1].height = 32
    ws.sheet_view.showGridLines = False


def body(ws, first, last, cols):
    for row in ws.iter_rows(min_row=first,max_row=last,max_col=cols):
        for c in row:
            c.border = BORDER
            c.font = Font(name='Calibri',size=11,color='172F43')
            c.alignment = Alignment(vertical='center',horizontal='right' if c.data_type in ('n','f') else 'left',wrap_text=True)
        ws.row_dimensions[row[0].row].height = 30


def autofit(ws, first, last, cols, formula_values=None):
    formula_values = formula_values or {}
    for col in range(1,cols+1):
        sizes = []
        for r in range(first,last+1):
            c = ws.cell(r,col)
            v = formula_values.get(c.coordinate,c.value)
            if v is None: continue
            if isinstance(v,(int,float)):
                s = (f'{v:.2%}' if c.number_format == PCT else vn(v) + (' đ' if c.number_format == MONEY else ''))
            else: s = str(v)
            sizes.append(max(map(len,s.splitlines() or [''])))
        ws.column_dimensions[get_column_letter(col)].width = min(255,max(12,max(sizes,default=0)+5))


def build_comparison_report(sim):
    """Trả BytesIO. Không chạy lại mô phỏng; không tạo dữ liệu thay thế."""
    if not sim or not sim.get('details'):
        raise ValueError('Vui lòng chạy Mô phỏng & so sánh trước khi xuất báo cáo.')
    if sim.get('missing') or any(p not in sim.get('summary',{}) for p in LABELS):
        raise ValueError('Chưa đủ dữ liệu đối chiếu A/B/C. Hãy bổ sung Lịch đặt Q0 và chạy lại mô phỏng.')
    details, summary = sim['details'], sim['summary']
    if any(any(p not in d.get('policies',{}) for p in LABELS) for d in details.values()):
        raise ValueError('Thiếu kết quả một chính sách theo SKU; chưa thể xuất báo cáo đầy đủ.')
    wb = Workbook()
    wb.calculation = CalcProperties(calcMode='auto', fullCalcOnLoad=True)
    a = wb.active
    a.title = 'Tóm tắt & Đối chiếu'
    b = wb.create_sheet('Chi tiết theo sản phẩm')
    title(a,6,'BÁO CÁO ĐÁNH GIÁ & ĐỐI CHIẾU HIỆU QUẢ ĐẶT HÀNG')
    start = date.fromisoformat(sim['start']).strftime('%d/%m/%Y')
    end = date.fromisoformat(sim['end']).strftime('%d/%m/%Y')
    for r, text in [(2,f'Thời gian đối chiếu: {start} - {end}'),(3,f'Mục tiêu tỷ lệ đáp ứng: {vn(number(sim["target"]),2)}%'),(4,f'Tổng số mặt hàng (SKU) phân tích: {len(details)}')]:
        a.merge_cells(start_row=r,start_column=1,end_row=r,end_column=6)
        a.cell(r,1,text).alignment = Alignment(vertical='center',wrap_text=True)
        a.row_dimensions[r].height = 21
    headers = ['Phương án','Tổng chi phí vận hành (đ)','Chênh lệch chi phí so với Hiện tại','Tỷ lệ đáp ứng nhu cầu (%)','Tổng lượng hàng thiếu hụt (Sản phẩm)','Số đơn hàng đã đặt (Đơn)']
    for i,h in enumerate(headers,1): a.cell(6,i,h)
    base = rounded(summary['A']['cost'])
    for r,p in enumerate(LABELS,7):
        m = summary[p]
        cost = rounded(m['cost'])
        vals = [LABELS[p],cost,'0 đ (0,0%)' if p=='A' else delta_text(cost,base),fill_rate(m),shortage(m),rounded(m['orders'])]
        for i,v in enumerate(vals,1): a.cell(r,i,v)
        for i,fmt in {2:MONEY,4:PCT,5:INT,6:INT}.items(): a.cell(r,i).number_format = fmt
    header(a,6,1,6); body(a,7,9,6); a.row_dimensions[6].height = 38
    a['B6'].comment = Comment('Chi phí đặt hàng + lưu kho trong kỳ; không gồm tiền mua hàng.','EOQ AI')
    a['C6'].comment = Comment('Chi phí phương án trừ A; tính trên số tiền đã làm tròn. Nếu A bằng 0, tỷ lệ chênh lệch không xác định khi chi phí khác 0.','EOQ AI')
    x,y = fill_rate(summary['A']),fill_rate(summary['C'])
    saved = shortage(summary['A']) - shortage(summary['C'])
    if x is None or y is None:
        rate = 'chưa xác định được thay đổi tỷ lệ đáp ứng do không phát sinh nhu cầu'
    elif abs(y-x)<1e-12:
        rate = f'giữ nguyên tỷ lệ đáp ứng ở {vn(x*100,2)}%'
    else:
        rate = f'{"tăng" if y>x else "giảm"} tỷ lệ đáp ứng từ {vn(x*100,2)}% {"lên" if y>x else "xuống"} {vn(y*100,2)}%'
    qty = (f'giảm {vn(saved)} sản phẩm bị thiếu hụt (góp phần tránh mất doanh thu)' if saved>0 else f'tăng {vn(-saved)} sản phẩm bị thiếu hụt' if saved<0 else 'không thay đổi lượng hàng thiếu hụt')
    a.merge_cells('A11:F11')
    a['A11'] = f'Kết luận hệ thống: Phương án C (Đề xuất AI) {rate} và {qty} so với cách đặt hàng hiện tại.'
    for row in a['A11:F11']:
        for c in row:
            c.fill = PatternFill('solid',fgColor='DDEBF7'); c.border = BORDER
    a['A11'].font = Font(name='Calibri',bold=True,color=BLUE,size=11)
    a['A11'].alignment = Alignment(wrap_text=True,vertical='center')
    a['A11'].comment = Comment('Nhận định từ mô phỏng, không phải doanh thu đã ghi nhận. Nguồn nhu cầu: '+str(sim.get('source','Không rõ')),'EOQ AI')
    a.row_dimensions[11].height = 46
    autofit(a,6,9,6)
    title(b,14,'CHI TIẾT HIỆU QUẢ ĐỐI CHIẾU THEO TỪNG MÃ HÀNG (SKU)')
    for first,last,text in [(1,3,'THÔNG TIN SẢN PHẨM'),(4,7,'PHƯƠNG ÁN A (HIỆN TẠI)'),(8,11,'PHƯƠNG ÁN C (ĐỀ XUẤT AI)'),(12,14,'HIỆU QUẢ CẢI THIỆN (C SO VỚI A)')]:
        b.merge_cells(start_row=3,start_column=first,end_row=3,end_column=last)
        b.cell(3,first,text)
    hs = ['Mã SKU','Tên sản phẩm','Mô hình AI áp dụng','Số đơn đã đặt (A)','Tổng chi phí (A) (đ)','Lượng hàng thiếu (A)','Tỷ lệ đáp ứng (A) (%)','Số đơn đề xuất (C)','Tổng chi phí (C) (đ)','Lượng hàng thiếu (C)','Tỷ lệ đáp ứng (C) (%)','Chênh lệch chi phí (C - A) (đ)','Lượng hàng cứu được (Sản phẩm)','Cảnh báo cận date / HSD (Lô)']
    for i,h in enumerate(hs,1): b.cell(4,i,h)
    header(b,3,1,14); header(b,4,1,14)
    b.row_dimensions[3].height=27; b.row_dimensions[4].height=40
    b['C4'].comment=Comment('Mô hình dự báo của chính sách C trong kỳ; nhiều mô hình nếu thay đổi theo tháng. Moving Average là mô hình thống kê, không phải ML.','EOQ AI')
    b['H4'].comment=Comment('Số đơn C đã phát thành công; không gồm cơ hội bị chặn hay đề xuất bị từ chối.','EOQ AI')
    b['N4'].comment=Comment('Số đơn C đã phát có cảnh báo vượt khả năng bán trong thời gian an toàn (shelf_alerts). Mỗi đơn được xem là một lô dự kiến; không phải số lô thực tế xác nhận cận date.','EOQ AI')
    formula_values={}
    for r,(sku,d) in enumerate(sorted(details.items()),5):
        ma,mc=d['policies']['A'],d['policies']['C']
        models=list(dict.fromkeys(d.get('models',{}).values()))
        for i,v in enumerate([sku,d['name'],' / '.join(models) if models else 'Chưa có'],1): safe_text(b.cell(r,i),v)
        for i,m in [(4,ma),(8,mc)]:
            for j,v in enumerate([rounded(m['orders']),rounded(m['cost']),shortage(m),fill_rate(m)],i): b.cell(r,j,v)
        b.cell(r,12,f'=I{r}-E{r}'); b.cell(r,13,f'=F{r}-J{r}')
        formula_values[f'L{r}']=b.cell(r,9).value-b.cell(r,5).value
        formula_values[f'M{r}']=b.cell(r,6).value-b.cell(r,10).value
        if mc.get('shelf_alerts') is not None: b.cell(r,14,rounded(mc['shelf_alerts']))
        else: safe_text(b.cell(r,14),'Chưa có')
        for i in [4,6,8,10,13,14]: b.cell(r,i).number_format=INT
        for i in [5,9,12]: b.cell(r,i).number_format=MONEY
        for i in [7,11]: b.cell(r,i).number_format=PCT
    last=4+len(details)
    body(b,5,last,14)
    b.freeze_panes='D5'; b.auto_filter.ref=f'A4:N{last}'
    b.conditional_formatting.add(f'M5:M{last}',CellIsRule(operator='greaterThan',formula=['0'],fill=PatternFill('solid',fgColor='E2EFDA')))
    b.conditional_formatting.add(f'N5:N{last}',CellIsRule(operator='greaterThan',formula=['0'],fill=PatternFill('solid',fgColor='FCE4D6')))

    autofit(b, 4, last, 14, formula_values)

    buf = BytesIO()

    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                new_font = copy(cell.font)
                new_font.name = "Times New Roman"
                cell.font = new_font

    wb.save(buf)
    buf.seek(0)
    return buf
