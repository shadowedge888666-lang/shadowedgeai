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
from collections.abc import Mapping
from datetime import datetime, timezone, timedelta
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
# 0. ShadowEdge Design 品牌與系統設定區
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

MEMBER_PROFILES: Dict[str, Dict[str, str]] = {
    "yoshilee20130215@gmail.com": {
        "name": "yoshilee",
        "title_en": "EXPERT DESIGNER",
        "title_zh": "資深視覺設計師",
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

DATA_ROOT = Path(os.getenv("DATA_ROOT", "./shadowedge_data"))
HISTORY_DIR = DATA_ROOT / "chat_histories"
KB_DIR = DATA_ROOT / "company_kb"
IMAGE_DIR = DATA_ROOT / "generated_images"
QUOTA_FILE = DATA_ROOT / "daily_image_quota.json"
COMPANY_TOKEN_FILE = Path(os.getenv("COMPANY_TOKEN_FILE", str(DATA_ROOT / "company_token.json")))
CLIENT_SECRETS_FILE = os.getenv("GOOGLE_CLIENT_SECRETS", "client_secrets.json")
REDIRECT_URI = os.getenv("OAUTH_REDIRECT_URI", "http://localhost:8501")

DRIVE_STORAGE_FOLDER_ID = (
    os.getenv("DRIVE_STORAGE_FOLDER_ID", "").strip()
    or os.getenv("KB_DRIVE_FOLDER_ID", "").strip()
)
KB_DRIVE_FOLDER_ID = os.getenv("KB_DRIVE_FOLDER_ID", "").strip()

LLM_CONTEXT_WINDOW_MESSAGES = int(os.getenv("LLM_CONTEXT_WINDOW_MESSAGES", "24"))
DAILY_FREE_IMAGE_LIMIT = int(os.getenv("DAILY_FREE_IMAGE_LIMIT", "3"))
TEXT_MODEL_ID = "gemini-3.5-flash-lite"
FALLBACK_TEXT_MODEL_ID = "gemini-2.5-flash"
IMAGE_MODEL_ID = "gemini-2.5-flash-image"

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
# 1. 內建《影鋒設計品牌白皮書》核心知識憲章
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
# 2. 時間、原子寫入與 Google Drive 雲端儲存層
# ==============================================================================
def now_taipei_str(fmt: str = "%Y-%m-%d %H:%M") -> str:
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).strftime(fmt)


def get_today_str() -> str:
    return now_taipei_str("%Y-%m-%d")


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
    if st.session_state.get("se_drive_root_id"):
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
    if st.session_state.get(cache_key):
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


def drive_list_files(subfolder: Optional[str] = None, query_keyword: str = "") -> List[Dict]:
    drive_svc = _get_drive_service()
    if not drive_svc:
        return []
    try:
        root_id = _ensure_drive_root_folder(drive_svc)
        q_parts = [
            "mimeType != 'application/vnd.google-apps.folder'",
            "trashed = false",
        ]
        if subfolder:
            if not root_id:
                return []
            target_folder_id = _ensure_drive_subfolder(drive_svc, root_id, subfolder) or root_id
            q_parts.append(f"'{target_folder_id}' in parents")
        if query_keyword.strip():
            safe_kw = query_keyword.strip().replace("'", "\\'")
            q_parts.append(f"name contains '{safe_kw}'")

        res = (
            drive_svc.files()
            .list(
                q=" and ".join(q_parts),
                pageSize=40,
                fields="files(id, name, mimeType, modifiedTime, webViewLink)",
                orderBy="modifiedTime desc",
            )
            .execute()
        )
        return res.get("files", [])
    except Exception:
        return []


def drive_download_file_by_id(file_id: str, mime_type: str = "") -> Tuple[Optional[bytes], str]:
    drive_svc = _get_drive_service()
    if not drive_svc:
        return None, "尚未取得公司官方帳號 Drive 授權"
    try:
        if mime_type == "application/vnd.google-apps.document":
            data = drive_svc.files().export(fileId=file_id, mimeType="text/plain").execute()
            return (data if isinstance(data, bytes) else bytes(data)), ".txt"
        if mime_type == "application/vnd.google-apps.spreadsheet":
            data = drive_svc.files().export(fileId=file_id, mimeType="text/csv").execute()
            return (data if isinstance(data, bytes) else bytes(data)), ".csv"
        data = drive_svc.files().get_media(fileId=file_id).execute()
        return (data if isinstance(data, bytes) else bytes(data)), ""
    except Exception as e:
        return None, f"讀取 Drive 檔案失敗：{e}"


def _workspace_filename(space: str, email: str) -> str:
    if space == "shared":
        return "workspace_shared_hall.json"
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", email.strip().lower())
    return f"workspace_private_{safe}.json"


def _make_default_thread(title: str = "新對話", owner_name: str = "ShadowEdge") -> Dict:
    now = now_taipei_str()
    return {
        "thread_id": f"th_{uuid.uuid4().hex[:10]}",
        "title": title,
        "created_at": now,
        "updated_at": now,
        "created_by": owner_name,
        "messages": [],
        "deleted_msg_ids": [],
    }


def _normalize_message(msg: Dict, fallback_member: Optional[Dict[str, str]] = None) -> Dict:
    m = dict(msg)
    if not m.get("msg_id"):
        m["msg_id"] = f"m_{uuid.uuid4().hex[:10]}"
    if not m.get("timestamp"):
        m["timestamp"] = now_taipei_str()
    if not isinstance(m.get("attachments"), list):
        m["attachments"] = []
    if m.get("role") == "user":
        if not m.get("sender_name") and fallback_member:
            m["sender_name"] = fallback_member["name"]
        if not m.get("sender_title") and fallback_member:
            m["sender_title"] = f"{fallback_member['title_en']} · {fallback_member['title_zh']}"
        if not m.get("sender_email") and fallback_member:
            m["sender_email"] = fallback_member["email"]
    elif m.get("role") == "assistant":
        if not m.get("sender_name"):
            m["sender_name"] = "SHADOWEDGE AI"
        if not m.get("sender_title"):
            m["sender_title"] = "影鋒設計內部 AI"
    return m


def _normalize_workspace_store(raw_obj: object, space: str, email: str) -> Dict:
    member = MEMBER_PROFILES.get(email.strip().lower(), {"name": "團隊成員"})
    default_title = "影鋒設計共用大廳" if space == "shared" else f"{member['name']} 的私密草稿"

    if isinstance(raw_obj, dict) and isinstance(raw_obj.get("threads"), list):
        threads = []
        for t in raw_obj["threads"]:
            if not isinstance(t, dict):
                continue
            tid = t.get("thread_id") or f"th_{uuid.uuid4().hex[:10]}"
            msgs = [_normalize_message(x, member) for x in (t.get("messages") or []) if isinstance(x, dict)]
            deleted_ids = list(dict.fromkeys(t.get("deleted_msg_ids") or []))
            msgs = [x for x in msgs if x["msg_id"] not in deleted_ids]
            threads.append(
                {
                    "thread_id": tid,
                    "title": t.get("title") or "未命名對話",
                    "created_at": t.get("created_at") or now_taipei_str(),
                    "updated_at": t.get("updated_at") or t.get("created_at") or now_taipei_str(),
                    "created_by": t.get("created_by") or member["name"],
                    "messages": msgs,
                    "deleted_msg_ids": deleted_ids,
                }
            )
        if not threads:
            threads = [_make_default_thread(default_title, member["name"])]
        active_id = raw_obj.get("active_thread_id")
        if not any(t["thread_id"] == active_id for t in threads):
            active_id = threads[0]["thread_id"]
        return {
            "space": space,
            "active_thread_id": active_id,
            "threads": threads,
        }

    if isinstance(raw_obj, list):
        msgs = [_normalize_message(x, member) for x in raw_obj if isinstance(x, dict)]
        th = _make_default_thread(default_title, member["name"])
        th["messages"] = msgs
        return {
            "space": space,
            "active_thread_id": th["thread_id"],
            "threads": [th],
        }

    th = _make_default_thread(default_title, member["name"])
    return {
        "space": space,
        "active_thread_id": th["thread_id"],
        "threads": [th],
    }


def _merge_workspace_stores(cloud_store: Dict, local_store: Dict, space: str, email: str) -> Dict:
    base = _normalize_workspace_store(cloud_store, space, email)
    incoming = _normalize_workspace_store(local_store, space, email)

    thread_map: Dict[str, Dict] = {}
    for t in base["threads"]:
        t_copy = dict(t)
        t_copy["messages"] = list(t.get("messages", []))
        t_copy["deleted_msg_ids"] = list(dict.fromkeys(t.get("deleted_msg_ids", [])))
        thread_map[t_copy["thread_id"]] = t_copy

    for t in incoming["threads"]:
        tid = t["thread_id"]
        if tid not in thread_map:
            t_copy = dict(t)
            t_copy["messages"] = list(t.get("messages", []))
            t_copy["deleted_msg_ids"] = list(dict.fromkeys(t.get("deleted_msg_ids", [])))
            thread_map[tid] = t_copy
        else:
            dst = thread_map[tid]
            merged_deleted = list(dict.fromkeys(dst.get("deleted_msg_ids", []) + t.get("deleted_msg_ids", [])))
            dst["deleted_msg_ids"] = merged_deleted

            seen_ids = {m["msg_id"] for m in dst["messages"]}
            for m in t.get("messages", []):
                mid = m.get("msg_id")
                if mid and mid not in seen_ids and mid not in merged_deleted:
                    dst["messages"].append(m)
                    seen_ids.add(mid)
            dst["messages"] = [m for m in dst["messages"] if m.get("msg_id") not in merged_deleted]
            if t.get("title") and t.get("title") != "新對話":
                dst["title"] = t["title"]
            if t.get("updated_at", "") > dst.get("updated_at", ""):
                dst["updated_at"] = t["updated_at"]

    merged_threads = list(thread_map.values())
    merged_threads.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    active_id = incoming.get("active_thread_id") or base.get("active_thread_id")
    if not any(t["thread_id"] == active_id for t in merged_threads):
        active_id = merged_threads[0]["thread_id"]

    return {
        "space": space,
        "active_thread_id": active_id,
        "threads": merged_threads,
    }


def load_workspace_store(space: str, email: str) -> Dict:
    fname = _workspace_filename(space, email)
    local_path = HISTORY_DIR / fname

    cloud_dict: Optional[Dict] = None
    cloud_bytes = drive_download_bytes("chat_histories", fname)
    if cloud_bytes:
        try:
            cloud_dict = _normalize_workspace_store(json.loads(cloud_bytes.decode("utf-8")), space, email)
        except Exception:
            cloud_dict = None

    local_dict: Optional[Dict] = None
    if local_path.exists():
        try:
            local_dict = _normalize_workspace_store(json.loads(local_path.read_text(encoding="utf-8")), space, email)
        except Exception:
            local_dict = None

    if cloud_dict and local_dict:
        merged = _merge_workspace_stores(cloud_dict, local_dict, space, email)
        atomic_write_json(local_path, merged)
        return merged
    if cloud_dict:
        atomic_write_json(local_path, cloud_dict)
        return cloud_dict
    if local_dict:
        return local_dict
    fresh = _normalize_workspace_store(None, space, email)
    atomic_write_json(local_path, fresh)
    return fresh


def save_workspace_store(space: str, email: str, current_store: Dict) -> Tuple[bool, str]:
    fname = _workspace_filename(space, email)
    local_path = HISTORY_DIR / fname
    normalized_local = _normalize_workspace_store(current_store, space, email)

    cloud_bytes = drive_download_bytes("chat_histories", fname)
    if cloud_bytes:
        try:
            cloud_store = _normalize_workspace_store(json.loads(cloud_bytes.decode("utf-8")), space, email)
            final_store = _merge_workspace_stores(cloud_store, normalized_local, space, email)
        except Exception:
            final_store = normalized_local
    else:
        final_store = normalized_local

    atomic_write_json(local_path, final_store)
    raw = json.dumps(final_store, ensure_ascii=False, indent=2).encode("utf-8")
    ok, msg = drive_upsert_bytes("chat_histories", fname, raw)
    return ok, msg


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


def list_gallery_images() -> List[Dict]:
    items: Dict[str, Dict] = {}
    for p in sorted(IMAGE_DIR.glob("*.png"), reverse=True)[:30]:
        items[p.name] = {
            "filename": p.name,
            "path": str(p),
            "source": "本地/快取",
            "creator": "ShadowEdge 團隊",
            "ratio": "16:9",
            "prompt": "已儲存概念視覺圖",
            "modifiedTime": "",
        }
    for f in drive_list_files("generated_images"):
        name = f.get("name", "")
        if name and name not in items:
            items[name] = {
                "filename": name,
                "path": str(IMAGE_DIR / name),
                "source": "Google Drive",
                "creator": "Google Drive 雲端",
                "ratio": "16:9",
                "prompt": "雲端媒體庫圖檔",
                "modifiedTime": f.get("modifiedTime", ""),
            }
    return list(items.values())[:24]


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
# 3. 檔案文字擷取與雙重知識庫檢索
# ==============================================================================
def extract_text_from_bytes(filename: str, raw: bytes) -> str:
    ext = Path(filename).suffix.lower()
    try:
        if ext == ".pdf":
            reader = PdfReader(BytesIO(raw))
            pages = [p.extract_text() or "" for p in reader.pages[:25]]
            return "\n".join(pages)
        elif ext in (".xlsx", ".xls"):
            xl = pd.ExcelFile(BytesIO(raw))
            parts = []
            for sheet in xl.sheet_names[:6]:
                df = xl.parse(sheet).head(100)
                parts.append(f"[工作表: {sheet}]\n{df.to_csv(index=False)}")
            return "\n\n".join(parts)
        elif ext == ".csv":
            df = pd.read_csv(BytesIO(raw)).head(120)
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
# 4. 雙帳號 Google OAuth 驗證與服務連線（含 PKCE code_verifier 持久化）
# ==============================================================================
def _normalize_secret_json(raw_val: object) -> str:
    if isinstance(raw_val, Mapping):
        return json.dumps(dict(raw_val), ensure_ascii=False).strip()
    if isinstance(raw_val, str):
        return raw_val.strip()
    return ""


def _sync_file_if_different(target_path: Path, new_content: str) -> None:
    if not new_content:
        return
    if target_path.exists():
        try:
            existing = target_path.read_text(encoding="utf-8").strip()
            if existing == new_content:
                return
        except Exception:
            pass
    atomic_write_text(target_path, new_content)


def _describe_loaded_client_secrets() -> str:
    secrets_path = Path(CLIENT_SECRETS_FILE)
    if not secrets_path.exists():
        return f"檔案不存在（{CLIENT_SECRETS_FILE}）"
    try:
        data = json.loads(secrets_path.read_text(encoding="utf-8"))
        section = data.get("web") or data.get("installed") or {}
        cid = section.get("client_id", "未知")
        csec = section.get("client_secret", "")
        tail = csec[-4:] if len(csec) >= 4 else csec
        return f"client_id={cid}, secret_tail=***{tail}"
    except Exception as ex:
        return f"解析失敗：{ex}"


def restore_secrets_to_files() -> None:
    """從 Streamlit Secrets 同步環境變數，並確保 client_secrets.json 與 company_token.json 與 Secrets 一致。"""
    global REDIRECT_URI, DRIVE_STORAGE_FOLDER_ID, KB_DRIVE_FOLDER_ID
    try:
        for env_key in (
            "GEMINI_API_KEY",
            "OAUTH_REDIRECT_URI",
            "DRIVE_STORAGE_FOLDER_ID",
            "KB_DRIVE_FOLDER_ID",
        ):
            if env_key in st.secrets:
                val = str(st.secrets[env_key]).strip()
                if val:
                    os.environ[env_key] = val

        if os.getenv("OAUTH_REDIRECT_URI"):
            REDIRECT_URI = os.getenv("OAUTH_REDIRECT_URI", REDIRECT_URI).strip()
        if os.getenv("DRIVE_STORAGE_FOLDER_ID"):
            DRIVE_STORAGE_FOLDER_ID = os.getenv("DRIVE_STORAGE_FOLDER_ID", "").strip()
        if os.getenv("KB_DRIVE_FOLDER_ID"):
            KB_DRIVE_FOLDER_ID = os.getenv("KB_DRIVE_FOLDER_ID", "").strip()
        elif DRIVE_STORAGE_FOLDER_ID and not KB_DRIVE_FOLDER_ID:
            KB_DRIVE_FOLDER_ID = DRIVE_STORAGE_FOLDER_ID

        oauth_sec = st.secrets.get("google_oauth", {})

        raw_secrets = ""
        if isinstance(oauth_sec, Mapping):
            raw_secrets = _normalize_secret_json(oauth_sec.get("client_secrets_json"))
        if not raw_secrets and "CLIENT_SECRETS_JSON" in st.secrets:
            raw_secrets = _normalize_secret_json(st.secrets["CLIENT_SECRETS_JSON"])
        if raw_secrets:
            _sync_file_if_different(Path(CLIENT_SECRETS_FILE), raw_secrets)

        raw_company_token = ""
        if "COMPANY_TOKEN_JSON" in st.secrets:
            raw_company_token = _normalize_secret_json(st.secrets["COMPANY_TOKEN_JSON"])
        elif isinstance(oauth_sec, Mapping):
            raw_company_token = _normalize_secret_json(
                oauth_sec.get("company_token_json") or oauth_sec.get("COMPANY_TOKEN_JSON")
            )
        if raw_company_token:
            _sync_file_if_different(COMPANY_TOKEN_FILE, raw_company_token)
    except Exception:
        pass


def get_company_credentials() -> Optional[Credentials]:
    if not COMPANY_TOKEN_FILE.exists():
        restore_secrets_to_files()
    if not COMPANY_TOKEN_FILE.exists():
        return None
    try:
        creds = Credentials.from_authorized_user_file(str(COMPANY_TOKEN_FILE), COMPANY_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            atomic_write_text(COMPANY_TOKEN_FILE, creds.to_json())
        return creds if creds and creds.valid else None
    except Exception:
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
    return Flow.from_client_secrets_file(
        CLIENT_SECRETS_FILE,
        scopes=USER_SCOPES,
        redirect_uri=REDIRECT_URI,
    )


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
        saved_verifier = st.session_state.get("oauth_code_verifier") or _pop_pkce_verifier(state)
        if saved_verifier:
            _apply_code_verifier(flow, saved_verifier)
        os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
        flow.fetch_token(code=code)
        creds = flow.credentials
        granted_scopes = set(getattr(creds, "scopes", None) or [])
        extra_scopes = sorted(granted_scopes - set(USER_SCOPES))
        if extra_scopes:
            st.session_state["oauth_extra_scopes_notice"] = ", ".join(extra_scopes)
        else:
            st.session_state.pop("oauth_extra_scopes_notice", None)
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
    except Exception as e:
        diag = _describe_loaded_client_secrets()
        st.query_params.clear()
        st.session_state.pop("oauth_code_verifier", None)
        _pop_pkce_verifier(state)
        st.session_state["auth_error"] = f"Google 登入驗證失敗：{e}（目前載入：{diag}）"


# ==============================================================================
# 5. AI 工具函式
# ==============================================================================
def make_tools_for_member(member: Dict[str, str]):
    def query_company_knowledge_and_drive(keyword: str) -> str:
        """查詢影鋒設計內部白皮書、雲端/本機知識庫，以及官方帳號 shadowedge888666@gmail.com 雲端硬碟資料。"""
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
                            f"- {f['name']}（類型: {f['mimeType']}｜更新: {f.get('modifiedTime', '')}｜連結: {f.get('webViewLink', '')}）"
                        )
                    sections.append("\n".join(lines))
                else:
                    sections.append("【公司官方雲端硬碟】未找到檔名符合該關鍵字的檔案。")
            except Exception as e:
                sections.append(f"【公司官方雲端硬碟查詢異常】{e}")
        else:
            sections.append("【提示】尚未完成公司官方帳號雲端授權，僅顯示白皮書與本機知識庫。")

        return "\n\n".join(sections)

    def list_personal_calendar_events(max_results: int = 8) -> str:
        """查詢目前登入成員個人 Google 日曆的近期行程。"""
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
        """建立公司官方信箱待確認寄信草稿，自動附上經辦成員名字與職稱，需二次確認後才寄出。"""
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
            f"請在確認卡片點擊「✅ 確認執行」或輸入「確認」後才會正式發送。"
        )

    def prepare_calendar_event_draft(
        summary: str, start_iso: str, end_iso: str, description: str = ""
    ) -> str:
        """建立個人 Google 日曆新增行程草稿，需二次確認後才寫入。"""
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
        """為已登入的白名單設計成員生成概念視覺圖，並同步存至 Google Drive。"""
        if not is_authorized_user(member["email"]):
            return "存取遭拒：僅限已登入白名單成員使用生圖功能。"

        used = get_user_daily_image_usage(member["email"])
        if used >= DAILY_FREE_IMAGE_LIMIT:
            return (
                f"已達今日免費生圖上限（{member['name']} 今日已使用 {used}/{DAILY_FREE_IMAGE_LIMIT} 張）。"
                f"為節省免費 API 額度，請明天再試，或改讓我直接用 HTML/SVG 在右側預覽區繪製向量示意圖。"
            )

        api_key = os.getenv("GEMINI_API_KEY", "").strip()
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
                    fname = f"{now_taipei_str('%Y%m%d_%H%M%S')}_{member['name']}_{uuid.uuid4().hex[:6]}.png"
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
                "created_at": now_taipei_str(),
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
# 6. 執行二次確認後的外部動作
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
                f"無法寄出：後端尚未載入公司官方帳號（{BRAND_CONFIG['official_email']}）的授權憑證 `company_token.json`。"
                f"請先執行 `init_company_token.py` 並將產生的 JSON 貼入 Streamlit Secrets 的 `COMPANY_TOKEN_JSON`。",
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
# 7. 黑灰白極簡深色系 UI
# ==============================================================================
def inject_shadowedge_css() -> None:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=Noto+Sans+TC:wght@300;400;500;700&display=swap');

        :root {
            --bg-main: #09090B;
            --bg-sidebar: #0D0D10;
            --bg-surface: #121215;
            --bg-elevated: #18181B;
            --bg-bubble-user: #27272A;
            --border-subtle: rgba(255, 255, 255, 0.10);
            --border-strong: rgba(255, 255, 255, 0.24);
            --text-primary: #FAFAFA;
            --text-secondary: #A1A1AA;
        }

        html, body, [class*="css"] {
            font-family: 'Inter', 'Noto Sans TC', -apple-system, BlinkMacSystemFont, sans-serif;
            background-color: var(--bg-main) !important;
            color: var(--text-primary) !important;
        }

        #MainMenu, footer {
            visibility: hidden;
            height: 0;
        }
        header[data-testid="stHeader"] {
            background: rgba(9, 9, 11, 0.72) !important;
            z-index: 120 !important;
        }
        [data-testid="stSidebarCollapsedControl"] {
            z-index: 130 !important;
            visibility: visible !important;
            opacity: 1 !important;
        }

        .block-container {
            padding-top: 2.2rem !important;
            padding-bottom: 9.8rem !important;
            max-width: 1460px;
        }

        .se-topbar {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 10px;
            padding: 11px 16px;
            margin-bottom: 12px;
            background: rgba(13, 13, 16, 0.96);
            border: 1px solid var(--border-subtle);
            border-radius: 14px;
        }
        .se-brand-title {
            font-size: 1.02rem;
            font-weight: 700;
            letter-spacing: 0.16em;
            color: #FFFFFF;
        }
        .se-brand-badge {
            display: inline-block;
            font-size: 0.68rem;
            padding: 2px 8px;
            border-radius: 999px;
            background: #18181B;
            border: 1px solid rgba(255,255,255,0.15);
            color: #D4D4D8;
            margin-left: 6px;
            vertical-align: middle;
        }
        .se-brand-sub {
            font-size: 0.74rem;
            color: var(--text-secondary);
            margin-top: 2px;
        }
        .se-role-pill {
            display: inline-flex;
            align-items: center;
            gap: 8px;
            padding: 5px 12px;
            background: #121215;
            border: 1px solid var(--border-strong);
            border-radius: 999px;
            font-size: 0.78rem;
            color: #FFFFFF;
        }
        .se-pulse-dot {
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background: #34D399;
            animation: sePulse 2.2s infinite;
        }

        section[data-testid="stSidebar"] {
            background-color: var(--bg-sidebar) !important;
            border-right: 1px solid var(--border-subtle);
            z-index: 110 !important;
        }
        section[data-testid="stSidebar"] .block-container {
            padding-top: 1.1rem !important;
            padding-bottom: 2rem !important;
        }
        .se-side-section-label {
            font-size: 0.7rem;
            font-weight: 600;
            letter-spacing: 0.08em;
            color: #71717A;
            text-transform: uppercase;
            margin: 14px 0 6px 2px;
        }
        .se-side-footer {
            margin-top: 16px;
            padding-top: 12px;
            border-top: 1px solid var(--border-subtle);
            font-size: 0.78rem;
            color: #D4D4D8;
        }

        .se-att-bar {
            display: flex;
            flex-wrap: wrap;
            gap: 6px;
            margin-bottom: 8px;
        }
        .se-att-chip {
            display: inline-flex;
            align-items: center;
            gap: 5px;
            padding: 3px 10px;
            border-radius: 999px;
            font-size: 0.74rem;
            background: #18181B;
            border: 1px solid rgba(255,255,255,0.2);
            color: #E4E4E7;
        }

        .se-ai-row {
            padding: 8px 4px 14px 4px;
            margin-bottom: 8px;
            border-bottom: 1px solid rgba(255, 255, 255, 0.06);
            animation: seFadeIn 0.24s ease-out;
        }
        .se-ai-meta {
            font-size: 0.72rem;
            color: #A1A1AA;
            margin-bottom: 6px;
            letter-spacing: 0.02em;
        }
        .se-ai-body {
            color: #FAFAFA;
            line-height: 1.72;
            overflow-x: auto;
        }
        .se-ai-body table {
            display: block;
            overflow-x: auto;
            width: 100%;
        }

        .se-user-wrap {
            display: flex;
            flex-direction: column;
            align-items: flex-end;
            margin: 10px 0 12px 0;
            animation: seFadeIn 0.24s ease-out;
        }
        .se-user-meta {
            font-size: 0.72rem;
            color: #A1A1AA;
            margin-bottom: 4px;
            padding-right: 4px;
        }
        .se-user-bubble {
            max-width: 88%;
            background-color: var(--bg-bubble-user);
            color: #FAFAFA;
            border: 1px solid rgba(255, 255, 255, 0.13);
            border-radius: 18px 18px 4px 18px;
            padding: 11px 16px;
            line-height: 1.65;
            font-size: 0.93rem;
            white-space: pre-wrap;
            word-break: break-word;
            box-shadow: 0 6px 18px rgba(0, 0, 0, 0.35);
        }

        .se-del-btn button {
            padding: 0px 6px !important;
            min-height: 24px !important;
            height: 24px !important;
            font-size: 0.72rem !important;
            background: transparent !important;
            border: 1px solid transparent !important;
            color: #71717A !important;
        }
        .se-del-btn button:hover {
            color: #F87171 !important;
            background: rgba(248, 113, 113, 0.08) !important;
            border-color: rgba(248, 113, 113, 0.25) !important;
        }

        @media (min-width: 769px) {
            .se-stage-col {
                position: fixed !important;
                top: 3.6rem !important;
                right: 1.5rem !important;
                width: calc(36vw) !important;
                max-width: 520px !important;
                max-height: calc(100vh - 12.2rem) !important;
                overflow-y: auto !important;
                background: #121215 !important;
                border: 1px solid var(--border-subtle) !important;
                border-radius: 16px !important;
                padding: 14px 16px !important;
                z-index: 60 !important;
                box-shadow: 0 12px 36px rgba(0, 0, 0, 0.55) !important;
            }
            .se-chat-col {
                padding-right: 1.2rem !important;
            }
        }

        .se-mobile-sim-frame {
            max-width: 430px !important;
            margin: 8px auto 16px auto !important;
            border: 1px solid rgba(255, 255, 255, 0.24) !important;
            border-radius: 26px !important;
            padding: 14px 14px 104px 14px !important;
            background: #09090B !important;
            box-shadow: 0 28px 80px rgba(0, 0, 0, 0.85) !important;
        }
        .se-mobile-sim-frame .se-stage-col {
            position: static !important;
            width: 100% !important;
            max-width: 100% !important;
            max-height: none !important;
            margin-top: 12px !important;
        }
        .se-mobile-sim-frame .se-bottom-inner {
            max-width: 410px !important;
            border-radius: 18px !important;
        }

        .se-bottom-dock {
            position: fixed;
            left: 0;
            right: 0;
            bottom: 0;
            z-index: 95;
            background: linear-gradient(180deg, rgba(9,9,11,0.15) 0%, rgba(9,9,11,0.96) 24%, #09090B 100%);
            padding: 8px 16px 12px 16px;
        }
        .se-bottom-inner {
            max-width: 960px;
            margin: 0 auto;
            background: #121215;
            border: 1px solid rgba(255, 255, 255, 0.16);
            border-radius: 22px;
            padding: 8px 12px 10px 12px;
            box-shadow: 0 -6px 28px rgba(0, 0, 0, 0.65);
        }
        .se-plus-drawer {
            background: #141418;
            border: 1px solid rgba(255, 255, 255, 0.2);
            border-radius: 16px;
            padding: 10px 12px;
            margin-bottom: 8px;
        }
        div[data-testid="stChatInput"] {
            position: relative !important;
            bottom: auto !important;
            left: auto !important;
            right: auto !important;
            padding: 0 !important;
            background: transparent !important;
        }
        div[data-testid="stChatInput"] > div {
            background-color: #18181B !important;
            border: 1px solid rgba(255, 255, 255, 0.14) !important;
            border-radius: 16px !important;
        }

        .se-confirm-box {
            background: #141418;
            border: 1px solid #FFFFFF;
            border-radius: 12px;
            padding: 16px 18px;
            margin: 10px 0 14px 0;
        }

        .stButton > button {
            background-color: #18181B !important;
            color: #FAFAFA !important;
            border: 1px solid rgba(255, 255, 255, 0.18) !important;
            border-radius: 9px !important;
            font-weight: 500 !important;
            transition: all 0.16s ease !important;
        }
        .stButton > button:hover {
            background-color: #27272A !important;
            border-color: rgba(255, 255, 255, 0.42) !important;
        }

        @keyframes seFadeIn {
            from { opacity: 0; transform: translateY(5px); }
            to { opacity: 1; transform: translateY(0); }
        }
        @keyframes sePulse {
            0%, 100% { opacity: 1; }
            50% { opacity: 0.35; }
        }

        @media (max-width: 768px) {
            .block-container {
                padding-left: 0.65rem !important;
                padding-right: 0.65rem !important;
                padding-top: 2.3rem !important;
                padding-bottom: 9.8rem !important;
            }
            .se-stage-col {
                position: static !important;
                width: 100% !important;
                max-width: 100% !important;
                max-height: none !important;
                background: #121215 !important;
                border: 1px solid var(--border-subtle) !important;
                border-radius: 14px !important;
                padding: 12px !important;
                margin-top: 12px !important;
            }
            .se-topbar {
                padding: 10px 12px;
                border-radius: 10px;
            }
            .se-brand-title {
                font-size: 0.9rem;
                letter-spacing: 0.1em;
            }
            .se-role-pill {
                font-size: 0.72rem;
                padding: 4px 10px;
            }
            .se-user-bubble {
                max-width: 92%;
                font-size: 0.9rem;
                padding: 10px 13px;
            }
            .se-bottom-dock {
                padding: 6px 8px 10px 8px;
            }
            .se-bottom-inner {
                border-radius: 18px;
                padding: 6px 8px 8px 8px;
            }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def trigger_scroll_to_bottom() -> None:
    st.session_state["se_auto_scroll_nonce"] = uuid.uuid4().hex[:8]


def render_scroll_anchor_and_script(nonce: Optional[str]) -> None:
    if not nonce:
        return
    js = f"""
    <script>
    (function() {{
        const scrollAll = () => {{
            const anchor = window.parent.document.getElementById("se-chat-bottom-anchor");
            if (anchor) {{
                anchor.scrollIntoView({{ behavior: "smooth", block: "end" }});
            }}
            window.parent.scrollTo({{ top: window.parent.document.body.scrollHeight, behavior: "smooth" }});
        }};
        setTimeout(scrollAll, 80);
        setTimeout(scrollAll, 280);
    }})();
    </script>
    """
    components.html(js, height=0)


# ==============================================================================
# 8. 登入閘門畫面
# ==============================================================================
def render_login_gate() -> None:
    st.markdown(
        f"""
        <div style="max-width: 520px; margin: 7vh auto 0 auto; padding: 36px 32px;
                    background: #121215; border: 1px solid rgba(255,255,255,0.16);
                    border-radius: 16px; text-align: center;">
            <div style="font-size: 0.75rem; letter-spacing: 0.24em; color: #A1A1AA; margin-bottom: 10px;">
                INTERNAL WORKSPACE · ACCESS RESTRICTED
            </div>
            <h1 style="font-size: 1.65rem; font-weight: 700; letter-spacing: 0.18em; color: #FFFFFF; margin: 0 0 10px 0;">
                {BRAND_CONFIG['company_name']}
            </h1>
            <p style="font-size: 0.9rem; color: #A1A1AA; line-height: 1.65; margin-bottom: 24px;">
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
            st.link_button("使用授權團隊 Google 帳號登入", auth_url, use_container_width=True)
        else:
            st.warning(f"尚未偵測到 `{CLIENT_SECRETS_FILE}`。請先設定 OAuth 憑證後重新整理。")


# ==============================================================================
# 9. 主工作台渲染
# ==============================================================================
DEFAULT_PREVIEW_HTML = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8" />
<style>
  body { margin: 0; background: #09090B; color: #FAFAFA; font-family: 'Noto Sans TC', sans-serif; padding: 20px; }
  .nav { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid rgba(255,255,255,0.12); padding-bottom: 12px; font-size: 12px; }
  .brand { font-weight: 700; letter-spacing: 0.2em; }
  .links span { color: #A1A1AA; margin-left: 14px; }
  .hero { padding: 22px 0 18px 0; }
  .kicker { font-size: 10px; letter-spacing: 0.2em; color: #A1A1AA; text-transform: uppercase; }
  h1 { font-size: 20px; line-height: 1.4; margin: 8px 0; }
  p { font-size: 12px; color: #A1A1AA; line-height: 1.65; margin: 0; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 16px; }
  .card { background: #121215; border: 1px solid rgba(255,255,255,0.12); border-radius: 10px; padding: 12px; }
  .card-title { font-size: 11px; color: #A1A1AA; }
  .card-val { font-size: 14px; font-weight: 700; margin-top: 4px; }
</style>
</head>
<body>
  <div class="nav">
    <div class="brand">SHADOWEDGE</div>
    <div class="links"><span>服務項目</span><span>定價方案</span><span>預約諮詢</span></div>
  </div>
  <div class="hero">
    <div class="kicker">MINIMALIST DIGITAL CRAFT</div>
    <h1>黑灰白高對比極簡美學<br/>打造高轉換企業官網</h1>
    <p>一站式品牌全包啟動包 NT$ 39,800（未稅），純數位資產交付、不綁定主機代管，含 3 次免費微調與 30 天免費程式除錯保固。</p>
  </div>
  <div class="grid">
    <div class="card"><div class="card-title">形象官網方案</div><div class="card-val">NT$ 25,000 起</div></div>
    <div class="card"><div class="card-title">品牌識別 Logo</div><div class="card-val">NT$ 12,000 起</div></div>
  </div>
</body>
</html>"""


def extract_preview_html(messages: List[Dict]) -> Optional[str]:
    for msg in reversed(messages):
        if msg.get("role") != "assistant":
            continue
        match = re.search(r"```html\s*(.*?)\s*```", msg.get("content", ""), re.DOTALL | re.IGNORECASE)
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


def run_gemini_turn(
    member: Dict[str, str],
    thread_messages: List[Dict],
    user_prompt: str,
    uploaded_context: str = "",
) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return "⚠️ 系統尚未設定 `GEMINI_API_KEY` 環境變數，請管理員設定後再試。"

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

    recent_msgs = thread_messages[-LLM_CONTEXT_WINDOW_MESSAGES:]
    contents: List[types.Content] = []
    for m in recent_msgs:
        role = "user" if m.get("role") == "user" else "model"
        speaker = m.get("sender_name", "")
        text_val = m.get("content", "")
        if role == "user" and speaker:
            text_val = f"[{speaker}]: {text_val}"
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=text_val)]))

    combined_user_text = f"[{member['name']} · {member['title_en']}]: {user_prompt}"
    if uploaded_context:
        combined_user_text += f"\n\n【本次隨附檔案內容摘要】\n{uploaded_context[:7000]}"
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=combined_user_text)]))

    client = genai.Client(api_key=api_key)
    models_to_try = [TEXT_MODEL_ID, FALLBACK_TEXT_MODEL_ID]
    last_err = ""

    for model_name in models_to_try:
        for attempt in range(2):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        tools=make_tools_for_member(member),
                        temperature=0.35,
                    ),
                )
                return response.text or "（已完成處理，若需進一步調整請隨時告訴我。）"
            except Exception as e:
                last_err = str(e)
                is_503 = "503" in last_err or "UNAVAILABLE" in last_err
                if is_503 and attempt == 0:
                    time.sleep(1.5)
                    continue
                if is_503:
                    break
                if "429" in last_err or "RESOURCE_EXHAUSTED" in last_err:
                    return "⚠️ **免費 API 速率或每日額度已達上限（429）**：請稍候約 30～60 秒再試，或精簡單次上傳檔案大小。"
                if "401" in last_err or "403" in last_err or "API_KEY" in last_err:
                    return "⚠️ **API 金鑰驗證失敗**：請檢查 `GEMINI_API_KEY` 是否正確設定。"
                return f"⚠️ **系統呼叫暫時異常**：{last_err}"

    return (
        "⚠️ **模型目前流量過高（503 UNAVAILABLE）**：主模型與備援模型皆暫時雍塞，"
        "請稍候 15～30 秒再重新送出一次。"
    )


def _find_active_thread(store: Dict) -> Dict:
    active_id = store.get("active_thread_id")
    for t in store.get("threads", []):
        if t.get("thread_id") == active_id:
            return t
    return store["threads"][0]


def main() -> None:
    st.set_page_config(
        page_title="SHADOWEDGE DESIGN · 影鋒設計內部 AI 工作台",
        page_icon="◼️",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_shadowedge_css()

    if "pending_action" not in st.session_state:
        st.session_state["pending_action"] = None
    if "active_space" not in st.session_state:
        st.session_state["active_space"] = "shared"
    if "side_drawer_mode" not in st.session_state:
        st.session_state["side_drawer_mode"] = None
    if "plus_menu_open" not in st.session_state:
        st.session_state["plus_menu_open"] = False
    if "attached_drive_files" not in st.session_state:
        st.session_state["attached_drive_files"] = []
    if "viewport_sim_mode" not in st.session_state:
        st.session_state["viewport_sim_mode"] = "desktop"

    restore_secrets_to_files()
    handle_oauth_callback()

    user_email = st.session_state.get("user_email")
    if not is_authorized_user(user_email):
        render_login_gate()
        return

    member = get_member_profile(user_email)
    space = st.session_state["active_space"]
    vp_mode = st.session_state.get("viewport_sim_mode", "desktop")

    store_key = f"ws_store_{space}_{member['email']}"
    if store_key not in st.session_state:
        st.session_state[store_key] = load_workspace_store(space, member["email"])
    store: Dict = st.session_state[store_key]
    active_thread: Dict = _find_active_thread(store)

    company_creds = get_company_credentials()
    img_used = get_user_daily_image_usage(member["email"])
    gallery_items = list_gallery_images()

    space_label = "🏢 全員共用大廳" if space == "shared" else "🔒 個人私密草稿"

    top_l, top_r = st.columns([0.74, 0.26])
    with top_l:
        st.markdown(
            f"""
            <div class="se-topbar">
                <div>
                    <span class="se-brand-title">{BRAND_CONFIG['company_name']}</span>
                    <span class="se-brand-badge">Drive 雲端無限則同步</span>
                    <div class="se-brand-sub">{space_label} · {member['name']}（{member['title_zh']}）</div>
                </div>
                <div class="se-role-pill">
                    <span class="se-pulse-dot"></span>
                    <span>{member['name']} · {member['title_en']}</span>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with top_r:
        v_col1, v_col2 = st.columns(2)
        with v_col1:
            if st.button(
                "💻 桌機" + (" ✓" if vp_mode == "desktop" else ""),
                key="btn_vp_desktop",
                use_container_width=True,
            ):
                st.session_state["viewport_sim_mode"] = "desktop"
                st.rerun()
        with v_col2:
            if st.button(
                "📱 手機" + (" ✓" if vp_mode == "mobile" else ""),
                key="btn_vp_mobile",
                use_container_width=True,
            ):
                st.session_state["viewport_sim_mode"] = "mobile"
                st.rerun()

    quick_prompt: Optional[str] = None

    with st.sidebar:
        if st.button("+  新對話", use_container_width=True, key="btn_new_thread"):
            new_th = _make_default_thread("新對話", member["name"])
            store["threads"].insert(0, new_th)
            store["active_thread_id"] = new_th["thread_id"]
            save_workspace_store(space, member["email"], store)
            trigger_scroll_to_bottom()
            st.rerun()

        c_m1, c_m2 = st.columns(2)
        with c_m1:
            if st.button(f"🖼️ 媒體庫 ({len(gallery_items)})", use_container_width=True, key="btn_open_media"):
                st.session_state["side_drawer_mode"] = (
                    None if st.session_state["side_drawer_mode"] == "media" else "media"
                )
        with c_m2:
            if st.button("📋 商務成品", use_container_width=True, key="btn_open_tpl"):
                st.session_state["side_drawer_mode"] = (
                    None if st.session_state["side_drawer_mode"] == "templates" else "templates"
                )

        if st.button("📚 知識庫與雲端設定", use_container_width=True, key="btn_open_kb"):
            st.session_state["side_drawer_mode"] = (
                None if st.session_state["side_drawer_mode"] == "kb" else "kb"
            )

        st.markdown('<div class="se-side-section-label">工作空間與筆記本</div>', unsafe_allow_html=True)
        c_sp1, c_sp2 = st.columns(2)
        with c_sp1:
            if st.button(
                "🏢 共用大廳" + (" ✓" if space == "shared" else ""),
                use_container_width=True,
                key="btn_space_shared",
            ):
                st.session_state["active_space"] = "shared"
                s_key = f"ws_store_shared_{member['email']}"
                st.session_state[s_key] = load_workspace_store("shared", member["email"])
                trigger_scroll_to_bottom()
                st.rerun()
        with c_sp2:
            if st.button(
                "🔒 私密草稿" + (" ✓" if space == "private" else ""),
                use_container_width=True,
                key="btn_space_private",
            ):
                st.session_state["active_space"] = "private"
                s_key = f"ws_store_private_{member['email']}"
                st.session_state[s_key] = load_workspace_store("private", member["email"])
                trigger_scroll_to_bottom()
                st.rerun()

        if st.button("📒 shadowedge design 影鋒設計", use_container_width=True, key="btn_brand_notebook"):
            st.session_state["side_drawer_mode"] = (
                None if st.session_state["side_drawer_mode"] == "templates" else "templates"
            )

        st.markdown(
            f'<div class="se-side-section-label">全部對話 · {"共用大廳" if space == "shared" else "私密草稿"} ({len(store.get("threads", []))} 串)</div>',
            unsafe_allow_html=True,
        )
        for th in store.get("threads", []):
            tid = th["thread_id"]
            is_curr = tid == active_thread["thread_id"]
            prefix = "▸ " if is_curr else "  "
            msg_cnt = len(th.get("messages", []))
            label = f"{prefix}{th.get('title', '新對話')} ({msg_cnt}則)"
            if st.button(label, key=f"th_pick_{space}_{tid}", use_container_width=True):
                store["active_thread_id"] = tid
                save_workspace_store(space, member["email"], store)
                trigger_scroll_to_bottom()
                st.rerun()

        drawer = st.session_state.get("side_drawer_mode")
        if drawer == "templates":
            st.markdown('<div class="se-side-section-label">快捷商務成品</div>', unsafe_allow_html=True)
            if st.button("📄 生成標準報價單草稿", key="tpl_quote", use_container_width=True):
                quick_prompt = (
                    f"請以影鋒設計（ShadowEdge Design）官方格式，為我生成一份「正式商業報價單草稿（Markdown 格式）」，"
                    f"包含一站式品牌全包啟動包（NT$ 39,800 未稅）與常見加值模組選項，完整列出 50% 訂金 / 50% 尾款、"
                    f"3 次免費微調、素材齊全起算規則與 30 天免費除錯保固，並附上經辦人 {member['name']}（{member['title_en']}）署名。"
                )
            if st.button("📋 生成專案交付規格清單", key="tpl_handover", use_container_width=True):
                quick_prompt = (
                    f"請生成一份影鋒設計《客戶結案交付規格與無痛上線引導清單》，涵蓋純前端原始碼、Logo 向量檔（AI/EPS/SVG）、"
                    f"閱讀與印刷出血版 PDF、Vercel/Netlify 帳號自主權說明，以及 30 天保固與反 AI 訓練隱私承諾。"
                )
            if st.button("✉️ 草擬專案啟動確認信", key="tpl_mail", use_container_width=True):
                quick_prompt = (
                    f"請幫我草擬一封給新客戶的專案啟動確認信（透過官方信箱 {BRAND_CONFIG['official_email']} 寄出），"
                    f"說明收到 50% 訂金並確認圖文素材齊全後即起算工期，並附上我的名字與職稱署名。收件人先以 client@example.com 暫代。"
                )

        elif drawer == "media":
            st.markdown('<div class="se-side-section-label">雲端概念圖媒體庫</div>', unsafe_allow_html=True)
            if gallery_items:
                for idx, g_item in enumerate(gallery_items[:8]):
                    g_bytes = load_generated_image_bytes(g_item)
                    if g_bytes:
                        st.image(g_bytes, caption=g_item["filename"][:22], use_container_width=True)
                        if st.button("載入到預覽舞台", key=f"load_gal_{idx}", use_container_width=True):
                            st.session_state["latest_generated_image"] = {
                                "path": g_item["path"],
                                "filename": g_item["filename"],
                                "prompt": g_item.get("prompt", "雲端媒體庫歷史圖檔"),
                                "ratio": g_item.get("ratio", "16:9"),
                                "creator": g_item.get("creator", member["name"]),
                                "created_at": g_item.get("modifiedTime", now_taipei_str()),
                            }
                            st.rerun()
            else:
                st.caption("尚無已生成的概念圖。")

        elif drawer == "kb":
            st.markdown('<div class="se-side-section-label">企業知識庫與 Drive 同步</div>', unsafe_allow_html=True)
            if not company_creds:
                st.warning(
                    "尚未載入官方帳號憑證 `company_token.json`。請先執行 `init_company_token.py` "
                    "並將產生的 JSON 貼入 Streamlit Secrets 的 `COMPANY_TOKEN_JSON`（或直接在此上傳 `company_token.json`）："
                )
                token_upload = st.file_uploader(
                    "上傳 company_token.json",
                    type=["json"],
                    key="sidebar_company_token_uploader",
                )
                if token_upload is not None:
                    try:
                        raw_tok = token_upload.getvalue().decode("utf-8")
                        json.loads(raw_tok)
                        atomic_write_text(COMPANY_TOKEN_FILE, raw_tok)
                        st.success("已載入 company_token.json！")
                        st.rerun()
                    except Exception as ex:
                        st.error(f"JSON 格式錯誤：{ex}")

            kb_upload = st.file_uploader(
                "上傳公司知識庫檔案",
                type=["pdf", "xlsx", "xls", "csv", "md", "txt"],
                key="sidebar_kb_uploader",
            )
            if kb_upload is not None:
                ok_d, msg_d = upload_kb_file_to_storage(kb_upload.name, kb_upload.getvalue())
                if ok_d:
                    st.success(f"已同步至 Google Drive：`{kb_upload.name}`")
                else:
                    st.warning(f"已存本機：`{kb_upload.name}`（{msg_d}）")
            if st.button("🔄 立即從雲端重新整理對話", key="btn_force_sync", use_container_width=True):
                st.session_state[store_key] = load_workspace_store(space, member["email"])
                trigger_scroll_to_bottom()
                st.rerun()

        st.markdown(
            f"""
            <div class="se-side-footer">
                <div style="font-weight:700; color:#FFFFFF;">{member['name']}</div>
                <div style="font-size:0.72rem; color:#A1A1AA;">{member['title_en']} · {member['title_zh']}</div>
                <div style="font-size:0.7rem; color:#71717A; margin-top:4px;">
                    官方信箱/Drive: {"已連線" if company_creds else "未載入憑證"} · 生圖 {img_used}/{DAILY_FREE_IMAGE_LIMIT}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("登出帳號", key="btn_logout", use_container_width=True):
            st.session_state.clear()
            st.rerun()

    if vp_mode == "mobile":
        st.markdown('<div class="se-mobile-sim-frame">', unsafe_allow_html=True)
        col_chat, col_stage = st.columns([1.0, 1.0], gap="medium")
    else:
        col_chat, col_stage = st.columns([1.15, 0.85], gap="large")

    with col_chat:
        st.markdown('<div class="se-chat-col">', unsafe_allow_html=True)
        th_col1, th_col2 = st.columns([0.78, 0.22])
        with th_col1:
            st.markdown(f"#### {active_thread.get('title', '新對話')}")
        with th_col2:
            with st.popover("改名"):
                new_title = st.text_input(
                    "對話主題名稱",
                    value=active_thread.get("title", "新對話"),
                    key=f"rename_inp_{active_thread['thread_id']}",
                )
                if st.button("儲存名稱", key=f"rename_save_{active_thread['thread_id']}"):
                    if new_title.strip():
                        active_thread["title"] = new_title.strip()
                        active_thread["updated_at"] = now_taipei_str()
                        save_workspace_store(space, member["email"], store)
                        st.rerun()

        msgs = active_thread.get("messages", [])
        if not msgs:
            st.caption("此對話目前沒有訊息。可在下方輸入需求，或點擊左側「+ 新對話」開新主題。")

        msg_to_delete_id: Optional[str] = None
        for idx, m in enumerate(msgs):
            mid = m.get("msg_id") or f"idx_{idx}"
            role = m.get("role", "user")
            speaker = m.get("sender_name", "")
            stitle = m.get("sender_title", "")
            ts = m.get("timestamp", "")
            meta_line = f"{speaker}" + (f" · {stitle}" if stitle else "") + (f" · {ts}" if ts else "")
            atts = m.get("attachments") or []
            att_badges_html = ""
            if atts:
                chips = "".join(
                    f'<span class="se-att-chip">📎 {a}</span>' for a in atts
                )
                att_badges_html = f'<div class="se-att-bar">{chips}</div>'

            if role == "user":
                u_cols = st.columns([0.92, 0.08])
                with u_cols[0]:
                    st.markdown(
                        f"""
                        <div class="se-user-wrap">
                            <div class="se-user-meta">{meta_line}</div>
                            <div class="se-user-bubble">{att_badges_html}<div>{m.get("content", "")}</div></div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                with u_cols[1]:
                    st.markdown('<div class="se-del-btn">', unsafe_allow_html=True)
                    if st.button("🗑️", key=f"del_msg_{active_thread['thread_id']}_{mid}", help="刪除此則訊息"):
                        msg_to_delete_id = mid
                    st.markdown("</div>", unsafe_allow_html=True)
            else:
                a_cols = st.columns([0.92, 0.08])
                with a_cols[0]:
                    st.markdown(
                        f"""
                        <div class="se-ai-row">
                            <div class="se-ai-meta">{meta_line}</div>
                            <div class="se-ai-body">
                        """,
                        unsafe_allow_html=True,
                    )
                    st.markdown(m.get("content", ""))
                    st.markdown("</div></div>", unsafe_allow_html=True)
                with a_cols[1]:
                    st.markdown('<div class="se-del-btn">', unsafe_allow_html=True)
                    if st.button("🗑️", key=f"del_msg_{active_thread['thread_id']}_{mid}", help="刪除此則回覆"):
                        msg_to_delete_id = mid
                    st.markdown("</div>", unsafe_allow_html=True)

        if msg_to_delete_id:
            deleted_set = set(active_thread.get("deleted_msg_ids") or [])
            deleted_set.add(msg_to_delete_id)
            active_thread["deleted_msg_ids"] = list(deleted_set)
            active_thread["messages"] = [
                x for x in active_thread.get("messages", []) if x.get("msg_id") != msg_to_delete_id
            ]
            active_thread["updated_at"] = now_taipei_str()
            save_workspace_store(space, member["email"], store)
            st.rerun()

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
                st.text_area("信件內文預覽", value=pending["body"], height=150, disabled=True)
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
                    ai_m = _normalize_message({"role": "assistant", "content": result_text})
                    active_thread["messages"].append(ai_m)
                    active_thread["updated_at"] = now_taipei_str()
                    save_workspace_store(space, member["email"], store)
                    trigger_scroll_to_bottom()
                    st.rerun()
            with c_cancel:
                if st.button("❌ 取消操作", key=f"cancel_{pending['id']}", use_container_width=True):
                    st.session_state["pending_action"] = None
                    ai_m = _normalize_message(
                        {"role": "assistant", "content": "已取消該筆外部執行草稿，未做任何變更。"}
                    )
                    active_thread["messages"].append(ai_m)
                    active_thread["updated_at"] = now_taipei_str()
                    save_workspace_store(space, member["email"], store)
                    trigger_scroll_to_bottom()
                    st.rerun()
            st.caption("提示：也可直接在下方輸入「確認」或「取消」。")
            st.markdown("</div>", unsafe_allow_html=True)

        st.markdown('<div id="se-chat-bottom-anchor"></div>', unsafe_allow_html=True)
        if st.button("↓ 跳至最新底部", key="btn_scroll_down"):
            trigger_scroll_to_bottom()
            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    with col_stage:
        st.markdown('<div class="se-stage-col">', unsafe_allow_html=True)
        st.markdown("#### 視覺預覽與成品舞台")
        tab_html, tab_img, tab_doc = st.tabs(["🌐 版型預覽", "🖼️ 媒體庫", "📑 報價單草稿"])

        with tab_html:
            html_code = extract_preview_html(active_thread.get("messages", []))
            render_html = html_code or DEFAULT_PREVIEW_HTML
            components.html(render_html, height=400, scrolling=True)
            if html_code:
                st.download_button(
                    "下載最新 AI 生成 HTML 原始碼",
                    data=html_code.encode("utf-8"),
                    file_name=f"shadowedge_preview_{now_taipei_str('%Y%m%d_%H%M')}.html",
                    mime="text/html",
                    use_container_width=True,
                )
            else:
                st.caption("目前顯示影鋒設計黑灰白極簡版型草圖；在對話要求設計網頁版型時會自動更新為最新生成結果。")

        with tab_img:
            img_info = st.session_state.get("latest_generated_image")
            img_bytes = load_generated_image_bytes(img_info) if img_info else None
            if img_info and img_bytes:
                dl_name = img_info.get("filename") or Path(img_info.get("path", "concept.png")).name
                st.image(
                    img_bytes,
                    caption=f"{img_info['creator']}｜比例 {img_info['ratio']}",
                    use_container_width=True,
                )
                st.caption(f"提示詞：{img_info['prompt']}")
                st.download_button(
                    "下載高解析 PNG 概念圖",
                    data=img_bytes,
                    file_name=dl_name,
                    mime="image/png",
                    use_container_width=True,
                )
            elif gallery_items:
                for g_item in gallery_items[:3]:
                    g_bytes = load_generated_image_bytes(g_item)
                    if g_bytes:
                        st.image(g_bytes, caption=f"{g_item['filename']}（{g_item['source']}）", use_container_width=True)
            else:
                st.info(
                    f"尚未生成概念圖。白名單成員每人每日免費額度為 {DAILY_FREE_IMAGE_LIMIT} 張，"
                    "可在對話輸入生圖指令。"
                )

        with tab_doc:
            doc_md = extract_deliverable_markdown(active_thread.get("messages", []))
            if doc_md:
                st.markdown(doc_md)
                st.download_button(
                    "下載商務文件（Markdown .md）",
                    data=doc_md.encode("utf-8"),
                    file_name=f"ShadowEdge_Document_{now_taipei_str('%Y%m%d_%H%M')}.md",
                    mime="text/markdown",
                    use_container_width=True,
                )
            else:
                st.markdown(
                    f"""
**影鋒設計 ShadowEdge Design · 報價單草稿（未稅淨價）**
- **一站式品牌全包啟動包**：NT$ 39,800（原價 NT$ 45,000，含 Logo + 形象官網 + 數位型錄）
- **付款條件**：簽約啟動支付 50% 訂金，驗收交付前支付 50% 尾款
- **工期與微調**：訂金到帳且圖文素材齊全後起算；標準含 3 次免費微調
- **保固與隱私**：上線後 30 天免費程式除錯保固；純數位資產交付、不綁定主機代管、承諾反 AI 訓練
- **經辦人**：{member['name']} · {member['title_en']}
"""
                )

        st.markdown("</div>", unsafe_allow_html=True)

    if vp_mode == "mobile":
        st.markdown("</div>", unsafe_allow_html=True)

    st.markdown('<div class="se-bottom-dock"><div class="se-bottom-inner">', unsafe_allow_html=True)

    top_bar_cols = st.columns([0.14, 0.86])
    with top_bar_cols[0]:
        if st.button("＋", key="btn_toggle_plus", help="附加本機檔案或加入 Google Drive 檔案", use_container_width=True):
            st.session_state["plus_menu_open"] = not st.session_state["plus_menu_open"]
            st.rerun()

    with top_bar_cols[1]:
        attached_drive = st.session_state.get("attached_drive_files", [])
        if attached_drive:
            names_str = "、".join(f"{f['name']}（Google Drive）" for f in attached_drive)
            st.caption(f"已掛載檔案：{names_str}")
        else:
            st.caption(f"以 {member['name']}（{member['title_en']}）身分發送 · 點擊「＋」可加入本機或 Google Drive 檔案")

    local_attached = None
    if st.session_state.get("plus_menu_open"):
        st.markdown('<div class="se-plus-drawer">', unsafe_allow_html=True)
        p_tab1, p_tab2 = st.tabs(["💻 本機上傳檔案", "☁️ 加入 Google Drive 檔案"])
        with p_tab1:
            local_attached = st.file_uploader(
                "選擇本機檔案（支援 PDF、Excel、CSV、TXT、MD、圖片/程式碼）",
                type=["pdf", "xlsx", "xls", "csv", "txt", "md", "py", "js", "html", "css", "json", "png", "jpg", "jpeg"],
                key="plus_local_uploader",
            )
        with p_tab2:
            kw_col, btn_col = st.columns([0.75, 0.25])
            with kw_col:
                drive_kw = st.text_input(
                    "搜尋雲端硬碟檔名",
                    placeholder="輸入關鍵字或留空列出最新檔案",
                    key="plus_drive_kw",
                )
            with btn_col:
                st.write("")
                search_clicked = st.button("搜尋", key="plus_drive_search", use_container_width=True)

            if search_clicked or drive_kw.strip() or not st.session_state.get("drive_picker_cache"):
                st.session_state["drive_picker_cache"] = drive_list_files(
                    subfolder=None, query_keyword=drive_kw
                )

            picker_files = st.session_state.get("drive_picker_cache", [])
            if not picker_files:
                st.caption("目前找不到符合的 Google Drive 檔案（請確認已授權官方帳號 Drive 權限）。")
            else:
                for pf in picker_files[:10]:
                    pf_id = pf["id"]
                    pf_name = pf["name"]
                    pf_mime = pf.get("mimeType", "")
                    already = any(x["id"] == pf_id for x in st.session_state["attached_drive_files"])
                    c_f1, c_f2 = st.columns([0.76, 0.24])
                    with c_f1:
                        st.caption(f"📄 {pf_name}")
                    with c_f2:
                        btn_txt = "移除" if already else "+ 加入"
                        if st.button(btn_txt, key=f"pick_df_{pf_id}", use_container_width=True):
                            if already:
                                st.session_state["attached_drive_files"] = [
                                    x for x in st.session_state["attached_drive_files"] if x["id"] != pf_id
                                ]
                            else:
                                raw_d, extra_ext = drive_download_file_by_id(pf_id, pf_mime)
                                if raw_d is not None:
                                    parsed_txt = extract_text_from_bytes(pf_name + extra_ext, raw_d)
                                    st.session_state["attached_drive_files"].append(
                                        {"id": pf_id, "name": pf_name, "text": parsed_txt}
                                    )
                            st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)

    user_input = st.chat_input("輸入訊息、報價需求或設計草圖提示詞...")
    st.markdown("</div></div>", unsafe_allow_html=True)

    final_prompt = quick_prompt or user_input
    if final_prompt:
        if not active_thread.get("messages") and active_thread.get("title") in ("新對話", ""):
            clean_title = re.sub(r"\s+", " ", final_prompt.strip())[:26]
            if clean_title:
                active_thread["title"] = clean_title

        sent_attachments: List[str] = []
        if local_attached is not None:
            sent_attachments.append(f"{local_attached.name}（本機）")
        for df in st.session_state.get("attached_drive_files", []):
            sent_attachments.append(f"{df['name']}（Google Drive）")

        user_msg = _normalize_message(
            {
                "role": "user",
                "content": final_prompt,
                "sender_name": member["name"],
                "sender_title": f"{member['title_en']} · {member['title_zh']}",
                "sender_email": member["email"],
                "attachments": sent_attachments,
                "timestamp": now_taipei_str(),
            },
            member,
        )
        active_thread["messages"].append(user_msg)
        active_thread["updated_at"] = now_taipei_str()
        save_workspace_store(space, member["email"], store)

        normalized = final_prompt.strip().lower()
        if st.session_state.get("pending_action") and normalized in ("確認", "確定", "好", "ok", "confirm", "yes"):
            _, reply = execute_pending_action(member)
        elif st.session_state.get("pending_action") and normalized in ("取消", "不要", "cancel", "no"):
            st.session_state["pending_action"] = None
            reply = "已取消待確認的操作。"
        else:
            context_parts: List[str] = []
            if local_attached is not None:
                context_parts.append(
                    f"[本機檔案: {local_attached.name}]\n"
                    + extract_text_from_bytes(local_attached.name, local_attached.getvalue())
                )
            for df in st.session_state.get("attached_drive_files", []):
                context_parts.append(f"[Google Drive 檔案: {df['name']}]\n{df.get('text', '')}")

            combined_ctx = "\n\n---\n\n".join(context_parts)
            with st.spinner("影鋒設計 AI 正在處理需求並同步雲端..."):
                reply = run_gemini_turn(
                    member=member,
                    thread_messages=active_thread["messages"],
                    user_prompt=final_prompt,
                    uploaded_context=combined_ctx,
                )

        ai_msg = _normalize_message(
            {
                "role": "assistant",
                "content": reply,
                "sender_name": "SHADOWEDGE AI",
                "sender_title": f"回覆 {member['name']}",
                "timestamp": now_taipei_str(),
            },
            member,
        )
        active_thread["messages"].append(ai_msg)
        active_thread["updated_at"] = now_taipei_str()
        save_workspace_store(space, member["email"], store)

        st.session_state["attached_drive_files"] = []
        st.session_state["plus_menu_open"] = False
        trigger_scroll_to_bottom()
        st.rerun()

    render_scroll_anchor_and_script(st.session_state.pop("se_auto_scroll_nonce", None))


if __name__ == "__main__":
    main()