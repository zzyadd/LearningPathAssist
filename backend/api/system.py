"""System resource edge — real-time CPU/RAM/disk/GPU stats for the header cards.

Everything degrades gracefully: psutil missing → CPU/RAM omitted; no NVIDIA
driver → gpu=null; the endpoint never fails hard so the UI cards just show
"—" for whatever isn't available.
"""

import os
import shutil
import subprocess

from fastapi import APIRouter

from .. import db

router = APIRouter()


def _gpu_stats():
    """NVIDIA GPU util + VRAM via nvidia-smi (3s timeout, first GPU only)."""
    try:
        out = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3)
        line = (out.stdout or "").strip().splitlines()
        if not line:
            return None
        util, used, total = [x.strip() for x in line[0].split(",")[:3]]
        return {"util_pct": int(util), "vram_used_mb": int(used),
                "vram_total_mb": int(total)}
    except Exception:
        return None


@router.get("/api/system")
def api_system():
    out = {"ok": True}
    try:
        import psutil
        # interval=0.2 gives a real measurement instead of the meaningless
        # first-call 0.0; the endpoint is polled every few seconds anyway.
        out["cpu_pct"] = psutil.cpu_percent(interval=0.2)
        vm = psutil.virtual_memory()
        out["ram"] = {"used_mb": round(vm.used / 1048576),
                      "total_mb": round(vm.total / 1048576),
                      "pct": vm.percent}
        du = shutil.disk_usage(os.path.dirname(db.DB_PATH) or ".")
        out["disk"] = {"free_gb": round(du.free / 1073741824, 1),
                       "total_gb": round(du.total / 1073741824, 1)}
    except Exception:
        pass
    # job queue depth — useful signal for "is something still running"
    try:
        with db.db() as c:
            rows = c.execute(
                "SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()
        counts = {r["status"]: r["n"] for r in rows}
        out["jobs"] = {"queued": counts.get("queued", 0),
                       "running": counts.get("running", 0),
                       "failed": counts.get("failed", 0) +
                                 counts.get("error", 0)}
    except Exception:
        pass
    try:
        out["db_size_mb"] = round(
            os.path.getsize(db.DB_PATH) / 1048576, 1)
    except Exception:
        pass
    out["gpu"] = _gpu_stats()
    return out
