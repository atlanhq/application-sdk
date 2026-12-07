"""Hold an activity's run for the whole attempt, interceptors included.

The worker's run-state sweeper deletes a closed run's scratch directory on
this worker. Temporal reports a terminated or timed-out run as closed while an
attempt of it may still be running here, so the sweeper skips a run that is
held (``application_sdk._runtime.run_holds``).

Outermost among the activity interceptors, so the hold also covers work the
inner ones do after the task body returns, such as the output interceptor
persisting skipped records into the run's scratch directory. Threads the
attempt offloads through ``run_in_thread`` take their own hold, which they keep
after the attempt ends if they outlive it.
"""

from __future__ import annotations

from temporalio import activity
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
)

from application_sdk._runtime import run_holds


class _RunHoldActivityInboundInterceptor(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> object:
        info = activity.info()
        if not (info.workflow_id and info.workflow_run_id):
            # A standalone activity belongs to no run, so has no run scratch.
            return await self.next.execute_activity(input)
        with run_holds.holding_run((info.workflow_id, info.workflow_run_id)):
            return await self.next.execute_activity(input)


class _RunHoldInterceptor(Interceptor):
    """Holds each activity's run while the attempt runs. SDK-internal.

    Put first in the worker's interceptor list by ``build_interceptors``.
    """

    def intercept_activity(
        self, next: ActivityInboundInterceptor
    ) -> ActivityInboundInterceptor:
        return _RunHoldActivityInboundInterceptor(next)
