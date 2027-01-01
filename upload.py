#!/usr/bin/env python3
import os
import sys
import time
import requests

API_BASE = "https://api.gofile.io"
UPLOAD_URL = "https://upload.gofile.io/uploadfile"


def create_gofile_folder(token: str, folder_name: str | None = None, parent_folder_id: str | None = None) -> str:
    """Create a folder on Gofile and return its folder ID."""
    name = folder_name or f"encode_{int(time.time())}"
    headers = {"Authorization": f"Bearer {token.strip()}"}
    payload: dict = {"folderName": name}
    if parent_folder_id:
        payload["parentFolderId"] = parent_folder_id.strip()

    resp = requests.post(f"{API_BASE}/contents/createFolder", headers=headers, json=payload, timeout=60)
    resp.raise_for_status()
    data = resp.json()

    if data.get("status") != "ok":
        raise RuntimeError(f"Gofile createFolder failed: {data}")

    d = data.get("data", {})
    folder_id = d.get("id") or d.get("folderId")
    if not folder_id:
        raise RuntimeError(f"Gofile createFolder missing id: {data}")
    return folder_id


def upload_gofile(
    file_path: str,
    token: str | None = None,
    folder_id: str | None = None,
    auto_create_folder: bool = True,
    folder_name: str | None = None,
    timeout: int = 3600,
) -> str:
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    headers: dict[str, str] = {}
    clean_token = token.strip() if token else None
    if clean_token:
        headers["Authorization"] = f"Bearer {clean_token}"

    target_folder_id = folder_id.strip() if folder_id else None
    if not target_folder_id and auto_create_folder and clean_token:
        target_folder_id = create_gofile_folder(clean_token, folder_name=folder_name)

    data: dict[str, str] = {}
    if target_folder_id:
        data["folderId"] = target_folder_id

    with open(file_path, "rb") as f:
        resp = requests.post(
            UPLOAD_URL,
            headers=headers,
            data=data,
            files={"file": f},
            timeout=timeout,
        )
    resp.raise_for_status()
    payload = resp.json()

    if payload.get("status") != "ok":
        raise RuntimeError(f"Gofile upload failed: {payload}")

    d = payload.get("data", {})
    link = d.get("downloadPage") or d.get("link")
    if not link:
        raise RuntimeError(f"Gofile response missing link: {payload}")
    return link


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python3 upload.py <file_path> [token] [folder_name]")

    file_arg = sys.argv[1]
    token_arg = sys.argv[2] if len(sys.argv) >= 3 else os.getenv("GOFILE_TOKEN")
    name_arg = sys.argv[3] if len(sys.argv) >= 4 else None

    print(upload_gofile(file_arg, token=token_arg, folder_name=name_arg))
