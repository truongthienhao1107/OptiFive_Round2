
import { initializeApp } from "https://www.gstatic.com/firebasejs/13.4.0/firebase-app.js";
import { getAuth } from "https://www.gstatic.com/firebasejs/13.4.0/firebase-auth.js";

// Cấu hình Firebase của dự án AI Economics
const firebaseConfig = {
    apiKey: "AIzaSyCN9YZf3_Kr4hsRo7yp6NPETfF2TfP8YW0",
    authDomain: "ai-economics-6b1a9.firebaseapp.com",
    projectId: "ai-economics-6b1a9",
    storageBucket: "ai-economics-6b1a9.firebasestorage.app",
    messagingSenderId: "571529274475",
    appId: "1:571529274475:web:1eb3cded58f7fd0e6e7d2e",
    measurementId: "G-QD8RMLLKG0"
};

// Khởi tạo Firebase
const app = initializeApp(firebaseConfig);

// Khởi tạo Authentication
const auth = getAuth(app);

export { app, auth };
