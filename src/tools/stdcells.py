import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

STDROOT = "_stdcells"

PINNED_GITHUB_SOURCES = {
    "asap7": {
        "orfs_repo": "The-OpenROAD-Project/OpenROAD-flow-scripts",
        "orfs_ref": "5f96c41ce70550f4b264c7a2680cf15301a454ff",
        "asap7_repo": "The-OpenROAD-Project/asap7sc7p5t_28",
        "asap7_ref": "f970bd3c3292b79ae4d022a3ec80533534614066",
    },
    "sky130hd": {
        "repo": "google/skywater-pdk-libs-sky130_fd_sc_hd",
        "ref": "ac7fb61f06e6470b94e8afdf7c25268f62fbd7b1",
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _clear_cached_sim_models(cache_dir: str) -> None:
    """
    Remove previously cached top-level simulation model files.

    This keeps bootstrap deterministic across reruns by preventing stale model
    variants from surviving when source selection policy changes.
    """
    if not os.path.isdir(cache_dir):
        return
    for name in os.listdir(cache_dir):
        path = os.path.join(cache_dir, name)
        if os.path.isfile(path) and name.endswith(".v"):
            try:
                os.remove(path)
            except Exception:
                pass


def stdcell_root() -> str:
    """Install-global location of the standard-cell simulation models.

    Standard-cell models are the PDK: read-only, identical bytes for every
    session and every user, pure toolchain infrastructure baked into the image.
    Their location is therefore a property of the *install*, not of any
    per-session workspace — so it is anchored on the code itself (the repo root,
    from ``__file__``), which every caller shares by construction: the main
    process, the agent's MCP subprocess, REST ``/invoke`` and the Command
    Surface all import this module from the same install and compute the same
    path. There is no env var to set, forget, or re-point.

    This is the fix for issue #59: ``RTL_WORKSPACE`` means "where session
    workspaces live" and is legitimately re-pointed per session (the codex agent
    turn does this correctly for its own purpose). Deriving the stdcell location
    from it silently broke post-synth simulation on the agent path. The cache
    lives at ``<repo_root>/_stdcells/<platform>/sim`` — baked there in the image,
    populated there by CI, never reachable through a workspace-shaped pointer.
    """
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def stdcell_cache_dir(workspace: str, platform: str) -> str:
    return os.path.join(workspace, STDROOT, platform, "sim")


def stdcell_manifest_path(workspace: str, platform: str) -> str:
    return os.path.join(stdcell_cache_dir(workspace, platform), "manifest.json")


def get_asap7_compat_model_files() -> List[str]:
    """Behavioral ASAP7 compatibility models for Icarus gate-level simulation."""
    base_dir = os.path.join(os.path.dirname(__file__), "asap7_compat_models")
    files = [
        os.path.join(base_dir, "DFFASRHQNx1_behavioral.v"),
        # Every other SEQ cell (flops, latches, scan flops, clock gates): the
        # vendor views leave them X under Icarus, see the file header.
        os.path.join(base_dir, "asap7_seq_behavioral.v"),
    ]
    return [f for f in files if os.path.exists(f)]


def read_stdcell_manifest(workspace: str, platform: str) -> Dict:
    path = stdcell_manifest_path(workspace, platform)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def resolve_stdcell_models(workspace: str, platform: str) -> Tuple[List[str], Dict]:
    sim_dir = stdcell_cache_dir(workspace, platform)
    manifest = read_stdcell_manifest(workspace, platform)
    if not os.path.exists(sim_dir):
        raise FileNotFoundError(
            f"Standard-cell cache missing for platform '{platform}'. Run: python scripts/bootstrap_stdcells.py --platform {platform} --workspace {workspace}"
        )
    # Same rule as the image bake (scripts/verify_stdcell_bake.py): a cache whose
    # bootstrap lost downloads is not a cache. Using it compiles gate netlists
    # against a partial cell set.
    failed = _failed_downloads(manifest)
    if failed:
        raise FileNotFoundError(
            f"Standard-cell cache missing for platform '{platform}': its last bootstrap was "
            f"incomplete ({len(failed)} download(s) failed). Run: python scripts/bootstrap_stdcells.py "
            f"--platform {platform} --workspace {workspace}"
        )

    files = []
    for name in sorted(os.listdir(sim_dir)):
        if name.endswith(".v") and _is_sim_model_file(platform, name):
            files.append(os.path.join(sim_dir, name))

    if not files:
        raise FileNotFoundError(
            f"No stdcell model files found in {sim_dir}. Run bootstrap script to populate cache."
        )

    return files, manifest


def _failed_downloads(manifest: Dict) -> List[str]:
    return list(((manifest or {}).get("sources") or {}).get("pinned_source", {}).get("failed") or [])


def has_pinned_source(platform: str) -> bool:
    return platform in PINNED_GITHUB_SOURCES


def ensure_stdcells(workspace: str, platform: str) -> Dict:
    """Populate a missing or incomplete cache without exposing a partial one.

    The download happens in a private staging dir beside the cache; only a
    complete result is moved into place, and a cache another sim completed in
    the meantime is kept, never cleared under it. Two concurrent callers
    therefore see either no cache or a finished one.
    """
    stdroot = os.path.join(workspace, STDROOT)
    os.makedirs(stdroot, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=f".{platform}-staging-", dir=stdroot)
    try:
        result = bootstrap_stdcells(staging, platform)
        failed = _failed_downloads(read_stdcell_manifest(staging, platform))
        if failed:
            raise FileNotFoundError(
                f"Standard-cell cache missing for platform '{platform}': bootstrap incomplete, "
                f"{len(failed)} download(s) failed: {failed[:3]}"
            )
        live = os.path.dirname(stdcell_cache_dir(workspace, platform))
        try:
            resolve_stdcell_models(workspace, platform)
            return {**result, "installed": False, "note": "another caller completed the cache first"}
        except FileNotFoundError:
            pass
        if os.path.exists(live):  # present but incomplete: set it aside, then install
            stale = f"{live}.stale-{os.getpid()}-{datetime.now().strftime('%H%M%S%f')}"
            os.replace(live, stale)
            shutil.rmtree(stale, ignore_errors=True)
        os.replace(os.path.join(staging, STDROOT, platform), live)
        return {**result, "cache_dir": stdcell_cache_dir(workspace, platform),
                "manifest": stdcell_manifest_path(workspace, platform), "installed": True}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _is_sim_model_file(platform: str, filename: str) -> bool:
    if not filename.endswith(".v"):
        return False
    if platform == "sky130hd":
        return filename.startswith("sky130_fd_sc_hd__")
    if platform == "asap7":
        # ORFS dff/empty collide with definitions already present in ASAP7 SEQ views for Icarus runs.
        if filename in {"dff.v", "empty.v"}:
            return False
    return True


def _download_file(url: str, dst: str, timeout_sec: int = 20, errors: Optional[List[str]] = None) -> bool:
    """Download ``url`` to ``dst``. On failure returns False and, when given an
    ``errors`` list, appends WHY (HTTP status, DNS/proxy/TLS error, timeout)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout_sec) as r:
            data = r.read()
        if not data:
            if errors is not None:
                errors.append("empty response")
            return False
        with open(dst, "wb") as f:
            f.write(data)
        return True
    except Exception as exc:
        if errors is not None:
            errors.append(f"{type(exc).__name__}: {exc}")
        return False


def _download_text(url: str, timeout_sec: int = 20) -> str:
    with urllib.request.urlopen(url, timeout=timeout_sec) as r:
        return r.read().decode("utf-8")


def _github_raw(repo: str, ref: str, path: str) -> str:
    return f"https://raw.githubusercontent.com/{repo}/{ref}/{path}"


def _populate_asap7_pinned(cache_dir: str) -> Dict[str, List[str]]:
    cfg = PINNED_GITHUB_SOURCES["asap7"]
    added: List[str] = []
    failed: List[str] = []
    attempted: List[str] = []
    existing = set(os.listdir(cache_dir)) if os.path.exists(cache_dir) else set()

    required = [
        "asap7sc7p5t_AO_RVT_TT_201020.v",
        "asap7sc7p5t_INVBUF_RVT_TT_201020.v",
        "asap7sc7p5t_OA_RVT_TT_201020.v",
        "asap7sc7p5t_SEQ_RVT_TT_220101.v",
        "asap7sc7p5t_SIMPLE_RVT_TT_201020.v",
        "dff.v",
        "empty.v",
    ]

    for filename in required:
        if filename in existing:
            continue

        urls: List[str] = []
        urls.append(
            _github_raw(
                cfg["orfs_repo"],
                cfg["orfs_ref"],
                f"flow/platforms/asap7/verilog/stdcell/{filename}",
            )
        )
        if filename.startswith("asap7sc7p5t_"):
            urls.append(_github_raw(cfg["asap7_repo"], cfg["asap7_ref"], f"Verilog/{filename}"))
        dst = os.path.join(cache_dir, filename)
        ok = False
        why: List[str] = []
        for url in urls:
            attempted.append(url)
            if _download_file(url, dst, errors=why):
                ok = True
                added.append(filename)
                existing.add(filename)
                break
        if not ok:
            failed.append(f"{filename} ({why[-1]})" if why else filename)

    return {"added": added, "failed": failed, "attempted_urls": attempted}


def _rewrite_sky130_includes(text: str) -> str:
    return re.sub(
        r'`include\s+"(?:\.\./)+models/[^/]+/([^"]+)"',
        r'`include "\1"',
        text,
    )


def _populate_sky130_pinned(cache_dir: str) -> Dict[str, List[str]]:
    cfg = PINNED_GITHUB_SOURCES["sky130hd"]
    repo = cfg["repo"]
    ref = cfg["ref"]

    added: List[str] = []
    failed: List[str] = []
    attempted: List[str] = []
    existing = set(os.listdir(cache_dir)) if os.path.exists(cache_dir) else set()

    tar_url = f"https://codeload.github.com/{repo}/tar.gz/{ref}"
    attempted.append(tar_url)
    with tempfile.TemporaryDirectory(prefix="sky130hd_src_") as tmp:
        tar_path = os.path.join(tmp, "sky130hd.tar.gz")
        why: List[str] = []
        if not _download_file(tar_url, tar_path, timeout_sec=60, errors=why):
            reason = why[0] if why else "unknown error"
            return {"added": [], "failed": [f"tarball_download_failed ({reason})"], "attempted_urls": attempted}

        extract_root = os.path.join(tmp, "extract")
        os.makedirs(extract_root, exist_ok=True)
        try:
            from src.utils.safe_tar import safe_extractall

            with tarfile.open(tar_path, "r:gz") as tf:
                safe_extractall(tf, extract_root)
        except Exception:
            return {"added": [], "failed": ["tarball_extract_failed"], "attempted_urls": attempted}

        repo_root = None
        for item in os.listdir(extract_root):
            full = os.path.join(extract_root, item)
            if os.path.isdir(full):
                repo_root = full
                break
        if not repo_root:
            return {"added": [], "failed": ["tarball_root_missing"], "attempted_urls": attempted}

        cells_root = os.path.join(repo_root, "cells")
        models_root = os.path.join(repo_root, "models")
        wrapper_re = re.compile(r"^sky130_fd_sc_hd__.*_[0-9]+\.v$")

        if os.path.isdir(cells_root):
            for cell_name in sorted(os.listdir(cells_root)):
                cell_dir = os.path.join(cells_root, cell_name)
                if not os.path.isdir(cell_dir):
                    continue
                cell_files = sorted(os.listdir(cell_dir))
                for name in cell_files:
                    src = os.path.join(cell_dir, name)
                    if not os.path.isfile(src):
                        continue

                    if wrapper_re.match(name):
                        if name in existing:
                            continue
                        shutil.copy2(src, os.path.join(cache_dir, name))
                        added.append(name)
                        existing.add(name)
                        continue

                # Base cell model preference for Icarus:
                # functional.v is generally more robust than behavioral.v.
                functional_src = None
                behavioral_src = None
                for name in cell_files:
                    if name.endswith(".functional.v") and ".pp." not in name:
                        functional_src = os.path.join(cell_dir, name)
                        break
                if functional_src is None:
                    for name in cell_files:
                        if name.endswith(".behavioral.v") and ".pp." not in name:
                            behavioral_src = os.path.join(cell_dir, name)
                            break

                chosen_src = functional_src or behavioral_src
                if chosen_src:
                    src_name = os.path.basename(chosen_src)
                    if src_name.endswith(".functional.v"):
                        dst_name = src_name.replace(".functional.v", ".v")
                    else:
                        dst_name = src_name.replace(".behavioral.v", ".v")
                    if dst_name not in existing:
                        try:
                            with open(chosen_src, "r", encoding="utf-8") as f:
                                text = f.read()
                            text = _rewrite_sky130_includes(text)
                            with open(os.path.join(cache_dir, dst_name), "w", encoding="utf-8") as out:
                                out.write(text)
                            added.append(dst_name)
                            existing.add(dst_name)
                        except Exception:
                            failed.append(dst_name)

        if os.path.isdir(models_root):
            for model_name in sorted(os.listdir(models_root)):
                model_dir = os.path.join(models_root, model_name)
                if not os.path.isdir(model_dir):
                    continue
                for name in sorted(os.listdir(model_dir)):
                    src = os.path.join(model_dir, name)
                    if not os.path.isfile(src):
                        continue
                    if not name.endswith(".v"):
                        continue
                    if name.endswith(".tb.v") or name.endswith(".symbol.v") or name.endswith(".blackbox.v"):
                        continue
                    if name in existing:
                        continue
                    shutil.copy2(src, os.path.join(cache_dir, name))
                    added.append(name)
                    existing.add(name)

    return {"added": added, "failed": failed, "attempted_urls": attempted}


def bootstrap_stdcells(workspace: str, platform: str, image: str = "openroad/orfs:latest") -> Dict:
    supported = sorted(PINNED_GITHUB_SOURCES)
    if platform not in PINNED_GITHUB_SOURCES:
        raise ValueError(f"Unsupported platform '{platform}'. Supported: {supported}")

    cache_dir = stdcell_cache_dir(workspace, platform)
    os.makedirs(cache_dir, exist_ok=True)
    _clear_cached_sim_models(cache_dir)

    source_details: Dict[str, Dict[str, List[str]]] = {}
    pinned_result = {"added": [], "failed": [], "attempted_urls": []}
    try:
        if platform == "asap7":
            pinned_result = _populate_asap7_pinned(cache_dir)
        elif platform == "sky130hd":
            pinned_result = _populate_sky130_pinned(cache_dir)
    except Exception as exc:
        pinned_result = {"added": [], "failed": [str(exc)], "attempted_urls": []}
    source_details["pinned_source"] = pinned_result

    all_cached = []
    for name in sorted(os.listdir(cache_dir)):
        if name.endswith(".v"):
            all_cached.append(os.path.join(cache_dir, name))

    if not all_cached:
        # Say WHY: "found no .v files" alone hid a failed download (no network,
        # a proxy refusal, a GitHub outage) behind what read like a packaging bug.
        failed = pinned_result.get("failed") or []
        urls = pinned_result.get("attempted_urls") or []
        detail = ""
        if failed:
            detail += f" Failures: {'; '.join(str(f) for f in failed[:5])}."
        if urls:
            detail += f" Tried: {', '.join(urls[:3])}."
        raise FileNotFoundError(
            f"Bootstrap found no .v files for platform '{platform}'.{detail}"
        )

    manifest_files = []
    for fpath in all_cached:
        manifest_files.append(
            {
                "name": os.path.basename(fpath),
                "sha256": _sha256(fpath),
            }
        )

    manifest = {
        "platform": platform,
        "source_image": image,
        "source_policy": "pinned_only",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "mirror_urls_attempted": [],
        "mirror_files_added": [],
        "mirror_files_missing": [],
        "sources": source_details,
        "files": manifest_files,
    }

    with open(stdcell_manifest_path(workspace, platform), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    return {
        "platform": platform,
        "cache_dir": cache_dir,
        "file_count": len(all_cached),
        "manifest": stdcell_manifest_path(workspace, platform),
    }
