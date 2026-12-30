"""System resource edge — real-time stats for the header cards.

Two scopes, clearly separated:
  - ``proc``: THIS server process only (uvicorn + worker threads) — CPU%,
    RSS memory, cumulative disk I/O. This is what the cards show.
  - ``system``: whole-machine CPU/RAM/disk + NVIDIA GPU util/VRAM.

GPU per-process VRAM is best-effort via nvidia-smi compute-apps (WDDM may
not report it → null). Everything degrades gracefully — the endpoint never
fails hard so the UI cards just show "—" for whatever isn't available.
"""

import os
import shutil
import subprocess

from fastapi import APIRouter

from .. import db

router = APIRouter()


def _gpu_stats():
    """NVIDIA GPU util + VRAM (system) + per-process VRAM via nvidia-smi."""
    gpu = None
    try:
        out = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3)
        line = (out.stdout or "").strip().splitlines()
        if line:
            util, used, total = [x.strip() for x in line[0].split(",")[:3]]
            gpu = {"util_pct": int(util), "vram_used_mb": int(used),
                   "vram_total_mb": int(total)}
    except Exception:
        pass
    # Per-process VRAM: which PID owns how much (best-effort on WDDM).
    if gpu is not None:
        try:
            out = subprocess.run(
                ["nvidia-smi",
                 "--query-compute-apps=pid,used_memory",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3)
            me = os.getpid()
            for ln in (out.stdout or "").strip().splitlines():
                parts = [x.strip() for x in ln.split(",")]
                if len(parts) >= 2 and parts[0].isdigit() and \
                        int(parts[0]) == me:
                    gpu["proc_vram_mb"] = int(float(parts[1]))
                    break
        except Exception:
            pass
    return gpu


def _proc_stats():
    """This uvicorn process only — CPU%, RSS, cumulative disk I/O."""
    try:
        import psutil
        p = psutil.Process(os.getpid())
        cpu = p.cpu_percent(interval=0.15)
        rss_mb = round(p.memory_info().rss / 1048576, 1)
        try:
            io = p.io_counters()
            read_mb = round(io.read_bytes / 1048576, 1)
            write_mb = round(io.write_bytes / 1048576, 1)
        except Exception:
            read_mb = write_mb = None
        # thread count = event loop + worker/asyncio threads activity
        try:
            nthreads = p.num_threads()
        except Exception:
            nthreads = None
        return {"cpu_pct": cpu, "ram_mb": rss_mb, "threads": nthreads,
                "io_read_mb": read_mb, "io_write_mb": write_mb}
    except Exception:
        return {}


@router.get("/api/system")
def api_system():
    out = {"ok": True, "proc": _proc_stats()}
    try:
        import psutil
        out["cpu_pct"] = psutil.cpu_percent(interval=0.1)
        vm = psutil.virtual_memory()
        out["ram"] = {"used_mb": round(vm.used / 1048576),
                      "total_mb": round(vm.total / 1048576),
                      "pct": vm.percent}
        du = shutil.disk_usage(os.path.dirname(db.DB_PATH) or ".")
        out["disk"] = {"free_gb": round(du.free / 1073741824, 1),
                       "total_gb": round(du.total / 1073741824, 1)}
    except Exception:
        pass
    # job queue depth + recent failures (so 'failed: 4' is explainable)
    try:
        with db.db() as c:
            rows = c.execute(
                "SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()
            counts = {r["status"]: r["n"] for r in rows}
            fails = c.execute(
                "SELECT id,kind,error,updated_at FROM jobs "
                "WHERE status IN ('failed','error') "
                "ORDER BY updated_at DESC LIMIT 5").fetchall()
        out["jobs"] = {"queued": counts.get("queued", 0),
                       "running": counts.get("running", 0),
                       "failed": counts.get("failed", 0) +
                                 counts.get("error", 0)}
        out["recent_failures"] = [
            {"kind": f["kind"], "error": (f["error"] or "")[:160],
             "at": f["updated_at"]} for f in fails]
    except Exception:
        pass
    try:
        out["db_size_mb"] = round(
            os.path.getsize(db.DB_PATH) / 1048576, 1)
    except Exception:
        pass
    out["gpu"] = _gpu_stats()
    return out
