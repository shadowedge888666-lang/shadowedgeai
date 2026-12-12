import os
import re
import json
import time
import uuid
import base64
import hashlib
import tempfile
from io import BytesIO
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import pandas as pd
from pypdf import PdfReader
import streamlit as st
import streamlit.components.v1 as components

from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from email.mime.text import MIMEText


# ==============================================================================
# 0. 原子寫入工具（.tmp + os.replace 防並發損毀）與 Secrets JSON 還原
# ==============================================================================
def atomic_write_text(target_path: Path, content: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target_path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def atomic_write_json(target_path: Path, data: dict | list) -> None:
    atomic_write_text(target_path, json.dumps(data, ensure_ascii=False, indent=2))


def atomic_write_bytes(target_path: Path, raw_bytes: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target_path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def get_config_value(key: str, default: str = "") -> str:
    env_val = os.getenv(key, "").strip()
    if env_val:
        return env_val
    try:
        if key in st.secrets:
            raw = st.secrets[key]
            if isinstance(raw, str):
                return raw.strip()
            return json.dumps(raw, ensure_ascii=False)
    except Exception:
        pass
    return default


def materialize_json_secret(secret_key: str, default_path: str, runtime_name: str) -> str:
    content = get_config_value(secret_key, "")
    if content:
        out_path = Path(tempfile.gettempdir()) / "shadowedge_runtime_secrets" / runtime_name
        atomic_write_text(out_path, content)
        return str(out_path)
    return default_path


# ==============================================================================
# 1. 影鋒設計（ShadowEdge Design）品牌與系統設定區
# ==============================================================================
BRAND_CONFIG = {
    "company_name": "SHADOWEDGE DESIGN",
    "company_zh": "影鋒設計",
    "tagline": "黑灰白極簡美學 · 企業文宣與高質感網頁設計內部 AI 工作台",
    "official_email": "shadowedge888666@gmail.com",
    "instagram": "@shadowedge_design",
    "bg_primary": "#09090B",
    "bg_secondary": "#121215",
    "bg_card": "#18181B",
    "text_primary": "#FAFAFA",
    "text_secondary": "#A1A1AA",
    "border_subtle": "rgba(255, 255, 255, 0.12)",
    "accent_white": "#FFFFFF",
}

# 白名單成員與職稱對照表（請將實際員工 Google 信箱填入此字典，不在名單內一律拒絕登入）
MEMBER_PROFILES: Dict[str, Dict[str, str]] = {
    "yoshilee20130215@gmail.com": {
        "name": "yoshilee",
        "title_en": "EXPERT DESIGNER",
        "title_zh": "專業視覺設計師",
        "focus": "專精視覺美學與細節打磨，掌控高難度視覺呈現與交付品質。",
    },
    "st6481303@gmail.com": {
        "name": "Kimmy",
        "title_en": "DESIGN SUPERVISOR",
        "title_zh": "設計主管",
        "focus": "統籌專案風格與進度，嚴格把關視覺標準與驗收節點。",
    },
    "st6481224@go.edu.tw": {
        "name": "Lizzy",
        "title_en": "DESIGN DIRECTOR",
        "title_zh": "設計總監",
        "focus": "引領品牌視覺核心與前瞻策略，奠定企業識別高度。",
    },
    "shadowedge888666@gmail.com": {
        "name": "ShadowEdge Admin",
        "title_en": "OFFICIAL WORKSPACE",
        "title_zh": "官方管理帳號",
        "focus": "品牌統籌與商務對外聯繫。",
    },
}

# 持久化儲存目錄與憑證設定（支援 Secrets 還原 + 本機快取 + Google Drive 雲端同步）
DATA_ROOT = Path(get_config_value("DATA_ROOT", "./shadowedge_data"))
HISTORY_DIR = DATA_ROOT / "chat_histories"
KB_DIR = DATA_ROOT / "company_kb"
IMAGE_DIR = DATA_ROOT / "generated_images"
QUOTA_FILE = DATA_ROOT / "daily_image_quota.json"

CLIENT_SECRETS_FILE = materialize_json_secret(
    "GOOGLE_CLIENT_SECRETS_JSON",
    get_config_value("GOOGLE_CLIENT_SECRETS", "client_secrets.json"),
    "client_secrets.json",
)
COMPANY_TOKEN_FILE = Path(
    materialize_json_secret(
        "COMPANY_TOKEN_JSON",
        get_config_value("COMPANY_TOKEN_FILE", str(DATA_ROOT / "company_token.json")),
        "company_token.json",
    )
)
REDIRECT_URI = get_config_value("OAUTH_REDIRECT_URI", "http://localhost:8501")

DRIVE_STORAGE_FOLDER_ID = (
    get_config_value("DRIVE_STORAGE_FOLDER_ID", "").strip()
    or get_config_value("KB_DRIVE_FOLDER_ID", "").strip()
)
KB_DRIVE_FOLDER_ID = get_config_value("KB_DRIVE_FOLDER_ID", "").strip()

# 免費額度控管參數
MAX_HISTORY_MESSAGES = 19
DAILY_FREE_IMAGE_LIMIT = int(get_config_value("DAILY_FREE_IMAGE_LIMIT", "3"))
TEXT_MODEL_ID = "gemini-3.5-flash-lite"
IMAGE_MODEL_ID = "gemini-2.5-flash-image"

# Google OAuth 權限範圍
USER_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/calendar",
]
COMPANY_SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
]

for folder in (DATA_ROOT, HISTORY_DIR, KB_DIR, IMAGE_DIR):
    folder.mkdir(parents=True, exist_ok=True)


# ==============================================================================
# 2. 內建《影鋒設計品牌白皮書》核心知識憲章
# ==============================================================================
SHADOWEDGE_WHITEPAPER_KB = """
【影鋒設計 ShadowEdge Design 品牌白皮書與內部 SOP】
1. 品牌定位與美學：
   - 專注高端企業文宣與高質感網頁設計，以「黑灰白高對比極簡美學」與「實效轉換 UX」為核心。
   - 交付模式：純數位資產交付，不綁定網域與主機代管，也不涉足實體印刷。提供免費無痛上線引導（協助部署至客戶名下的 Vercel、Netlify 或自有空間，帳號密碼 100% 歸客戶所有）。
   - Canva 匯入建議：優先使用 PDF 或 SVG，匯出前將字型轉外框或確認相容性以防跑版。

2. 核心團隊與職責：
   - yoshilee（EXPERT DESIGNER / 資深視覺設計師）：專精視覺美學與細節打磨，掌控高難度視覺呈現與交付品質。
   - Kimmy（DESIGN SUPERVISOR / 設計主管）：統籌專案風格與進度，嚴格把關視覺標準與驗收節點。
   - Lizzy（DESIGN DIRECTOR / 設計總監）：引領品牌視覺核心與前瞻策略，奠定企業識別高度。

3. 全站統一定價（皆為未稅淨價，標準方案含 3 次免費微調）：
   - 一站式品牌全包啟動包：NT$ 39,800（原價 NT$ 45,000），整合 Logo + 形象官網 + 數位型錄。
   - 高質感企業形象官網：NT$ 25,000 起（~80,000+），+14 工作天起算，純前端高互動展示（不含複雜會員、購物車或資料庫金流後台；若有自行更新消息需求可另洽無頭 CMS 串接加購）。
   - 品牌識別與 Logo：NT$ 12,000 起（~25,000），+7 工作天起算，提供 2-3 款原創提案、3 次細節微調、VI 規範手冊，交付 AI/EPS/SVG 向量原始檔與去背 PNG（符合商標註冊規範）。
   - 企業文宣與數位型錄：NT$ 8,000 起，+7 工作天起算，基本 3 頁，超出每頁加收 NT$ 1,500，交付高解析閱讀版 PDF 與印刷出血版 PDF。
   - 商業簡報（Pitch Deck）視覺精修：NT$ 4,500 起，基本 10 頁，製作週期 3-5 天。
   - 大型專案通道：10 頁以上深度型錄、多頁面大型專案或政府採購法規標案另行客製報價。

4. 微服務加值模組：
   - 多語言國際版架構（中/英/日）：+NT$ 6,000 / +5 天（不含專業商業翻譯費用，需客戶提供各語系定稿文案）。
   - SEO 基礎架構優化：+NT$ 4,000 / +3 天（含 Meta 標籤、Sitemap 生成與 Google Search Console 提交，需客戶自備自有網域）。
   - 商業圖庫授權與行銷文案潤飾包：+NT$ 5,000 / +3 天。
   - 急件優先排程費：+20% ~ 30% 總金額（依檔期與專案規模確認）。

5. 商務流程、保固與隱私條款：
   - 付款比例：簽約啟動支付 50% 訂金，驗收交付前支付 50% 尾款；提供正式商業報價單與專案合約（未稅淨價，可配合勞務報酬單流程）。
   - 起算與微調規則：製作天數自「收到 50% 訂金」且「客戶提供完整圖文素材並完成需求對焦」後正式起算。3 次免費微調指既定方向下的文字、色彩與版面細節修正（整頁重做、新增頁面或更換風格方向需另行估價）。
   - 售後保固：專案上線後享有「30 天免費程式除錯（Bug Fix）保固」；數月後小幅修改採「單次按需修改（Pay-as-you-go）」，不綁定昂貴年度維護合約。
   - 反 AI 訓練隱私與智慧財產權：拒絕使用未經授權之 AI 拼貼圖庫，絕不將客戶任何未公開商業資料輸入公開 AI 模型訓練；採用可商用開源字體（如思源黑體/宋體）或引導採購專屬字庫授權；若因本工作室原因導致侵權糾紛，影鋒設計承擔一切法律與實質賠償責任。
   - 官方聯繫：shadowedge888666@gmail.com | IG: @shadowedge_design
"""


# ==============================================================================
# 3. 身分驗證與 Google Drive 雲端儲存層
# ==============================================================================
def is_authorized_user(email: Optional[str]) -> bool:
    if not email:
        return False
    return email.strip().lower() in MEMBER_PROFILES


def get_member_profile(email: str) -> Dict[str, str]:
    clean = email.strip().lower()
    if clean not in MEMBER_PROFILES:
        raise PermissionError("未授權的 Google 帳號，拒絕存取。")
    profile = MEMBER_PROFILES[clean].copy()
    profile["email"] = clean
    return profile


def _guess_mime_type(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    mapping = {
        ".json": "application/json",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".pdf": "application/pdf",
        ".csv": "text/csv",
        ".md": "text/markdown",
        ".txt": "text/plain",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xls": "application/vnd.ms-excel",
    }
    return mapping.get(ext, "application/octet-stream")


def _get_drive_service():
    creds = get_company_credentials()
    if not creds:
        return None
    try:
        return build("drive", "v3", credentials=creds)
    except Exception:
        return None


def _ensure_drive_root_folder(drive_svc) -> Optional[str]:
    if DRIVE_STORAGE_FOLDER_ID:
        return DRIVE_STORAGE_FOLDER_ID
    if "se_drive_root_id" in st.session_state and st.session_state["se_drive_root_id"]:
        return st.session_state["se_drive_root_id"]
    try:
        folder_name = "ShadowEdge_Cloud_Storage"
        q = (
            f"name = '{folder_name}' and mimeType = 'application/vnd.google-apps.folder' "
            "and trashed = false"
        )
        res = drive_svc.files().list(q=q, pageSize=1, fields="files(id, name)").execute()
        files = res.get("files", [])
        if files:
            fid = files[0]["id"]
            st.session_state["se_drive_root_id"] = fid
            return fid
        created = (
            drive_svc.files()
            .create(
                body={"name": folder_name, "mimeType": "application/vnd.google-apps.folder"},
                fields="id",
            )
            .execute()
        )
        fid = created.get("id")
        st.session_state["se_drive_root_id"] = fid
        return fid
    except Exception:
        return None


def _ensure_drive_subfolder(drive_svc, parent_id: str, subfolder_name: str) -> Optional[str]:
    cache_key = f"se_drive_sub_{parent_id}_{subfolder_name}"
    if cache_key in st.session_state and st.session_state[cache_key]:
        return st.session_state[cache_key]
    try:
        q = (
            f"name = '{subfolder_name}' and '{parent_id}' in parents "
            "and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        )
        res = drive_svc.files().list(q=q, pageSize=1, fields="files(id)").execute()
        files = res.get("files", [])
        if files:
            sid = files[0]["id"]
            st.session_state[cache_key] = sid
            return sid
        created = (
            drive_svc.files()
            .create(
                body={
                    "name": subfolder_name,
                    "mimeType": "application/vnd.google-apps.folder",
                    "parents": [parent_id],
                },
                fields="id",
            )
            .execute()
        )
        sid = created.get("id")
        st.session_state[cache_key] = sid
        return sid
    except Exception:
        return None


def drive_upsert_bytes(subfolder: str, filename: str, raw_bytes: bytes) -> Tuple[bool, str]:
    drive_svc = _get_drive_service()
    if not drive_svc:
        return False, "尚未取得公司官方帳號 Drive 授權"
    try:
        root_id = _ensure_drive_root_folder(drive_svc)
        if not root_id:
            return False, "無法建立或存取雲端儲存根目錄"
        target_folder_id = _ensure_drive_subfolder(drive_svc, root_id, subfolder) or root_id

        safe_name = filename.replace("'", "\\'")
        q = (
            f"name = '{safe_name}' and '{target_folder_id}' in parents "
            "and mimeType != 'application/vnd.google-apps.folder' and trashed = false"
        )
        existing = drive_svc.files().list(q=q, pageSize=5, fields="files(id)").execute().get("files", [])
        media = MediaIoBaseUpload(
            BytesIO(raw_bytes), mimetype=_guess_mime_type(filename), resumable=False
        )
        if existing:
            file_id = existing[0]["id"]
            drive_svc.files().update(fileId=file_id, media_body=media).execute()
            for dup in existing[1:]:
                try:
                    drive_svc.files().delete(fileId=dup["id"]).execute()
                except Exception:
                    pass
        else:
            drive_svc.files().create(
                body={"name": filename, "parents": [target_folder_id]},
                media_body=media,
                fields="id",
            ).execute()
        return True, "已同步至 Google Drive"
    except Exception as e:
        return False, f"Drive 上傳失敗：{e}"


def drive_download_bytes(subfolder: str, filename: str) -> Optional[bytes]:
    drive_svc = _get_drive_service()
    if not drive_svc:
        return None
    try:
        root_id = _ensure_drive_root_folder(drive_svc)
        if not root_id:
            return None
        target_folder_id = _ensure_drive_subfolder(drive_svc, root_id, subfolder) or root_id
        safe_name = filename.replace("'", "\\'")
        q = (
            f"name = '{safe_name}' and '{target_folder_id}' in parents "
            "and mimeType != 'application/vnd.google-apps.folder' and trashed = false"
        )
        files = (
            drive_svc.files()
            .list(q=q, pageSize=1, fields="files(id, modifiedTime)", orderBy="modifiedTime desc")
            .execute()
            .get("files", [])
        )
        if not files:
            return None
        content = drive_svc.files().get_media(fileId=files[0]["id"]).execute()
        return content if isinstance(content, bytes) else bytes(content)
    except Exception:
        return None


def drive_list_files(subfolder: str) -> List[Dict]:
    drive_svc = _get_drive_service()
    if not drive_svc:
        return []
    try:
        root_id = _ensure_drive_root_folder(drive_svc)
        if not root_id:
            return []
        target_folder_id = _ensure_drive_subfolder(drive_svc, root_id, subfolder) or root_id
        q = (
            f"'{target_folder_id}' in parents "
            "and mimeType != 'application/vnd.google-apps.folder' and trashed = false"
        )
        res = (
            drive_svc.files()
            .list(
                q=q,
                pageSize=50,
                fields="files(id, name, mimeType, modifiedTime, webViewLink)",
                orderBy="modifiedTime desc",
            )
            .execute()
        )
        return res.get("files", [])
    except Exception:
        return []


def _history_filename_for(email: str) -> str:
    safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", email.strip().lower())
    return f"{safe_name}.json"


def _history_path_for(email: str) -> Path:
    return HISTORY_DIR / _history_filename_for(email)


def load_user_history(email: str) -> List[Dict]:
    if not is_authorized_user(email):
        return []
    fname = _history_filename_for(email)
    local_path = _history_path_for(email)

    cloud_bytes = drive_download_bytes("chat_histories", fname)
    if cloud_bytes:
        try:
            data = json.loads(cloud_bytes.decode("utf-8"))
            if isinstance(data, list):
                trimmed = data[-MAX_HISTORY_MESSAGES:]
                atomic_write_json(local_path, trimmed)
                return trimmed
        except Exception:
            pass

    if not local_path.exists():
        return []
    try:
        data = json.loads(local_path.read_text(encoding="utf-8"))
        return data[-MAX_HISTORY_MESSAGES:] if isinstance(data, list) else []
    except Exception:
        return []


def save_user_history(email: str, messages: List[Dict]) -> None:
    if not is_authorized_user(email):
        return
    trimmed = messages[-MAX_HISTORY_MESSAGES:]
    local_path = _history_path_for(email)
    atomic_write_json(local_path, trimmed)
    raw = json.dumps(trimmed, ensure_ascii=False, indent=2).encode("utf-8")
    drive_upsert_bytes("chat_histories", _history_filename_for(email), raw)


def get_today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _load_quota_data() -> dict:
    cloud_bytes = drive_download_bytes("quota", "daily_image_quota.json")
    if cloud_bytes:
        try:
            data = json.loads(cloud_bytes.decode("utf-8"))
            if isinstance(data, dict):
                atomic_write_json(QUOTA_FILE, data)
                return data
        except Exception:
            pass
    if QUOTA_FILE.exists():
        try:
            return json.loads(QUOTA_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def get_user_daily_image_usage(email: str) -> int:
    data = _load_quota_data()
    return int(data.get(get_today_str(), {}).get(email.lower(), 0))


def increment_user_daily_image_usage(email: str) -> int:
    today = get_today_str()
    data = _load_quota_data()
    day_bucket = data.get(today, {})
    new_count = int(day_bucket.get(email.lower(), 0)) + 1
    day_bucket[email.lower()] = new_count
    recent_days = sorted(data.keys())[-6:]
    cleaned = {k: data[k] for k in recent_days if k != today}
    cleaned[today] = day_bucket
    atomic_write_json(QUOTA_FILE, cleaned)
    drive_upsert_bytes(
        "quota",
        "daily_image_quota.json",
        json.dumps(cleaned, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    return new_count


def save_generated_image_to_storage(fname: str, img_bytes: bytes) -> Tuple[Path, bool, str]:
    out_path = IMAGE_DIR / fname
    atomic_write_bytes(out_path, img_bytes)
    ok, msg = drive_upsert_bytes("generated_images", fname, img_bytes)
    return out_path, ok, msg


def load_generated_image_bytes(img_info: Dict) -> Optional[bytes]:
    local_path = Path(img_info.get("path", ""))
    if local_path.exists():
        try:
            return local_path.read_bytes()
        except Exception:
            pass
    fname = img_info.get("filename") or local_path.name
    if fname:
        cloud_bytes = drive_download_bytes("generated_images", fname)
        if cloud_bytes:
            try:
                atomic_write_bytes(IMAGE_DIR / fname, cloud_bytes)
            except Exception:
                pass
            return cloud_bytes
    return None


def upload_kb_file_to_storage(filename: str, raw_bytes: bytes) -> Tuple[bool, str]:
    dest = KB_DIR / filename
    atomic_write_bytes(dest, raw_bytes)
    return drive_upsert_bytes("company_kb", filename, raw_bytes)


def get_all_kb_entries() -> List[Tuple[str, bytes, str]]:
    entries: Dict[str, Tuple[bytes, str]] = {}
    for file_path in sorted(KB_DIR.glob("*")):
        if file_path.is_file() and file_path.suffix != ".tmp":
            entries[file_path.name] = (file_path.read_bytes(), "本地/快取")

    for f in drive_list_files("company_kb"):
        fname = f.get("name", "")
        if not fname:
            continue
        if fname not in entries:
            raw = drive_download_bytes("company_kb", fname)
            if raw is not None:
                try:
                    atomic_write_bytes(KB_DIR / fname, raw)
                except Exception:
                    pass
                entries[fname] = (raw, "Google Drive")
        else:
            entries[fname] = (entries[fname][0], "Google Drive + 本地")

    return [(name, raw, src) for name, (raw, src) in sorted(entries.items())]


# ==============================================================================
# 4. 雙重知識庫檢索（白皮書 + 雲端/本機 company_kb）
# ==============================================================================
def extract_text_from_bytes(filename: str, raw: bytes) -> str:
    ext = Path(filename).suffix.lower()
    try:
        if ext == ".pdf":
            reader = PdfReader(BytesIO(raw))
            pages = [p.extract_text() or "" for p in reader.pages[:20]]
            return "\n".join(pages)
        elif ext in (".xlsx", ".xls"):
            xl = pd.ExcelFile(BytesIO(raw))
            parts = []
            for sheet in xl.sheet_names[:5]:
                df = xl.parse(sheet).head(80)
                parts.append(f"[工作表: {sheet}]\n{df.to_csv(index=False)}")
            return "\n\n".join(parts)
        elif ext == ".csv":
            df = pd.read_csv(BytesIO(raw)).head(100)
            return df.to_csv(index=False)
        else:
            return raw.decode("utf-8", errors="replace")
    except Exception as e:
        return f"[檔案解析失敗 {filename}: {e}]"


def search_local_kb(query: str, max_chars: int = 3500) -> str:
    keywords = [w.lower() for w in re.split(r"[\s,，。？?！!、/]+", query) if len(w) >= 2]
    scored_chunks: List[Tuple[int, str]] = []

    for block in SHADOWEDGE_WHITEPAPER_KB.strip().split("\n\n"):
        score = sum(2 for kw in keywords if kw in block.lower())
        scored_chunks.append((score + 1, f"[白皮書] {block.strip()}"))

    for fname, raw_bytes, src in get_all_kb_entries():
        text = extract_text_from_bytes(fname, raw_bytes)
        for i in range(0, len(text), 900):
            chunk = text[i : i + 900].strip()
            if not chunk:
                continue
            score = sum(3 for kw in keywords if kw in chunk.lower())
            if score > 0 or not keywords:
                scored_chunks.append((score, f"[知識庫 ({src}): {fname}] {chunk}"))

    scored_chunks.sort(key=lambda x: x[0], reverse=True)
    result, total = [], 0
    for _, chunk in scored_chunks:
        if total + len(chunk) > max_chars:
            break
        result.append(chunk)
        total += len(chunk)
    return "\n\n---\n\n".join(result)


# ==============================================================================
# 5. 雙帳號 Google OAuth 驗證與服務連線（含 PKCE code_verifier 持久化）
# ==============================================================================
def get_company_credentials() -> Optional[Credentials]:
    token_raw = get_config_value("COMPANY_TOKEN_JSON", "")
    if not token_raw and not COMPANY_TOKEN_FILE.exists():
        st.sidebar.caption("診斷：未讀到 COMPANY_TOKEN_JSON，且本機無 company_token.json")
        return None
    try:
        creds = Credentials.from_authorized_user_file(str(COMPANY_TOKEN_FILE), COMPANY_SCOPES)
        if not creds:
            st.sidebar.caption("診斷：Credentials 物件為空")
            return None
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            atomic_write_text(COMPANY_TOKEN_FILE, creds.to_json())
        if not creds.valid:
            st.sidebar.caption(
                f"診斷：憑證無效（has_refresh={bool(creds.refresh_token)}）"
            )
            return None
        return creds
    except Exception as e:
        st.sidebar.caption(f"診斷例外：{e}")
        return None

def get_user_credentials() -> Optional[Credentials]:
    token_dict = st.session_state.get("user_token_dict")
    if not token_dict:
        return None
    try:
        creds = Credentials.from_authorized_user_info(token_dict, USER_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            st.session_state["user_token_dict"] = json.loads(creds.to_json())
        return creds if creds and creds.valid else None
    except Exception:
        return None


def build_user_oauth_flow() -> Flow:
    flow = Flow.from_client_secrets_file(
        CLIENT_SECRETS_FILE,
        scopes=USER_SCOPES,
        redirect_uri=REDIRECT_URI,
    )
    return flow


def _pkce_cache_path() -> Path:
    return DATA_ROOT / ".oauth_pkce_cache.json"


def _extract_code_verifier(flow: Flow) -> Optional[str]:
    verifier = getattr(flow, "code_verifier", None)
    if verifier:
        return verifier
    oauth2_session = getattr(flow, "oauth2session", None)
    client = getattr(oauth2_session, "_client", None)
    if client is not None:
        return getattr(client, "code_verifier", None) or getattr(client, "__dict__", {}).get("code_verifier")
    return None


def _apply_code_verifier(flow: Flow, verifier: str) -> None:
    flow.code_verifier = verifier
    oauth2_session = getattr(flow, "oauth2session", None)
    client = getattr(oauth2_session, "_client", None)
    if client is not None:
        try:
            setattr(client, "code_verifier", verifier)
        except Exception:
            pass


def _save_pkce_verifier(state: Optional[str], code_verifier: Optional[str]) -> None:
    if not state or not code_verifier:
        return
    try:
        cache_file = _pkce_cache_path()
        data = {}
        if cache_file.exists():
            data = json.loads(cache_file.read_text(encoding="utf-8"))
        key = hashlib.sha256(state.encode("utf-8")).hexdigest()
        data[key] = code_verifier
        atomic_write_json(cache_file, data)
    except Exception:
        pass


def _pop_pkce_verifier(state: Optional[str]) -> Optional[str]:
    if not state:
        return None
    try:
        cache_file = _pkce_cache_path()
        if not cache_file.exists():
            return None
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        key = hashlib.sha256(state.encode("utf-8")).hexdigest()
        verifier = data.pop(key, None)
        atomic_write_json(cache_file, data)
        return verifier
    except Exception:
        return None


def get_user_login_url(prompt: str = "select_account") -> str:
    flow = build_user_oauth_flow()
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt=prompt,
    )
    verifier = _extract_code_verifier(flow)
    if verifier:
        st.session_state["oauth_code_verifier"] = verifier
        _save_pkce_verifier(state, verifier)
    return auth_url


def handle_oauth_callback() -> None:
    query_params = st.query_params
    code = query_params.get("code")
    state = query_params.get("state")
    if not code:
        return
    try:
        flow = build_user_oauth_flow()
        saved_verifier = (
            st.session_state.get("oauth_code_verifier")
            or _pop_pkce_verifier(state)
        )
        if saved_verifier:
            _apply_code_verifier(flow, saved_verifier)
        flow.fetch_token(code=code)
        creds = flow.credentials
        oauth2_service = build("oauth2", "v2", credentials=creds)
        user_info = oauth2_service.userinfo().get().execute()
        email = (user_info.get("email") or "").strip().lower()
        st.query_params.clear()
        st.session_state.pop("oauth_code_verifier", None)
        _pop_pkce_verifier(state)

        if not is_authorized_user(email):
            st.session_state.clear()
            st.session_state["auth_error"] = (
                f"存取遭拒：帳號「{email}」未列入影鋒設計（ShadowEdge Design）授權白名單，無法登入系統。"
            )
            return

        st.session_state["auth_error"] = None
        st.session_state["user_email"] = email
        st.session_state["user_token_dict"] = json.loads(creds.to_json())
        st.session_state["messages"] = load_user_history(email)
    except Exception as e:
        st.query_params.clear()
        st.session_state.pop("oauth_code_verifier", None)
        _pop_pkce_verifier(state)
        st.session_state["auth_error"] = f"Google 登入驗證失敗：{e}"


# ==============================================================================
# 6. AI 工具函式（公司知識庫/雲端硬碟唯讀、個人日曆、二次確認寄信與建行程、安全生圖）
# ==============================================================================
def make_tools_for_member(member: Dict[str, str]):
    def query_company_knowledge_and_drive(keyword: str) -> str:
        """查詢影鋒設計內部白皮書、雲端/本機知識庫，以及官方帳號 shadowedge888666@gmail.com 雲端硬碟資料（唯讀）。"""
        if not is_authorized_user(member["email"]):
            return "權限不足：未授權存取公司資料。"

        sections = []
        local_hits = search_local_kb(keyword, max_chars=2800)
        if local_hits:
            sections.append("【影鋒設計白皮書與知識庫檢索結果】\n" + local_hits)

        company_creds = get_company_credentials()
        if company_creds:
            try:
                drive_svc = build("drive", "v3", credentials=company_creds)
                safe_kw = keyword.replace("'", "\\'")
                q_parts = ["trashed = false", f"name contains '{safe_kw}'"]
                if KB_DRIVE_FOLDER_ID:
                    q_parts.append(f"'{KB_DRIVE_FOLDER_ID}' in parents")
                res = (
                    drive_svc.files()
                    .list(
                        q=" and ".join(q_parts),
                        pageSize=6,
                        fields="files(id, name, mimeType, modifiedTime, webViewLink)",
                    )
                    .execute()
                )
                files = res.get("files", [])
                if files:
                    lines = ["【公司官方雲端硬碟（shadowedge888666@gmail.com）搜尋結果】"]
                    for f in files:
                        lines.append(
                            f"- {f['name']}（類型: {f['mimeType']}｜更新時間: {f.get('modifiedTime', '')}｜連結: {f.get('webViewLink', '')}）"
                        )
                    sections.append("\n".join(lines))
                else:
                    sections.append("【公司官方雲端硬碟】未找到檔名符合該關鍵字的檔案。")
            except Exception as e:
                sections.append(f"【公司官方雲端硬碟查詢異常】{e}")
        else:
            sections.append("【提示】尚未完成公司官方帳號（shadowedge888666@gmail.com）雲端授權，僅顯示白皮書與本機知識庫。")

        return "\n\n".join(sections)

    def list_personal_calendar_events(max_results: int = 8) -> str:
        """查詢目前登入成員個人 Google 日曆的近期行程（唯讀）。"""
        if not is_authorized_user(member["email"]):
            return "權限不足。"
        user_creds = get_user_credentials()
        if not user_creds:
            return "個人 Google 憑證已過期，請重新登入。"
        try:
            cal = build("calendar", "v3", credentials=user_creds)
            now_iso = datetime.now(timezone.utc).isoformat()
            events_result = (
                cal.events()
                .list(
                    calendarId="primary",
                    timeMin=now_iso,
                    maxResults=min(max_results, 15),
                    singleEvents=True,
                    orderBy="startTime",
                )
                .execute()
            )
            items = events_result.get("items", [])
            if not items:
                return f"{member['name']} 的個人日曆近期沒有排定行程。"
            lines = [f"【{member['name']}（{member['title_en']}）近期個人行程】"]
            for ev in items:
                start = ev["start"].get("dateTime", ev["start"].get("date", ""))
                lines.append(f"- {start}｜{ev.get('summary', '（無標題）')}")
            return "\n".join(lines)
        except Exception as e:
            return f"讀取個人日曆失敗：{e}"

    def prepare_company_email_draft(to_email: str, subject: str, body: str) -> str:
        """建立公司官方信箱（shadowedge888666@gmail.com）待確認寄信草稿，自動附上經辦成員名字與職稱，不會直接寄出。"""
        if not is_authorized_user(member["email"]):
            return "權限不足。"

        signature = (
            f"\n\n--\n"
            f"{member['name']} | {member['title_en']}（{member['title_zh']}）\n"
            f"影鋒設計 ShadowEdge Design\n"
            f"Official Email: {BRAND_CONFIG['official_email']} | IG: {BRAND_CONFIG['instagram']}"
        )
        full_body = body.strip()
        if member["name"] not in full_body or member["title_en"] not in full_body:
            full_body += signature

        st.session_state["pending_action"] = {
            "id": str(uuid.uuid4())[:8],
            "type": "send_company_email",
            "sender": BRAND_CONFIG["official_email"],
            "handler_display": f"{member['name']} · {member['title_en']}",
            "to_email": to_email.strip(),
            "subject": subject.strip(),
            "body": full_body,
        }
        return (
            f"已建立待確認寄信草稿（寄件帳號：{BRAND_CONFIG['official_email']}，"
            f"經辦人：{member['name']} · {member['title_en']}，收件人：{to_email}）。"
            f"請在下方確認卡片點擊「✅ 確認執行」或輸入「確認」後才會正式發送。"
        )

    def prepare_calendar_event_draft(
        summary: str, start_iso: str, end_iso: str, description: str = ""
    ) -> str:
        """建立個人 Google 日曆新增行程草稿（ISO 8601 格式，如 2026-12-08T14:00:00+08:00），需二次確認後才寫入。"""
        if not is_authorized_user(member["email"]):
            return "權限不足。"

        st.session_state["pending_action"] = {
            "id": str(uuid.uuid4())[:8],
            "type": "create_calendar_event",
            "owner_display": f"{member['name']}（{member['email']}）",
            "summary": summary.strip(),
            "start_iso": start_iso.strip(),
            "end_iso": end_iso.strip(),
            "description": description.strip(),
        }
        return (
            f"已建立待確認日曆行程草稿：「{summary}」（{start_iso} ~ {end_iso}）。"
            f"請點擊「✅ 確認執行」或輸入「確認」後才會寫入日曆。"
        )

    def generate_design_concept_image(prompt: str, aspect_ratio: str = "16:9") -> str:
        """為已登入的白名單設計成員生成概念視覺圖（受每日免費額度上限與白名單權限保護）。"""
        if not is_authorized_user(member["email"]):
            return "存取遭拒：僅限已登入白名單成員使用生圖功能。"

        used = get_user_daily_image_usage(member["email"])
        if used >= DAILY_FREE_IMAGE_LIMIT:
            return (
                f"已達今日免費生圖上限（{member['name']} 今日已使用 {used}/{DAILY_FREE_IMAGE_LIMIT} 張）。"
                f"為節省免費 API 額度，請明天再試，或改讓我直接用 HTML/SVG 在右側預覽區繪製向量示意圖。"
            )

        api_key = get_config_value("GEMINI_API_KEY", "").strip()
        if not api_key:
            return "系統尚未設定 GEMINI_API_KEY，無法呼叫生圖模型。"

        valid_ratios = {"1:1", "16:9", "9:16", "4:3", "3:4"}
        chosen_ratio = aspect_ratio if aspect_ratio in valid_ratios else "16:9"

        try:
            client = genai.Client(api_key=api_key)
            response = client.models.generate_content(
                model=IMAGE_MODEL_ID,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio=chosen_ratio),
                ),
            )
            saved_path = None
            saved_fname = None
            drive_status = ""
            for part in response.candidates[0].content.parts:
                if getattr(part, "inline_data", None) and part.inline_data.data:
                    fname = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{member['name']}_{uuid.uuid4().hex[:6]}.png"
                    out_path, ok_drive, drive_msg = save_generated_image_to_storage(fname, part.inline_data.data)
                    saved_path = str(out_path)
                    saved_fname = fname
                    drive_status = f"（{drive_msg}）" if ok_drive else f"（本機已存，{drive_msg}）"
                    break

            if not saved_path:
                return "模型未回傳圖片資料，請調整提示詞後再試。"

            new_used = increment_user_daily_image_usage(member["email"])
            st.session_state["latest_generated_image"] = {
                "path": saved_path,
                "filename": saved_fname,
                "prompt": prompt,
                "ratio": chosen_ratio,
                "creator": f"{member['name']} · {member['title_en']}",
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            }
            return (
                f"概念圖已生成並顯示於右側視覺舞台區{drive_status}（{member['name']} 今日已用 {new_used}/{DAILY_FREE_IMAGE_LIMIT} 張）。"
            )
        except Exception as e:
            err_msg = str(e)
            if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                return (
                    "【免費 API 額度上限（429）】目前 Google 免費層級生圖請求已達每分鐘或每日上限。"
                    "建議稍後再試，或請我用純前端 HTML/SVG 繪製結構概念圖（不消耗生圖額度）。"
                )
            if "403" in err_msg or "PERMISSION_DENIED" in err_msg or "not supported" in err_msg.lower():
                return (
                    "【免費層級模型限制】目前綁定的免費 API Key 暫不支援此生圖模型，"
                    "我已為您改以文字設計規格與 HTML/SVG 版面結構方式協助提案。"
                )
            return f"【生圖服務暫時異常】{err_msg}"

    return [
        query_company_knowledge_and_drive,
        list_personal_calendar_events,
        prepare_company_email_draft,
        prepare_calendar_event_draft,
        generate_design_concept_image,
    ]


# ==============================================================================
# 7. 執行二次確認後的外部動作（統一以公司帳號寄信 / 寫入個人日曆）
# ==============================================================================
def execute_pending_action(member: Dict[str, str]) -> Tuple[bool, str]:
    action = st.session_state.get("pending_action")
    if not action:
        return False, "目前沒有待確認的操作。"
    if not is_authorized_user(member["email"]):
        return False, "未授權的帳號操作。"

    action_type = action.get("type")
    if action_type == "send_company_email":
        company_creds = get_company_credentials()
        if not company_creds:
            return (
                False,
                f"無法寄出：後端尚未載入公司官方帳號（{BRAND_CONFIG['official_email']}）的授權憑證 `company_token.json`。",
            )
        try:
            gmail_svc = build("gmail", "v1", credentials=company_creds)
            msg = MIMEText(action["body"], "plain", "utf-8")
            msg["to"] = action["to_email"]
            msg["from"] = f"影鋒設計 ShadowEdge Design <{BRAND_CONFIG['official_email']}>"
            msg["subject"] = action["subject"]
            raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
            gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
            st.session_state["pending_action"] = None
            return (
                True,
                f"✅ 已透過官方信箱 `{BRAND_CONFIG['official_email']}` 正式寄出信件給 `{action['to_email']}`"
                f"（經辦署名：{action['handler_display']}）。",
            )
        except Exception as e:
            return False, f"官方信箱寄信失敗：{e}"

    elif action_type == "create_calendar_event":
        user_creds = get_user_credentials()
        if not user_creds:
            return False, "個人 Google 憑證已過期，請重新登入後再試。"
        try:
            cal_svc = build("calendar", "v3", credentials=user_creds)
            event_body = {
                "summary": action["summary"],
                "description": action.get("description", ""),
                "start": {"dateTime": action["start_iso"], "timeZone": "Asia/Taipei"},
                "end": {"dateTime": action["end_iso"], "timeZone": "Asia/Taipei"},
            }
            created = cal_svc.events().insert(calendarId="primary", body=event_body).execute()
            st.session_state["pending_action"] = None
            return (
                True,
                f"✅ 已將行程「{action['summary']}」寫入 {member['name']} 的個人 Google 日曆。"
                f"（連結：{created.get('htmlLink', '')}）",
            )
        except Exception as e:
            return False, f"寫入個人日曆失敗：{e}"

    return False, "未知的操作類型。"


# ==============================================================================
# 8. 黑灰白極簡深色系 UI 樣式注入（支援桌面與手機 RWD）
# ==============================================================================
def inject_shadowedge_css() -> None:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=Noto+Sans+TC:wght@300;400;500;700&display=swap');

        :root {
            --bg-main: #09090B;
            --bg-surface: #121215;
            --bg-elevated: #18181B;
            --border-hairline: rgba(255, 255, 255, 0.12);
            --border-strong: rgba(255, 255, 255, 0.28);
            --text-high: #FAFAFA;
            --text-muted: #A1A1AA;
        }

        html, body, [class*="css"] {
            font-family: 'Inter', 'Noto Sans TC', -apple-system, BlinkMacSystemFont, sans-serif;
            background-color: var(--bg-main) !important;
            color: var(--text-high) !important;
        }

        #MainMenu, footer, header[data-testid="stHeader"] {
            visibility: hidden;
            height: 0;
        }

        .block-container {
            padding-top: 1.25rem !important;
            padding-bottom: 4.5rem !important;
            max-width: 1440px;
        }

        .se-topbar {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 12px;
            padding: 16px 22px;
            margin-bottom: 18px;
            background: linear-gradient(135deg, #121215 0%, #09090B 100%);
            border: 1px solid var(--border-hairline);
            border-radius: 12px;
            box-shadow: 0 12px 32px rgba(0, 0, 0, 0.55);
            animation: seFadeIn 0.45s ease-out;
        }
        .se-brand-title {
            font-size: 1.15rem;
            font-weight: 700;
            letter-spacing: 0.18em;
            color: #FFFFFF;
            margin: 0;
        }
        .se-brand-sub {
            font-size: 0.78rem;
            color: var(--text-muted);
            letter-spacing: 0.04em;
            margin-top: 3px;
        }
        .se-role-pill {
            display: inline-flex;
            align-items: center;
            gap: 9px;
            padding: 7px 14px;
            background: rgba(255, 255, 255, 0.05);
            border: 1px solid var(--border-strong);
            border-radius: 999px;
            font-size: 0.82rem;
            font-weight: 500;
            letter-spacing: 0.06em;
            color: #FFFFFF;
        }
        .se-pulse-dot {
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background: #FFFFFF;
            box-shadow: 0 0 8px #FFFFFF;
            animation: sePulse 2.2s infinite;
        }

        section[data-testid="stSidebar"] {
            background-color: #0D0D10 !important;
            border-right: 1px solid var(--border-hairline);
        }

        .se-card {
            background: var(--bg-elevated);
            border: 1px solid var(--border-hairline);
            border-radius: 12px;
            padding: 18px 20px;
            margin-bottom: 14px;
            animation: seFadeIn 0.35s ease-out;
        }
        .se-confirm-box {
            background: #141418;
            border: 1px solid #FFFFFF;
            border-radius: 12px;
            padding: 18px 20px;
            margin: 12px 0;
            box-shadow: 0 0 24px rgba(255, 255, 255, 0.07);
        }

        .stButton > button {
            background-color: #18181B !important;
            color: #FAFAFA !important;
            border: 1px solid rgba(255, 255, 255, 0.24) !important;
            border-radius: 8px !important;
            font-weight: 500 !important;
            letter-spacing: 0.03em;
            transition: all 0.2s ease !important;
        }
        .stButton > button:hover {
            background-color: #FFFFFF !important;
            color: #09090B !important;
            border-color: #FFFFFF !important;
            transform: translateY(-1px);
        }

        div[data-testid="stChatMessage"] {
            background-color: #121215;
            border: 1px solid var(--border-hairline);
            border-radius: 12px;
            padding: 14px 16px;
            margin-bottom: 10px;
        }

        @keyframes seFadeIn {
            from { opacity: 0; transform: translateY(6px); }
            to { opacity: 1; transform: translateY(0); }
        }
        @keyframes sePulse {
            0%, 100% { opacity: 1; }
            50% { opacity: 0.35; }
        }

        @media (max-width: 768px) {
            .block-container {
                padding-left: 0.85rem !important;
                padding-right: 0.85rem !important;
                padding-top: 0.75rem !important;
            }
            .se-topbar {
                padding: 12px 14px;
            }
            .se-brand-title {
                font-size: 1rem;
                letter-spacing: 0.12em;
            }
            .se-role-pill {
                font-size: 0.75rem;
                padding: 5px 11px;
            }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


# ==============================================================================
# 9. 登入閘門畫面與主工作台渲染
# ==============================================================================
def render_login_gate() -> None:
    st.markdown(
        f"""
        <div style="max-width: 520px; margin: 7vh auto 0 auto; padding: 36px 32px;
                    background: #121215; border: 1px solid rgba(255,255,255,0.16);
                    border-radius: 16px; text-align: center; box-shadow: 0 24px 60px rgba(0,0,0,0.75);">
            <div style="font-size: 0.75rem; letter-spacing: 0.26em; color: #A1A1AA; margin-bottom: 10px;">
                INTERNAL WORKSPACE · ACCESS RESTRICTED
            </div>
            <h1 style="font-size: 1.65rem; font-weight: 700; letter-spacing: 0.2em; color: #FFFFFF; margin: 0 0 10px 0;">
                {BRAND_CONFIG['company_name']}
            </h1>
            <p style="font-size: 0.9rem; color: #A1A1AA; line-height: 1.65; margin-bottom: 26px;">
                影鋒設計專屬內部 AI 協作系統<br/>
                僅限授權設計團隊白名單 Google 帳號登入使用
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    col_l, col_c, col_r = st.columns([1, 2, 1])
    with col_c:
        if st.session_state.get("auth_error"):
            st.error(st.session_state["auth_error"])

        if Path(CLIENT_SECRETS_FILE).exists():
            auth_url = get_user_login_url(prompt="select_account")
            st.link_button(
                "使用授權團隊 Google 帳號登入",
                auth_url,
                use_container_width=True,
            )
        else:
            st.warning(
                f"尚未偵測到 `{CLIENT_SECRETS_FILE}`。請先放入 Google Cloud OAuth 憑證檔或設定 `GOOGLE_CLIENT_SECRETS_JSON` 後重新整理。"
            )


def extract_preview_html(messages: List[Dict]) -> Optional[str]:
    for msg in reversed(messages):
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content", "")
        match = re.search(r"```html\s*(.*?)\s*```", content, re.DOTALL | re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def extract_deliverable_markdown(messages: List[Dict]) -> Optional[str]:
    for msg in reversed(messages):
        if msg.get("role") == "assistant" and any(
            k in msg.get("content", "") for k in ("報價單", "合約條款", "交付規格清單", "NT$")
        ):
            return msg.get("content", "")
    return None


def run_gemini_turn(member: Dict[str, str], user_prompt: str, uploaded_context: str = "") -> str:
    api_key = get_config_value("GEMINI_API_KEY", "").strip()
    if not api_key:
        return "⚠️ 系統尚未設定 `GEMINI_API_KEY` 環境變數或 Secrets，請管理員設定後再試。"

    kb_context = search_local_kb(user_prompt, max_chars=3200)
    system_instruction = f"""
你是「影鋒設計（ShadowEdge Design）」的專屬內部企業 AI 助手，全程使用繁體中文回覆。
目前登入與操作的使用者為：{member['name']}，職稱：{member['title_en']}（{member['title_zh']}），職責重點：{member['focus']}。

【核心運作與商務準則】
1. 嚴格依據《影鋒設計品牌白皮書》與企業知識庫回答報價、工期、交付規格與合約條款。
2. 所有報價皆為未稅淨價，標準方案含 3 次免費微調；簽約付 50% 訂金、驗收交付前付 50% 尾款；製作天數自收到訂金且客戶提供完整圖文素材並完成需求確認後起算；上線後享 30 天免費除錯保固；採純數位資產交付與無痛上線引導（Vercel/Netlify），不綁定主機代管與實體印刷；遵守反 AI 訓練隱私承諾。
3. 當團隊成員要求「生成報價單」、「合約條款草稿」或「專案交接清單」時，請輸出結構完整、可直接複製或下載的專業 Markdown 文件，並自動帶入影鋒設計標準條款與經辦人「{member['name']} · {member['title_en']}」。
4. 寄送外部 Gmail 一律透過公司官方帳號 {BRAND_CONFIG['official_email']} 執行，且呼叫 `prepare_company_email_draft` 時必須確保信件包含經辦人名字與職稱；建立個人日曆行程必須呼叫 `prepare_calendar_event_draft`。兩者都必須等待使用者二次確認後才執行。
5. 若成員需要網頁版型或互動草圖，可輸出完整的 ```html ... ``` 單頁程式碼（黑灰白極簡美學風格），方便右側即時預覽。

【本次檢索到的企業知識庫參考內容】
{kb_context}
"""

    history_msgs = st.session_state.get("messages", [])[-MAX_HISTORY_MESSAGES:]
    contents: List[types.Content] = []
    for m in history_msgs:
        role = "user" if m["role"] == "user" else "model"
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=m["content"])]))

    combined_user_text = user_prompt
    if uploaded_context:
        combined_user_text += f"\n\n【本次隨附檔案內容摘要】\n{uploaded_context[:6000]}"
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=combined_user_text)]))

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=TEXT_MODEL_ID,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                tools=make_tools_for_member(member),
                temperature=0.35,
            ),
        )
        return response.text or "（已完成處理，若需進一步調整請隨時告訴我。）"
    except Exception as e:
        err = str(e)
        if "429" in err or "RESOURCE_EXHAUSTED" in err:
            return "⚠️ **免費 API 速率或每日額度已達上限（429）**：請稍候約 30～60 秒再試，或精簡單次上傳檔案大小。"
        if "401" in err or "403" in err or "API_KEY" in err:
            return "⚠️ **API 金鑰驗證失敗**：請檢查 `GEMINI_API_KEY` 是否正確設定。"
        return f"⚠️ **系統呼叫暫時異常**：{err}"


def main() -> None:
    st.set_page_config(
        page_title="SHADOWEDGE DESIGN｜影鋒設計內部 AI 工作台",
        page_icon="◼️",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_shadowedge_css()

    if "pending_action" not in st.session_state:
        st.session_state["pending_action"] = None

    handle_oauth_callback()

    user_email = st.session_state.get("user_email")
    if not is_authorized_user(user_email):
        render_login_gate()
        return

    member = get_member_profile(user_email)
    if "messages" not in st.session_state:
        st.session_state["messages"] = load_user_history(member["email"])

    company_creds = get_company_credentials()
    img_used = get_user_daily_image_usage(member["email"])

    st.markdown(
        f"""
        <div class="se-topbar">
            <div>
                <div class="se-brand-title">{BRAND_CONFIG['company_name']} · {BRAND_CONFIG['company_zh']}</div>
                <div class="se-brand-sub">{BRAND_CONFIG['tagline']}</div>
            </div>
            <div class="se-role-pill">
                <span class="se-pulse-dot"></span>
                <span>{member['name']} · {member['title_en']}（{member['title_zh']}）</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    with st.sidebar:
        st.markdown("### 成員與系統狀態")
        st.markdown(
            f"""
            <div class="se-card">
                <div style="font-size:0.75rem; color:#A1A1AA;">目前登入成員</div>
                <div style="font-size:1.05rem; font-weight:700; color:#FFF; margin:2px 0;">
                    {member['name']}
                </div>
                <div style="font-size:0.8rem; color:#D4D4D8; letter-spacing:0.06em;">
                    {member['title_en']} · {member['title_zh']}
                </div>
                <div style="font-size:0.74rem; color:#71717A; margin-top:6px;">
                    {member['email']}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.caption(
            f"官方寄信與雲端硬碟帳號：`{BRAND_CONFIG['official_email']}` — "
            + ("🟢 已授權連線（支援 Drive 雲端儲存）" if company_creds else "🔴 尚未放置 company_token.json")
        )
        st.caption(f"今日免費生圖額度：`{img_used} / {DAILY_FREE_IMAGE_LIMIT}` 張")
        st.caption(f"持久化記憶上限：最近 `{MAX_HISTORY_MESSAGES}` 則對話")

        st.divider()
        st.markdown("### 快捷商務成品產生器")
        quick_prompt = None
        if st.button("📄 一鍵生成標準報價單草稿", use_container_width=True):
            quick_prompt = (
                f"請以影鋒設計（ShadowEdge Design）官方格式，為我生成一份「正式商業報價單草稿（Markdown 格式）」，"
                f"包含一站式品牌全包啟動包（NT$ 39,800 未稅）與常見加值模組選項，完整列出 50% 訂金 / 50% 尾款、"
                f"3 次免費微調、素材齊全起算規則與 30 天免費除錯保固，並附上經辦人 {member['name']}（{member['title_en']}）署名。"
            )
        if st.button("📋 生成專案交付規格與上線清單", use_container_width=True):
            quick_prompt = (
                f"請生成一份影鋒設計《客戶結案交付規格與無痛上線引導清單》，涵蓋純前端原始碼（HTML/CSS/JS 或 React）、"
                f"Logo 向量檔（AI/EPS/SVG）、閱讀與印刷出血版 PDF、Vercel/Netlify 帳號自主權說明，以及 30 天保固與反 AI 訓練隱私承諾。"
            )
        if st.button("✉️ 草擬客戶專案啟動確認信", use_container_width=True):
            quick_prompt = (
                f"請幫我草擬一封給新客戶的專案啟動確認信（透過官方信箱 {BRAND_CONFIG['official_email']} 寄出），"
                f"說明收到 50% 訂金並確認圖文素材齊全後即起算工期，並附上我的名字與職稱署名。收件人先以 client@example.com 暫代。"
            )

        st.divider()
        st.markdown("### 企業知識庫管理（Drive 雲端持久化）")
        kb_upload = st.file_uploader(
            "上傳公司內部規範 / 報價表（PDF、Excel、CSV、MD、TXT）",
            type=["pdf", "xlsx", "xls", "csv", "md", "txt"],
            key="kb_uploader",
        )
        if kb_upload is not None:
            ok_drive, drive_msg = upload_kb_file_to_storage(kb_upload.name, kb_upload.getvalue())
            if ok_drive:
                st.success(f"已寫入企業知識庫並同步至 Google Drive：`{kb_upload.name}`")
            else:
                st.warning(f"已存入本機知識庫：`{kb_upload.name}`（{drive_msg}）")

        kb_entries = get_all_kb_entries()
        if kb_entries:
            st.caption("已載入知識庫檔案：" + "、".join(f"{name} [{src}]" for name, _, src in kb_entries))
        else:
            st.caption("目前使用內建《影鋒設計品牌白皮書》")

        st.divider()
        col_clr, col_out = st.columns(2)
        with col_clr:
            if st.button("清除對話", use_container_width=True):
                st.session_state["messages"] = []
                st.session_state["pending_action"] = None
                save_user_history(member["email"], [])
                st.rerun()
        with col_out:
            if st.button("登出帳號", use_container_width=True):
                st.session_state.clear()
                st.rerun()

    col_chat, col_stage = st.columns([1.15, 0.85], gap="large")

    with col_chat:
        st.markdown("#### 內部協作對話")

        for msg in st.session_state["messages"]:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])

        pending = st.session_state.get("pending_action")
        if pending:
            st.markdown('<div class="se-confirm-box">', unsafe_allow_html=True)
            st.markdown("#### ⚠️ 外部執行二次確認（安全防護）")
            if pending["type"] == "send_company_email":
                st.markdown(
                    f"- **寄件官方帳號**：`{pending['sender']}`\n"
                    f"- **經辦成員署名**：`{pending['handler_display']}`\n"
                    f"- **收件人**：`{pending['to_email']}`\n"
                    f"- **信件主旨**：{pending['subject']}"
                )
                st.text_area("信件內文預覽", value=pending["body"], height=160, disabled=True)
            elif pending["type"] == "create_calendar_event":
                st.markdown(
                    f"- **寫入日曆帳號**：`{pending['owner_display']}`\n"
                    f"- **行程標題**：{pending['summary']}\n"
                    f"- **時間區間**：`{pending['start_iso']}` ～ `{pending['end_iso']}`\n"
                    f"- **備註**：{pending.get('description') or '無'}"
                )

            c_ok, c_cancel = st.columns(2)
            with c_ok:
                if st.button("✅ 確認執行", key=f"confirm_{pending['id']}", use_container_width=True):
                    _, result_text = execute_pending_action(member)
                    st.session_state["messages"].append({"role": "assistant", "content": result_text})
                    save_user_history(member["email"], st.session_state["messages"])
                    st.rerun()
            with c_cancel:
                if st.button("❌ 取消操作", key=f"cancel_{pending['id']}", use_container_width=True):
                    st.session_state["pending_action"] = None
                    st.session_state["messages"].append(
                        {"role": "assistant", "content": "已取消該筆外部執行草稿，未做任何變更。"}
                    )
                    save_user_history(member["email"], st.session_state["messages"])
                    st.rerun()
            st.caption("提示：您也可以直接在下方對話框輸入「確認」或「取消」。")
            st.markdown("</div>", unsafe_allow_html=True)

        attached_file = st.file_uploader(
            "隨附分析檔案（報價需求單、客戶資料 PDF / Excel / CSV / 程式碼）",
            type=["pdf", "xlsx", "xls", "csv", "txt", "md", "py", "js", "html", "css", "json"],
            key="chat_attachment",
        )

        user_input = st.chat_input(
            f"以 {member['name']}（{member['title_en']}）身分輸入指令、報價需求或設計草圖提示詞..."
        )
        final_prompt = quick_prompt or user_input

        if final_prompt:
            st.session_state["messages"].append({"role": "user", "content": final_prompt})
            save_user_history(member["email"], st.session_state["messages"])

            normalized = final_prompt.strip().lower()
            if st.session_state.get("pending_action") and normalized in ("確認", "確定", "好", "ok", "confirm", "yes"):
                _, reply = execute_pending_action(member)
            elif st.session_state.get("pending_action") and normalized in ("取消", "不要", "cancel", "no"):
                st.session_state["pending_action"] = None
                reply = "已取消待確認的操作。"
            else:
                file_text = ""
                if attached_file is not None:
                    file_text = extract_text_from_bytes(attached_file.name, attached_file.getvalue())
                with st.spinner("影鋒設計 AI 正在檢索品牌白皮書與處理需求..."):
                    reply = run_gemini_turn(member, final_prompt, uploaded_context=file_text)

            st.session_state["messages"].append({"role": "assistant", "content": reply})
            save_user_history(member["email"], st.session_state["messages"])
            st.rerun()

    with col_stage:
        st.markdown("#### 視覺預覽與成品輸出舞台")
        tab_html, tab_img, tab_doc = st.tabs(["🌐 網頁版型即時預覽", "🖼️ 概念視覺圖", "📑 報價 / 交接文件下載"])

        with tab_html:
            html_code = extract_preview_html(st.session_state["messages"])
            if html_code:
                components.html(html_code, height=520, scrolling=True)
                st.download_button(
                    "下載 HTML 原始碼",
                    data=html_code.encode("utf-8"),
                    file_name=f"shadowedge_preview_{datetime.now().strftime('%Y%m%d_%H%M')}.html",
                    mime="text/html",
                    use_container_width=True,
                )
            else:
                st.info("當您在對話中請 AI 設計網頁版型或單頁原型時，此處會自動渲染黑灰白極簡即時預覽。")

        with tab_img:
            img_info = st.session_state.get("latest_generated_image")
            img_bytes = load_generated_image_bytes(img_info) if img_info else None
            if img_info and img_bytes:
                dl_name = img_info.get("filename") or Path(img_info.get("path", "concept.png")).name
                st.image(img_bytes, caption=f"{img_info['creator']}｜比例 {img_info['ratio']}", use_container_width=True)
                st.caption(f"提示詞：{img_info['prompt']}")
                st.download_button(
                    "下載高解析 PNG 概念圖",
                    data=img_bytes,
                    file_name=dl_name,
                    mime="image/png",
                    use_container_width=True,
                )
            else:
                st.info(
                    f"尚未生成概念圖。白名單成員每人每日免費額度為 {DAILY_FREE_IMAGE_LIMIT} 張，"
                    "可直接在對話輸入「幫我生成一張黑灰白極簡建築感官網主視覺概念圖」。"
                )

        with tab_doc:
            doc_md = extract_deliverable_markdown(st.session_state["messages"])
            if doc_md:
                st.markdown(doc_md)
                st.download_button(
                    "下載商務文件（Markdown .md）",
                    data=doc_md.encode("utf-8"),
                    file_name=f"ShadowEdge_Document_{datetime.now().strftime('%Y%m%d_%H%M')}.md",
                    mime="text/markdown",
                    use_container_width=True,
                )
            else:
                st.info("點擊左側「一鍵生成標準報價單草稿」或「生成專案交付規格清單」，成品將顯示於此並提供下載。")


if __name__ == "__main__":
    main()