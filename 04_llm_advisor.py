import os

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
            model='gemini-3.8-flash',
            contents=prompt,
        )
        return response.text