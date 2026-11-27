"""GitChecker: GitHub release watcher, auto-downloader and file explorer."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import re
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
SAVED_DIR = BASE_DIR / "saved"
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
STATE_FILE = DATA_DIR / "state.json"

SAVED_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

VALID_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]")

state_lock = asyncio.Lock()
check_lock = asyncio.Lock()
scheduler_wakeup = asyncio.Event()
active_downloads: dict[str, str] = {}
next_check_at: str | None = None
is_checking_all = False


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    return (dt or utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_state() -> dict[str, Any]:
    return {
        "settings": {
            "check_interval_minutes": 15,
            "scheduler_enabled": True,
            "auto_download": True,
            "download_source_if_no_assets": True,
            "github_token": "",
        },
        "repos": [],
        "webhooks": [],
        "logs": [],
    }


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        data = default_state()
        save_state(data)
        return data
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        base = default_state()
        base["settings"].update(raw.get("settings", {}))
        base["repos"] = raw.get("repos", [])
        base["webhooks"] = raw.get("webhooks", [])
        base["logs"] = raw.get("logs", [])[:100]
        return base
    except Exception:
        return default_state()


def save_state(state: dict[str, Any]) -> None:
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def append_log(state: dict[str, Any], level: str, message: str, repo: str | None = None) -> None:
    entry = {
        "id": uuid.uuid4().hex[:8],
        "ts": utc_iso(),
        "level": level,
        "repo": repo,
        "message": message,
    }
    state["logs"].insert(0, entry)
    state["logs"] = state["logs"][:100]


def parse_github_repo(raw: str) -> tuple[str, str]:
    text = raw.strip().rstrip("/")
    if not text:
        raise ValueError("URL ou identifiant GitHub vide.")

    if text.startswith("git@github.com:"):
        text = text[len("git@github.com:") :]
    elif "://" in text:
        parsed = urlparse(text)
        if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
            raise ValueError("Seuls les dépôts GitHub (github.com) sont pris en charge.")
        text = parsed.path.strip("/")
    elif text.lower().startswith(("github.com/", "www.github.com/")):
        text = text.split("/", 1)[1].strip("/")

    parts = [p for p in text.split("/") if p]
    if len(parts) < 2:
        raise ValueError("Format invalide. Utilisez https://github.com/auteur/depot ou auteur/depot.")

    owner = parts[0]
    repo = parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]

    if not VALID_NAME_RE.match(owner) or not VALID_NAME_RE.match(repo):
        raise ValueError("Nom d'auteur ou de dépôt invalide.")

    return owner, repo


def sanitize_segment(name: str) -> str:
    cleaned = SAFE_FILENAME_RE.sub("_", name.strip())
    cleaned = cleaned.strip(".")
    return cleaned or "item"


def compute_dir_stats(path: Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    total_bytes = 0
    file_count = 0
    for root, _, files in os.walk(path):
        for fname in files:
            fpath = Path(root) / fname
            try:
                total_bytes += fpath.stat().st_size
                file_count += 1
            except OSError:
                pass
    return file_count, total_bytes


def resolve_saved_path(rel_path: str) -> Path:
    cleaned = rel_path.strip().lstrip("/\\")
    target = (SAVED_DIR / cleaned).resolve()
    saved_root = SAVED_DIR.resolve()
    if target != saved_root and saved_root not in target.parents:
        raise HTTPException(status_code=400, detail="Chemin non autorisé.")
    return target


def detect_webhook_format(url: str, configured: str) -> str:
    if configured and configured != "auto":
        return configured
    lower = url.lower()
    if "discord.com/api/webhooks" in lower or "discordapp.com/api/webhooks" in lower:
        return "discord"
    if "hooks.slack.com" in lower:
        return "slack"
    if "ntfy.sh/" in lower or "/ntfy" in lower:
        return "ntfy"
    return "json"


async def send_single_webhook(
    client: httpx.AsyncClient,
    webhook: dict[str, Any],
    payload_info: dict[str, Any],
) -> tuple[bool, str]:
    url = webhook["url"]
    fmt = detect_webhook_format(url, webhook.get("format", "auto"))

    repo_name = payload_info["repo"]
    tag = payload_info["tag"]
    title = payload_info.get("name") or tag
    rel_url = payload_info.get("html_url") or f"https://github.com/{repo_name}"
    prerelease = payload_info.get("prerelease", False)
    files = payload_info.get("downloaded_files", [])
    kind_label = "Pre-release" if prerelease else "Release"

    try:
        if fmt == "discord":
            file_summary = ", ".join(files[:6]) if files else "Aucun fichier"
            if len(files) > 6:
                file_summary += f" (+{len(files) - 6})"
            body = {
                "username": "GitChecker",
                "embeds": [
                    {
                        "title": f"[{kind_label}] {repo_name} — {title}",
                        "url": rel_url,
                        "color": 0xD97706 if prerelease else 0x2563EB,
                        "fields": [
                            {"name": "Tag", "value": f"`{tag}`", "inline": True},
                            {"name": "Fichiers sauvegardés", "value": str(len(files)), "inline": True},
                            {"name": "Détails", "value": file_summary[:1000], "inline": False},
                        ],
                        "timestamp": utc_iso(),
                    }
                ],
            }
            resp = await client.post(url, json=body, timeout=15.0)
        elif fmt == "slack":
            body = {
                "text": (
                    f"*{kind_label}* `{repo_name}` : *{title}* (`{tag}`)\n"
                    f"Fichiers téléchargés : {len(files)}\n{rel_url}"
                )
            }
            resp = await client.post(url, json=body, timeout=15.0)
        elif fmt == "ntfy":
            headers = {
                "Title": f"GitChecker: {repo_name} ({tag})",
                "Tags": "package" if not prerelease else "warning",
                "Click": rel_url,
            }
            text = f"{kind_label} {title} — {len(files)} fichier(s) enregistré(s)."
            resp = await client.post(url, content=text.encode("utf-8"), headers=headers, timeout=15.0)
        else:
            resp = await client.post(url, json=payload_info, timeout=15.0)

        if 200 <= resp.status_code < 300:
            return True, f"HTTP {resp.status_code}"
        return False, f"HTTP {resp.status_code}: {resp.text[:160]}"
    except Exception as exc:
        return False, str(exc)


async def dispatch_webhooks(payload_info: dict[str, Any]) -> None:
    async with state_lock:
        state = load_state()
        hooks = [h for h in state["webhooks"] if h.get("enabled", True)]

    if not hooks:
        return

    async with httpx.AsyncClient(follow_redirects=True) as client:
        results = await asyncio.gather(
            *(send_single_webhook(client, hook, payload_info) for hook in hooks)
        )

    async with state_lock:
        state = load_state()
        for hook, (ok, info) in zip(hooks, results):
            for stored in state["webhooks"]:
                if stored["id"] == hook["id"]:
                    stored["last_status"] = "ok" if ok else "error"
                    stored["last_message"] = info
                    stored["last_sent_at"] = utc_iso()
            append_log(
                state,
                "info" if ok else "error",
                f"Webhook '{hook['name']}' : {info}",
                repo=payload_info["repo"],
            )
        save_state(state)


async def download_file_stream(
    client: httpx.AsyncClient,
    url: str,
    dest: Path,
    headers: dict[str, str],
) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    written = 0
    try:
        async with client.stream("GET", url, headers=headers, timeout=600.0) as resp:
            resp.raise_for_status()
            with tmp.open("wb") as fh:
                async for chunk in resp.aiter_bytes(chunk_size=1024 * 256):
                    fh.write(chunk)
                    written += len(chunk)
        os.replace(tmp, dest)
        return written
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


async def check_single_repo(repo_id: str, force: bool = False) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        settings = state["settings"]
        repo = next((r for r in state["repos"] if r["id"] == repo_id), None)
        if not repo:
            raise HTTPException(status_code=404, detail="Dépôt introuvable.")
        repo_snapshot = dict(repo)

    owner = repo_snapshot["owner"]
    name = repo_snapshot["name"]
    full_name = f"{owner}/{name}"
    folder_name = repo_snapshot["folder_name"]
    include_prereleases = repo_snapshot.get("include_prereleases", True)

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "GitChecker/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = (settings.get("github_token") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    etag = repo_snapshot.get("etag")
    if etag and not force and repo_snapshot.get("last_release_tag"):
        headers["If-None-Match"] = etag

    api_url = f"https://api.github.com/repos/{owner}/{name}/releases?per_page=15"
    active_downloads[repo_id] = "Vérification en cours..."

    try:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            resp = await client.get(api_url, headers=headers, timeout=30.0)

            if resp.status_code == 304:
                async with state_lock:
                    state = load_state()
                    for r in state["repos"]:
                        if r["id"] == repo_id:
                            r["last_checked_at"] = utc_iso()
                            r["status"] = "up_to_date"
                            r["last_error"] = None
                    save_state(state)
                return {"repo": full_name, "status": "not_modified"}

            if resp.status_code == 404:
                raise RuntimeError("Dépôt introuvable ou privé sur GitHub (404).")
            if resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0":
                reset_ts = resp.headers.get("X-RateLimit-Reset", "")
                raise RuntimeError(
                    f"Limite d'API GitHub atteinte (ajoutez un token GitHub dans Paramètres). Reset: {reset_ts}"
                )
            resp.raise_for_status()

            new_etag = resp.headers.get("ETag")
            releases = resp.json()
            candidates = [
                rel
                for rel in releases
                if not rel.get("draft", False)
                and (include_prereleases or not rel.get("prerelease", False))
            ]

            if not candidates:
                async with state_lock:
                    state = load_state()
                    for r in state["repos"]:
                        if r["id"] == repo_id:
                            r["etag"] = new_etag
                            r["last_checked_at"] = utc_iso()
                            r["status"] = "no_release"
                            r["last_error"] = None
                    save_state(state)
                return {"repo": full_name, "status": "no_release"}

            latest = candidates[0]
            tag = latest.get("tag_name") or f"release-{latest.get('id')}"
            release_id = latest.get("id")
            safe_tag = sanitize_segment(tag)
            release_dir = SAVED_DIR / folder_name / safe_tag

            already_have = (
                repo_snapshot.get("last_release_id") == release_id
                and repo_snapshot.get("last_release_tag") == tag
                and release_dir.exists()
            )

            downloaded_files: list[str] = []
            new_release_detected = (
                repo_snapshot.get("last_release_id") != release_id
                or repo_snapshot.get("last_release_tag") != tag
            )

            if settings.get("auto_download", True) and (not already_have or force):
                release_dir.mkdir(parents=True, exist_ok=True)
                notes_content = (
                    f"# {latest.get('name') or tag}\n\n"
                    f"- **Dépôt** : {full_name}\n"
                    f"- **Tag** : {tag}\n"
                    f"- **Type** : {'Pre-release' if latest.get('prerelease') else 'Release stable'}\n"
                    f"- **Publiée le** : {latest.get('published_at') or ''}\n"
                    f"- **URL** : {latest.get('html_url') or ''}\n\n"
                    f"## Notes de version\n\n{latest.get('body') or '_Aucune note._'}\n"
                )
                (release_dir / "RELEASE_NOTES.md").write_text(notes_content, encoding="utf-8")

                assets = latest.get("assets", [])
                dl_headers = {"User-Agent": "GitChecker/1.0"}
                if token:
                    dl_headers["Authorization"] = f"Bearer {token}"

                if assets:
                    for idx, asset in enumerate(assets, start=1):
                        fname = sanitize_segment(asset.get("name") or f"asset-{idx}")
                        dest = release_dir / fname
                        expected_size = asset.get("size")
                        if dest.exists() and expected_size and dest.stat().st_size == expected_size:
                            downloaded_files.append(fname)
                            continue
                        active_downloads[repo_id] = f"Téléchargement {idx}/{len(assets)} : {fname}"
                        await download_file_stream(client, asset["browser_download_url"], dest, dl_headers)
                        downloaded_files.append(fname)
                elif settings.get("download_source_if_no_assets", True) and latest.get("zipball_url"):
                    fname = sanitize_segment(f"{name}-{tag}-source.zip")
                    dest = release_dir / fname
                    if not dest.exists():
                        active_downloads[repo_id] = f"Téléchargement archive source : {fname}"
                        await download_file_stream(client, latest["zipball_url"], dest, dl_headers)
                    downloaded_files.append(fname)

            file_count, total_bytes = compute_dir_stats(SAVED_DIR / folder_name)

            async with state_lock:
                state = load_state()
                for r in state["repos"]:
                    if r["id"] == repo_id:
                        r["etag"] = new_etag
                        r["last_checked_at"] = utc_iso()
                        r["last_release_id"] = release_id
                        r["last_release_tag"] = tag
                        r["last_release_name"] = latest.get("name") or tag
                        r["last_release_url"] = latest.get("html_url")
                        r["last_release_prerelease"] = bool(latest.get("prerelease", False))
                        r["last_release_published_at"] = latest.get("published_at")
                        r["last_release_assets_count"] = len(latest.get("assets", []))
                        r["saved_files_count"] = file_count
                        r["saved_bytes"] = total_bytes
                        r["status"] = "up_to_date"
                        r["last_error"] = None
                if new_release_detected:
                    append_log(
                        state,
                        "success",
                        f"Nouvelle release détectée : {tag} ({len(downloaded_files)} fichier(s) téléchargé(s))",
                        repo=full_name,
                    )
                save_state(state)

            if new_release_detected:
                await dispatch_webhooks(
                    {
                        "event": "new_release",
                        "repo": full_name,
                        "tag": tag,
                        "name": latest.get("name") or tag,
                        "html_url": latest.get("html_url"),
                        "prerelease": bool(latest.get("prerelease", False)),
                        "published_at": latest.get("published_at"),
                        "downloaded_files": downloaded_files,
                        "saved_dir": str(release_dir),
                        "timestamp": utc_iso(),
                    }
                )

            return {
                "repo": full_name,
                "status": "downloaded" if new_release_detected else "up_to_date",
                "tag": tag,
                "files": downloaded_files,
            }

    except Exception as exc:
        err_msg = str(exc)
        async with state_lock:
            state = load_state()
            for r in state["repos"]:
                if r["id"] == repo_id:
                    r["last_checked_at"] = utc_iso()
                    r["status"] = "error"
                    r["last_error"] = err_msg
            append_log(state, "error", f"Erreur lors de la vérification : {err_msg}", repo=full_name)
            save_state(state)
        return {"repo": full_name, "status": "error", "error": err_msg}
    finally:
        active_downloads.pop(repo_id, None)


async def check_all_repos(force: bool = False) -> list[dict[str, Any]]:
    global is_checking_all
    if check_lock.locked():
        return []
    async with check_lock:
        is_checking_all = True
        try:
            async with state_lock:
                state = load_state()
                repo_ids = [r["id"] for r in state["repos"] if not r.get("paused", False)]
            results = []
            for rid in repo_ids:
                results.append(await check_single_repo(rid, force=force))
            return results
        finally:
            is_checking_all = False


async def scheduler_loop() -> None:
    global next_check_at
    while True:
        async with state_lock:
            state = load_state()
            enabled = state["settings"].get("scheduler_enabled", True)
            minutes = max(1, int(state["settings"].get("check_interval_minutes", 15)))

        wait_seconds = minutes * 60
        next_dt = datetime.fromtimestamp(utc_now().timestamp() + wait_seconds, tz=timezone.utc)
        next_check_at = utc_iso(next_dt) if enabled else None

        scheduler_wakeup.clear()
        try:
            await asyncio.wait_for(scheduler_wakeup.wait(), timeout=wait_seconds)
            continue
        except asyncio.TimeoutError:
            if enabled:
                await check_all_repos(force=False)


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(scheduler_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="GitChecker", lifespan=lifespan)


class AddRepoRequest(BaseModel):
    url: str
    include_prereleases: bool = True
    check_immediately: bool = True


class UpdateRepoRequest(BaseModel):
    include_prereleases: bool | None = None
    paused: bool | None = None


class AddWebhookRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=8, max_length=1000)
    format: str = "auto"


class UpdateWebhookRequest(BaseModel):
    enabled: bool | None = None
    name: str | None = None
    url: str | None = None
    format: str | None = None


class UpdateSettingsRequest(BaseModel):
    check_interval_minutes: int | None = Field(default=None, ge=1, le=10080)
    scheduler_enabled: bool | None = None
    auto_download: bool | None = None
    download_source_if_no_assets: bool | None = None
    github_token: str | None = None


@app.get("/api/overview")
async def get_overview() -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        total_files, total_bytes = compute_dir_stats(SAVED_DIR)
        repos_out = []
        for r in state["repos"]:
            item = dict(r)
            fcount, bcount = compute_dir_stats(SAVED_DIR / r["folder_name"])
            item["saved_files_count"] = fcount
            item["saved_bytes"] = bcount
            item["active_task"] = active_downloads.get(r["id"])
            repos_out.append(item)

        masked_token = ""
        raw_tok = state["settings"].get("github_token", "")
        if raw_tok:
            masked_token = raw_tok[:4] + "..." + raw_tok[-4:] if len(raw_tok) > 10 else "****"

        return {
            "settings": {
                **state["settings"],
                "github_token_set": bool(raw_tok),
                "github_token_preview": masked_token,
                "github_token": "",
            },
            "repos": repos_out,
            "webhooks": state["webhooks"],
            "logs": state["logs"][:40],
            "status": {
                "next_check_at": next_check_at,
                "is_checking_all": is_checking_all,
                "active_downloads_count": len(active_downloads),
                "total_saved_files": total_files,
                "total_saved_bytes": total_bytes,
                "saved_dir": str(SAVED_DIR),
            },
        }


@app.post("/api/repos")
async def add_repo(req: AddRepoRequest) -> dict[str, Any]:
    try:
        owner, name = parse_github_repo(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    full_name = f"{owner}/{name}"
    async with state_lock:
        state = load_state()
        if any(r["owner"].lower() == owner.lower() and r["name"].lower() == name.lower() for r in state["repos"]):
            raise HTTPException(status_code=409, detail=f"Le dépôt {full_name} est déjà surveillé.")

        existing_folders = {r["folder_name"].lower() for r in state["repos"]}
        folder_name = sanitize_segment(name)
        if folder_name.lower() in existing_folders:
            folder_name = sanitize_segment(f"{owner}__{name}")

        repo_id = uuid.uuid4().hex[:10]
        entry = {
            "id": repo_id,
            "owner": owner,
            "name": name,
            "full_name": full_name,
            "html_url": f"https://github.com/{full_name}",
            "folder_name": folder_name,
            "include_prereleases": req.include_prereleases,
            "paused": False,
            "status": "pending",
            "etag": None,
            "last_checked_at": None,
            "last_release_id": None,
            "last_release_tag": None,
            "last_release_name": None,
            "last_release_url": None,
            "last_release_prerelease": False,
            "last_release_published_at": None,
            "last_release_assets_count": 0,
            "saved_files_count": 0,
            "saved_bytes": 0,
            "last_error": None,
            "created_at": utc_iso(),
        }
        (SAVED_DIR / folder_name).mkdir(parents=True, exist_ok=True)
        state["repos"].insert(0, entry)
        append_log(state, "info", f"Dépôt ajouté à la surveillance ({folder_name})", repo=full_name)
        save_state(state)

    if req.check_immediately:
        asyncio.create_task(check_single_repo(repo_id, force=True))

    return {"ok": True, "repo": entry}


@app.patch("/api/repos/{repo_id}")
async def update_repo(repo_id: str, req: UpdateRepoRequest) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        repo = next((r for r in state["repos"] if r["id"] == repo_id), None)
        if not repo:
            raise HTTPException(status_code=404, detail="Dépôt introuvable.")
        if req.include_prereleases is not None:
            repo["include_prereleases"] = req.include_prereleases
            repo["etag"] = None
        if req.paused is not None:
            repo["paused"] = req.paused
        save_state(state)
        return {"ok": True, "repo": repo}


@app.delete("/api/repos/{repo_id}")
async def delete_repo(repo_id: str, delete_files: bool = False) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        repo = next((r for r in state["repos"] if r["id"] == repo_id), None)
        if not repo:
            raise HTTPException(status_code=404, detail="Dépôt introuvable.")
        state["repos"] = [r for r in state["repos"] if r["id"] != repo_id]
        append_log(state, "info", "Dépôt retiré de la surveillance.", repo=repo["full_name"])
        save_state(state)

    if delete_files:
        folder = SAVED_DIR / repo["folder_name"]
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)

    return {"ok": True}


@app.post("/api/repos/{repo_id}/check")
async def trigger_repo_check(repo_id: str) -> dict[str, Any]:
    asyncio.create_task(check_single_repo(repo_id, force=True))
    return {"ok": True}


@app.post("/api/check-all")
async def trigger_check_all() -> dict[str, Any]:
    asyncio.create_task(check_all_repos(force=True))
    return {"ok": True}


@app.patch("/api/settings")
async def update_settings(req: UpdateSettingsRequest) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        s = state["settings"]
        if req.check_interval_minutes is not None:
            s["check_interval_minutes"] = req.check_interval_minutes
        if req.scheduler_enabled is not None:
            s["scheduler_enabled"] = req.scheduler_enabled
        if req.auto_download is not None:
            s["auto_download"] = req.auto_download
        if req.download_source_if_no_assets is not None:
            s["download_source_if_no_assets"] = req.download_source_if_no_assets
        if req.github_token is not None:
            tok = req.github_token.strip()
            if tok == "__CLEAR__":
                s["github_token"] = ""
            elif tok:
                s["github_token"] = tok
        append_log(state, "info", "Paramètres mis à jour.")
        save_state(state)

    scheduler_wakeup.set()
    return {"ok": True}


@app.post("/api/webhooks")
async def add_webhook(req: AddWebhookRequest) -> dict[str, Any]:
    parsed = urlparse(req.url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="URL de webhook invalide (http:// ou https:// requis).")

    hook = {
        "id": uuid.uuid4().hex[:10],
        "name": req.name.strip(),
        "url": req.url.strip(),
        "format": req.format if req.format in {"auto", "discord", "slack", "ntfy", "json"} else "auto",
        "enabled": True,
        "last_status": None,
        "last_message": None,
        "last_sent_at": None,
        "created_at": utc_iso(),
    }
    async with state_lock:
        state = load_state()
        state["webhooks"].append(hook)
        append_log(state, "info", f"Webhook '{hook['name']}' ajouté.")
        save_state(state)
    return {"ok": True, "webhook": hook}


@app.patch("/api/webhooks/{hook_id}")
async def update_webhook(hook_id: str, req: UpdateWebhookRequest) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        hook = next((h for h in state["webhooks"] if h["id"] == hook_id), None)
        if not hook:
            raise HTTPException(status_code=404, detail="Webhook introuvable.")
        if req.enabled is not None:
            hook["enabled"] = req.enabled
        if req.name is not None:
            hook["name"] = req.name.strip()
        if req.url is not None:
            hook["url"] = req.url.strip()
        if req.format is not None:
            hook["format"] = req.format
        save_state(state)
        return {"ok": True, "webhook": hook}


@app.delete("/api/webhooks/{hook_id}")
async def delete_webhook(hook_id: str) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        state["webhooks"] = [h for h in state["webhooks"] if h["id"] != hook_id]
        save_state(state)
    return {"ok": True}


@app.post("/api/webhooks/{hook_id}/test")
async def test_webhook(hook_id: str) -> dict[str, Any]:
    async with state_lock:
        state = load_state()
        hook = next((h for h in state["webhooks"] if h["id"] == hook_id), None)
        if not hook:
            raise HTTPException(status_code=404, detail="Webhook introuvable.")

    sample_payload = {
        "event": "test_notification",
        "repo": "exemple/TestRepo",
        "tag": "v1.0.0-test",
        "name": "Test de notification GitChecker",
        "html_url": "https://github.com",
        "prerelease": False,
        "published_at": utc_iso(),
        "downloaded_files": ["app-win64.exe", "README.md"],
        "timestamp": utc_iso(),
    }
    async with httpx.AsyncClient(follow_redirects=True) as client:
        ok, info = await send_single_webhook(client, hook, sample_payload)

    async with state_lock:
        state = load_state()
        for stored in state["webhooks"]:
            if stored["id"] == hook_id:
                stored["last_status"] = "ok" if ok else "error"
                stored["last_message"] = info
                stored["last_sent_at"] = utc_iso()
        append_log(state, "info" if ok else "error", f"Test webhook '{hook['name']}' : {info}")
        save_state(state)

    return {"ok": ok, "message": info}


@app.get("/api/files")
async def list_files(path: str = Query(default="")) -> dict[str, Any]:
    target = resolve_saved_path(path)
    if not target.exists():
        raise HTTPException(status_code=404, detail="Dossier introuvable.")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="Le chemin n'est pas un dossier.")

    saved_root = SAVED_DIR.resolve()
    rel_current = "" if target == saved_root else target.relative_to(saved_root).as_posix()

    entries = []
    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        stat = child.stat()
        is_dir = child.is_dir()
        rel = child.relative_to(saved_root).as_posix()
        size = stat.st_size
        items_count = None
        if is_dir:
            cnt, dir_bytes = compute_dir_stats(child)
            size = dir_bytes
            items_count = cnt

        entries.append(
            {
                "name": child.name,
                "path": rel,
                "is_dir": is_dir,
                "size": size,
                "items_count": items_count,
                "modified_at": utc_iso(datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)),
                "previewable": (not is_dir) and child.suffix.lower() in {".md", ".txt", ".json", ".log", ".yml", ".yaml", ".toml", ".xml"},
            }
        )

    breadcrumbs = [{"name": "saved", "path": ""}]
    if rel_current:
        acc = []
        for part in rel_current.split("/"):
            acc.append(part)
            breadcrumbs.append({"name": part, "path": "/".join(acc)})

    return {
        "current_path": rel_current,
        "breadcrumbs": breadcrumbs,
        "entries": entries,
    }


@app.get("/api/files/download")
async def download_saved_file(path: str = Query(...)):
    target = resolve_saved_path(path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Fichier introuvable.")
    mime, _ = mimetypes.guess_type(target.name)
    return FileResponse(
        path=target,
        media_type=mime or "application/octet-stream",
        filename=target.name,
    )


@app.get("/api/files/preview")
async def preview_saved_file(path: str = Query(...)) -> JSONResponse:
    target = resolve_saved_path(path)
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Fichier introuvable.")
    raw = target.read_bytes()[:262144]
    return JSONResponse(
        {
            "name": target.name,
            "size": target.stat().st_size,
            "content": raw.decode("utf-8", errors="replace"),
            "truncated": target.stat().st_size > 262144,
        }
    )


@app.delete("/api/files")
async def delete_saved_item(path: str = Query(...)) -> dict[str, Any]:
    target = resolve_saved_path(path)
    if target == SAVED_DIR.resolve():
        raise HTTPException(status_code=400, detail="Impossible de supprimer la racine saved/.")
    if not target.exists():
        raise HTTPException(status_code=404, detail="Élément introuvable.")
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"ok": True}


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
