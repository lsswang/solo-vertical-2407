"""异步研究计算内核。

行情到达与研究计算都是异步作业：``ResearchKernel`` 用 asyncio.Queue 串行执行
“按留存价带现场重算对照表”的作业。计算闸门关闭（暂停研究席计算职能）时，
新作业落为 ``waiting_gate`` 并挂起；恢复闸门后自动排空，结果写 calc_results，
挂起的现算委托随后可完成。已按修订号归档的桌面对照表不经过本闸门，套保席仍可据表执行。
"""
from __future__ import annotations

import asyncio
from typing import Any

from .archive import Store, now_iso
from .research import table_from_band


class ResearchKernel:
    def __init__(self, store: Store):
        self.store = store
        self._queue: asyncio.Queue[str] | None = None
        self._task: asyncio.Task[None] | None = None
        self._events: dict[str, asyncio.Event] = {}

    async def start(self) -> "ResearchKernel":
        self._queue = asyncio.Queue()
        self._task = asyncio.create_task(self._worker(), name="research-kernel-worker")
        return self

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None

    async def submit_calc(self, day_id: str, revision: int, *, kind: str = "on_demand_table") -> str:
        job_id = self.store.next_job_id()
        gate_on = bool(self.store.gate().get("calculation_enabled", True))
        job: dict[str, Any] = {
            "job_id": job_id,
            "kind": kind,
            "day_id": day_id,
            "revision": revision,
            "status": "queued" if gate_on else "waiting_gate",
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "gate_enabled_at_submit": gate_on,
            "result_path": None,
            "error": None,
        }
        self.store.save_job(job)
        self.store.event("calc_job_submitted", job_id=job_id, day_id=day_id, revision=revision,
                         status=job["status"])
        self._events[job_id] = asyncio.Event()
        assert self._queue is not None
        await self._queue.put(job_id)
        return job_id

    async def _worker(self) -> None:
        assert self._queue is not None
        while True:
            job_id = await self._queue.get()
            try:
                await self._process(job_id)
            except Exception as exc:  #  worker 不能死
                self.store.event("calc_job_worker_error", job_id=job_id, error=str(exc))
            finally:
                self._queue.task_done()
                ev = self._events.get(job_id)
                if ev is not None:
                    ev.set()

    async def _process(self, job_id: str) -> None:
        job = self.store.load_job(job_id)
        if not bool(self.store.gate().get("calculation_enabled", True)):
            job.update(status="waiting_gate", updated_at=now_iso())
            self.store.save_job(job)
            self.store.event("calc_job_waiting_gate", job_id=job_id,
                             day_id=job["day_id"], revision=job["revision"])
            return

        job.update(status="running", updated_at=now_iso())
        self.store.save_job(job)
        try:
            band = self.store.load_band(job["day_id"], int(job["revision"]))
            table = table_from_band(band, published_at=now_iso())
            result_path = self.store.save_calc_result(job_id, table)
            job.update(
                status="done",
                updated_at=now_iso(),
                result_path=result_path,
                co_movement=table["co_movement"],
                y_ss=table["y_ss"],
            )
            self.store.save_job(job)
            self.store.event("calc_job_done", job_id=job_id, day_id=job["day_id"],
                             revision=job["revision"], co_movement=table["co_movement"],
                             y_ss=table["y_ss"], result_path=result_path)
        except Exception as exc:
            job.update(status="failed", updated_at=now_iso(), error=repr(exc))
            self.store.save_job(job)
            self.store.event("calc_job_failed", job_id=job_id, error=repr(exc))

    async def wait_job(self, job_id: str, timeout: float = 15.0) -> dict[str, Any]:
        ev = self._events.get(job_id)
        if ev is not None:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        return self.store.load_job(job_id)

    async def resume_and_drain(self, reason: str = "计算职能恢复") -> list[dict[str, Any]]:
        self.store.set_gate(True, reason=reason)
        waiting = [j for j in self.store.list_jobs() if j.get("status") == "waiting_gate"]
        for job in waiting:
            jid = job["job_id"]
            self._events[jid] = asyncio.Event()  # 重置完成信号
            assert self._queue is not None
            await self._queue.put(jid)
        for job in waiting:
            await self.wait_job(job["job_id"])
        return [self.store.load_job(j["job_id"]) for j in waiting]


def process_waiting_jobs_sync(store: Store) -> list[dict[str, Any]]:
    """CLI `research resume` 的同步排空：直接用留存价带完成等待作业。"""
    done = []
    for job in store.list_jobs():
        if job.get("status") != "waiting_gate":
            continue
        job.update(status="running", updated_at=now_iso())
        store.save_job(job)
        try:
            band = store.load_band(job["day_id"], int(job["revision"]))
            table = table_from_band(band, published_at=now_iso())
            result_path = store.save_calc_result(job["job_id"], table)
            job.update(status="done", updated_at=now_iso(), result_path=result_path,
                       co_movement=table["co_movement"], y_ss=table["y_ss"])
        except Exception as exc:
            job.update(status="failed", updated_at=now_iso(), error=repr(exc))
        store.save_job(job)
        store.event("calc_job_drained_sync", job_id=job["job_id"], status=job["status"])
        done.append(job)
    return done
