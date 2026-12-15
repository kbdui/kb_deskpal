"""宿主独占空闲维护和周期检查，模型工作仅通过调度器提交。"""
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .service import ApplicationService


class BackgroundWork:
    def __init__(self, app: "ApplicationService") -> None:
        self.app = app

    def idle(self) -> None:
        """Existing worker startup/idle boundary, without an active Core call."""
        app = self.app
        if app._closing:
            return
        app._conversation_service.drain()
        if app._cleanup_pending or app.journal.pending_deletions():
            try:
                app.retry_cleanup()
            except RuntimeError:
                return
        if not app._cleanup_pending:
            try:
                app._humanization.discard_effects()
                app.learning.recover()
                app.learning.resume_work()
                app.plugins.dispatch('idle')
            finally:
                app.flush_audit()

    def poll(self) -> None:
        app = self.app
        next_proactive = 0.0
        while not app._rule_stop.is_set():
            if not app._cleanup_pending:
                operations = [app.learning.repository.archive_due_candidates, app.plugins.tick]
                if app.config.proactive.enabled and monotonic() >= next_proactive:
                    operations.append(app.proactive.poll)
                    next_proactive = monotonic() + app.config.proactive.poll_interval_seconds
                failure = None
                for operation in operations:
                    try:
                        operation()
                    except Exception as exc:
                        failure = type(exc).__name__
                app._rule_error = failure
            interval = app.config.proactive.poll_interval_seconds
            app._rule_stop.wait(min(interval, 1.0) if app.plugins.has_ticks else interval)
