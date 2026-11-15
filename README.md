[README.md](https://github.com/user-attachments/files/34874579/README.md)
# AI Economics 2 – Dự báo nhu cầu và tối ưu tồn kho EOQ

Ứng dụng hỗ trợ doanh nghiệp phân tích dữ liệu bán hàng, dự báo nhu cầu cho tháng tiếp theo và xác định lượng đặt hàng kinh tế (EOQ – Economic Order Quantity), điểm đặt hàng lại (ROP – Reorder Point). Hệ thống có giao diện web Flask để tải dữ liệu Excel, xem kết quả, phân tích kịch bản và xuất báo cáo.

## 1. Chức năng chính

- **Đọc và kiểm tra dữ liệu Excel:** tiếp nhận dữ liệu bán hàng, nhập hàng, tồn kho và thông số kinh tế; kiểm tra sheet, cột và dữ liệu đầu vào.
- **Dự báo nhu cầu:** hỗ trợ hai mô hình Moving Average và Random Forest. Moving Average sử dụng trung bình 30 ngày gần nhất. Chế độ tự động chạy backtest, so sánh WAPE và chỉ chọn Random Forest khi WAPE tốt hơn Moving Average ít nhất 5%.
- **Tối ưu tồn kho:** tính EOQ, chi phí đặt hàng, chi phí lưu kho, tổng chi phí, chu kỳ đặt hàng và ROP. Có thể tính Safety Stock theo mức phục vụ 90%, 95% hoặc 99% khi bật tùy chọn tương ứng.
- **Đánh giá tồn kho:** tính vị thế tồn kho `IP = OH + SR - BO` và đưa ra khuyến nghị có cần đặt hàng lại hay không.
- **Phân tích AI Advisor:** sử dụng Gemini để giải thích kết quả tính toán, nêu mặt hàng cần chú ý và đề xuất hành động. AI chỉ diễn giải kết quả; các phép tính EOQ chính được thực hiện bằng công thức trong chương trình.
- **Phân tích kịch bản:** cho phép thử các giả định thay đổi để xem ảnh hưởng đến kết quả tồn kho.
- **Trực quan hóa và xuất báo cáo:** hiển thị dashboard, biểu đồ so sánh mô hình và xuất kết quả Excel.

## 2. Công nghệ sử dụng

- Python
- Flask
- Pandas, NumPy
- Scikit-learn (Random Forest)
- Matplotlib
- OpenPyXL
- Google GenAI SDK (Gemini)
- HTML, CSS, JavaScript và Chart.js cho giao diện web

Các thư viện Python được liệt kê trong `requirements.txt`.

## 3. Cấu trúc dự án

```text
AI_Economics2_final_updated/
├── 01_data_loader.py              # Đọc và kiểm tra dữ liệu Excel
├── 02_demand_forecasting.py       # Backtest và dự báo nhu cầu
├── 03_inventory_optimization.py  # Tính EOQ, chi phí, Safety Stock và ROP
├── 04_llm_advisor.py              # Tạo báo cáo giải thích bằng Gemini
├── 05_plot_comparison.py          # Vẽ biểu đồ so sánh mô hình
├── 06_export_excel.py             # Gộp các kết quả CSV thành workbook Excel
├── main.py                        # Chạy pipeline bằng dòng lệnh
├── web_flask.py                   # Ứng dụng web Flask
├── Du_lieu_demo.xlsx              # File Excel dữ liệu mẫu
├── requirements.txt               # Danh sách thư viện cần cài
└── README.md                      # Tài liệu hướng dẫn
```

## 4. Yêu cầu môi trường

- Python 3.10 trở lên được khuyến nghị.
- pip.
- Trình duyệt web hiện đại nếu sử dụng giao diện web.
- Kết nối Internet và Gemini API key nếu muốn sử dụng chức năng AI Advisor bằng Gemini.

## 5. Cài đặt

Mở Terminal/PowerShell tại thư mục dự án và tạo môi trường ảo:

```powershell
python -m venv .venv
```

Kích hoạt môi trường ảo trên Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Nếu PowerShell chặn chạy script, có thể dùng Command Prompt:

```bat
.venv\Scripts\activate.bat
```

Cài toàn bộ thư viện:

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## 6. Chạy chương trình

### 6.1. Chạy giao diện website

Trong thư mục dự án, chạy:

```bash
python web_flask.py
```

Mở địa chỉ sau trên trình duyệt:

```text
http://127.0.0.1:5000
```

Ứng dụng hiện được cấu hình chạy local trên máy đang khởi động chương trình. Địa chỉ `127.0.0.1` không tự động cho phép người khác truy cập từ máy tính khác. Muốn chia sẻ website qua Internet cần triển khai ứng dụng lên một dịch vụ hosting/server và cấu hình phù hợp.

### 6.2. Chạy pipeline bằng dòng lệnh

Chạy với file dữ liệu mẫu:

```bash
python main.py
```

Hoặc chỉ định đường dẫn đến file Excel khác:

```bash
python main.py "D:\du_lieu\du_lieu_doanh_nghiep.xlsx"
```

Kết quả được lưu trong thư mục `output` (chương trình tự tạo nếu chưa có), bao gồm các bảng CSV, báo cáo AI dạng TXT, biểu đồ PNG và workbook Excel tổng hợp khi có dữ liệu phù hợp.

## 7. Chuẩn bị dữ liệu Excel

File Excel đầu vào cần có 4 sheet với tên tương ứng (không phân biệt khoảng trắng ở đầu/cuối tên sheet):

| Tên sheet | Nội dung |
|---|---|
| `Dữ liệu bán hàng hằng ngày` | Lịch sử bán hàng theo ngày và mã sản phẩm |
| `Dữ liệu nhập hàng` | Ngày đặt hàng, ngày nhận hàng và mã sản phẩm |
| `Dữ liệu tồn kho hiện tại` | Tồn kho thực tế, hàng đang về và hàng còn nợ chưa giao |
| `Thông số kinh tế và đặt hàng` | Chi phí và thông số đặt hàng theo từng sản phẩm |

### Các cột quan trọng

**Sheet `Dữ liệu bán hàng hằng ngày`:**

- `Mã sản phẩm`
- `Ngày bán`
- `Số lượng bán`

**Sheet `Dữ liệu nhập hàng`:**

- `Mã sản phẩm`
- `Ngày đặt hàng`
- `Ngày nhận thực tế`

**Sheet `Dữ liệu tồn kho hiện tại`:**

- `Mã sản phẩm`
- `Ngày kiểm kê`
- `Tồn kho thực tế`
- `Hàng đang về`
- `Hàng còn nợ chưa giao BO` (nếu không có, chương trình mặc định bằng 0)

**Sheet `Thông số kinh tế và đặt hàng`:**

- Bắt buộc: `Mã sản phẩm`, `Chi phí đặt hàng S (đồng/lần)`, `Lead time dự kiến (ngày)`.
- Chi phí lưu kho: cung cấp `Chi phí lưu kho H (đồng/đơn vị/năm)`, hoặc cung cấp cả `Chi phí mua C (đồng/đơn vị)` và `Tỷ lệ lưu kho I (dạng thập phân)` để chương trình tính `H = I × C`.
- `Số ngày hoạt động trong năm N` mặc định là 250 nếu không có.
- Có thể cung cấp `Lượng đặt hiện tại Q0 (đơn vị)` để so sánh chi phí và mức tiết kiệm.

Chương trình có hỗ trợ một số tên cột thay thế như `SKU`, `Mã hàng`, `Date`, `Quantity`, `OH`, `SR` và `BO`. Tuy nhiên, nên ưu tiên dùng đúng tên cột trong file mẫu `Du_lieu_demo.xlsx` để hạn chế lỗi khi tải dữ liệu.

**Lưu ý về dữ liệu:** mã sản phẩm cần thống nhất giữa các sheet. Ngày bán phải hợp lệ; số lượng bán không được âm. Các thông số chi phí và lead time cần có giá trị phù hợp để tính toán.

## 8. Sử dụng website

1. Chạy `python web_flask.py` và mở `http://127.0.0.1:5000`.
2. Tải file Excel của doanh nghiệp lên hoặc chọn dữ liệu demo nếu giao diện cung cấp lựa chọn này.
3. Chờ hệ thống đọc dữ liệu, kiểm định mô hình, dự báo nhu cầu và tính toán EOQ/ROP.
4. Xem dashboard và bảng kết quả để theo dõi nhu cầu dự báo, lượng đặt hàng tối ưu, chi phí và khuyến nghị đặt lại.
5. Thay đổi mô hình dự báo hoặc tùy chọn mức phục vụ nếu cần, sau đó chạy tính toán lại.
6. Sử dụng phần phân tích kịch bản để đánh giá các giả định thay đổi.
7. Mở mục **AI Advisor** để xem phần giải thích kết quả; có thể nhập câu hỏi bổ sung khi đã cấu hình Gemini API key.
8. Sử dụng chức năng xuất Excel để tải workbook kết quả `Ket_qua_EOQ.xlsx`.

Tên mục và cách bố trí trên giao diện có thể thay đổi theo phiên bản mã nguồn.

## 9. Cấu hình Gemini API (AI Advisor)

AI Advisor cần API key của Google Gemini. Có thể thiết lập biến môi trường `GEMINI_API_KEY` trước khi chạy ứng dụng.

PowerShell:

```powershell
$env:GEMINI_API_KEY="YOUR_GEMINI_API_KEY"
python web_flask.py
```

Command Prompt:

```bat
set GEMINI_API_KEY=YOUR_GEMINI_API_KEY
python web_flask.py
```

Thay `YOUR_GEMINI_API_KEY` bằng API key của bạn. Không đưa API key thật lên GitHub, không ghi trực tiếp key vào mã nguồn và không chia sẻ key công khai. Nếu không cấu hình key, các phép tính và chức năng chính vẫn có thể hoạt động; phần AI sẽ sử dụng nội dung báo cáo cục bộ hoặc thông báo cần bổ sung API key tùy chức năng.

## 10. Công thức chính

- **Chi phí lưu kho:** `H = I × C` (khi không có H trực tiếp).
- **Lượng đặt hàng kinh tế:** `EOQ = √(2DS/H)`.
- **Nhu cầu bình quân ngày:** `d = D_tháng / số ngày dự báo`.
- **Nhu cầu năm:** `D = d × N`.
- **Điểm đặt hàng lại cơ bản:** `ROP = d × L`.
- **Tồn kho an toàn (khi bật tùy chọn):** `SS = z × σ_d × √L`.
- **Điểm đặt hàng lại có tồn kho an toàn:** `ROP = d × L + SS`.
- **Vị thế tồn kho:** `IP = OH + SR − BO`.

Trong đó: `D` là nhu cầu năm; `S` là chi phí đặt hàng mỗi lần; `H` là chi phí lưu kho mỗi đơn vị mỗi năm; `L` là lead time; `N` là số ngày hoạt động trong năm; `z` là hệ số mức phục vụ; `σ_d` là độ lệch chuẩn nhu cầu ngày; `OH` là tồn kho thực tế; `SR` là hàng đang về; `BO` là hàng còn nợ chưa giao.

## 11. Lưu ý

- File tải lên cần đúng định dạng Excel và có đủ các sheet dữ liệu bắt buộc.
- Website lưu trạng thái làm việc trong bộ nhớ của tiến trình Flask; đây là cấu hình ứng dụng local, không phải hệ thống nhiều người dùng có cơ sở dữ liệu dùng chung.
- Không nên tải dữ liệu kinh doanh nhạy cảm lên môi trường công khai nếu chưa có biện pháp bảo mật phù hợp.
- Kết quả dự báo và khuyến nghị là công cụ hỗ trợ ra quyết định; cần đối chiếu với tình hình thực tế của doanh nghiệp trước khi đặt hàng.
