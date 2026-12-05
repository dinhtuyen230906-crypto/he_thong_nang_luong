import os
import logging
import streamlit as st
import pandas as pd
import requests
import google.generativeai as genai
from google.api_core import exceptions as gexc
import plotly.graph_objects as go
from datetime import datetime
import re
import unicodedata
from bento import render_bento, build_bento_data, light_info, battery_pct

CHARGE_UNIT = "giờ"  # đơn vị hiển thị nếu cột thời gian sạc trên Sheet là số (đổi thành "phút" nếu cần)

# ================= CẤU HÌNH TRANG WEB =================
st.set_page_config(
    page_title="TRUNG TÂM ĐIỀU HÀNH TRẠM THU NĂNG LƯỢNG HYBRID (GIÓ - SÓNG BIỂN) TÍCH HỢP AIOT CẤP ĐIỆN CHO THIẾT BỊ HÀNG HẢI TẠI VÙNG BIỂN ĐẢO VIỆT NAM",
    page_icon="🌊",
    layout="wide",
    initial_sidebar_state="collapsed"
)

# ================= CẤU HÌNH API =================
def get_secret(name: str, default=None):
    """Đọc cấu hình từ .streamlit/secrets.toml, nếu không có thì đọc biến môi trường."""
    try:
        if name in st.secrets:
            return st.secrets[name]
    except Exception:  # chưa có file secrets.toml
        pass
    return os.environ.get(name, default)


# KHÔNG ghi key trực tiếp vào code. Đặt trong .streamlit/secrets.toml hoặc biến môi trường.
GEMINI_API_KEY = get_secret("GEMINI_API_KEY")
if GEMINI_API_KEY in ("DAN_KEY_MOI_VAO_DAY", "dan-key-moi-vao-day"):
    GEMINI_API_KEY = None  # vẫn là chữ mẫu, chưa dán key thật
SHEETS_API_URL = get_secret(
    "SHEETS_API_URL",
    "https://script.google.com/macros/s/AKfycbzQaOj6HPr3OmSTY66PZclESBt1dOWUTZI-_cDJmPqa9ezUN-sgHlUMl8yFAOpqOF3WyA/exec",
)
# Model ưu tiên (có thể đổi trong secrets mà không cần sửa code), phân cách bằng dấu phẩy
PREFERRED_MODELS = [
    m.strip() for m in str(get_secret("GEMINI_MODELS", "gemini-2.5-flash,gemini-flash-lite-latest")).split(",")
    if m.strip()
]

if GEMINI_API_KEY:
    genai.configure(api_key=GEMINI_API_KEY)

logger = logging.getLogger("epo.ai")
if not logger.handlers:  # in cả mức INFO ra terminal (mặc định Python chỉ in WARNING trở lên)
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s [AI] %(levelname)s %(message)s"))
    logger.addHandler(_h)
    logger.setLevel(logging.INFO)
    logger.propagate = False
AI_TIMEOUT = 20  # giây tối đa chờ mỗi model; quá hạn thì chuyển sang model dự phòng
# Không đặt quá nhỏ: model có "thinking" tiêu token suy nghĩ trước, token cạn sẽ trả về rỗng
GEN_CONFIG = genai.GenerationConfig(max_output_tokens=2048, temperature=0.4)
# Các model này có generateContent nhưng trả audio/ảnh, không trả text
_NON_TEXT_MODELS = ("tts", "image", "omni", "audio", "live", "embedding")


@st.cache_data(ttl=3600, show_spinner=False)
def _list_models() -> list:
    """Hỏi API xem key hiện tại dùng được những model nào (thay vì đoán tên)."""
    return [
        m.name.split("/", 1)[-1]
        for m in genai.list_models()
        if "generateContent" in m.supported_generation_methods
    ]


def candidate_models() -> list:
    """Model ưu tiên có thật + các model 'flash' khác làm dự phòng."""
    try:
        available = _list_models()
    except Exception as e:
        logging.warning("Không lấy được danh sách model: %s", e)
        return PREFERRED_MODELS  # không liệt kê được thì cứ thử danh sách ưu tiên
    picked = [m for m in PREFERRED_MODELS if m in available]
    picked += [
        m for m in available
        if "flash" in m and m not in picked and not any(k in m for k in _NON_TEXT_MODELS)
    ]
    return picked[:4] or PREFERRED_MODELS


class EmptyReplyError(Exception):
    """Model trả về thành công nhưng không có chữ nào."""


def _chunk_text(chunk) -> str:
    try:
        return chunk.text or ""
    except ValueError:  # chunk chỉ chứa thought-signature/metadata, không có text
        return ""


def open_gemini_stream(model_name: str, prompt: str):
    """Mở stream và chờ tới đoạn text đầu tiên.

    Trả về (đoạn_đầu, iterator_phần_còn_lại). Lỗi kết nối/timeout/rỗng được ném ra NGAY
    tại đây (trước khi vẽ gì lên UI) để vòng lặp gọi có thể chuyển sang model dự phòng.
    """
    res = genai.GenerativeModel(model_name).generate_content(
        prompt, stream=True, generation_config=GEN_CONFIG,
        request_options={"timeout": AI_TIMEOUT},
    )
    it = iter(res)
    for chunk in it:
        text = _chunk_text(chunk)
        if text:
            return text, it
    # Hết stream mà không có chữ (vd. cạn token vì thinking, bị chặn an toàn...)
    try:
        reason = res.candidates[0].finish_reason.name
    except Exception:
        reason = f"không rõ (prompt_feedback: {getattr(res, 'prompt_feedback', None)})"
    raise EmptyReplyError(f"model trả về rỗng, finish_reason={reason}")


def stream_text(first: str, it, model_name: str, errors: list):
    """Generator cho st.write_stream: yield từng chunk.text (không truyền thẳng object stream)."""
    yield first
    try:
        for chunk in it:
            text = _chunk_text(chunk)
            if text:
                yield text
    except Exception as e:
        logger.exception("Stream từ %s bị ngắt giữa chừng", model_name)
        errors.append(f"`{model_name}`: câu trả lời bị ngắt giữa chừng - {type(e).__name__}: {e}")


def describe_ai_error(model_name: str, e: Exception):
    """Trả về (thông báo dễ hiểu, có nên dừng thử model khác hay không)."""
    if isinstance(e, gexc.NotFound):
        return f"`{model_name}`: model không tồn tại (404)", False
    if isinstance(e, (gexc.PermissionDenied, gexc.Unauthenticated)):
        return f"`{model_name}`: API key bị từ chối - {e.message}", True
    if isinstance(e, gexc.InvalidArgument):
        return f"`{model_name}`: {e.message}", "API key" in str(e)
    if isinstance(e, gexc.ResourceExhausted):
        return f"`{model_name}`: hết hạn mức / quota (429)", False
    if isinstance(e, (gexc.DeadlineExceeded, gexc.RetryError)):
        return f"`{model_name}`: quá {AI_TIMEOUT}s không phản hồi (timeout)", False
    if isinstance(e, gexc.ServiceUnavailable):
        return f"`{model_name}`: máy chủ quá tải hoặc mất mạng (503)", False
    if isinstance(e, EmptyReplyError):
        return f"`{model_name}`: {e}", False
    return f"`{model_name}`: {type(e).__name__}: {e}", False

# ================= QUẢN LÝ GIAO DIỆN SÁNG / TỐI =================
if "theme" not in st.session_state:
    st.session_state.theme = "dark"

is_dark = st.session_state.theme == "dark"

if is_dark:
    # Bảng màu Hải Dương Đêm (Dark Luxury / Cyber Ocean)
    C_BG = "#0a1a2b"          # nước biển sâu
    C_PANEL = "#0f2438"       # mặt bảng điều khiển
    C_LINE = "#1d3a56"        # đường viền
    C_TEXT = "#e8f1f8"        # chữ sáng
    C_MUTED = "#8aa4ba"       # chữ phụ
    C_VOLT = "#5cc8e8"        # điện áp (cyan sáng)
    C_ENERGY = "#f2b84b"      # năng lượng (vàng hổ phách)
    C_OK = "#4fd1a1"          # đèn xanh hàng hải
    C_ALERT = "#ff5d5d"       # đèn đỏ hàng hải
    C_WATER = "#1b5f8f"       # nước biển SVG phao
    C_WATER_OP = 0.55
    C_CARD_SHADOW = "none"
    C_INPUT_BG, C_INPUT_FG = "#0f172a", "#f8fafc"   # ô nhập chat nền tối, chữ sáng
    C_CODE_BG, C_CODE_FG = "#1e293b", "#38bdf8"     # thẻ code trong chat
else:
    # Bảng màu Hải Dương Ngày (Clean Maritime Daylight)
    C_BG = "#f1f5f9"          # nền xanh xám sáng thanh lịch (Slate-100)
    C_PANEL = "#ffffff"       # mặt thẻ nền trắng tinh khôi
    C_LINE = "#cbd5e1"        # đường viền xám sáng (Slate-300)
    C_TEXT = "#0f172a"        # chữ tối đậm sắc nét (Slate-900)
    C_MUTED = "#475569"       # chữ phụ dễ đọc (Slate-600)
    C_VOLT = "#0284c7"        # điện áp xanh dương biển (Sky-600)
    C_ENERGY = "#d97706"      # năng lượng vàng hổ phách đậm (Amber-600)
    C_OK = "#059669"          # đèn xanh hàng hải (Emerald-600)
    C_ALERT = "#dc2626"       # đèn đỏ hàng hải (Red-600)
    C_WATER = "#38bdf8"       # nước biển SVG ban ngày
    C_WATER_OP = 0.35
    C_CARD_SHADOW = "0 1px 3px rgba(0, 0, 0, 0.05), 0 1px 2px rgba(0, 0, 0, 0.04)"
    C_INPUT_BG, C_INPUT_FG = "#ffffff", "#0f172a"   # ô nhập chat nền trắng, chữ tối
    C_CODE_BG, C_CODE_FG = "#e2e8f0", "#0369a1"

# ================= CUSTOM CSS =================
st.markdown(f"""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;500;600;700&display=swap');

    html, body, [class*="css"], .stApp, button, input, textarea {{
        font-family: 'Be Vietnam Pro', -apple-system, 'Segoe UI', sans-serif;
    }}

    .stApp {{
        background: {C_BG};
        color: {C_TEXT};
    }}

    /* Gọn gàng: bỏ thanh công cụ & footer mặc định */
    header[data-testid="stHeader"] {{ background: transparent; height: 0; }}
    #MainMenu, footer {{ visibility: hidden; }}
    .block-container {{
        padding-top: 1.4rem;
        padding-bottom: 2rem;
        max-width: 1440px;
    }}

    /* ---------- Thanh tiêu đề & Brand ---------- */
    .brand {{ display: flex; align-items: center; gap: 14px; }}
    .brand-logo {{
        width: 44px; height: 44px; border-radius: 12px;
        background: {C_PANEL};
        border: 1px solid {C_LINE};
        box-shadow: {C_CARD_SHADOW};
        display: flex; align-items: center; justify-content: center;
        flex-shrink: 0;
    }}
    .brand h1 {{
        font-size: 1.12rem; font-weight: 700; margin: 0; padding: 0;
        color: {C_TEXT}; letter-spacing: -0.2px; line-height: 1.35;
    }}
    .brand p {{ margin: 2px 0 0 0; font-size: 0.85rem; color: {C_MUTED}; }}

    /* Nút chuyển đổi Theme */
    .stButton > button {{
        background: {C_PANEL} !important;
        color: {C_TEXT} !important;
        border: 1px solid {C_LINE} !important;
        border-radius: 999px !important;
        padding: 7px 16px !important;
        font-weight: 600 !important;
        font-size: 0.85rem !important;
        transition: all 0.2s ease !important;
        box-shadow: {C_CARD_SHADOW} !important;
    }}
    .stButton > button:hover {{
        border-color: {C_VOLT} !important;
        color: {C_VOLT} !important;
        transform: translateY(-1px) !important;
    }}

    /* Dòng trạng thái realtime */
    .topbar-status {{
        display: flex;
        justify-content: space-between;
        align-items: center;
        flex-wrap: wrap;
        gap: 12px;
        padding: 2px 2px 14px 2px;
        margin-top: 8px;
        margin-bottom: 18px;
        border-bottom: 1px solid {C_LINE};
    }}
    .clock {{ font-size: 0.88rem; color: {C_MUTED}; font-variant-numeric: tabular-nums; }}
    .clock b {{ color: {C_TEXT}; font-weight: 600; }}
    .live {{
        display: inline-flex; align-items: center; gap: 8px;
        font-size: 0.85rem; font-weight: 600; color: {C_OK};
        background: rgba(79, 209, 161, 0.12);
        border: 1px solid rgba(79, 209, 161, 0.28);
        padding: 6px 14px; border-radius: 999px;
    }}
    .live i {{
        width: 8px; height: 8px; border-radius: 50%; background: {C_OK};
        animation: blink 1.8s ease-in-out infinite;
    }}
    @keyframes blink {{ 0%,100% {{ opacity: 1; }} 50% {{ opacity: 0.25; }} }}

    /* ---------- Khối trên cùng: góc nghiêng + 3 chỉ số ---------- */
    .top-grid {{
        display: grid;
        grid-template-columns: minmax(340px, 5fr) 7fr;
        gap: 20px;
        margin-bottom: 20px;
    }}
    @media (max-width: 960px) {{ .top-grid {{ grid-template-columns: 1fr; }} }}

    .hero, .stats {{
        background: {C_PANEL};
        border: 1px solid {C_LINE};
        border-radius: 16px;
        box-shadow: {C_CARD_SHADOW};
    }}

    .hero {{
        display: flex; align-items: center; justify-content: space-between;
        gap: 12px; padding: 26px 28px; position: relative; overflow: hidden;
    }}
    .hero::before {{
        content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 4px;
        background: var(--state);
    }}
    .hero-label {{ font-size: 0.92rem; font-weight: 500; color: {C_MUTED}; }}
    .hero-value {{
        font-size: 4rem; font-weight: 600; line-height: 1.05; margin: 6px 0 12px 0;
        color: {C_TEXT}; letter-spacing: -1.5px; font-variant-numeric: tabular-nums;
    }}
    .hero-value span {{ font-size: 2rem; color: {C_MUTED}; font-weight: 500; margin-left: 2px; }}
    .state {{
        display: inline-flex; align-items: center; gap: 8px;
        font-size: 0.92rem; font-weight: 600; color: var(--state);
        background: var(--state-bg); padding: 6px 14px; border-radius: 999px;
    }}
    .state i {{ width: 8px; height: 8px; border-radius: 50%; background: var(--state); }}
    .hero-hint {{ margin-top: 14px; font-size: 0.8rem; color: {C_MUTED}; max-width: 230px; line-height: 1.5; }}

    .stats {{
        display: grid; grid-template-columns: repeat(6, 1fr);
    }}
    .stat {{
        grid-column: span 2;
        padding: 26px 26px; display: flex; flex-direction: column; justify-content: center;
        border-left: 1px solid {C_LINE};
    }}
    .stat:nth-child(n+4) {{ grid-column: span 3; border-top: 1px solid {C_LINE}; }}
    .stat:nth-child(1), .stat:nth-child(4) {{ border-left: none; }}
    @media (max-width: 700px) {{
        .stats {{ grid-template-columns: 1fr; }}
        .stat, .stat:nth-child(n+4) {{ grid-column: span 1; border-left: none; border-top: 1px solid {C_LINE}; }}
        .stat:first-child {{ border-top: none; }}
    }}
    .lamp {{
        display: inline-block; width: 12px; height: 12px; border-radius: 50%;
        margin-right: 10px; vertical-align: middle; background: var(--lamp);
        box-shadow: 0 0 10px var(--lamp);
    }}
    .stat-value.text {{ font-size: 1.9rem; }}
    .stat-label {{
        display: flex; align-items: center; gap: 8px;
        font-size: 0.92rem; font-weight: 500; color: {C_MUTED};
    }}
    .stat-label svg {{ flex: none; }}
    .stat-value {{
        font-size: 2.3rem; font-weight: 600; margin: 12px 0 8px 0;
        color: {C_TEXT}; letter-spacing: -0.8px; font-variant-numeric: tabular-nums;
        line-height: 1.1;
    }}
    .stat-value small {{ font-size: 1.05rem; font-weight: 500; color: {C_MUTED}; margin-left: 4px; letter-spacing: 0; }}
    .stat-sub {{ font-size: 0.8rem; color: {C_MUTED}; }}

    /* ---------- Hai khung lớn: biểu đồ & chat ---------- */
    .st-key-chart_panel, .st-key-chat_panel {{
        background: {C_PANEL};
        border: 1px solid {C_LINE};
        border-radius: 16px;
        padding: 22px 24px;
        box-shadow: {C_CARD_SHADOW};
    }}
    .panel-head {{ display: flex; align-items: center; gap: 10px; margin-bottom: 4px; }}
    .panel-head h3 {{ margin: 0; padding: 0; font-size: 1.05rem; font-weight: 600; color: {C_TEXT}; }}
    .panel-desc {{ font-size: 0.85rem; color: {C_MUTED}; margin: 0 0 14px 0; line-height: 1.5; }}

    /* Chat */
    [data-testid="stChatMessage"] {{
        background: {C_BG} !important;
        border: 1px solid {C_LINE} !important;
        border-radius: 12px !important;
        padding: 12px 14px !important;
        margin-bottom: 10px !important;
        color: {C_TEXT} !important;
    }}
    [data-testid="stChatMessage"] p {{ font-size: 0.92rem; line-height: 1.6; color: {C_TEXT} !important; }}
    [data-testid="stChatMessage"] code {{
        background-color: {C_CODE_BG} !important;
        color: {C_CODE_FG} !important;
        border-radius: 6px; padding: 1px 6px;
    }}
    [data-testid="stChatMessage"] pre {{ background-color: {C_CODE_BG} !important; border-radius: 8px; }}
    [data-testid="stChatMessage"] pre code {{ padding: 0; background: transparent !important; }}

    /* Ô nhập chat: ép nền + chữ theo theme của app (theme mặc định của Streamlit là nền trắng) */
    [data-testid="stChatInput"],
    [data-testid="stChatInput"] div,
    [data-testid="stChatInput"] textarea {{
        background-color: {C_INPUT_BG} !important;
    }}
    [data-testid="stChatInput"] {{
        border: 1px solid {C_LINE} !important;
        border-radius: 12px !important;
    }}
    [data-testid="stChatInput"] textarea {{
        color: {C_INPUT_FG} !important;
        -webkit-text-fill-color: {C_INPUT_FG} !important;
        caret-color: {C_INPUT_FG} !important;
        opacity: 1 !important;
    }}
    [data-testid="stChatInput"] textarea::placeholder {{
        color: {C_MUTED} !important;
        -webkit-text-fill-color: {C_MUTED} !important;
        opacity: 1 !important;
    }}
    [data-testid="stChatInput"] button svg {{ fill: {C_VOLT} !important; color: {C_VOLT} !important; }}

    /* Bảng nhật ký */
    [data-testid="stExpander"] {{
        background: {C_PANEL}; border: 1px solid {C_LINE}; border-radius: 12px; margin-top: 8px;
        box-shadow: {C_CARD_SHADOW};
    }}
    [data-testid="stExpander"] summary {{ color: {C_MUTED}; font-weight: 500; }}

    /* Tắt chữ 'Running load_data()' và spinner */
    [data-testid="stStatusWidget"], .stStatusWidget, [data-testid="stDecoration"] {{
        display: none !important;
        visibility: hidden !important;
        height: 0 !important;
    }}

    /* Chống hiệu ứng mờ màn hình khi auto-refresh */
    [data-stale="true"],
    [data-stale="true"] *,
    [data-testid="stFragment"],
    [data-testid="stFragment"] *,
    div[data-testid="stAppViewContainer"],
    div[data-testid="stVerticalBlock"],
    div[data-testid="stHorizontalBlock"],
    .element-container,
    .stApp,
    .hero,
    .stats,
    .panel-box {{
        opacity: 1 !important;
        transition: none !important;
        filter: none !important;
    }}
</style>
""", unsafe_allow_html=True)


def html(s: str) -> str:
    """Gộp HTML thành một dòng để Markdown không hiểu nhầm thụt lề là code block."""
    return "".join(line.strip() for line in s.splitlines())


# ================= HÀM LẤY VÀ XỬ LÝ DỮ LIỆU CHUẨN =================
def clean_numeric(val):
    """Xử lý giá trị nếu lỡ bị Google Sheets parse nhầm thành chuỗi thời gian hoặc string"""
    if pd.isna(val) or val is None:
        return 0.0
    val_str = str(val).strip()
    if not val_str:
        return 0.0

    # Nếu bị dính format Date '2026-01-21T17:00:00.000Z' do Google Sheets auto-format nhầm cột số thành ngày tháng
    if 'T' in val_str:
        try:
            dt = pd.to_datetime(val_str)
            if dt.tz is not None:
                dt_vn = dt.tz_convert('Asia/Ho_Chi_Minh')
            else:
                from datetime import timedelta
                dt_vn = dt + timedelta(hours=7)
            # Khôi phục lại số thập phân gốc ngày.tháng (ví dụ: ngày 22 tháng 1 -> 22.1; ngày 23 tháng 8 -> 23.8)
            return float(f"{dt_vn.day}.{dt_vn.month}")
        except Exception:
            try:
                return float(val_str.split('T')[-1].split(':')[0])
            except Exception:
                return 0.0

    try:
        # Thay thế dấu phẩy bằng dấu chấm thập phân nếu có
        return float(val_str.replace(',', '.'))
    except Exception:
        return 0.0


def _norm(s) -> str:
    """Chuẩn hóa tên cột: bỏ dấu, bỏ ký tự đặc biệt, viết thường."""
    s = unicodedata.normalize("NFD", str(s)).replace("đ", "d").replace("Đ", "D")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]", "", s.lower())


# Tên cột có thể đặt trên Google Sheets (đã chuẩn hóa) -> tên chuẩn dùng trong app
COL_ALIASES = {
    "ThoiGianSac": ["thoigiansac", "tgsac", "timecharge", "chargetime", "chargingtime", "thoigiannap"],
    "TrangThaiDen": ["denhanghai", "dentinhieu", "trangthaiden", "trangthailed", "tinhtrangden", "den", "led", "denled", "light", "lightstatus", "ledstatus"],
}


def fmt_charge_time(val) -> str:
    """Định dạng thời gian sạc: số -> '12.5 giờ', chuỗi giờ -> 'HH:MM:SS'."""
    if val is None or (not isinstance(val, str) and pd.isna(val)):
        return "--"
    s = str(val).strip()
    if not s:
        return "--"
    # Google Sheets đôi khi trả kiểu thời lượng thành '1899-12-30T02:30:00.000Z'
    if "T" in s and s[:4].isdigit():
        try:
            dt = pd.to_datetime(s)
            if dt.tz is not None:
                dt = dt.tz_convert("Asia/Ho_Chi_Minh")
            else:
                dt = dt + pd.Timedelta(hours=7)
            return dt.strftime("%H:%M:%S")
        except Exception:
            return s
    try:
        num = float(s.replace(",", "."))
        return f"{num:g} {CHARGE_UNIT}"
    except ValueError:
        return s  # đã là chuỗi như '02:30:00' hoặc '2 giờ 30 phút'


class DataLoadError(Exception):
    """Lỗi tải dữ liệu đã biết rõ nguyên nhân, kèm thông báo dễ hiểu."""


@st.cache_data(ttl=4, show_spinner=False)
def _fetch_data() -> pd.DataFrame:
    # Lưu ý: hàm ném lỗi thì st.cache_data KHÔNG lưu cache -> lần sau sẽ thử lại.
    try:
        response = requests.get(SHEETS_API_URL, timeout=8)
        response.raise_for_status()
    except requests.Timeout:
        raise DataLoadError("Google Apps Script không phản hồi sau 8 giây (timeout).")
    except requests.ConnectionError as e:
        raise DataLoadError(f"Không kết nối được tới máy chủ (mất mạng / sai URL): {e}")
    except requests.HTTPError as e:
        raise DataLoadError(f"Máy chủ trả về mã lỗi HTTP {e.response.status_code}.")

    try:
        data = response.json()
    except ValueError:
        raise DataLoadError(
            "Phản hồi không phải JSON - thường do Web App chưa deploy với quyền 'Anyone' "
            f"hoặc URL sai. 200 ký tự đầu: {response.text[:200]!r}"
        )
    if isinstance(data, dict) and "error" in data:
        raise DataLoadError(f"Apps Script báo lỗi: {data['error']}")
    if not isinstance(data, list):
        raise DataLoadError(f"JSON không phải danh sách bản ghi (nhận được kiểu {type(data).__name__}).")

    df = pd.DataFrame(data)

    # Parse thời gian an toàn
    if 'ThoiGian' in df.columns:
        df['ThoiGian'] = pd.to_datetime(df['ThoiGian'], errors='coerce')
    else:
        df['ThoiGian'] = pd.date_range(end=datetime.now(), periods=len(df), freq='10min')

    # Làm sạch các cột số
    for col in ['DienAp', 'DongDien', 'SanLuong', 'GocNghieng']:
        if col in df.columns:
            df[col] = df[col].apply(clean_numeric)
        else:
            df[col] = 0.0

    if 'TinhTrang' not in df.columns:
        df['TinhTrang'] = "Bình thường"

    # Ánh xạ 2 cột mới (thời gian sạc, trạng thái đèn) theo tên cột linh hoạt
    norm_map = {_norm(c): c for c in df.columns}
    for std_name, aliases in COL_ALIASES.items():
        src = next((norm_map[a] for a in aliases if a in norm_map), None)
        df[std_name] = df[src] if src is not None else None

    return df


def load_data():
    """Trả về (df, lỗi). Không nuốt lỗi: luôn cho biết nguyên nhân."""
    try:
        return _fetch_data(), None
    except DataLoadError as e:
        logging.warning("load_data: %s", e)
        return pd.DataFrame(), str(e)
    except Exception as e:  # lỗi ngoài dự kiến (bug xử lý dữ liệu...) -> in traceback ra terminal
        logging.exception("load_data gặp lỗi không mong đợi")
        return pd.DataFrame(), f"Lỗi không mong đợi khi xử lý dữ liệu: {type(e).__name__}: {e}"


# ================= PHAO MINH HỌA GÓC NGHIÊNG (SVG) =================
def buoy_svg(angle: float, state_color: str) -> str:
    a = max(-60.0, min(60.0, angle))
    return html(f"""
    <svg viewBox="0 0 200 200" width="190" height="190" role="img" aria-label="Phao nghiêng {angle:.1f} độ">
      <line x1="6" y1="112" x2="194" y2="112" stroke="{C_MUTED}" stroke-width="1" stroke-dasharray="3 5" opacity="0.5"/>
      <g transform="rotate({a:.1f} 100 112)">
        <line x1="100" y1="44" x2="100" y2="20" stroke="{C_MUTED}" stroke-width="3" stroke-linecap="round"/>
        <circle cx="100" cy="16" r="7" fill="{state_color}"/>
        <rect x="78" y="42" width="44" height="130" rx="20" fill="#ff7a3d"/>
        <rect x="78" y="78" width="44" height="16" fill="#fff4e8"/>
        <rect x="78" y="126" width="44" height="16" fill="#fff4e8" opacity="0.9"/>
      </g>
      <rect x="0" y="112" width="200" height="88" fill="{C_WATER}" opacity="{C_WATER_OP}"/>
      <path d="M0 112 Q 25 104 50 112 T 100 112 T 150 112 T 200 112" fill="none" stroke="{C_VOLT}" stroke-width="2" opacity="0.9"/>
    </svg>
    """)


# ================= THANH TIÊU ĐỀ & CHUYỂN ĐỔI GIAO DIỆN =================
col_brand, col_theme_btn = st.columns([78, 22], vertical_alignment="center")

with col_brand:
    st.markdown(html(f"""
    <div class="brand">
        <div class="brand-logo">
            <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="{C_VOLT}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M2 8c2.5 0 2.5-2 5-2s2.5 2 5 2 2.5-2 5-2 2.5 2 5 2"/>
                <path d="M2 14c2.5 0 2.5-2 5-2s2.5 2 5 2 2.5-2 5-2 2.5 2 5 2"/>
                <path d="M2 20c2.5 0 2.5-2 5-2s2.5 2 5 2 2.5-2 5-2 2.5 2 5 2"/>
            </svg>
        </div>
        <div>
            <h1>TRUNG TÂM ĐIỀU HÀNH TRẠM THU NĂNG LƯỢNG HYBRID (GIÓ - SÓNG BIỂN) TÍCH HỢP AIOT CẤP ĐIỆN CHO THIẾT BỊ HÀNG HẢI TẠI VÙNG BIỂN ĐẢO VIỆT NAM</h1>
            <p>Hệ thống phao cứu sinh và hàng hải năng lượng sóng thông minh</p>
        </div>
    </div>
    """), unsafe_allow_html=True)

with col_theme_btn:
    btn_label = "☀️ Giao diện sáng" if is_dark else "🌙 Giao diện tối"
    if st.button(btn_label, key="btn_theme_toggle", use_container_width=True):
        st.session_state.theme = "light" if is_dark else "dark"
        st.rerun()


# ================= LIVE METRICS TELEMETRY (TỰ ĐỘNG CẬP NHẬT REALTIME) =================
@st.fragment(run_every=4)
def render_header_and_metrics():
    df, err = load_data()
    now_date = datetime.now().strftime("%d/%m/%Y")
    now_time = datetime.now().strftime("%H:%M:%S")

    st.markdown(html(f"""
    <div class="topbar-status">
        <span class="clock">Cập nhật lúc <b>{now_time}</b> ngày {now_date}</span>
        <span class="live"><i></i>Đang truyền dữ liệu</span>
    </div>
    """), unsafe_allow_html=True)

    if err:
        st.error(f"⚠️ Không tải được dữ liệu từ Google Sheets.\n\n**Nguyên nhân:** {err}")
        return
    if df.empty:
        st.info("Google Sheets chưa có dòng dữ liệu nào.")
        return

    latest = df.iloc[-1]
    dien_ap = float(latest['DienAp'])
    dong_dien = float(latest['DongDien'])
    san_luong = float(latest['SanLuong'])
    goc_nghieng = float(latest['GocNghieng'])
    tinh_trang = str(latest['TinhTrang'])
    charge_txt = fmt_charge_time(latest['ThoiGianSac'])

    is_alert = ("Nguy" in tinh_trang) or ("Canh_Bao" in tinh_trang) or (goc_nghieng > 35) or (goc_nghieng < -35)

    # Interactive Focus Bento Grid (xem bento.py)
    render_bento(
        build_bento_data(latest, is_alert, charge_txt),
        dict(bg=C_BG, panel=C_PANEL, line=C_LINE, text=C_TEXT, muted=C_MUTED, volt=C_VOLT,
             energy=C_ENERGY, ok=C_OK, alert=C_ALERT, water=C_WATER, wop=C_WATER_OP,
             shadow=C_CARD_SHADOW),
    )


render_header_and_metrics()


# ================= ĐỒNG HỒ ĐO TỨC THỜI (PLOTLY GAUGE) =================
def make_gauge(
    title: str,
    value: float,
    vmax: float,
    suffix: str,
    steps: list,
    bar_color: str,
    valueformat: str = ".1f",
    dtick: float | None = None,
) -> go.Figure:
    font_color = "#f8fafc" if is_dark else C_TEXT
    gauge_bg = "rgba(15, 23, 42, 0.45)" if is_dark else "rgba(226, 232, 240, 0.55)"
    axis_cfg = dict(
        range=[0, vmax],
        tickwidth=1,
        tickcolor=C_MUTED,
        tickfont=dict(color=C_MUTED, size=11),
    )
    if dtick is not None:
        axis_cfg["dtick"] = dtick

    fig = go.Figure(
        go.Indicator(
            mode="gauge+number",
            value=value,
            title={"text": title, "font": {"size": 14, "color": font_color}},
            number={
                "suffix": suffix,
                "valueformat": valueformat,
                "font": {"size": 28, "color": font_color},
            },
            gauge={
                "axis": axis_cfg,
                "bar": {"color": bar_color, "thickness": 0.28},
                "bgcolor": gauge_bg,
                "borderwidth": 1,
                "bordercolor": C_LINE,
                "steps": steps,
            },
        )
    )
    fig.update_layout(
        height=230,
        margin=dict(l=18, r=18, t=44, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Be Vietnam Pro, -apple-system, Segoe UI, sans-serif", "color": font_color},
    )
    return fig


# --- CHIA 2 CỘT: 68% ĐỒNG HỒ THÔNG SỐ - 32% CHATBOT AI ---
col_chart, col_ai = st.columns([68, 32], gap="medium")

with col_chart:
    @st.fragment(run_every=15)
    def render_live_chart():
        df, _ = load_data()  # lỗi đã được hiển thị ở phần đầu trang
        with st.container(key="chart_panel"):
            st.markdown(html("""
            <div class="panel-head"><h3>Thông số vận hành tức thời</h3></div>
            <p class="panel-desc">Giá trị cảm biến cập nhật mới nhất từ phao E-PO</p>
            """), unsafe_allow_html=True)

            if not df.empty:
                latest = df.iloc[-1]
                dien_ap = float(latest["DienAp"])
                goc_nghieng = abs(float(latest["GocNghieng"]))
                muc_pin = float(battery_pct(dien_ap))

                # Màu kim/thanh đo theo ngưỡng thực tế
                volt_bar = (
                    "#ef4444" if (dien_ap < 10 or dien_ap > 18)
                    else "#eab308" if (dien_ap < 12 or dien_ap > 16)
                    else "#38bdf8"
                )
                tilt_bar = "#22c55e" if goc_nghieng <= 15 else "#eab308" if goc_nghieng <= 30 else "#ef4444"
                batt_bar = "#ef4444" if muc_pin < 25 else "#eab308" if muc_pin < 60 else "#22c55e"

                fig_volt = make_gauge(
                    title="Điện áp đầu vào (V)",
                    value=dien_ap,
                    vmax=20,
                    suffix=" V",
                    valueformat=".2f",
                    dtick=4,
                    bar_color=volt_bar,
                    steps=[
                        {"range": [0, 10], "color": "rgba(239, 68, 68, 0.30)"},
                        {"range": [10, 12], "color": "rgba(234, 179, 8, 0.30)"},
                        {"range": [12, 16], "color": "rgba(56, 189, 248, 0.32)"},
                        {"range": [16, 18], "color": "rgba(234, 179, 8, 0.30)"},
                        {"range": [18, 20], "color": "rgba(239, 68, 68, 0.30)"},
                    ],
                )
                fig_tilt = make_gauge(
                    title="Góc nghiêng phao (°)",
                    value=goc_nghieng,
                    vmax=45,
                    suffix="°",
                    valueformat=".1f",
                    dtick=15,
                    bar_color=tilt_bar,
                    steps=[
                        {"range": [0, 15], "color": "rgba(34, 197, 94, 0.30)"},
                        {"range": [15, 30], "color": "rgba(234, 179, 8, 0.30)"},
                        {"range": [30, 45], "color": "rgba(239, 68, 68, 0.32)"},
                    ],
                )
                fig_batt = make_gauge(
                    title="Mức pin ước tính (%)",
                    value=muc_pin,
                    vmax=100,
                    suffix="%",
                    valueformat=".0f",
                    dtick=25,
                    bar_color=batt_bar,
                    steps=[
                        {"range": [0, 25], "color": "rgba(239, 68, 68, 0.30)"},
                        {"range": [25, 60], "color": "rgba(234, 179, 8, 0.30)"},
                        {"range": [60, 100], "color": "rgba(34, 197, 94, 0.30)"},
                    ],
                )

                plotly_cfg = {"displayModeBar": False}
                g1, g2, g3 = st.columns(3)
                with g1:
                    st.plotly_chart(fig_volt, width="stretch", config=plotly_cfg)
                with g2:
                    st.plotly_chart(fig_tilt, width="stretch", config=plotly_cfg)
                with g3:
                    st.plotly_chart(fig_batt, width="stretch", config=plotly_cfg)

    render_live_chart()

with col_ai:
    with st.container(key="chat_panel"):
        st.markdown(html(f"""
        <div class="panel-head">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="{C_VOLT}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
            <h3>Trợ lý AI hàng hải</h3>
        </div>
        <p class="panel-desc">Trợ lý đọc số liệu thực tế từ phao để tư vấn an toàn cho ngư dân và tàu cứu hộ.</p>
        """), unsafe_allow_html=True)

        # Khung lưu lịch sử chat
        if "messages" not in st.session_state:
            st.session_state.messages = [
                {"role": "assistant", "content": "Xin chào! Tôi là trợ lý AI giám sát phao E-PO. Bạn cần kiểm tra tình trạng phao hay tư vấn an toàn hàng hải?"}
            ]

        chat_container = st.container(height=400, border=False)
        with chat_container:
            for message in st.session_state.messages:
                if not str(message.get("content") or "").strip():
                    continue  # không vẽ bong bóng rỗng
                with st.chat_message(message["role"]):
                    st.markdown(message["content"])

        # Ô nhập tin nhắn
        if user_query := st.chat_input("Đặt câu hỏi: 'Phao có an toàn không?', 'Pin còn dùng được bao lâu?'"):
            st.session_state.messages.append({"role": "user", "content": user_query})
            with chat_container:
                with st.chat_message("user"):
                    st.markdown(user_query)

                # Lấy số liệu mới nhất cung cấp cho AI
                df_cur, _ = load_data()
                if not df_cur.empty:
                    cur_latest = df_cur.iloc[-1]
                    da = float(cur_latest['DienAp'])
                    dd = float(cur_latest['DongDien'])
                    sl = float(cur_latest['SanLuong'])
                    gn = float(cur_latest['GocNghieng'])
                    tt = str(cur_latest['TinhTrang'])
                    tg_sac = fmt_charge_time(cur_latest['ThoiGianSac'])
                    den = light_info(cur_latest['TrangThaiDen'])[1]
                else:
                    da, dd, sl, gn, tt = 0.0, 0.0, 0.0, 0.0, "Bình thường"
                    tg_sac, den = "--", "Không có dữ liệu"

                # PROMPT Ép dữ liệu thực tế cho Gemini
                system_prompt = f"""
                Bạn là một trợ lý AI thông minh chuyên giám sát hệ thống phao cứu sinh hàng hải E-PO. 
                Dưới đây là thông số kỹ thuật mới nhất của phao được cập nhật theo thời gian thực:
                - Điện áp đầu vào: {da:.2f} V
                - Dòng nạp tuabin sóng: {dd:.2f} A
                - Tổng sản lượng điện: {sl:.4f} Wh
                - Góc nghiêng hiện tại của phao: {gn:.1f} độ
                - Trạng thái cảnh báo: {tt}
                - Thời gian sạc: {tg_sac}
                - Trạng thái đèn tín hiệu: {den}
                
                Dựa vào các số liệu trên, hãy trả lời câu hỏi của ngư dân hoặc đội cứu nạn cứu hộ:
                "{user_query}"
                
                Yêu cầu:
                1. Trả lời bằng tiếng Việt, ngắn gọn (dưới 4 câu), giọng điệu chuyên nghiệp, trấn an và hướng dẫn an toàn nếu góc nghiêng quá lớn (>30 độ) hoặc điện áp quá yếu (<11V).
                2. Nêu số liệu cụ thể khi trả lời để người dùng dễ nắm bắt.
                """

                with st.chat_message("assistant"):
                    bot_reply = ""
                    errors = []      # chi tiết kỹ thuật -> chỉ log ra terminal
                    reasons = []     # lý do ngắn gọn (không có tên model) -> hiển thị nếu thất bại

                    if not GEMINI_API_KEY:
                        reasons.append("Chưa cấu hình GEMINI_API_KEY (mở .streamlit/secrets.toml và dán key vào).")
                    else:
                        # Model đã chạy tốt ở lần trước được thử đầu tiên -> không phải chờ timeout lại
                        sticky = st.session_state.get("ai_model")
                        models = candidate_models()
                        if sticky:
                            models = [sticky] + [m for m in models if m != sticky]

                        for mod_name in models:
                            try:
                                with st.spinner("Đang phân tích dữ liệu phao..."):
                                    first, rest = open_gemini_stream(mod_name, system_prompt)
                            except Exception as e:
                                msg, fatal = describe_ai_error(mod_name, e)
                                logger.warning("Gemini lỗi - %s", msg)
                                errors.append(msg)
                                reason = msg.split(": ", 1)[-1]
                                if reason not in reasons:
                                    reasons.append(reason)
                                if mod_name == sticky:
                                    st.session_state.pop("ai_model", None)  # model đã lưu hết tốt
                                if fatal:
                                    break  # key sai: đổi model cũng vô ích
                                continue
                            if mod_name != sticky:
                                logger.info("Chuyển sang dùng model `%s` cho các câu hỏi tiếp theo", mod_name)
                            st.session_state.ai_model = mod_name
                            out = st.write_stream(stream_text(first, rest, mod_name, errors))
                            bot_reply = (out if isinstance(out, str) else "".join(map(str, out or []))).strip()
                            logger.info("Trả lời bằng model `%s` (%d ký tự)", mod_name, len(bot_reply))
                            break

                    if bot_reply:
                        # Lưu đầy đủ câu trả lời vào lịch sử (chỉ khi có chữ)
                        st.session_state.messages.append({"role": "assistant", "content": bot_reply})
                    else:
                        logger.error("Trợ lý AI thất bại: %s", "; ".join(errors) or "; ".join(reasons))
                        st.error(
                            "⚠️ Trợ lý AI tạm thời không trả lời được, vui lòng thử lại sau.\n\n"
                            + "\n".join(f"- {r}" for r in reasons)
                        )
                        # Không lưu thông báo lỗi / chuỗi rỗng vào lịch sử chat
