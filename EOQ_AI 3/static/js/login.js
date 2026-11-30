
import { auth } from "./firebase-config.js";

import {
    signInWithEmailAndPassword,
    sendPasswordResetEmail,
    GoogleAuthProvider,
    signInWithPopup,
    RecaptchaVerifier,
    signInWithPhoneNumber
} from "https://www.gstatic.com/firebasejs/13.4.0/firebase-auth.js";

const emailForm = document.getElementById("emailForm");
const phoneForm = document.getElementById("phoneForm");

const emailTab = document.getElementById("emailTab");
const phoneTab = document.getElementById("phoneTab");

const message = document.getElementById("message");

let confirmationResult = null;
let recaptchaVerifier = null;

function normalizePhone(raw) {
    let p = raw.replace(/[\s.\-()]/g, "");
    if (p.startsWith("+")) return p;
    if (p.startsWith("0")) return "+84" + p.slice(1);
    if (p.startsWith("84")) return "+" + p;
    return "+84" + p;
}

// Hiển thị thông báo
function showMessage(text) {
    message.textContent = text;
}

// Chuyển tab đăng nhập
emailTab.addEventListener("click", () => {
    emailForm.hidden = false;
    phoneForm.hidden = true;

    emailTab.classList.add("active");
    phoneTab.classList.remove("active");

    showMessage("");
});

phoneTab.addEventListener("click", () => {
    emailForm.hidden = true;
    phoneForm.hidden = false;

    phoneTab.classList.add("active");
    emailTab.classList.remove("active");

    showMessage("");
});

// 1. Đăng nhập Email và mật khẩu
emailForm.addEventListener("submit", async (e) => {
    e.preventDefault();

    const email = document.getElementById("email").value.trim();
    const password = document.getElementById("password").value;

    try {
        await signInWithEmailAndPassword(auth, email, password);

        window.location.href = "/dashboard";

    } catch (error) {
        console.error(error);
        showMessage("Email hoặc mật khẩu không chính xác!");
    }
});

// 2. Quên mật khẩu
document.getElementById("forgotPassword")
    .addEventListener("click", async (e) => {

        e.preventDefault();

        const email = document.getElementById("email").value.trim();

        if (!email) {
            showMessage("Vui lòng nhập Email trước!");
            return;
        }

        try {
            await sendPasswordResetEmail(auth, email);

            showMessage(
                "Nếu email hợp lệ, hướng dẫn đặt lại mật khẩu sẽ được gửi đến hộp thư."
            );

        } catch (error) {
            console.error(error);
            showMessage("Không thể gửi email đặt lại mật khẩu!");
        }
    });

// 3. Đăng nhập Google
document.getElementById("googleLogin")
    .addEventListener("click", async () => {

        try {
            const provider = new GoogleAuthProvider();

            await signInWithPopup(auth, provider);

            window.location.href = "/dashboard";

        } catch (error) {
            console.error(error);
            showMessage("Đăng nhập Google thất bại!");
        }
    });

// 4. Khởi tạo reCAPTCHA
function createRecaptcha() {

    if (recaptchaVerifier) {
        return recaptchaVerifier;
    }

    recaptchaVerifier = new RecaptchaVerifier(
        auth,
        "recaptcha-container",
        {
            size: "normal",
            callback: () => {
                console.log("reCAPTCHA xác thực thành công");
            },
            "expired-callback": () => {
                showMessage("reCAPTCHA đã hết hạn. Vui lòng xác thực lại.");
            }
        }
    );

    return recaptchaVerifier;
}

// 5. Gửi mã OTP
document.getElementById("sendOTP")
    .addEventListener("click", async () => {

        const phone = normalizePhone(document.getElementById("phoneNumber").value.trim());

        if (!/^\+84\d{9}$/.test(phone)) {
            showMessage("Số điện thoại không hợp lệ, ví dụ 0912345678");
            return;
        }

        try {
            const verifier = createRecaptcha();

            await verifier.render();

            confirmationResult = await signInWithPhoneNumber(
                auth,
                phone,
                verifier
            );

            document.getElementById("otpSection").hidden = false;

            showMessage("Mã OTP đã được gửi đến điện thoại!");

        } catch (error) {
            console.error(error);
            showMessage("Không thể gửi OTP. Vui lòng thử lại.");

            if (recaptchaVerifier) {
                await recaptchaVerifier.clear();
                recaptchaVerifier = null;
            }
        }
    });

// 6. Xác nhận OTP
document.getElementById("verifyOTP")
    .addEventListener("click", async () => {

        const otp = document.getElementById("otpCode").value.trim();

        if (!confirmationResult) {
            showMessage("Vui lòng yêu cầu gửi mã OTP trước!");
            return;
        }

        if (!/^\d{6}$/.test(otp)) {
            showMessage("Mã OTP phải gồm 6 chữ số!");
            return;
        }

        try {
            await confirmationResult.confirm(otp);

            window.location.href = "/dashboard";

        } catch (error) {
            console.error(error);
            showMessage("Mã OTP không chính xác hoặc đã hết hạn!");
        }
    });
