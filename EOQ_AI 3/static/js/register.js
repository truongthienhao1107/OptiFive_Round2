import { auth } from "./firebase-config.js";

import {
    createUserWithEmailAndPassword,
    updateProfile,
    RecaptchaVerifier,
    signInWithPhoneNumber,
    getAdditionalUserInfo
} from "https://www.gstatic.com/firebasejs/13.4.0/firebase-auth.js";

const registerForm = document.getElementById("registerForm");
const phoneForm = document.getElementById("phoneForm");
const emailTab = document.getElementById("emailTab");
const phoneTab = document.getElementById("phoneTab");
const message = document.getElementById("message");

let confirmationResult = null;
let recaptchaVerifier = null;

function showMessage(text) {
    message.textContent = text;
}

function normalizePhone(raw) {
    let p = raw.replace(/[\s.\-()]/g, "");
    if (p.startsWith("+")) return p;
    if (p.startsWith("0")) return "+84" + p.slice(1);
    if (p.startsWith("84")) return "+" + p;
    return "+84" + p;
}

// ---------- Chuyển tab ----------
emailTab.addEventListener("click", () => {
    registerForm.hidden = false;
    phoneForm.hidden = true;
    emailTab.classList.add("active");
    phoneTab.classList.remove("active");
    showMessage("");
});

phoneTab.addEventListener("click", () => {
    registerForm.hidden = true;
    phoneForm.hidden = false;
    phoneTab.classList.add("active");
    emailTab.classList.remove("active");
    showMessage("");
});

// ---------- 1. Đăng ký bằng Email (giữ nguyên) ----------
registerForm.addEventListener("submit", async (e) => {
    e.preventDefault();

    const fullname = document.getElementById("fullname").value.trim();
    const email = document.getElementById("email").value.trim();
    const password = document.getElementById("password").value;
    const confirmPassword = document.getElementById("confirmPassword").value;

    if (password !== confirmPassword) {
        showMessage("Mật khẩu xác nhận không khớp!");
        return;
    }

    try {
        const cred = await createUserWithEmailAndPassword(auth, email, password);
        await updateProfile(cred.user, { displayName: fullname });

        showMessage("Đăng ký thành công!");
        setTimeout(() => { window.location.href = "/"; }, 1500);

    } catch (error) {
        console.error(error.code, error.message);
        showMessage("Lỗi: " + error.message);
    }
});

// ---------- 2. Đăng ký bằng Số điện thoại ----------
function createRecaptcha() {
    if (recaptchaVerifier) return recaptchaVerifier;

    recaptchaVerifier = new RecaptchaVerifier(auth, "recaptcha-container", {
        size: "normal",
        "expired-callback": () => {
            showMessage("reCAPTCHA đã hết hạn. Vui lòng xác thực lại.");
        }
    });
    return recaptchaVerifier;
}

document.getElementById("sendOTP").addEventListener("click", async () => {
    const fullname = document.getElementById("phoneFullname").value.trim();
    const phone = normalizePhone(document.getElementById("phoneNumber").value.trim());

    if (!fullname) {
        showMessage("Vui lòng nhập họ và tên!");
        return;
    }
    if (!/^\+84\d{9}$/.test(phone)) {
        showMessage("Số điện thoại không hợp lệ, ví dụ 0912345678");
        return;
    }

    try {
        const verifier = createRecaptcha();
        await verifier.render();

        confirmationResult = await signInWithPhoneNumber(auth, phone, verifier);

        document.getElementById("otpSection").hidden = false;
        showMessage("Mã OTP đã được gửi đến điện thoại!");

    } catch (error) {
        console.error(error.code, error.message);
        showMessage("Không thể gửi OTP: " + error.code);

        if (recaptchaVerifier) {
            recaptchaVerifier.clear();
            recaptchaVerifier = null;
        }
    }
});

document.getElementById("verifyOTP").addEventListener("click", async () => {
    const otp = document.getElementById("otpCode").value.trim();
    const fullname = document.getElementById("phoneFullname").value.trim();

    if (!confirmationResult) {
        showMessage("Vui lòng yêu cầu gửi mã OTP trước!");
        return;
    }
    if (!/^\d{6}$/.test(otp)) {
        showMessage("Mã OTP phải gồm 6 chữ số!");
        return;
    }

    try {
        const result = await confirmationResult.confirm(otp);
        const isNew = getAdditionalUserInfo(result)?.isNewUser;

        if (isNew) {
            await updateProfile(result.user, { displayName: fullname });
            showMessage("Đăng ký thành công!");
        } else {
            showMessage("Số điện thoại này đã có tài khoản, đã đăng nhập.");
        }

        setTimeout(() => { window.location.href = "/dashboard"; }, 1200);

    } catch (error) {
        console.error(error.code, error.message);
        showMessage("Mã OTP không chính xác hoặc đã hết hạn!");
    }
});
