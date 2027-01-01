#!/usr/bin/env python3
import argparse
import os
import sys
import time
import requests

API_BASE = "https://api.gofile.io"
DEFAULT_UPLOAD_URL = "https://upload.gofile.io/uploadfile"


def _clean_token(token: str | None) -> str | None:
    if not token:
        return None
    t = token.strip()
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    return t or None


def create_gofile_folder(
    token: str,
    folder_name: str | None = None,
    parent_folder_id: str | None = None,
    timeout: int = 60,
) -> str | None:
    """Create a folder on Gofile and return its folder ID, or None if unavailable."""
    clean_tok = _clean_token(token)
    if not clean_tok:
        return None

    name = (folder_name or f"encode_{int(time.time())}").strip()
    headers = {
        "Authorization": f"Bearer {clean_tok}",
        "Accept": "application/json",
    }

    parent_id = (parent_folder_id or os.getenv("GOFILE_PARENT_ID") or "").strip()
    payload_candidates: list[dict] = []
    if parent_id:
        payload_candidates.append({"parentFolderId": parent_id, "folderName": name})
    payload_candidates.append({"folderName": name})

    for payload in payload_candidates:
        try:
            resp = requests.post(
                f"{API_BASE}/contents/createFolder",
                headers=headers,
                json=payload,
                timeout=timeout,
            )
            if resp.status_code in (400, 401, 403, 404, 422):
                print(
                    f"[WARN] Gofile createFolder HTTP {resp.status_code} ({payload}): {resp.text[:200]}",
                    file=sys.stderr,
                )
                continue
            resp.raise_for_status()
            data = resp.json()
            if data.get("status") != "ok":
                print(f"[WARN] Gofile createFolder status!=ok: {data}", file=sys.stderr)
                continue

            d = data.get("data") or {}
            folder_id = d.get("id") or d.get("folderId")
            if folder_id:
                return str(folder_id)
        except Exception as exc:
            print(f"[WARN] Gofile createFolder error: {exc}", file=sys.stderr)

    return None


def _candidate_upload_urls() -> list[str]:
    urls: list[str] = []
    env_url = (os.getenv("GOFILE_UPLOAD_URL") or "").strip()
    if env_url:
        urls.append(env_url)
    urls.append(DEFAULT_UPLOAD_URL)

    # Try fetching recommended server from /servers if available
    try:
        r = requests.get(f"{API_BASE}/servers", timeout=15)
        if r.ok:
            data = r.json()
            servers = (data.get("data") or {}).get("servers") or []
            for s in servers[:2]:
                name = s.get("name")
                if name:
                    u = f"https://{name}.gofile.io/uploadfile"
                    if u not in urls:
                        urls.append(u)
    except Exception:
        pass

    return urls


def _post_file(
    upload_url: str,
    file_path: str,
    token: str | None,
    folder_id: str | None,
    timeout: int,
) -> tuple[bool, str | None, int | None, str]:
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    form_data: dict[str, str] = {}
    if folder_id:
        form_data["folderId"] = folder_id

    try:
        with open(file_path, "rb") as f:
            resp = requests.post(
                upload_url,
                headers=headers,
                data=form_data,
                files={"file": (os.path.basename(file_path), f)},
                timeout=timeout,
            )
    except Exception as exc:
        return False, None, None, str(exc)

    status = resp.status_code
    if status >= 400:
        return False, None, status, resp.text[:300]

    try:
        payload = resp.json()
    except Exception as exc:
        return False, None, status, f"Invalid JSON: {exc}"

    if payload.get("status") != "ok":
        return False, None, status, str(payload)[:300]

    d = payload.get("data") or {}
    link = d.get("downloadPage") or d.get("link")
    if not link:
        return False, None, status, f"Missing link in response: {payload}"
    return True, str(link), status, "ok"


def upload_gofile(
    file_path: str,
    token: str | None = None,
    folder_id: str | None = None,
    parent_folder_id: str | None = None,
    auto_create_folder: bool = True,
    folder_name: str | None = None,
    timeout: int = 3600,
    retries: int = 3,
) -> str:
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found: {file_path}")

    clean_token = _clean_token(token)
    target_folder_id = folder_id.strip() if folder_id else None

    if not target_folder_id and auto_create_folder and clean_token:
        target_folder_id = create_gofile_folder(
            clean_token,
            folder_name=folder_name,
            parent_folder_id=parent_folder_id,
        )
        if not target_folder_id:
            print("[FALLBACK] Proceeding with Gofile upload without custom folder.", file=sys.stderr)

    urls = _candidate_upload_urls()

    # Build fallback attempts:
    # 1) token + target_folder_id
    # 2) token + no folder_id (if folder_id was set)
    # 3) guest (no token) + no folder_id (last resort if token rejected)
    attempts: list[tuple[str | None, str | None]] = []
    if clean_token and target_folder_id:
        attempts.append((clean_token, target_folder_id))
    if clean_token:
        attempts.append((clean_token, None))
    attempts.append((None, None))

    last_err = "Unknown error"
    for tok, fid in attempts:
        for url in urls:
            for attempt in range(1, retries + 1):
                ok, link, status, msg = _post_file(url, file_path, tok, fid, timeout)
                if ok and link:
                    return link
                last_err = f"url={url} status={status} err={msg}"
                print(
                    f"[WARN] Upload failed (token={'yes' if tok else 'no'}, folder={'yes' if fid else 'no'}, "
                    f"try {attempt}/{retries}): {last_err}",
                    file=sys.stderr,
                )
                # Don't hammer on auth errors
                if status in (401, 403):
                    break
                if attempt < retries:
                    time.sleep(min(2 ** attempt, 15))
            if status in (401, 403):
                break

    raise RuntimeError(f"Gofile upload failed after all fallbacks. Last error: {last_err}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload a file to Gofile with folder/auth fallbacks.")
    parser.add_argument("file_path", help="Path to file to upload")
    parser.add_argument("token_pos", nargs="?", help="Optional Gofile API token")
    parser.add_argument("folder_name_pos", nargs="?", help="Optional folder name")
    parser.add_argument("--token", help="Gofile API token")
    parser.add_argument("--folder-name", help="Folder name to create")
    parser.add_argument("--folder-id", help="Existing folder ID")
    parser.add_argument("--parent-id", help="Parent folder ID for createFolder")
    parser.add_argument("--no-folder", action="store_true", help="Skip createFolder")
    parser.add_argument("--retries", type=int, default=3)
    args = parser.parse_args()

    token = args.token or args.token_pos or os.getenv("GOFILE_TOKEN")
    folder_name = args.folder_name or args.folder_name_pos

    link = upload_gofile(
        args.file_path,
        token=token,
        folder_id=args.folder_id,
        parent_folder_id=args.parent_id,
        auto_create_folder=not args.no_folder,
        folder_name=folder_name,
        retries=args.retries,
    )
    print(link)


if __name__ == "__main__":
    main()
