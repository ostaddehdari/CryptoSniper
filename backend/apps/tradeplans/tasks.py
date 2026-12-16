from celery import shared_task

from .scheduling import dispatch_due_actions


@shared_task(name="tradeplans.dispatch_due_spot", acks_late=True, time_limit=60)
def dispatch_due_spot():
    return dispatch_due_actions()
