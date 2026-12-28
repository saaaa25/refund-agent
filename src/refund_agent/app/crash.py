import os

CRASH_EXIT_CODE = 137  # What a process killed with SIGKILL reports in a container.

CRASH_POINTS = [
    "after_intake",
    "after_identify_order",
    "after_retrieve_policy",
    "after_assess",
    "after_decide",
    "after_ask_customer",
    "after_await_approval",
    "before_payment_call",
    "after_payment_commits",
    "after_execute_refund",
    "before_app_commit",
    "after_confirm",
    "after_notify",
    "before_job_done",
]


def crash_point(name: str) -> None:
    """Exit at once, with no cleanup, if CRASH_AT names this point."""
    if os.environ.get("CRASH_AT") == name:
        os._exit(CRASH_EXIT_CODE)
